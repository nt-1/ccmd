"""Settings from the environment (12-factor)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def default_database_url(db: str | None = None) -> str:
    """The compose Postgres, on the host port from CCMD_POSTGRES_PORT."""
    e = os.environ
    return "postgresql://{}:{}@localhost:{}/{}".format(
        e.get("POSTGRES_USER", "ccmd"),
        e.get("POSTGRES_PASSWORD", "ccmd"),
        e.get("CCMD_POSTGRES_PORT", "5432"),
        db or e.get("POSTGRES_DB", "ccmd"),
    )


@dataclass(frozen=True)
class Settings:
    database_url: str
    api_token: str | None
    memory_dir: Path | None
    kafka_bootstrap: str | None
    # Public mode (plan step 4b): set CCMD_PUBLIC_URL to the https address that
    # remote MCP clients reach (a tunnel, later a server). OAuth is then on,
    # /mcp takes OAuth tokens, and everything else needs CCMD_API_TOKEN.
    public_url: str | None = None
    google_client_id: str | None = None
    google_client_secret: str | None = None
    allowed_emails: frozenset[str] = frozenset()
    # Person name that remote agents write as; match `ccmd` on your machine.
    person: str | None = None
    # Set on a deployment that is reachable from outside: start only in public mode.
    require_public: bool = False
    # Gemini web: handoffs to gemini go to this Gemini Notebook (docs/gemini.md).
    google_credentials: Path | None = None  # gcloud application-default credentials
    google_project: str | None = None       # else the credentials' quota project
    gemini_notebook: str = "CCMD handoffs"

    @property
    def public(self) -> bool:
        return bool(self.public_url)

    def check(self) -> None:
        """Refuse to start in public mode without what sign-in needs."""
        if not self.public:
            if self.require_public:
                raise RuntimeError("CCMD_REQUIRE_PUBLIC is set but CCMD_PUBLIC_URL is not")
            return
        if not self.public_url.startswith("https://"):
            raise RuntimeError("CCMD_PUBLIC_URL must start with https://")
        missing = [n for n, v in [
            ("GOOGLE_CLIENT_ID", self.google_client_id),
            ("GOOGLE_CLIENT_SECRET", self.google_client_secret),
            ("CCMD_ALLOWED_EMAILS", self.allowed_emails),
        ] if not v]
        if missing:
            raise RuntimeError("public mode (CCMD_PUBLIC_URL) needs " + ", ".join(missing))

    @classmethod
    def from_env(cls) -> "Settings":
        mirror = os.environ.get("CCMD_MEMORY_DIR", "~/.ccmd/memory")
        return cls(
            database_url=os.environ.get("DATABASE_URL") or default_database_url(),
            api_token=os.environ.get("CCMD_API_TOKEN") or None,
            # Set CCMD_MEMORY_DIR to "off" to disable the markdown mirror.
            memory_dir=None if mirror == "off" else Path(mirror).expanduser(),
            kafka_bootstrap=os.environ.get("KAFKA_BOOTSTRAP_SERVERS") or None,
            public_url=(os.environ.get("CCMD_PUBLIC_URL") or "").rstrip("/") or None,
            google_client_id=os.environ.get("GOOGLE_CLIENT_ID") or None,
            google_client_secret=os.environ.get("GOOGLE_CLIENT_SECRET") or None,
            allowed_emails=frozenset(
                e.strip().lower()
                for e in os.environ.get("CCMD_ALLOWED_EMAILS", "").split(",") if e.strip()
            ),
            person=os.environ.get("CCMD_PERSON") or None,
            require_public=os.environ.get("CCMD_REQUIRE_PUBLIC", "") not in ("", "0", "false"),
            google_credentials=Path(
                os.environ.get("CCMD_GOOGLE_CREDENTIALS")
                or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
                or "~/.config/gcloud/application_default_credentials.json"
            ).expanduser(),
            google_project=os.environ.get("CCMD_GOOGLE_PROJECT") or None,
            gemini_notebook=os.environ.get("CCMD_GEMINI_NOTEBOOK") or "CCMD handoffs",
        )
