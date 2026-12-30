# Postgres + pgvector store

**Status: cut over (30 Dec 2026).** The backend reads `DATABASE_URL`:

- Set ⇒ Postgres 16 + pgvector (compose `db` service, internal
  network only, `docwise-pgdata` volume) is the durable store.
- Unset/empty ⇒ JSON file store at `DOCWISE_DATA`, exactly as before
  (local dev, tests, rollback). Nothing else changes behaviour.

Implementation: `src/docwise/pgstore.py`. The Service keeps its
in-memory structures; PgStore loads them at startup and writes them
back in one transaction on every save (serialised by a lock).
Vector cosine is computed in the database with pgvector's `<=>`
operator (exact scan, no ANN approximation in the ranking path);
the BM25 half of hybrid retrieval and the rerank stay in Python,
unchanged. Tests (`tests/test_postgres.py`, real pgvector) prove
DB scores match in-Python cosine and hybrid ranking matches the
JSON store chunk-for-chunk.

## Schema

Tenant-keyed tables (`dw_` prefix): `dw_users`, `dw_sessions`,
`dw_auth_tokens`, `dw_documents`, `dw_chunks` (embeddings in
`embedding vector(384)` for the default bge-small model, full vector
also in `vector_json` for exact restore; non-384 vectors store NULL
embedding and fall back to Python cosine until re-embedded),
`dw_shares`, `dw_views`, `dw_rooms`, `dw_audit`, `dw_api_keys`,
`dw_webhooks`, `dw_usage`, `dw_logs` (question/page-view/webhook/
decision logs), `dw_cost_ledger`, `dw_meta`. Chunks cascade-delete
with their document via a composite foreign key. HNSW index on the
embedding column exists for future ANN candidate generation; the
current ranking query does not use it, so recall is exact.

Tenant isolation remains structural in app code (every query and
in-memory structure is tenant-keyed; share tokens resolve tenant
server-side). Row-level security is not enabled yet — it is defence
in depth for a future per-row-write refactor, and needs an explicit
audited bypass for super_admin cross-tenant views before it can be
switched on safely.

Share tokens are stored as presented, as the JSON store held them;
the database is not publicly exposed. Hashing them must change
storage and lookup together — future hardening.

## Secrets route

`DATABASE_URL`, `POSTGRES_PASSWORD` and
`DOCWISE_SUPERADMIN_PASSWORD` live in a host env file
(`/home/opc/projects/docwise/.deploy/dokploy.env`, chmod 600)
generated/copied server-side and referenced by `docker-compose.yml`
via `env_file`. They are not in git and not in the Dokploy env tab.
Compose `environment:` entries override `env_file`, so variables
owned by the env file are deliberately not repeated there.

## Migration (done at cutover, reusable)

Two equivalent routes, both idempotent:

1. **Automatic:** first API start with `DATABASE_URL` set against an
   empty database imports the JSON store from the `docwise-data`
   volume and leaves the file untouched.
2. **Explicit:** `scripts/migrate_json_to_postgres.py` — writes a
   timestamped JSON backup first, migrates, verifies counts
   (users/documents/chunks/shares/rooms/views) and refuses to
   overwrite a non-empty database with different counts unless
   `--replace` is passed. Re-running with matching counts is a
   no-op success.

Existing documents with no owner keep their stored `owner_id`, so
admin/super visibility is unchanged.

## Rollback

Remove `DATABASE_URL` from the server env file and redeploy/restart
the api: it resumes from the JSON store. Anything written only to
Postgres after cutover is not in the JSON, so roll back early or
export first. The pre-cutover JSON file and the migration backup
copy are the rollback sources — keep both until the Postgres store
has soaked.

## Backups (next ops step)

Postgres on the same host is still a single point of failure.
Schedule `pg_dump` from the `db` container to a host directory
outside the volume, keep the JSON backup alongside, and test a
restore before calling backups done. Managed Postgres / PITR is
the production answer beyond that.

## Honest limits

- Full-state sync per save: transactional and correct at current
  scale, but multi-replica API scaling needs per-row writes.
- Embedding dimension is fixed at 384 in the column; changing
  `DOCWISE_EMBED_MODEL` to a different dimension needs a column
  rebuild + re-embed of all chunks, never mixed dimensions.
- `to_tsvector` FTS was not adopted; BM25 remains in Python so
  hybrid ranking is provably unchanged.
