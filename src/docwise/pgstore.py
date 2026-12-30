"""Postgres + pgvector persistence for Docwise.

When DATABASE_URL is set, Postgres is the durable store; when it is
unset the JSON file store behaves exactly as before (local dev, tests,
rollback). The Service keeps its in-memory structures either way —
this module loads them from Postgres at startup and writes them back
transactionally on every save, so no service behaviour changes with
the backend. What Postgres buys over the JSON file: transactional
writes (no torn whole-file rewrites), per-tenant rows with foreign
keys, pg_dump backups, and vector search executed in the database
(exact cosine via the pgvector `<=>` operator; the hybrid BM25 half
and rerank stay in Python, unchanged).

Embeddings live in a `vector(384)` column matching the default
BAAI/bge-small-en-v1.5 model. Chunks embedded by a different backend
(e.g. 256-dim hashing fallback) store NULL there plus their full
vector in `vector_json` for exact restore, and search falls back to
in-Python cosine for those chunks — ranking is never silently wrong,
just not DB-accelerated for stale-dimension rows. Re-embedding on
load (Service._reembed_stale) normally heals them to 384 first.

Share tokens are stored as presented, exactly as the JSON store held
them; the database is internal-network only (compose `expose`, no
published port). Hashing them is a future hardening step that must
change lookup and storage together.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from collections import Counter

VECTOR_DIM = 384

SCHEMA = [
    "CREATE EXTENSION IF NOT EXISTS vector",
    """CREATE TABLE IF NOT EXISTS dw_meta (
           key text PRIMARY KEY, value text NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS dw_users (
           id text PRIMARY KEY, email text NOT NULL, tenant text NOT NULL,
           role text NOT NULL, name text NOT NULL DEFAULT '',
           email_verified boolean NOT NULL DEFAULT true,
           password_hash text NOT NULL, data jsonb NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS dw_sessions (
           token_hash text PRIMARY KEY, user_id text NOT NULL,
           expires double precision NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS dw_auth_tokens (
           token_hash text PRIMARY KEY, user_id text NOT NULL,
           purpose text NOT NULL, expires double precision NOT NULL,
           created_at double precision NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS dw_documents (
           tenant_id text NOT NULL, doc_id text NOT NULL,
           owner_id text NOT NULL DEFAULT '', title text NOT NULL,
           status text NOT NULL DEFAULT 'ready',
           room_id text NOT NULL DEFAULT '', data jsonb NOT NULL,
           PRIMARY KEY (tenant_id, doc_id))""",
    f"""CREATE TABLE IF NOT EXISTS dw_chunks (
           tenant_id text NOT NULL, chunk_id text NOT NULL,
           doc_id text NOT NULL, page int NOT NULL,
           section text NOT NULL DEFAULT '', text text NOT NULL,
           embedding vector({VECTOR_DIM}), vector_json jsonb NOT NULL,
           quarantined int NOT NULL DEFAULT 0,
           PRIMARY KEY (tenant_id, chunk_id),
           FOREIGN KEY (tenant_id, doc_id)
               REFERENCES dw_documents (tenant_id, doc_id)
               ON DELETE CASCADE)""",
    "CREATE INDEX IF NOT EXISTS dw_chunks_tenant_doc_idx "
    "ON dw_chunks (tenant_id, doc_id)",
    "CREATE INDEX IF NOT EXISTS dw_chunks_embedding_idx "
    "ON dw_chunks USING hnsw (embedding vector_cosine_ops)",
    """CREATE TABLE IF NOT EXISTS dw_shares (
           token text PRIMARY KEY, tenant_id text NOT NULL,
           doc_id text NOT NULL, revoked boolean NOT NULL DEFAULT false,
           data jsonb NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS dw_views (
           id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
           tenant_id text NOT NULL, doc_id text NOT NULL,
           viewer text NOT NULL DEFAULT '',
           seconds double precision NOT NULL DEFAULT 0,
           forwarded boolean NOT NULL DEFAULT false,
           ts double precision NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS dw_rooms (
           id text PRIMARY KEY, tenant text NOT NULL,
           owner_id text NOT NULL DEFAULT '', name text NOT NULL,
           data jsonb NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS dw_audit (
           id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
           tenant text NOT NULL, actor text NOT NULL DEFAULT '',
           action text NOT NULL, ref text NOT NULL DEFAULT '',
           ts double precision NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS dw_api_keys (
           key_hash text PRIMARY KEY, id text NOT NULL,
           user_id text NOT NULL, tenant text NOT NULL,
           revoked boolean NOT NULL DEFAULT false, data jsonb NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS dw_webhooks (
           id text PRIMARY KEY, tenant text NOT NULL, url text NOT NULL,
           data jsonb NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS dw_usage (
           key text PRIMARY KEY, count int NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS dw_logs (
           id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
           kind text NOT NULL, tenant text NOT NULL DEFAULT '',
           ts double precision NOT NULL DEFAULT 0, data jsonb NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS dw_logs_kind_idx ON dw_logs (kind, id)",
    """CREATE TABLE IF NOT EXISTS dw_cost_ledger (
           id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
           kind text NOT NULL, tenant_id text NOT NULL,
           ref text NOT NULL DEFAULT '', tokens int NOT NULL DEFAULT 0,
           model text NOT NULL DEFAULT '',
           cost_usd double precision NOT NULL DEFAULT 0,
           latency_ms double precision NOT NULL DEFAULT 0)""",
]

_TABLES = ["dw_chunks", "dw_documents", "dw_users", "dw_sessions",
           "dw_auth_tokens", "dw_shares", "dw_views", "dw_rooms",
           "dw_audit", "dw_api_keys", "dw_webhooks", "dw_usage",
           "dw_logs", "dw_cost_ledger"]


def _vec_literal(vec):
    return "[" + ",".join(repr(float(v)) for v in vec) + "]"


class PgStore:
    """Load/save the whole Service state to Postgres, transactionally.

    Full-state sync per save matches the JSON store's semantics and is
    correct at Docwise's current scale; the schema (tenant-keyed rows,
    FK cascade, pgvector column) is the part that must not change
    when per-row writes replace the sync later.
    """

    def __init__(self, database_url: str):
        self.database_url = database_url

    def _connect(self):
        import psycopg  # lazy: JSON mode needs no driver installed
        return psycopg.connect(self.database_url, connect_timeout=10)

    def ensure_schema(self):
        with self._connect() as conn:
            for stmt in SCHEMA:
                conn.execute(stmt)
            conn.execute(
                "INSERT INTO dw_meta (key, value) VALUES ('schema', '1') "
                "ON CONFLICT (key) DO NOTHING")

    def counts(self) -> dict:
        with self._connect() as conn:
            def n(table):
                return conn.execute(
                    f"SELECT count(*) FROM {table}").fetchone()[0]
            return {"users": n("dw_users"),
                    "documents": n("dw_documents"),
                    "chunks": n("dw_chunks"),
                    "shares": n("dw_shares"),
                    "rooms": n("dw_rooms"),
                    "views": n("dw_views")}

    def is_empty(self) -> bool:
        c = self.counts()
        return c["users"] == 0 and c["documents"] == 0

    # ------------------------------------------------------------ save
    def save(self, svc):
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("TRUNCATE " + ", ".join(_TABLES)
                            + " RESTART IDENTITY CASCADE")
                for u in svc.users.values():
                    cur.execute(
                        "INSERT INTO dw_users (id, email, tenant, role, "
                        "name, email_verified, password_hash, data) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
                        (u["id"], u["email"], u.get("tenant", "demo"),
                         u["role"], u.get("name", ""),
                         bool(u.get("email_verified", True)),
                         u["password_hash"], json.dumps(u)))
                for h, s in svc.sessions.items():
                    cur.execute(
                        "INSERT INTO dw_sessions VALUES (%s,%s,%s)",
                        (h, s["user_id"], s["expires"]))
                for h, t in svc.auth_tokens.items():
                    cur.execute(
                        "INSERT INTO dw_auth_tokens VALUES (%s,%s,%s,%s,%s)",
                        (h, t["user_id"], t["purpose"], t["expires"],
                         t.get("created_at", 0)))
                for tenant, docs in svc.store.docs.items():
                    for d in docs.values():
                        cur.execute(
                            "INSERT INTO dw_documents (tenant_id, doc_id,"
                            " owner_id, title, status, room_id, data) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb)",
                            (tenant, d.doc_id, d.owner_id or "", d.title,
                             getattr(d, "status", "ready"),
                             getattr(d, "room_id", ""),
                             json.dumps(vars(d))))
                for tenant, chunks in svc.store.chunks.items():
                    for c in chunks:
                        emb = (_vec_literal(c.vector)
                               if len(c.vector) == VECTOR_DIM else None)
                        cur.execute(
                            "INSERT INTO dw_chunks (tenant_id, chunk_id,"
                            " doc_id, page, section, text, embedding,"
                            " vector_json, quarantined) VALUES "
                            "(%s,%s,%s,%s,%s,%s,%s::vector,%s::jsonb,%s)",
                            (tenant, c.chunk_id, c.doc_id, c.page,
                             c.section, c.text, emb,
                             json.dumps(c.vector),
                             getattr(c, "quarantined", 0)))
                for token, sh in svc.store.shares.items():
                    cur.execute(
                        "INSERT INTO dw_shares VALUES (%s,%s,%s,%s,%s::jsonb)",
                        (token, sh["tenant_id"], sh["doc_id"],
                         bool(sh.get("revoked")), json.dumps(sh)))
                for v in svc.store.views:
                    cur.execute(
                        "INSERT INTO dw_views (tenant_id, doc_id, viewer,"
                        " seconds, forwarded, ts) VALUES (%s,%s,%s,%s,%s,%s)",
                        (v["tenant_id"], v["doc_id"], v.get("viewer", ""),
                         v.get("seconds", 0), bool(v.get("forwarded")),
                         v.get("ts", 0)))
                for r in svc.rooms.values():
                    cur.execute(
                        "INSERT INTO dw_rooms VALUES (%s,%s,%s,%s,%s::jsonb)",
                        (r["id"], r["tenant"], r.get("owner_id", ""),
                         r["name"], json.dumps(r)))
                for a in svc.audit[-1000:]:
                    cur.execute(
                        "INSERT INTO dw_audit (tenant, actor, action, ref,"
                        " ts) VALUES (%s,%s,%s,%s,%s)",
                        (a["tenant"], a.get("actor", ""), a["action"],
                         a.get("ref", ""), a.get("ts", 0)))
                for h, rec in svc.api_keys.items():
                    cur.execute(
                        "INSERT INTO dw_api_keys VALUES "
                        "(%s,%s,%s,%s,%s,%s::jsonb)",
                        (h, rec["id"], rec["user_id"], rec["tenant"],
                         bool(rec.get("revoked")), json.dumps(rec)))
                for wh in svc.webhooks.values():
                    cur.execute(
                        "INSERT INTO dw_webhooks VALUES (%s,%s,%s,%s::jsonb)",
                        (wh["id"], wh["tenant"], wh["url"],
                         json.dumps(wh)))
                for key, count in svc.usage.items():
                    cur.execute("INSERT INTO dw_usage VALUES (%s,%s)",
                                (key, count))
                for kind, rows in (("question", svc.question_log[-1000:]),
                                   ("page_view", svc.page_views[-2000:]),
                                   ("webhook", svc.webhook_log[-200:]),
                                   ("decision", svc.decision_log[-1000:])):
                    for row in rows:
                        cur.execute(
                            "INSERT INTO dw_logs (kind, tenant, ts, data) "
                            "VALUES (%s,%s,%s,%s::jsonb)",
                            (kind, row.get("tenant", ""),
                             row.get("ts", 0), json.dumps(row)))
                for row in svc.store.costs.rows:
                    cur.execute(
                        "INSERT INTO dw_cost_ledger (kind, tenant_id, ref,"
                        " tokens, model, cost_usd, latency_ms) VALUES "
                        "(%s,%s,%s,%s,%s,%s,%s)",
                        (row["kind"], row["tenant_id"], row.get("ref", ""),
                         row.get("tokens", 0), row.get("model", ""),
                         row.get("cost_usd", 0), row.get("latency_ms", 0)))

    # ------------------------------------------------------------ load
    def load(self, svc) -> bool:
        """Populate svc from Postgres. Returns False if the DB holds
        no users/documents yet (fresh cutover: caller may import the
        JSON store instead)."""
        from . import security
        from .core import Chunk, Document, tokens
        with self._connect() as conn:
            users = conn.execute(
                "SELECT data FROM dw_users").fetchall()
            docs = conn.execute(
                "SELECT tenant_id, data FROM dw_documents").fetchall()
            if not users and not docs:
                return False
            svc.users = {u["id"]: u for (u,) in users}
            svc.sessions = {
                h: {"user_id": uid, "expires": exp}
                for h, uid, exp in conn.execute(
                    "SELECT token_hash, user_id, expires "
                    "FROM dw_sessions")}
            svc.auth_tokens = {
                h: {"user_id": uid, "purpose": p, "expires": exp,
                    "created_at": created}
                for h, uid, p, exp, created in conn.execute(
                    "SELECT token_hash, user_id, purpose, expires, "
                    "created_at FROM dw_auth_tokens")}
            for tenant, d in docs:
                fields = {k: v for k, v in d.items()
                          if k in Document.__dataclass_fields__}
                svc.store.docs[tenant][d["doc_id"]] = Document(**fields)
            for (tenant, cid, doc_id, page, section, text, vector,
                 quarantined) in conn.execute(
                    "SELECT tenant_id, chunk_id, doc_id, page, section,"
                    " text, vector_json, quarantined FROM dw_chunks"):
                # Same defence-in-depth re-screen as the JSON loader.
                clean, removed = security.quarantine_text(text)
                chunk = Chunk(cid, tenant, doc_id, page, section, clean,
                              vector, quarantined=quarantined + removed)
                chunk.term_freq = Counter(tokens(clean))
                svc.store.chunks[tenant].append(chunk)
                if removed:
                    doc = svc.store.docs.get(tenant, {}).get(doc_id)
                    if doc is not None:
                        doc.quarantined_sentences = \
                            getattr(doc, "quarantined_sentences", 0) + removed
            svc.store.shares = {
                token: data for token, data in conn.execute(
                    "SELECT token, data FROM dw_shares")}
            svc.store.views = [
                {"tenant_id": t, "doc_id": d, "viewer": v,
                 "seconds": s, "forwarded": f, "ts": ts}
                for t, d, v, s, f, ts in conn.execute(
                    "SELECT tenant_id, doc_id, viewer, seconds,"
                    " forwarded, ts FROM dw_views ORDER BY id")]
            svc.rooms = {r["id"]: r for (r,) in conn.execute(
                "SELECT data FROM dw_rooms")}
            svc.audit = [
                {"ts": ts, "tenant": t, "actor": a, "action": act,
                 "ref": ref}
                for t, a, act, ref, ts in conn.execute(
                    "SELECT tenant, actor, action, ref, ts "
                    "FROM dw_audit ORDER BY id")]
            svc.api_keys = {h: data for h, data in conn.execute(
                "SELECT key_hash, data FROM dw_api_keys")}
            svc.webhooks = {w["id"]: w for (w,) in conn.execute(
                "SELECT data FROM dw_webhooks")}
            svc.usage = dict(conn.execute(
                "SELECT key, count FROM dw_usage").fetchall())
            logs = {}
            for kind, data in conn.execute(
                    "SELECT kind, data FROM dw_logs ORDER BY id"):
                logs.setdefault(kind, []).append(data)
            svc.question_log = logs.get("question", [])
            svc.page_views = logs.get("page_view", [])
            svc.webhook_log = logs.get("webhook", [])
            svc.decision_log = logs.get("decision", [])
            svc.store.costs.rows = [
                {"kind": k, "tenant_id": t, "ref": ref, "tokens": tok,
                 "model": m, "cost_usd": c, "latency_ms": lat}
                for k, t, ref, tok, m, c, lat in conn.execute(
                    "SELECT kind, tenant_id, ref, tokens, model,"
                    " cost_usd, latency_ms FROM dw_cost_ledger ORDER BY id")]
        return True

    # ------------------------------------------------------ vector search
    def vector_scores(self, tenant_id, qvec, doc_id=None,
                      allowed_doc_ids=None) -> dict:
        """Exact cosine per chunk, computed by pgvector in the DB.
        No ORDER BY/LIMIT, so the planner does an exact scan (the HNSW
        index is there for future ANN candidate generation); scores
        therefore match in-Python cosine to float precision."""
        if len(qvec) != VECTOR_DIM:
            return {}
        sql = ("SELECT chunk_id, 1 - (embedding <=> %s::vector) "
               "FROM dw_chunks WHERE tenant_id = %s "
               "AND embedding IS NOT NULL")
        params = [_vec_literal(qvec), tenant_id]
        if doc_id is not None:
            sql += " AND doc_id = %s"
            params.append(doc_id)
        if allowed_doc_ids is not None:
            sql += " AND doc_id = ANY(%s)"
            params.append(list(allowed_doc_ids))
        with self._connect() as conn:
            return {cid: float(score)
                    for cid, score in conn.execute(sql, params)}


def json_counts(json_path: str) -> dict:
    with open(json_path) as f:
        data = json.load(f)
    return {
        "users": len(data.get("users", {})),
        "documents": sum(len(d) for d in data.get("docs", {}).values()),
        "chunks": sum(len(c) for c in data.get("chunks", {}).values()),
        "shares": len(data.get("shares", {})),
        "rooms": len(data.get("rooms", {})),
        "views": len(data.get("views", [])),
    }


def migrate_json_to_postgres(json_path: str, database_url: str,
                             backup_dir: str = None,
                             replace: bool = False) -> dict:
    """Idempotent JSON -> Postgres migration with backup + count check.

    Re-running when Postgres already holds the same counts is a no-op
    success. Refuses to overwrite a non-empty database whose counts
    differ unless replace=True. The JSON file itself is never modified;
    a timestamped copy is kept as the pre-migration backup.
    """
    from .service import Service
    if not os.path.exists(json_path):
        raise FileNotFoundError(json_path)
    before = json_counts(json_path)
    pg = PgStore(database_url)
    pg.ensure_schema()
    existing = pg.counts()
    if not pg.is_empty() and not replace:
        if existing == before:
            return {"status": "already_migrated", "before": before,
                    "after": existing, "backup": None}
        raise RuntimeError(
            f"Postgres already holds data with different counts "
            f"{existing} vs JSON {before}; pass replace=True to "
            f"overwrite deliberately")
    backup_dir = backup_dir or os.path.dirname(
        os.path.abspath(json_path))
    os.makedirs(backup_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = os.path.join(backup_dir,
                          f"docwise-json-backup-{stamp}.json")
    shutil.copy2(json_path, backup)
    # Load through the normal JSON path (quarantine re-screen and
    # stale-embedding heal included), then write to Postgres. The
    # superadmin seed may add one user if its env is set; that is
    # reported, not hidden, in the after counts.
    svc = Service(data_file=json_path, database_url="")
    pg.save(svc)
    after = pg.counts()
    for key in ("documents", "chunks", "shares", "rooms", "views"):
        if after[key] != before[key]:
            raise RuntimeError(
                f"migration count mismatch for {key}: "
                f"JSON {before[key]} vs Postgres {after[key]} "
                f"(backup kept at {backup})")
    return {"status": "migrated", "before": before, "after": after,
            "backup": backup}
