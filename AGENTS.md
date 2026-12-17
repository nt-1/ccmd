# AGENTS.md

Instructions for any agent (Claude Code, Codex, Gemini, …) working in this repo.

## Project
CENTRAL is a control plane for AI agents. Read `docs/design.md` before
changing anything; it holds the principles and decisions. The project is in
**design phase**: do not add application code unless asked.

## Conventions (same as ming-app)
- Python with `uv`, FastAPI, when code starts.
- Never work directly on `main`. Prefix branches with your agent name:
  `claude/`, `codex/`, `gemini/`.
- Conventional Commit messages and PR titles (`feat:`, `fix:`, `docs:`, `chore:` …).
- Do not push, open a PR, merge or deploy unless explicitly asked.

## Memory
`memory/` is shared memory, also the SilverBullet space. Keep pages as plain
markdown with frontmatter. Record decisions in `docs/design.md`.
