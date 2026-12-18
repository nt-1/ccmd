from fastapi.testclient import TestClient

from ccmd_api.config import Settings
from ccmd_api.main import create_app

from .conftest import DB


def test_token_required_when_set(client):  # client fixture prepares the DB
    app = create_app(Settings(database_url=DB, api_token="s3cret", memory_dir=None,
                              kafka_bootstrap=None))
    with TestClient(app) as c:
        assert c.get("/healthz").status_code == 200
        assert c.get("/v1/handoffs").status_code == 401
        ok = c.get("/v1/handoffs", headers={"Authorization": "Bearer s3cret"})
        assert ok.status_code == 200
