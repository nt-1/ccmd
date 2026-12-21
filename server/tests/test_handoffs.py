CONTRACT = {
    "from": {"agent": "claude-code", "person": "alice"},
    "to": {"agent": "codex"},
    "project": "ccmd",
    "goal": "Add the usage command",
    "done_means": "ccmd usage prints a table; tests pass",
    "context": {
        "decisions": [{"what": "Count usage from log events", "why": "metrics temporality differs"}],
        "constraints": ["no new dependencies"],
        "tried": [{"what": "metrics only", "result": "double counted"}],
    },
    "artifacts": ["work:/ccmd/server/src/ccmd_api/usage.py", "branch claude/usage"],
    "open_questions": ["show cost for Codex?"],
}


def test_handoff_roundtrip(client, db):
    r = client.post("/v1/handoffs", json=CONTRACT)
    assert r.status_code == 201, r.text
    h = r.json()
    assert h["id"].startswith("hof_")
    assert h["status"] == "open"
    assert h["from"]["agent"] == "claude-code"
    assert h["context"]["decisions"][0]["why"] == "metrics temporality differs"

    listed = client.get("/v1/handoffs", params={"status": "open", "to": "codex", "project": "ccmd"})
    assert [x["id"] for x in listed.json()] == [h["id"]]
    # Not addressed to gemini
    assert client.get("/v1/handoffs", params={"to": "gemini"}).json() == []

    # Wrong agent cannot pick it up
    assert client.post(f"/v1/handoffs/{h['id']}/pickup", json={"agent": "gemini"}).status_code == 409

    r = client.post(f"/v1/handoffs/{h['id']}/pickup", json={"agent": "codex"})
    assert r.status_code == 200
    assert r.json()["status"] == "picked_up"
    assert r.json()["picked_up_by"] == "codex"
    # Only once
    assert client.post(f"/v1/handoffs/{h['id']}/pickup", json={"agent": "codex"}).status_code == 409

    topics = [t for (t,) in db.execute("SELECT topic FROM outbox ORDER BY id").fetchall()]
    assert topics == ["handoffs", "handoffs"]

    md = (client.memory_dir / "handoffs" / f"{h['id']}.md").read_text()
    assert "status: picked_up" in md
    assert "## Decisions" in md and "metrics temporality differs" in md


def test_checkpoint_needs_approval(client):
    h = client.post("/v1/handoffs", json={**CONTRACT, "checkpoint": "approve"}).json()
    r = client.post(f"/v1/handoffs/{h['id']}/pickup", json={"agent": "codex"})
    assert r.status_code == 409 and "approve" in r.json()["detail"]
    assert client.post(f"/v1/handoffs/{h['id']}/approve", json={"person": "alice"}).status_code == 200
    assert client.post(f"/v1/handoffs/{h['id']}/pickup", json={"agent": "codex"}).status_code == 200


def test_cancel_and_missing(client):
    h = client.post("/v1/handoffs", json={**CONTRACT, "to": {"agent": "any"}}).json()
    assert client.post(f"/v1/handoffs/{h['id']}/cancel").json()["status"] == "cancelled"
    assert client.get("/v1/handoffs/hof_nope").status_code == 404
    assert client.post("/v1/handoffs", json={"from": {"agent": "x"}, "goal": ""}).status_code == 422


def test_plain_agent_names(client):
    from ccmd_api.agents import accepts, canonical

    assert canonical("Claude Code") == "claude-code"
    assert canonical("ChatGPT") == "chatgpt"
    assert canonical("agy") == "antigravity"
    assert canonical("claude.ai") == "claude-ai"
    assert canonical("") == "any"
    assert accepts("claude", "claude-desktop") and not accepts("claude", "codex")

    base = {"from": {"agent": "codex"}, "project": "names", "goal": "g", "done_means": "d"}
    h = client.post("/v1/handoffs", json={**base, "to": {"agent": "Claude"}}).json()
    assert h["to"]["agent"] == "claude"
    # Any Claude sees it in its inbox and can pick it up; Codex cannot.
    assert [x["id"] for x in client.get("/v1/handoffs", params={"to": "claude-desktop"}).json()] == [h["id"]]
    assert client.get("/v1/handoffs", params={"to": "codex", "project": "names"}).json() == []
    assert client.post(f"/v1/handoffs/{h['id']}/pickup", json={"agent": "codex"}).status_code == 409
    r = client.post(f"/v1/handoffs/{h['id']}/pickup", json={"agent": "Claude Code"})
    assert r.status_code == 200 and r.json()["picked_up_by"] == "claude-code"
