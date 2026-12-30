import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ["DOCWISE_EMBEDDINGS"] = "hashing"

from docwise import mailer  # noqa: E402
from docwise.service import Service  # noqa: E402


class MailerTest(unittest.TestCase):
    def test_not_configured_fallback(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            out = mailer.send_account_created("a@b.com", "user")
        self.assertEqual(out, {"sent": False,
                               "reason": "not_configured"})

    def test_send_via_resend_mocked(self):
        env = {"RESEND_API_KEY": "test-key",
               "RESEND_FROM_EMAIL": "Docwise <hi@example.com>"}
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = b'{"id":"e1"}'
        with mock.patch.dict(os.environ, env), \
                mock.patch("urllib.request.urlopen",
                           return_value=fake) as call:
            out = mailer.send_account_created("a@b.com", "admin")
        self.assertEqual(out, {"sent": True, "id": "e1"})
        req = call.call_args[0][0]
        self.assertTrue(req.full_url.endswith("/emails"))
        self.assertIn(b"a@b.com", req.data)
        # Cloudflare 403s Python-urllib UA (error 1010) — regression guard
        self.assertTrue(req.get_header("User-agent").startswith("Docwise/"))

    def test_http_error_surfaces_resend_detail(self):
        import io
        import urllib.error
        env = {"RESEND_API_KEY": "test-key",
               "RESEND_FROM_EMAIL": "Docwise <hi@example.com>"}
        err = urllib.error.HTTPError(
            "https://api.resend.com/emails", 422, "Unprocessable",
            {}, io.BytesIO(b'{"name":"validation_error",'
                           b'"message":"domain not verified"}'))
        with mock.patch.dict(os.environ, env), \
                mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertLogs("docwise.mailer", level="WARNING"):
                out = mailer.send_account_created("a@b.com", "user")
        self.assertEqual(out, {"sent": False, "reason":
                               "HTTPError:422:validation_error:"
                               "domain not verified"})
        self.assertEqual(mailer.last_status()["reason"], out["reason"])
        self.assertFalse(mailer.last_status()["ok"])
        self.assertEqual(mailer.last_status()["key_fingerprint"],
                         mailer.key_fingerprint("test-key"))

    def test_create_user_sends_welcome_and_survives_failure(self):
        svc = Service(data_file=None)
        with mock.patch.object(mailer, "send_account_created",
                               return_value={"sent": False,
                                             "reason": "URLError"}):
            out = svc.create_user("new@example.com", "password123",
                                  "user")
        self.assertEqual(out["email"], "new@example.com")
        self.assertFalse(out["welcome_email"]["sent"])


class MailerHardeningTest(unittest.TestCase):
    ENV = {"RESEND_API_KEY": "re_secretvalue123",
           "RESEND_FROM_EMAIL": "Docwise <hi@example.com>"}

    def test_error_detail_never_echoes_key(self):
        import io
        import urllib.error
        err = urllib.error.HTTPError(
            "https://api.resend.com/emails", 401, "Unauthorized", {},
            io.BytesIO(b'{"name":"invalid_api_key","message":'
                       b'"key re_secretvalue123 rejected"}'))
        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertLogs("docwise.mailer", level="WARNING") as cm:
                out = mailer.send_account_created("a@b.com", "user")
        self.assertNotIn("re_secretvalue123", out["reason"])
        self.assertNotIn("re_secretvalue123", "\n".join(cm.output))
        self.assertIn("invalid_api_key", out["reason"])

    def test_network_error_reason_has_detail(self):
        import urllib.error
        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch("urllib.request.urlopen",
                           side_effect=urllib.error.URLError("timed out")):
            with self.assertLogs("docwise.mailer", level="WARNING"):
                out = mailer.send_account_created("a@b.com", "user")
        self.assertEqual(out["reason"], "URLError:timed out")

    def test_timeout_clamped_and_malformed_safe(self):
        for raw, want in [("10", 10.0), ("0", 1.0), ("999", 30.0),
                          ("banana", 10.0)]:
            with mock.patch.dict(os.environ, {"RESEND_TIMEOUT": raw}):
                self.assertEqual(mailer._timeout(), want)

    def test_key_fingerprint(self):
        self.assertEqual(mailer.key_fingerprint(""), "unset")
        fp = mailer.key_fingerprint("some-key")
        self.assertEqual(len(fp), 8)
        self.assertNotIn("some-key", fp)
        self.assertNotEqual(fp, mailer.key_fingerprint("other-key"))


def _load_entrypoint():
    import importlib.util
    path = os.path.join(os.path.dirname(__file__), "..", "backend",
                        "entrypoint.py")
    spec = importlib.util.spec_from_file_location("dw_entrypoint", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class EntrypointPrecedenceTest(unittest.TestCase):
    """Secrets file must WIN over inherited env (the signup-email
    bug: Dokploy-routed RESEND_API_KEY shadowed the working one)."""

    def _run(self, content, environ):
        import tempfile
        with tempfile.NamedTemporaryFile(
                "w", suffix=".env", delete=False) as fh:
            fh.write(content)
            path = fh.name
        try:
            return _load_entrypoint().load_env_file(path, environ)
        finally:
            os.unlink(path)

    def test_secrets_file_wins_over_inherited_env(self):
        env = {"RESEND_API_KEY": "dokploy-routed",
               "RESEND_FROM_EMAIL": "Docwise <noreply@shiptek.space>",
               "NVIDIA_API_KEY": "keep-me"}
        applied, overridden = self._run(
            "RESEND_API_KEY=server-seeded\n"
            "DATABASE_URL=postgres://db/docwise\n", env)
        self.assertEqual(env["RESEND_API_KEY"], "server-seeded")
        self.assertEqual(env["DATABASE_URL"], "postgres://db/docwise")
        self.assertEqual(env["NVIDIA_API_KEY"], "keep-me")
        self.assertEqual(overridden, ["RESEND_API_KEY"])
        self.assertEqual(sorted(applied),
                         ["DATABASE_URL", "RESEND_API_KEY"])

    def test_empty_value_never_clobbers(self):
        env = {"RESEND_API_KEY": "working"}
        applied, overridden = self._run("RESEND_API_KEY=\n", env)
        self.assertEqual(env["RESEND_API_KEY"], "working")
        self.assertEqual((applied, overridden), ([], []))

    def test_quotes_export_and_comments(self):
        env = {}
        self._run('# comment\nexport A="quoted value"\n'
                  "B='single'\nC=Docwise <noreply@shiptek.space>\n",
                  env)
        self.assertEqual(env, {"A": "quoted value", "B": "single",
                               "C": "Docwise <noreply@shiptek.space>"})

    def test_missing_file_is_noop(self):
        env = {"RESEND_API_KEY": "working"}
        applied, overridden = _load_entrypoint().load_env_file(
            "/nonexistent/docwise.env", env)
        self.assertEqual((applied, overridden), ([], []))
        self.assertEqual(env, {"RESEND_API_KEY": "working"})


class DeliveryStatusTest(unittest.TestCase):
    ENV = {"RESEND_API_KEY": "test-key",
           "RESEND_FROM_EMAIL": "Docwise <hi@example.com>"}

    def _fake(self, body):
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = body
        return fake

    def test_send_records_message_id(self):
        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch("urllib.request.urlopen",
                           return_value=self._fake(b'{"id":"msg_1"}')):
            out = mailer.send_account_created("a@b.com", "user")
        self.assertEqual(out["id"], "msg_1")
        self.assertEqual(mailer.last_status()["id"], "msg_1")
        self.assertIsNone(mailer.last_status()["delivery"])

    def test_check_delivery_records_last_event(self):
        body = (b'{"id":"msg_1","last_event":"bounced",'
                b'"to":["a@b.com"],"created_at":"2026-12-31T00:00:00Z"}')
        mailer._last.update(id="msg_1", delivery=None)
        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch("urllib.request.urlopen",
                           return_value=self._fake(body)) as call:
            out = mailer.check_delivery("msg_1")
        self.assertEqual(out["delivery"], "bounced")
        self.assertEqual(mailer.last_status()["delivery"], "bounced")
        self.assertTrue(call.call_args[0][0].full_url
                        .endswith("/emails/msg_1"))

    def test_check_delivery_failure_is_soft(self):
        import urllib.error
        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch("urllib.request.urlopen",
                           side_effect=urllib.error.URLError("down")):
            with self.assertLogs("docwise.mailer", level="WARNING"):
                out = mailer.check_delivery("msg_9")
        self.assertIsNone(out["delivery"])

    def test_watch_only_when_enabled(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(mailer.threading, "Thread") as th:
            mailer._maybe_watch_delivery("msg_1")
            th.assert_not_called()
        with mock.patch.dict(os.environ,
                             {"RESEND_DELIVERY_CHECK": "on"}), \
                mock.patch.object(mailer.threading, "Thread") as th:
            mailer._maybe_watch_delivery("msg_1")
            th.assert_called_once()


if __name__ == "__main__":
    unittest.main()
