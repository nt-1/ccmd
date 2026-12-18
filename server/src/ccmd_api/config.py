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

    @classmethod
    def from_env(cls) -> "Settings":
        mirror = os.environ.get("CCMD_MEMORY_DIR", "~/.ccmd/memory")
        return cls(
            database_url=os.environ.get("DATABASE_URL") or default_database_url(),
            api_token=os.environ.get("CCMD_API_TOKEN") or None,
            # Set CCMD_MEMORY_DIR to "off" to disable the markdown mirror.
            memory_dir=None if mirror == "off" else Path(mirror).expanduser(),
            kafka_bootstrap=os.environ.get("KAFKA_BOOTSTRAP_SERVERS") or None,
        )
