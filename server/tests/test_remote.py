"""Remote MCP over HTTP with OAuth (plan step 4b)."""

import base64
import hashlib
import re
import secrets
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from ccmd_api.config import Settings
from ccmd_api.main import create_app

from .conftest import DB

PUBLIC = "https://ccmd.example.ts.net"
GOOGLE_ID = "gid.apps.googleusercontent.com"
CLAUDE_CB = "https://claude.ai/api/mcp/auth_callback"
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}


def public_settings(**kw) -> Settings:
    base = dict(database_url=DB, api_token="static-secret", memory_dir=None, kafka_bootstrap=None,
                public_url=PUBLIC, google_client_id=GOOGLE_ID, google_client_secret="gsecret",
                allowed_emails=frozenset({"me@example.com"}), person="antoine")
    return Settings(**{**base, **kw})


@pytest.fixture
def pub(client):  # `client` prepares a clean database
    app = create_app(public_settings())
    google = {"email": "me@example.com"}

    async def fake_google(s, code):
        assert code == "google-code"
        return {"iss": "https://accounts.google.com", "aud": GOOGLE_ID, "exp": 9e9,
                "email_verified": True, "email": google["email"]}

    async def fake_cimd(url):
        return {"client_id": url, "client_name": "ChatGPT",
                "redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"]}

    app.state.exchange_google_code = fake_google
    app.state.fetch_client_metadata = fake_cimd
    with TestClient(app, base_url=PUBLIC) as c:
        c.google = google
        yield c


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    return verifier, challenge.decode()


def sign_in(c, client_id, redirect=CLAUDE_CB, verifier=None, challenge=None):
    """Run the browser part of the flow; return the code sent back to the client."""
    if not verifier:
        verifier, challenge = pkce()
    r = c.get("/oauth/authorize", params={
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code",
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz",
        "resource": f"{PUBLIC}/mcp"})
    assert r.status_code == 200, r.text
    pending = re.search(r'name="pending" value="([^"]+)"', r.text).group(1)
    r = c.post("/oauth/consent", data={"pending": pending}, follow_redirects=False)
    assert r.status_code == 303
    google = parse_qs(urlsplit(r.headers["location"]).query)
    assert google["client_id"] == [GOOGLE_ID] and google["state"] == [pending]
    r = c.get("/oauth/google/callback", params={"code": "google-code", "state": pending},
              follow_redirects=False)
    return r, verifier


def register(c, name="Claude", uris=(CLAUDE_CB,)) -> str:
    r = c.post("/oauth/register", json={"client_name": name, "redirect_uris": list(uris)})
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def connect(c) -> dict:
    cid = register(c)
    r, verifier = sign_in(c, cid)
    assert r.status_code == 302
    back = parse_qs(urlsplit(r.headers["location"]).query)
    assert back["state"] == ["xyz"] and back["iss"] == [PUBLIC]
    r = c.post("/oauth/token", data={
        "grant_type": "authorization_code", "code": back["code"][0], "client_id": cid,
        "redirect_uri": CLAUDE_CB, "code_verifier": verifier})
    assert r.status_code == 200, r.text
    return {**r.json(), "client_id": cid}


def rpc(c, method, params=None, token=None, id=1):
    h = dict(MCP_HEADERS)
    if token:
        h["Authorization"] = f"Bearer {token}"
    return c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": id, "method": method,
                                            "params": params or {}})


def call(c, token, tool, **args) -> dict:
    r = rpc(c, "tools/call", {"name": tool, "arguments": args}, token)
    assert r.status_code == 200, r.text
    return r.json()["result"]


def test_discovery(pub):
    r = rpc(pub, "tools/list")
    assert r.status_code == 401
    assert f'resource_metadata="{PUBLIC}/.well-known/oauth-protected-resource/mcp"' in \
        r.headers["www-authenticate"]
    prm = pub.get("/.well-known/oauth-protected-resource/mcp").json()
    assert prm["resource"] == f"{PUBLIC}/mcp" and prm["authorization_servers"] == [PUBLIC]
    meta = pub.get("/.well-known/oauth-authorization-server").json()
    assert meta["issuer"] == PUBLIC
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert meta["client_id_metadata_document_supported"] is True
    assert "none" in meta["token_endpoint_auth_methods_supported"]


