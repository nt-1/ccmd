import time


def attr(k, v):
    if isinstance(v, int):
        return {"key": k, "value": {"intValue": str(v)}}
    if isinstance(v, float):
        return {"key": k, "value": {"doubleValue": v}}
    return {"key": k, "value": {"stringValue": v}}


def export(service, records):
    now = str(time.time_ns())
    return {"resourceLogs": [{
        "resource": {"attributes": [attr("service.name", service)]},
        "scopeLogs": [{"logRecords": [
            {"timeUnixNano": now, "body": {"stringValue": body},
             "attributes": [attr(k, v) for k, v in attrs.items()]}
            for body, attrs in records
        ]}],
    }]}


CLAUDE = export("claude-code", [
    ("claude_code.api_request", {"event.name": "api_request", "session.id": "s1",
     "model": "claude-opus-5-5", "input_tokens": 100, "output_tokens": 50,
     "cache_read_tokens": 1000, "cache_creation_tokens": 10, "cost_usd": 0.25}),
    ("claude_code.api_request", {"event.name": "api_request", "session.id": "s1",
     "model": "claude-opus-5-5", "input_tokens": 20, "output_tokens": 5, "cost_usd": 0.05}),
    ("claude_code.tool_result", {"event.name": "tool_result", "session.id": "s1"}),
])
CODEX = export("codex_cli_rs", [
    ("", {"event.name": "codex.sse_event", "event.kind": "response.created",
     "conversation.id": "c1"}),
    ("", {"event.name": "codex.sse_event", "event.kind": "response.completed",
     "conversation.id": "c1", "model": "gpt-5.5", "input_token_count": 300,
     "output_token_count": 40, "cached_token_count": 200, "reasoning_token_count": 7}),
])


def test_otlp_logs_to_usage(client):
    for payload in (CLAUDE, CODEX):
        r = client.post("/otlp/v1/logs", json=payload)
        assert r.status_code == 200, r.text
    rows = {r["key"]: r for r in client.get("/v1/usage").json()}
    assert set(rows) == {"claude-code", "codex"}
    c = rows["claude-code"]
    assert (c["requests"], c["sessions"], c["input_tokens"], c["output_tokens"]) == (2, 1, 120, 55)
    assert c["cache_read_tokens"] == 1000 and c["cache_write_tokens"] == 10
    assert abs(c["cost_usd"] - 0.30) < 1e-9
    x = rows["codex"]
    assert (x["requests"], x["input_tokens"], x["reasoning_tokens"], x["cost_usd"]) == (1, 300, 7, None)

    by_model = [r["key"] for r in client.get("/v1/usage", params={"by": "model"}).json()]
    assert by_model == ["claude-code claude-opus-5-5", "codex gpt-5.5"]
    assert client.get("/v1/usage", params={"since": "nonsense"}).status_code == 422


def test_metrics_accepted_and_ignored(client):
    assert client.post("/otlp/v1/metrics", json={"resourceMetrics": []}).status_code == 200


def test_direct_usage_post(client):
    r = client.post("/v1/usage", json={"agent": "gemini", "input_tokens": 9})
    assert r.status_code == 201
    assert client.get("/v1/usage").json()[0]["input_tokens"] == 9
