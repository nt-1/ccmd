"""Gemini Notebook: where handoffs for Gemini web go.

Gemini web cannot add custom connectors outside the US (Dec 2026), but it can
read the person's Gemini Notebook notebooks. So CCMD adds every handoff for
`gemini` as a Markdown source to one notebook ("CCMD handoffs"), and the
person asks Gemini to pick up the newest one there.

It uses the Gemini Notebook API (public preview, personal Google accounts)
with the person's own sign-in: gcloud application-default credentials with
the notebook scope (`authorized_user`: a client id, secret and refresh token).
CCMD only trades the refresh token for one-hour access tokens and never
writes the file. Calls go out on Google's behalf only for handoffs to gemini.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx

API = "https://notebook.googleapis.com/v1"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/notebook"
SETUP = "see docs/gemini.md"


class NotebookError(Exception):
    pass


class Notebook:
    def __init__(self, credentials: Path | None, project: str | None, title: str,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.credentials = credentials
        self.project = project
        self.title = title
        self.transport = transport  # tests swap in a fake Google
        self._token: str | None = None
        self._expires = 0.0
        self._name: str | None = None
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.credentials and self.credentials.is_file())

    def _creds(self) -> tuple[dict, str]:
        if not self.configured:
            raise NotebookError(f"Gemini Notebook is not set up ({SETUP})")
        try:
            creds = json.loads(self.credentials.read_text())
        except (OSError, ValueError) as e:
            raise NotebookError(f"cannot read {self.credentials}: {e}") from e
        if creds.get("type") != "authorized_user":
            raise NotebookError("credentials must come from `gcloud auth application-default "
                                f"login` ({SETUP})")
        project = self.project or creds.get("quota_project_id")
        if not project:
            raise NotebookError("no Google Cloud project: set CCMD_GOOGLE_PROJECT "
                                f"or run `gcloud auth application-default set-quota-project` ({SETUP})")
        return creds, project

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=10, transport=self.transport)

    async def _access_token(self, http: httpx.AsyncClient, creds: dict) -> str:
        if self._token and time.monotonic() < self._expires:
            return self._token
        r = await http.post(TOKEN_URL, data={
            "grant_type": "refresh_token", "refresh_token": creds.get("refresh_token", ""),
            "client_id": creds.get("client_id", ""), "client_secret": creds.get("client_secret", ""),
        })
        if r.status_code != 200:
            raise NotebookError("Google sign-in expired or was revoked: run `gcloud auth "
                                f"application-default login` again ({SETUP})")
        body = r.json()
        self._token = body["access_token"]
        self._expires = time.monotonic() + int(body.get("expires_in", 3600)) - 60
        return self._token

    async def _call(self, http: httpx.AsyncClient, method: str, path: str,
                    body: dict | None = None, params: dict | None = None) -> dict:
        creds, project = self._creds()
        token = await self._access_token(http, creds)
        r = await http.request(method, f"{API}/{path}", json=body, params=params, headers={
            "Authorization": f"Bearer {token}", "x-goog-user-project": project})
        if r.status_code >= 300:
            try:
                msg = r.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                msg = r.text[:200]
            if r.status_code == 401:
                self._token = None
            raise NotebookError(f"Gemini Notebook API: {msg} (HTTP {r.status_code})")
        return r.json() if r.content else {}

    async def _notebook(self, http: httpx.AsyncClient) -> str:
        """The notebook's resource name, found by title or created once."""
        if self._name:
            return self._name
        params: dict = {"pageSize": 100, "filter": "notebook.is_owner = true"}
        while True:
            page = await self._call(http, "GET", "notebooks", params=params)
            for nb in page.get("notebooks", []):
                if nb.get("displayName") == self.title:
                    self._name = nb["name"]
                    return self._name
            if not page.get("nextPageToken"):
                break
            params["pageToken"] = page["nextPageToken"]
        created = await self._call(http, "POST", "notebooks", {"display_name": self.title})
        self._name = created["name"]
        return self._name

    async def check(self) -> str:
        """Find (or create) the notebook; returns its name. Raises NotebookError."""
        async with self._lock, self._client() as http:
            return await self._notebook(http)

    async def add(self, title: str, markdown: str) -> str:
        """Add a Markdown source; returns the source's resource name."""
        async with self._lock, self._client() as http:
            name = await self._notebook(http)
            body = {"display_name": title[:500], "mime_type": "text/markdown",
                    "text_content": {"content": markdown}}
            try:
                src = await self._call(http, "POST", f"{name}/sources", body)
            except NotebookError as e:
                if "HTTP 404" not in str(e):
                    raise
                self._name = None  # the notebook was deleted: make it again
                name = await self._notebook(http)
                src = await self._call(http, "POST", f"{name}/sources", body)
            return src.get("name", name)
