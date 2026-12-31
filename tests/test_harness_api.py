"""Eval review-queue API: admin/super only, approve verifies +
promotes, reject + audit trail. Queue lives in a temp DOCWISE_EVAL_DIR
so tests never touch the real evals/ queue."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

os.environ["DOCWISE_DATA"] = os.path.join(tempfile.mkdtemp(), "data.json")
os.environ["DOCWISE_EVAL_DIR"] = tempfile.mkdtemp()
os.environ.pop("NVIDIA_API_KEY", None)
os.environ["DOCWISE_EMBEDDINGS"] = "hashing"
os.environ["DOCWISE_SUPERADMIN_EMAIL"] = "super@test.local"
os.environ["DOCWISE_SUPERADMIN_PASSWORD"] = "super-secret-1"

from fastapi.testclient import TestClient  # noqa: E402
from backend.app import app  # noqa: E402
from docwise.harness import ReviewQueue  # noqa: E402

client = TestClient(app)


def _login(email, password):
    r = client.post("/api/auth/login",
                    json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


H = _login("super@test.local", "super-secret-1")
client.post("/api/users", json={"email": "plain@test.local",
                                "password": "password-1", "role": "user"},
            headers=H)
U = _login("plain@test.local", "password-1")


class TestReviewQueueAPI(unittest.TestCase):
    def test_admin_only(self):
        self.assertEqual(client.get("/api/evals/review",
                                    headers=U).status_code, 403)
        self.assertEqual(client.get("/api/evals/review").status_code, 401)
        r = client.get("/api/evals/review", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("candidates", r.json())

    def test_approve_promotes_and_audits(self):
        queue = ReviewQueue(os.environ["DOCWISE_EVAL_DIR"])
        cand = queue.add_candidate(
            {"id": "api-1", "category": "answerable",
             "q": "How much is Acme raising in its Series B?",
             "expect": "$40 million",
             "doc": "Acme Robotics — Series B", "page": 1},
            {"reasons": ["test"]})
        self.assertIsNotNone(cand)
        r = client.post(
            f"/api/evals/review/candidates/{cand['id']}/approve",
            json={"reason": "looks right"}, headers=U)
        self.assertEqual(r.status_code, 403)
        r = client.post(
            f"/api/evals/review/candidates/{cand['id']}/approve",
            json={"reason": "looks right"}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "promoted")
        with open(queue.promoted_path) as f:
            promoted = [json.loads(l) for l in f if l.strip()]
        self.assertTrue(any(p["id"] == "api-1" for p in promoted))
        audit = client.get("/api/evals/review/audit", headers=H).json()
        actions = [a["action"] for a in audit["audit"]]
        self.assertIn("candidate_promoted", actions)
        # Second decision on a promoted candidate conflicts.
        r = client.post(
            f"/api/evals/review/candidates/{cand['id']}/reject",
            json={"reason": "changed my mind"}, headers=H)
        self.assertEqual(r.status_code, 409)

    def test_reject_and_unknown_id(self):
        queue = ReviewQueue(os.environ["DOCWISE_EVAL_DIR"])
        cand = queue.add_candidate(
            {"id": "api-2", "category": "answerable", "q": "Nope?",
             "expect": "$1", "doc": "D", "page": 1},
            {"reasons": ["test"]})
        r = client.post(
            f"/api/evals/review/candidates/{cand['id']}/reject",
            json={"reason": "bad case"}, headers=H)
        self.assertEqual(r.json()["status"], "rejected")
        r = client.post("/api/evals/review/candidates/cand-nope/reject",
                        json={"reason": "x"}, headers=H)
        self.assertEqual(r.status_code, 404)


if __name__ == "__main__":
    unittest.main()
