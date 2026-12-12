"""デモ案件の作成(動作確認・画面確認用)。意図的に“落ち度”を含めてあり、チェック機能の働きを確認できる"""
import io
import json
import random
from datetime import date, timedelta
from decimal import Decimal as D

from PIL import Image, ImageDraw, ImageFilter
from sqlalchemy.orm import Session

from . import models as M, photos as photolib, service
from .config import PHOTO_DIR


def _fake_photo(kind: str, seed: int) -> bytes:
    rnd = random.Random(seed)
    im = Image.new("RGB", (1600, 1200), (196, 190, 180))
    d = ImageDraw.Draw(im)
    for _ in range(260):  # 外壁タイル風のテクスチャ
        x, y = rnd.randint(0, 1560), rnd.randint(0, 1160)
        d.rectangle([x, y, x + rnd.randint(30, 90), y + rnd.randint(20, 50)], outline=(120, 112, 100), width=2)
    if kind == "crack":
        pts = [(300, 100)]
        for _ in range(14):
            pts.append((pts[-1][0] + rnd.randint(-40, 60), pts[-1][1] + rnd.randint(40, 90)))
        d.line(pts, fill=(30, 25, 20), width=6)
    if kind == "blur":
        im = im.filter(ImageFilter.GaussianBlur(12))
    if kind == "dark":
        im = Image.eval(im, lambda v: int(v * 0.15))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=88)
    return b.getvalue()


def create_demo(db: Session) -> M.Project:
    service.seed_catalog(db)
    p = M.Project(title="サンライズ○○ 大規模修繕工事(第1期)", client="サンライズ○○管理組合", honorific="御中", site="東京都○○区△△1-2-3",
                  valid_until=(date.today() + timedelta(days=30)).isoformat(), works="足場,塗装,防水,シーリング",
                  payment_terms="着工時30% / 完工時70%", remarks="雨天・強風時は工期が延びる場合があります。")
    db.add(p)
    db.flush()
    p.code = f"E{date.today():%y}-{p.id:04d}"
    a = M.Building(project_id=p.id, name="A棟", floors=5, height=D("15.5"), perimeter=D("96"))
    b = M.Building(project_id=p.id, name="B棟", floors=3, height=D("9.8"), perimeter=D("60"))
    db.add_all([a, b])
    db.flush()

    def meas(bld, key, label, w, h=1, n=1, sign=1, jw=None, jd=None, source="manual", verified=True):
        db.add(M.Measurement(project_id=p.id, building_id=bld.id, key=key, label=label, w=D(str(w)), h=D(str(h)), n=D(str(n)),
                             sign=sign, jw=D(str(jw)) if jw else None, jd=D(str(jd)) if jd else None, source=source, verified=verified))
    # A棟: 4面の外壁 + 開口部控除 + 足場 + 屋上防水 + シーリング
    for lab, w in (("北面", 28), ("南面", 28), ("東面", 20), ("西面", 20)):
        meas(a, "WALL", lab, w, "15.5")
    meas(a, "WALL", "開口部(窓)", "1.8", "1.5", 72, sign=-1)
    meas(a, "WALL", "開口部(玄関扉)", "1.0", "2.1", 8, sign=-1)
    meas(a, "SCAFFOLD", "足場(外周×(高さ+2m))", 96, "17.5")
    meas(a, "WP_FLAT", "屋上 平場", "26.4", "17.6")
    meas(a, "WP_RISE", "屋上 立上り", "88", "0.4")
    meas(a, "WP_END", "屋上 端末", 88)
    meas(a, "VENT", "脱気筒", 1, n=2)
    meas(a, "SEAL_NEW", "サッシ周り", 320, jw=10, jd=8)
    meas(a, "SEAL_NEW", "外壁目地", 140, jw=15, jd=10)
    meas(a, "CRACK", "外壁クラック", 36)
    meas(a, "STAIR", "昇降階段", 1, n=2)
    # B棟: 写真から測った参考値が未確認のまま
    for lab, w in (("北面", 18), ("南面", 18), ("東面", 12), ("西面", 12)):
        meas(b, "WALL", lab, w, "9.8")
    meas(b, "WALL", "開口部(窓)", "1.8", "1.5", 30, sign=-1)
    meas(b, "SCAFFOLD", "足場", 60, "11.8")
    meas(b, "SEAL_NEW", "サッシ周り(写真計測)", "118.5", source="photo", verified=False, jw=10, jd=8)
    db.flush()

    cat = service.catalog_map(db)
    order = [0]

    def line(code, bld, qty=None, price=None, phase="", basis="", factor=1):
        c = cat[code]
        order[0] += 10
        db.add(M.LineItem(project_id=p.id, building_id=bld.id if bld else None, phase=phase, code=code, section=c.section, name=c.name,
                          spec=c.spec, unit=c.unit, unit_price=price if price is not None else c.price, qty_key=c.qty_key if qty is None else None,
                          qty_manual=D(str(qty)) if qty is not None else (D(1) if c.qty_key is None else None),
                          factor=D(str(factor)), basis=basis, sort=order[0]))
    for code in ("SC01", "SC02", "SC03", "SC04", "SC05", "PR01", "PR02", "PT01", "PT02", "PT03", "SL01", "SL02", "SL03", "SL04",
                 "WP01", "WP02", "WP03", "WP04", "WP06", "WP08", "PR03"):
        if code.startswith(("WP", "SL")) and code != "PR03":
            line(code, a, phase="第1期")
        elif code.startswith("WP"):
            pass
        else:
            line(code, a, phase="第1期")
    # B棟: 意図的な落ち度 = 下塗りだけ数量を手入力で少なく / 上塗りが無い / 足場なし
    line("PR01", b, phase="第2期"); line("PT01", b, phase="第2期"); line("PT02", b, qty="480.00", phase="第2期", basis="")
    line("SL04", b, phase="第2期")
    line("CM01", None)
    # 写真(1枚は意図的にピンボケ、クラック写真あり)
    for i, (kind, face, part, bld, tags) in enumerate([
            ("ok", "A棟 全景", "全景", a, []), ("ok", "北面", "外壁", a, []), ("crack", "南面", "外壁", a, ["クラック(ひび割れ)"]),
            ("ok", "屋上", "屋根・屋上", a, []), ("blur", "東面", "外壁", a, []), ("dark", "B棟 北面", "外壁", b, ["シーリング劣化"])]):
        an = photolib.analyze(_fake_photo(kind, 10 + i))
        ph = M.Photo(project_id=p.id, building_id=bld.id, name=f"IMG_{100 + i}.jpg", sha256=an["sha256"], ahash=an["ahash"], taken_at=an["taken_at"],
                     width=an["width"], height=an["height"], blur=an["blur"], brightness=an["brightness"], part=part, face=face,
                     tags_json=json.dumps(tags, ensure_ascii=False))
        db.add(ph)
        db.flush()
        d = PHOTO_DIR / str(p.id)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{ph.id}.jpg").write_bytes(an["jpeg"])
        (d / f"{ph.id}_t.jpg").write_bytes(an["thumb"])
    db.commit()
    return p
