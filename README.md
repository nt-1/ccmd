# CENTRAL

A control plane for my AI agents (Claude Code, Codex CLI, Gemini CLI): shared
memory, handoffs and chains between agents, usage tracking against
subscription quotas, and, later, shared rules for agents from several people.

Status: **design phase**. Start with [docs/design.md](docs/design.md).

## Run the local stack

Needs Docker.

```sh
cp .env.example .env   # optional
docker compose up -d
docker compose exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --list
# should list: chains handoffs memory policy tasks usage
```

| Service | URL |
|---|---|
| Postgres + pgvector | `postgresql://central:central@localhost:5432/central` |
| Kafka | `localhost:9092` |
| OTel Collector | gRPC `localhost:4317`, HTTP `localhost:4318` |
| SilverBullet (memory UI) | http://localhost:3000 (login `central` / `central`) |

To send agent usage to the collector, see [docs/agent-telemetry.md](docs/agent-telemetry.md).

## Layout

- `docs/` — design and decisions
- `memory/` — shared memory (markdown, also the SilverBullet space)
- `ops/` — config for the local stack
