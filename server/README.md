# CCMD API

Python FastAPI service, the single source of truth for handoffs, shared memory
and usage. See the repository README for how to run it.

```sh
uv sync
uv run ccmd-api                       # http://127.0.0.1:8787, docs at /docs
uv run pytest                         # needs Postgres; see CCMD_TEST_DATABASE_URL
```
