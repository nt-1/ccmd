# Common tasks. Run `make help`.
BIN ?= $(shell go env GOPATH 2>/dev/null)/bin

.PHONY: help up down install test test-api test-cli api

help:
	@echo "make up        start the local stack (API, Postgres, Kafka, collector, SilverBullet)"
	@echo "make install   build the ccmd CLI into $(BIN)"
	@echo "make test      run API and CLI tests (API tests need Postgres: make up)"
	@echo "make api       run the API from source on :8787 (stop the compose api first)"

up:
	docker compose up -d --build

down:
	docker compose down

install:
	cd cli && go build -o $(BIN)/ccmd .
	@echo "installed $(BIN)/ccmd"

test: test-api test-cli

test-api:
	cd server && uv run pytest -q

test-cli:
	cd cli && go test ./...

api:
	cd server && uv run ccmd-api
