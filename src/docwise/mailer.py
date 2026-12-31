"""Resend email for account creation, graceful fallback.

Env: RESEND_API_KEY (never logged), RESEND_FROM_EMAIL,
DOCWISE_APP_URL. Unset key/from -> send returns {"sent": False,
"reason": "not_configured"} and account creation still succeeds.
Network/API failure likewise never breaks user creation.
"""
from __future__ import annotations

import hashlib
import html as _html
import json
import re
import threading
import time
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

log = logging.getLogger("docwise.mailer")

BASE = os.environ.get("RESEND_BASE_URL", "https://api.resend.com")


def _timeout() -> float:
    """Sane send timeout: default 10s, clamped 1-30s, and a malformed
    RESEND_TIMEOUT must never crash import (that would take the API
    down over an email setting)."""
    try:
        return min(30.0, max(1.0, float(
            os.environ.get("RESEND_TIMEOUT", "10"))))
    except (TypeError, ValueError):
        return 10.0


TIMEOUT = _timeout()


def key_fingerprint(key=None) -> str:
    """First 8 hex chars of sha256(RESEND_API_KEY), or "unset".
    Lets logs//health prove WHICH key is effective (compare with a
    server-side fingerprint of the .env key) without ever exposing
    the key itself."""
    key = os.environ.get("RESEND_API_KEY") if key is None else key
    if not key:
        return "unset"
    return hashlib.sha256(key.encode()).hexdigest()[:8]


def _sanitize(detail, key=None) -> str:
    """Make an upstream error string safe to log / surface in
    /health: strip the API key and any Bearer token if echoed back,
    collapse whitespace, cap length."""
    text = str(detail or "")
    if key:
        text = text.replace(key, "[redacted]")
    text = re.sub(r"Bearer\s+\S+", "Bearer [redacted]", text)
    text = re.sub(r"re_[A-Za-z0-9_\-]{8,}", "[redacted]", text)
    return " ".join(text.split())[:200]


def available() -> bool:
    return bool(os.environ.get("RESEND_API_KEY")
                and os.environ.get("RESEND_FROM_EMAIL"))


# Last send outcome, so /health can show a broken mailer (e.g. a
# rejected API key in the container env) instead of mailer_available
# merely proving env vars exist. Reason strings never contain secrets.
_last = {"ok": None, "reason": None, "ts": None,
         "key_fingerprint": None, "id": None, "delivery": None,
         "delivery_ts": None}


def last_status() -> dict:
    return dict(_last)


def _record(result: dict) -> dict:
    _last.update(ok=bool(result.get("sent")),
                 reason=result.get("reason"), ts=time.time(),
                 key_fingerprint=key_fingerprint(),
                 id=result.get("id"), delivery=None,
                 delivery_ts=None)
    return result


# Resend accepting a send (HTTP 200 + id) is NOT delivery: mail can
# still bounce, be suppressed, or be dropped downstream - exactly
# the 31 Dec 2026 symptom (mailer_last_ok=true, nothing in Gmail).
# So capture the message id and, when RESEND_DELIVERY_CHECK=on,
# poll GET /emails/{id} in a daemon thread and record last_event
# (delivered / bounced / complained / delivery_delayed / sent ...)
# in last_status + logs. Never blocks or breaks the send path.
_TERMINAL_EVENTS = {"delivered", "bounced", "complained",
                    "suppressed", "failed", "opened", "clicked"}


def check_delivery(message_id: str) -> dict:
    """One delivery-status lookup for a Resend message id."""
    key = os.environ.get("RESEND_API_KEY")
    if not key or not message_id:
        return {"id": message_id, "delivery": None,
                "reason": "not_configured"}
    req = urllib.request.Request(
        BASE + "/emails/" + urllib.parse.quote(str(message_id)),
        headers={"Authorization": f"Bearer {key}",
                 "User-Agent": "Docwise/1.0 (+https://docwise.shiptek.space)"})
    try:
        with urllib.request.urlopen(req, timeout=_timeout()) as r:
            out = json.loads(r.read().decode() or "{}")
    except Exception as exc:
        detail = _sanitize(getattr(exc, "reason", "") or str(exc), key)
        log.warning("delivery check failed id=%s: %s:%s",
                    message_id, type(exc).__name__, detail)
        return {"id": message_id, "delivery": None,
                "reason": type(exc).__name__}
    event = out.get("last_event") or out.get("status")
    if _last.get("id") == message_id:
        _last.update(delivery=event, delivery_ts=time.time())
    log.info("delivery status id=%s last_event=%s to=%s",
             message_id, event, out.get("to"))
    return {"id": message_id, "delivery": event,
            "to": out.get("to"), "created_at": out.get("created_at")}


