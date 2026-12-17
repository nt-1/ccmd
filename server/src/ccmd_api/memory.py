"""Shared memory: Postgres is the source of truth (design section 5)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from psycopg.types.json import Jsonb

from .db import enqueue
from .ids import new_id
from .models import MemoryIn, MemoryItem

router = APIRouter(prefix="/v1/memory", tags=["memory"])

_COLS = """id, scope_type AS scope, scope_name, kind, text, refs, author_agent,
           author_person, replaces, replaced_by, created_at"""


@router.post("", status_code=201, response_model=MemoryItem)
async def remember(body: MemoryIn, request: Request) -> MemoryItem:
    if body.scope != "shared" and not body.scope_name:
        raise HTTPException(422, f"scope '{body.scope}' needs a scope_name")
    mid = new_id("mem")
    retired: MemoryItem | None = None
    async with request.app.state.pool.connection() as conn:
        if body.replaces:
            cur = await conn.execute(
                f"SELECT {_COLS} FROM memory_items WHERE id = %s FOR UPDATE", (body.replaces,)
            )
            old = await cur.fetchone()
            if not old:
                raise HTTPException(404, f"memory item {body.replaces} not found")
            if old["replaced_by"]:
                raise HTTPException(
                    409, f"{body.replaces} was already replaced by {old['replaced_by']}"
                )
        cur = await conn.execute(
            f"""
            INSERT INTO memory_items (id, scope_type, scope_name, kind, text, refs,
                author_agent, author_person, replaces)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING {_COLS}
            """,
            (
                mid, body.scope, body.scope_name if body.scope != "shared" else "",
                body.kind, body.text, Jsonb(body.refs), body.author_agent,
                body.author_person, body.replaces,
            ),
        )
        item = MemoryItem(**await cur.fetchone())
        if body.replaces:
            cur = await conn.execute(
                f"UPDATE memory_items SET replaced_by = %s WHERE id = %s RETURNING {_COLS}",
                (mid, body.replaces),
            )
            retired = MemoryItem(**await cur.fetchone())
        await enqueue(conn, "memory", mid, {"event": "written", "item": item.model_dump(mode="json")})
    request.app.state.mirror.write_memory(item)
    if retired:
        request.app.state.mirror.write_memory(retired)
    return item


@router.get("", response_model=list[MemoryItem])
async def recall(
    request: Request,
    q: str | None = Query(None, description="Full-text query"),
    scope: str | None = None,
    scope_name: str | None = None,
    kind: str | None = None,
    project: str | None = Query(
        None, description="Shortcut: this project's items plus shared and person items"
    ),
    person: str | None = None,
    include_replaced: bool = False,
    limit: int = Query(20, le=200),
) -> list[MemoryItem]:
    where, args = [], []
    if not include_replaced:
        where.append("replaced_by IS NULL")
    if scope:
        where.append("scope_type = %s")
        args.append(scope)
    if scope_name:
        where.append("scope_name = %s")
        args.append(scope_name)
    if kind:
        where.append("kind = %s")
        args.append(kind)
    if project is not None:
        alts = ["(scope_type = 'project' AND scope_name = %s)", "scope_type = 'shared'"]
        args.append(project)
        if person:
            alts.append("(scope_type = 'person' AND scope_name = %s)")
            args.append(person)
        where.append("(" + " OR ".join(alts) + ")")
    order = "created_at DESC"
    if q:
        # Match whole words (ranked) or, failing that, any substring.
        where.append("(tsv @@ websearch_to_tsquery('english', %s) OR text ILIKE %s)")
        args += [q, f"%{q}%"]
        order = "ts_rank(tsv, websearch_to_tsquery('english', %s)) DESC, created_at DESC"
    sql = f"SELECT {_COLS} FROM memory_items"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += f" ORDER BY {order} LIMIT %s"
    if q:
        args.append(q)
    args.append(limit)
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(sql, args)
        return [MemoryItem(**r) for r in await cur.fetchall()]


@router.get("/{mid}", response_model=MemoryItem)
async def get_item(mid: str, request: Request) -> MemoryItem:
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(f"SELECT {_COLS} FROM memory_items WHERE id = %s", (mid,))
        r = await cur.fetchone()
    if not r:
        raise HTTPException(404, f"memory item {mid} not found")
    return MemoryItem(**r)
