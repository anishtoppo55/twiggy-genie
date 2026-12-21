"""Shared fixtures. Tests run against a dedicated Postgres database (TEST_DATABASE_URL)."""

import os
from pathlib import Path

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://twiggy@127.0.0.1:5433/twiggy_test"
)
# Must be set before any app module reads settings.
os.environ["TWIGGY_ENV_FILE"] = "/nonexistent/.env"
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["JWT_SECRET"] = "test-secret-0123456789abcdef0123456789abcdef"
os.environ["ENFORCE_OPEN_HOURS"] = "false"
os.environ["GEMINI_API_KEY"] = ""
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["STATUS_STEP_SECONDS"] = "30"
os.environ["CONFIRMATION_TTL_SECONDS"] = "300"
# Time/weather ranking off by default so results don't depend on the wall clock or the network;
# tests/integration/test_suggestions.py passes an explicit context.
os.environ["SUGGESTIONS_ENABLED"] = "false"
os.environ["WEATHER_ENABLED"] = "false"
for _k in ("API_BASE_URL", "MCP_RESOURCE_URL", "PUBLIC_HOST", "WEB_ORIGIN", "MCP_URL", "GEMINI_MODEL"):
    os.environ.pop(_k, None)

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

BACKEND_DIR = Path(__file__).resolve().parents[1]
LIVE: dict = {}


def _reset_schema() -> None:
    engine = create_engine(TEST_DATABASE_URL)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["database_url"] = TEST_DATABASE_URL
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")


@pytest.fixture(scope="session")
def seeded_db():
    """Fresh schema + seeded catalogue, once per test session."""
    from app.db import session_scope
    from app.seed import seed

    _reset_schema()
    with session_scope() as session:
        report = seed(session)
    return report


@pytest.fixture
def db(seeded_db):
    from app.db import get_sessionmaker

    session = get_sessionmaker()()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture(scope="session")
def make_user(seeded_db):
    """Factory: create a committed user with the given profile; returns (user_id, bearer_token)."""
    from app.auth import create_access_token
    from app.db import session_scope
    from app.services.users import create_user

    def _make(diet="veg", allergens=(), city="Bengaluru", budget=None, lat=None, lng=None, address=None):
        with session_scope() as s:
            u = create_user(s, email=None, password_hash=None, city=city, diet=diet, allergens=list(allergens),
                            default_budget_inr=budget, lat=lat, lng=lng, address=address, is_eval=True)
            uid = u.id
        return uid, create_access_token(uid, is_eval=True)

    return _make


@pytest.fixture
def load_user(db):
    from app.models import User

    def _load(uid):
        return db.get(User, uid)

    return _load


@pytest.fixture(scope="session")
def app(seeded_db):
    from app.main import create_app

    return create_app()


@pytest.fixture(scope="session")
def client(app):
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def live_server(seeded_db):
    """Real uvicorn server on a random port (needed for MCP auth tests and request-lifecycle behavior)."""
    import socket
    import threading
    import time

    import uvicorn

    from app.main import create_app

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    live_app = create_app()
    LIVE["app"] = live_app
    LIVE["url"] = f"http://127.0.0.1:{port}"
    config = uvicorn.Config(live_app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.time() + 20
    while not server.started:
        if time.time() > deadline:
            raise RuntimeError("live server did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)
