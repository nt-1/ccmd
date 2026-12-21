"""Handoff links (/h/<token>) for chats with no connector, such as Gemini web."""

from fastapi.testclient import TestClient

from ccmd_api.main import create_app

from .test_handoffs import CONTRACT
from .test_remote import (  # noqa: F401 (fixture)
    PUBLIC,
    call,
    connect,
    pub,
    public_settings,
)

TO_GEMINI = {**CONTRACT, "to": {"agent": "gemini"}}


def token_of(link: dict) -> str:
    return link["path"].removeprefix("/h/")


def test_link_picks_up_and_can_be_reread(client, db):
    h = client.post("/v1/handoffs", json=TO_GEMINI).json()
    client.post("/v1/memory", json={"scope": "project", "scope_name": "ccmd", "kind": "decision",
                                    "text": "links are plain text"})
    client.post("/v1/memory", json={"scope": "person", "scope_name": "alice",
                                    "text": "private to alice"})
    r = client.post(f"/v1/handoffs/{h['id']}/links", json={})
    assert r.status_code == 201, r.text
    link = r.json()
    assert link["agent"] == "gemini" and link["url"] is None  # no public address set
    assert link["path"].startswith("/h/") and len(token_of(link)) >= 40

    page = client.get(link["path"])
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/plain")
    assert page.headers["cache-control"] == "no-store"
    assert "Add the usage command" in page.text and "metrics temporality differs" in page.text
    assert "links are plain text" in page.text and "private to alice" not in page.text
    assert "no CCMD tools" in page.text

    got = client.get(f"/v1/handoffs/{h['id']}").json()
    assert got["status"] == "picked_up" and got["picked_up_by"] == "gemini"
    assert client.get(link["path"]).status_code == 200  # Gemini may fetch twice
    # Only the hash is stored
    (stored,) = db.execute("SELECT token_hash FROM handoff_links").fetchone()
    assert stored != token_of(link)


def test_link_rules(client, db):
    codex = client.post("/v1/handoffs", json=CONTRACT).json()
    assert client.post(f"/v1/handoffs/{codex['id']}/links", json={}).status_code == 409
    assert client.post("/v1/handoffs/hof_nope/links", json={}).status_code == 404
    gated = client.post("/v1/handoffs", json={**TO_GEMINI, "checkpoint": "approve"}).json()
    r = client.post(f"/v1/handoffs/{gated['id']}/links", json={})
    assert r.status_code == 409 and "approve" in r.json()["detail"]
    assert client.post(f"/v1/handoffs/{gated['id']}/links", json={"ttl_hours": 999}).status_code == 422

    h = client.post("/v1/handoffs", json={**CONTRACT, "to": {"agent": "any"}}).json()
    link = client.post(f"/v1/handoffs/{h['id']}/links", json={}).json()
    assert client.get("/h/not-a-real-token").status_code == 404
    # Picked up elsewhere first: the link no longer opens it
    client.post(f"/v1/handoffs/{h['id']}/pickup", json={"agent": "codex"})
    r = client.get(link["path"])
    assert r.status_code == 410 and "codex" in r.text

    h = client.post("/v1/handoffs", json=TO_GEMINI).json()
    link = client.post(f"/v1/handoffs/{h['id']}/links", json={}).json()
    assert client.delete(f"/v1/handoffs/{h['id']}/links").json() == {"revoked": 1}
    assert client.get(link["path"]).status_code == 404
    assert client.get(f"/v1/handoffs/{h['id']}").json()["status"] == "open"

    h = client.post("/v1/handoffs", json=TO_GEMINI).json()
    link = client.post(f"/v1/handoffs/{h['id']}/links", json={}).json()
    db.execute("UPDATE handoff_links SET expires_at = now() - interval '1 minute'")
    db.commit()
    assert client.get(link["path"]).status_code == 404

    h = client.post("/v1/handoffs", json=TO_GEMINI).json()
    link = client.post(f"/v1/handoffs/{h['id']}/links", json={}).json()
    db.execute("UPDATE handoff_links SET opens = 20 WHERE handoff_id = %s", (h["id"],))
    db.commit()
    assert client.get(link["path"]).status_code == 404


def test_public_api_without_google_serves_links_only(client):
    # `client` prepared the database; this is the tunnel-only setup.
    settings = public_settings(google_client_id=None, google_client_secret=None,
                               allowed_emails=frozenset(), api_token=None)
    with TestClient(create_app(settings), base_url=PUBLIC) as tunnel:
        h = client.post("/v1/handoffs", json=TO_GEMINI).json()
        link = client.post(f"/v1/handoffs/{h['id']}/links", json={}).json()
        assert tunnel.get(link["path"]).status_code == 200
        assert tunnel.get("/healthz").status_code == 200
        assert tunnel.get("/v1/handoffs").status_code == 401
        assert tunnel.post("/mcp", json={}).status_code == 401
        assert tunnel.get("/.well-known/oauth-authorization-server").status_code == 404
        # And a link made there carries the public address
        h = client.post("/v1/handoffs", json=TO_GEMINI).json()
        with TestClient(create_app(public_settings(api_token="t")), base_url=PUBLIC) as signed:
            r = signed.post(f"/v1/handoffs/{h['id']}/links", json={},
                            headers={"Authorization": "Bearer t"})
            assert r.json()["url"].startswith(PUBLIC + "/h/")


def test_mcp_tool_makes_a_link(pub):  # noqa: F811
    access = connect(pub)["access_token"]
    h = pub.post("/v1/handoffs", json=TO_GEMINI, headers={"Authorization": "Bearer static-secret"}).json()
    res = call(pub, access, "handoff_link", project="ccmd")
    text = res["content"][0]["text"]
    assert not res["isError"] and h["id"] in text and PUBLIC + "/h/" in text
    url = next(w for w in text.split() if w.startswith(PUBLIC + "/h/"))
    assert "Add the usage command" in pub.get(url.removeprefix(PUBLIC)).text
