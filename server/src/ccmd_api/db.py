"""Postgres access: a connection pool and the idempotent schema."""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool


def make_pool(database_url: str) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        database_url,
        min_size=1,
        max_size=10,
        open=False,
        kwargs={"row_factory": dict_row, "autocommit": False},
    )


async def apply_schema(pool: AsyncConnectionPool) -> None:
    sql = files("ccmd_api").joinpath("schema.sql").read_text()
    async with pool.connection() as conn:
        await conn.execute(sql)


async def enqueue(conn: Any, topic: str, key: str, payload: dict) -> None:
    """Write an event to the outbox, inside the caller's transaction."""
    await conn.execute(
        "INSERT INTO outbox (topic, key, payload) VALUES (%s, %s, %s)",
        (topic, key, Jsonb(json.loads(json.dumps(payload, default=str)))),
    )
