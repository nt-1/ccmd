---
title: CENTRAL design
status: draft
updated: 2026-12-17
---

# CENTRAL: design

CENTRAL is a control plane for a person's (and later a group's) AI agents:
Claude Code, Codex CLI and Gemini CLI to start. It gives them shared memory,
moves work between them, runs chains of agents, tracks what they use, and
enforces group rules.

This document records the principles, use cases and architecture agreed so
far. Anything marked **Open** is still to be decided.

## 1. Principles

1. **Control plane, not runtime.** The agents run their own loops, under their
   own subscriptions. CENTRAL offers tools, launches agents, observes and
   advises. It does not proxy or meter LLM calls. (Lesson from Ming: there the
   platform owned the loop; here it does not.)
2. **Subscriptions first.** Claude, ChatGPT and Gemini are on subscriptions,
   so cost means *quota used against plan limits*, plus an "API-equivalent"
   estimate. No design that breaks subscription logins (e.g. an API proxy).
3. **The handoff contract is the core primitive.** Every transfer of work, from
   agent to agent, step to step, or person to person, uses the same structured
   handoff. Use cases 1, 2 and 3 are all built on it.
4. **Rules are enforced by gating resources, not by asking agents.** Agents
   can ignore instructions. The platform's power comes from what it controls:
   task assignment, write access to shared memory and repos, credentials, and
   merge or release rights.
5. **Memory is markdown in git.** Humans and agents read and edit the same
   files. Agents write through CENTRAL's tools; humans browse and fix in
   SilverBullet; git gives history and review.
6. **Everything is an event.** Tasks, handoffs, chain steps, rule checks and
   usage reports are events on Kafka. State views (inbox, costs, evals) are
   consumers of that log.
7. **Hub and spoke, multi-user from day one.** A central server holds shared
   memory, rules and coordinating agents. A thin local runner on each person's
   machine connects their agents.
8. **Open source, local first.** Every building block is open source. The whole
   stack runs locally with `docker compose`; production runs on GCP.
9. **API first; the CLI and MCP are thin clients.** All logic lives in the
   CENTRAL API. The `ccmd` CLI ("Central Command", written in Go) is the
   main client for humans and local agents; the MCP server serves browser
   agents and MCP-native tools. The API's address is a setting (`ccmd use
   local|cloud|team`), so local-first evolves into server and collaboration
   by configuration, not rewrite.
10. **Humans in the loop by default.** Chains pause for approval before steps
   that write code or spend significant quota, until trust is earned.

## 2. Key use cases

### UC1: Never re-explain anything
Start a task in Claude, hand it to Codex or Gemini mid-way, and it picks up
with full context: goal, decisions and why, constraints, what was tried, and
artifacts. Today every switch costs ten minutes of re-briefing.

### UC2: Chains of agents
Define a recipe such as *Gemini researches → Claude designs → Codex builds →
Claude reviews*. CENTRAL launches each step headlessly (`claude -p`,
`codex exec`, `gemini -p`) on the local runner, passes the handoff along, and
pauses at checkpoints.
- Start with **fixed recipes**. A coordinating LLM (DeepSeek or Mistral) that
  picks the next hop comes later, trained on the log of which chains worked.

### UC3: Agents from several people, working under shared rules
Several people bring their own agents to a shared project. A central agent
splits the work, prevents two agents editing the same thing, enforces the
group's rules (budgets, no production access, review before merge), and
keeps an audit trail.

### Supporting capabilities (not headline use cases)
- **Quota-aware routing advice:** which agent to use given task type, track
  record and remaining quota.
- **One inbox:** what every agent did, is blocked on, needs approval for, and
  used.
- **Delegation evals:** did the task succeed, how much rework, per agent per
  task type. Feeds routing.

## 3. Architecture

```
  Person's machine (local runner)                Central server (GCP later)
 ┌──────────────────────────────┐             ┌─────────────────────────────┐
 │ Claude Code  Codex  Gemini   │──MCP──────▶ │ CENTRAL API + MCP server    │
 │      │         │       │     │             │   handoffs, chains, tasks   │
 │      └──OTel───┴───────┘     │──OTLP─────▶ │ OTel Collector              │
 │ runner: launches headless    │◀─tasks───── │ Policy (OPA, later)         │
 │ CLIs for chain steps         │             │ Postgres + pgvector         │
 └──────────────────────────────┘             │ Kafka (event log)           │
                                              │ Memory: markdown in git     │
              Human ──browser──▶ SilverBullet │   ◀── SilverBullet UI       │
                                              └─────────────────────────────┘
