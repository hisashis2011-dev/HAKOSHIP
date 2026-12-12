"""材料拾い(塗料の缶数・シーリング材の本数)。見積金額には影響しない、発注・検算用の目安"""
from decimal import Decimal

from .domain import CatItem, Estimate
from .money import ceil_int

LOSS = Decimal("0.10")


def takeoff(est: Estimate, catalog: dict[str, CatItem], bname: dict) -> list[dict]:
    rows = []
    for c in est.lines:
        item = catalog.get(c.line.code)
        if not item or not item.coverage or not item.pack_kg or c.qty <= 0:
            continue
        kg = c.qty * item.coverage * (1 + LOSS)
        rows.append({"building": bname.get(c.line.building_id, "全体"), "name": c.line.name, "qty": c.qty, "unit": c.line.unit,
                     "kg": kg.quantize(Decimal("0.1")), "packs": ceil_int(kg / item.pack_kg), "pack_kg": item.pack_kg,
                     "note": f"塗布量{item.coverage}kg/㎡ ロス{LOSS:.0%}"})
    for (bid, key), (_a, _d, net) in est.qty.items():
        if key == "SEAL_CART" and net > 0:
            rows.append({"building": bname.get(bid, "全体"), "name": "シーリング材", "qty": net, "unit": "本",
                         "kg": None, "packs": int(net), "pack_kg": None, "note": "目地幅×深さ×長さ+ロス10% ÷ 330ml"})
    return rows
