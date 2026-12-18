# Common tasks. Run `make help`.
# Settings in .env (ports, passwords) apply to every target here.
-include .env
export

BIN ?= $(shell go env GOPATH 2>/dev/null)/bin
CCMD_API_PORT ?= 8787

.PHONY: help up down install setup test test-api test-cli api

help:
	@echo "make up        start the local stack (API, Postgres, Kafka, collector, SilverBullet)"
	@echo "make install   build the ccmd CLI into $(BIN)"
	@echo "make setup     point ccmd and your agents at this stack's ports (ccmd use local + ccmd connect)"
	@echo "make test      run API and CLI tests (API tests need Postgres: make up)"
	@echo "make api       run the API from source on :$(CCMD_API_PORT) (stop the compose api first)"

up:
	docker compose up -d --build

down:
	docker compose down

install:
	cd cli && go build -o $(BIN)/ccmd .
	@echo "installed $(BIN)/ccmd"

setup:
	$(BIN)/ccmd use local
	$(BIN)/ccmd connect

test: test-api test-cli

test-api:
	cd server && uv run pytest -q

test-cli:
	cd cli && go test ./...

api:
	cd server && uv run ccmd-api
