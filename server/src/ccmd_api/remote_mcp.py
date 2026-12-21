"""MCP over HTTP at /mcp, for agents that can only reach a URL (plan step 4b).

claude.ai (web, projects, mobile), ChatGPT and other remote MCP clients call
this endpoint; local agents keep using `ccmd mcp` over stdio. The tools have
the same names and arguments as `cli/mcp.go` (a test checks the names), and
call the same API functions as the REST routes, so the two cannot drift.

Who is calling comes from the OAuth token: the person signed in with Google,
and the agent is named after the client (claude-ai, chatgpt...). Remote agents
have no working directory, so they name the project when it matters.
"""

from __future__ import annotations

import contextvars
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import quote
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field
from starlette.types import Receive, Scope, Send

from . import __version__, agents, handoffs, links, memory, usage
from .config import Settings
from .models import Handoff, HandoffIn, Link, LinkIn, MemoryIn, MemoryItem, PickupIn, UsageRow

# Set by the auth middleware for each /mcp request.
caller: contextvars.ContextVar[tuple[str, str | None]] = contextvars.ContextVar(
    "ccmd_caller", default=("mcp-http", None)
)

Kind = Literal["fact", "decision", "preference", "note"]
ProjectArg = Annotated[str, Field(
    description="Project name, usually the git repository name (for example ccmd). "
                "Ask the user if unsure.")]

INSTRUCTIONS = (
    "CCMD is the user's shared memory and handoff hub for all their AI agents "
    "(Claude Code, Claude desktop, Codex, Antigravity, claude.ai, ChatGPT, Gemini). Use recall "
    "before asking the user something another agent may already know; remember durable "
    "decisions. When the user says \"continue this in <agent>\", call handoff yourself with "
    "the full contract (never ask the user to fill it in). When the user says \"continue\" or "
    "\"pick up\", call pickup. "
    "handoff_link to give a handoff to Gemini web, which cannot connect to CCMD. "
    "You have no project folder, so name the project (ask the user if unsure)."
)


class DecisionArg(BaseModel):
    what: str = Field(description="decision")
    why: str = Field("", description="reason")


class TriedArg(BaseModel):
    what: str = Field(description="attempt")
    result: str = Field("", description="outcome")


def _fail(e: HTTPException) -> ToolError:
    return ToolError(str(e.detail))


