from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

TEST_TMP_DIR = Path(tempfile.mkdtemp(prefix="payresolve_backend_tests_"))
TEST_DB_PATH = TEST_TMP_DIR / "payresolve_test.db"
TEST_AGENT_STATE_PATH = TEST_TMP_DIR / "agent_state.json"
TEST_BACKUP_DIR = TEST_TMP_DIR / "backups"

os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB_PATH.as_posix()}"
os.environ["AUTO_SEED"] = "false"
os.environ["DEMO_MODEL"] = "script"
os.environ["ENABLE_REAL_MODEL"] = "false"
os.environ["AGNES_API_KEY"] = ""
os.environ["AGNES_KEY_FILE"] = ""
os.environ["PAYMENT_MODE"] = "local_simulator"
os.environ["QUEUE_MODE"] = "inline"
os.environ["PROVIDER_CREDENTIALS_JSON"] = "{}"
os.environ["SESSION_SECRET"] = "pytest-session-secret"
os.environ["WEBHOOK_SECRET"] = "pytest-webhook-secret"
os.environ["AGENT_STATE_FILE"] = str(TEST_AGENT_STATE_PATH)
os.environ["BACKUP_DIR"] = str(TEST_BACKUP_DIR)

from app.config import get_settings  # noqa: E402
from app.db import SessionLocal, reset_schema  # noqa: E402
from app.domain.seed import DEMO_USERS, DEMO_PASSWORD, seed_demo  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _remove_test_files():
    yield
    shutil.rmtree(TEST_TMP_DIR, ignore_errors=True)


@pytest.fixture()
def seeded_env():
    reset_schema()
    with SessionLocal() as db:
        seed_demo(db, run_initial_reconciliation=True)
    if TEST_AGENT_STATE_PATH.exists():
        TEST_AGENT_STATE_PATH.unlink()
    if TEST_BACKUP_DIR.exists():
        shutil.rmtree(TEST_BACKUP_DIR, ignore_errors=True)
    TEST_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    yield


@pytest.fixture()
def db(seeded_env):
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(seeded_env):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def test_client(client):
    return client


@pytest.fixture()
def login_as(client):
    settings = get_settings()

    def _login(role: str = "operator") -> dict[str, str]:
        user = next(item for item in DEMO_USERS if item["role"] == role)
        client.cookies.clear()
        response = client.post(
            "/api/auth/login",
            json={"email": user["email"], "password": DEMO_PASSWORD},
        )
        assert response.status_code == 200, response.text
        token = client.cookies.get(settings.cookie_name)
        assert token
        client.cookies.clear()
        return {"Authorization": f"Bearer {token}"}

    return _login


@pytest.fixture()
def auth_headers(login_as):
    return login_as
