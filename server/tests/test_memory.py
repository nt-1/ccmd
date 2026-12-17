def remember(client, **kw):
    body = {"scope": "project", "scope_name": "ccmd", "kind": "decision",
            "author_agent": "claude-code", "author_person": "alice", **kw}
    r = client.post("/v1/memory", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_remember_and_recall(client):
    a = remember(client, text="The CLI is written in Go for fast startup",
                 refs=["work:/ccmd/docs/design.md"])
    remember(client, text="Postgres is the source of truth for memory")
    remember(client, scope="person", scope_name="alice", kind="preference",
             text="Keep explanations simple, use analogies")
    remember(client, scope="project", scope_name="other", text="Go is not used here")

    hits = client.get("/v1/memory", params={"q": "go startup", "project": "ccmd"}).json()
    assert [h["id"] for h in hits] == [a["id"]]
    assert hits[0]["refs"] == ["work:/ccmd/docs/design.md"]

    # project view: project + shared (+ person when asked)
    texts = {h["text"] for h in client.get("/v1/memory", params={"project": "ccmd"}).json()}
    assert "Go is not used here" not in texts and len(texts) == 2
    with_me = client.get("/v1/memory", params={"project": "ccmd", "person": "alice"}).json()
    assert len(with_me) == 3

    # substring fallback finds partial words
    assert client.get("/v1/memory", params={"q": "Postgre"}).json()[0]["text"].startswith("Postgres")

    md = list((client.memory_dir / "projects" / "ccmd" / "memory").glob("*.md"))
    assert len(md) == 2


def test_replaces_retires_old_fact(client):
    old = remember(client, text="Server language: TypeScript")
    new = remember(client, text="Server language: Python", replaces=old["id"])
    current = client.get("/v1/memory", params={"q": "server language"}).json()
    assert [c["id"] for c in current] == [new["id"]]
    every = client.get("/v1/memory", params={"q": "server language", "include_replaced": True}).json()
    assert {c["id"] for c in every} == {old["id"], new["id"]}
    assert client.get(f"/v1/memory/{old['id']}").json()["replaced_by"] == new["id"]
    # cannot replace twice
    r = client.post("/v1/memory", json={"scope": "shared", "text": "x", "replaces": old["id"]})
    assert r.status_code == 409
    md = (client.memory_dir / "projects" / "ccmd" / "memory" / f"{old['id']}.md").read_text()
    assert "status: replaced" in md


def test_scope_needs_name(client):
    r = client.post("/v1/memory", json={"scope": "project", "text": "x"})
    assert r.status_code == 422