def build(app: FastAPI, settings: Settings) -> tuple[MCPServer, StreamableHTTPSessionManager]:
    req = SimpleNamespace(app=app)  # what the route functions read: request.app.state
    mcp = MCPServer("ccmd", title="CCMD", version=__version__, instructions=INSTRUCTIONS)

    def who() -> tuple[str, str]:
        agent, email = caller.get()
        person = settings.person or (email.split("@")[0] if email else None) or "me"
        return agent, person

    @mcp.tool(structured_output=False, description=(
        "Hand the current task to another agent with full context, so it never has to be "
        "re-explained. Use when the user asks to hand off, or before stopping mid-task."))
    async def handoff(
        goal: Annotated[str, Field(description="The goal in one sentence")],
        done_means: Annotated[str, Field(description="Testable completion criteria")],
        project: ProjectArg,
        to: Annotated[str, Field(description=agents.TO_HELP)] = "any",
        decisions: Annotated[list[DecisionArg], Field(description="Decisions made and why")] = [],  # noqa: B006
        constraints: Annotated[list[str], Field(description="Constraints the next agent must respect")] = [],  # noqa: B006
        tried: Annotated[list[TriedArg], Field(description="What was tried and what happened")] = [],  # noqa: B006
        artifacts: Annotated[list[str], Field(description="File paths, branches, PRs, URLs")] = [],  # noqa: B006
        open_questions: Annotated[list[str], Field(description="Questions still open")] = [],  # noqa: B006
        notes: Annotated[str, Field(description="Anything else the next agent needs")] = "",
        checkpoint: Annotated[Literal["auto", "approve"], Field(
            description="approve: a human must approve before pickup")] = "auto",
    ) -> str:
        agent, person = who()
        body = HandoffIn(**{
            "from": {"agent": agent, "person": person}, "to": {"agent": to or "any"},
            "project": project, "goal": goal, "done_means": done_means,
            "context": {"decisions": [d.model_dump() for d in decisions],
                        "constraints": constraints, "tried": [t.model_dump() for t in tried],
                        "notes": notes},
            "artifacts": artifacts, "open_questions": open_questions, "checkpoint": checkpoint,
        })
        try:
            h = await handoffs.create_handoff(body, req)
        except HTTPException as e:
            raise _fail(e) from e
        msg = (f"Handoff {h.id} created for {h.to.agent} in project {h.project}. Tell the user: "
               f'open {h.to.agent if h.to.agent != "any" else "the other agent"} and say "continue".')
        if h.to.agent in agents.PREFILL:
            url = agents.PREFILL[h.to.agent] + quote(agents.pickup_prompt(h.id))
            msg += f" Or give the user this link, which opens it with the request typed in: {url}"
        elif h.to.agent == "gemini":
            msg += " For Gemini web, call handoff_link next and give the user the prompt it returns."
        if h.checkpoint == "approve":
            msg += f" It waits for approval first: `ccmd approve {h.id}`."
        return msg

    @mcp.tool(structured_output=False, description=(
        "Pick up a handoff left by another agent and get the full briefing: goal, decisions "
        "and why, constraints, what was tried, artifacts and project memory. Without an id, "
        "takes the newest open handoff for you (in the project, if given)."))
    async def pickup(
        id: Annotated[str, Field(description="Handoff id (hof_...), optional")] = "",
        peek: Annotated[bool, Field(description="Show without claiming")] = False,
        project: Annotated[str, Field(description="Project name, optional")] = "",
    ) -> str:
        agent, person = who()
        note = ""
        try:
            if not id:
                found = await handoffs.list_handoffs(
                    req, status="open", project=project or None, to=agent, limit=1)
                if not found and project:
                    found = await handoffs.list_handoffs(
                        req, status="open", project=None, to=agent, limit=1)
                    if found:
                        note = (f"> Note: no open handoff for project `{project}`; "
                                f"this one is for `{found[0].project}`.\n\n")
                if not found:
                    raise ToolError(f"no open handoff for {agent}")
                id = found[0].id
            if peek:
                h = await handoffs.get_handoff(id, req)
            else:
                h = await handoffs.pickup_handoff(id, PickupIn(agent=agent, person=person), req)
            mem = await memory.recall(
                req, q=None, scope=None, scope_name=None, kind=None, project=h.project or "",
                person=person, include_replaced=False, limit=15)
        except HTTPException as e:
            raise _fail(e) from e
        return note + render_briefing(h, mem, claimed=not peek, agent=agent)

    @mcp.tool(structured_output=False, description=(
        "Make a secret link to a handoff for a chat that cannot connect to CCMD (Gemini web). "
        "The user pastes it into that chat; opening it picks the handoff up. Expires in 24 "
        "hours by default. Without an id, takes the newest open handoff for that agent."))
    async def handoff_link(
        id: Annotated[str, Field(description="Handoff id (hof_...), optional")] = "",
        agent: Annotated[str, Field(description="Who will open it. Default gemini")] = "gemini",
        ttl_hours: Annotated[int, Field(description="Hours before it expires, 1 to 168")] = 24,
        project: Annotated[str, Field(description="Project name, optional")] = "",
    ) -> str:
        agent = agent or "gemini"
        try:
            if not id:
                found = await handoffs.list_handoffs(
                    req, status="open", project=project or None, to=agent, limit=1)
                if not found:
                    raise ToolError(f"no open handoff for {agent}")
                id = found[0].id
            link = await links.create_link(id, LinkIn(agent=agent, ttl_hours=ttl_hours), req)
        except HTTPException as e:
            raise _fail(e) from e
        return render_link(link)

    @mcp.tool(structured_output=False, description="List handoffs for a project (or every project).")
    async def list_handoffs(
        status: Literal["open", "picked_up", "cancelled"] | None = None,
        all_projects: bool = False,
        project: Annotated[str, Field(description="Project name; empty lists every project")] = "",
    ) -> str:
        hs = await handoffs.list_handoffs(
            req, status=status, project=None if all_projects or not project else project,
            to=None, limit=50)
        return render_handoff_list(hs)

    @mcp.tool(structured_output=False, description=(
        "Save a durable fact, decision, preference or note to shared memory, readable by every "
        "agent and person. To correct an old item, pass its id in replaces."))
    async def remember(
        text: Annotated[str, Field(description="What to remember, self-contained")],
        kind: Kind = "note",
        scope: Annotated[Literal["project", "person", "shared"], Field(
            description="Default: project")] = "project",
        refs: Annotated[list[str], Field(description="Related files or URLs")] = [],  # noqa: B006
        replaces: Annotated[str, Field(description="Id of the item this supersedes (mem_...)")] = "",
        project: Annotated[str, Field(description="Project name; required when scope is project")] = "",
    ) -> str:
        agent, person = who()
        name = {"project": project, "person": person, "shared": ""}[scope]
        if scope == "project" and not project:
            raise ToolError("name the project (ask the user), or use scope person or shared")
        body = MemoryIn(scope=scope, scope_name=name, kind=kind, text=text, refs=refs,
                        author_agent=agent, author_person=person, replaces=replaces or None)
        try:
            m = await memory.remember(body, req)
        except HTTPException as e:
            raise _fail(e) from e
        return f"Remembered {m.id} ({m.kind}, {m.scope}:{m.scope_name})."

    @mcp.tool(structured_output=False, description=(
        "Search shared memory for a project, the person and shared items. Check before asking "
        "the user something another agent may already know."))
    async def recall(
        query: Annotated[str, Field(description="Words to search for; empty lists the newest items")] = "",
        kind: Kind | None = None,
        all_projects: bool = False,
        limit: int = 20,
        project: Annotated[str, Field(description="Project name; empty searches every project")] = "",
    ) -> str:
        _, person = who()
        scoped = bool(project) and not all_projects
        items = await memory.recall(
            req, q=query or None, scope=None, scope_name=None, kind=kind,
            project=project if scoped else None, person=person if scoped else None,
            include_replaced=False, limit=max(1, min(limit, 200)))
        return render_memory(items)

    @mcp.tool(name="usage", structured_output=False, description="Tokens and requests used per agent, model, session or day.")
    async def usage_tool(
        since: Annotated[str, Field(description="7d, 24h, 30m or an ISO date. Default 7d")] = "7d",
        by: Literal["agent", "model", "session", "day"] = "agent",
    ) -> str:
        try:
            rows = await usage.usage(req, since=since or "7d", by=by)
        except HTTPException as e:
            raise _fail(e) from e
        return render_usage(rows, since, by)

    host = None
    if settings.public_url:
        host = settings.public_url.split("://", 1)[1]
    security = TransportSecuritySettings(
        # Blocks DNS rebinding from browsers. Remote MCP clients call from their
        # servers and send no Origin, which is allowed.
        enable_dns_rebinding_protection=True,
        allowed_hosts=[h for h in [host, "127.0.0.1:*", "localhost:*", "testserver"] if h],
        allowed_origins=[o for o in [settings.public_url, "http://127.0.0.1:*",
                                     "http://localhost:*"] if o],
    )
    manager = StreamableHTTPSessionManager(
        app=mcp._lowlevel_server, stateless=True, json_response=True, security_settings=security)
    return mcp, manager


