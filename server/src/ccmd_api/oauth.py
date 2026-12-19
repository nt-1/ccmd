"""OAuth 2.1 for remote MCP clients (plan step 4b).

CCMD is its own small authorization server, so claude.ai, ChatGPT and other
remote MCP clients can connect without any setup on their side:

1. The client calls /mcp without a token and gets 401, pointing at
   /.well-known/oauth-protected-resource, which names this server as the
   authorization server.
2. The client identifies itself, either by registering (DCR, RFC 7591) or by
   giving the https URL of its Client ID Metadata Document (CIMD).
3. /oauth/authorize shows a consent page naming the client and where it will
   send you back. "Continue with Google" sends you to Google.
4. Google confirms who you are. Only emails in CCMD_ALLOWED_EMAILS get in.
5. The client swaps the one-time code (with its PKCE verifier) for a 1-hour
   access token and a refresh token. Refresh tokens rotate on every use; reusing
   an old one revokes the whole sign-in.

Codes and tokens are stored as SHA-256 hashes only.
"""

from __future__ import annotations

import base64
import hashlib
import html
import ipaddress
import json
import secrets
import socket
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from psycopg.types.json import Jsonb

from .config import Settings

router = APIRouter(tags=["oauth"], include_in_schema=False)

SCOPE = "ccmd"
ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=30)
CODE_TTL = timedelta(minutes=5)
PENDING_TTL = timedelta(minutes=10)
MAX_CLIENTS = 1000
COOKIE = "ccmd_oauth"

GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")


@dataclass(frozen=True)
class Identity:
    """Who is calling /mcp: the person (from Google) and the agent (from the client)."""

    email: str
    agent: str
    client_id: str


# ---------- helpers ----------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def resource_url(s: Settings) -> str:
    return f"{s.public_url}/mcp"


def resource_metadata_url(s: Settings) -> str:
    return f"{s.public_url}/.well-known/oauth-protected-resource/mcp"


def agent_for(client_name: str) -> str:
    """A stable agent name from the client's self-declared name."""
    n = client_name.lower()
    if "claude code" in n:
        return "claude-code"
    if "claude" in n:
        return "claude-ai"
    if "chatgpt" in n or "openai" in n:
        return "chatgpt"
    if "gemini" in n:
        return "gemini"
    slug = "".join(c if c.isalnum() else "-" for c in n).strip("-")
    return slug[:40] or "remote"


def _is_loopback(host: str | None) -> bool:
    return host in ("localhost", "127.0.0.1", "::1")


def _valid_redirect(uri: str) -> bool:
    u = urlsplit(uri)
    if u.fragment:
        return False
    return u.scheme == "https" or (u.scheme == "http" and _is_loopback(u.hostname))


def redirect_allowed(uri: str, registered: list[str]) -> bool:
    """Exact match, or a loopback redirect on any port (RFC 8252 section 7.3)."""
    if uri in registered:
        return True
    u = urlsplit(uri)
    if u.scheme != "http" or not _is_loopback(u.hostname):
        return False
    for r in registered:
        v = urlsplit(r)
        if (v.scheme, v.hostname, v.path, v.query) == ("http", u.hostname, u.path, u.query):
            return True
    return False


