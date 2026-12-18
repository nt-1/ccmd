"""Settings from the environment (12-factor)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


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
            database_url=os.environ.get(
                "DATABASE_URL", "postgresql://ccmd:ccmd@localhost:5432/ccmd"
            ),
            api_token=os.environ.get("CCMD_API_TOKEN") or None,
            # Set CCMD_MEMORY_DIR to "off" to disable the markdown mirror.
            memory_dir=None if mirror == "off" else Path(mirror).expanduser(),
            kafka_bootstrap=os.environ.get("KAFKA_BOOTSTRAP_SERVERS") or None,
        )
