# Postgres + pgvector migration (v4, optional)

**Status: planned, not cut over.** The live default is still the JSON
store (`DOCWISE_DATA=/data/docwise.json` on the `docwise-data` volume).
Nothing in this document changes live behaviour by itself:

- `DATABASE_URL` empty/unset ⇒ JSON store, exactly as today.
- The `db` service in `docker-compose.yml` sits behind the `postgres`
  profile, so plain `docker compose up` does not start it, and `api`
  does not depend on it.

Cut over only by following the steps below deliberately, with a backup,
in a maintenance window. Until the backend actually reads
`DATABASE_URL`, setting it does nothing — do not set it in production
env ahead of the code that consumes it.

## Why move

The JSON store rewrites the whole file on save and keeps every chunk
and embedding in process memory. That is fine at trial scale and wrong
for: concurrent writers, more than one API replica, large corpora,
per-row tenant enforcement (row-level security as a second wall behind
the app-level tenant checks), and vector search that does not scan
every chunk of a tenant in Python.

## Target schema

Embedding dimension is **384** to match the current default model
(`BAAI/bge-small-en-v1.5`). If `DOCWISE_EMBED_MODEL` changes dimension,
the `vector(n)` column and every stored embedding must be rebuilt —
plan a re-embed of all chunks, do not mix dimensions or models in one
column. Record the model name per chunk (`embed_model`) so a future
model swap is detectable instead of silently degrading retrieval.

```sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;  -- gen_random_uuid()

CREATE TABLE tenants (
    id          text PRIMARY KEY,
    name        text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE users (
    id            text PRIMARY KEY,
    tenant_id     text NOT NULL REFERENCES tenants(id),
    email         text NOT NULL,
    password_hash text NOT NULL,          -- PBKDF2, as today
    role          text NOT NULL CHECK (role IN
                    ('viewer','user','admin','super_admin')),
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, email)
);

CREATE TABLE sessions (
    token_hash text PRIMARY KEY,          -- hash only, never the token
    user_id    text NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL
);

CREATE TABLE documents (
    id          text NOT NULL,
    tenant_id   text NOT NULL REFERENCES tenants(id),
    owner_id    text REFERENCES users(id),
    title       text NOT NULL,
    source_type text NOT NULL DEFAULT 'text',  -- pdf|text|xlsx|image|ocr
    status      text NOT NULL DEFAULT 'ready'
                CHECK (status IN ('indexing','ready','failed')),
    error       text,
    page_count  int  NOT NULL DEFAULT 0,
    chunk_count int  NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);

CREATE TABLE chunks (
    chunk_id    text NOT NULL,            -- content-derived, as today
    tenant_id   text NOT NULL,
    doc_id      text NOT NULL,
    page        int  NOT NULL,            -- 1-based; sheet no. for xlsx
    section     text NOT NULL DEFAULT '',
    text        text NOT NULL,
    embedding   vector(384),
    embed_model text NOT NULL DEFAULT '',
    ocr         boolean NOT NULL DEFAULT false,
    PRIMARY KEY (tenant_id, chunk_id),
    FOREIGN KEY (tenant_id, doc_id)
        REFERENCES documents(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX chunks_tenant_doc_idx ON chunks (tenant_id, doc_id);
-- Approximate nearest-neighbour; tune lists/ef_search against evals.
CREATE INDEX chunks_embedding_idx ON chunks
    USING hnsw (embedding vector_cosine_ops);
-- Keyword half of hybrid retrieval (replaces in-Python BM25).
CREATE INDEX chunks_text_fts_idx ON chunks
    USING gin (to_tsvector('english', text));

CREATE TABLE data_rooms (
    id          text NOT NULL,
    tenant_id   text NOT NULL REFERENCES tenants(id),
    owner_id    text REFERENCES users(id),
    name        text NOT NULL,
    description text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);

CREATE TABLE room_documents (
    tenant_id text NOT NULL,
    room_id   text NOT NULL,
    doc_id    text NOT NULL,
    added_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, room_id, doc_id),
    FOREIGN KEY (tenant_id, room_id)
        REFERENCES data_rooms(tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, doc_id)
        REFERENCES documents(tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE shares (
    token_hash text PRIMARY KEY,          -- hash only, never the token
    tenant_id  text NOT NULL,
    doc_id     text,                      -- exactly one of doc_id/room_id
    room_id    text,
    revoked    boolean NOT NULL DEFAULT false,
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((doc_id IS NULL) <> (room_id IS NULL)),
    FOREIGN KEY (tenant_id, doc_id)
        REFERENCES documents(tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, room_id)
        REFERENCES data_rooms(tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE viewer_events (              -- analytics / intent signals
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id  text NOT NULL,
    doc_id     text,
    room_id    text,
    share_token_hash text,
    viewer     text NOT NULL DEFAULT '',
    event      text NOT NULL,             -- view|ask|download|forward|...
    seconds    double precision NOT NULL DEFAULT 0,
    meta       jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX viewer_events_doc_idx
    ON viewer_events (tenant_id, doc_id, created_at DESC);

CREATE TABLE api_keys (
    id          text PRIMARY KEY,
    tenant_id   text NOT NULL REFERENCES tenants(id),
    name        text NOT NULL DEFAULT '',
    key_hash    text NOT NULL UNIQUE,     -- hash only; shown once at create
    key_prefix  text NOT NULL DEFAULT '', -- for display/identification
    scopes      text[] NOT NULL DEFAULT '{}',
    last_used_at timestamptz,
    revoked     boolean NOT NULL DEFAULT false,
    expires_at  timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE webhooks (
    id          text PRIMARY KEY,
    tenant_id   text NOT NULL REFERENCES tenants(id),
    url         text NOT NULL,
    events      text[] NOT NULL DEFAULT '{}',
    secret_hash text NOT NULL,            -- HMAC signing secret, hashed
    active      boolean NOT NULL DEFAULT true,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE webhook_deliveries (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    webhook_id  text NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
    event       text NOT NULL,
    payload     jsonb NOT NULL,
    status      text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','delivered','failed')),
    attempts    int NOT NULL DEFAULT 0,
    last_error  text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    delivered_at timestamptz
);

CREATE TABLE usage_events (               -- metering / cost ledger
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id  text NOT NULL,
    api_key_id text REFERENCES api_keys(id),
    kind       text NOT NULL,             -- ingest|ask|ocr|embed|rerank|llm
    ref        text NOT NULL DEFAULT '',  -- doc_id / question ref
    n_tokens   int NOT NULL DEFAULT 0,
    model_tier text NOT NULL DEFAULT '',
    usd        double precision NOT NULL DEFAULT 0,
    latency_ms double precision NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX usage_events_tenant_idx
    ON usage_events (tenant_id, created_at DESC);

CREATE TABLE eval_runs (
    id          text PRIMARY KEY,
    tenant_id   text,                     -- null = built-in synthetic set
    dataset     text NOT NULL,
    metrics     jsonb NOT NULL DEFAULT '{}',
    created_at  timestamptz NOT NULL DEFAULT now()
);
```