class MCPEndpoint:
    """ASGI app for the /mcp route (a class, so Starlette passes it raw ASGI)."""

    def __init__(self, manager: StreamableHTTPSessionManager):
        self.manager = manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.manager.handle_request(scope, receive, send)


# ---------- rendering, matching cli/core.go ----------

def _local(dt: datetime | None) -> str:
    return dt.astimezone(timezone.utc).strftime("%-d %b %H:%M UTC") if dt else ""


def link_prompt(url: str) -> str:
    return f"Pick up this CCMD handoff and continue the work with me. Read it first: {url}"


def render_link(link: Link) -> str:
    if not link.url:
        return ("No public address for links: set CCMD_PUBLIC_URL and start the public API "
                "and tunnel (docs/remote.md).")
    return (f"Link for {link.handoff_id} ({link.agent}), expires {_local(link.expires_at)}:\n"
            f"{link.url}\n\nTell the user to paste this into {link.agent}:\n"
            f"{link_prompt(link.url)}")


def render_briefing(h: Handoff, mem: list[MemoryItem], claimed: bool, agent: str,
                    via_link: bool = False) -> str:
    out: list[str] = [f"# Handoff {h.id}\n\n"]
    head = f"From **{h.from_.agent}**"
    if h.from_.person:
        head += f" ({h.from_.person})"
    head += f" to **{h.to.agent}**"
    if h.project:
        head += f", project `{h.project}`"
    head += f", created {_local(h.created_at)}.\n\n"
    out.append(head)
    out.append(f"## Goal\n{h.goal}\n\n## Done means\n{h.done_means or '(none)'}\n")
    c = h.context
    if c.decisions:
        out.append("\n## Decisions already made (don't reopen without reason)\n")
        out += [f"- {d.what}" + (f". Why: {d.why}" if d.why else "") + "\n" for d in c.decisions]
    if c.constraints:
        out.append("\n## Constraints\n")
        out += [f"- {x}\n" for x in c.constraints]
    if c.tried:
        out.append("\n## Already tried\n")
        out += [f"- {t.what}" + (f": {t.result}" if t.result else "") + "\n" for t in c.tried]
    if c.notes:
        out.append(f"\n## Notes\n{c.notes}\n")
    if h.artifacts:
        out.append("\n## Artifacts\n")
        out += [f"- {a}\n" for a in h.artifacts]
    if h.open_questions:
        out.append("\n## Open questions\n")
        out += [f"- {q}\n" for q in h.open_questions]
    if mem:
        out.append("\n## Shared memory for this project\n")
        for m in mem:
            refs = "".join(f" ({r})" for r in m.refs)
            out.append(f"- [{m.kind}] {m.text}{refs} `{m.id}`\n")
    out.append("\n---\n")
    if via_link:
        out.append(
            f"You ({agent}) have picked this up through a CCMD link and have no CCMD tools. "
            "Continue the work with the user. When it is done or needs to go back, end with a "
            "short summary (goal, what you did, decisions and why, open questions) that the "
            f"user can pass on with `ccmd handoff --to {h.from_.agent}`.\n")
        return "".join(out)
    out.append(f"You ({agent}) have picked this up. " if claimed else "Peek only: not picked up. ")
    out.append("Save new decisions with the `remember` tool (kind decision). ")
    out.append(f"To hand back, use the `handoff` tool with to={h.from_.agent}.\n")
    return "".join(out)