def test_full_flow_then_tools(pub):
    tok = connect(pub)
    assert tok["token_type"] == "Bearer" and tok["expires_in"] == 3600
    access = tok["access_token"]
    tools = [t["name"] for t in rpc(pub, "tools/list", token=access).json()["result"]["tools"]]
    assert set(tools) == {"handoff", "pickup", "handoff_link", "list_handoffs", "remember", "recall",
                          "usage"}

    res = call(pub, access, "remember", text="Cloud chats reach CCMD over /mcp", kind="decision",
               project="ccmd")
    assert not res["isError"] and "Remembered mem_" in res["content"][0]["text"]
    res = call(pub, access, "recall", query="cloud chats", project="ccmd")
    text = res["content"][0]["text"]
    assert "Cloud chats reach CCMD" in text and "by claude-ai" in text

    res = call(pub, access, "handoff", goal="Try it from Codex", done_means="works",
               project="ccmd", to="codex", decisions=[{"what": "Google sign-in", "why": "simple"}])
    hid = re.search(r"hof_\w+", res["content"][0]["text"]).group(0)
    h = pub.get(f"/v1/handoffs/{hid}", headers={"Authorization": "Bearer static-secret"}).json()
    assert h["from"] == {"agent": "claude-ai", "person": "antoine", "session": None}

    # A handoff to claude-ai can be picked up remotely, with the briefing.
    pub.post("/v1/handoffs", headers={"Authorization": "Bearer static-secret"}, json={
        "from": {"agent": "codex"}, "to": {"agent": "claude-ai"}, "project": "ccmd",
        "goal": "Review the design", "context": {"constraints": ["no new deps"]}})
    res = call(pub, access, "pickup", project="ccmd")
    text = res["content"][0]["text"]
    assert "## Goal\nReview the design" in text and "- no new deps" in text
    assert "You (claude-ai) have picked this up." in text
    assert "Cloud chats reach CCMD" in text  # project memory comes with it


def test_tool_errors_are_reported(pub):
    access = connect(pub)["access_token"]
    res = call(pub, access, "remember", text="no project given")
    assert res["isError"] and "name the project" in res["content"][0]["text"]


def test_oauth_token_only_opens_mcp(pub):
    access = connect(pub)["access_token"]
    assert pub.get("/v1/memory", headers={"Authorization": f"Bearer {access}"}).status_code == 401
    assert pub.get("/v1/memory").status_code == 401
    ok = pub.get("/v1/memory", headers={"Authorization": "Bearer static-secret"})
    assert ok.status_code == 200
    assert pub.get("/healthz").status_code == 200
    bad = rpc(pub, "tools/list", token="ccmd_at_nope")
    assert bad.status_code == 401 and 'error="invalid_token"' in bad.headers["www-authenticate"]


def test_refresh_rotates_and_reuse_revokes(pub):
    tok = connect(pub)
    cid = tok["client_id"]
    r = pub.post("/oauth/token", data={"grant_type": "refresh_token",
                                       "refresh_token": tok["refresh_token"], "client_id": cid})
    assert r.status_code == 200
    new = r.json()
    assert new["refresh_token"] != tok["refresh_token"]
    assert rpc(pub, "tools/list", token=new["access_token"]).status_code == 200
    # Replaying the old refresh token ends the whole sign-in.
    r = pub.post("/oauth/token", data={"grant_type": "refresh_token",
                                       "refresh_token": tok["refresh_token"], "client_id": cid})
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert rpc(pub, "tools/list", token=new["access_token"]).status_code == 401
    r = pub.post("/oauth/token", data={"grant_type": "refresh_token",
                                       "refresh_token": new["refresh_token"], "client_id": cid})
    assert r.json()["error"] == "invalid_grant"


def test_code_needs_right_verifier_and_is_single_use(pub):
    cid = register(pub)
    r, verifier = sign_in(pub, cid)
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    form = {"grant_type": "authorization_code", "code": code, "client_id": cid,
            "redirect_uri": CLAUDE_CB, "code_verifier": "x" * 50}
    assert pub.post("/oauth/token", data=form).json()["error"] == "invalid_grant"
    # The failed attempt burned the code.
    form["code_verifier"] = verifier
    assert pub.post("/oauth/token", data=form).json()["error"] == "invalid_grant"