```

| Block | Choice | Role |
|---|---|---|
| API + MCP server | Python, FastAPI, `mcp` SDK, `uv` | Tools for agents (`remember`, `recall`, `handoff`, `claim_task`…), API for chains and inbox |
| State | Postgres + pgvector | Tasks, chains, agents, people, search index over memory |
| Event log | Apache Kafka (KRaft, single node locally) | Every event; drives chains, audit, views |
| Usage | OpenTelemetry Collector | Receives OTel from the three CLIs, publishes to Kafka |
| Memory | Markdown files in git (`memory/`) | Source of truth for shared memory |
| Human UI for memory | SilverBullet | Browse, edit, query memory. Personal window, not the rules engine |
| Rules | Open Policy Agent | Deferred: rules live in code until UC3 is real |
| CLI | `ccmd`, in Go | `recall`, `remember`, `handoff`, `chain run`, `use <endpoint>`… Startup time matters: Python ~100-300 ms, Go ~10 ms per call |
| Local runner | `ccmd runner` (same binary) | Launches headless CLIs, connects them to the server |
| Coordinator agent | Hermes Agent (Nous Research, open source), used as a Python library | Step 3. Routing, chains, scheduled jobs, phone access via messaging. Uses a CENTRAL memory provider plugin |
| Coordinator model | DeepSeek or Mistral, via the coordinator | Deferred. Note: whatever it sees leaves the machine |

### Reaching browser-based agents
Browser agents (Gemini web "custom apps", ChatGPT and claude.ai custom
connectors) call an MCP server **from the provider's cloud**, so they cannot
reach `localhost`. CENTRAL therefore exposes MCP over HTTP at a public,
authenticated URL:
- **Development:** a tunnel (Cloudflare Tunnel or Tailscale Funnel) in front
  of the local server.
- **Production:** the same endpoint on Cloud Run.
- **Auth from day one:** OAuth, with dynamic client registration (Gemini
  supports it). A public endpoint without auth would expose all memory.
- Local CLIs (Claude Code, Codex, Gemini CLI) can use the same endpoint or a
  local one.
- Note (Dec 2026): Gemini web custom apps are US-only, personal accounts,
  English. From the UK, Gemini CLI is the Gemini route for now.

### Connecting tools: `ccmd connect`
Integration must take one command.
- `ccmd connect` detects installed agents (Claude Code, Codex, Gemini CLI,
  Claude Desktop…) and for each: registers ccmd as an MCP server, installs a
  short ccmd skill or instructions block, and points its telemetry at the
  collector. `ccmd disconnect` reverts everything; `ccmd doctor` checks it.
- The same binary serves MCP over stdio (`ccmd mcp`), so local MCP clients
  launch it directly. One binary: CLI, MCP server, runner.
- `ccmd connect web` prints the one URL to paste into ChatGPT, claude.ai or
  Gemini web connector settings (tunnel locally, Cloud Run later). That paste
  is the only manual step, imposed by each provider.

### Local files as memory: named roots
When local, existing files and folders are memory **in place**, not copied.
- **Named roots:** `ccmd root add ~/Documents/Work --as work`. Memory stores
  portable references like `work:/central/docs/design.md`; each machine
  translates them to its own full path. Raw absolute paths are machine
  specific and break on a server or a colleague's laptop.
- **Full paths for agents:** ccmd always hands agents absolute, resolved
  paths, so relative paths and `~` never break across working directories,
  sandboxes or mounts.
- **Scope:** only registered roots are indexed, never the whole disk;
  `.gitignore` and `.ccmdignore` are respected; the index watches for changes.
- **Private by default:** local file content stays local. Only references and
  explicitly shared content go to the server.

### Kafka topics (first cut)
- `tasks` — created, claimed, completed, failed
- `handoffs` — handoff contract published
- `chains` — step started, step finished, checkpoint reached, approved
- `memory` — page written or changed
- `usage` — per-session token and quota data from OTel
- `policy` — rule checks and their decisions

### GCP mapping
Cloud Run (API, policy), Cloud SQL (Postgres), Google Managed Service for
Apache Kafka, Cloud Run or a small VM for SilverBullet (lesson from Ming docs:
SilverBullet on GCP was easy; watch git sync and don't run git as root).

### Coordinator: Hermes Agent
Hermes is an always-on open-source agent with persistent memory, self-written
skills, a scheduler, subagents, MCP client support and messaging gateways.
Its memory, model, context engine and execution environment are all plugins,
and it can be embedded as a Python library.

How it fits CENTRAL:
- **Just another agent.** It connects to CENTRAL over MCP like Claude, Codex
  and Gemini. CENTRAL stays the source of truth; Hermes is not the platform.
- **CENTRAL memory provider plugin.** Hermes reads and writes CENTRAL's shared
  memory instead of keeping its own, so there is no second memory silo.
- **Jobs it takes on:** choosing the next hop in chains (after fixed recipes
  prove out), scheduled jobs (memory tidy-up, delegation evals, morning
  summary), and a front door from the phone (Telegram, Slack…).
- **Launching agents** goes through CENTRAL's local runner. Hermes can hand
  turns to Codex natively; Claude Code and Gemini support is unconfirmed.
- **Exit plan.** If Hermes fights the design, replace it with a small
  coordinator on Pydantic AI, smolagents or LangGraph. Cheap, because all
  integration goes through MCP and the handoff contract.

## 4. The handoff contract (draft)

```yaml
id: hof_...
from: {person: antoine, agent: claude-code, session: ...}
to:   {agent: codex | any, person: optional}
goal: one sentence
done_means: testable completion criteria
context:
  decisions: [{what, why}]
  constraints: []
  tried: [{what, result}]
