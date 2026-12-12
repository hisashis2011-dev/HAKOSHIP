import os
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", BASE / "data"))
PHOTO_DIR = DATA_DIR / "photos"
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DATA_DIR / 'estimate.db'}")
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "25"))
# 外部から開く場合のみホスト名を追加(例: ALLOWED_HOSTS=pc-name.local)。既定はこのPCだけ
ALLOWED_HOSTS = {h.strip().lower() for h in os.getenv("ALLOWED_HOSTS", "").split(",") if h.strip()} | {"localhost", "127.0.0.1", "::1", "testserver"}
RULES_JSON = DATA_DIR / "rules.json"

DATA_DIR.mkdir(parents=True, exist_ok=True)
PHOTO_DIR.mkdir(parents=True, exist_ok=True)
COMPANY = {"name": os.getenv("COMPANY_NAME", ""), "address": os.getenv("COMPANY_ADDRESS", ""),
           "tel": os.getenv("COMPANY_TEL", ""), "reg": os.getenv("COMPANY_INVOICE_NO", "")}
