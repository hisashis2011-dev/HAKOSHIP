#!/usr/bin/env bash
# 見積書作成アプリをこのPCで起動する(初回は: ./start.sh --demo でサンプル案件つき)
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements.txt
exec python -m mitsumori "$@"