### Row-level security (second wall, not the only wall)

App code keeps passing `tenant_id` explicitly on every query, exactly
as the in-memory store does today. RLS is defence in depth for the day
a query forgets:

```sql
-- Repeat per tenant-scoped table.
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON documents
    USING (tenant_id = current_setting('docwise.tenant_id', true));
-- The app sets this per transaction from the authenticated tenant:
--   SET LOCAL docwise.tenant_id = '<tenant>';
-- The migration/backfill role bypasses RLS; the app role must not.
```

Caveats: `super_admin` cross-tenant views need an explicit, audited
bypass path, not a quietly permissive policy. Share-token lookups
resolve tenant from the token row first, then set the tenant context —
never trust a tenant supplied by the viewer.

## Migration steps

1. **Back up first.** Copy `/data/docwise.json` out of the volume and
   keep it untouched until the cutover is verified and soaked:
   `docker compose cp api:/data/docwise.json ./docwise-backup-$(date +%F).json`
2. **Start Postgres (opt-in profile), set a real password** in the
   server `.env` / Dokploy env only — never in the repo:
   `POSTGRES_PASSWORD=... docker compose --profile postgres up -d db`
   Wait for the healthcheck (`pg_isready`) to pass.
3. **Apply the schema** above with `psql` against the `db` service
   (from inside the compose network; the port is not published).
4. **Backfill from JSON.** One-off script (to be written with the
   backend change, not part of this docs update): read the JSON store,
   insert tenants → users → sessions → documents → chunks (with stored
   embeddings and `embed_model`) → shares → viewer events → cost
   ledger into `usage_events`. Idempotent upserts on the primary keys
   above so it can be re-run safely. Hash share tokens on the way in;
   existing share links keep working only if the lookup hashes the
   presented token the same way — verify this before cutover, or
   accept that old links break and say so.
5. **Verify counts and spot-check.** Row counts per table vs the JSON
   (documents, chunks per document, users, shares, events); run the
   eval set and the tenant-isolation tests against Postgres; ask a
   known question per tenant and check the citation page matches the
   JSON-backed answer.
6. **Cut over.** Set `DATABASE_URL=postgresql://docwise:<password>@db:5432/docwise`
   in the server env and restart `api` only. Keep the JSON volume
   mounted and untouched.
7. **Soak, then clean up.** Watch errors/latency; only after a soak
   period remove the JSON file from the volume (keep the offline
   backup). Add `db` to backups (`pg_dump` on a schedule, restore
   tested) before calling the migration done.

## Rollback

Unset `DATABASE_URL` and restart `api` — it falls back to the JSON
store. Anything written only to Postgres after cutover is lost in a
rollback, so roll back early or export the delta first. This is why
step 1 keeps the pre-cutover JSON untouched.

## Honest limits of this plan

- No backend code reads `DATABASE_URL` yet; this is the schema and the
  runbook, not a finished migration. The backfill script, RLS wiring
  and pgvector retrieval are backend work still to do and test.
- HNSW is approximate: recall must be re-checked against the eval set
  after cutover, not assumed equal to today's exact in-Python cosine.
- `to_tsvector` FTS is not identical to the current BM25; hybrid
  weighting needs re-tuning against evals.
- One Postgres container on the same host is still a single point of
  failure; managed Postgres / PITR backups are the production answer.
