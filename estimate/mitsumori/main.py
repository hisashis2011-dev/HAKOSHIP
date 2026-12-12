import csv
import io
import json
import logging
import shutil
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote, urlencode, urlparse

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import ai, models as M, photos as photolib, service
from .catalog_data import DEFECT_TAGS, PHOTO_PARTS, SECTIONS, TEMPLATES
from .config import ALLOWED_HOSTS, COMPANY, MAX_UPLOAD_MB, PHOTO_DIR
from .db import Base, SessionLocal, engine, get_db
from .engine import checks
from .engine.domain import ALL_KEYS, DERIVED_KEYS, QTY_KEYS, WORKS
from .engine.money import MODE_LABEL, MODES, fmt_qty, fmt_yen, parse_dec

log = logging.getLogger("uvicorn.error")
HERE = Path(__file__).parent
app = FastAPI(title="見積書作成", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
tpl = Jinja2Templates(directory=HERE / "templates")
tpl.env.filters["yen"] = fmt_yen
tpl.env.filters["qty"] = lambda v: fmt_qty(Decimal(str(v)))
tpl.env.filters["pctin"] = lambda v: f"{(Decimal(str(v)) * 100).normalize():f}"  # 入力欄用: 0.10 -> "10", 0.075 -> "7.5"
tpl.env.filters["pct"] = lambda v: f"{Decimal(str(v)) * 100:.2f}".rstrip("0").rstrip(".") + "%"
tpl.env.globals.update(QTY_KEYS=QTY_KEYS, ALL_KEYS=ALL_KEYS, WORKS=WORKS, SECTIONS=SECTIONS, PHOTO_PARTS=PHOTO_PARTS,
                       DEFECT_TAGS=DEFECT_TAGS, MODE_LABEL=MODE_LABEL, TEMPLATES=TEMPLATES, COMPANY=COMPANY,
                       SEV_LABEL={"error": "エラー", "warn": "注意", "info": "参考"})

Base.metadata.create_all(engine)
with SessionLocal() as _db:
    service.seed_catalog(_db)


# ---------------------------------------------------------------- 共通
class UserError(Exception):
    pass


@app.exception_handler(UserError)
async def _user_error(request: Request, exc: UserError):
    return back(request, err=str(exc))


@app.middleware("http")
async def guard(request: Request, call_next):
    """ローカルアプリでも、悪意あるWebページからの操作(CSRF)やDNSリバインディングを防ぐ"""
    host_hdr = request.headers.get("host", "")
    host = (urlparse("//" + host_hdr).hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        return PlainTextResponse("このホスト名では利用できません(ALLOWED_HOSTS)", status_code=400)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        site = request.headers.get("sec-fetch-site")
        origin = request.headers.get("origin")
        if (site and site not in ("same-origin", "none")) or (origin and urlparse(origin).netloc.lower() != host_hdr.lower()):
            return PlainTextResponse("不正なリクエスト元です", status_code=403)
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"  # no-referrer だとブラウザが Origin: null を送り、自前のCSRF検査と戻り先判定が壊れる
    resp.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
    return resp


def back(request: Request, msg: str | None = None, err: str | None = None, anchor: str = "", to: str | None = None):
    path = to
    if not path:
        ref = request.headers.get("referer")
        path = urlparse(ref).path if ref else "/"
    q = {k: v for k, v in (("msg", msg), ("err", err)) if v}
    return RedirectResponse(path + ("?" + urlencode(q) if q else "") + (f"#{anchor}" if anchor else ""), status_code=303)


def render(request: Request, name: str, **ctx):
    ctx.update(msg=request.query_params.get("msg"), err=request.query_params.get("err"), ai_status=ai.status())
    if "c" in ctx and "sums" not in ctx:
        ctx["sums"] = checks.summarize(ctx["c"].findings)
    return tpl.TemplateResponse(request, name, ctx)


def dec(v, label, **kw) -> Decimal:
    try:
        return parse_dec(v, **kw)
    except ValueError as e:
        raise UserError(f"{label}: {e}")


def opt_dec(v, label, **kw):
    return None if v is None or str(v).strip() == "" else dec(v, label, **kw)


def price(v, label) -> int:
    return int(dec(v, label, places=0, hi=Decimal(100_000_000)))


def opt_price(v, label):
    return None if v is None or str(v).strip() == "" else price(v, label)


def pct(v, label, hi=Decimal(100)) -> Decimal:
    return dec(v, label, places=2, hi=hi) / 100


def text(v, n=200) -> str:
    return (v or "").replace("\r", "").strip()[:n]


def get_project(db: Session, pid: int) -> M.Project:
    p = db.get(M.Project, pid)
    if not p:
        raise UserError("案件が見つかりません")
    return p


def touch(p: M.Project):
    p.updated_at = M.now()


# ---------------------------------------------------------------- 案件
@app.get("/", response_class=HTMLResponse)
def index(request: Request, db: Session = Depends(get_db)):
    rows = []
    for p in db.scalars(select(M.Project).order_by(M.Project.updated_at.desc())):
        ctx = service.build(db, p)
        rows.append({"p": p, "total": ctx.est.totals.total, "sum": checks.summarize(ctx.findings), "rev": p.revisions[-1].number if p.revisions else 0})
    return render(request, "index.html", rows=rows, today=date.today().isoformat())


@app.post("/projects")
def create_project(request: Request, title: str = Form(""), client: str = Form(""), site: str = Form(""),
                   db: Session = Depends(get_db)):
    p = M.Project(title=text(title), client=text(client), site=text(site, 300),
                  valid_until=(date.today() + timedelta(days=30)).isoformat())
    db.add(p)
    db.flush()
    p.code = f"E{date.today():%y}-{p.id:04d}"
    db.add(M.Building(project_id=p.id, name="本体", floors=2))
    db.commit()
    return back(request, to=f"/p/{p.id}")


@app.get("/p/{pid}", response_class=HTMLResponse)
def overview(pid: int, request: Request, db: Session = Depends(get_db)):
    p = get_project(db, pid)
    ctx = service.build(db, p)
    return render(request, "overview.html", p=p, c=ctx, tab="overview", sums=checks.summarize(ctx.findings),
                  mats=service.materials(ctx))


@app.post("/p/{pid}/settings")
def settings(pid: int, request: Request, db: Session = Depends(get_db),
             title: str = Form(""), client: str = Form(""), honorific: str = Form("御中"), site: str = Form(""),
             valid_until: str = Form(""), payment_terms: str = Form(""), remarks: str = Form(""),
             works: list[str] = Form([]), scaffold_exempt: str = Form(""), tax_rate: str = Form("10"),
             round_line: str = Form("floor"), round_tax: str = Form("floor"), overhead_rate: str = Form("8"),
             mgmt_rate: str = Form("0"), discount: str = Form("0"), min_margin: str = Form("15")):
    p = get_project(db, pid)
    if round_line not in MODES or round_tax not in MODES:
        raise UserError("端数処理の指定が不正です")
    if valid_until.strip():
        try:
            date.fromisoformat(valid_until.strip())
        except ValueError:
            raise UserError("有効期限は YYYY-MM-DD で入力してください")
    p.title, p.client, p.honorific, p.site = text(title), text(client), text(honorific, 10), text(site, 300)
    p.valid_until, p.payment_terms, p.remarks = valid_until.strip(), text(payment_terms, 1000), text(remarks, 2000)
    p.works = ",".join(w for w in works if w in WORKS)
    p.scaffold_exempt = bool(scaffold_exempt)
    p.tax_rate, p.round_line, p.round_tax = pct(tax_rate, "消費税率", Decimal(30)), round_line, round_tax
    p.overhead_rate, p.mgmt_rate = pct(overhead_rate, "諸経費率", Decimal(50)), pct(mgmt_rate, "現場管理費率", Decimal(50))
    p.discount, p.min_margin = price(discount, "値引額"), pct(min_margin, "目標粗利率")
    touch(p)
    db.commit()
    return back(request, msg="保存しました")


@app.post("/p/{pid}/delete")
def delete_project(pid: int, request: Request, confirm: str = Form(""), db: Session = Depends(get_db)):
    p = get_project(db, pid)
    if confirm != p.code:
        raise UserError("確認のため案件番号を入力してください")
    db.delete(p)
    db.commit()
    shutil.rmtree(PHOTO_DIR / str(pid), ignore_errors=True)
    return back(request, msg="案件を削除しました", to="/")


# ---------------------------------------------------------------- 棟
@app.post("/p/{pid}/buildings")
def add_building(pid: int, request: Request, name: str = Form(...), floors: str = Form("2"),
                 height: str = Form(""), perimeter: str = Form(""), db: Session = Depends(get_db)):
    p = get_project(db, pid)
    if not text(name):
        raise UserError("棟名を入力してください")
    db.add(M.Building(project_id=p.id, name=text(name, 100), floors=int(dec(floors, "階数", lo=Decimal(1), hi=Decimal(100), places=0)),
                      height=opt_dec(height, "高さ", places=2), perimeter=opt_dec(perimeter, "外周長", places=2)))
    touch(p)
    db.commit()
    return back(request, msg="棟を追加しました")


@app.post("/p/{pid}/buildings/{bid}")
def update_building(pid: int, bid: int, request: Request, name: str = Form(...), floors: str = Form("2"),
                    height: str = Form(""), perimeter: str = Form(""), db: Session = Depends(get_db)):
    p = get_project(db, pid)
    b = db.get(M.Building, bid)
    if not b or b.project_id != p.id:
        raise UserError("棟が見つかりません")
    b.name = text(name, 100) or b.name
    b.floors = int(dec(floors, "階数", lo=Decimal(1), hi=Decimal(100), places=0))
    b.height, b.perimeter = opt_dec(height, "高さ", places=2), opt_dec(perimeter, "外周長", places=2)
    touch(p)
    db.commit()
    return back(request, msg="保存しました")


@app.post("/p/{pid}/buildings/{bid}/delete")
def delete_building(pid: int, bid: int, request: Request, db: Session = Depends(get_db)):
    p = get_project(db, pid)
    b = db.get(M.Building, bid)
    if not b or b.project_id != p.id:
        raise UserError("棟が見つかりません")
    if len(p.buildings) <= 1:
        raise UserError("最後の1棟は削除できません")
    db.delete(b)
    touch(p)
    db.commit()
    return back(request, msg="棟と、その計測・明細を削除しました")


# ---------------------------------------------------------------- 計測
def _meas_fields(key, label, w, h, n, sign, jw, jd, verified):
    if key not in QTY_KEYS:
        raise UserError("計測区分が不正です")
    kind = QTY_KEYS[key][2]
    f = {"key": key, "label": text(label, 100), "sign": -1 if sign == "-" else 1,
         "w": dec(w, "幅/長さ", places=3) if kind != "count" else Decimal(0),
         "h": dec(h, "高さ", places=3) if kind == "area" else Decimal(1),
         "n": dec(n or "1", "数量", places=3), "verified": bool(verified)}
    f["jw"] = opt_dec(jw, "目地幅", places=1) if key in ("SEAL_NEW", "SEAL_ADD") else None
    f["jd"] = opt_dec(jd, "目地深さ", places=1) if key in ("SEAL_NEW", "SEAL_ADD") else None
    return f


@app.get("/p/{pid}/measure", response_class=HTMLResponse)
def measure_page(pid: int, request: Request, db: Session = Depends(get_db)):
    p = get_project(db, pid)
    ctx = service.build(db, p)
    from .engine.calc import meas_value
    vals = {m.id: meas_value(m) for m in ctx.meas}
    return render(request, "measure.html", p=p, c=ctx, tab="measure", vals=vals, rows=p.measurements,
                  photos=p.photos, keys=QTY_KEYS)


@app.post("/p/{pid}/measure")
def add_measure(pid: int, request: Request, building_id: int = Form(...), key: str = Form(...), label: str = Form(""),
                w: str = Form(""), h: str = Form(""), n: str = Form("1"), sign: str = Form("+"),
                jw: str = Form(""), jd: str = Form(""), db: Session = Depends(get_db)):
    p = get_project(db, pid)
    b = db.get(M.Building, building_id)
    if not b or b.project_id != p.id:
        raise UserError("棟が不正です")
    db.add(M.Measurement(project_id=p.id, building_id=b.id, source="manual", **_meas_fields(key, label, w, h, n, sign, jw, jd, "1")))
    touch(p)
    db.commit()
    return back(request, msg="計測を追加しました")


@app.post("/p/{pid}/measure/{mid}")
def update_measure(pid: int, mid: int, request: Request, key: str = Form(...), label: str = Form(""), w: str = Form(""),
                   h: str = Form(""), n: str = Form("1"), sign: str = Form("+"), jw: str = Form(""), jd: str = Form(""),
                   verified: str = Form(""), db: Session = Depends(get_db)):
    p = get_project(db, pid)
    m = db.get(M.Measurement, mid)
    if not m or m.project_id != p.id:
        raise UserError("計測が見つかりません")
    for k, v in _meas_fields(key, label, w, h, n, sign, jw, jd, verified).items():
        setattr(m, k, v)
    touch(p)
    db.commit()
    return back(request, msg="保存しました", anchor=f"m{mid}")


@app.post("/p/{pid}/measure/{mid}/delete")
def delete_measure(pid: int, mid: int, request: Request, db: Session = Depends(get_db)):
    p = get_project(db, pid)
    m = db.get(M.Measurement, mid)
    if m and m.project_id == p.id:
        db.delete(m)
        touch(p)
        db.commit()
    return back(request, msg="削除しました")


# ---------------------------------------------------------------- 明細
@app.get("/p/{pid}/lines", response_class=HTMLResponse)
def lines_page(pid: int, request: Request, db: Session = Depends(get_db)):
    p = get_project(db, pid)
    ctx = service.build(db, p)
    byid = {c.line.id: c for c in ctx.est.lines}
    groups = [(b.id, b.name) for b in p.buildings] + [(None, "全体(共通)")]
    return render(request, "lines.html", p=p, c=ctx, tab="lines", byid=byid, rows=p.lines, groups=groups,
                  catalog=list(ctx.catalog.values()))


def _targets(p: M.Project, target: str):
    if target == "all":
        return [b.id for b in p.buildings]
    if target in ("", "none"):
        return [None]
    try:
        bid = int(target)
    except ValueError:
        raise UserError("追加先が不正です")
    if bid not in {b.id for b in p.buildings}:
        raise UserError("追加先の棟が不正です")
    return [bid]


def _next_sort(p):
    return (max((l.sort for l in p.lines), default=0) // 10 + 1) * 10


@app.post("/p/{pid}/lines/add")
def add_lines(pid: int, request: Request, code: str = Form(""), template: str = Form(""), target: str = Form("all"),
              phase: str = Form(""), db: Session = Depends(get_db)):
    p = get_project(db, pid)
    cat = service.catalog_map(db)
    if template:
        t = TEMPLATES.get(template)
        if not t:
            raise UserError("テンプレートが不正です")
        codes = t["codes"]
    elif code in cat:
        codes = [code]
    else:
        raise UserError("追加する項目を選んでください")
    n = 0
    exist = {(l.building_id, l.phase, l.code) for l in p.lines}
    for bid in _targets(p, target):
        # 「全棟」展開のとき、計測連動しない項目(運搬費・廃材処分など)は全体に1行だけ追加する
        for cd in codes:
            c = cat.get(cd)
            if not c:
                continue
            tb = bid if (c.qty_key is not None or target != "all") else None
            if (tb, phase.strip(), cd) in exist:
                continue
            exist.add((tb, phase.strip(), cd))
            db.add(M.LineItem(project_id=p.id, building_id=tb, phase=text(phase, 30), code=c.code, section=c.section,
                              name=c.name, spec=c.spec, unit=c.unit, unit_price=c.price, qty_key=c.qty_key,
                              qty_manual=Decimal(1) if c.qty_key is None else None, factor=c.factor, sort=_next_sort(p) + n))
            n += 1
    touch(p)
    db.commit()
    return back(request, msg=f"{n}行を追加しました(既にある項目は追加していません)")


@app.post("/p/{pid}/lines/free")
def add_free_line(pid: int, request: Request, name: str = Form(...), unit: str = Form("式"), unit_price: str = Form("0"),
                  qty: str = Form("1"), target: str = Form("none"), phase: str = Form(""), basis: str = Form(""),
                  section: str = Form("共通・その他"), db: Session = Depends(get_db)):
    p = get_project(db, pid)
    bid = _targets(p, target)[0]
    db.add(M.LineItem(project_id=p.id, building_id=bid, phase=text(phase, 30), code="FREE",
                      section=section if section in SECTIONS else "共通・その他", name=text(name) or "(名称なし)", unit=text(unit, 10) or "式",
                      unit_price=price(unit_price, "単価"), qty_manual=dec(qty, "数量", places=3), basis=text(basis, 300), sort=_next_sort(p)))
    touch(p)
    db.commit()
    return back(request, msg="自由入力行を追加しました")


@app.post("/p/{pid}/lines/{lid}")
def update_line(pid: int, lid: int, request: Request, name: str = Form(...), spec: str = Form(""), unit: str = Form(...),
                unit_price: str = Form(...), cost_price: str = Form(""), qty_key: str = Form(""), qty_manual: str = Form(""),
                factor: str = Form("1"), phase: str = Form(""), basis: str = Form(""), db: Session = Depends(get_db)):
    p = get_project(db, pid)
    ln = db.get(M.LineItem, lid)
    if not ln or ln.project_id != p.id:
        raise UserError("明細が見つかりません")
    if qty_key and qty_key not in ALL_KEYS:
        raise UserError("数量の連動先が不正です")
    ln.name, ln.spec, ln.unit, ln.phase, ln.basis = text(name) or ln.name, text(spec), text(unit, 10) or ln.unit, text(phase, 30), text(basis, 300)
    ln.unit_price, ln.cost_price = price(unit_price, "単価"), opt_price(cost_price, "原価単価")
    ln.qty_key = qty_key or None
    ln.qty_manual = None if qty_key else dec(qty_manual or "0", "数量", places=3)
    ln.factor = dec(factor or "1", "係数", places=3)
    touch(p)
    db.commit()
    return back(request, msg="保存しました", anchor=f"l{lid}")


@app.post("/p/{pid}/lines/{lid}/delete")
def delete_line(pid: int, lid: int, request: Request, db: Session = Depends(get_db)):
    p = get_project(db, pid)
    ln = db.get(M.LineItem, lid)
    if ln and ln.project_id == p.id:
        db.delete(ln)
        touch(p)
        db.commit()
    return back(request, msg="削除しました")


def _csv_safe(v) -> str:
    s = str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


@app.get("/p/{pid}/lines.csv")
def lines_csv(pid: int, db: Session = Depends(get_db)):
    p = get_project(db, pid)
    ctx = service.build(db, p)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["棟", "工区", "区分", "コード", "名称", "仕様", "数量", "単位", "単価", "金額", "数量の出所"])
    for c in ctx.est.lines:
        ln = c.line
        src = ("計測:" + ALL_KEYS[ln.qty_key][0]) if ln.qty_key else "手入力"
        w.writerow([_csv_safe(x) for x in (ctx.bname.get(ln.building_id), ln.phase, ln.section, ln.code, ln.name, ln.spec,
                                           c.qty, ln.unit, ln.unit_price, c.amount, src)])
    T = ctx.est.totals
    for label, v in (("直接工事費", T.direct), ("諸経費", T.overhead), ("現場管理費", T.mgmt), ("値引", -T.discount),
                     ("消費税", T.tax), ("合計(税込)", T.total)):
        w.writerow(["", "", "", "", label, "", "", "", "", v, ""])
    return Response(("﻿" + buf.getvalue()).encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(p.code)}-meisai.csv"})


# ---------------------------------------------------------------- 写真
def _pdir(pid: int) -> Path:
    d = PHOTO_DIR / str(pid)
    d.mkdir(parents=True, exist_ok=True)
    return d


@app.get("/p/{pid}/photos", response_class=HTMLResponse)
def photos_page(pid: int, request: Request, db: Session = Depends(get_db)):
    p = get_project(db, pid)
    ctx = service.build(db, p)
    return render(request, "photos.html", p=p, c=ctx, tab="photos", photos=p.photos)


@app.post("/p/{pid}/photos")
async def upload_photos(pid: int, request: Request, files: list[UploadFile] = File(...), building_id: str = Form(""),
                        part: str = Form(""), db: Session = Depends(get_db)):
    p = get_project(db, pid)
    bid = int(building_id) if building_id.isdigit() and int(building_id) in {b.id for b in p.buildings} else None
    have = {x.sha256 for x in p.photos}
    added, skipped, failed = 0, 0, []
    for f in files:
        data = await f.read(MAX_UPLOAD_MB * 1024 * 1024 + 1)
        if not data:
            continue
        if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
            failed.append(f"{f.filename}(大きすぎます)")
            continue
        try:
            a = photolib.analyze(data)
        except photolib.PhotoError as ex:
            failed.append(f"{f.filename}({ex})")
            continue
        if a["sha256"] in have:
            skipped += 1
            continue
        have.add(a["sha256"])
        ph = M.Photo(project_id=p.id, building_id=bid, name=text(f.filename, 200), sha256=a["sha256"], ahash=a["ahash"],
                     taken_at=a["taken_at"], width=a["width"], height=a["height"], blur=a["blur"], brightness=a["brightness"],
                     part=part if part in PHOTO_PARTS else "", tags_json="[]")
        db.add(ph)
        db.flush()
        d = _pdir(p.id)
        (d / f"{ph.id}.jpg").write_bytes(a["jpeg"])
        (d / f"{ph.id}_t.jpg").write_bytes(a["thumb"])
        added += 1
    touch(p)
    db.commit()
    msg = f"{added}枚を登録" + (f"(同じ写真{skipped}枚はスキップ)" if skipped else "")
    return back(request, msg=msg if not failed else None, err=("読み込めなかった写真: " + "、".join(failed)) if failed else None)


def _photo(db: Session, photo_id: int) -> M.Photo:
    ph = db.get(M.Photo, photo_id)
    if not ph:
        raise UserError("写真が見つかりません")
    return ph


@app.get("/photo/{photo_id}/img")
def photo_img(photo_id: int, thumb: int = 0, db: Session = Depends(get_db)):
    ph = _photo(db, photo_id)
    f = _pdir(ph.project_id) / (f"{ph.id}_t.jpg" if thumb else f"{ph.id}.jpg")
    if not f.exists():
        return PlainTextResponse("not found", status_code=404)
    return FileResponse(f, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/photo/{photo_id}", response_class=HTMLResponse)
def photo_page(photo_id: int, request: Request, db: Session = Depends(get_db)):
    ph = _photo(db, photo_id)
    p = get_project(db, ph.project_id)
    ctx = service.build(db, p)
    ai_res = json.loads(ph.ai_json) if ph.ai_json else None
    finds = [f for f in ctx.findings if f.target == ("photo", ph.id)]
    return render(request, "photo.html", p=p, c=ctx, tab="photos", ph=ph, ai_res=ai_res, finds=finds,
                  keys={k: v for k, v in QTY_KEYS.items() if v[2] in ("area", "length")})


@app.post("/photo/{photo_id}")
def update_photo(photo_id: int, request: Request, building_id: str = Form(""), part: str = Form(""), face: str = Form(""),
                 tags: list[str] = Form([]), note: str = Form(""), db: Session = Depends(get_db)):
    ph = _photo(db, photo_id)
    p = get_project(db, ph.project_id)
    ph.building_id = int(building_id) if building_id.isdigit() and int(building_id) in {b.id for b in p.buildings} else None
    ph.part = part if part in PHOTO_PARTS else ""
    ph.face, ph.note = text(face, 50), text(note, 300)
    ph.tags_json = json.dumps([t for t in tags if t in DEFECT_TAGS], ensure_ascii=False)
    touch(p)
    db.commit()
    return back(request, msg="保存しました")


@app.post("/photo/{photo_id}/delete")
def delete_photo(photo_id: int, request: Request, db: Session = Depends(get_db)):
    ph = _photo(db, photo_id)
    p = get_project(db, ph.project_id)
    for suffix in (".jpg", "_t.jpg"):
        (_pdir(p.id) / f"{ph.id}{suffix}").unlink(missing_ok=True)
    db.delete(ph)
    touch(p)
    db.commit()
    return back(request, msg="写真を削除しました", to=f"/p/{p.id}/photos")


@app.post("/photo/{photo_id}/ai")
def photo_ai(photo_id: int, request: Request, db: Session = Depends(get_db)):
    ph = _photo(db, photo_id)
    try:
        res = ai.classify_photo((_pdir(ph.project_id) / f"{ph.id}.jpg").read_bytes())
    except ai.AIError as ex:
        raise UserError(str(ex))
    ph.ai_json = json.dumps(res, ensure_ascii=False)
    db.commit()
    return back(request, msg="AIの判定候補を表示しました(採用するかは確認して決めてください)")


@app.post("/photo/{photo_id}/ai/apply")
def photo_ai_apply(photo_id: int, request: Request, db: Session = Depends(get_db)):
    ph = _photo(db, photo_id)
    res = json.loads(ph.ai_json or "{}")
    if res.get("part") in PHOTO_PARTS and not ph.part:
        ph.part = res["part"]
    ph.tags_json = json.dumps(list(dict.fromkeys(ph.tags + [t for t in res.get("tags", []) if t in DEFECT_TAGS])), ensure_ascii=False)
    db.commit()
    return back(request, msg="AI候補を採用しました")


@app.post("/photo/{photo_id}/measure")
def photo_measure(photo_id: int, request: Request, building_id: int = Form(...), key: str = Form(...), label: str = Form(""),
                  value: str = Form(...), basis: str = Form(""), db: Session = Depends(get_db)):
    """写真上で測った長さ/面積を「参考値(未確認)」として計測に登録する"""
    ph = _photo(db, photo_id)
    p = get_project(db, ph.project_id)
    b = db.get(M.Building, building_id)
    if not b or b.project_id != p.id or key not in QTY_KEYS or QTY_KEYS[key][2] not in ("area", "length"):
        raise UserError("登録先が不正です")
    v = dec(value, "測定値", places=3, lo=Decimal("0.001"))
    db.add(M.Measurement(project_id=p.id, building_id=b.id, key=key, label=text(label, 100), w=v, h=Decimal(1), n=Decimal(1),
                         sign=1, source="photo", verified=False, photo_id=ph.id, note=text(basis, 300)))
    touch(p)
    db.commit()
    return back(request, msg="写真計測を「未確認」として計測に追加しました。現地で実測確認してください", to=f"/p/{p.id}/measure")


# ---------------------------------------------------------------- チェック・発行
@app.get("/p/{pid}/checks", response_class=HTMLResponse)
def checks_page(pid: int, request: Request, db: Session = Depends(get_db)):
    p = get_project(db, pid)
    ctx = service.build(db, p, strict=True)
    ai_items = None
    return render(request, "checks.html", p=p, c=ctx, tab="checks", sums=checks.summarize(ctx.findings),
                  ai_items=ai_items, mats=service.materials(ctx))


@app.post("/p/{pid}/ai-review", response_class=HTMLResponse)
def ai_review(pid: int, request: Request, db: Session = Depends(get_db)):
    p = get_project(db, pid)
    ctx = service.build(db, p, strict=True)
    try:
        items = ai.review_estimate(ctx)
    except ai.AIError as ex:
        raise UserError(str(ex))
    return render(request, "checks.html", p=p, c=ctx, tab="checks", sums=checks.summarize(ctx.findings),
                  ai_items=items, mats=service.materials(ctx))


@app.get("/p/{pid}/preview", response_class=HTMLResponse)
def preview(pid: int, request: Request, db: Session = Depends(get_db)):
    p = get_project(db, pid)
    ctx = service.build(db, p, strict=True)
    return render(request, "print.html", snap=service.snapshot(ctx, None), draft=True, intact=True, p=p, sums=checks.summarize(ctx.findings))


@app.post("/p/{pid}/issue")
def issue(pid: int, request: Request, ack: str = Form(""), db: Session = Depends(get_db)):
    p = get_project(db, pid)
    try:
        rev = service.issue(db, p, text(ack, 2000))
    except service.IssueError as ex:
        raise UserError(str(ex))
    return back(request, msg=f"第{rev.number}版を発行しました(改ざん検知ハッシュ付き)", to=f"/p/{p.id}/rev/{rev.number}")


@app.get("/p/{pid}/rev/{number}", response_class=HTMLResponse)
def revision(pid: int, number: int, request: Request, db: Session = Depends(get_db)):
    p = get_project(db, pid)
    rev = next((r for r in p.revisions if r.number == number), None)
    if not rev:
        raise UserError("版が見つかりません")
    snap, intact = service.rev_snapshot(rev)
    return render(request, "print.html", snap=snap, draft=False, intact=intact, p=p, rev=rev, sums=snap.get("check_summary", {}))


# ---------------------------------------------------------------- 単価マスタ
CAT_COLS = ["code", "work", "section", "name", "spec", "unit", "price", "pmin", "pmax", "role", "qty_key", "factor", "coverage", "pack_kg"]


@app.get("/catalog", response_class=HTMLResponse)
def catalog_page(request: Request, db: Session = Depends(get_db)):
    rows = db.scalars(select(M.CatalogRow).order_by(M.CatalogRow.code)).all()
    return render(request, "catalog.html", rows=rows, tab="catalog", p=None)


@app.post("/catalog/{code}")
def catalog_update(code: str, request: Request, name: str = Form(...), spec: str = Form(""), unit: str = Form(...),
                   price_: str = Form(..., alias="price"), pmin: str = Form(...), pmax: str = Form(...), db: Session = Depends(get_db)):
    r = db.get(M.CatalogRow, code)
    if not r:
        raise UserError("項目が見つかりません")
    lo, hi, pr = price(pmin, "下限"), price(pmax, "上限"), price(price_, "単価")
    if lo > hi:
        raise UserError("下限が上限を超えています")
    r.name, r.spec, r.unit, r.price, r.pmin, r.pmax = text(name), text(spec), text(unit, 10), pr, lo, hi
    db.commit()
    return back(request, msg="保存しました(既存の見積明細の単価は変わりません)", anchor=f"c{code}")


@app.get("/catalog.csv")
def catalog_csv(db: Session = Depends(get_db)):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CAT_COLS)
    for r in db.scalars(select(M.CatalogRow).order_by(M.CatalogRow.code)):
        w.writerow([_csv_safe(getattr(r, c) if getattr(r, c) is not None else "") for c in CAT_COLS])
    return Response(("﻿" + buf.getvalue()).encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=tanka-master.csv"})


@app.post("/catalog-import")
async def catalog_import(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)):
    """単価マスタのCSV取込(code で上書き/追加)。1行でも不正なら全体を取り込まない"""
    raw = (await file.read(2_000_000)).decode("utf-8-sig", errors="replace")
    rd = csv.DictReader(io.StringIO(raw))
    if not rd.fieldnames or not {"code", "name", "unit", "price", "pmin", "pmax", "section", "work"} <= set(rd.fieldnames):
        raise UserError("列が不足しています。『単価CSV出力』の形式で作成してください")
    items = []
    for i, row in enumerate(rd, start=2):
        try:
            code = text(row["code"], 20)
            if not code:
                raise ValueError("code が空です")
            qk = text(row.get("qty_key"), 20) or None
            if qk and qk not in ALL_KEYS:
                raise ValueError(f"qty_key が不正: {qk}")
            lo, hi = price(row["pmin"], "下限"), price(row["pmax"], "上限")
            if lo > hi:
                raise ValueError("下限>上限")
            items.append(dict(code=code, work=text(row["work"], 20), section=text(row["section"], 30), name=text(row["name"]),
                              spec=text(row.get("spec")), unit=text(row["unit"], 10), price=price(row["price"], "単価"), pmin=lo, pmax=hi,
                              role=text(row.get("role"), 30) or None, qty_key=qk,
                              factor=dec(row.get("factor") or "1", "係数", places=3),
                              coverage=opt_dec(row.get("coverage"), "塗布量", places=3), pack_kg=opt_dec(row.get("pack_kg"), "缶容量", places=2)))
        except (ValueError, UserError) as ex:
            raise UserError(f"{i}行目: {ex}(取り込みは行われていません)")
    for it in items:
        r = db.get(M.CatalogRow, it["code"])
        if r:
            for k, v in it.items():
                setattr(r, k, v)
        else:
            db.add(M.CatalogRow(**it))
    db.commit()
    return back(request, msg=f"{len(items)}件を取り込みました")
