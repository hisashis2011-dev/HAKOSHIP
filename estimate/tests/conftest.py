import os
import tempfile

_tmp = tempfile.mkdtemp()
os.environ["DATA_DIR"] = _tmp          # import 前に隔離
for k in ("ANTHROPIC_API_KEY", "AI_PROVIDER", "AI_BASE_URL", "AI_MODEL"):
    os.environ.pop(k, None)

import pytest
from fastapi.testclient import TestClient

from mitsumori.db import Base, SessionLocal, engine
from mitsumori.main import app
from mitsumori import service


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        service.seed_catalog(db)
    yield


@pytest.fixture
def client():
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def db():
    with SessionLocal() as s:
        yield s
