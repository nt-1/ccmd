# Sending agent usage to CENTRAL

**Unverified starting points.** Settings names change between CLI releases;
check each tool's current docs before relying on these.

## Claude Code
Environment variables (shell profile, or `env` in `~/.claude/settings.json`):
```sh
export CLAUDE_CODE_ENABLE_TELEMETRY=1
export OTEL_METRICS_EXPORTER=otlp
export OTEL_LOGS_EXPORTER=otlp
export OTEL_EXPORTER_OTLP_PROTOCOL=grpc
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317
```
Docs: https://code.claude.com/docs/en/monitoring-usage

## Codex CLI
In `~/.codex/config.toml`, an `[otel]` section with an OTLP exporter pointing
at `http://localhost:4318`.

## Gemini CLI
In `~/.gemini/settings.json`, a `telemetry` block with `enabled: true` and
`otlpEndpoint: http://localhost:4317`.
