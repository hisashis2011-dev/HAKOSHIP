from datetime import date
from decimal import Decimal as D

from mitsumori.engine.domain import Building, Params, ProjInfo
from helpers import FULL_INFO, has, line, meas, photo, run

B2 = [Building(1, "A棟", 5, D("15"), D("100")), Building(2, "B棟", 3, D("9"), D("60"))]
FULL_WALL = ["PR01", "PR02", "PT01", "PT02", "PT03", "SC01", "SC02", "SC03", "CM01"]


def wall_ls(extra=()):
    ls = [line(i + 1, c) for i, c in enumerate(FULL_WALL)] + list(extra)
    return ls


# ---------------- 明細・単価 ----------------
def test_clean_estimate_has_no_errors():
    ms = [meas(1, "WALL", 100, 5), meas(2, "SCAFFOLD", 100, 7), meas(3, "STAIR", 1)]
    _, ver, f = run(wall_ls(), ms, photos=[photo(1, face="外壁")])
    assert ver == [] and not [x for x in f if x.sev == "error"], [x.title for x in f if x.sev == "error"]


def test_quantity_key_without_measurement_is_error():
    _, _, f = run([line(1, "PT01")], [])
    assert has(f, "A05", "error")


def test_unit_mismatch_and_price_range_and_duplicate():
    ms = [meas(1, "WALL", 10, 10)]
    _, _, f = run([line(1, "PT01", unit="m"), line(2, "PT02", price=10), line(3, "PT03", price=999999),
                   line(4, "PT03", price=1100)], ms)
    assert has(f, "A02", "error") and has(f, "A06", "warn") and has(f, "A03", "warn")


def test_manual_quantity_requires_basis():
    ms = []
    _, _, f = run([line(1, "PT01", qty=100, qty_key=None), line(2, "PT02", qty=100, qty_key=None, basis="図面A-3 実測")], ms)
    assert has(f, "A04", "warn", "外壁 下塗り") and not has(f, "A04", text="外壁 中塗り")


def test_zero_price_is_error():
    assert has(run([line(1, "CM01", price=0)], [])[2], "A01", "error")


# ---------------- 数量の整合 ----------------
def test_scaffold_smaller_than_wall_is_error():
    ms = [meas(1, "WALL", 100, 10), meas(2, "SCAFFOLD", 60, 10)]
    assert has(run(wall_ls(), ms)[2], "B01", "error")


def test_scaffold_and_wall_vs_perimeter_estimate():
    ms = [meas(1, "WALL", 100, 5), meas(2, "SCAFFOLD", 100, 25)]  # 外周40×(7+2)=360 に対し足場2500
    f = run(wall_ls(), ms)[2]
    assert has(f, "B02", "warn") and has(f, "B03", "warn")  # 壁 500 vs 40×7=280


def test_wall_matches_perimeter_estimate_no_warning():
    ms = [meas(1, "WALL", 40, 7), meas(2, "SCAFFOLD", 40, 9)]
    f = run(wall_ls(), ms)[2]
    assert not has(f, "B02") and not has(f, "B03")


def test_excessive_openings_warn_and_negative_error():
    ms = [meas(1, "WALL", 10, 10), meas(2, "WALL", 6, 10, sign=-1)]
    assert has(run([line(1, "PT01")], ms)[2], "B04", "warn")


def test_coat_quantities_must_match():
    ms = [meas(1, "WALL", 10, 10)]
    ls = [line(1, "PT01"), line(2, "PT02", qty=80, qty_key=None, basis="x"), line(3, "PT03")]
    assert has(run(ls, ms)[2], "B05", "error")


def test_waterproof_vent_count_and_missing_layers():
    ms = [meas(1, "WP_FLAT", 20, 20), meas(2, "VENT", 1, n=1)]  # 400㎡ → 4箇所必要
    ls = [line(1, "WP03"), line(2, "WP05")]
    f = run(ls, ms)[2]
    assert has(f, "B06", "warn")
    assert has(f, "C01", "warn", "防水の下地処理") and has(f, "C01", "warn", "トップコート")


def test_sealing_material_quantity_vs_joint_size():
    ms = [meas(1, "SEAL_NEW", 100, jw=10, jd=8)]  # 27本必要
    ls = [line(1, "SL06", qty=10, qty_key=None)]
    assert has(run(ls, ms)[2], "B08", "error")


def test_sealing_joint_size_missing_warns():
    assert has(run([line(1, "SL04")], [meas(1, "SEAL_NEW", 50)])[2], "B10", "warn")


def test_measurement_dimension_sanity():
    f = run([line(1, "PT01")], [meas(1, "WALL", 5500, 3)])[2]  # mm と m の取り違え
    assert has(f, "B09", "warn")


# ---------------- 落ち度(必須工程) ----------------
def test_missing_three_coats_scaffold_and_wash():
    ms = [meas(1, "WALL", 100, 5)]
    f = run([line(1, "PT01")], ms, buildings=[Building(1, "A棟", 3, D("9"), None)])[2]
    assert has(f, "C01", "error", "外壁 中塗り") and has(f, "C01", "error", "外壁 上塗り")
    assert has(f, "C01", "warn", "高圧洗浄") and has(f, "C01", "error", "足場が見積にありません")


