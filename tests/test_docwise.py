import os
import sys
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from docwise import Store, ask, verify_citation
from docwise.core import extract_pdf_pages, split_pages
from docwise.evals import build_demo_store, run_evals
from docwise.mcp_server import MCPServer, ToolError


def make_pdf(text: str) -> bytes:
    stream = zlib.compress(f"BT ({text}) Tj ET".encode())
    return (b"%PDF-1.4\n1 0 obj<</Length " + str(len(stream)).encode() +
            b"/Filter/FlateDecode>>stream\n" + stream + b"\nendstream endobj\n%%EOF")


class TestIngest(unittest.TestCase):
    def test_page_markers_and_provenance(self):
        store = build_demo_store()
        doc = next(iter(store.docs["tenant-acme"].values()))
        self.assertEqual(doc.pages, 6)
        pages = {c.page for c in store.chunks["tenant-acme"]}
        self.assertTrue(pages <= set(range(1, 7)))

    def test_pdf_extraction(self):
        pages = extract_pdf_pages(make_pdf("Revenue was 12 million"))
        self.assertEqual(pages, ["Revenue was 12 million"])

    def test_scanned_pdf_fails_loudly(self):
        store = Store()
        with self.assertRaises(ValueError):
            store.ingest("t", "scan", pdf_bytes=b"%PDF-1.4 no streams here")

    def test_reingest_replaces(self):
        store = Store()
        store.ingest("t", "Doc", text="--- PAGE 1 ---\nAlpha revenue is 5 million dollars total.")
        store.ingest("t", "Doc", text="--- PAGE 1 ---\nAlpha revenue is 7 million dollars total.")
        res = ask(store, "t", "Alpha revenue?")
        self.assertIn("7 million", res["answer"])


class TestAnswering(unittest.TestCase):
    def setUp(self):
        self.store = build_demo_store()

    def test_cited_answer(self):
        res = ask(self.store, "tenant-acme", "How much is Acme raising in its Series B?")
        self.assertFalse(res["abstained"])
        self.assertIn("$40 million", res["answer"])
        self.assertEqual(res["citations"][0]["page"], 1)

    def test_abstains_when_unsupported(self):
        res = ask(self.store, "tenant-acme", "What is Acme churn rate?")
        self.assertTrue(res["abstained"])

    def test_citation_verification_rejects_wrong_numbers(self):
        chunk = self.store.chunks["tenant-acme"][0]
        self.assertFalse(verify_citation(
            self.store, "tenant-acme", chunk.chunk_id,
            "Acme is raising a Series B round of $99 million to expand."))
        self.assertTrue(verify_citation(
            self.store, "tenant-acme", chunk.chunk_id,
            "Acme is raising a Series B round of $40 million to expand manufacturing capacity."))


class TestTenantIsolation(unittest.TestCase):
    def setUp(self):
        self.store = build_demo_store()

    def test_search_never_crosses_tenant(self):
        hits = self.store.search("tenant-acme", "Zebra Health revenue secret codename")
        self.assertTrue(all("Zebra" not in c.text for c, _ in hits))

    def test_ask_never_leaks_other_tenant(self):
        res = ask(self.store, "tenant-acme", "What is Zebra Health revenue?")
        self.assertTrue(res["abstained"] or "99" not in (res["answer"] or ""))

    def test_cache_is_tenant_scoped(self):
        ask(self.store, "tenant-zebra", "What is Zebra Health revenue?")
        res = ask(self.store, "tenant-acme", "What is Zebra Health revenue?")
        self.assertFalse(res["cached"] and "99" in (res["answer"] or ""))

    def test_share_and_signals_tenant_scoped(self):
        zebra_doc = next(iter(self.store.docs["tenant-zebra"].values()))
        with self.assertRaises(KeyError):
            self.store.share("tenant-acme", zebra_doc.doc_id)
        with self.assertRaises(KeyError):
            self.store.viewer_signals("tenant-acme", zebra_doc.doc_id)

    def test_revoked_share_rejects_views(self):
        doc = next(iter(self.store.docs["tenant-acme"].values()))
        token = self.store.share("tenant-acme", doc.doc_id)
        self.store.record_view(token, "investor@fund.example", 120)
        self.assertTrue(self.store.revoke_share("tenant-acme", token))
        with self.assertRaises(KeyError):
            self.store.record_view(token, "investor@fund.example", 10)

    def test_viewer_intent_ranking(self):
        doc = next(iter(self.store.docs["tenant-acme"].values()))
        token = self.store.share("tenant-acme", doc.doc_id)
        self.store.record_view(token, "casual@fund.example", 20)
        self.store.record_view(token, "serious@fund.example", 300, forwarded=True)
        self.store.record_view(token, "serious@fund.example", 240)
        ranked = self.store.viewer_signals("tenant-acme", doc.doc_id)
        self.assertEqual(ranked[0]["viewer"], "serious@fund.example")


