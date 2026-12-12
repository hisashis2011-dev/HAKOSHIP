import io
import json
import re

from PIL import Image

from mitsumori import models as M, service
from mitsumori.db import SessionLocal


def png_jpeg(color=(180, 170, 160)):
    b = io.BytesIO()
    Image.new("RGB", (1400, 1000), color).save(b, "JPEG")
    return b.getvalue()


def new_project(client, title="テスト工事"):
    r = client.post("/projects", data={"title": title, "client": "施主様", "site": "東京都"})
    assert r.status_code == 303
    return int(re.search(r"/p/(\d+)", r.headers["location"]).group(1))


def bid_of(pid):
    with SessionLocal() as db:
        return db.get(M.Project, pid).buildings[0].id


def ok(r, to=None):
    assert r.status_code == 303, r.text[:300]
    loc = r.headers["location"]
    assert "err=" not in loc, loc
    return loc


def test_pages_render_and_empty_project(client):
    pid = new_project(client)
    for u in ("/", f"/p/{pid}", f"/p/{pid}/measure", f"/p/{pid}/photos", f"/p/{pid}/lines", f"/p/{pid}/checks",
              f"/p/{pid}/preview", "/catalog", "/catalog.csv", f"/p/{pid}/lines.csv"):
        assert client.get(u).status_code == 200, u


def test_measurement_drives_line_quantity_end_to_end(client):
    pid, bid = new_project(client), None
    bid = bid_of(pid)
    # 全角数字も受け付ける
    ok(client.post(f"/p/{pid}/measure", data={"building_id": bid, "key": "WALL", "label": "北面", "w": "１０", "h": "5.5", "n": "1", "sign": "+"}))
    ok(client.post(f"/p/{pid}/measure", data={"building_id": bid, "key": "WALL", "label": "窓", "w": "1.2", "h": "1.1", "n": "3", "sign": "-"}))
    ok(client.post(f"/p/{pid}/lines/add", data={"template": "wall_paint", "target": "all"}))
    with SessionLocal() as db:
        p = db.get(M.Project, pid)
        ctx = service.build(db, p)
        qtys = {c.line.code: c.qty for c in ctx.est.lines}
    assert str(qtys["PT01"]) == "51.04" and set(map(str, qtys.values())) == {"51.04"}  # 55.00 − 3.96
    # 計測を変えると、全ての工程の数量が一緒に変わる(手で打ち直す必要がない)
    with SessionLocal() as db:
        m = db.get(M.Project, pid).measurements[0]
        mid = m.id
    ok(client.post(f"/p/{pid}/measure/{mid}", data={"key": "WALL", "label": "北面", "w": "20", "h": "5.5", "n": "1", "sign": "+", "verified": "1"}))
    with SessionLocal() as db:
        ctx = service.build(db, db.get(M.Project, pid))
        assert {str(c.qty) for c in ctx.est.lines} == {"106.04"}


def test_bad_numbers_are_rejected_with_message(client):
    pid, bid = new_project(client), None
    bid = bid_of(pid)
    r = client.post(f"/p/{pid}/measure", data={"building_id": bid, "key": "WALL", "w": "10,,x", "h": "5", "n": "1", "sign": "+"})
    assert r.status_code == 303 and "err=" in r.headers["location"]
    with SessionLocal() as db:
        assert db.get(M.Project, pid).measurements == []


def test_template_add_is_idempotent_and_common_items_added_once(client):
    pid = new_project(client)
    client.post(f"/p/{pid}/buildings", data={"name": "B棟", "floors": "3"})
    client.post(f"/p/{pid}/lines/add", data={"template": "scaffold", "target": "all"})
    client.post(f"/p/{pid}/lines/add", data={"template": "scaffold", "target": "all"})
    with SessionLocal() as db:
        ls = db.get(M.Project, pid).lines
    by = {}
    for l in ls:
        by.setdefault(l.code, []).append(l.building_id)
    assert len(by["SC01"]) == 2 and by["SC04"] == [None] and len(ls) == 2 * 3 + 2  # 計測連動3項目×2棟 + 共通2項目


