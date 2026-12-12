from datetime import date
from decimal import Decimal as D

from mitsumori.catalog_data import CAT_BY_CODE
from mitsumori.engine import checks
from mitsumori.engine.calc import calculate, verify
from mitsumori.engine.domain import Building, Line, Meas, Params, PhotoInfo, ProjInfo

FULL_INFO = ProjInfo("工事", "お客様", "東京都", "2030-01-01", frozenset({"塗装"}))


def line(i, code, bid=1, qty=None, price=None, **kw):
    c = CAT_BY_CODE[code]
    return Line(i, bid, kw.pop("phase", ""), code, c.name, c.spec, kw.pop("unit", c.unit), price if price is not None else c.price,
                kw.pop("qty_key", c.qty_key if qty is None else None),
                D(str(qty)) if qty is not None else (D(1) if c.qty_key is None else None),
                D(str(kw.pop("factor", 1))), kw.pop("cost", None), kw.pop("basis", ""), c.section, c.role, c.unit, c.pmin, c.pmax)


def meas(i, key, w, h=1, n=1, sign=1, bid=1, label="", **kw):
    return Meas(i, bid, key, label, D(str(w)), D(str(h)), D(str(n)), sign, kw.get("jw"), kw.get("jd"),
                kw.get("source", "manual"), kw.get("verified", True), kw.get("photo_id"))


def run(lines, ms, buildings=None, params=None, photos=(), info=FULL_INFO, strict=False, today=date(2026, 6, 1)):
    from mitsumori.catalog_data import CATALOG
    buildings = buildings or [Building(1, "本体", 2, D("7"), D("40"))]
    params = params or Params()
    est = calculate(params, lines, ms)
    ver = verify(params, lines, ms, est)
    f = checks.run_checks(info, params, buildings, ms, est, list(photos), {c.code: c for c in CATALOG},
                          strict=strict, today=today, verify_errors=ver)
    return est, ver, f


def has(findings, code, sev=None, text=None):
    return any(f.code == code and (sev is None or f.sev == sev) and (text is None or text in f.title) for f in findings)


def photo(i, tags=(), part="外壁", face="", bid=1, **kw):
    return PhotoInfo(i, bid, part, face, tuple(tags), kw.get("blur", 300.0), kw.get("brightness", 130.0), kw.get("w", 2000),
                     kw.get("h", 1500), kw.get("taken_at"), kw.get("ahash"), kw.get("name", f"p{i}"))
