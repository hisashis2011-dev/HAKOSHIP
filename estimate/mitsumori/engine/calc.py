"""見積計算エンジン(本体: Decimal)と、独立実装による照合(verify: Fraction)

数量は「計測」から導出し、明細の数量を手で打ち直さない。
金額は 明細: round(数量×単価) → 諸経費・現場管理費: round(直接工事費×率) → 値引 → 消費税 の順。
各集計(棟別・工種別・工区別)は明細金額(整数円)の単純合算なので、必ず合計と一致する。
"""
from decimal import Decimal

from .domain import (CLine, DERIVED_SUM, Estimate, Line, Meas, Params, Totals, QTY_KEYS)
from .money import (D, ceil_frac, ceil_int, frac, q2, q2_frac, round_frac, yen)

SEAL_LOSS = Decimal("0.10")        # シーリング材のロス率
SEAL_CART_ML = Decimal("330")      # 1本あたり容量(ml)
_SEAL_LOSS_F, _SEAL_CART_F = frac("0.10"), frac("330")


def meas_value(m: Meas) -> Decimal:
    """計測1行の値(正の大きさ。小数第2位に丸め済み)。符号は m.sign で別に扱う"""
    kind = QTY_KEYS[m.key][2]
    if kind == "area":
        raw = m.w * m.h * m.n
    elif kind == "length":
        raw = m.w * m.n
    else:
        raw = m.n
    return q2(raw)


def qty_table(meas: list[Meas]) -> dict:
    """(building_id, key) -> (加算計, 控除計, 正味)。SEAL_CART は目地寸法から導出"""
    t: dict = {}
    seal_ml: dict = {}
    for m in meas:
        v = meas_value(m)
        add, ded, _ = t.get((m.building_id, m.key), (Decimal(0), Decimal(0), Decimal(0)))
        if m.sign >= 0:
            add += v
        else:
            ded += v
        t[(m.building_id, m.key)] = (add, ded, add - ded)
        if m.key in ("SEAL_NEW", "SEAL_ADD") and m.sign >= 0 and m.jw and m.jd:
            seal_ml[m.building_id] = seal_ml.get(m.building_id, Decimal(0)) + v * m.jw * m.jd
    for bid, ml in seal_ml.items():
        c = Decimal(ceil_int(ml * (1 + SEAL_LOSS) / SEAL_CART_ML))
        t[(bid, "SEAL_CART")] = (c, Decimal(0), c)
    for bid in {b for (b, _k) in list(t)}:
        for dk, parts in DERIVED_SUM.items():
            s = sum((max(t.get((bid, p), (0, 0, Decimal(0)))[2], Decimal(0)) for p in parts), Decimal(0))
            if s > 0:
                t[(bid, dk)] = (s, Decimal(0), s)
    return t


def net_qty(table: dict, building_id: int | None, key: str) -> Decimal:
    """building_id=None は全棟合計。負の正味は 0 として扱い、別途エラーで知らせる"""
    if building_id is None:
        s = sum((v[2] for (b, k), v in table.items() if k == key), Decimal(0))
    else:
        s = table.get((building_id, key), (0, 0, Decimal(0)))[2]
    return s if s > 0 else Decimal(0)


def line_qty(line: Line, table: dict) -> Decimal:
    if line.qty_key:
        base = net_qty(table, line.building_id, line.qty_key)
    else:
        base = line.qty_manual if line.qty_manual is not None else Decimal(0)
    return q2(base * line.factor)


def calculate(params: Params, lines: list[Line], meas: list[Meas]) -> Estimate:
    table = qty_table(meas)
    clines: list[CLine] = []
    for ln in lines:
        qty = line_qty(ln, table)
        amount = yen(qty * D(ln.unit_price), params.round_line)
        cost = yen(qty * D(ln.cost_price), params.round_line) if ln.cost_price is not None else None
        clines.append(CLine(ln, qty, amount, cost))
    direct = sum(c.amount for c in clines)
    overhead = yen(D(direct) * params.overhead_rate, params.round_line)
    mgmt = yen(D(direct) * params.mgmt_rate, params.round_line)
    subtotal = direct + overhead + mgmt
    discount = min(max(params.discount, 0), subtotal)
    taxable = subtotal - discount
    tax = yen(D(taxable) * params.tax_rate, params.round_tax)
    total = taxable + tax
    costs = [c.cost for c in clines]
    complete = bool(clines) and all(c is not None for c in costs)
    cost_total = sum(c for c in costs if c is not None) if clines else None
    margin = None
    if complete and direct > 0:
        # 粗利率 = (直接工事費 − 原価) / 直接工事費(諸経費・値引前の工事部分で評価)
        margin = (D(direct) - D(cost_total)) / D(direct)
    totals = Totals(direct, overhead, mgmt, subtotal, discount, taxable, tax, total,
                    cost_total, complete, margin)
    by_b, by_s, by_p = {}, {}, {}
    for c in clines:
        by_b[c.line.building_id] = by_b.get(c.line.building_id, 0) + c.amount
        by_s[c.line.section] = by_s.get(c.line.section, 0) + c.amount
        by_p[c.line.phase] = by_p.get(c.line.phase, 0) + c.amount
    return Estimate(clines, totals, by_b, by_s, by_p, table)