def _watch_delivery(message_id: str, delays=(5, 15, 30)):
    for delay in delays:
        time.sleep(delay)
        event = check_delivery(message_id).get("delivery")
        if event in _TERMINAL_EVENTS:
            return
    log.warning("delivery still unconfirmed id=%s last_event=%s",
                message_id, _last.get("delivery"))


def _maybe_watch_delivery(message_id) -> None:
    if not message_id:
        return
    if os.environ.get("RESEND_DELIVERY_CHECK", "").lower() not in (
            "1", "on", "true", "yes"):
        return
    threading.Thread(target=_watch_delivery, args=(message_id,),
                     daemon=True, name="docwise-mail-delivery").start()


def send_email(to: str, subject: str, text: str,
               html: Optional[str] = None) -> dict:
    key = os.environ.get("RESEND_API_KEY")
    sender = os.environ.get("RESEND_FROM_EMAIL")
    if not key or not sender:
        log.warning("mail not sent to %s (%s): not_configured "
                    "(RESEND_API_KEY set=%s, RESEND_FROM_EMAIL set=%s)",
                    to, subject, bool(key), bool(sender))
        return _record({"sent": False, "reason": "not_configured"})
    payload = {"from": sender, "to": [to], "subject": subject,
               "text": text}
    if html:
        payload["html"] = html
    req = urllib.request.Request(
        BASE + "/emails", data=json.dumps(payload).encode(),
        # Explicit UA required: Resend sits behind Cloudflare, which
        # 403s (error 1010) the default Python-urllib user-agent.
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json",
                 "User-Agent": "Docwise/1.0 (+https://docwise.shiptek.space)"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            out = json.loads(r.read().decode() or "{}")
        log.info("mail sent to %s (%s) id=%s key_fp=%s", to, subject,
                 out.get("id"), key_fingerprint(key))
        result = _record({"sent": True, "id": out.get("id")})
        _maybe_watch_delivery(out.get("id"))
        return result
    except urllib.error.HTTPError as exc:
        # Surface Resend's error name/message — discarding the body
        # made live failures invisible (only a generic UI message).
        name = message = ""
        try:
            body = json.loads(exc.read().decode() or "{}")
            name = _sanitize(body.get("name"), key)
            message = _sanitize(body.get("message"), key)
        except Exception:
            pass
        detail = ":".join(x for x in (name, message) if x)
        reason = f"HTTPError:{exc.code}" + (f":{detail}" if detail
                                            else "")
        log.warning("mail FAILED to %s (%s): %s key_fp=%s from=%s",
                    to, subject, reason, key_fingerprint(key), sender)
        return _record({"sent": False, "reason": reason})
    except Exception as exc:  # never break account creation
        detail = _sanitize(getattr(exc, "reason", "") or str(exc), key)
        reason = type(exc).__name__ + (f":{detail}" if detail else "")
        log.warning("mail FAILED to %s (%s): %s key_fp=%s from=%s",
                    to, subject, reason, key_fingerprint(key), sender)
        return _record({"sent": False, "reason": reason})


def _app_url() -> str:
    return os.environ.get("DOCWISE_APP_URL",
                          "https://docwise.shiptek.space").rstrip("/")


def send_verification_email(email: str, name: str, token: str) -> dict:
    link = (f"{_app_url()}/verify-email?"
            f"{urllib.parse.urlencode({'token': token})}")
    greeting = f"Hi {name}," if name else "Hi,"
    # Subject proven live 31 Dec 2026: "Verify your Docwise account"
    # (and Verify/Confirm variants) were accepted by Resend but never
    # delivered to Gmail, while "Welcome to Docwise" delivered in
    # seconds from the same key/sender. Keep this subject.
    subject = "Welcome to Docwise"
    text = (f"{greeting}\n\nWelcome to Docwise. Confirm this email "
            f"address to activate your account:\n\n{link}\n\n"
            "The link expires in 24 hours. If you did not create a "
            "Docwise account, ignore this email.\n\n— Docwise")
    html = (f"<p>{_html.escape(greeting)}</p><p>Welcome to Docwise. "
            f"Confirm this email address to activate your account:</p>"
            f"<p><a href=\"{_html.escape(link, quote=True)}\">"
            f"Verify my email</a></p><p>The link expires in 24 hours. "
            f"If you did not create a Docwise account, ignore this "
            f"email.</p><p>— Docwise</p>")
    return send_email(email, subject, text)  # text-only: HTML anchor to verify link was accepted but never delivered (31 Dec 2026)


def send_password_reset_email(email: str, name: str, token: str) -> dict:
    link = (f"{_app_url()}/reset-password?"
            f"{urllib.parse.urlencode({'token': token})}")
    greeting = f"Hi {name}," if name else "Hi,"
    subject = "Reset your Docwise password"
    text = (f"{greeting}\n\nReset your Docwise password here:\n\n"
            f"{link}\n\nThe link expires in 1 hour. If you did not "
            "request this, ignore this email — your password is "
            "unchanged.\n\n— Docwise")
    html = (f"<p>{_html.escape(greeting)}</p><p>Reset your Docwise "
            f"password here:</p><p><a href=\""
            f"{_html.escape(link, quote=True)}\">Reset my password</a>"
            f"</p><p>The link expires in 1 hour. If you did not "
            f"request this, ignore this email — your password is "
            f"unchanged.</p><p>— Docwise</p>")
    return send_email(email, subject, text)  # text-only: HTML anchor to verify link was accepted but never delivered (31 Dec 2026)


def send_account_exists_email(email: str) -> dict:
    """Sent when someone signs up with an already-registered email, so
    the signup response can stay identical either way (no enumeration
    leak) while the real owner still gets useful guidance."""
    subject = "You already have a Docwise account"
    text = (f"Hi,\n\nSomeone tried to create a Docwise account with "
            f"this email address, but an account already exists.\n\n"
            f"Log in: {_app_url()}/login\n"
            f"Forgot your password? {_app_url()}/forgot-password\n\n"
            "If this was not you, ignore this email.\n\n— Docwise")
    html = (f"<p>Hi,</p><p>Someone tried to create a Docwise account "
            f"with this email address, but an account already exists."
            f"</p><p><a href=\"{_app_url()}/login\">Log in</a> · "
            f"<a href=\"{_app_url()}/forgot-password\">Forgot your "
            f"password?</a></p><p>If this was not you, ignore this "
            f"email.</p><p>— Docwise</p>")
    return send_email(email, subject, text)  # text-only: HTML anchor to verify link was accepted but never delivered (31 Dec 2026)


def send_account_created(email: str, role: str) -> dict:
    app_url = _app_url()
    subject = "Welcome to Docwise — your account is ready"
    text = (f"Hi,\n\nYour Docwise account ({email}, role: {role}) "
            f"has been created.\n\nLog in: {app_url}/login\n\n"
            "Upload a deck or report, share it, and viewers can ask "
            "questions answered with verified page citations.\n\n"
            "— Docwise")
    html = (f"<p>Hi,</p><p>Your Docwise account "
            f"(<strong>{_html.escape(email)}</strong>, role: {role}) "
            f"has been "
            f"created.</p><p><a href=\"{app_url}/login\">Log in to "
            f"Docwise</a></p><p>Upload a deck or report, share it, "
            f"and viewers can ask questions answered with verified "
            f"page citations.</p><p>— Docwise</p>")
    return send_email(email, subject, text)  # text-only: HTML anchor to verify link was accepted but never delivered (31 Dec 2026)
