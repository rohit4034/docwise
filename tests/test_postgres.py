"""Postgres+pgvector store tests.

Runs against a real Postgres with the vector extension: either
DOCWISE_TEST_DATABASE_URL if set, or an ephemeral pgserver instance
(pip install pgserver psycopg[binary]) when available. Skipped
otherwise — the JSON-store suite covers behaviour either way, these
tests prove the Postgres path specifically: round-trip persistence,
DB-side vector scores matching in-Python cosine, hybrid ranking
equivalence with the JSON store, tenant isolation, and the
idempotent JSON migration.
"""
import hashlib
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

os.environ.setdefault("DOCWISE_EMBEDDINGS", "hashing")

try:
    import psycopg  # noqa: F401
    HAVE_PSYCOPG = True
except ImportError:
    HAVE_PSYCOPG = False

TEST_URL = os.environ.get("DOCWISE_TEST_DATABASE_URL", "")
_server = None
_tmpdir = None


def setUpModule():
    global TEST_URL, _server, _tmpdir
    if not HAVE_PSYCOPG:
        raise unittest.SkipTest("psycopg not installed")
    if not TEST_URL:
        try:
            import pgserver
        except ImportError:
            raise unittest.SkipTest(
                "no DOCWISE_TEST_DATABASE_URL and pgserver not installed")
        _tmpdir = tempfile.mkdtemp(prefix="docwise-pg-")
        _server = pgserver.get_server(_tmpdir)
        TEST_URL = _server.get_uri()


def tearDownModule():
    if _server is not None:
        _server.cleanup()


def fake_embed_384(texts):
    """Deterministic 384-dim hashing embedding (bge dimension)."""
    from docwise.core import tokens
    out = []
    for text in texts:
        vec = [0.0] * 384
        for tok in tokens(text):
            h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
            vec[h % 384] += 1.0 if (h >> 8) % 2 == 0 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        out.append([v / norm for v in vec])
    return out


class PgTestCase(unittest.TestCase):
    def setUp(self):
        from docwise import embeddings
        from docwise.pgstore import PgStore
        self._orig_passages = embeddings.embed_passages
        self._orig_query = embeddings.embed_query
        self._orig_dim = embeddings.dimension
        embeddings.embed_passages = fake_embed_384
        embeddings.embed_query = lambda q: fake_embed_384([q])[0]
        embeddings.dimension = lambda: 384
        pg = PgStore(TEST_URL)
        pg.ensure_schema()
        with pg._connect() as conn:
            conn.execute(
                "TRUNCATE dw_chunks, dw_documents, dw_users, dw_sessions,"
                " dw_auth_tokens, dw_shares, dw_views, dw_rooms,"
                " dw_audit, dw_api_keys, dw_webhooks, dw_usage, dw_logs,"
                " dw_cost_ledger RESTART IDENTITY CASCADE")

    def tearDown(self):
        from docwise import embeddings
        embeddings.embed_passages = self._orig_passages
        embeddings.embed_query = self._orig_query
        embeddings.dimension = self._orig_dim

    def make_service(self, **kw):
        from docwise.service import Service
        return Service(database_url=TEST_URL, **kw)


