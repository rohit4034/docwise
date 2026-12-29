"""Docwise v4 platform: rooms, audit, analytics, API keys, webhooks,
usage limits, summaries. Pure helpers; Service owns persistence."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
import urllib.request
from collections import Counter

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


def dispatch_webhook(url: str, event: str, payload: dict,
                     sender=None, timeout: float = 5.0) -> dict:
    body = json.dumps({"event": event, "data": payload,
                       "ts": time.time()}).encode()
    if sender is not None:  # test injection
        return sender(url, body)
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json",
                                 "User-Agent": "Docwise-Webhook/4"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return {"ok": 200 <= r.status < 300, "status": r.status}
    except Exception as e:  # recorded, never breaks the request path
        return {"ok": False, "error": str(e)[:200]}
