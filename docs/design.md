---
title: CCMD design
status: v1 built (plan step 4); 4b local version built; easy setup and "continue in Y" built
updated: 2026-12-21
---

# CCMD: design

CCMD is a control plane for a person's (and later a group's) AI agents:
Claude Code, Codex CLI and Gemini CLI to start. It gives them shared memory,
moves work between them, runs chains of agents, tracks what they use, and
enforces group rules.

This document records the principles, use cases and architecture agreed so
far. Anything marked **Open** is still to be decided.

## 1. Principles

CCMD is **Kubernetes for AI agents**: a control plane that schedules work onto
agents and keeps shared state, while the agents do the actual work. (Or, less
technically: the control tower, not the pilot.)

| Kubernetes | CCMD |
|---|---|
| `kubectl` + contexts | `ccmd` + `ccmd use local\|cloud\|team` |
| Control plane / API server | CCMD API |
| etcd (source of truth) | Postgres |
| Node + kubelet | Your machine + `ccmd runner` |
| Pod | An agent session (Claude, Codex, Gemini) |
| Admission controller / RBAC | Rules (OPA later) |

Four principles, each a well-known one:

1. **Control plane, not data plane.** Agents run themselves on your
   subscriptions. CCMD schedules, advises and watches, but never sits inside
   their calls. "Cost" means quota used per plan.
2. **Single source of truth (SSOT).** One shared memory that every agent and
   person reads and writes. Local files count too, referenced in place and
   private unless shared.
3. **Design by contract.** Every transfer of work (agent to agent, step to
   step, person to person) uses the same handoff contract: goal, what's done,
   decisions and why, and what "done" means. Risky steps wait for a human.
4. **Least privilege.** Rules hold because CCMD controls what agents need
   (task assignment, write access, credentials, merge rights), not because
   agents are asked nicely. This is what lets several people's agents share
   a project.

**Engineering rules:**
- *API first, thin clients.* All logic in the CCMD API; the `ccmd` CLI (Go)
  and the MCP server only talk to it.
- *Transactional outbox.* The agent's path is API → Postgres only; events
  reach Kafka afterwards, so Kafka can be down without blocking anyone.
- *Postgres is the SSOT for memory;* markdown in `~/.ccmd/memory` is a
  two-way mirror for humans and SilverBullet.
- *12-factor, open source.* Same build runs locally with docker compose and
  on GCP, configured by environment.
- *KISS / YAGNI.* v1 proves one use case; everything else waits.

## 2. Key use cases

### UC1: Never re-explain anything
Start a task in Claude, hand it to Codex or Gemini mid-way, and it picks up
with full context: goal, decisions and why, constraints, what was tried, and
artifacts. Today every switch costs ten minutes of re-briefing.

