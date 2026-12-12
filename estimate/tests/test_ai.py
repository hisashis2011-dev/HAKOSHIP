import json

import httpx
import pytest

from mitsumori import ai, models as M, service
from mitsumori.db import SessionLocal
from mitsumori.demo import create_demo


@pytest.fixture(autouse=True)
def reset_ai(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "AI_PROVIDER", "AI_BASE_URL", "AI_MODEL", "AI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    ai.breaker.fails, ai.breaker.open_until = 0, 0.0


def mock(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_disabled_by_default(client):
    assert ai.status()["enabled"] is False
    with pytest.raises(ai.AIError):
        ai.classify_photo(b"x")
    assert "AI未設定" in client.get("/").text


def test_invalid_key_is_not_enabled(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ここにキーを貼る")
    assert ai.status()["enabled"] is False


def test_classify_photo_filters_to_known_labels(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    seen = {}

    def h(req):
        seen["body"] = json.loads(req.content)
        seen["key"] = req.headers["x-api-key"]
        text = '説明です {"part": "外壁", "tags": ["クラック(ひび割れ)", "宇宙人の侵略", "錆・腐食"], "comment": "ヘアクラック"}'
        return httpx.Response(200, json={"content": [{"type": "text", "text": text}]})
    r = ai.classify_photo(b"\xff\xd8jpeg", client=mock(h))
    assert r["part"] == "外壁" and r["tags"] == ["クラック(ひび割れ)", "錆・腐食"]
    assert seen["key"] == "sk-ant-test" and seen["body"]["messages"][0]["content"][0]["type"] == "image"


def test_openai_compatible_local_provider(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "openai_compat")
    monkeypatch.setenv("AI_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("AI_MODEL", "llava")
    st = ai.status()
    assert st["enabled"] and st["external"] is False

    def h(req):
        assert str(req.url) == "http://localhost:11434/v1/chat/completions"
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"part": "屋根・屋上", "tags": [], "comment": ""}'}}]})
    assert ai.classify_photo(b"x", client=mock(h))["part"] == "屋根・屋上"


def test_failures_trip_breaker_and_never_leak(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    calls = []

    def h(req):
        calls.append(1)
        return httpx.Response(500, json={"error": {"message": "boom"}})
    for _ in range(3):
        with pytest.raises(ai.AIError):
            ai.classify_photo(b"x", client=mock(h))
    with pytest.raises(ai.AIError, match="一時停止"):
        ai.classify_photo(b"x", client=mock(h))
    assert len(calls) == 3


def test_review_summary_has_no_personal_data_and_output_is_sanitized(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    with SessionLocal() as db:
        p = create_demo(db)
        p.buildings[0].name, p.buildings[1].name = "ひまわり第一棟", "ひまわり第二棟"
        for m in p.measurements:
            m.label = "田中様宅側の" + m.label
        p.lines[0].code, p.lines[0].name = "FREE", "山田工務店への特別手配"
        p.photos[0].name = "yamada_house_front.jpg"
        db.commit()
        ctx = service.build(db, p, strict=True)
    seen = {}

    def h(req):
        seen["sent"] = json.loads(req.content)["messages"][0]["content"][0]["text"]
        out = {"findings": [{"severity": "warn", "text": "棟Aの防水立上り高さを確認"}, {"severity": "xx", "text": "y" * 500}, {"text": ""}, "bad"]}
        return httpx.Response(200, json={"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}]})
    items = ai.review_estimate(ctx, client=mock(h))
    sent = seen["sent"]
    for secret in ("サンライズ", "管理組合", "東京都", "ひまわり", "田中", "山田", "yamada", "IMG_"):
        assert secret not in sent, secret
    assert "棟A" in sent and "棟B" in sent and "(自由入力項目)" in sent
    assert [i["severity"] for i in items] == ["warn", "info"] and len(items[1]["text"]) <= 200


def test_ai_routes_apply_candidates_only_on_user_action(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setattr(ai, "_chat", lambda *a, **k: '{"part": "外壁", "tags": ["苔・藻・カビ"], "comment": "苔"}')
    with SessionLocal() as db:
        p = create_demo(db)
        ph = p.photos[0]
        pid, phid = p.id, ph.id
        before = list(ph.tags)
    assert client.post(f"/photo/{phid}/ai").status_code == 303
    with SessionLocal() as db:
        ph = db.get(M.Photo, phid)
        assert ph.tags == before and json.loads(ph.ai_json)["tags"] == ["苔・藻・カビ"]  # 判定だけでは採用されない
    client.post(f"/photo/{phid}/ai/apply")
    with SessionLocal() as db:
        assert "苔・藻・カビ" in db.get(M.Photo, phid).tags
    r = client.post(f"/p/{pid}/ai-review")
    assert r.status_code in (200, 303)