def test_scaffold_exempt_suppresses_missing_scaffold():
    ms = [meas(1, "WALL", 100, 5)]
    ls = [line(i + 1, c) for i, c in enumerate(["PR01", "PR02", "PT01", "PT02", "PT03", "CM01"])]
    assert has(run(ls, ms)[2], "C01", "error", "足場")
    assert not has(run(ls, ms, params=Params(scaffold_exempt=True))[2], "C01", text="足場が見積")


def test_project_work_flag_requires_scaffold_line():
    info = ProjInfo("t", "c", "s", "2030-01-01", frozenset({"足場"}))
    assert has(run([line(1, "CM01")], [], info=info)[2], "C01", "error", "足場")


def test_sealing_missing_primer_and_remove():
    ms = [meas(1, "SEAL_NEW", 100, jw=10, jd=8)]
    f = run([line(1, "SL04")], ms)[2]
    assert has(f, "C01", "error", "プライマー") and has(f, "C01", "warn", "撤去") and has(f, "C01", "warn", "バックアップ")


def test_paint_without_sealing_asks():
    ms = [meas(1, "WALL", 100, 5)]
    assert has(run(wall_ls(), ms)[2], "C01", "warn", "シーリング工事がありません")


def test_large_project_needs_temporaries_and_each_building_lines():
    ms = [meas(1, "WALL", 40, 9, bid=1)]
    ls = [line(1, "PT01", bid=1), line(2, "CM01", bid=None)]
    f = run(ls, ms, buildings=B2)[2]
    assert has(f, "C01", "warn", "仮設トイレ") and has(f, "C06", "warn", "B棟")


def test_waste_missing_warns():
    assert has(run([line(1, "PT01")], [meas(1, "WALL", 10, 10)])[2], "C01", "warn", "廃材処分費")


# ---------------- 写真 ----------------
def test_photo_tags_require_matching_items():
    ms = [meas(1, "WALL", 40, 7), meas(2, "SCAFFOLD", 40, 9)]
    ph = [photo(1, tags=["クラック(ひび割れ)", "錆・腐食"], face="外壁")]
    f = run(wall_ls(), ms, photos=ph)[2]
    assert has(f, "C02", "warn", "クラック") and has(f, "C02", "warn", "錆")
    ls = wall_ls([line(20, "PR03", qty=30, qty_key=None, basis="現調"), line(21, "PR05", qty=10, qty_key=None, basis="現調")])
    f2 = run(ls, ms, photos=ph)[2]
    assert not has(f2, "C02")


def test_repair_item_without_evidence_photo():
    ms = [meas(1, "WALL", 40, 7), meas(2, "CRACK", 30)]
    ls = wall_ls([line(20, "PR03")])
    assert has(run(ls, ms, photos=[photo(1)])[2], "C04", "warn")
    assert not has(run(ls, ms, photos=[photo(1, tags=["クラック(ひび割れ)"])])[2], "C04")


def test_photo_quality_rules():
    bad = [photo(1, blur=10.0), photo(2, brightness=20.0), photo(3, w=640, h=480), photo(4, taken_at="2024-01-01T10:00:00")]
    f = run([line(1, "CM01")], [], photos=bad)[2]
    assert has(f, "F01", "warn") and has(f, "F02", "warn") and has(f, "F03", "info") and has(f, "F04", "warn")


def test_duplicate_photos_detected():
    f = run([line(1, "CM01")], [], photos=[photo(1, ahash="ffff0000ffff0000"), photo(2, ahash="ffff0000ffff0001")])[2]
    assert has(f, "F05", "info")


def test_wall_face_needs_photo():
    ms = [meas(1, "WALL", 10, 7, label="北面")]
    assert has(run([line(1, "PT01")], ms)[2], "C03", "warn", "北面")
    assert not has(run([line(1, "PT01")], ms, photos=[photo(1, face="北面")])[2], "C03", text="北面")


def test_photo_measurement_unverified_warns():
    ms = [meas(1, "WALL", 10, 7, source="photo", verified=False)]
    assert has(run([line(1, "PT01")], ms)[2], "C05", "warn")


# ---------------- 経営・提出 ----------------
def test_margin_rules():
    ms = [meas(1, "WALL", 10, 10)]
    low = run([line(1, "PT01", cost=650)], ms)[2]   # 単価700 原価650 → 粗利7%
    assert has(low, "D01", "warn")
    loss = run([line(1, "PT01", cost=800)], ms)[2]
    assert has(loss, "D01", "error") and has(loss, "D03", "warn")
    partial = run([line(1, "PT01", cost=500), line(2, "PT02")], ms)[2]
    assert has(partial, "D01", "info")


def test_overhead_and_discount_warnings():
    ms = [meas(1, "WALL", 10, 10)]
    assert has(run([line(1, "PT01")], ms, params=Params(overhead_rate=D("0.5")))[2], "D02", "warn")
    assert has(run([line(1, "PT01")], ms, params=Params(discount=20000))[2], "D04", "warn")


def test_missing_project_info_is_warn_then_error_when_strict():
    empty = ProjInfo()
    assert has(run([line(1, "CM01")], [], info=empty)[2], "P01", "warn")
    assert has(run([line(1, "CM01")], [], info=empty, strict=True)[2], "P01", "error")


def test_no_lines_is_error():
    assert has(run([], [])[2], "A10", "error")
