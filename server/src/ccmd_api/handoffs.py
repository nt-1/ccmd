"""Handoffs: the contract every transfer of work uses (UC1)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from psycopg.types.json import Jsonb

from .agents import accepts, addressed_to, canonical
from .db import enqueue
from .ids import new_id
from .models import ApproveIn, Handoff, HandoffIn, PickupIn

router = APIRouter(prefix="/v1/handoffs", tags=["handoffs"])


def _row_to_handoff(r: dict) -> Handoff:
    return Handoff(
        id=r["id"],
        project=r["project"],
        **{"from": {"agent": r["from_agent"], "person": r["from_person"], "session": r["from_session"]}},
        to={"agent": r["to_agent"], "person": r["to_person"]},
        goal=r["goal"],
        done_means=r["done_means"],
        context=r["context"],
        artifacts=r["artifacts"],
        open_questions=r["open_questions"],
        checkpoint=r["checkpoint"],
        status=r["status"],
        created_at=r["created_at"],
        approved_by=r["approved_by"],
        approved_at=r["approved_at"],
        picked_up_by=r["picked_up_by"],
        picked_up_at=r["picked_up_at"],
        delivered_to=r.get("delivered_to"),
        delivery_error=r.get("delivery_error"),
    )


async def _publish(request: Request, conn, h: Handoff, event: str) -> None:
    await enqueue(conn, "handoffs", h.id, {"event": event, "handoff": h.model_dump(mode="json")})


@router.post("", status_code=201, response_model=Handoff)
async def create_handoff(body: HandoffIn, request: Request) -> Handoff:
    hid = new_id("hof")
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(
            """
            INSERT INTO handoffs (id, project, from_agent, from_person, from_session,
                to_agent, to_person, goal, done_means, context, artifacts,
                open_questions, checkpoint)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING *
            """,
            (
                hid, body.project, body.from_.agent, body.from_.person, body.from_.session,
                canonical(body.to.agent), body.to.person, body.goal, body.done_means,
                Jsonb(body.context.model_dump()), Jsonb(body.artifacts),
                Jsonb(body.open_questions), body.checkpoint,
            ),
        )
        h = _row_to_handoff(await cur.fetchone())
        await _publish(request, conn, h, "created")
    request.app.state.mirror.write_handoff(h)
    return await _deliver(request, h)


async def _deliver(request: Request, h: Handoff) -> Handoff:
    """Hand it to an agent that cannot connect (Gemini web), when ready."""
    if h.to.agent != "gemini" or h.status != "open":
        return h
    if h.checkpoint == "approve" and not h.approved_at:
        return h
    from .gemini import deliver  # imports this module

    return await deliver(request, h)


@router.get("", response_model=list[Handoff])
async def list_handoffs(
    request: Request,
    status: str | None = None,
    project: str | None = None,
    to: str | None = Query(None, description="Agent name; also matches handoffs to 'any' and to its family"),
    limit: int = Query(20, le=200),
) -> list[Handoff]:
    where, args = [], []
    if status:
        where.append("status = %s")
        args.append(status)
    if project:
        where.append("project = %s")
        args.append(project)
    if to:
        where.append("to_agent = ANY(%s)")
        args.append(addressed_to(to))
    sql = "SELECT * FROM handoffs"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC LIMIT %s"
    args.append(limit)
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(sql, args)
        return [_row_to_handoff(r) for r in await cur.fetchall()]


@router.get("/{hid}", response_model=Handoff)
async def get_handoff(hid: str, request: Request) -> Handoff:
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute("SELECT * FROM handoffs WHERE id = %s", (hid,))
        r = await cur.fetchone()
    if not r:
        raise HTTPException(404, f"handoff {hid} not found")
    return _row_to_handoff(r)


@router.post("/{hid}/approve", response_model=Handoff)
async def approve_handoff(hid: str, body: ApproveIn, request: Request) -> Handoff:
    """A human approves a handoff whose checkpoint is 'approve'."""
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(
            """
            UPDATE handoffs SET approved_by = %s, approved_at = now()
            WHERE id = %s AND status = 'open' RETURNING *
            """,
            (body.person, hid),
        )
        r = await cur.fetchone()
        if not r:
            raise HTTPException(409, f"handoff {hid} is not open")
        h = _row_to_handoff(r)
        await _publish(request, conn, h, "approved")
    request.app.state.mirror.write_handoff(h)
    return await _deliver(request, h)


@router.post("/{hid}/pickup", response_model=Handoff)
async def pickup_handoff(hid: str, body: PickupIn, request: Request) -> Handoff:
    """Claim a handoff. Atomic: only one agent can pick it up."""
    body = body.model_copy(update={"agent": canonical(body.agent)})
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute("SELECT * FROM handoffs WHERE id = %s FOR UPDATE", (hid,))
        r = await cur.fetchone()
        if not r:
            raise HTTPException(404, f"handoff {hid} not found")
        if r["status"] != "open":
            raise HTTPException(409, f"handoff {hid} is {r['status']} (by {r['picked_up_by']})")
        if not accepts(r["to_agent"], body.agent):
            raise HTTPException(409, f"handoff {hid} is for {r['to_agent']}, not {body.agent}")
        if r["checkpoint"] == "approve" and not r["approved_at"]:
            raise HTTPException(
                409, f"handoff {hid} waits for a human: run `ccmd approve {hid}` first"
            )
        cur = await conn.execute(
            """
            UPDATE handoffs SET status = 'picked_up', picked_up_by = %s,
                picked_up_session = %s, picked_up_at = now()
            WHERE id = %s RETURNING *
            """,
            (body.agent, body.session, hid),
        )
        h = _row_to_handoff(await cur.fetchone())
        await _publish(request, conn, h, "picked_up")
    request.app.state.mirror.write_handoff(h)
    return h


@router.post("/{hid}/cancel", response_model=Handoff)
async def cancel_handoff(hid: str, request: Request) -> Handoff:
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(
            "UPDATE handoffs SET status = 'cancelled' WHERE id = %s AND status = 'open' RETURNING *",
            (hid,),
        )
        r = await cur.fetchone()
        if not r:
            raise HTTPException(409, f"handoff {hid} is not open")
        h = _row_to_handoff(r)
        await _publish(request, conn, h, "cancelled")
    request.app.state.mirror.write_handoff(h)
    return h