def _oauth_error(error: str, desc: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": desc}, status_code=status,
                        headers={"Cache-Control": "no-store"})


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem;color:#222}}
button{{font:inherit;padding:.6rem 1.2rem;border-radius:6px;border:1px solid #888;background:#111;color:#fff;cursor:pointer}}
code{{background:#f2f2f2;padding:.1rem .3rem;border-radius:4px}}</style></head>
<body><h1>{html.escape(title)}</h1>{body}</body></html>"""
    return HTMLResponse(doc, status_code=status, headers={
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": "frame-ancestors 'none'",
        "Cache-Control": "no-store",
    })


def _redirect_with(uri: str, params: dict[str, str]) -> RedirectResponse:
    sep = "&" if urlsplit(uri).query else "?"
    return RedirectResponse(uri + sep + urlencode(params), status_code=302)


# ---------- discovery ----------

@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/mcp")
async def protected_resource(request: Request) -> JSONResponse:
    s = _settings(request)
    return JSONResponse({
        "resource": resource_url(s),
        "authorization_servers": [s.public_url],
        "scopes_supported": [SCOPE],
        "bearer_methods_supported": ["header"],
        "resource_name": "CCMD",
    })


@router.get("/.well-known/oauth-authorization-server")
@router.get("/.well-known/openid-configuration")
async def authorization_server(request: Request) -> JSONResponse:
    base = _settings(request).public_url
    return JSONResponse({
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "client_id_metadata_document_supported": True,
        "scopes_supported": [SCOPE],
        "authorization_response_iss_parameter_supported": True,
    })


# ---------- clients: DCR and CIMD ----------

@router.post("/oauth/register")
async def register(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        return _oauth_error("invalid_client_metadata", "body must be JSON")
    if not isinstance(body, dict):
        return _oauth_error("invalid_client_metadata", "body must be a JSON object")
    uris = body.get("redirect_uris")
    if (not isinstance(uris, list) or not uris or len(uris) > 10
            or not all(isinstance(u, str) and len(u) < 2000 and _valid_redirect(u) for u in uris)):
        return _oauth_error("invalid_redirect_uri",
                            "redirect_uris must be https, or http on localhost")
    name = str(body.get("client_name") or "")[:200]
    client_id = "cli_" + secrets.token_urlsafe(16)
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) AS n FROM oauth_clients WHERE kind = 'dcr'")
        if (await cur.fetchone())["n"] >= MAX_CLIENTS:
            return _oauth_error("invalid_client_metadata", "too many registered clients")
        await conn.execute(
            "INSERT INTO oauth_clients (client_id, client_name, redirect_uris, kind)"
            " VALUES (%s, %s, %s, 'dcr')",
            (client_id, name, Jsonb(uris)),
        )
    return JSONResponse({
        "client_id": client_id,
        "client_id_issued_at": int(_now().timestamp()),
        "client_name": name,
        "redirect_uris": uris,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }, status_code=201)


def _public_host(host: str) -> bool:
    """True if every address the host resolves to is public (no SSRF to the LAN)."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0]).is_global for i in infos)


async def fetch_client_metadata(url: str) -> dict[str, Any]:
    """Fetch a Client ID Metadata Document. Overridable in tests."""
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname or u.path in ("", "/"):
        raise ValueError("client_id URL must be https with a path")
    if not _public_host(u.hostname):
        raise ValueError("client_id URL must resolve to a public address")
    async with httpx.AsyncClient(timeout=5, follow_redirects=False) as http:
        async with http.stream("GET", url, headers={"Accept": "application/json"}) as r:
            if r.status_code != 200:
                raise ValueError(f"client metadata returned HTTP {r.status_code}")
            data = b""
            async for chunk in r.aiter_bytes():
                data += chunk
                if len(data) > 64 * 1024:
                    raise ValueError("client metadata too large")
    doc = json.loads(data)
    if not isinstance(doc, dict) or doc.get("client_id") != url:
        raise ValueError("client metadata client_id does not match its URL")
    return doc


async def _client(request: Request, client_id: str) -> dict | None:
    """Look up a client; fetch (and cache for a day) a CIMD client by URL."""
    pool = request.app.state.pool
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT * FROM oauth_clients WHERE client_id = %s", (client_id,))
        row = await cur.fetchone()
    if row and (row["kind"] == "dcr" or row["fetched_at"] > _now() - timedelta(days=1)):
        return row
    if not client_id.startswith("https://"):
        return None
    doc = await request.app.state.fetch_client_metadata(client_id)
    uris = doc.get("redirect_uris")
    if not isinstance(uris, list) or not all(isinstance(u, str) and _valid_redirect(u) for u in uris):
        raise ValueError("client metadata has no valid redirect_uris")
    name = str(doc.get("client_name") or urlsplit(client_id).hostname)[:200]
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            INSERT INTO oauth_clients (client_id, client_name, redirect_uris, kind)
            VALUES (%s, %s, %s, 'cimd')
            ON CONFLICT (client_id) DO UPDATE SET client_name = EXCLUDED.client_name,
                redirect_uris = EXCLUDED.redirect_uris, fetched_at = now()
            RETURNING *
            """,
            (client_id, name, Jsonb(uris)),
        )
        return await cur.fetchone()


# ---------- authorize: consent page, then Google ----------

@router.get("/oauth/authorize")
async def authorize(request: Request) -> Response:
    q = request.query_params
    client_id, redirect_uri = q.get("client_id", ""), q.get("redirect_uri", "")
    try:
        client = await _client(request, client_id) if client_id else None
    except (ValueError, httpx.HTTPError) as e:
        return _page("Can't connect", f"<p>{html.escape(str(e))}</p>", 400)
    if not client:
        return _page("Can't connect", "<p>Unknown client.</p>", 400)
    if not redirect_uri or not redirect_allowed(redirect_uri, client["redirect_uris"]):
        return _page("Can't connect", "<p>This return address is not registered for the client.</p>", 400)

    # From here, errors go back to the client.
    state = q.get("state")

    def fail(error: str, desc: str) -> RedirectResponse:
        params = {"error": error, "error_description": desc, "iss": _settings(request).public_url}
        if state:
            params["state"] = state
        return _redirect_with(redirect_uri, params)

    if q.get("response_type") != "code":
        return fail("unsupported_response_type", "only response_type=code is supported")
    if not q.get("code_challenge") or q.get("code_challenge_method") != "S256":
        return fail("invalid_request", "PKCE with S256 is required")
    resource = q.get("resource")
    if resource and resource.rstrip("/") != resource_url(_settings(request)):
        return fail("invalid_target", "unknown resource")

    pid = secrets.token_urlsafe(32)
    async with request.app.state.pool.connection() as conn:
        await conn.execute("DELETE FROM oauth_pending WHERE created_at < %s", (_now() - PENDING_TTL,))
        await conn.execute(
            "INSERT INTO oauth_pending (id, client_id, redirect_uri, code_challenge, client_state)"
            " VALUES (%s, %s, %s, %s, %s)",
            (pid, client_id, redirect_uri, q["code_challenge"], state),
        )
    name = client["client_name"] or client_id
    host = urlsplit(redirect_uri).hostname
    warn = ""
    if _is_loopback(host):
        warn = ("<p><strong>This returns to a program on your own computer.</strong> "
                "Only continue if you just started this from an app you trust.</p>")
    return _page("Connect to CCMD", f"""
<p><strong>{html.escape(name)}</strong> wants to use your CCMD: shared memory,
handoffs and usage.</p>
<p>After you sign in, you go back to <code>{html.escape(host or "")}</code>.</p>{warn}
<form method="post" action="/oauth/consent">
<input type="hidden" name="pending" value="{html.escape(pid)}">
<button type="submit">Continue with Google</button></form>""")


@router.post("/oauth/consent")
async def consent(request: Request) -> Response:
    form = await request.form()
    pid = str(form.get("pending", ""))
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT 1 FROM oauth_pending WHERE id = %s AND created_at > %s",
            (pid, _now() - PENDING_TTL),
        )
        if not await cur.fetchone():
            return _page("Sign-in expired", "<p>Start again from the app.</p>", 400)
    s = _settings(request)
    params = {
        "client_id": s.google_client_id,
        "redirect_uri": f"{s.public_url}/oauth/google/callback",
        "response_type": "code",
        "scope": "openid email",
        "state": pid,
        "prompt": "select_account",
    }
    if len(s.allowed_emails) == 1:
        params["login_hint"] = next(iter(s.allowed_emails))
    resp = RedirectResponse(f"{GOOGLE_AUTH}?{urlencode(params)}", status_code=303)
    # Binds the Google callback to this browser, so a sign-in started by
    # someone else can't be finished in yours.
    resp.set_cookie(COOKIE, pid, max_age=int(PENDING_TTL.total_seconds()), httponly=True,
                    secure=True, samesite="lax", path="/oauth/")
    return resp


def _jwt_payload(token: str) -> dict[str, Any]:
    part = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


async def exchange_google_code(s: Settings, code: str) -> dict[str, Any]:
    """Swap Google's code for an ID token and return its claims. Overridable in tests.

    The ID token comes straight from Google's token endpoint over TLS, so its
    signature need not be checked (OpenID Connect Core 3.1.3.7, rule 6).
    """
    async with httpx.AsyncClient(timeout=10) as http:
        r = await http.post(GOOGLE_TOKEN, data={
            "code": code,
            "client_id": s.google_client_id,
            "client_secret": s.google_client_secret,
            "redirect_uri": f"{s.public_url}/oauth/google/callback",
            "grant_type": "authorization_code",
        })
    if r.status_code != 200:
        raise ValueError(f"Google refused the sign-in (HTTP {r.status_code})")
    return _jwt_payload(r.json()["id_token"])


@router.get("/oauth/google/callback")
async def google_callback(request: Request) -> Response:
    s = _settings(request)
    q = request.query_params
    pid = q.get("state", "")
    if not pid or not secrets.compare_digest(request.cookies.get(COOKIE, ""), pid):
        return _page("Sign-in failed", "<p>This sign-in was started in another browser. "
                     "Start again from the app.</p>", 400)
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(
            "DELETE FROM oauth_pending WHERE id = %s AND created_at > %s RETURNING *",
            (pid, _now() - PENDING_TTL),
        )
        pending = await cur.fetchone()
    if not pending:
        return _page("Sign-in expired", "<p>Start again from the app.</p>", 400)

    def back(params: dict[str, str]) -> RedirectResponse:
        params["iss"] = s.public_url
        if pending["client_state"]:
            params["state"] = pending["client_state"]
        resp = _redirect_with(pending["redirect_uri"], params)
        resp.delete_cookie(COOKIE, path="/oauth/")
        return resp

    if q.get("error"):
        return back({"error": "access_denied", "error_description": "Google sign-in cancelled"})
    try:
        claims = await request.app.state.exchange_google_code(s, q.get("code", ""))
    except (ValueError, KeyError, httpx.HTTPError) as e:
        return _page("Sign-in failed", f"<p>{html.escape(str(e))}</p>", 502)
    email = str(claims.get("email", "")).lower()
    ok = (
        claims.get("iss") in GOOGLE_ISSUERS
        and claims.get("aud") == s.google_client_id
        and float(claims.get("exp", 0)) > _now().timestamp()
        and claims.get("email_verified") is True
        and email in s.allowed_emails
    )
    if not ok:
        return _page("Not allowed", f"<p>The Google account <code>{html.escape(email or '?')}</code> "
                     "can't use this CCMD. Ask its owner to add it to "
                     "<code>CCMD_ALLOWED_EMAILS</code>.</p>", 403)
    code = secrets.token_urlsafe(32)
    async with request.app.state.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO oauth_codes (code_hash, client_id, redirect_uri, code_challenge, email,"
            " expires_at) VALUES (%s, %s, %s, %s, %s, %s)",
            (_hash(code), pending["client_id"], pending["redirect_uri"],
             pending["code_challenge"], email, _now() + CODE_TTL),
        )
    return back({"code": code})


# ---------- token ----------

async def _issue(conn, grant_id: str, client_id: str, agent: str, email: str) -> dict:
    access, refresh = "ccmd_at_" + secrets.token_urlsafe(32), "ccmd_rt_" + secrets.token_urlsafe(32)
    for tok, kind, ttl in ((access, "access", ACCESS_TTL), (refresh, "refresh", REFRESH_TTL)):
        await conn.execute(
            "INSERT INTO oauth_tokens (token_hash, kind, grant_id, client_id, agent, email,"
            " expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (_hash(tok), kind, grant_id, client_id, agent, email, _now() + ttl),
        )
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": int(ACCESS_TTL.total_seconds()),
        "refresh_token": refresh,
        "scope": SCOPE,
    }


def _pkce_ok(verifier: str, challenge: str) -> bool:
    digest = hashlib.sha256(verifier.encode()).digest()
    expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return 43 <= len(verifier) <= 128 and secrets.compare_digest(expected, challenge)


@router.post("/oauth/token")
async def token(request: Request) -> JSONResponse:
    form = await request.form()
    f = {k: str(v) for k, v in form.items()}
    grant = f.get("grant_type")
    client_id = f.get("client_id", "")
    pool = request.app.state.pool
    if grant == "authorization_code":
        async with pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE oauth_codes SET used_at = now() WHERE code_hash = %s AND used_at IS NULL"
                " RETURNING *",
                (_hash(f.get("code", "")),),
            )
            c = await cur.fetchone()
            if (not c or c["expires_at"] < _now() or c["client_id"] != client_id
                    or c["redirect_uri"] != f.get("redirect_uri")
                    or not _pkce_ok(f.get("code_verifier", ""), c["code_challenge"])):
                return _oauth_error("invalid_grant", "code is invalid, expired or already used")
            cur = await conn.execute(
                "SELECT client_name FROM oauth_clients WHERE client_id = %s", (client_id,))
            row = await cur.fetchone()
            agent = agent_for(row["client_name"] if row else "")
            body = await _issue(conn, secrets.token_urlsafe(16), client_id, agent, c["email"])
        return JSONResponse(body, headers={"Cache-Control": "no-store"})
    if grant == "refresh_token":
        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM oauth_tokens WHERE token_hash = %s AND kind = 'refresh' FOR UPDATE",
                (_hash(f.get("refresh_token", "")),),
            )
            t = await cur.fetchone()
            if not t or t["client_id"] != client_id:
                return _oauth_error("invalid_grant", "unknown refresh token")
            if t["revoked_at"]:
                # An old refresh token came back: someone may have copied it.
                # End the whole sign-in.
                await conn.execute(
                    "UPDATE oauth_tokens SET revoked_at = now() WHERE grant_id = %s"
                    " AND revoked_at IS NULL", (t["grant_id"],))
                return _oauth_error("invalid_grant", "refresh token was already used")
            if t["expires_at"] < _now() or t["email"] not in _settings(request).allowed_emails:
                return _oauth_error("invalid_grant", "refresh token expired")
            await conn.execute(
                "UPDATE oauth_tokens SET revoked_at = now() WHERE token_hash = %s", (t["token_hash"],))
            body = await _issue(conn, t["grant_id"], client_id, t["agent"], t["email"])
        return JSONResponse(body, headers={"Cache-Control": "no-store"})
    return _oauth_error("unsupported_grant_type", "use authorization_code or refresh_token")


async def verify_access_token(request: Request, token: str) -> Identity | None:
    if not token.startswith("ccmd_at_"):
        return None
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT * FROM oauth_tokens WHERE token_hash = %s AND kind = 'access'"
            " AND revoked_at IS NULL AND expires_at > now()",
            (_hash(token),),
        )
        t = await cur.fetchone()
    if not t or t["email"] not in _settings(request).allowed_emails:
        return None
    return Identity(email=t["email"], agent=t["agent"], client_id=t["client_id"])


def unauthorized(s: Settings, invalid: bool) -> JSONResponse:
    challenge = f'Bearer resource_metadata="{resource_metadata_url(s)}", scope="{SCOPE}"'
    if invalid:
        challenge += ', error="invalid_token"'
    return JSONResponse({"detail": "sign in required"}, status_code=401,
                        headers={"WWW-Authenticate": challenge})
