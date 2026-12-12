"""実ブラウザ(Chromium)での通し確認。Playwright/Chromium が無い環境では自動でスキップする"""
import os
import re
import socket
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def live_server():
    import uvicorn
    from mitsumori.main import app
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    t.join(timeout=5)


def test_full_flow_in_real_browser(live_server):
    with sync_api.sync_playwright() as p:
        br, last = None, None
        for exe in (None, os.getenv("CHROMIUM_PATH"), "/opt/pw-browsers/chromium"):
            if exe is not None and not os.path.exists(exe):
                continue
            try:
                br = p.chromium.launch(**({"executable_path": exe, "args": ["--no-sandbox"]} if exe else {}))
                break
            except Exception as ex:  # pragma: no cover
                last = ex
        if br is None:
            pytest.skip(f"Chromium を起動できません: {last}")
        pg = br.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(live_server + "/")
        pg.fill("input[name=title]", "E2E工事")
        pg.fill("input[name=client]", "テスト様")
        pg.click("text=作成して計測へ")
        pg.wait_for_url(re.compile(r"/p/\d+$"))
        pid = pg.url.rstrip("/").split("/")[-1]
        assert pg.locator(".flash.err").count() == 0
        pg.goto(f"{live_server}/p/{pid}/measure")
        row = pg.locator("tr.mrow").last
        row.locator(".mkey").select_option("WALL")
        row.locator("input[name=label]").fill("北面")
        row.locator(".f-w").fill("１０")        # 全角数字
        row.locator(".f-h").fill("5.5")
        row.locator("text=追加").click()
        pg.wait_for_url(re.compile(r"/measure\?msg="))      # 同じページへ戻る(Referer が効いている)
        assert pg.locator(".flash.ok").count() == 1 and "55.00" in pg.content()
        pg.goto(f"{live_server}/p/{pid}/lines")
        form = pg.locator("form[action$='/lines/add']").first
        form.locator("select[name=template]").select_option("wall_paint")
        form.locator("button").click()
        pg.wait_for_url(re.compile(r"/lines\?msg="))
        assert "55.00" in pg.content() and pg.locator(".lrow").count() >= 5
        pg.goto(f"{live_server}/p/{pid}/preview")
        assert "御 見 積 書" in pg.content()
        assert errors == []
        br.close()