def test_only_allowed_emails(pub):
    pub.google["email"] = "someone@else.com"
    r, _ = sign_in(pub, register(pub))
    assert r.status_code == 403 and "someone@else.com" in r.text


def test_callback_must_come_from_same_browser(pub):
    cid = register(pub)
    verifier, challenge = pkce()
    r = pub.get("/oauth/authorize", params={
        "client_id": cid, "redirect_uri": CLAUDE_CB, "response_type": "code",
        "code_challenge": challenge, "code_challenge_method": "S256"})
    pending = re.search(r'name="pending" value="([^"]+)"', r.text).group(1)
    pub.cookies.clear()
    r = pub.get("/oauth/google/callback", params={"code": "google-code", "state": pending})
    assert r.status_code == 400


def test_authorize_rejects_bad_requests(pub):
    cid = register(pub)
    _, challenge = pkce()
    base = {"client_id": cid, "response_type": "code", "code_challenge": challenge,
            "code_challenge_method": "S256"}
    r = pub.get("/oauth/authorize", params={**base, "redirect_uri": "https://evil.example/cb"})
    assert r.status_code == 400  # unregistered redirect: never redirect there
    r = pub.get("/oauth/authorize", params={**base, "redirect_uri": CLAUDE_CB,
                                            "code_challenge_method": "plain"},
                follow_redirects=False)
    assert r.status_code == 302 and "error=invalid_request" in r.headers["location"]
    r = pub.get("/oauth/authorize", params={**base, "client_id": "cli_unknown",
                                            "redirect_uri": CLAUDE_CB})
    assert r.status_code == 400
    assert pub.post("/oauth/register", json={"redirect_uris": ["http://evil.example/cb"]}
                    ).status_code == 400


def test_loopback_redirect_any_port(pub):
    cid = register(pub, name="Claude Code", uris=["http://localhost/callback"])
    r, _ = sign_in(pub, cid, redirect="http://localhost:53117/callback")
    assert r.status_code == 302 and r.headers["location"].startswith("http://localhost:53117/")


def test_client_id_metadata_document(pub):
    cid = "https://chatgpt.com/oauth/client.json"
    r, verifier = sign_in(pub, cid, redirect="https://chatgpt.com/connector_platform_oauth_redirect")
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    tok = pub.post("/oauth/token", data={
        "grant_type": "authorization_code", "code": code, "client_id": cid,
        "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
        "code_verifier": verifier}).json()
    res = call(pub, tok["access_token"], "remember", text="from chatgpt", scope="shared")
    assert "shared" in res["content"][0]["text"]
    items = pub.get("/v1/memory", params={"q": "from chatgpt"},
                    headers={"Authorization": "Bearer static-secret"}).json()
    assert items[0]["author_agent"] == "chatgpt"


def test_public_mode_needs_sign_in_settings():
    with pytest.raises(RuntimeError, match="GOOGLE_CLIENT_ID"):
        create_app(public_settings(google_client_id=None))
    with pytest.raises(RuntimeError, match="https"):
        create_app(public_settings(public_url="http://insecure"))
    with pytest.raises(RuntimeError, match="CCMD_PUBLIC_URL"):
        create_app(public_settings(public_url=None, require_public=True))


def test_local_mode_has_no_oauth_and_open_mcp(client):
    assert client.get("/.well-known/oauth-authorization-server").status_code == 404
    r = rpc(client, "tools/list")
    assert r.status_code == 200 and len(r.json()["result"]["tools"]) == 7


def test_tool_names_match_the_cli():
    """Keep `ccmd mcp` (Go, stdio) and /mcp (Python, HTTP) in step."""
    go = Path(__file__).resolve().parents[2] / "cli" / "mcp.go"
    if not go.exists():
        pytest.skip("cli/ not present")
    go_names = set(re.findall(r'^\s*Name:\s*"(\w+)"', go.read_text(), re.M))
    app = create_app(Settings(database_url=DB, api_token=None, memory_dir=None,
                              kafka_bootstrap=None))
    with TestClient(app) as c:
        names = {t["name"] for t in rpc(c, "tools/list").json()["result"]["tools"]}
    assert names == go_names