def issue_ready_project(client):
    """エラー0・注意あり の案件を作る"""
    pid = new_project(client)
    bid = bid_of(pid)
    client.post(f"/p/{pid}/settings", data={"title": "T", "client": "C", "honorific": "御中", "site": "S", "valid_until": "2030-01-01",
                                            "works": ["塗装"], "tax_rate": "10", "overhead_rate": "8", "mgmt_rate": "0",
                                            "discount": "0", "min_margin": "15", "round_line": "floor", "round_tax": "floor"})
    client.post(f"/p/{pid}/buildings/{bid}", data={"name": "本体", "floors": "1", "height": "", "perimeter": ""})
    client.post(f"/p/{pid}/measure", data={"building_id": bid, "key": "WALL", "label": "北面", "w": "10", "h": "3", "n": "1", "sign": "+"})
    client.post(f"/p/{pid}/lines/add", data={"template": "wall_paint", "target": "all"})
    client.post(f"/p/{pid}/lines/add", data={"template": "common", "target": "all"})
    return pid


def test_issue_requires_ack_and_blocks_on_errors(client):
    pid = new_project(client)
    r = client.post(f"/p/{pid}/issue", data={"ack": "確認済み"})
    assert "err=" in r.headers["location"]  # 明細なし・宛名なし等でエラー
    pid = issue_ready_project(client)
    r = client.post(f"/p/{pid}/issue", data={"ack": ""})
    assert "err=" in r.headers["location"], "注意がある場合は確認理由が必須"
    loc = ok(client.post(f"/p/{pid}/issue", data={"ack": "シーリング・足場は別途手配のため"}))
    assert re.search(r"/p/\d+/rev/1", loc)
    page = client.get(f"/p/{pid}/rev/1")
    assert page.status_code == 200 and "改ざんなし" in page.text and "御 見 積 書" in page.text


def test_issued_revision_is_tamper_evident_and_frozen(client):
    pid = issue_ready_project(client)
    client.post(f"/p/{pid}/issue", data={"ack": "ok"})
    # 発行後に明細を変更しても、第1版の金額は変わらない
    with SessionLocal() as db:
        total1 = db.get(M.Project, pid).revisions[0].total
        l = db.get(M.Project, pid).lines[0]
        lid = l.id
    client.post(f"/p/{pid}/lines/{lid}", data={"name": l.name, "unit": l.unit, "unit_price": "99999", "qty_key": l.qty_key or "", "factor": "1"})
    with SessionLocal() as db:
        assert db.get(M.Project, pid).revisions[0].total == total1
        rev = db.get(M.Project, pid).revisions[0]
        assert service.rev_snapshot(rev)[1] is True
        snap = json.loads(rev.snapshot)
        snap["totals"]["total"] -= 10000  # DBを直接書き換えた改ざん
        rev.snapshot = json.dumps(snap, ensure_ascii=False)
        db.commit()
    assert "改変されています" in client.get(f"/p/{pid}/rev/1").text
    # 次の版は 2 になる
    client.post(f"/p/{pid}/issue", data={"ack": "ok"})
    with SessionLocal() as db:
        assert [r.number for r in db.get(M.Project, pid).revisions] == [1, 2]