# ---------------------------------------------------------------------------
class CalcMismatch(Exception):
    pass


def verify(params: Params, lines: list[Line], meas: list[Meas], est: Estimate) -> list[str]:
    """Decimal を使わず Fraction+整数演算で最初から再計算し、本体の結果と突き合わせる。
    不一致があれば説明文のリストを返す(空なら完全一致)"""
    bad: list[str] = []
    # 1) 計測値
    t: dict = {}
    seal_ml: dict = {}
    for m in meas:
        kind = QTY_KEYS[m.key][2]
        fw, fh, fn = frac(m.w), frac(m.h), frac(m.n)
        raw = fw * fh * fn if kind == "area" else (fw * fn if kind == "length" else fn)
        v = q2_frac(raw)
        a, d = t.get((m.building_id, m.key), (frac(0), frac(0)))
        a, d = (a + v, d) if m.sign >= 0 else (a, d + v)
        t[(m.building_id, m.key)] = (a, d)
        if m.key in ("SEAL_NEW", "SEAL_ADD") and m.sign >= 0 and m.jw and m.jd:
            seal_ml[m.building_id] = seal_ml.get(m.building_id, frac(0)) + v * frac(m.jw) * frac(m.jd)
    for bid, ml in seal_ml.items():
        c = frac(ceil_frac(ml * (1 + _SEAL_LOSS_F) / _SEAL_CART_F))
        t[(bid, "SEAL_CART")] = (c, frac(0))
    for bid in {b for (b, _k) in list(t)}:
        for dk, parts in DERIVED_SUM.items():
            s = sum((max(t.get((bid, p), (frac(0), frac(0)))[0] - t.get((bid, p), (frac(0), frac(0)))[1], frac(0))
                     for p in parts), frac(0))
            if s > 0:
                t[(bid, dk)] = (s, frac(0))

    def net(bid, key):
        if bid is None:
            s = sum((a - d for (b, k), (a, d) in t.items() if k == key), frac(0))
        else:
            a, d = t.get((bid, key), (frac(0), frac(0)))
            s = a - d
        return s if s > 0 else frac(0)

    # 2) 明細
    direct = 0
    for c in est.lines:
        ln = c.line
        base = net(ln.building_id, ln.qty_key) if ln.qty_key else (frac(ln.qty_manual) if ln.qty_manual is not None else frac(0))
        qty = q2_frac(base * frac(ln.factor))
        if qty != frac(c.qty):
            bad.append(f"明細#{ln.id} 数量 本体={c.qty} 照合={float(qty)}")
        amount = round_frac(qty * ln.unit_price, params.round_line)
        if amount != c.amount:
            bad.append(f"明細#{ln.id} 金額 本体={c.amount} 照合={amount}")
        direct += amount
    # 3) 集計
    over = round_frac(frac(direct) * frac(params.overhead_rate), params.round_line)
    mg = round_frac(frac(direct) * frac(params.mgmt_rate), params.round_line)
    sub = direct + over + mg
    disc = min(max(params.discount, 0), sub)
    taxable = sub - disc
    tax = round_frac(frac(taxable) * frac(params.tax_rate), params.round_tax)
    total = taxable + tax
    T = est.totals
    for name, mine, ref in (("直接工事費", T.direct, direct), ("諸経費", T.overhead, over),
                            ("現場管理費", T.mgmt, mg), ("小計", T.subtotal, sub), ("値引", T.discount, disc),
                            ("課税対象", T.taxable, taxable), ("消費税", T.tax, tax), ("合計", T.total, total)):
        if mine != ref:
            bad.append(f"{name} 本体={mine} 照合={ref}")
    # 4) 内訳の合算が合計と一致(棟別・工種別・工区別)
    for label, d in (("棟別", est.by_building), ("工種別", est.by_section), ("工区別", est.by_phase)):
        if sum(d.values()) != T.direct:
            bad.append(f"{label}の合算 {sum(d.values())} ≠ 直接工事費 {T.direct}")
    return bad
