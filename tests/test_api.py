import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

os.environ["DOCWISE_DATA"] = os.path.join(tempfile.mkdtemp(), "data.json")
os.environ.pop("NVIDIA_API_KEY", None)  # deterministic fallback path

from fastapi.testclient import TestClient
from backend.app import app

client = TestClient(app)
H = {"X-Tenant-Key": "tenant-a"}
TEXT = ("--- PAGE 1 ---\n# Overview\nAcme is raising $40 million in its "
        "Series B round to expand warehouse automation.\n"
        "--- PAGE 2 ---\n# Traction\nAcme revenue reached $12 million in "
        "2025 with 140 paying customers.")


class TestAPI(unittest.TestCase):
    def test_health(self):
        r = client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])

    def test_ingest_ask_cited(self):
        r = client.post("/api/docs", json={"title": "Acme", "text": TEXT}, headers=H)
        self.assertEqual(r.status_code, 200)
        doc_id = r.json()["doc_id"]
        r = client.post("/api/ask", json={"question": "How much is Acme raising?",
                                          "doc_id": doc_id}, headers=H)
        body = r.json()
        self.assertFalse(body["abstained"])
        self.assertIn("$40 million", body["answer"])
        self.assertEqual(body["citations"][0]["page"], 1)

    def test_abstains_unanswerable(self):
        r = client.post("/api/ask", json={"question": "What is Acme churn rate in Europe?"}, headers=H)
        self.assertTrue(r.json()["abstained"])

    def test_tenant_isolation(self):
        r = client.get("/api/docs", headers={"X-Tenant-Key": "tenant-b"})
        self.assertEqual(r.json(), [])

    def test_share_flow_and_signals(self):
        docs = client.get("/api/docs", headers=H).json()
        doc_id = docs[0]["doc_id"]
        token = client.post(f"/api/docs/{doc_id}/share", headers=H).json()["token"]
        self.assertEqual(client.get(f"/api/shared/{token}").json()["title"], "Acme")
        r = client.post(f"/api/shared/{token}/ask",
                        json={"question": "What was Acme revenue in 2025?",
                              "viewer": "investor-1"})
        self.assertIn("$12 million", r.json()["answer"])
        sig = client.get(f"/api/docs/{doc_id}/signals", headers=H).json()
        self.assertEqual(sig[0]["viewer"], "investor-1")

    def test_bad_share_token_404(self):
        self.assertEqual(client.get("/api/shared/nope").status_code, 404)


if __name__ == "__main__":
    unittest.main()
