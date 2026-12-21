# CCMD (Central Command)

A control plane for your AI agents (Claude Code, Claude desktop, Codex, Antigravity, ChatGPT, Gemini):
shared memory, handoffs between agents, and usage tracking. Later: chains of
agents and shared rules for agents from several people.

Status: **v1**, which proves one use case: *never re-explain anything*. Start
a task in Claude Code, hand it to Codex mid-way, and Codex picks it up with
the goal, decisions and why, constraints, what was tried, and artifacts.
Design and decisions: [docs/design.md](docs/design.md).

## Quick start (Mac)

Needs Docker, Go 1.24+ and (for development) `uv`.

```sh
git clone https://github.com/nt-1/ccmd && cd ccmd
cp .env.example .env     # optional: change ports or passwords (see below)
make up                  # API on :8787, Postgres, Kafka, OTel Collector, SilverBullet
make install             # builds ccmd into $(go env GOPATH)/bin
make setup               # points ccmd at the API, finds your agents and connects
                         # them after one yes (MCP, instructions, start hooks, telemetry)
ccmd root add ~/Documents/Work --as work   # optional: portable file references
ccmd doctor
```

Setup ends with a short list of what is left for you (restart Claude desktop
and turn on its ccmd connector once; trust ccmd's start hook once in Codex
with `/hooks`). Typing `ccmd` on its own the first time runs the same setup.

### Which apps connect

`ccmd setup` (or `make setup`) finds every app below on your Mac (command,
app or config folder) and connects them all; `ccmd connect <name>` does one.

| App | `ccmd connect` | Shared memory and handoffs | Usage |
|---|---|---|---|
| Claude Code (terminal, IDE) | `claude` | yes | yes |
| Claude Desktop (chat) | `claude-desktop` | yes, through the MCP tools | no: it sends no telemetry |
| Codex CLI, Codex IDE extension, Codex in the ChatGPT desktop app | `codex` | yes (all three share `~/.codex/config.toml`) | yes |
| Antigravity (`agy`, replaced Gemini CLI) | `antigravity` | yes | not yet |
| claude.ai (web, projects, mobile), ChatGPT chat | custom connector, see [docs/remote.md](docs/remote.md) | yes, through `/mcp` with Google sign-in, via a tunnel | no |
| Gemini on the web | nothing to connect | through private handoff links ([docs/remote.md](docs/remote.md)) | no |

Desktop apps have no project folder, so in them name the project when you ask
("pick up the ccmd handoff", "remember for ccmd that ...").

### Port already in use?

If `make up` fails with `port is already allocated`, something else on your
machine uses that port (often a local Postgres on 5432). Set another host port
in `.env`, then start again and re-run setup so the CLI and agents follow:

```sh
cp .env.example .env     # if you have not yet
# edit .env, for example: CCMD_POSTGRES_PORT=5433
make up && make setup
```

| Variable | Default | Service |
|---|---|---|
| `CCMD_API_PORT` | 8787 | CCMD API |
| `CCMD_POSTGRES_PORT` | 5432 | Postgres |
| `CCMD_KAFKA_PORT` | 9092 | Kafka |
| `CCMD_OTLP_GRPC_PORT` | 4317 | OTel Collector, gRPC |
| `CCMD_OTLP_HTTP_PORT` | 4318 | OTel Collector, HTTP |
| `CCMD_SILVERBULLET_PORT` | 3000 | SilverBullet |

Only the ports on your machine change; the services still talk to each other
on their usual ports inside Docker. Every port listens on 127.0.0.1 only.
`make` reads `.env`. Outside `make`, `ccmd` follows `CCMD_API_PORT` and the
OTLP variables when they are set in your shell, and `ccmd use <url>` points
it at any API. Re-running `make setup` after a port change updates
what `ccmd connect` wrote earlier, and leaves settings you made yourself alone.

## Use it

In any agent, mid-task: *"continue this in Codex"* (or Claude, Claude
desktop, Antigravity, ChatGPT, Gemini). The agent writes the handoff itself,
and CCMD opens the other agent for you:

| Continue in | What CCMD does |
|---|---|
| Claude Code, Codex, Antigravity | opens a new Terminal tab in the project folder, already picking up |
| Claude desktop, Codex or ChatGPT app (no command installed) | opens the app, with the request on the clipboard |
| claude.ai, ChatGPT on the web | opens the site with the request typed in |
| Gemini on the web | opens Gemini, with a prompt and a private link on the clipboard |

If the other agent was already open, or you open it later, it tells you a
handoff is waiting when its session starts (Claude Code and Codex), or you
just say *"continue"*. Add `--no-open` (CLI) or `open: false` (tool) to
skip opening.

The same from a terminal:

```sh
ccmd handoff --to codex --goal "Add --by week to ccmd usage" \
  --done "one row per ISO week; tests pass" \
  --decision "Group in SQL | the API owns all logic" \
  --tried "date_trunc in Python | timezone bugs" \
  --artifact server/src/ccmd_api/usage.py --question "Weeks start Monday?"
ccmd inbox                       # what is waiting for you
ccmd pickup                      # newest open handoff for this agent (from a plain
                                 # terminal: the only one waiting, or pick from a list)
ccmd pickup --gemini             # Gemini web: a secret link to paste (docs/remote.md)
ccmd remember --kind decision "Postgres is the source of truth for memory"
ccmd recall postgres
ccmd usage --since 7d --by model
```

`ccmd help` lists every command. See [AGENTS.md](AGENTS.md) for what agents
are told.

Default addresses (see the port table above to change them):

| Service | URL |
|---|---|
| CCMD API (OpenAPI docs at `/docs`) | http://localhost:8787 |
| Postgres + pgvector | `postgresql://ccmd:ccmd@localhost:5432/ccmd` |
| Kafka | `localhost:9092` |
| OTel Collector | gRPC `localhost:4317`, HTTP `localhost:4318` |
| SilverBullet (memory UI) | http://localhost:3000 (login `ccmd` / `ccmd`) |

The passwords are local development defaults only. The API listens on
localhost only and has no auth unless you set `CCMD_API_TOKEN` (and
`CCMD_TOKEN` for the CLI).

## How it fits together

```
Claude Code ─┐  MCP (ccmd mcp) or ccmd CLI          ┌─▶ Postgres (source of truth)
Codex CLI   ─┼──────────────────────────▶ CCMD API ─┼─▶ ~/.ccmd/memory (markdown mirror, SilverBullet)
             │  OTel ─▶ Collector ─▶ /otlp/v1/logs  └─▶ outbox ─▶ Kafka (events)
```

## Layout

- `server/`: CCMD API (Python, FastAPI, Postgres)
- `cli/`: `ccmd` CLI and MCP server (Go, standard library only)
- `docs/`: design and decisions
- `examples/memory/`: example memory pages (your real memory lives in `~/.ccmd/memory`, outside the repo)
- `ops/`: config for the local stack

## Development

```sh
make test       # API tests need Postgres (make up); CLI tests need nothing
make api        # run the API from source (stop the compose api first)
```

## License

Apache 2.0. See [LICENSE](LICENSE).
