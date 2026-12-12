"""金額・数量の扱い。float を一切使わず、Decimal と整数円だけで計算する。

- 数量は小数第2位(0.01)に四捨五入して「表示どおりの値」で以後の計算に使う
  (印刷物の 数量×単価=金額 を読み手が検算できる)
- 金額(円)の端数処理は 切捨て/四捨五入/切上げ を案件ごとに選択
"""
import math
import re
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP, ROUND_UP
from fractions import Fraction

MODES = {"floor": ROUND_DOWN, "round": ROUND_HALF_UP, "ceil": ROUND_UP}
MODE_LABEL = {"floor": "切捨て", "round": "四捨五入", "ceil": "切上げ"}
Q2 = Decimal("0.01")
MAX_VALUE = Decimal("1000000000")  # 入力値の上限(桁あふれ・入力ミス防止)


def D(v) -> Decimal:
    """int/str/Decimal のみ受け付ける。float は誤差の元なので拒否する"""
    if isinstance(v, (float, bool)):
        raise TypeError("float/bool は金額・数量に使えません")
    return v if isinstance(v, Decimal) else Decimal(str(v))


def q2(x: Decimal) -> Decimal:
    return x.quantize(Q2, rounding=ROUND_HALF_UP)


def yen(x: Decimal, mode: str) -> int:
    return int(x.quantize(Decimal(1), rounding=MODES[mode]))


def ceil_int(x: Decimal) -> int:
    return int(x.to_integral_value(rounding=ROUND_UP))


def parse_dec(s, *, lo: Decimal | None = Decimal(0), hi: Decimal = MAX_VALUE, places: int = 4) -> Decimal:
    """画面入力の数値を厳密に読む。全角数字・カンマ可。不正は ValueError(日本語メッセージ)"""
    t = unicodedata.normalize("NFKC", str(s if s is not None else "")).replace(",", "").replace(" ", "").strip()
    if t == "":
        raise ValueError("数値が入力されていません")
    if not re.fullmatch(r"-?\d+(\.\d+)?", t):
        raise ValueError(f"数値として読めません: {s!r}")
    try:
        v = Decimal(t)
    except InvalidOperation:
        raise ValueError(f"数値として読めません: {s!r}")
    if v.as_tuple().exponent < -places:
        raise ValueError(f"小数は{places}桁までです: {s!r}")
    if lo is not None and v < lo:
        raise ValueError(f"{lo}以上で入力してください: {s!r}")
    if v > hi:
        raise ValueError(f"大きすぎます(上限{hi}): {s!r}")
    return v


def fmt_qty(q: Decimal) -> str:
    return f"{q:,.2f}"


def fmt_yen(n: int) -> str:
    return f"{n:,}"


# ---- 照合用: Decimal を使わない独立実装(Fraction)。本体と結果が一致しなければ発行を止める ----
def frac(v) -> Fraction:
    return Fraction(str(D(v)))


def round_frac(x: Fraction, mode: str) -> int:
    """x >= 0 前提。Decimal の quantize とは別の整数演算で端数処理する"""
    if x < 0:
        raise ValueError("負値は想定外")
    n, d = x.numerator, x.denominator
    if mode == "floor":
        return n // d
    if mode == "ceil":
        return -((-n) // d)
    if mode == "round":
        return (2 * n + d) // (2 * d)
    raise ValueError(mode)


def q2_frac(x: Fraction) -> Fraction:
    return Fraction(round_frac(x * 100, "round"), 100)


def ceil_frac(x: Fraction) -> int:
    return math.ceil(x)
