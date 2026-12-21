-- CCMD v1 schema. Idempotent: applied on every API start.

CREATE TABLE IF NOT EXISTS handoffs (
    id            text PRIMARY KEY,
    project       text,
    from_agent    text NOT NULL,
    from_person   text,
    from_session  text,
    to_agent      text NOT NULL DEFAULT 'any',
    to_person     text,
    goal          text NOT NULL,
    done_means    text NOT NULL DEFAULT '',
    context       jsonb NOT NULL DEFAULT '{}'::jsonb,
    artifacts     jsonb NOT NULL DEFAULT '[]'::jsonb,
    open_questions jsonb NOT NULL DEFAULT '[]'::jsonb,
    checkpoint    text NOT NULL DEFAULT 'auto',
    status        text NOT NULL DEFAULT 'open',
    approved_by   text,
    picked_up_by  text,
    picked_up_session text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    approved_at   timestamptz,
    picked_up_at  timestamptz
);
CREATE INDEX IF NOT EXISTS handoffs_open_idx ON handoffs (status, project, created_at DESC);

-- Secret links to one handoff (/h/<token>), for chats that cannot connect
-- to CCMD (Gemini web in the UK). Opening one picks the handoff up.
CREATE TABLE IF NOT EXISTS handoff_links (
    token_hash  text PRIMARY KEY,           -- SHA-256 of the token, never in clear
    handoff_id  text NOT NULL REFERENCES handoffs(id),
    agent       text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,
    revoked_at  timestamptz,
    opened_at   timestamptz,
    opens       int NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS handoff_links_handoff_idx ON handoff_links (handoff_id);

CREATE TABLE IF NOT EXISTS memory_items (
    id           text PRIMARY KEY,
    scope_type   text NOT NULL,           -- person | project | shared
    scope_name   text NOT NULL DEFAULT '',
    kind         text NOT NULL,           -- fact | decision | preference | note
    text         text NOT NULL,
    refs         jsonb NOT NULL DEFAULT '[]'::jsonb,
    author_agent text,
    author_person text,
    replaces     text REFERENCES memory_items(id),
    replaced_by  text REFERENCES memory_items(id),
    created_at   timestamptz NOT NULL DEFAULT now(),
    tsv          tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED
);
CREATE INDEX IF NOT EXISTS memory_tsv_idx ON memory_items USING gin (tsv);
CREATE INDEX IF NOT EXISTS memory_scope_idx ON memory_items (scope_type, scope_name, created_at DESC);

CREATE TABLE IF NOT EXISTS usage_events (
    id            bigserial PRIMARY KEY,
    agent         text NOT NULL,
    session_id    text,
    model         text,
    input_tokens  bigint NOT NULL DEFAULT 0,
    output_tokens bigint NOT NULL DEFAULT 0,
    cache_read_tokens  bigint NOT NULL DEFAULT 0,
    cache_write_tokens bigint NOT NULL DEFAULT 0,
    reasoning_tokens   bigint NOT NULL DEFAULT 0,
    cost_usd      double precision,
    observed_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS usage_time_idx ON usage_events (observed_at DESC);

-- Transactional outbox: rows are written in the same transaction as the
-- change, and a relay publishes them to Kafka later. Kafka can be down
-- without blocking any agent.
CREATE TABLE IF NOT EXISTS outbox (
    id           bigserial PRIMARY KEY,
    topic        text NOT NULL,
    key          text,
    payload      jsonb NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz
);
CREATE INDEX IF NOT EXISTS outbox_pending_idx ON outbox (id) WHERE published_at IS NULL;

-- OAuth for remote MCP clients (claude.ai, ChatGPT...). CCMD is its own
-- authorization server; Google only confirms who signs in. Codes and tokens
-- are stored as SHA-256 hashes, never in clear.
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id     text PRIMARY KEY,          -- ours (DCR) or an https URL (CIMD)
    client_name   text NOT NULL DEFAULT '',
    redirect_uris jsonb NOT NULL,
    kind          text NOT NULL,             -- dcr | cimd
    created_at    timestamptz NOT NULL DEFAULT now(),
    fetched_at    timestamptz NOT NULL DEFAULT now()
);

-- A sign-in in progress, between the consent page and Google's callback.
CREATE TABLE IF NOT EXISTS oauth_pending (
    id             text PRIMARY KEY,
    client_id      text NOT NULL,
    redirect_uri   text NOT NULL,
    code_challenge text NOT NULL,
    client_state   text,
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS oauth_codes (
    code_hash      text PRIMARY KEY,
    client_id      text NOT NULL,
    redirect_uri   text NOT NULL,
    code_challenge text NOT NULL,
    email          text NOT NULL,
    expires_at     timestamptz NOT NULL,
    used_at        timestamptz
);

CREATE TABLE IF NOT EXISTS oauth_tokens (
    token_hash text PRIMARY KEY,
    kind       text NOT NULL,                -- access | refresh
    grant_id   text NOT NULL,                -- one sign-in; refresh rotation keeps it
    client_id  text NOT NULL,
    agent      text NOT NULL,
    email      text NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS oauth_tokens_grant_idx ON oauth_tokens (grant_id);
