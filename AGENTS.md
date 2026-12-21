# AGENTS.md

Instructions for any agent (Claude Code, Codex, Gemini, …) working in this repo.

## Project
CCMD is a control plane for AI agents. Read `docs/design.md` before
changing anything; it holds the principles and decisions. v1 (use case 1:
handoffs between Claude Code and Codex, shared memory, usage) is built.
Do not add features beyond the current plan step unless asked.

## Layout
- `server/`: CCMD API, Python 3.12+, FastAPI, psycopg 3, managed with `uv`.
  All logic lives here (API first).
- `cli/`: the `ccmd` CLI and its MCP server (`ccmd mcp`), Go, standard
  library only. A thin client: no business logic.
- `ops/`, `docker-compose.yml`: the local stack.

## Conventions
- Never work directly on `main`. Prefix branches with your agent name:
  `claude/`, `codex/`, `gemini/`.
- Conventional Commit messages and PR titles (`feat:`, `fix:`, `docs:`, `chore:` …).
- Do not push, open a PR, merge or deploy unless explicitly asked.
- Tests: `make test` (API tests need Postgres from `make up`).
- Keep the CLI, the MCP tools and the API models in step: a field added to
  `server/src/ccmd_api/models.py` goes into `cli/core.go` and `cli/mcp.go`,
  and into `server/src/ccmd_api/remote_mcp.py` (the `/mcp` tools for cloud
  chats).

## Using CCMD while you work
If `ccmd` is connected (`ccmd doctor`), use it on this repo too:
- `pickup` when the user says to pick up a handoff; follow its decisions.
- `handoff` when asked to hand work to another agent: goal, done means,
  decisions and why, constraints, what was tried, artifacts, open questions.
- `remember` for durable decisions; `recall` before asking the user
  something another agent may already know.

"Continue this in <agent>" means `handoff` with that agent; CCMD opens it.
CLI equivalents: `ccmd pickup [id]`, `ccmd inbox`, `ccmd handoff --to codex --goal ...`,
`ccmd remember --kind decision "..."`, `ccmd recall <words>`, `ccmd usage`.

## Memory
Real memory lives outside the repo: in Postgres, mirrored to `~/.ccmd/memory`
(set `CCMD_MEMORY_DIR` to change it). It must never be committed.
`examples/memory/` only shows the format. Record design decisions in
`docs/design.md`.
