# CCMD (Central Command)

A control plane for my AI agents (Claude Code, Codex CLI, Gemini CLI): shared
memory, handoffs and chains between agents, usage tracking against
subscription quotas, and, later, shared rules for agents from several people.

Status: **design phase**. Start with [docs/design.md](docs/design.md).

## Run the local stack

Needs Docker. The passwords below are local development defaults only.

```sh
cp .env.example .env   # optional
docker compose up -d
docker compose exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --list
# should list: chains handoffs memory policy tasks usage
```

| Service | URL |
|---|---|
| Postgres + pgvector | `postgresql://ccmd:ccmd@localhost:5432/ccmd` |
| Kafka | `localhost:9092` |
| OTel Collector | gRPC `localhost:4317`, HTTP `localhost:4318` |
| SilverBullet (memory UI) | http://localhost:3000 (login `ccmd` / `ccmd`) |

To send agent usage to the collector, see [docs/agent-telemetry.md](docs/agent-telemetry.md).

## Layout

- `docs/` — design and decisions
- `examples/memory/` — example memory pages (your real memory lives in `~/.ccmd/memory`, outside the repo)
- `ops/` — config for the local stack

## License

Apache 2.0. See [LICENSE](LICENSE).
