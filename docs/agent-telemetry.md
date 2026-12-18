# Sending agent usage to CCMD

`ccmd connect` sets this up for Claude Code and Codex. This page is what it
does, for doing it by hand or checking it.

The OTel Collector (`localhost:4317` gRPC, `localhost:4318` HTTP) forwards
log events to the CCMD API, which keeps one row per model request for
`ccmd usage`. v1 counts these events:

| Agent | Event | Token attributes |
|---|---|---|
| Claude Code | `claude_code.api_request` | `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_creation_tokens`, `cost_usd` |
| Codex CLI | `codex.sse_event` (on `response.completed`) | `input_token_count`, `output_token_count`, `cached_token_count`, `reasoning_token_count` |
| Gemini CLI | `gemini_cli.api_response` | `input_token_count`, `output_token_count`, `cached_content_token_count`, `thoughts_token_count` |

Names come from each tool's docs as of Dec 2026 and change between releases.
If `ccmd usage` stays empty, check the collector's log
(`docker compose logs otel-collector`) for the event names your version sends.

## Claude Code
In `~/.claude/settings.json` under `env` (what `ccmd connect` writes), or
your shell profile:
```sh
export CLAUDE_CODE_ENABLE_TELEMETRY=1
export OTEL_LOGS_EXPORTER=otlp
export OTEL_EXPORTER_OTLP_PROTOCOL=grpc
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317
```
Docs: https://code.claude.com/docs/en/monitoring-usage

## Codex CLI
In `~/.codex/config.toml`:
```toml
[otel]
log_user_prompt = false

[otel.exporter.otlp-http]
endpoint = "http://localhost:4318/v1/logs"
protocol = "binary"
```

## Gemini CLI (not wired by `ccmd connect` yet)
In `~/.gemini/settings.json`, a `telemetry` block with `enabled: true` and
`otlpEndpoint: "http://localhost:4317"`. Unverified; check Gemini CLI's docs.