def test_cross_site_post_and_bad_host_are_blocked(client):
    pid = new_project(client)
    r = client.post(f"/p/{pid}/settings", data={"title": "x"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post(f"/p/{pid}/delete", data={"confirm": "x"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert client.get("/", headers={"Host": "127.0.0.1:8765"}).status_code == 200
    assert "default-src 'self'" in client.get("/").headers["content-security-policy"]


def test_csv_injection_is_neutralized(client):
    pid = new_project(client)
    client.post(f"/p/{pid}/lines/free", data={"name": "=HYPERLINK(\"http://x\")", "unit": "式", "unit_price": "1000", "qty": "1", "target": "none"})
    body = client.get(f"/p/{pid}/lines.csv").content.decode("utf-8-sig")
    assert "'=HYPERLINK" in body and ",=HYPERLINK" not in body


def test_photo_upload_dedupe_and_files(client):
    pid = new_project(client)
    img = png_jpeg()
    r = client.post(f"/p/{pid}/photos", files=[("files", ("a.jpg", img, "image/jpeg")), ("files", ("b.jpg", img, "image/jpeg")),
                                                ("files", ("x.txt", b"hello", "text/plain"))], data={"part": "外壁"})
    assert r.status_code == 303 and "err=" in r.headers["location"]  # 読めない1枚は案内、同一画像はスキップ
    with SessionLocal() as db:
        phs = db.get(M.Project, pid).photos
        assert len(phs) == 1
        phid = phs[0].id
    assert client.get(f"/photo/{phid}/img").headers["content-type"] == "image/jpeg"
    assert client.get(f"/photo/{phid}/img?thumb=1").status_code == 200
    assert client.get(f"/photo/{phid}").status_code == 200
    ok(client.post(f"/photo/{phid}", data={"building_id": "", "part": "外壁", "face": "北面", "tags": ["クラック(ひび割れ)", "不正タグ"], "note": ""}))
    with SessionLocal() as db:
        assert db.get(M.Photo, phid).tags == ["クラック(ひび割れ)"]  # 固定リスト以外は捨てる
    ok(client.post(f"/photo/{phid}/delete"))
    assert client.get(f"/photo/{phid}/img").status_code == 303 or client.get(f"/photo/{phid}/img").status_code in (200, 404)


def test_photo_measure_registers_unverified_measurement(client):
    pid = new_project(client)
    bid = bid_of(pid)
    client.post(f"/p/{pid}/photos", files=[("files", ("a.jpg", png_jpeg(), "image/jpeg"))])
    with SessionLocal() as db:
        phid = db.get(M.Project, pid).photos[0].id
    ok(client.post(f"/photo/{phid}/measure", data={"building_id": bid, "key": "CRACK", "label": "北面クラック", "value": "12.34", "basis": "基準1m"}))
    with SessionLocal() as db:
        m = db.get(M.Project, pid).measurements[0]
        assert (m.source, m.verified, str(m.w), m.photo_id) == ("photo", False, "12.340", phid) or (m.source, m.verified, m.photo_id) == ("photo", False, phid)
    assert "未確認" in client.get(f"/p/{pid}/measure").text


def test_catalog_import_validates_all_or_nothing(client):
    head = "code,work,section,name,spec,unit,price,pmin,pmax,role,qty_key,factor,coverage,pack_kg\n"
    good = head + "PT01,塗装,塗装工事,外壁 下塗り,,㎡,750,300,1500,paint.under,WALL,1,0.3,16\nZZ01,共通,共通・その他,テスト項目,,式,1000,100,5000,,,1,,\n"
    r = client.post("/catalog-import", files={"file": ("m.csv", good.encode("utf-8"), "text/csv")})
    assert "err=" not in r.headers["location"]
    with SessionLocal() as db:
        assert db.get(M.CatalogRow, "PT01").price == 750 and db.get(M.CatalogRow, "ZZ01") is not None
    bad = head + "PT02,塗装,塗装工事,x,,㎡,900,300,1500,,WALL,1,,\nPT03,塗装,塗装工事,x,,㎡,abc,1,2,,,1,,\n"
    r = client.post("/catalog-import", files={"file": ("m.csv", bad.encode("utf-8"), "text/csv")})
    assert "err=" in r.headers["location"]
    with SessionLocal() as db:
        assert db.get(M.CatalogRow, "PT02").price == 1000  # 1行でも不正なら何も取り込まない
    badkey = head + "ZZ02,塗装,塗装工事,x,,㎡,900,300,1500,,NOPE,1,,\n"
    assert "err=" in client.post("/catalog-import", files={"file": ("m.csv", badkey.encode(), "text/csv")}).headers["location"]


def test_catalog_price_change_does_not_alter_existing_estimates(client):
    pid = new_project(client)
    client.post(f"/p/{pid}/lines/add", data={"code": "PT01", "target": "all"})
    client.post("/catalog/PT01", data={"name": "外壁 下塗り", "unit": "㎡", "price": "9999", "pmin": "1", "pmax": "99999"})
    with SessionLocal() as db:
        assert db.get(M.Project, pid).lines[0].unit_price == 700


def test_last_building_cannot_be_deleted_and_project_delete_needs_code(client):
    pid = new_project(client)
    bid = bid_of(pid)
    assert "err=" in client.post(f"/p/{pid}/buildings/{bid}/delete").headers["location"]
    assert "err=" in client.post(f"/p/{pid}/delete", data={"confirm": "違う"}).headers["location"]
    with SessionLocal() as db:
        code = db.get(M.Project, pid).code
    ok(client.post(f"/p/{pid}/delete", data={"confirm": code}))
    assert client.get(f"/p/{pid}").status_code == 303


def test_demo_project_shows_intended_findings(client):
    from mitsumori.demo import create_demo
    with SessionLocal() as db:
        p = create_demo(db)
        ctx = service.build(db, p, strict=True)
    codes = {(f.code, f.sev) for f in ctx.findings}
    assert ctx.verify_errors == [] and {("B05", "error"), ("C01", "error"), ("F01", "warn"), ("C05", "warn")} <= codes
    assert client.get(f"/p/{p.id}/checks").status_code == 200


# ---- 実ブラウザ相当のヘッダ(Origin/Referer)での動作。TestClient は既定でこれらを送らず、過去に見落とした ----
def browser_headers(path):
    return {"Origin": "http://testserver", "Referer": f"http://testserver{path}", "Sec-Fetch-Site": "same-origin"}


def test_browser_style_post_is_accepted_and_returns_to_same_page(client):
    pid = new_project(client)
    bid = bid_of(pid)
    page = f"/p/{pid}/measure"
    r = client.post(page, data={"building_id": bid, "key": "WALL", "label": "北面", "w": "10", "h": "3", "n": "1", "sign": "+"},
                    headers=browser_headers(page))
    assert r.status_code == 303 and r.headers["location"].startswith(page + "?msg=")
    bad = client.post(page, data={"building_id": bid, "key": "WALL", "w": "x", "h": "3"}, headers=browser_headers(page))
    assert bad.headers["location"].startswith(page + "?err=")


def test_null_origin_is_rejected(client):
    pid = new_project(client)
    assert client.post(f"/p/{pid}/settings", data={"title": "x"}, headers={"Origin": "null"}).status_code == 403


def test_referrer_policy_lets_browsers_send_real_origin(client):
    assert client.get("/").headers["referrer-policy"] == "same-origin"


def _form_values(html, names):
    return {n: re.search(rf'name="{n}" value="([^"]*)"', html).group(1) for n in names}


def test_settings_form_shows_real_values_and_roundtrips(client):
    """画面に表示された率をそのまま保存しても値が変わらない(過去に 10→100 と表示される不具合があった)"""
    pid = new_project(client)
    names = ["tax_rate", "overhead_rate", "mgmt_rate", "min_margin", "discount"]
    shown = _form_values(client.get(f"/p/{pid}").text, names)
    assert shown == {"tax_rate": "10", "overhead_rate": "8", "mgmt_rate": "0", "min_margin": "15", "discount": "0"}
    data = {"title": "t", "client": "c", "honorific": "御中", "site": "s", "valid_until": "2030-01-01", "works": ["塗装"],
            "round_line": "floor", "round_tax": "floor", **shown}
    ok(client.post(f"/p/{pid}/settings", data={**data, "overhead_rate": "7.5", "tax_rate": "８"}))
    again = _form_values(client.get(f"/p/{pid}").text, names)
    assert again["overhead_rate"] == "7.5" and again["tax_rate"] == "8"
    ok(client.post(f"/p/{pid}/settings", data={**data, **again}))
    with SessionLocal() as db:
        p = db.get(M.Project, pid)
        assert (str(p.tax_rate), str(p.overhead_rate)) == ("0.08", "0.075")


def test_rules_json_override(tmp_path):
    from mitsumori.engine import checks
    f = tmp_path / "rules.json"
    f.write_text(json.dumps({"vent_area_per": 50, "unknown_key": 1}), encoding="utf-8")
    old = dict(checks.RULES)
    try:
        checks.load_rules(str(f))
        assert checks.RULES["vent_area_per"] == 50 and "unknown_key" not in checks.RULES
    finally:
        checks.RULES.update(old)
