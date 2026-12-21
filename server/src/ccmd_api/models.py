"""API shapes. The handoff contract follows docs/design.md section 4."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Checkpoint = Literal["auto", "approve"]
HandoffStatus = Literal["open", "picked_up", "cancelled"]
MemoryKind = Literal["fact", "decision", "preference", "note"]
ScopeType = Literal["person", "project", "shared"]


class Party(BaseModel):
    agent: str = "any"
    person: str | None = None
    session: str | None = None


class Decision(BaseModel):
    what: str
    why: str = ""


class Tried(BaseModel):
    what: str
    result: str = ""


class HandoffContext(BaseModel):
    decisions: list[Decision] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    tried: list[Tried] = Field(default_factory=list)
    notes: str = ""


class HandoffIn(BaseModel):
    from_: Party = Field(alias="from")
    to: Party = Field(default_factory=Party)
    project: str | None = None
    goal: str = Field(min_length=1)
    done_means: str = ""
    context: HandoffContext = Field(default_factory=HandoffContext)
    artifacts: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    checkpoint: Checkpoint = "auto"

    model_config = {"populate_by_name": True}


class Handoff(HandoffIn):
    id: str
    status: HandoffStatus
    created_at: datetime
    approved_by: str | None = None
    approved_at: datetime | None = None
    picked_up_by: str | None = None
    picked_up_at: datetime | None = None

    model_config = {"populate_by_name": True, "serialize_by_alias": True}


class PickupIn(BaseModel):
    agent: str
    person: str | None = None
    session: str | None = None


class LinkIn(BaseModel):
    """A secret link to one handoff, for chats with no CCMD connector."""
    agent: str = "gemini"
    ttl_hours: int = Field(24, ge=1, le=168)


class Link(BaseModel):
    handoff_id: str
    agent: str
    path: str
    url: str | None = None  # None when no public address is configured
    expires_at: datetime


class ApproveIn(BaseModel):
    person: str


class MemoryIn(BaseModel):
    scope: ScopeType = "project"
    scope_name: str = ""
    kind: MemoryKind = "note"
    text: str = Field(min_length=1)
    refs: list[str] = Field(default_factory=list)
    author_agent: str | None = None
    author_person: str | None = None
    replaces: str | None = None


class MemoryItem(MemoryIn):
    id: str
    replaced_by: str | None = None
    created_at: datetime


class UsageRow(BaseModel):
    key: str
    sessions: int
    requests: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    reasoning_tokens: int
    cost_usd: float | None


class UsageIn(BaseModel):
    """A usage record posted directly, for agents without OpenTelemetry."""

    agent: str
    session_id: str | None = None
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float | None = None
