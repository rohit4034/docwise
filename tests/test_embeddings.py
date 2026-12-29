"""HF embeddings wiring: fake model (no download), fallback, dimensions."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from docwise import embeddings
from docwise.core import Store, cosine, embed


class FakeModel:
    """Deterministic 4-dim 'semantic' model: revenue/sales share an axis."""

    def get_sentence_embedding_dimension(self):
        return 4

    def encode(self, texts, normalize_embeddings=True, show_progress_bar=False):
        out = []
        for t in texts:
            low = t.lower()
            v = [1.0 if ("revenue" in low or "sales" in low) else 0.0,
                 1.0 if "customer" in low else 0.0,
                 0.1, 0.0]
            norm = sum(x * x for x in v) ** 0.5 or 1.0
            out.append([x / norm for x in v])
        return out


class TestEmbeddings(unittest.TestCase):
    def setUp(self):
        embeddings._model = None
        embeddings._failed = False
        embeddings._cache.clear()
        os.environ.pop("DOCWISE_EMBEDDINGS", None)

    def tearDown(self):
        embeddings._model = None
        embeddings._failed = False
        embeddings._cache.clear()

    def test_hf_model_primary_and_query_instruction(self):
        fake = FakeModel()
        seen = []
        orig = fake.encode
        fake.encode = lambda texts, **kw: (seen.extend(texts), orig(texts, **kw))[1]
        with mock.patch.object(embeddings, "_load", return_value=fake):
            vecs = embeddings.embed_passages(["Revenue grew", "Customers churned"])
            q = embeddings.embed_query("sales growth")
        self.assertEqual([len(v) for v in vecs], [4, 4])
        self.assertTrue(seen[-1].startswith(embeddings.QUERY_INSTRUCTION))
        self.assertFalse(seen[0].startswith(embeddings.QUERY_INSTRUCTION))
        # semantic match hashing cannot make: sales ~ revenue
        self.assertGreater(cosine(q, vecs[0]), cosine(q, vecs[1]))

    def test_cache_avoids_reencode(self):
        fake = FakeModel()
        calls = []
        orig = fake.encode
        fake.encode = lambda texts, **kw: (calls.append(list(texts)),
                                           orig(texts, **kw))[1]
        with mock.patch.object(embeddings, "_load", return_value=fake):
            embeddings.embed_passages(["Revenue grew"])
            embeddings.embed_passages(["Revenue grew"])
        self.assertEqual(len(calls), 1)

    def test_fallback_to_hashing_when_model_unavailable(self):
        with mock.patch.object(embeddings, "_load", return_value=None):
            vecs = embeddings.embed_passages(["Revenue grew"])
        self.assertEqual(vecs, [embed("Revenue grew")])
        self.assertEqual(len(vecs[0]), 256)

    def test_forced_hashing_env(self):
        os.environ["DOCWISE_EMBEDDINGS"] = "hashing"
        try:
            self.assertEqual(embeddings.backend_name(), "hashing")
            self.assertFalse(embeddings.available())
        finally:
            os.environ.pop("DOCWISE_EMBEDDINGS", None)

    def test_cosine_dimension_mismatch_is_zero(self):
        self.assertEqual(cosine([1.0, 0.0], [1.0, 0.0, 0.0]), 0.0)

    def test_store_uses_injected_embedder_for_chunks_and_query(self):
        fake = FakeModel()
        with mock.patch.object(embeddings, "_load", return_value=fake):
            store = Store(embed_passages=embeddings.embed_passages,
                          embed_query=embeddings.embed_query)
            store.ingest("t1", "Doc", text=(
                "--- PAGE 1 ---\n# Money\nRevenue reached $12 million.\n"
                "--- PAGE 2 ---\n# People\nCustomers numbered 140."))
            hits = store.search("t1", "sales")
        self.assertTrue(all(len(c.vector) == 4
                            for c in store.chunks["t1"]))
        self.assertEqual(hits[0][0].page, 1)


if __name__ == "__main__":
    unittest.main()