def _age(dt: datetime | None) -> str:
    if not dt:
        return ""
    s = (datetime.now(timezone.utc) - dt).total_seconds()
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{int(s // n)}{unit}"
    return "now"


def render_handoff_list(hs: list[Handoff]) -> str:
    if not hs:
        return "No handoffs.\n"
    rows = [["ID", "STATUS", "FROM", "TO", "PROJECT", "AGE", "GOAL"]]
    for h in hs:
        goal = h.goal if len(h.goal) <= 60 else h.goal[:59] + "…"
        rows.append([h.id, h.status, h.from_.agent, h.to.agent or "", h.project or "",
                     _age(h.created_at), goal])
    return _table(rows)


def render_memory(items: list[MemoryItem]) -> str:
    if not items:
        return "Nothing found.\n"
    out = []
    for m in items:
        scope = m.scope + (f":{m.scope_name}" if m.scope_name else "")
        out.append(f"{m.id}  [{m.kind}, {scope}, by {m.author_agent}]\n  {m.text}\n")
        out += [f"  ref: {r}\n" for r in m.refs]
        if m.replaced_by:
            out.append(f"  (replaced by {m.replaced_by})\n")
    return "".join(out)


def _human(n: int) -> str:
    for div, suf in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "k")):
        if n >= div:
            return f"{n / div:.1f}{suf}"
    return str(n)


def render_usage(rows: list[UsageRow], since: str, by: str) -> str:
    if not rows:
        return f"No usage recorded in the last {since}.\n"
    t: list[list[Any]] = [[by.upper(), "SESSIONS", "REQUESTS", "INPUT", "OUTPUT", "CACHE READ",
                           "CACHE WRITE", "REASONING", "COST (API EQUIV.)"]]
    for r in rows:
        t.append([r.key, r.sessions, r.requests, _human(r.input_tokens), _human(r.output_tokens),
                  _human(r.cache_read_tokens), _human(r.cache_write_tokens),
                  _human(r.reasoning_tokens), "-" if r.cost_usd is None else f"${r.cost_usd:.2f}"])
    return (f"Usage since {since}, by {by}\n\n" + _table(t) +
            "\nTokens are what each CLI reported. On a subscription, cost is what the\n"
            "same use would cost on the API, not what you pay.\n")


def _table(rows: list[list[Any]]) -> str:
    cells = [[str(c) for c in r] for r in rows]
    widths = [max(len(r[i]) for r in cells) for i in range(len(cells[0]))]
    return "".join("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip() + "\n" for r in cells)