@unittest.skipUnless(HAVE_PSYCOPG, "psycopg not installed")
class TestPostgresStore(PgTestCase):
    def test_roundtrip_users_docs_shares_login(self):
        svc = self.make_service()
        self.assertEqual(svc.store_backend, "postgres")
        self.assertEqual(svc.stats()["store"], "postgres")
        user = svc.create_user("owner@x.io", "password123", "user",
                               tenant="tenant-a")
        doc = svc.ingest(
            "tenant-a", "Acme Pitch",
            text="# Raise\n\nAcme is raising $40 million Series B.\n\n"
                 "# Revenue\n\nRevenue reached $12 million in 2025.",
            owner_id=user["id"])
        share = svc.share("tenant-a", doc["doc_id"])
        svc.record_page_view("tenant-a", doc["doc_id"], "vc@fund.io", 1,
                             seconds=42)
        svc._save()

        svc2 = self.make_service()
        self.assertEqual(svc2.stats()["documents"], 1)
        self.assertEqual(svc2.stats()["users"], 1)
        self.assertGreater(svc2.stats()["chunks"], 0)
        login = svc2.authenticate("owner@x.io", "password123")
        self.assertIsNotNone(login)
        self.assertEqual(svc2.user_for_token(login["token"])["email"],
                         "owner@x.io")
        shared = svc2.shared_doc(share["token"])
        self.assertEqual(shared["title"], "Acme Pitch")
        result = svc2.ask("tenant-a", "How much is Acme raising?",
                          doc_id=doc["doc_id"])
        self.assertFalse(result["abstained"])
        self.assertIn("40", result["answer"])
        self.assertEqual(result["citations"][0]["page"], 1)
        abstain = svc2.ask("tenant-a",
                           "What is the CEO's home address?",
                           doc_id=doc["doc_id"])
        self.assertTrue(abstain["abstained"])

    def test_vector_scores_match_python_cosine(self):
        from docwise.core import cosine
        svc = self.make_service()
        svc.ingest("tenant-a", "Doc",
                   text="# A\n\nCats sleep all day long.\n\n"
                        "# B\n\nDogs bark at passing trains.")
        qvec = fake_embed_384(["cats sleep"])[0]
        db = svc.pg.vector_scores("tenant-a", qvec)
        self.assertEqual(len(db), len(svc.store.chunks["tenant-a"]))
        for c in svc.store.chunks["tenant-a"]:
            self.assertAlmostEqual(db[c.chunk_id],
                                   cosine(qvec, c.vector), places=5)

    def test_ranking_equivalent_to_json_store(self):
        from docwise.service import Service
        text = ("# Raise\n\nAcme is raising $40 million Series B.\n\n"
                "# Revenue\n\nRevenue reached $12 million in 2025.\n\n"
                "# Team\n\nThe team has 42 engineers in Berlin.")
        pg_svc = self.make_service()
        pg_svc.ingest("tenant-a", "Acme", text=text)
        with tempfile.TemporaryDirectory() as td:
            json_svc = Service(data_file=os.path.join(td, "d.json"),
                               database_url="")
            json_svc.ingest("tenant-a", "Acme", text=text)
            for q in ("How much is Acme raising?",
                      "What was revenue in 2025?",
                      "How many engineers on the team?"):
                pg_hits = pg_svc.store.search("tenant-a", q, top_k=3)
                js_hits = json_svc.store.search("tenant-a", q, top_k=3)
                self.assertEqual([c.chunk_id for c, _ in pg_hits],
                                 [c.chunk_id for c, _ in js_hits], q)
                for (_, ps), (_, js) in zip(pg_hits, js_hits):
                    self.assertAlmostEqual(ps, js, places=5)

    def test_tenant_isolation_and_delete_cascade(self):
        svc = self.make_service()
        a = svc.ingest("tenant-a", "Secret A",
                       text="# S\n\nAlpha secret revenue is $99 million.")
        svc.ingest("tenant-b", "Doc B",
                   text="# B\n\nBeta sells shoes online.")
        hits = svc.store.search("tenant-b", "Alpha secret revenue")
        self.assertTrue(all(c.tenant_id == "tenant-b"
                            for c, _ in hits))
        self.assertEqual(svc.pg.vector_scores(
            "tenant-b", fake_embed_384(["alpha"])[0]).keys()
            & {c.chunk_id for c in svc.store.chunks["tenant-a"]},
            set())
        out = svc.delete_doc("tenant-a", a["doc_id"])
        self.assertGreater(out["chunks_removed"], 0)
        counts = svc.pg.counts()
        self.assertEqual(counts["documents"], 1)
        svc2 = self.make_service()
        self.assertEqual(svc2.list_docs("tenant-a"), [])

    def test_json_auto_import_on_first_cutover(self):
        from docwise.service import Service
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "docwise.json")
            json_svc = Service(data_file=path, database_url="")
            json_svc.create_user("keep@x.io", "password123", "admin",
                                 tenant="demo")
            json_svc.ingest("demo", "Kept Doc",
                            text="# K\n\nKept revenue is $7 million.")
            # Cutover: same data file, DATABASE_URL now set, DB empty.
            pg_svc = Service(data_file=path, database_url=TEST_URL)
            self.assertEqual(pg_svc.store_backend, "postgres")
            self.assertEqual(pg_svc.stats()["documents"], 1)
            self.assertIsNotNone(
                pg_svc.authenticate("keep@x.io", "password123"))
            # JSON file untouched (rollback source).
            self.assertTrue(os.path.exists(path))
            # Second start reads Postgres, does not re-import.
            pg_svc.delete_doc(
                "demo", pg_svc.list_docs("demo")[0]["doc_id"])
            pg_svc2 = Service(data_file=path, database_url=TEST_URL)
            self.assertEqual(pg_svc2.stats()["documents"], 0)


@unittest.skipUnless(HAVE_PSYCOPG, "psycopg not installed")
class TestMigration(PgTestCase):
    def test_migrate_counts_backup_idempotent(self):
        from docwise.pgstore import migrate_json_to_postgres
        from docwise.service import Service
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "docwise.json")
            svc = Service(data_file=path, database_url="")
            svc.create_user("mig@x.io", "password123", "user",
                            tenant="tenant-m")
            doc = svc.ingest("tenant-m", "Mig Doc",
                             text="# M\n\nMigration revenue $3 million.")
            svc.share("tenant-m", doc["doc_id"])
            svc._save()
            result = migrate_json_to_postgres(
                path, TEST_URL, backup_dir=td)
            self.assertEqual(result["status"], "migrated")
            self.assertEqual(result["before"]["documents"], 1)
            self.assertEqual(result["after"]["documents"], 1)
            self.assertEqual(result["after"]["shares"], 1)
            self.assertEqual(result["after"]["users"],
                             result["before"]["users"])
            self.assertTrue(os.path.exists(result["backup"]))
            again = migrate_json_to_postgres(path, TEST_URL,
                                             backup_dir=td)
            self.assertEqual(again["status"], "already_migrated")


if __name__ == "__main__":
    unittest.main()
