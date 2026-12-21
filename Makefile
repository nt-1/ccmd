# Common tasks. Run `make help`.
# Settings in .env (ports, passwords) apply to every target here.
-include .env
export

BIN ?= $(shell go env GOPATH 2>/dev/null)/bin
CCMD_API_PORT ?= 8787
CCMD_PUBLIC_API_PORT ?= 8788

.PHONY: help up down install setup test test-api test-cli api public public-down tunnel tunnel-off

help:
	@echo "make up        start the local stack (API, Postgres, Kafka, collector, SilverBullet)"
	@echo "make install   build the ccmd CLI into $(BIN)"
	@echo "make setup     point ccmd at this stack and connect the agents it finds (ccmd use local + ccmd setup)"
	@echo "make test      run API and CLI tests (API tests need Postgres: make up)"
	@echo "make api       run the API from source on :$(CCMD_API_PORT) (stop the compose api first)"
	@echo "make public    start the public API for cloud chats on :$(CCMD_PUBLIC_API_PORT) (docs/remote.md)"
	@echo "make tunnel    expose it with Tailscale Funnel; make tunnel-off stops it"

up:
	@mkdir -p $(HOME)/.config/gcloud  # mounted for the Gemini Notebook; must be yours, not Docker's
	docker compose up -d --build

down:
	docker compose down

install:
	cd cli && go build -o $(BIN)/ccmd .
	@echo "installed $(BIN)/ccmd"

setup:
	$(BIN)/ccmd use local
	$(BIN)/ccmd setup

test: test-api test-cli

test-api:
	cd server && uv run pytest -q

test-cli:
	cd cli && go test ./...

api:
	cd server && uv run ccmd-api

public:
	@mkdir -p $(HOME)/.config/gcloud
	docker compose --profile public up -d --build api-public
	@echo "public API on 127.0.0.1:$(CCMD_PUBLIC_API_PORT); next: make tunnel"

public-down:
	docker compose --profile public stop api-public

tunnel:
	tailscale funnel --bg --https=443 127.0.0.1:$(CCMD_PUBLIC_API_PORT)
	@tailscale funnel status
	@echo "connector URL: $(CCMD_PUBLIC_URL)/mcp"

tunnel-off:
	tailscale funnel --https=443 127.0.0.1:$(CCMD_PUBLIC_API_PORT) off
