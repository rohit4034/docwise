"""Docwise v4 platform: rooms, audit, analytics, API keys, webhooks,
usage limits, summaries. Pure helpers; Service owns persistence."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import re
import secrets
import time
import urllib.parse
import urllib.request
from collections import Counter

from .security import is_injection

# Daily limits per role (plan-ready: map role->plan later)
LIMITS = {
    "viewer": {"questions": 20, "uploads": 0},
    "user": {"questions": 200, "uploads": 50},
    "admin": {"questions": 2000, "uploads": 500},
    "super_admin": {"questions": 100000, "uploads": 10000},
}
WEBHOOK_EVENTS = ("doc.ready", "doc.deleted", "share.created",
                  "question.asked", "alert.intent")


def today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def new_api_key() -> tuple:
    raw = "dw_" + secrets.token_urlsafe(32)
    return raw, hashlib.sha256(raw.encode()).hexdigest()


def key_hash(raw: str) -> str:
    return hashlib.sha256((raw or "").encode()).hexdigest()


def summarise(chunks, title: str) -> tuple:
    """Extractive summary + suggested questions from top chunks.
    NIM summary is layered in Service when available; this always works."""
    sentences = []
    for c in chunks[:12]:
        for s in re.split(r"(?<=[.!?])\s+", c.text):
            s = s.strip()
            if is_injection(s):
                continue  # summaries never quote instruction-like text
            if 40 <= len(s) <= 240 and any(ch.isdigit() for ch in s):
                sentences.append((s, c.page))
            if len(sentences) >= 5:
                break
        if len(sentences) >= 5:
            break
    summary = " ".join(f"{s} [p.{p}]" for s, p in sentences) or \
        f"{title}: {len(chunks)} indexed sections."
    sections = []
    for c in chunks:
        if c.section and c.section not in sections:
            sections.append(c.section)
    questions = [f"What does the document say about {s.lower()}?"
                 for s in sections[:4]]
    questions += ["What are the key numbers in this document?",
                  "What are the main risks mentioned?"]
    return summary, questions[:6]


def intent_alerts(signals, threshold: float = 4.0) -> list:
    return [{"viewer": s["viewer"], "intent_score": s["intent_score"],
             "reason": "high engagement: views/time/forwards"}
            for s in signals if s["intent_score"] >= threshold]


def question_insights(log: list) -> dict:
    qs = [q["question"] for q in log]
    words = Counter()
    for q in qs:
        words.update(w for w in re.findall(r"[a-z]{4,}", q.lower())
                     if w not in ("what", "does", "document", "about",
                                  "this", "with", "from"))
    return {"total_questions": len(qs),
            "abstained": sum(1 for q in log if q.get("abstained")),
            "top_terms": words.most_common(10),
            "recent": log[-20:]}


def validate_webhook_url(url: str, require_resolve: bool = True) -> str:
    """SSRF guard: webhooks are server-side POSTs to user-supplied
    URLs, so private/loopback/link-local/reserved destinations (cloud
    metadata, Dokploy, the internal API) are refused. Hostnames are
    resolved and every resulting IP checked. Residual risk: DNS
    rebinding between check and connect (TOCTOU) — dispatch re-checks
    immediately before connecting and refuses redirects, which narrows
    but does not eliminate it; pinning resolved IPs is the full fix."""
    parsed = urllib.parse.urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("webhook url must be http(s) with a host")
    if parsed.username or parsed.password:
        raise ValueError("webhook url must not embed credentials")
    host = parsed.hostname.lower()
    if host in ("localhost",) or host.endswith((".local", ".internal")):
        raise ValueError("webhook url host is not allowed")
    try:
        infos = socket.getaddrinfo(host, parsed.port or
                                   (443 if parsed.scheme == "https"
                                    else 80), proto=socket.IPPROTO_TCP)
    except OSError:
        if require_resolve:
            raise ValueError("webhook url host does not resolve")
        return url  # creation-time only; dispatch re-checks strictly
    # Explicit internal ranges. ip.is_private also flags CGNAT and
    # benchmarking ranges that some resolvers return for public hosts,
    # which would false-positive legitimate webhooks.
    blocked = [ipaddress.ip_network(n) for n in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
        "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24",
        "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16",
        "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4",
        "240.0.0.0/4", "::1/128", "64:ff9b::/96", "100::/64",
        "2001:db8::/32", "fc00::/7", "fe80::/10", "ff00::/8")]
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_unspecified or any(ip in net for net in blocked):
            raise ValueError(
                "webhook url resolves to a non-public address")
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect to an internal address is SSRF too


def dispatch_webhook(url: str, event: str, payload: dict,
                     sender=None, timeout: float = 5.0) -> dict:
    body = json.dumps({"event": event, "data": payload,
                       "ts": time.time()}).encode()
    if sender is not None:  # test injection
        return sender(url, body)
    try:
        validate_webhook_url(url)  # re-check at dispatch time
    except ValueError as e:
        return {"ok": False, "error": str(e)[:200]}
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json",
                                 "User-Agent": "Docwise-Webhook/4"})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as r:
            return {"ok": 200 <= r.status < 300, "status": r.status}
    except Exception as e:  # recorded, never breaks the request path
        return {"ok": False, "error": str(e)[:200]}
