"""Usage: what each agent used, from OpenTelemetry (design principle 1).

The OTel Collector receives telemetry from Claude Code, Codex CLI and Gemini
CLI in whatever protocol they speak, and forwards logs to this API as OTLP
JSON (see ops/otel-collector.yaml). We keep one row per model request.

Event names are taken from each CLI's docs as of Dec 2026; they change
between releases, so parsing is deliberately forgiving.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from .db import enqueue
from .models import UsageIn, UsageRow

router = APIRouter(tags=["usage"])

# event name -> (agent, {our column: [their attribute names]})
_EVENTS: dict[str, tuple[str, dict[str, list[str]]]] = {
    "claude_code.api_request": (
        "claude-code",
        {
            "input_tokens": ["input_tokens"],
            "output_tokens": ["output_tokens"],
            "cache_read_tokens": ["cache_read_tokens"],
            "cache_write_tokens": ["cache_creation_tokens"],
        },
    ),
    "codex.sse_event": (
        "codex",
        {
            "input_tokens": ["input_token_count"],
            "output_tokens": ["output_token_count"],
            "cache_read_tokens": ["cached_token_count"],
            "reasoning_tokens": ["reasoning_token_count"],
        },
    ),
    "gemini_cli.api_response": (
        "gemini",
        {
            "input_tokens": ["input_token_count"],
            "output_tokens": ["output_token_count"],
            "cache_read_tokens": ["cached_content_token_count"],
            "reasoning_tokens": ["thoughts_token_count"],
        },
    ),
}
_SESSION_KEYS = ["session.id", "conversation.id", "session_id"]
_TOKEN_COLS = [
    "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens",
]


def _value(v: dict[str, Any]) -> Any:
    for k in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if k in v:
            return v[k]
    return None


def _attrs(items: list[dict] | None) -> dict[str, Any]:
    return {a["key"]: _value(a.get("value", {})) for a in items or []}


def _int(x: Any) -> int:
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return 0


def parse_otlp_logs(payload: dict) -> list[dict]:
    """Turn an OTLP/JSON logs export into usage rows. Unknown events are skipped."""
    rows = []
    for rl in payload.get("resourceLogs", []):
        res = _attrs(rl.get("resource", {}).get("attributes"))
        for sl in rl.get("scopeLogs", []):
            for rec in sl.get("logRecords", []):
                attrs = {**res, **_attrs(rec.get("attributes"))}
                body = _value(rec.get("body", {})) if rec.get("body") else None
                name = attrs.get("event.name") or body or ""
                # Claude Code sets event.name to "api_request" and the body to
                # the full "claude_code.api_request".
                match = next(
                    (k for k in _EVENTS if name == k or (body == k) or k.endswith("." + name)),
                    None,
                )
                if not match:
                    continue
                agent, fields = _EVENTS[match]
                row = {c: 0 for c in _TOKEN_COLS}
                for col, keys in fields.items():
                    row[col] = sum(_int(attrs.get(k)) for k in keys)
                if not any(row.values()):
                    continue  # e.g. Codex SSE events other than response.completed
                cost = attrs.get("cost_usd")
                ts = rec.get("timeUnixNano") or rec.get("observedTimeUnixNano")
                rows.append({
                    **row,
                    "agent": agent,
                    "session_id": next((str(attrs[k]) for k in _SESSION_KEYS if attrs.get(k)), None),
                    "model": attrs.get("model"),
                    "cost_usd": float(cost) if cost is not None else None,
                    "observed_at": (
                        datetime.fromtimestamp(_int(ts) / 1e9, tz=timezone.utc)
                        if _int(ts) else datetime.now(timezone.utc)
                    ),
                })
    return rows


async def _insert(conn, rows: list[dict]) -> None:
    for r in rows:
        await conn.execute(
            """
            INSERT INTO usage_events (agent, session_id, model, input_tokens, output_tokens,
                cache_read_tokens, cache_write_tokens, reasoning_tokens, cost_usd, observed_at)
            VALUES (%(agent)s, %(session_id)s, %(model)s, %(input_tokens)s, %(output_tokens)s,
                %(cache_read_tokens)s, %(cache_write_tokens)s, %(reasoning_tokens)s,
                %(cost_usd)s, %(observed_at)s)
            """,
            r,
        )
        await enqueue(conn, "usage", r["agent"], r)


@router.post("/otlp/v1/logs")
async def otlp_logs(request: Request) -> dict:
    if "json" not in request.headers.get("content-type", ""):
        raise HTTPException(415, "send OTLP as JSON (otlphttp exporter with encoding: json)")
    rows = parse_otlp_logs(await request.json())
    if rows:
        async with request.app.state.pool.connection() as conn:
            await _insert(conn, rows)
    return {"partialSuccess": {}}


@router.post("/otlp/v1/metrics")
@router.post("/otlp/v1/traces")
async def otlp_ignored() -> dict:
    """Accepted and dropped: v1 counts usage from log events only."""
    return {"partialSuccess": {}}


@router.post("/v1/usage", status_code=201)
async def post_usage(body: UsageIn, request: Request) -> dict:
    row = {**body.model_dump(), "observed_at": datetime.now(timezone.utc)}
    async with request.app.state.pool.connection() as conn:
        await _insert(conn, [row])
    return {"ok": True}


def parse_since(since: str) -> datetime:
    """'7d', '24h', '30m' or an ISO date."""
    now = datetime.now(timezone.utc)
    units = {"d": "days", "h": "hours", "m": "minutes", "w": "weeks"}
    if since and since[-1] in units and since[:-1].isdigit():
        return now - timedelta(**{units[since[-1]]: int(since[:-1])})
    try:
        dt = datetime.fromisoformat(since)
    except ValueError as e:
        raise HTTPException(422, f"bad since: {since!r} (use 7d, 24h or an ISO date)") from e
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@router.get("/v1/usage", response_model=list[UsageRow])
async def usage(
    request: Request,
    since: str = "7d",
    by: str = Query("agent", pattern="^(agent|model|session|day)$"),
) -> list[UsageRow]:
    key = {
        "agent": "agent",
        "model": "agent || ' ' || coalesce(model, '?')",
        "session": "agent || ' ' || coalesce(session_id, '?')",
        "day": "to_char(observed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') || ' ' || agent",
    }[by]
    sql = f"""
        SELECT {key} AS key,
               count(DISTINCT session_id) AS sessions,
               count(*) AS requests,
               sum(input_tokens) AS input_tokens,
               sum(output_tokens) AS output_tokens,
               sum(cache_read_tokens) AS cache_read_tokens,
               sum(cache_write_tokens) AS cache_write_tokens,
               sum(reasoning_tokens) AS reasoning_tokens,
               sum(cost_usd) AS cost_usd
        FROM usage_events WHERE observed_at >= %s
        GROUP BY 1 ORDER BY 1
    """
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(sql, (parse_since(since),))
        return [UsageRow(**r) for r in await cur.fetchall()]
