"""Outbox relay: publishes outbox rows to Kafka, after the fact.

Agents only ever wait on Postgres. If Kafka is down or not configured, rows
simply wait in the outbox.
"""

from __future__ import annotations

import asyncio
import json
import logging

from psycopg_pool import AsyncConnectionPool

log = logging.getLogger(__name__)


async def relay_forever(pool: AsyncConnectionPool, bootstrap: str, every: float = 1.0) -> None:
    try:
        from aiokafka import AIOKafkaProducer
    except ImportError:
        log.warning("KAFKA_BOOTSTRAP_SERVERS is set but aiokafka is not installed; "
                    "install the 'kafka' extra. Events stay in the outbox.")
        return
    producer = None
    while True:
        try:
            if producer is None:
                producer = AIOKafkaProducer(bootstrap_servers=bootstrap)
                await producer.start()
            async with pool.connection() as conn:
                cur = await conn.execute(
                    """SELECT id, topic, key, payload FROM outbox
                       WHERE published_at IS NULL ORDER BY id LIMIT 100
                       FOR UPDATE SKIP LOCKED"""
                )
                rows = await cur.fetchall()
                for r in rows:
                    await producer.send_and_wait(
                        r["topic"],
                        json.dumps(r["payload"]).encode(),
                        key=(r["key"] or "").encode(),
                    )
                if rows:
                    await conn.execute(
                        "UPDATE outbox SET published_at = now() WHERE id = ANY(%s)",
                        ([r["id"] for r in rows],),
                    )
        except asyncio.CancelledError:
            break
        except Exception as e:  # keep relaying after Kafka hiccups
            log.warning("outbox relay: %s", e)
            if producer is not None:
                try:
                    await producer.stop()
                except Exception:
                    pass
                producer = None
            await asyncio.sleep(5)
            continue
        await asyncio.sleep(every)
    if producer is not None:
        await producer.stop()
