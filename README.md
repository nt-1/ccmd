# CCMD (Central Command)

A control plane for your AI agents (Claude Code, Codex CLI, Gemini CLI):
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
make up                  # API on :8787, Postgres, Kafka, OTel Collector, SilverBullet
make install             # builds ccmd into $(go env GOPATH)/bin
ccmd root add ~/Documents/Work --as work   # optional: portable file references
ccmd connect             # wires Claude Code and Codex to CCMD (MCP, instructions, telemetry)
ccmd doctor
```

Restart Claude Code and Codex after `ccmd connect`.

## Use it

In Claude Code, mid-task: *"hand this off to Codex"*. Claude calls the
`handoff` tool and tells you the id. In Codex: *"pick up the handoff"*.
Codex calls `pickup` and gets the full briefing.

The same from a terminal:

```sh
ccmd handoff --to codex --goal "Add --by week to ccmd usage" \
  --done "one row per ISO week; tests pass" \
  --decision "Group in SQL | the API owns all logic" \
  --tried "date_trunc in Python | timezone bugs" \
  --artifact server/src/ccmd_api/usage.py --question "Weeks start Monday?"
ccmd pickup                      # in the other agent: newest open handoff for it
ccmd remember --kind decision "Postgres is the source of truth for memory"
ccmd recall postgres
ccmd usage --since 7d --by model
```

`ccmd help` lists every command. See [AGENTS.md](AGENTS.md) for what agents
are told.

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
