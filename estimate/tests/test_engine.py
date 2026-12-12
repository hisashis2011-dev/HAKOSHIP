import random
from decimal import Decimal as D

import pytest

from mitsumori.engine.calc import calculate, qty_table, verify
from mitsumori.engine.domain import Params
from mitsumori.engine.money import D as toD, parse_dec, q2, yen
from helpers import line, meas, run


# ---------------- 金額・数量の基本 ----------------
def test_float_is_rejected():
    with pytest.raises(TypeError):
        toD(0.1)


@pytest.mark.parametrize("raw,expect", [("１２３", "123"), ("1,234.5", "1234.5"), (" 10 ", "10"), ("０．５", "0.5")])
def test_parse_dec_accepts_fullwidth_and_commas(raw, expect):
    assert parse_dec(raw) == D(expect)


@pytest.mark.parametrize("raw", ["", "abc", "1e3", "--1", "-5", "1.23456", "99999999999"])
def test_parse_dec_rejects_bad_input(raw):
    with pytest.raises(ValueError):
        parse_dec(raw)


def test_rounding_modes():
    assert yen(D("100.5"), "floor") == 100 and yen(D("100.5"), "round") == 101 and yen(D("100.1"), "ceil") == 101
    assert q2(D("1.005")) == D("1.01") and q2(D("1.004")) == D("1.00")  # 四捨五入(銀行丸めではない)


# ---------------- 計測 → 数量 ----------------
def test_measurement_rows_are_rounded_then_summed():
    ms = [meas(1, "WALL", "3.333", "3.333"), meas(2, "WALL", "3.333", "3.333")]  # 各11.108889 -> 11.11
    assert qty_table(ms)[(1, "WALL")][2] == D("22.22")  # 22.217778 ではなく、表示どおりの 11.11+11.11


def test_deduction_and_negative_net_clamped_to_zero():
    ms = [meas(1, "WALL", 10, 5), meas(2, "WALL", 4, 5, sign=-1), meas(3, "WALL", 8, 5, sign=-1)]
    est, ver, f = run([line(1, "PT01")], ms)
    assert est.lines[0].qty == 0 and est.lines[0].amount == 0
    assert any(x.code == "B04" and x.sev == "error" for x in f)
    assert ver == []


def test_derived_keys():
    ms = [meas(1, "SEAL_NEW", 100, jw=10, jd=8), meas(2, "SEAL_ADD", 50),
          meas(3, "WP_FLAT", 10, 10), meas(4, "WP_RISE", 40, "0.5")]
    t = qty_table(ms)
    # 100m x 10mm x 8mm = 8,000ml → ロス10% 8,800ml ÷ 330 = 26.67 → 27本(増し打ちは目地寸法なし=算入しない)
    assert t[(1, "SEAL_CART")][2] == D(27)
    assert t[(1, "SEAL_ALL")][2] == D(150) and t[(1, "WP_ALL")][2] == D(120)


# ---------------- 金額の積み上げ ----------------
def test_totals_flow_and_rounding():
    ms = [meas(1, "WALL", 10, "5.5")]  # 55.00
    ls = [line(1, "PT01", price=333), line(2, "CM01")]
    p = Params(overhead_rate=D("0.08"), discount=1000, round_line="floor", round_tax="round")
    est = calculate(p, ls, ms)
    t = est.totals
    assert est.lines[0].amount == 18315  # 55 × 333
    assert t.direct == 18315 + 50000
    assert t.overhead == int(D(t.direct) * D("0.08"))  # 切捨て
    assert t.subtotal == t.direct + t.overhead and t.taxable == t.subtotal - 1000
    assert t.tax == yen(D(t.taxable) * D("0.10"), "round") and t.total == t.taxable + t.tax
    assert sum(est.by_building.values()) == sum(est.by_section.values()) == sum(est.by_phase.values()) == t.direct


def test_discount_is_capped_at_subtotal_and_flagged():
    est, ver, f = run([line(1, "CM01")], [], params=Params(discount=10**7))
    assert est.totals.taxable == 0 and est.totals.total == 0
    assert any(x.code == "A08" and x.sev == "error" for x in f)


def test_manual_quantity_line():
    est = calculate(Params(), [line(1, "CM01", qty="2.5")], [])
    assert est.lines[0].qty == D("2.50") and est.lines[0].amount == 125000


# ---------------- 独立実装による照合 ----------------
def test_independent_verifier_matches_on_random_inputs():
    rnd = random.Random(20260612)
    codes = ["PT01", "PT02", "PR01", "SL04", "SL02", "WP03", "WP04", "WP08", "SC01", "SC03", "CM01", "SL06"]
    keys = ["WALL", "SEAL_NEW", "SEAL_ADD", "WP_FLAT", "WP_RISE", "SCAFFOLD", "STAIR", "VENT"]
    for case in range(400):
        ms = []
        for i in range(rnd.randint(1, 10)):
            k = rnd.choice(keys)
            ms.append(meas(i + 1, k, f"{rnd.uniform(0.1, 60):.3f}", f"{rnd.uniform(0.1, 20):.3f}", rnd.randint(1, 9),
                           sign=rnd.choice([1, 1, 1, -1]), bid=rnd.choice([1, 2]),
                           jw=D(rnd.randint(5, 20)), jd=D(rnd.randint(5, 15))))
        ls = [line(i + 1, rnd.choice(codes), bid=rnd.choice([1, 2, None]), price=rnd.randint(1, 20000),
                   phase=rnd.choice(["", "第1期"]), factor=rnd.choice([1, "1.05", "0.5"])) for i in range(rnd.randint(1, 12))]
        p = Params(overhead_rate=D(rnd.randint(0, 20)) / 100, mgmt_rate=D(rnd.randint(0, 5)) / 100, discount=rnd.randint(0, 50000),
                   round_line=rnd.choice(["floor", "round", "ceil"]), round_tax=rnd.choice(["floor", "round", "ceil"]))
        est = calculate(p, ls, ms)
        assert verify(p, ls, ms, est) == [], f"case {case}"


def test_verifier_detects_tampering():
    ls, ms = [line(1, "PT01")], [meas(1, "WALL", 10, 10)]
    p = Params()
    est = calculate(p, ls, ms)
    est.lines[0].amount += 1  # 何らかの不具合で金額が1円ずれた想定
    assert any("金額" in m for m in verify(p, ls, ms, est))
    est2 = calculate(p, ls, ms)
    est2.totals.tax += 1
    assert any("消費税" in m for m in verify(p, ls, ms, est2))
