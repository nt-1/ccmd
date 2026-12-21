"""Handoffs to Gemini web go to the person's Gemini Notebook (fake Google here)."""

import json

import httpx
import pytest

from ccmd_api.notebook import API, TOKEN_URL, Notebook

from .test_handoffs import CONTRACT

TO_GEMINI = {**CONTRACT, "to": {"agent": "Gemini"}}


class FakeGoogle:
    def __init__(self):
        self.notebooks: dict[str, str] = {}  # name -> title
        self.sources: list[dict] = []
        self.calls: list[str] = []
        self.fail_sources = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        self.calls.append(f"{req.method} {url.split('?')[0]}")
        if url == TOKEN_URL:
            assert b"refresh_token=rt" in req.content
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        assert req.headers["authorization"] == "Bearer at"
        assert req.headers["x-goog-user-project"] == "my-project"
        path = url.removeprefix(API + "/").split("?")[0]
        if path == "notebooks" and req.method == "GET":
            return httpx.Response(200, json={"notebooks": [
                {"name": n, "displayName": t} for n, t in self.notebooks.items()]})
        if path == "notebooks" and req.method == "POST":
            name = f"notebooks/nb{len(self.notebooks) + 1}"
            self.notebooks[name] = json.loads(req.content)["display_name"]
            return httpx.Response(200, json={"name": name})
        if path.endswith("/sources") and req.method == "POST":
            nb = path.removesuffix("/sources")
            if self.fail_sources:
                self.fail_sources -= 1
                return httpx.Response(500, json={"error": {"message": "backend error"}})
            if nb not in self.notebooks:
                return httpx.Response(404, json={"error": {"message": "notebook not found"}})
            self.sources.append({"notebook": nb, **json.loads(req.content)})
            return httpx.Response(200, json={"name": f"{nb}/sources/s{len(self.sources)}"})
        return httpx.Response(404, json={"error": {"message": f"no route {path}"}})


@pytest.fixture
def google(client, tmp_path):
    creds = tmp_path / "adc.json"
    creds.write_text(json.dumps({"type": "authorized_user", "client_id": "cid",
                                 "client_secret": "cs", "refresh_token": "rt",
                                 "quota_project_id": "my-project"}))
    fake = FakeGoogle()
    client.app.state.notebook = Notebook(creds, None, "CCMD handoffs",
                                         transport=httpx.MockTransport(fake))
    return fake


def test_handoff_goes_to_the_notebook(client, google, db):
    client.post("/v1/memory", json={"scope": "project", "scope_name": "ccmd", "kind": "decision",
                                    "text": "Gemini reads handoffs from a notebook"})
    client.post("/v1/memory", json={"scope": "person", "scope_name": "alice",
                                    "text": "private to alice"})
    r = client.post("/v1/handoffs", json=TO_GEMINI)
    assert r.status_code == 201, r.text
    h = r.json()
    assert h["to"]["agent"] == "gemini"
    assert h["status"] == "picked_up" and h["picked_up_by"] == "gemini"
    assert h["delivered_to"] == "CCMD handoffs" and h["delivery_error"] is None

    assert google.notebooks == {"notebooks/nb1": "CCMD handoffs"}
    (src,) = google.sources
    assert src["mime_type"] == "text/markdown" and h["id"] in src["display_name"]
    text = src["text_content"]["content"]
    assert "Add the usage command" in text and "metrics temporality differs" in text
    assert "Gemini reads handoffs from a notebook" in text and "private to alice" not in text
    assert "no CCMD tools" in text and "ccmd handoff --to claude-code" in text

    # The next one reuses the notebook and the access token
    client.post("/v1/handoffs", json=TO_GEMINI)
    assert len(google.sources) == 2 and len(google.notebooks) == 1
    assert sum(c.startswith("POST " + TOKEN_URL) for c in google.calls) == 1
    topics = [p["event"] for (p,) in db.execute(
        "SELECT payload FROM outbox WHERE topic = 'handoffs' ORDER BY id").fetchall()]
    assert topics.count("picked_up") == 2

    # Other agents are untouched
    codex = client.post("/v1/handoffs", json=CONTRACT).json()
    assert codex["status"] == "open" and len(google.sources) == 2


def test_failure_keeps_it_open_and_push_retries(client, google):
    google.fail_sources = 1
    h = client.post("/v1/handoffs", json=TO_GEMINI).json()
    assert h["status"] == "open" and "backend error" in h["delivery_error"]
    r = client.post(f"/v1/handoffs/{h['id']}/notebook")
    assert r.status_code == 200 and r.json()["status"] == "picked_up"
    assert r.json()["delivery_error"] is None
    assert client.post(f"/v1/handoffs/{h['id']}/notebook").status_code == 409

    codex = client.post("/v1/handoffs", json=CONTRACT).json()
    assert client.post(f"/v1/handoffs/{codex['id']}/notebook").status_code == 409


def test_waits_for_approval(client, google):
    h = client.post("/v1/handoffs", json={**TO_GEMINI, "checkpoint": "approve"}).json()
    assert h["status"] == "open" and h["delivery_error"] is None and not google.sources
    assert client.post(f"/v1/handoffs/{h['id']}/notebook").status_code == 409
    a = client.post(f"/v1/handoffs/{h['id']}/approve", json={"person": "alice"}).json()
    assert a["status"] == "picked_up" and len(google.sources) == 1


def test_deleted_notebook_is_made_again(client, google):
    client.post("/v1/handoffs", json=TO_GEMINI)
    google.notebooks.clear()
    h = client.post("/v1/handoffs", json=TO_GEMINI).json()
    assert h["status"] == "picked_up" and list(google.notebooks) == ["notebooks/nb1"]


def test_status_and_not_set_up(client, google):
    assert client.get("/v1/notebook").json() == {
        "notebook": "CCMD handoffs", "configured": True, "ok": True, "error": None}
    client.app.state.notebook = Notebook(None, None, "CCMD handoffs")
    s = client.get("/v1/notebook").json()
    assert s["configured"] is False and "docs/gemini.md" in s["error"]
    h = client.post("/v1/handoffs", json=TO_GEMINI).json()
    assert h["status"] == "open" and "not set up" in h["delivery_error"]
