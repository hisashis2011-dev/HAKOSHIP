"""DB の行 → 計算エンジン用データへの変換と、見積の一括計算・チェック・発行(スナップショット)"""
import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models as M
from .catalog_data import CATALOG, CAT_BY_CODE
from .config import RULES_JSON
from .engine import checks
from .engine.calc import calculate, verify
from .engine.domain import (Building, CatItem, Estimate, Finding, Line, Meas, Params, PhotoInfo, ProjInfo, ALL_KEYS)
from .engine.materials import takeoff

checks.load_rules(str(RULES_JSON))


def seed_catalog(db: Session) -> int:
    if db.scalar(select(M.CatalogRow.code).limit(1)):
        return 0
    for c in CATALOG:
        db.add(M.CatalogRow(code=c.code, work=c.work, section=c.section, name=c.name, spec=c.spec, unit=c.unit,
                            price=c.price, pmin=c.pmin, pmax=c.pmax, role=c.role, qty_key=c.qty_key,
                            factor=c.factor, coverage=c.coverage, pack_kg=c.pack_kg))
    db.commit()
    return len(CATALOG)


def catalog_map(db: Session) -> dict[str, CatItem]:
    rows = db.scalars(select(M.CatalogRow).order_by(M.CatalogRow.code)).all()
    return {r.code: CatItem(r.code, r.work, r.section, r.name, r.spec, r.unit, r.price, r.pmin, r.pmax,
                            r.role, r.qty_key, r.factor, r.coverage, r.pack_kg) for r in rows}


@dataclass
class Ctx:
    project: M.Project
    info: ProjInfo
    params: Params
    buildings: list[Building]
    meas: list[Meas]
    lines: list[Line]
    photos: list[PhotoInfo]
    catalog: dict[str, CatItem]
    est: Estimate
    verify_errors: list[str]
    findings: list[Finding]
    bname: dict


def to_params(p: M.Project) -> Params:
    return Params(tax_rate=p.tax_rate, round_line=p.round_line, round_tax=p.round_tax, overhead_rate=p.overhead_rate,
                  mgmt_rate=p.mgmt_rate, discount=p.discount, min_margin=p.min_margin, scaffold_exempt=p.scaffold_exempt)


def build(db: Session, p: M.Project, *, strict: bool = False, today: date | None = None) -> Ctx:
    cat = catalog_map(db)
    info = ProjInfo(p.title, p.client, p.site, p.valid_until, frozenset(w for w in p.works.split(",") if w))
    params = to_params(p)
    buildings = [Building(b.id, b.name, b.floors, b.height, b.perimeter) for b in p.buildings]
    meas = [Meas(m.id, m.building_id, m.key, m.label, m.w, m.h, m.n, m.sign, m.jw, m.jd, m.source, m.verified, m.photo_id, m.note)
            for m in p.measurements if m.key in ALL_KEYS]
    lines = []
    for r in p.lines:
        c = cat.get(r.code)
        lines.append(Line(r.id, r.building_id, r.phase, r.code, r.name, r.spec, r.unit, r.unit_price, r.qty_key,
                          r.qty_manual, r.factor, r.cost_price, r.basis, r.section,
                          c.role if c else None, c.unit if c else None, c.pmin if c else None, c.pmax if c else None))
    photos = [PhotoInfo(x.id, x.building_id, x.part, x.face, tuple(x.tags), x.blur, x.brightness, x.width, x.height,
                        x.taken_at, x.ahash, x.name) for x in p.photos]
    est = calculate(params, lines, meas)
    ver = verify(params, lines, meas, est)
    findings = checks.run_checks(info, params, buildings, meas, est, photos, cat, strict=strict, today=today, verify_errors=ver)
    bname = {b.id: b.name for b in buildings} | {None: "全体"}
    return Ctx(p, info, params, buildings, meas, lines, photos, cat, est, ver, findings, bname)


def materials(ctx: Ctx):
    return takeoff(ctx.est, ctx.catalog, ctx.bname)


# ---- 発行(スナップショット) ----
def _canon(o) -> str:
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def snapshot(ctx: Ctx, number: int | None, ack: str = "", issued_at: datetime | None = None) -> dict:
    p, T = ctx.project, ctx.est.totals
    groups: dict = {}
    for c in ctx.est.lines:
        ln = c.line
        groups.setdefault(ln.building_id, []).append({
            "id": ln.id, "phase": ln.phase, "section": ln.section, "code": ln.code, "name": ln.name, "spec": ln.spec,
            "unit": ln.unit, "qty": str(c.qty), "price": ln.unit_price, "amount": c.amount, "basis": ln.basis})
    return {
        "number": number, "issued_at": issued_at.isoformat() if issued_at else None, "ack": ack,
        "project": {"code": p.code, "title": p.title, "client": p.client, "honorific": p.honorific, "site": p.site,
                    "valid_until": p.valid_until, "payment_terms": p.payment_terms, "remarks": p.remarks},
        "params": {"tax_rate": str(p.tax_rate), "round_line": p.round_line, "round_tax": p.round_tax,
                   "overhead_rate": str(p.overhead_rate), "mgmt_rate": str(p.mgmt_rate)},
        "buildings": [{"id": b.id, "name": b.name} for b in ctx.buildings],
        "groups": [{"building_id": bid, "building": ctx.bname.get(bid, "全体"), "lines": ls,
                    "subtotal": ctx.est.by_building.get(bid, 0)} for bid, ls in groups.items()],
        "sections": ctx.est.by_section, "phases": ctx.est.by_phase,
        "totals": {"direct": T.direct, "overhead": T.overhead, "mgmt": T.mgmt, "subtotal": T.subtotal,
                   "discount": T.discount, "taxable": T.taxable, "tax": T.tax, "total": T.total},
        "check_summary": checks.summarize(ctx.findings),
    }


def digest(snap: dict) -> str:
    body = {k: v for k, v in snap.items() if k not in ("issued_at",)}
    return hashlib.sha256(_canon(body).encode()).hexdigest()


class IssueError(Exception):
    pass


def issue(db: Session, p: M.Project, ack: str) -> M.Revision:
    ctx = build(db, p, strict=True)
    errs = [f for f in ctx.findings if f.sev == "error"]
    if errs:
        raise IssueError(f"エラーが{len(errs)}件あるため発行できません。先に修正してください")
    warns = [f for f in ctx.findings if f.sev == "warn"]
    if warns and not ack.strip():
        raise IssueError(f"注意が{len(warns)}件あります。確認した理由・対応を記入してください")
    number = (p.revisions[-1].number + 1) if p.revisions else 1
    now = M.now()
    snap = snapshot(ctx, number, ack.strip(), now)
    snap["warnings_acknowledged"] = [f"{f.code} {f.title}" for f in warns]
    rev = M.Revision(project_id=p.id, number=number, issued_at=now, total=ctx.est.totals.total,
                     sha256=digest(snap), snapshot=_canon(snap), ack=ack.strip())
    db.add(rev)
    db.commit()
    return rev


def rev_snapshot(rev: M.Revision) -> tuple[dict, bool]:
    snap = json.loads(rev.snapshot)
    return snap, digest(snap) == rev.sha256
