# CCMD memory

Shared memory for all agents and people using CCMD. Plain markdown, kept in
git, browsable in SilverBullet at http://localhost:3000.

Postgres is the source of truth; this folder is a mirror the CCMD API
writes. Agents write through CCMD's tools, not directly. In v1 edits made
here are not read back yet.

Layout written by the API:
- `people/<person>/memory/` — one page per item: preferences, working style
- `projects/<project>/memory/` — one page per item: facts, decisions, notes
- `shared/memory/` — items for everyone
- `handoffs/` — handoff contracts, one page each, with their status
- `agents/` — later: what each agent is good and bad at, from evals
