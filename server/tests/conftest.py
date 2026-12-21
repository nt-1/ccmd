import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from ccmd_api.config import Settings, default_database_url
from ccmd_api.main import create_app

DB = os.environ.get("CCMD_TEST_DATABASE_URL") or default_database_url("ccmd_test")


def _ensure_db() -> None:
    """Create the test database next to the dev one if it is missing."""
    try:
        psycopg.connect(DB, connect_timeout=2).close()
    except psycopg.OperationalError as e:
        if "does not exist" not in str(e):
            raise
        info = psycopg.conninfo.conninfo_to_dict(DB)
        name = info.pop("dbname")
        admin = psycopg.conninfo.make_conninfo(**{**info, "dbname": "postgres"})
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{name}"')


@pytest.fixture
def client(tmp_path):
    try:
        _ensure_db()
        with psycopg.connect(DB, connect_timeout=2) as conn:
            conn.execute(
                "DROP TABLE IF EXISTS handoff_links, outbox, usage_events, memory_items, handoffs,"
                " oauth_clients, oauth_pending, oauth_codes, oauth_tokens CASCADE"
            )
    except psycopg.OperationalError:
        pytest.skip(f"no test database at {DB}")
    settings = Settings(database_url=DB, api_token=None, memory_dir=tmp_path / "memory",
                        kafka_bootstrap=None)
    with TestClient(create_app(settings)) as c:
        c.memory_dir = tmp_path / "memory"
        yield c


@pytest.fixture
def db():
    with psycopg.connect(DB) as conn:
        yield conn
