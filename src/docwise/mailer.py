"""Resend email for account creation, graceful fallback.

Env: RESEND_API_KEY (never logged), RESEND_FROM_EMAIL,
DOCWISE_APP_URL. Unset key/from -> send returns {"sent": False,
"reason": "not_configured"} and account creation still succeeds.
Network/API failure likewise never breaks user creation.
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Optional

BASE = os.environ.get("RESEND_BASE_URL", "https://api.resend.com")
TIMEOUT = float(os.environ.get("RESEND_TIMEOUT", "10"))


def available() -> bool:
    return bool(os.environ.get("RESEND_API_KEY")
                and os.environ.get("RESEND_FROM_EMAIL"))


def send_email(to: str, subject: str, text: str,
               html: Optional[str] = None) -> dict:
    key = os.environ.get("RESEND_API_KEY")
    sender = os.environ.get("RESEND_FROM_EMAIL")
    if not key or not sender:
        return {"sent": False, "reason": "not_configured"}
    payload = {"from": sender, "to": [to], "subject": subject,
               "text": text}
    if html:
        payload["html"] = html
    req = urllib.request.Request(
        BASE + "/emails", data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            out = json.loads(r.read().decode() or "{}")
        return {"sent": True, "id": out.get("id")}
    except Exception as exc:  # never break account creation
        return {"sent": False, "reason": type(exc).__name__}


def send_account_created(email: str, role: str) -> dict:
    app_url = os.environ.get("DOCWISE_APP_URL",
                             "https://docwise.shiptek.space")
    subject = "Welcome to Docwise — your account is ready"
    text = (f"Hi,\n\nYour Docwise account ({email}, role: {role}) "
            f"has been created.\n\nLog in: {app_url}/login\n\n"
            "Upload a deck or report, share it, and viewers can ask "
            "questions answered with verified page citations.\n\n"
            "— Docwise")
    html = (f"<p>Hi,</p><p>Your Docwise account "
            f"(<strong>{email}</strong>, role: {role}) has been "
            f"created.</p><p><a href=\"{app_url}/login\">Log in to "
            f"Docwise</a></p><p>Upload a deck or report, share it, "
            f"and viewers can ask questions answered with verified "
            f"page citations.</p><p>— Docwise</p>")
    return send_email(email, subject, text, html)
