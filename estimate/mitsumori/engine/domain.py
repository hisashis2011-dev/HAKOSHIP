"""計算・チェックエンジンが扱う純粋なデータ(DBに依存しない)"""
from dataclasses import dataclass, field
from decimal import Decimal

# 計測区分(=数量キー): code -> (名称, 単位, 種別 area/length/count, 工種)
QTY_KEYS: dict[str, tuple[str, str, str, str]] = {
    "WALL": ("外壁面積", "㎡", "area", "塗装"),
    "EAVE": ("軒天・破風・付帯", "㎡", "area", "塗装"),
    "IRON": ("鉄部", "㎡", "area", "塗装"),
    "ROOF": ("屋根(塗装)", "㎡", "area", "塗装"),
    "WP_FLAT": ("防水 平場", "㎡", "area", "防水"),
    "WP_RISE": ("防水 立上り", "㎡", "area", "防水"),
    "WP_END": ("防水 端末・見切", "m", "length", "防水"),
    "DRAIN": ("ドレン", "箇所", "count", "防水"),
    "VENT": ("脱気筒", "箇所", "count", "防水"),
    "SCAFFOLD": ("足場掛け面積", "㎡", "area", "足場"),
    "STAIR": ("昇降階段", "箇所", "count", "足場"),
    "SEAL_NEW": ("シーリング打替", "m", "length", "シーリング"),
    "SEAL_ADD": ("シーリング増し打ち", "m", "length", "シーリング"),
    "CRACK": ("クラック補修", "m", "length", "下地"),
    "FLOAT": ("浮き・欠損補修", "㎡", "area", "下地"),
}
# 計測では入力せず、計測から自動導出するキー
DERIVED_KEYS = {
    "SEAL_CART": ("シーリング材 必要本数", "本", "count", "シーリング"),
    "SEAL_ALL": ("シーリング 打替+増し打ち", "m", "length", "シーリング"),
    "WP_ALL": ("防水 平場+立上り", "㎡", "area", "防水"),
}
DERIVED_SUM = {"SEAL_ALL": ("SEAL_NEW", "SEAL_ADD"), "WP_ALL": ("WP_FLAT", "WP_RISE")}
ALL_KEYS = {**QTY_KEYS, **DERIVED_KEYS}

WORKS = ["足場", "下地", "塗装", "防水", "シーリング", "共通"]


@dataclass(frozen=True)
class Params:
    tax_rate: Decimal = Decimal("0.10")
    round_line: str = "floor"
    round_tax: str = "floor"
    overhead_rate: Decimal = Decimal("0.08")  # 諸経費率
    mgmt_rate: Decimal = Decimal("0")         # 現場管理費率
    discount: int = 0
    min_margin: Decimal = Decimal("0.15")
    scaffold_exempt: bool = False             # 足場は別途/既存足場を使用


@dataclass(frozen=True)
class ProjInfo:
    title: str = ""
    client: str = ""
    site: str = ""
    valid_until: str = ""
    works: frozenset = frozenset()     # 対象工種 {"足場","塗装","防水","シーリング"}


@dataclass(frozen=True)
class Building:
    id: int
    name: str
    floors: int = 1
    height: Decimal | None = None      # 軒高(m)
    perimeter: Decimal | None = None   # 外周長(m)


@dataclass(frozen=True)
class Meas:
    id: int
    building_id: int
    key: str
    label: str
    w: Decimal
    h: Decimal = Decimal(1)
    n: Decimal = Decimal(1)
    sign: int = 1                      # +1 加算 / -1 控除(開口部など)
    jw: Decimal | None = None          # 目地幅(mm) シーリング用
    jd: Decimal | None = None          # 目地深さ(mm)
    source: str = "manual"             # manual / photo / drawing
    verified: bool = True              # 実測で確認済みか(写真計測は False から始まる)
    photo_id: int | None = None
    note: str = ""


@dataclass(frozen=True)
class Line:
    id: int
    building_id: int | None            # None = 全体(共通仮設・諸経費的な項目)
    phase: str
    code: str
    name: str
    spec: str
    unit: str
    unit_price: int
    qty_key: str | None = None         # 計測から数量を引く。None なら手入力
    qty_manual: Decimal | None = None
    factor: Decimal = Decimal(1)
    cost_price: int | None = None
    basis: str = ""                    # 手入力数量の根拠
    section: str = ""
    role: str | None = None
    ref_unit: str | None = None        # マスタ上の単位
    ref_min: int | None = None
    ref_max: int | None = None


@dataclass(frozen=True)
class CatItem:
    code: str
    work: str
    section: str
    name: str
    spec: str
    unit: str
    price: int
    pmin: int
    pmax: int
    role: str | None = None
    qty_key: str | None = None
    factor: Decimal = Decimal(1)
    coverage: Decimal | None = None    # 塗布量 kg/㎡(1回あたり)
    pack_kg: Decimal | None = None     # 1缶の内容量 kg


@dataclass(frozen=True)
class PhotoInfo:
    id: int
    building_id: int | None
    part: str = ""
    face: str = ""
    tags: tuple[str, ...] = ()
    blur: float | None = None
    brightness: float | None = None
    width: int = 0
    height: int = 0
    taken_at: str | None = None        # ISO 日付
    ahash: str | None = None
    name: str = ""


@dataclass
class CLine:
    line: Line
    qty: Decimal
    amount: int
    cost: int | None


@dataclass
class Totals:
    direct: int
    overhead: int
    mgmt: int
    subtotal: int
    discount: int
    taxable: int
    tax: int
    total: int
    cost_total: int | None = None
    cost_complete: bool = False
    margin: Decimal | None = None      # 粗利率(原価が全行そろっているときのみ)


@dataclass
class Estimate:
    lines: list[CLine]
    totals: Totals
    by_building: dict
    by_section: dict
    by_phase: dict
    qty: dict                          # (building_id, key) -> (加算計, 控除計, 正味)


@dataclass
class Finding:
    sev: str                           # error / warn / info
    code: str
    title: str
    detail: str = ""
    target: tuple | None = None        # ("line", id) / ("meas", id) / ("photo", id) / ("building", id)
    fix: str = ""
