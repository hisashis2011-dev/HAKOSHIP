"""落ち度チェック(すべてローカルの決定的ルール。AIは使わない)

重大度: error=発行不可 / warn=理由を記録すれば発行可 / info=参考
しきい値は RULES。DATA_DIR/rules.json で上書きできる(自社基準に調整)。
"""
import json
import math
import os
from collections import defaultdict
from datetime import date
from decimal import Decimal

from .calc import net_qty
from .domain import Building, CLine, CatItem, Estimate, Finding, Meas, Params, PhotoInfo, ProjInfo, QTY_KEYS
from .money import D

RULES = {
    "scaffold_vs_wall_min": 0.98,      # 足場面積 ≥ 外壁面積(開口控除前) × この値
    "scaffold_dev_pct": 20,            # 足場面積 vs 外周×(高さ+2m) の許容乖離%
    "scaffold_extra_h": 2.0,
    "wall_dev_pct": 30,                # 外壁面積 vs 外周×高さ の許容乖離%
    "opening_ratio_warn": 0.40,        # 開口控除が壁面積のこの割合超で警告
    "vent_area_per": 100,              # 脱気筒 1箇所あたりの目安面積(㎡)
    "blur_min": 40.0,                  # これ未満はピンボケ
    "bright_min": 45.0, "bright_max": 225.0,
    "min_pixels": 1_000_000,
    "photo_age_warn_days": 365, "photo_age_info_days": 180,
    "dup_hamming": 4,
    "overhead_min": 0.03, "overhead_max": 0.20,
    "discount_warn_ratio": 0.10,
    "large_direct": 3_000_000,          # これ以上、または2棟以上を「大規模」とみなす
    "seal_material_min": 0.95,
}


def load_rules(path: str | None) -> None:
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            RULES.update({k: v for k, v in json.load(f).items() if k in RULES})


# 劣化タグ -> 見積に必要な役割(いずれか)
TAG_REQUIRES = {
    "クラック(ひび割れ)": (["prep.crack"], "クラック補修"),
    "チョーキング(白亜化)": (["prep.wash"], "高圧洗浄"),
    "錆・腐食": (["prep.rust", "paint.iron"], "鉄部ケレン・錆止め"),
    "浮き・剥離": (["prep.float"], "浮き・欠損補修"),
    "シーリング劣化": (["seal.fill", "seal.add"], "シーリング打替/増し打ち"),
    "苔・藻・カビ": (["prep.biocide", "prep.wash"], "殺菌洗浄/高圧洗浄"),
    "雨漏り・漏水跡": (["wp.layer", "wp.surface", "seal.fill", "prep.float"], "雨漏り原因に対する防水・シーリング・補修"),
    "防水層劣化(ふくれ・破れ)": (["wp.layer"], "防水層(平場)"),
    "塗膜剥がれ": (["paint.under"], "下塗り(素地調整)"),
}
# 劣化に基づく補修項目 -> それを裏付ける写真タグ(見積の根拠写真)
ROLE_EVIDENCE = {
    "prep.crack": ["クラック(ひび割れ)"], "prep.float": ["浮き・剥離"],
    "prep.rust": ["錆・腐食"], "seal.fill": ["シーリング劣化"], "seal.add": ["シーリング劣化"],
    "prep.biocide": ["苔・藻・カビ"],
}


def _f(sev, code, title, detail="", target=None, fix=""):
    return Finding(sev, code, title, detail, target, fix)


