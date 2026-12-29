import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

os.environ["DOCWISE_DATA"] = os.path.join(tempfile.mkdtemp(), "data.json")
os.environ.pop("NVIDIA_API_KEY", None)  # deterministic fallback path
os.environ["DOCWISE_EMBEDDINGS"] = "hashing"  # no model download in API tests
os.environ["DOCWISE_SUPERADMIN_EMAIL"] = "super@test.local"
os.environ["DOCWISE_SUPERADMIN_PASSWORD"] = "super-secret-1"

from fastapi.testclient import TestClient
from backend.app import app

client = TestClient(app)
def _login(email, password):
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}

H = _login("super@test.local", "super-secret-1")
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
        # a fresh user sees none of the super admin's documents
        client.post("/api/users", json={"email": "iso@test.local",
                    "password": "password-1", "role": "user"}, headers=H)
        other = _login("iso@test.local", "password-1")
        self.assertEqual(client.get("/api/docs", headers=other).json(), [])

    def test_login_required_and_bad_password(self):
        self.assertEqual(client.get("/api/docs").status_code, 401)
        r = client.post("/api/auth/login", json={
            "email": "super@test.local", "password": "wrong"})
        self.assertEqual(r.status_code, 401)

    def test_rbac_viewer_cannot_upload_or_list(self):
        client.post("/api/users", json={"email": "view@test.local",
                    "password": "password-1", "role": "viewer"}, headers=H)
        v = _login("view@test.local", "password-1")
        self.assertEqual(client.get("/api/docs", headers=v).status_code, 403)
        r = client.post("/api/docs", json={"title": "X", "text": TEXT},
                        headers=v)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(client.get("/api/users", headers=v).status_code, 403)

    def test_rbac_user_own_docs_admin_all(self):
        client.post("/api/users", json={"email": "u1@test.local",
                    "password": "password-1", "role": "user"}, headers=H)
        client.post("/api/users", json={"email": "adm@test.local",
                    "password": "password-1", "role": "admin"}, headers=H)
        u1 = _login("u1@test.local", "password-1")
        adm = _login("adm@test.local", "password-1")
        doc = client.post("/api/docs", json={"title": "Mine", "text": TEXT},
                          headers=u1).json()
        self.assertEqual(len(client.get("/api/docs", headers=u1).json()), 1)
        self.assertGreaterEqual(
            len(client.get("/api/docs", headers=adm).json()), 2)
        # user cannot manage users or assign roles
        self.assertEqual(client.get("/api/users", headers=u1).status_code, 403)
        # admin cannot assign super_admin
        r = client.post("/api/users", json={"email": "s2@test.local",
                        "password": "password-1", "role": "super_admin"},
                        headers=adm)
        self.assertEqual(r.status_code, 403)
        # super assigns role
        users = client.get("/api/users", headers=H).json()
        uid = [u for u in users if u["email"] == "u1@test.local"][0]["id"]
        r = client.patch(f"/api/users/{uid}/role",
                         json={"role": "viewer"}, headers=H)
        self.assertEqual(r.json()["role"], "viewer")
        client.patch(f"/api/users/{uid}/role", json={"role": "user"},
                     headers=H)
        self.assertTrue(doc["doc_id"])

    def test_delete_doc_owner_and_share_revoked(self):
        client.post("/api/users", json={"email": "del@test.local",
                    "password": "password-1", "role": "user"}, headers=H)
        client.post("/api/users", json={"email": "del2@test.local",
                    "password": "password-1", "role": "user"}, headers=H)
        owner = _login("del@test.local", "password-1")
        other = _login("del2@test.local", "password-1")
        doc_id = client.post("/api/docs", json={"title": "Del", "text": TEXT},
                             headers=owner).json()["doc_id"]
        token = client.post(f"/api/docs/{doc_id}/share",
                            headers=owner).json()["token"]
        # other user cannot delete someone else's doc
        self.assertEqual(client.delete(f"/api/docs/{doc_id}",
                                       headers=other).status_code, 404)
        r = client.delete(f"/api/docs/{doc_id}", headers=owner)
        self.assertEqual(r.status_code, 200)
        self.assertGreater(r.json()["chunks_removed"], 0)
        self.assertEqual(r.json()["shares_removed"], 1)
        self.assertEqual(client.get(f"/api/shared/{token}").status_code, 404)
        self.assertEqual(client.get("/api/docs", headers=owner).json(), [])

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

    def test_upload_status_indexing_to_ready(self):
        import io, time
        r = client.post("/api/docs/upload",
                        files={"file": ("up.md", io.BytesIO(TEXT.encode()))},
                        headers=H)
        self.assertEqual(r.status_code, 200)
        self.assertIn(r.json()["status"], ("indexing", "ready"))
        for _ in range(50):
            docs = client.get("/api/docs", headers=H).json()
            up = [d for d in docs if d["title"] == "up.md"]
            if up and up[0]["status"] == "ready":
                break
            time.sleep(0.1)
        self.assertEqual(up[0]["status"], "ready")
        self.assertGreater(up[0]["chunks"], 0)

    def test_bad_share_token_404(self):
        self.assertEqual(client.get("/api/shared/nope").status_code, 404)

    def test_signup_verify_login_flow(self):
        from unittest import mock
        from docwise import mailer
        captured = {}
        with mock.patch.object(
                mailer, "send_verification_email",
                side_effect=lambda e, n, t: captured.update(token=t)
                or {"sent": True}):
            r = client.post("/api/auth/register", json={
                "name": "Signup User", "email": "signup@test.local",
                "password": "password-1"})
        self.assertEqual(r.status_code, 200)
        # login blocked until verified
        r = client.post("/api/auth/login", json={
            "email": "signup@test.local", "password": "password-1"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("email_not_verified", r.json()["detail"])
        r = client.post("/api/auth/verify-email",
                        json={"token": captured["token"]})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["user"]["email_verified"])
        self.assertEqual(r.json()["user"]["name"], "Signup User")
        headers = _login("signup@test.local", "password-1")
        # own tenant: sees none of the super admin's documents
        self.assertEqual(client.get("/api/docs", headers=headers).json(),
                         [])

    def test_signup_duplicate_generic_and_validation(self):
        from unittest import mock
        from docwise import mailer
        with mock.patch.object(mailer, "send_verification_email",
                               return_value={"sent": True}):
            first = client.post("/api/auth/register", json={
                "name": "Dup", "email": "dup@test.local",
                "password": "password-1"})
        with mock.patch.object(mailer, "send_verification_email",
                               return_value={"sent": True}):
            dup = client.post("/api/auth/register", json={
                "name": "Copy", "email": "dup@test.local",
                "password": "password-1"})
        self.assertEqual(dup.status_code, 200)
        self.assertEqual(first.json(), dup.json())
        bad = client.post("/api/auth/register", json={
            "name": "X", "email": "nope", "password": "password-1"})
        self.assertEqual(bad.status_code, 422)

    def test_forgot_and_reset_password_endpoints(self):
        from unittest import mock
        from docwise import mailer
        captured = {}
        client.post("/api/users", json={"email": "reset@test.local",
                    "password": "password-1", "role": "user"}, headers=H)
        with mock.patch.object(
                mailer, "send_password_reset_email",
                side_effect=lambda e, n, t: captured.update(token=t)
                or {"sent": True}):
            r = client.post("/api/auth/forgot-password",
                            json={"email": "reset@test.local"})
        self.assertEqual(r.status_code, 200)
        # unknown email gets the identical generic answer
        ghost = client.post("/api/auth/forgot-password",
                            json={"email": "ghost@test.local"})
        self.assertEqual(r.json(), ghost.json())
        r = client.post("/api/auth/reset-password", json={
            "token": captured["token"], "password": "password-2"})
        self.assertEqual(r.status_code, 200)
        _login("reset@test.local", "password-2")
        bad = client.post("/api/auth/reset-password", json={
            "token": captured["token"], "password": "password-3"})
        self.assertEqual(bad.status_code, 400)


if __name__ == "__main__":
    unittest.main()
