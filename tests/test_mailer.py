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
        self.assertEqual(out, {"sent": False,
                               "reason": "HTTPError:422:validation_error"})

    def test_create_user_sends_welcome_and_survives_failure(self):
        svc = Service(data_file=None)
        with mock.patch.object(mailer, "send_account_created",
                               return_value={"sent": False,
                                             "reason": "URLError"}):
            out = svc.create_user("new@example.com", "password123",
                                  "user")
        self.assertEqual(out["email"], "new@example.com")
        self.assertFalse(out["welcome_email"]["sent"])


if __name__ == "__main__":
    unittest.main()
