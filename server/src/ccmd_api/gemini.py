"""Gemini web: handoffs to `gemini` go to the person's Gemini Notebook.

When a handoff for gemini is created (or approved, if it waits for a human),
CCMD adds its briefing to the notebook and marks it picked up by gemini: from
then on Gemini has it, CCMD cannot see whether it was read. If adding fails,
the handoff stays open with the reason, and `POST /v1/handoffs/{id}/notebook`
(`ccmd notebook push <id>`) tries again.
"""

from __future__ import annotations

import logging
from datetime import UTC

from fastapi import APIRouter, HTTPException, Request

from . import handoffs, memory, remote_mcp
from .models import Handoff
from .notebook import NotebookError

log = logging.getLogger(__name__)
router = APIRouter(tags=["gemini"])
AGENT = "gemini"
SESSION = "notebook"


def source_title(h: Handoff) -> str:
    when = h.created_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return f"{when} · {h.id} · {h.goal}"[:500]


async def deliver(request: Request, h: Handoff) -> Handoff:
    """Add the briefing to the notebook; never raises (the handoff is saved)."""
    nb = request.app.state.notebook
    # Project and shared memory only: person-scoped items stay off Google.
    mem = await memory.recall(
        request, q=None, scope=None, scope_name=None, kind=None, project=h.project or "",
        person=None, include_replaced=False, limit=15)
    text = remote_mcp.render_briefing(h, mem, claimed=True, agent=AGENT, via_notebook=True)
    try:
        await nb.add(source_title(h), text)
        error = None
    except NotebookError as e:
        error = str(e)
    except Exception as e:  # a network error must not lose the handoff
        log.exception("gemini notebook: delivery of %s failed", h.id)
        error = f"could not reach Google: {e.__class__.__name__}"
    async with request.app.state.pool.connection() as conn:
        if error:
            cur = await conn.execute(
                "UPDATE handoffs SET delivery_error = %s WHERE id = %s RETURNING *",
                (error, h.id))
            return handoffs._row_to_handoff(await cur.fetchone())
        cur = await conn.execute(
            """
            UPDATE handoffs SET status = 'picked_up', picked_up_by = %s,
                picked_up_session = %s, picked_up_at = now(),
                delivered_to = %s, delivered_at = now(), delivery_error = NULL
            WHERE id = %s AND status = 'open' RETURNING *
            """,
            (AGENT, SESSION, nb.title, h.id),
        )
        r = await cur.fetchone()
        if not r:  # picked up elsewhere meanwhile; it is in the notebook anyway
            return await handoffs.get_handoff(h.id, request)
        h = handoffs._row_to_handoff(r)
        await handoffs._publish(request, conn, h, "picked_up")
    request.app.state.mirror.write_handoff(h)
    return h


@router.post("/v1/handoffs/{hid}/notebook", response_model=Handoff)
async def push(hid: str, request: Request) -> Handoff:
    """Send (again) an open handoff for gemini to the notebook."""
    h = await handoffs.get_handoff(hid, request)
    if h.to.agent != AGENT:
        raise HTTPException(409, f"handoff {hid} is for {h.to.agent}, not {AGENT}")
    if h.status != "open":
        raise HTTPException(409, f"handoff {hid} is {h.status} (by {h.picked_up_by})")
    if h.checkpoint == "approve" and not h.approved_at:
        raise HTTPException(409, f"handoff {hid} waits for a human: run `ccmd approve {hid}` first")
    return await deliver(request, h)


@router.get("/v1/notebook")
async def status(request: Request) -> dict:
    """Is the Gemini Notebook reachable? Finds or creates it."""
    nb = request.app.state.notebook
    out = {"notebook": nb.title, "configured": nb.configured, "ok": False, "error": None}
    try:
        await nb.check()
        out["ok"] = True
    except NotebookError as e:
        out["error"] = str(e)
    except Exception as e:
        log.exception("gemini notebook: status check failed")
        out["error"] = f"could not reach Google: {e.__class__.__name__}"
    return out