def run_checks(proj: ProjInfo, params: Params, buildings: list[Building], meas: list[Meas],
               est: Estimate, photos: list[PhotoInfo], catalog: dict[str, CatItem],
               *, strict: bool = False, today: date | None = None,
               verify_errors: list[str] | None = None) -> list[Finding]:
    R = RULES
    today = today or date.today()
    out: list[Finding] = []
    bname = {b.id: b.name for b in buildings}
    bname[None] = "全体"
    T = est.totals
    cl = est.lines
    Q = lambda bid, key: est.qty.get((bid, key), (Decimal(0), Decimal(0), Decimal(0)))

    def lines_in(bid):  # その棟に効く明細(棟指定 + 全体)。bid=None は案件全体(すべての明細)
        return list(cl) if bid is None else [c for c in cl if c.line.building_id in (bid, None)]

    def has_role(bid, *roles):
        return any(c.line.role in roles and c.qty > 0 for c in lines_in(bid))

    # ---------- 計算エンジン照合 ----------
    for msg in verify_errors or []:
        out.append(_f("error", "A00", "計算エンジンの照合が一致しません", msg,
                      fix="計算の不具合です。発行せず、開発担当へ連絡してください"))

    # ---------- A: 明細の整合 ----------
    seen = defaultdict(list)
    for c in cl:
        ln = c.line
        tgt = ("line", ln.id)
        label = f"「{ln.name}」({bname.get(ln.building_id)})"
        if ln.unit_price <= 0:
            out.append(_f("error", "A01", f"{label} 単価が0以下", target=tgt))
        if ln.qty_key:
            if c.qty <= 0:
                out.append(_f("error", "A05", f"{label} 数量が0(計測が未入力)",
                              f"数量は計測『{QTY_KEYS.get(ln.qty_key, (ln.qty_key,))[0] if ln.qty_key in QTY_KEYS else ln.qty_key}』から自動算出されます。計測を入力するか、不要なら行を削除してください",
                              tgt, "計測タブで該当の計測を入力"))
        else:
            if c.qty <= 0:
                out.append(_f("error", "A01", f"{label} 数量が0以下", target=tgt))
            elif ln.unit in ("㎡", "m") and not ln.basis.strip():
                out.append(_f("warn", "A04", f"{label} 数量が手入力で根拠の記載がありません",
                              "計測に入力して連動させるか、根拠(図面名・実測日など)を記入してください", tgt))
        if ln.ref_unit and ln.unit != ln.ref_unit:
            out.append(_f("error", "A02", f"{label} 単位が不一致(マスタ={ln.ref_unit} / 明細={ln.unit})", target=tgt,
                          fix="単位が違うと数量×単価の意味が変わります"))
        if ln.ref_min is not None and ln.ref_max is not None and ln.unit_price > 0:
            if ln.unit_price < ln.ref_min or ln.unit_price > ln.ref_max:
                out.append(_f("warn", "A06", f"{label} 単価{ln.unit_price:,}円が通常範囲({ln.ref_min:,}〜{ln.ref_max:,})外",
                              "桁違い・入力ミスの可能性。意図的なら理由を記録して進めてください", tgt))
        if ln.cost_price is not None and ln.cost_price > ln.unit_price:
            out.append(_f("warn", "D03", f"{label} 原価が単価を上回っています(赤字明細)", target=tgt))
        seen[(ln.building_id, ln.phase, ln.code, ln.spec)].append(ln)
    for k, v in seen.items():
        if len(v) > 1 and k[2] != "FREE":
            out.append(_f("warn", "A03", f"「{v[0].name}」が{bname.get(k[0])}に{len(v)}行あります(二重計上の疑い)", target=("line", v[1].id)))
    if not cl:
        out.append(_f("error", "A10", "見積明細がありません", fix="「明細」タブで項目を追加"))
    if params.discount > T.subtotal:
        out.append(_f("error", "A08", "値引額が小計を超えています"))
    if params.tax_rate not in (Decimal("0.10"), Decimal("0.08"), Decimal(0)):
        out.append(_f("warn", "A09", f"消費税率が通常と異なります({params.tax_rate * 100}%)"))

    # ---------- B: 計測の整合 ----------
    for m in meas:
        kind = QTY_KEYS[m.key][2]
        tgt = ("meas", m.id)
        nm = f"計測「{m.label or QTY_KEYS[m.key][0]}」({bname.get(m.building_id)})"
        if (kind != "count" and m.w <= 0) or m.n <= 0 or (kind == "area" and m.h <= 0):
            out.append(_f("error", "B09", f"{nm} 寸法または数量が0です", target=tgt))
        if kind == "area" and (m.w > 150 or m.h > 150):
            out.append(_f("warn", "B09", f"{nm} 寸法が150mを超えています(mmとmの取り違えの疑い)", target=tgt))
        if kind == "length" and m.w > 1000:
            out.append(_f("warn", "B09", f"{nm} 長さが1,000mを超えています", target=tgt))
        if m.key in ("SEAL_NEW", "SEAL_ADD") and m.sign >= 0 and not (m.jw and m.jd):
            out.append(_f("warn", "B10", f"{nm} 目地の幅・深さが未入力(材料本数を算出できません)", target=tgt))
        if m.source == "photo" and not m.verified:
            out.append(_f("warn", "C05", f"{nm} は写真から算出した参考値で、実測確認がされていません",
                          "写真計測は撮影角度で誤差が出ます。現地で実測し「実測確認済み」にしてください", tgt))

    for b in buildings:
        wall_add, wall_ded, wall_net = Q(b.id, "WALL")
        for key in {k for (bb, k) in est.qty if bb == b.id and k in QTY_KEYS}:
            add, ded, net = Q(b.id, key)
            if ded > add:
                out.append(_f("error", "B04", f"{b.name}「{QTY_KEYS[key][0]}」の控除が加算を超えています(正味がマイナス)",
                              f"加算 {add} / 控除 {ded}", ("building", b.id)))
        if wall_add > 0 and wall_ded / wall_add > Decimal(str(R["opening_ratio_warn"])) and wall_ded <= wall_add:
            out.append(_f("warn", "B04", f"{b.name} 開口部控除が外壁面積の{wall_ded / wall_add:.0%}と大きすぎます",
                          "窓・ドアの二重入力や寸法違いの可能性", ("building", b.id)))
        scaf_lines = [c for c in cl if c.line.role == "scaffold.assemble" and c.line.building_id in (b.id,)]
        scaf = sum((c.qty for c in scaf_lines), Decimal(0)) if scaf_lines else Q(b.id, "SCAFFOLD")[2]
        if wall_add > 0 and scaf > 0 and scaf < wall_add * Decimal(str(R["scaffold_vs_wall_min"])):
            out.append(_f("error", "B01", f"{b.name} 足場面積({scaf}㎡)が外壁面積({wall_add}㎡)より小さい",
                          "足場は外壁全面を覆う必要があります。計測漏れか入力ミスです", ("building", b.id),
                          "足場掛け面積(外周×(高さ+立上り))を再確認"))
        if b.perimeter and b.height and scaf > 0:
            est_s = b.perimeter * (b.height + Decimal(str(R["scaffold_extra_h"])))
            if est_s > 0 and abs(scaf - est_s) / est_s * 100 > R["scaffold_dev_pct"]:
                out.append(_f("warn", "B02", f"{b.name} 足場面積{scaf}㎡が外周×(高さ+{R['scaffold_extra_h']}m)の概算{est_s:.1f}㎡と{abs(scaf - est_s) / est_s:.0%}乖離",
                              "棟の外周長・高さの入力、または足場計測の漏れ/重複を確認", ("building", b.id)))
        if b.perimeter and b.height and wall_add > 0:
            est_w = b.perimeter * b.height
            if est_w > 0 and abs(wall_add - est_w) / est_w * 100 > R["wall_dev_pct"]:
                out.append(_f("warn", "B03", f"{b.name} 外壁面積{wall_add}㎡が外周×高さの概算{est_w:.1f}㎡と{abs(wall_add - est_w) / est_w:.0%}乖離",
                              "面の測り漏れ・二重計上、または外周長/高さの入力違いの可能性", ("building", b.id)))
        coats = {r: sum((c.qty for c in lines_in(b.id) if c.line.role == r), Decimal(0)) for r in ("paint.under", "paint.mid", "paint.top")}
        present = {r: q for r, q in coats.items() if q > 0}
        if len(present) >= 2 and len(set(present.values())) > 1:
            out.append(_f("error", "B05", f"{b.name} 下塗/中塗/上塗の数量が一致しません",
                          " / ".join(f"{n}={coats[r]}㎡" for r, n in (("paint.under", "下塗"), ("paint.mid", "中塗"), ("paint.top", "上塗"))), ("building", b.id),
                          "3工程は同じ面積のはず。計測連動(外壁面積)にそろえてください"))
        flat = Q(b.id, "WP_FLAT")[2]
        if flat > 0:
            need = math.ceil(flat / Decimal(str(R["vent_area_per"])))
            vent = sum((c.qty for c in lines_in(b.id) if c.line.role == "wp.vent"), Decimal(0))
            if 0 < vent < need:
                out.append(_f("warn", "B06", f"{b.name} 脱気筒が{vent}箇所(目安{R['vent_area_per']}㎡に1箇所なら{need}箇所)", target=("building", b.id)))
        cart = Q(b.id, "SEAL_CART")[2]
        mat = sum((c.qty for c in lines_in(b.id) if c.line.role == "seal.material"), Decimal(0))
        if cart > 0 and mat > 0 and mat < cart * Decimal(str(R["seal_material_min"])):
            out.append(_f("error", "B08", f"{b.name} シーリング材が{mat}本ですが、目地寸法からは約{cart}本必要",
                          "目地幅×深さ×長さ(+ロス10%)から算出", ("building", b.id)))

    # ---------- C: 必須工程の抜け ----------
    def need(b, role_any, sev, why, code="C01"):
        if not has_role(b.id if b else None, *role_any):
            who = f"{b.name}: " if b else ""
            out.append(_f(sev, code, f"{who}{why}が見積にありません", target=("building", b.id) if b else None,
                          fix="「明細」タブのテンプレート追加、または単価マスタから項目を追加"))

    for b in buildings:
        wall = Q(b.id, "WALL")[2] > 0 or any(c.line.role in ("paint.under", "paint.mid", "paint.top") for c in lines_in(b.id))
        if wall:
            need(b, ["paint.under"], "error", "外壁 下塗り")
            need(b, ["paint.mid"], "error", "外壁 中塗り")
            need(b, ["paint.top"], "error", "外壁 上塗り")
            need(b, ["prep.wash"], "warn", "高圧洗浄")
            need(b, ["prep.mask"], "warn", "養生")
            sealing_any = Q(b.id, "SEAL_ALL")[2] > 0 or any((c.line.role or "").startswith("seal.") for c in lines_in(b.id))
            if not sealing_any:
                out.append(_f("warn", "C01", f"{b.name}: 外壁塗装がありますがシーリング工事がありません",
                              "目地・サッシ周りの劣化を確認し、不要なら理由をメモしてください", ("building", b.id)))
        seal_n, seal_a = Q(b.id, "SEAL_NEW")[2], Q(b.id, "SEAL_ADD")[2]
        if seal_n > 0 or seal_a > 0 or any((c.line.role or "").startswith("seal.") for c in lines_in(b.id)):
            need(b, ["seal.primer"], "error", "シーリング用プライマー")
            if seal_n > 0:
                need(b, ["seal.fill"], "error", "シーリング打替(充填)")
                need(b, ["seal.remove"], "warn", "既存シーリング撤去")
                need(b, ["seal.backup"], "warn", "バックアップ材・ボンドブレーカー")
            if seal_a > 0:
                need(b, ["seal.add"], "error", "シーリング増し打ち")
        flat, rise = Q(b.id, "WP_FLAT")[2], Q(b.id, "WP_RISE")[2]
        if flat > 0 or rise > 0 or any((c.line.role or "").startswith("wp.") for c in lines_in(b.id)):
            if flat > 0:
                need(b, ["wp.layer"], "error", "防水層(平場)")
                need(b, ["wp.vent"], "warn", "脱気筒")
                need(b, ["wp.drain"], "info", "ドレン改修")
            if rise > 0:
                need(b, ["wp.rise"], "error", "防水層(立上り)")
                need(b, ["wp.end"], "warn", "端末処理(シーリング・見切金物)")
            need(b, ["wp.surface"], "warn", "防水の下地処理")
            need(b, ["wp.primer"], "warn", "防水プライマー")
            need(b, ["wp.top"], "warn", "トップコート")
        work_on_height = (b.floors >= 2 or (b.height or 0) >= 4) and (wall or flat > 0 or Q(b.id, "SEAL_ALL")[2] > 0)
        if work_on_height and not params.scaffold_exempt and not has_role(b.id, "scaffold.assemble"):
            out.append(_f("error", "C01", f"{b.name}: 足場が見積にありません({b.floors}階)",
                          "足場が不要(既存足場の利用・別途手配)なら、案件設定で「足場は別途」にしてください", ("building", b.id)))
        if has_role(b.id, "scaffold.assemble"):
            need(b, ["scaffold.net"], "warn", "飛散防止ネット")
            if b.floors >= 3:
                need(b, ["scaffold.stair"], "warn", "昇降階段")
    if "足場" in proj.works and not params.scaffold_exempt and not any(c.line.role == "scaffold.assemble" for c in cl):
        out.append(_f("error", "C01", "対象工種に「足場」がありますが、足場組立の明細がありません"))
    if any(c.line.role == "scaffold.assemble" for c in cl):
        need(None, ["scaffold.transport"], "info", "足場の運搬費")
        need(None, ["scaffold.permit"], "info", "足場届・近隣挨拶")
    if cl:
        need(None, ["misc.waste"], "warn", "廃材処分費")
        if params.overhead_rate + params.mgmt_rate <= 0:
            need(None, ["misc.manage"], "warn", "現場管理費(諸経費率が0のため)")
        large = len(buildings) >= 2 or T.direct >= R["large_direct"]
        if large:
            need(None, ["misc.temp"], "warn", "仮設トイレ・電気・水道(大規模)")
            need(None, ["misc.office"], "info", "現場事務所・資材置場(大規模)")
    for b in buildings:
        if len(buildings) >= 2:
            if not any(c.line.building_id == b.id for c in cl):
                out.append(_f("warn", "C06", f"{b.name} に専用の明細がありません(全棟共通項目のみ?)", target=("building", b.id)))
            if not any(m.building_id == b.id for m in meas):
                out.append(_f("warn", "C06", f"{b.name} の計測がありません", target=("building", b.id)))

    # ---------- E: 経営(原価・諸経費・値引) ----------
    if T.overhead and not (R["overhead_min"] <= float(params.overhead_rate) <= R["overhead_max"]):
        out.append(_f("warn", "D02", f"諸経費率{params.overhead_rate * 100:.1f}%が通常範囲({R['overhead_min']:.0%}〜{R['overhead_max']:.0%})外"))
    if params.overhead_rate <= 0 and params.mgmt_rate <= 0:
        out.append(_f("info", "D02", "諸経費・現場管理費の率が0です(各項目に含めている場合は問題ありません)"))
    if T.subtotal > 0 and T.discount / T.subtotal > R["discount_warn_ratio"]:
        out.append(_f("warn", "D04", f"値引が小計の{T.discount / T.subtotal:.0%}あります", "値引後の粗利を確認してください"))
    if T.margin is not None:
        if T.margin < 0:
            out.append(_f("error", "D01", f"原価割れです(粗利率 {T.margin:.1%})"))
        elif T.margin < params.min_margin:
            out.append(_f("warn", "D01", f"粗利率{T.margin:.1%}が目標{params.min_margin:.0%}を下回っています"))
    elif cl and any(c.cost is not None for c in cl):
        n = sum(1 for c in cl if c.cost is None)
        out.append(_f("info", "D01", f"原価が未入力の明細が{n}行あるため粗利率を算出できません"))

    # ---------- F: 写真 ----------
    ph_by_b = defaultdict(list)
    for p in photos:
        ph_by_b[p.building_id].append(p)

    def photos_for(bid):
        return ph_by_b.get(bid, []) + ph_by_b.get(None, [])

    for p in photos:
        tgt = ("photo", p.id)
        nm = f"写真「{p.name or p.id}」"
        if p.blur is not None and p.blur < R["blur_min"]:
            out.append(_f("warn", "F01", f"{nm} はピンボケの可能性があります(鮮明度 {p.blur:.0f})", target=tgt, fix="撮り直しを推奨"))
        if p.brightness is not None and not (R["bright_min"] <= p.brightness <= R["bright_max"]):
            out.append(_f("warn", "F02", f"{nm} が暗すぎる/明るすぎます(輝度 {p.brightness:.0f})", target=tgt))
        if p.width * p.height and p.width * p.height < R["min_pixels"]:
            out.append(_f("info", "F03", f"{nm} の解像度が低い({p.width}×{p.height})", target=tgt))
        if p.taken_at:
            try:
                age = (today - date.fromisoformat(p.taken_at[:10])).days
                if age > R["photo_age_warn_days"]:
                    out.append(_f("warn", "F04", f"{nm} は撮影から{age}日経過(劣化状況が変わっている可能性)", target=tgt))
                elif age > R["photo_age_info_days"]:
                    out.append(_f("info", "F04", f"{nm} は撮影から{age}日経過", target=tgt))
            except ValueError:
                pass
    hashes = [(p, int(p.ahash, 16)) for p in photos if p.ahash]
    for i in range(len(hashes)):
        for j in range(i + 1, len(hashes)):
            if bin(hashes[i][1] ^ hashes[j][1]).count("1") <= R["dup_hamming"]:
                out.append(_f("info", "F05", f"写真「{hashes[i][0].name or hashes[i][0].id}」と「{hashes[j][0].name or hashes[j][0].id}」はほぼ同じ画像です",
                              target=("photo", hashes[j][0].id)))
    # 写真の劣化タグ -> 見積に必要項目
    seen_tag = defaultdict(list)
    for p in photos:
        for t in p.tags:
            if t in TAG_REQUIRES:
                seen_tag[(p.building_id, t)].append(p)
    for (bid, tag), ps in seen_tag.items():
        roles, label = TAG_REQUIRES[tag]
        ok = has_role(bid, *roles) if bid is not None else any(c.line.role in roles and c.qty > 0 for c in cl)
        if not ok:
            out.append(_f("warn", "C02", f"{bname.get(bid)}:「{tag}」の写真が{len(ps)}枚ありますが、見積に「{label}」がありません",
                          "写真の指摘事項が見積から漏れている可能性。必要なら項目追加、不要なら写真のタグを外してください",
                          ("photo", ps[0].id), "明細に該当項目を追加"))
    # 補修項目の根拠写真
    for c in cl:
        tags = ROLE_EVIDENCE.get(c.line.role or "")
        if tags and c.qty > 0:
            bid = c.line.building_id
            if not any(set(p.tags) & set(tags) for p in (photos_for(bid) if bid is not None else photos)):
                out.append(_f("warn", "C04", f"「{c.line.name}」({bname.get(bid)})の根拠となる写真(タグ: {'/'.join(tags)})がありません",
                              "補修項目は施主説明・施工前記録のため、劣化写真を登録してください", ("line", c.line.id)))
    # 面ごとの写真
    for b in buildings:
        bp = photos_for(b.id)
        if any(m.building_id == b.id for m in meas) and not any(p.part == "全景" for p in bp):
            out.append(_f("info", "C03", f"{b.name}: 全景写真がありません", target=("building", b.id)))
        faces = {(p.face or "").strip() for p in bp}
        for m in meas:
            if m.building_id == b.id and m.key == "WALL" and m.sign > 0 and m.label.strip():
                if m.photo_id is None and m.label.strip() not in faces:
                    out.append(_f("warn", "C03", f"{b.name}「{m.label}」の写真がありません", "各面の現況写真を登録(面名を一致させる)してください", ("meas", m.id)))
        if (Q(b.id, "WP_FLAT")[2] > 0 or Q(b.id, "ROOF")[2] > 0) and not any(p.part == "屋根・屋上" for p in bp):
            out.append(_f("warn", "C03", f"{b.name}: 屋根・屋上の写真がありません", target=("building", b.id)))
        if Q(b.id, "SEAL_ALL")[2] > 0 and not any(p.part == "シーリング" or "シーリング劣化" in p.tags for p in bp):
            out.append(_f("warn", "C03", f"{b.name}: シーリング部の写真がありません", target=("building", b.id)))

    # ---------- P: 提出時に必要な情報 ----------
    sev = "error" if strict else "warn"
    for val, label in ((proj.client, "宛名"), (proj.title, "工事名"), (proj.site, "現場住所"), (proj.valid_until, "有効期限")):
        if not (val or "").strip():
            out.append(_f(sev, "P01", f"{label}が未入力です"))
    # 「項目が無い/数量が合わない」系は明細タブへ誘導する
    for f in out:
        if f.code in ("C01", "B05", "B06", "B08") or (f.code == "C06" and "明細" in f.title):
            f.target = ("lines", f.target[1] if f.target else 0)
    order = {"error": 0, "warn": 1, "info": 2}
    out.sort(key=lambda f: (order[f.sev], f.code))
    return out


def summarize(findings: list[Finding]) -> dict:
    return {s: sum(1 for f in findings if f.sev == s) for s in ("error", "warn", "info")}
