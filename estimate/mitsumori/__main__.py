"""起動: python -m mitsumori [--demo] [--port 8765]"""
import argparse

import uvicorn


def main():
    ap = argparse.ArgumentParser(description="見積書作成アプリ(ローカル)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1", help="既定はこのPCのみ。社内LANへ公開する場合は 0.0.0.0 と ALLOWED_HOSTS を設定")
    ap.add_argument("--demo", action="store_true", help="デモ案件を1件作成してから起動")
    a = ap.parse_args()
    if a.demo:
        from .db import SessionLocal
        from .demo import create_demo
        with SessionLocal() as db:
            p = create_demo(db)
            print(f"デモ案件を作成しました: /p/{p.id}")
    uvicorn.run("mitsumori.main:app", host=a.host, port=a.port)


main()
