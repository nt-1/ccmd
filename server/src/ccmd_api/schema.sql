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
