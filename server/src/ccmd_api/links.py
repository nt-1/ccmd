"""Handoff links: a secret URL to one handoff, for chats with no connector.

Gemini web cannot add custom MCP connectors outside the US, but it can read
a web page. `ccmd pickup <id> --gemini` asks for a link here; the person pastes
it into Gemini, which reads the briefing as plain text. Opening the link picks
the handoff up for the link's agent.

The token is the only key, so: 256 random bits, stored as a SHA-256 hash, an
expiry (24 hours by default), a cap on opens, and revocation. A link opens one
handoff and nothing else. It works on the public API without sign-in.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from . import handoffs, memory, remote_mcp
from .agents import accepts, canonical
from .models import Link, LinkIn, PickupIn

router = APIRouter(prefix="/v1/handoffs", tags=["links"])
public_router = APIRouter(tags=["links"])

MAX_OPENS = 20  # a chat may fetch a page a few times; a leaked link may not
LINK_SESSION = "link"
HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@router.post("/{hid}/links", status_code=201, response_model=Link)
async def create_link(hid: str, body: LinkIn, request: Request) -> Link:
    body = body.model_copy(update={"agent": canonical(body.agent)})
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute("SELECT * FROM handoffs WHERE id = %s", (hid,))
        r = await cur.fetchone()
        if not r:
            raise HTTPException(404, f"handoff {hid} not found")
        if r["status"] != "open":
            raise HTTPException(409, f"handoff {hid} is {r['status']} (by {r['picked_up_by']})")
        if not accepts(r["to_agent"], body.agent):
            raise HTTPException(409, f"handoff {hid} is for {r['to_agent']}, not {body.agent}")
        if r["checkpoint"] == "approve" and not r["approved_at"]:
            raise HTTPException(
                409, f"handoff {hid} waits for a human: run `ccmd approve {hid}` first")
        token = secrets.token_urlsafe(32)
        expires = datetime.now(UTC) + timedelta(hours=body.ttl_hours)
        await conn.execute(
            "INSERT INTO handoff_links (token_hash, handoff_id, agent, expires_at)"
            " VALUES (%s, %s, %s, %s)",
            (_hash(token), hid, body.agent, expires),
        )
    path = f"/h/{token}"
    base = request.app.state.settings.link_base
    return Link(handoff_id=hid, agent=body.agent, path=path,
                url=base + path if base else None, expires_at=expires)


@router.delete("/{hid}/links")
async def revoke_links(hid: str, request: Request) -> dict:
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(
            "UPDATE handoff_links SET revoked_at = now()"
            " WHERE handoff_id = %s AND revoked_at IS NULL",
            (hid,),
        )
        return {"revoked": cur.rowcount}


def _text(body: str, status: int = 200) -> PlainTextResponse:
    return PlainTextResponse(body, status_code=status, headers=HEADERS)


@public_router.get("/h/{token}", include_in_schema=False)
async def open_link(token: str, request: Request) -> PlainTextResponse:
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(
            """
            UPDATE handoff_links SET opens = opens + 1, opened_at = coalesce(opened_at, now())
            WHERE token_hash = %s AND revoked_at IS NULL AND expires_at > now()
                AND opens < %s
            RETURNING handoff_id, agent
            """,
            (_hash(token), MAX_OPENS),
        )
        link = await cur.fetchone()
        if not link:
            return _text("This CCMD link has expired, was revoked or does not exist.", 404)
        cur = await conn.execute(
            "SELECT status, picked_up_by, picked_up_session FROM handoffs WHERE id = %s",
            (link["handoff_id"],),
        )
        state = await cur.fetchone()
    hid, agent = link["handoff_id"], link["agent"]
    settings = request.app.state.settings
    if state["status"] == "open":
        try:
            h = await handoffs.pickup_handoff(
                hid, PickupIn(agent=agent, person=settings.person, session=LINK_SESSION), request)
        except HTTPException as e:
            return _text(f"This handoff cannot be picked up: {e.detail}", e.status_code)
    elif (state["status"] == "picked_up" and state["picked_up_by"] == agent
          and state["picked_up_session"] == LINK_SESSION):
        h = await handoffs.get_handoff(hid, request)  # the chat reads it again
    else:
        who = f" by {state['picked_up_by']}" if state["picked_up_by"] else ""
        return _text(f"This handoff is already {state['status']}{who}.", 410)
    # Project and shared memory only: person-scoped items stay off links.
    mem = await memory.recall(
        request, q=None, scope=None, scope_name=None, kind=None, project=h.project or "",
        person=None, include_replaced=False, limit=15)
    return _text(remote_mcp.render_briefing(h, mem, claimed=True, agent=agent, via_link=True))