artifacts: [paths, branches, PRs, memory pages]
open_questions: []
checkpoint: auto | approve
```

## 5. Open questions
- Python vs TypeScript for the server (Python assumed, matching Ming).
- How memory is organised: per person, per project, shared; and who may write
  where.
- Which quota numbers each CLI actually exposes, and how to estimate the rest.
- Auth for multiple people (when UC3 starts).
- When to bring in OPA.
- Hermes: confirm license and that a custom memory provider can cover all of
  its memory (not just part of it); check Claude Code and Gemini support.
- Proposed for reliability and latency (to confirm): keep Kafka off the
  synchronous path (write to Postgres, then publish via an outbox), and make
  Postgres the source of truth for memory writes with the markdown folder as
  a two-way mirror, so git is never on an agent's critical path.

## 6. Plan
1. Principles and scope — this document. ← *now*
2. Memory model: what is stored, who writes, conflicts, staleness.
3. Delegation, chains and cost tracking: handoff contract, recipes, numbers.
   Includes the coordinator design: Hermes as a library, its CENTRAL memory
   provider, and which jobs it owns.
4. Thin first version: MCP server + shared instructions, wired into one agent.
   API plus the `ccmd` CLI (`connect`, `root`, `recall`, `remember`,
   `handoff`, `mcp`), documented in AGENTS.md. MCP over HTTP with
   OAuth from the start; tested through a tunnel, then
   deployed to Cloud Run so browser agents can connect.
5. Coordinator v1: Hermes connected over MCP with the CENTRAL memory
   provider, running fixed chain recipes and one scheduled job.