class TestMCP(unittest.TestCase):
    def setUp(self):
        self.store = build_demo_store()
        self.server = MCPServer(self.store, {"tok-acme": "tenant-acme",
                                             "tok-zebra": "tenant-zebra"})

    def test_tools_happy_path(self):
        docs = self.server.call_tool("tok-acme", "list_documents")["documents"]
        self.assertEqual(len(docs), 6)  # eval corpus v2 documents
        res = self.server.call_tool("tok-acme", "ask_document",
                                    {"question": "Beta logo churn 2025?"})
        self.assertIn("6%", res["answer"])

    def test_tenant_argument_rejected(self):
        with self.assertRaises(ToolError) as ctx:
            self.server.call_tool("tok-acme", "search_documents",
                                  {"query": "revenue", "tenant_id": "tenant-zebra"})
        self.assertEqual(ctx.exception.payload["code"], "invalid_argument")

    def test_cross_tenant_doc_id_not_found(self):
        zebra_doc = next(iter(self.store.docs["tenant-zebra"].values()))
        with self.assertRaises(ToolError) as ctx:
            self.server.call_tool("tok-acme", "ask_document",
                                  {"question": "revenue?", "doc_id": zebra_doc.doc_id})
        self.assertEqual(ctx.exception.payload["code"], "not_found")

    def test_adversarial_arguments(self):
        for name, args in [("search_documents", {"query": 123}),
                           ("search_documents", {"query": "x" * 5000}),
                           ("search_documents", {"query": "ok", "top_k": "five"}),
                           ("search_documents", {"query": "ok", "top_k": True}),
                           ("ask_document", {}),
                           ("share_document", {"doc_id": 42}),
                           ("nope_tool", {})]:
            with self.assertRaises(ToolError, msg=f"{name} {args}"):
                self.server.call_tool("tok-acme", name, args)

    def test_bad_token(self):
        with self.assertRaises(ToolError) as ctx:
            self.server.call_tool("forged", "list_documents")
        self.assertEqual(ctx.exception.payload["code"], "unauthorized")

    def test_jsonrpc_roundtrip(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(len(resp["result"]["tools"]), 5)
        resp = self.server.handle(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "ask_document",
                        "arguments": {"question": "Acme cash held?"}}},
            token="tok-acme")
        self.assertFalse(resp["result"]["isError"])
        self.assertIn("$18 million", resp["result"]["structuredContent"]["answer"])


class TestEvalsAndCosts(unittest.TestCase):
    def test_eval_baseline(self):
        # v2 golden set after security hardening: saturated synthetic
        # set, floors locked in thresholds.json.
        metrics = run_evals()
        self.assertGreaterEqual(metrics["total"], 60)
        self.assertGreaterEqual(metrics["accuracy"], 0.95)
        self.assertGreaterEqual(metrics["overall_pass_rate"], 0.95)
        self.assertEqual(metrics["categories"]["cross_tenant"]["pass_rate"], 1.0)
        self.assertTrue(metrics["gate"]["pass"])

    def test_cost_ledger(self):
        store = build_demo_store()
        ask(store, "tenant-acme", "Acme revenue 2025?")
        summary = store.costs.summary()
        self.assertIn("ingest", summary)
        self.assertIn("question", summary)
        self.assertGreater(summary["question"]["avg_latency_ms"], 0)


if __name__ == "__main__":
    unittest.main()