### UC2: Chains of agents
Define a recipe such as *Gemini researches → Claude designs → Codex builds →
Claude reviews*. CCMD launches each step headlessly (`claude -p`,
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
 │ Claude Code  Codex  Gemini   │──MCP──────▶ │ CCMD API + MCP server    │
 │      │         │       │     │             │   handoffs, chains, tasks   │
 │      └──OTel───┴───────┘     │──OTLP─────▶ │ OTel Collector              │
 │ runner: launches headless    │◀─tasks───── │ Policy (OPA, later)         │
 │ CLIs for chain steps         │             │ Postgres + pgvector         │
 └──────────────────────────────┘             │ Kafka (event log)           │
                                              │ Memory: Postgres + md mirror│
              Human ──browser──▶ SilverBullet │   ◀── SilverBullet UI       │
                                              └─────────────────────────────┘
```

| Block | Choice | Role |
|---|---|---|
| API + MCP server | Python, FastAPI, `mcp` SDK, `uv` | Tools for agents (`remember`, `recall`, `handoff`, `claim_task`…), API for chains and inbox |
| State | Postgres + pgvector | Tasks, chains, agents, people, search index over memory |
| Event log | Apache Kafka (KRaft, single node locally) | Every event; drives chains, audit, views |
| Usage | OpenTelemetry Collector | Receives OTel from the three CLIs, publishes to Kafka |
| Memory | Postgres (source of truth), mirrored to markdown in `~/.ccmd/memory` (outside the repo) | Shared memory; the mirror is what humans and SilverBullet read and edit |
| Human UI for memory | SilverBullet | Browse, edit, query memory. Personal window, not the rules engine |
| Rules | Open Policy Agent | Deferred: rules live in code until UC3 is real |
| CLI | `ccmd`, in Go | `recall`, `remember`, `handoff`, `chain run`, `use <endpoint>`… Startup time matters: Python ~100-300 ms, Go ~10 ms per call |
| Local runner | `ccmd runner` (same binary) | Launches headless CLIs, connects them to the server |
| Coordinator agent | Hermes Agent (Nous Research, open source), used as a Python library | Step 3. Routing, chains, scheduled jobs, phone access via messaging. Uses a CCMD memory provider plugin |
| Coordinator model | DeepSeek or Mistral, via the coordinator | Deferred. Note: whatever it sees leaves the machine |

### Reaching browser-based agents
Browser agents (Gemini web "custom apps", ChatGPT and claude.ai custom
connectors) call an MCP server **from the provider's cloud**, so they cannot
reach `localhost`. CCMD therefore exposes MCP over HTTP at a public,
authenticated URL:
- **Development:** Tailscale Funnel in front of the local server (a fixed
  `*.ts.net` address, so a connector is added once).
- **Production:** the same container on an always-on host, after a few days
  of testing the local version. To be decided then (cost first).
- **Auth from day one:** OAuth, with dynamic client registration (Gemini
  supports it). A public endpoint without auth would expose all memory.
- Local CLIs (Claude Code, Codex, Gemini CLI) can use the same endpoint or a
  local one.
- Note (Dec 2026): Gemini web custom apps are US-only, personal accounts,
  English. Until they open in the UK, Gemini web gets handoffs through the
  **Gemini Notebook** (section 6); `/mcp` plugs in unchanged once they do.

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
  portable references like `work:/ccmd/docs/design.md`; each machine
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
Apache Kafka, Cloud Run or a small VM for SilverBullet (SilverBullet on GCP
is straightforward; watch git sync and don't run git as root).

### Coordinator: Hermes Agent
Hermes is an always-on open-source agent with persistent memory, self-written
skills, a scheduler, subagents, MCP client support and messaging gateways.
Its memory, model, context engine and execution environment are all plugins,
and it can be embedded as a Python library.

How it fits CCMD:
- **Just another agent.** It connects to CCMD over MCP like Claude, Codex
  and Gemini. CCMD stays the source of truth; Hermes is not the platform.
- **CCMD memory provider plugin.** Hermes reads and writes CCMD's shared
  memory instead of keeping its own, so there is no second memory silo.
- **Jobs it takes on:** choosing the next hop in chains (after fixed recipes
  prove out), scheduled jobs (memory tidy-up, delegation evals, morning
  summary), and a front door from the phone (Telegram, Slack…).
- **Launching agents** goes through CCMD's local runner. Hermes can hand
  turns to Codex natively; Claude Code and Gemini support is unconfirmed.
- **Exit plan.** If Hermes fights the design, replace it with a small
  coordinator on Pydantic AI, smolagents or LangGraph. Cheap, because all
  integration goes through MCP and the handoff contract.

## 4. The handoff contract (v1)

```yaml
id: hof_...
project: ccmd            # git repository name by default
from: {person: alice, agent: claude-code, session: ...}
to:   {agent: codex | any, person: optional}
goal: one sentence
done_means: testable completion criteria
context:
  decisions: [{what, why}]
  constraints: []
  tried: [{what, result}]
  notes: free text
artifacts: [paths, branches, PRs, memory pages]
open_questions: []
checkpoint: auto | approve
status: open | picked_up | cancelled
```

## 5. Memory model (v1)
Each memory item has:
- **scope:** a person, a project, or shared
- **kind:** fact, decision, preference or note
- **text**, plus **who wrote it** (agent and person)
- **file references** using named roots (`work:/ccmd/docs/design.md`)
- **replaces:** the item it supersedes, so outdated facts are retired, not piled up

Anyone can write to their own scope. Shared scope stays open until there are
other users.

## 6. v1 implementation decisions
Made while building plan step 4. Change them here first.
- **Layout:** `server/` (FastAPI, psycopg 3, no ORM; schema is one idempotent
  SQL file applied at start) and `cli/` (Go, standard library only).
- **One binary, one code path:** the CLI commands and the MCP tools
  (`ccmd mcp`, stdio JSON-RPC) call the same functions, so they cannot drift.
  MCP matters for Codex: its sandbox blocks network for shell commands by
  default, but MCP servers run outside it.
- **Handoffs:** `checkpoint: approve` blocks pickup until `ccmd approve`.
  Pickup is atomic (row lock), so two agents cannot claim the same handoff.
  `ccmd pickup` with no id takes the newest open handoff addressed to this
  agent (or `any`) in the current project (git repo name).
- **Which agent am I:** `CCMD_AGENT`, set by `ccmd connect` in each MCP
  server's config; otherwise detected from `CLAUDECODE=1` or `CODEX_*`.
- **Memory search:** Postgres full-text search plus substring fallback.
  pgvector waits until full-text proves too weak.
- **Markdown mirror is one way for now** (Postgres → `~/.ccmd/memory`).
  Reading human edits back is a later step.
- **Usage:** the collector forwards OTLP logs to the API as JSON
  (`/otlp/v1/logs`); the API keeps one row per model request from
  `claude_code.api_request`, `codex.sse_event` and
  `gemini_cli.api_response`. Logs, not metrics, because per-request events
  avoid metric temporality issues. Cost shown is the CLI's API-equivalent
  estimate (Claude only), not what a subscription costs.
- **Outbox relay** runs inside the API and publishes to Kafka when
  `KAFKA_BOOTSTRAP_SERVERS` is set; while Kafka is down, rows wait.
- **Auth:** optional bearer token (`CCMD_API_TOKEN`); the compose API binds
  to localhost only. OAuth arrives with step 4b.
- **Named roots** live in `~/.ccmd/config.json`. The CLI converts paths to
  `root:/rel` before sending and back to absolute paths on pickup, so the
  server never needs machine-specific paths.
- **`ccmd connect`** writes only between `ccmd:begin`/`ccmd:end` markers
  (instructions files, Codex `config.toml`) or adds only its own env keys
  (Claude `settings.json`), so `ccmd disconnect` reverts cleanly. Gemini is
  not wired yet.
- **Desktop apps:** Claude Desktop gets `ccmd mcp` in
  `claude_desktop_config.json` (`CCMD_AGENT=claude-desktop`); no usage, as it
  has no telemetry. Codex in the ChatGPT desktop app and the IDE extension
  read the CLI's `~/.codex/config.toml`, so `ccmd connect codex` covers them.
  ChatGPT's own chat only reaches remote HTTPS MCP servers, so it uses
  step 4b. Desktop apps start MCP servers outside any repository, so there
  the project is empty and the agent passes it; recall and pickup then search
  every project.
- **Remote MCP (4b):** `/mcp` on the API, Streamable HTTP, stateless, JSON
  responses, built on the official MCP Python SDK. Same tool names and
  arguments as `ccmd mcp` (a test compares them with `cli/mcp.go`); tools call
  the same functions as the REST routes. Remote agents have no folder, so
  they pass the project.
- **Sign-in (4b):** CCMD is its own OAuth 2.1 authorization server: PKCE
  (S256), Dynamic Client Registration and Client ID Metadata Documents, so
  claude.ai, ChatGPT and Claude Code connect with no setup. Identity comes
  from Google (OpenID Connect) and only `CCMD_ALLOWED_EMAILS` get in. A consent
  page names the app and where it returns, and a cookie ties Google's answer
  to the browser that started. Access tokens last 1 hour; refresh tokens
  rotate, and reusing one revokes the sign-in. Codes and tokens are stored
  hashed. Chosen over Auth0 (one less vendor) and a passphrase (weaker).
- **Public mode (4b):** `CCMD_PUBLIC_URL` turns it on. Sign-in pages are open,
  `/mcp` takes OAuth tokens, every other route needs `CCMD_API_TOKEN`. Locally
  it runs as a second container (`api-public`, port 8788, `make public`) that
  shares Postgres with the normal API, so local agents and the tunnel never
  share a port, and it has no static token, so the tunnel reaches `/mcp`
  only. `CCMD_REQUIRE_PUBLIC` makes it refuse to start without sign-in.
- **Gemini web through the Gemini Notebook (21 Dec):** handing off to Gemini
  web did not work with secret links (PR 6, removed), because Google limits
  which URLs Gemini can open. A better, if sadly Google-specific, option is
  to use Gemini Notebook to give Gemini the handoff and its memory. So when a handoff is addressed to `gemini` (on
  create, or on approval when it waits for a human), the API adds its
  briefing as a Markdown source to one notebook, "CCMD handoffs"
  (`CCMD_GEMINI_NOTEBOOK`), found by title or created once, and marks the
  handoff picked up by `gemini`: from then on Gemini has it and CCMD cannot
  see whether it was read. The person says "@Gemini Notebook pick up hof_…".
  The source title starts with the date and id. Only project and shared
  memory go in, never person memory, since the content then lives at Google.
  If adding fails the handoff stays open with `delivery_error`, and
  `ccmd notebook push <id>` retries. Uses the Gemini Notebook API (public
  preview, personal Google accounts) with the person's gcloud
  application-default credentials (notebook scope) mounted read-only, so no
  OAuth client, no tunnel and the Mac may sleep afterwards. It can add
  sources but not delete them, so old handoffs stay in the notebook. Handing
  back from Gemini is a summary the person passes to `ccmd handoff`. Chosen
  over a Google Drive doc (needs Drive write access) and copying the
  briefing to the clipboard (a long paste each time).
- **Agent names for remote clients:** from the app's own name: `claude-ai`,
  `chatgpt`, `claude-code`, `gemini`, else a slug of the name.
- **Ports:** every host port in `docker-compose.yml` is set from `.env`
  (`CCMD_*_PORT`, defaults unchanged) and bound to 127.0.0.1. The CLI, the
  API run from source, the tests and `ccmd connect` read the same variables;
  `make` loads `.env`, and `make setup` re-points the CLI and agents.

## 7. Easy setup and "continue in agent Y" (21 Dec)
**Status: built** (agreed with Antoine 21 Dec: open Y *and* remind on start). First real use showed two kinds of friction:
setup needs you to know which agents to connect, and a handoff needs you to
know the commands on both sides (`--agent` in Terminal, the connector toggle
in Claude desktop, a different route per app). Goal: the person says one
sentence in agent X and only opens (or not even opens) agent Y.

### 7.1 Setup finds your agents: `ccmd setup`
Runs on first use (any `ccmd` command with no config) and any time after.
1. **Checks the stack** (API reachable) and offers to start it.
2. **Finds agents** three ways: commands on PATH (`claude`, `codex`, `agy`),
   apps (`Claude.app`, `ChatGPT.app`, `Codex.app`, `Antigravity.app`), and
   their config folders (`~/.claude`, `~/.codex`, Antigravity's). Web chats
   (claude.ai, ChatGPT, Gemini web) leave no trace on the machine, so setup
   asks once whether you use them.
3. **Shows one list and asks once:**
   ```
   Found on this Mac            How it connects
   [x] Claude Code              directly
   [x] Claude desktop           directly (then switch on "ccmd" once in the app)
   [x] Codex (CLI, app, IDE)    directly
   [x] Antigravity (agy)        directly
   Web chats, do you use them?
   [ ] ChatGPT / claude.ai      the tunnel + Google sign-in, one paste per app
   [ ] Gemini web               Gemini Notebook (one gcloud sign-in)
   Connect the ticked ones? [Y/n]
   ```
4. **Proves it works:** each connected agent gets a check (`ccmd doctor`),
   and anything left for the person (the Claude desktop toggle, a connector
   URL to paste) is printed as a short to-do list, not buried in docs.
5. **Keeps watching:** `ccmd doctor` checks every agent it finds, so one
   installed later shows up as "FIX ... `ccmd setup`".

Antigravity replaces Gemini CLI (discontinued Dec 2026): `ccmd connect agy`
registers `ccmd mcp` in its MCP config and adds the instructions block.

### 7.2 "Continue this in Y"
**Sending side: one sentence.** "Continue this in Codex" is enough. The
instructions block tells every agent to write the full contract itself (never
ask the person to fill it in) and call `handoff` with `to` set from plain
names: Claude, Claude Code, Claude desktop, Codex, ChatGPT, Antigravity,
Gemini. "Claude" means any Claude.

**Then CCMD opens Y for you** (new `open` step, on by default, only from the
local `ccmd mcp`/CLI since a cloud chat cannot start apps on your Mac):

| Target | What happens |
|---|---|
| Claude Code, Codex CLI, Antigravity | New Terminal tab in the same folder running `claude "pick up hof_…"` (or `codex`, `agy`). Nothing to type. |
| Claude desktop, ChatGPT/Codex app | Opens the app with the pickup request on the clipboard; paste it or say "continue". |
| claude.ai, ChatGPT web | Opens the site with "pick up hof_…" prefilled where supported. |
| Gemini web | Already in the Gemini Notebook (the API adds it); opens Gemini with "@Gemini Notebook pick up hof_…" on the clipboard. |

**Receiving side: nothing, or one word.** Three safety nets, so it also
works when Y was already open or opened later by hand:
1. **Start hook.** Claude Code and Codex both support session-start hooks.
   `ccmd connect` adds one that runs `ccmd inbox --hook`: if a handoff waits
   for this agent and project, the agent opens with "Codex left you: *goal*.
   Pick it up?" and "yes" is enough.
2. **Plain words.** "continue", "pick up", "what's next" make the agent call
   `pickup` with no id (newest for me in this project, else in any project).
3. **Terminal.** `ccmd pickup` stops requiring `--agent`: with one waiting
   handoff it takes it; with several it lists them and asks.

### 7.3 How it is built
- **Agent names live in the API** (`agents.py`): "Claude Code", "agy",
  "ChatGPT" are normalised on create and pickup, so every client (CLI, local
  MCP, `/mcp`) agrees. `claude` is a family: Claude Code, Claude
  desktop and claude.ai all see and can pick up a handoff to "Claude".
- **Opening is client side** (`cli/open.go`), because only a process on the
  Mac can start apps: `osascript` opens a Terminal tab
  (`cd <project> && codex '<prompt>'`; `agy -i` for Antigravity); `open -a`
  for apps; prefilled `?q=` links for claude.ai and ChatGPT; Gemini web
  opens with the notebook request on the clipboard. The project folder is the current repository, else a
  folder of that name under a named root, else home. `checkpoint: approve`
  never opens. Cloud chats (`/mcp`) cannot open anything, so they return a
  prefilled link to give the person where one exists.
- **Start hooks:** a `SessionStart` hook (`startup|clear`) running
  `ccmd inbox --hook --agent <name>` in Claude Code's `settings.json` and
  Codex's `~/.codex/hooks.json`. It prints a short note (added to the
  agent's context) when something waits, prints nothing otherwise, gives up
  after 2 s and never fails, so a stopped API never blocks an agent. Codex
  asks the person to trust new hooks once (`/hooks`). Antigravity and the
  desktop apps get no hook; there "continue" is enough.
- **Pickup without `--agent`:** a plain terminal picks up on behalf of the
  agent the handoff is for (`any` becomes `human`, `claude` becomes
  `claude-code`). With several waiting it asks which, or lists them.
- **Antigravity:** `ccmd mcp` in `~/.gemini/config/mcp_config.json`
  (`CCMD_AGENT=antigravity`) and the instructions block in
  `~/.gemini/AGENTS.md`. No usage yet.
- **First run:** `setup_done` in `~/.ccmd/config.json`; a bare `ccmd` in a
  terminal runs setup until it is set. `make setup` runs `ccmd setup`.

### 7.4 Out of scope here
The shared multi-agent workspace (several agents on one goal, instead of
A to B) is a separate design; the inbox and plain agent names above are
pieces it can reuse.

## 8. Open questions
- Python vs TypeScript for the server (Python assumed).
- Which quota numbers each CLI actually exposes, and how to estimate the rest.
- Auth for multiple people (when UC3 starts).
- When to bring in OPA.
- Hermes: confirm license and that a custom memory provider can cover all of
  its memory (not just part of it); check Claude Code and Gemini support.

## 9. Plan
1. Principles and scope — this document. ✓
2. Memory model — v1 shape in section 5. ✓ (refine as we build)
3. Delegation, chains and cost tracking: handoff contract, recipes, numbers.
   Includes the coordinator design: Hermes as a library, its CCMD memory
   provider, and which jobs it owns.
4. **Thin first version — proves use case 1 only**, between Claude Code and
   Codex on one Mac: `ccmd handoff` in one, `ccmd pickup` in the other with
   full context, both reading and writing shared memory, and `ccmd usage`
   showing what each used. Out of scope: chains, Hermes, policy rules,
   multiple users, browser connector.
   Builds the API plus the `ccmd` CLI (`connect`, `root`, `recall`,
   `remember`, `handoff`, `pickup`, `usage`, `mcp`), documented in AGENTS.md.
   ✓ Built; see section 6. Next: use it for real between Claude Code and
   Codex and fix what hurts.
4b. Public MCP over HTTP with OAuth, tested through a tunnel, then deployed
   so browser agents and Claude projects can connect. ✓ Local version built
   (Tailscale Funnel, Google sign-in; see section 6 and `docs/remote.md`).
   Next: a few days of real use, then choose the always-on host.
5. Coordinator v1: Hermes connected over MCP with the CCMD memory
   provider, running fixed chain recipes and one scheduled job.
