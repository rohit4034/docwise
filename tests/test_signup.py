import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ["DOCWISE_EMBEDDINGS"] = "hashing"
os.environ.pop("DOCWISE_SUPERADMIN_PASSWORD", None)

from docwise import auth, mailer  # noqa: E402
from docwise.service import Service  # noqa: E402


class SignupTest(unittest.TestCase):
    def setUp(self):
        self.svc = Service(data_file=None)
        self.sent = []  # (kind, email, token)
        patchers = [
            mock.patch.object(
                mailer, "send_verification_email",
                side_effect=lambda e, n, t: self.sent.append(
                    ("verify", e, t)) or {"sent": True}),
            mock.patch.object(
                mailer, "send_password_reset_email",
                side_effect=lambda e, n, t: self.sent.append(
                    ("reset", e, t)) or {"sent": True}),
            mock.patch.object(
                mailer, "send_account_exists_email",
                side_effect=lambda e: self.sent.append(
                    ("exists", e, "")) or {"sent": True}),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def _register(self, email="new@example.com", ip="1.2.3.4"):
        return self.svc.register("New User", email, "password-1",
                                 client_ip=ip)

    def test_register_own_tenant_unverified_login_blocked(self):
        out = self._register()
        self.assertTrue(out["ok"])
        u = self.svc._user_by_email("new@example.com")
        self.assertEqual(u["role"], "user")
        self.assertEqual(u["name"], "New User")
        self.assertFalse(u["email_verified"])
        self.assertNotEqual(u["tenant"], "demo")
        self.assertEqual(self.svc.list_docs(u["tenant"]), [])
        with self.assertRaises(PermissionError):
            self.svc.authenticate("new@example.com", "password-1")
        # wrong password still just fails, no verification leak
        self.assertIsNone(
            self.svc.authenticate("new@example.com", "wrong-pass"))
        self.assertEqual(self.sent[0][0], "verify")

    def test_verify_then_login_token_hashed_and_single_use(self):
        self._register()
        token = self.sent[0][2]
        # only the hash is stored, never the raw token
        self.assertNotIn(token, self.svc.auth_tokens)
        self.assertIn(auth.token_hash(token), self.svc.auth_tokens)
        out = self.svc.verify_email(token)
        self.assertTrue(out["user"]["email_verified"])
        self.assertIsNotNone(
            self.svc.authenticate("new@example.com", "password-1"))
        with self.assertRaises(ValueError):  # reuse
            self.svc.verify_email(token)
        with self.assertRaises(ValueError):  # garbage
            self.svc.verify_email("nope")

    def test_expired_verification_token_rejected(self):
        self._register()
        token = self.sent[0][2]
        self.svc.auth_tokens[auth.token_hash(token)]["expires"] = \
            time.time() - 1
        with self.assertRaises(ValueError):
            self.svc.verify_email(token)
        self.assertFalse(
            self.svc._user_by_email("new@example.com")["email_verified"])

    def test_duplicate_signup_no_enumeration_leak(self):
        first = self._register()
        # unverified duplicate: same response, fresh verification sent
        second = self._register()
        self.assertEqual(first, second)
        self.assertEqual(len(self.svc.users), 1)
        self.assertEqual([s[0] for s in self.sent], ["verify", "verify"])
        # old token revoked by the resend
        with self.assertRaises(ValueError):
            self.svc.verify_email(self.sent[0][2])
        self.svc.verify_email(self.sent[1][2])
        # verified duplicate: same response, account-exists guidance
        third = self._register()
        self.assertEqual(first, third)
        self.assertEqual(len(self.svc.users), 1)
        self.assertEqual(self.sent[-1][0], "exists")

    def test_resend_verification_generic(self):
        unknown = self.svc.resend_verification("ghost@example.com",
                                               client_ip="1.2.3.4")
        self.assertEqual(self.sent, [])
        self._register()
        known = self.svc.resend_verification("new@example.com",
                                             client_ip="1.2.3.4")
        self.assertEqual(unknown, known)
        self.assertEqual(self.sent[-1][0], "verify")
        # once verified, resend sends nothing but answers the same
        self.svc.verify_email(self.sent[-1][2])
        before = len(self.sent)
        again = self.svc.resend_verification("new@example.com",
                                             client_ip="1.2.3.4")
        self.assertEqual(unknown, again)
        self.assertEqual(len(self.sent), before)

    def test_password_reset_flow(self):
        self._register()
        self.svc.verify_email(self.sent[0][2])
        session = self.svc.authenticate("new@example.com", "password-1")
        unknown = self.svc.request_password_reset("ghost@example.com",
                                                  client_ip="1.2.3.4")
        known = self.svc.request_password_reset("new@example.com",
                                                client_ip="1.2.3.4")
        self.assertEqual(unknown, known)
        token = [s for s in self.sent if s[0] == "reset"][0][2]
        with self.assertRaises(ValueError):  # too short, token kept
            self.svc.reset_password(token, "short")
        self.assertTrue(self.svc.reset_password(token, "password-2")["ok"])
        self.assertIsNone(
            self.svc.authenticate("new@example.com", "password-1"))
        self.assertIsNotNone(
            self.svc.authenticate("new@example.com", "password-2"))
        # existing sessions invalidated, token single-use
        self.assertIsNone(self.svc.user_for_token(session["token"]))
        with self.assertRaises(ValueError):
            self.svc.reset_password(token, "password-3")

    def test_reset_also_verifies_email(self):
        self._register()
        self.svc.request_password_reset("new@example.com",
                                        client_ip="1.2.3.4")
        token = [s for s in self.sent if s[0] == "reset"][0][2]
        self.svc.reset_password(token, "password-9")
        self.assertIsNotNone(
            self.svc.authenticate("new@example.com", "password-9"))

    def test_signup_rate_limited_per_ip_and_email(self):
        env = {"DOCWISE_AUTH_RATE_LIMIT_IP": "2",
               "DOCWISE_AUTH_RATE_LIMIT_EMAIL": "2"}
        with mock.patch.dict(os.environ, env):
            self._register("a@example.com")
            self._register("b@example.com")
            with self.assertRaises(PermissionError):
                self._register("c@example.com")  # same IP
            # a different IP still works
            self._register("c@example.com", ip="5.6.7.8")
            with self.assertRaises(PermissionError):
                self.svc.resend_verification("a@example.com",
                                             client_ip="9.9.9.9")
                self.svc.resend_verification("a@example.com",
                                             client_ip="9.9.9.9")
                self.svc.resend_verification("a@example.com",
                                             client_ip="9.9.9.9")

    def test_register_validation(self):
        for name, email, pw in [("", "a@b.com", "password-1"),
                                ("X", "not-an-email", "password-1"),
                                ("X", "a@b.com", "short")]:
            with self.assertRaises(ValueError):
                self.svc.register(name, email, pw, client_ip="1.2.3.4")
        self.assertEqual(self.svc.users, {})

    def test_admin_and_super_exempt_from_verification(self):
        self.svc.create_user("adm@example.com", "password-1", "admin")
        u = self.svc._user_by_email("adm@example.com")
        self.assertTrue(u["email_verified"])  # admin-created = verified
        u["email_verified"] = False
        self.assertIsNotNone(
            self.svc.authenticate("adm@example.com", "password-1"))

    def test_signup_persists_across_reload(self):
        data = os.path.join(tempfile.mkdtemp(), "data.json")
        svc = Service(data_file=data)
        svc.register("Persist", "p@example.com", "password-1",
                     client_ip="1.2.3.4")
        token = self.sent[-1][2]
        reloaded = Service(data_file=data)
        with self.assertRaises(PermissionError):
            reloaded.authenticate("p@example.com", "password-1")
        reloaded.verify_email(token)
        self.assertIsNotNone(
            reloaded.authenticate("p@example.com", "password-1"))


class MailFailureVisibleTest(unittest.TestCase):
    """30 Dec live incident: container Resend key rejected, signup
    mail silently never arrived while UI said "check your email".
    A failed send must surface a generic delivery-failure state on
    register/resend/reset, uniformly (no account enumeration)."""

    def setUp(self):
        self.svc = Service(data_file=None)
        fail = {"sent": False, "reason": "HTTPError:401:invalid_api_key"}
        patchers = [
            mock.patch.object(mailer, "send_verification_email",
                              return_value=fail),
            mock.patch.object(mailer, "send_password_reset_email",
                              return_value=fail),
            mock.patch.object(mailer, "send_account_exists_email",
                              return_value=fail),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def test_register_surfaces_mail_failure(self):
        out = self.svc.register("New", "fail@example.com",
                                "password-1", client_ip="1.2.3.4")
        self.assertEqual(out["email_delivery"], "failing")
        self.assertIn("couldn't send email", out["message"])
        self.assertNotIn("Check your email", out["message"])

    def test_resend_and_reset_surface_mail_failure(self):
        self.svc.register("New", "fail2@example.com", "password-1",
                          client_ip="1.2.3.4")
        out = self.svc.resend_verification("fail2@example.com",
                                           client_ip="1.2.3.4")
        self.assertEqual(out["email_delivery"], "failing")
        out = self.svc.request_password_reset("fail2@example.com",
                                              client_ip="1.2.3.4")
        self.assertEqual(out["email_delivery"], "failing")

    def test_mailer_last_status_recorded(self):
        mailer._record({"sent": False,
                        "reason": "HTTPError:401:invalid_api_key"})
        status = mailer.last_status()
        self.assertFalse(status["ok"])
        self.assertIn("401", status["reason"])
        stats = self.svc.stats()
        self.assertFalse(stats["mailer_last_ok"])
        self.assertIn("401", stats["mailer_last_reason"])
        mailer._record({"sent": True, "id": "test"})  # reset global


if __name__ == "__main__":
    unittest.main()
