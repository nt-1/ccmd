"""Markdown mirror of memory and handoffs, for humans and SilverBullet.

Postgres is the source of truth. v1 mirrors one way (Postgres -> files);
edits made in the files are not read back yet.
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from .models import Handoff, MemoryItem

log = logging.getLogger(__name__)


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "-" for c in name) or "_"


class Mirror:
    def __init__(self, root: Path | None):
        self.root = root

    def _write(self, rel: Path, meta: dict, body: str) -> None:
        if not self.root:
            return
        path = self.root / rel
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(f"---\n{front}---\n\n{body.rstrip()}\n")
            tmp.replace(path)
        except OSError as e:  # the mirror must never block the source of truth
            log.warning("memory mirror: could not write %s: %s", path, e)

    def write_memory(self, m: MemoryItem) -> None:
        folder = {"person": "people", "project": "projects", "shared": "shared"}[m.scope]
        rel = Path(folder)
        if m.scope_name:
            rel /= _safe(m.scope_name)
        meta = {
            "id": m.id,
            "kind": m.kind,
            "scope": f"{m.scope}:{m.scope_name}" if m.scope_name else m.scope,
            "author": f"{m.author_agent or '?'} / {m.author_person or '?'}",
            "created": m.created_at.isoformat(),
            "refs": m.refs,
            "replaces": m.replaces,
            "replaced_by": m.replaced_by,
            "status": "replaced" if m.replaced_by else "current",
        }
        self._write(rel / "memory" / f"{m.id}.md", meta, m.text)

    def write_handoff(self, h: Handoff) -> None:
        meta = {
            "id": h.id,
            "status": h.status,
            "project": h.project,
            "from": h.from_.agent,
            "to": h.to.agent,
            "created": h.created_at.isoformat(),
            "checkpoint": h.checkpoint,
            "picked_up_by": h.picked_up_by,
        }
        self._write(Path("handoffs") / f"{h.id}.md", meta, render_handoff(h))


def render_handoff(h: Handoff) -> str:
    """The handoff as a markdown briefing. Shared by the mirror and the CLI."""
    c = h.context
    out = [f"# Handoff {h.id}: {h.goal}", ""]
    out.append(f"From **{h.from_.agent}**" + (f" ({h.from_.person})" if h.from_.person else "")
               + f" to **{h.to.agent}**" + (f", project `{h.project}`" if h.project else ""))
    out += ["", "## Goal", h.goal, "", "## Done means", h.done_means or "_not stated_"]
    if c.decisions:
        out += ["", "## Decisions"] + [f"- {d.what}" + (f" (why: {d.why})" if d.why else "")
                                        for d in c.decisions]
    if c.constraints:
        out += ["", "## Constraints"] + [f"- {x}" for x in c.constraints]
    if c.tried:
        out += ["", "## Tried"] + [f"- {t.what}" + (f": {t.result}" if t.result else "")
                                   for t in c.tried]
    if c.notes:
        out += ["", "## Notes", c.notes]
    if h.artifacts:
        out += ["", "## Artifacts"] + [f"- {a}" for a in h.artifacts]
    if h.open_questions:
        out += ["", "## Open questions"] + [f"- {q}" for q in h.open_questions]
    return "\n".join(out)
