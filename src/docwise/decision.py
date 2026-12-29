"""NVIDIA Nemotron 3.5 Decision 8B as Docwise's advisory grader layer.

The decision model is NOT a chat model: POST /v1/systemone takes a
`state` (evidence text) plus named yes/no (`noul`) questions with
true/false criteria, and returns P(yes) per question in
``answers.<name>.noul`` with a `confidence`. One forward pass, no
generated text to parse.

Uses in Docwise, all ADVISORY:
- citation judge: is each cited answer sentence supported by its chunk?
- abstention decision: should the system have abstained on this question?
- viewer intent: is this viewer showing high purchase/deal intent?

The deterministic citation verification in docwise.answer stays
authoritative: a sentence is shown only if it passes token-overlap +
number checks, regardless of what this model says. Decision output is
attached to results and logged so disagreements can be reviewed and
the grader calibrated against human labels before it ever gates.

Fallback: no NVIDIA_API_KEY, DOCWISE_DECISION=off, timeout, HTTP or
parse error -> every function returns deterministic values derived
from the existing signals, marked source="deterministic_fallback".
The product never hard-depends on the network.

Env: NVIDIA_API_KEY (never logged), NIM_DECISION_MODEL
(default nvidia/nemotron-3.5-decision-8b), NIM_DECISION_TIMEOUT,
DOCWISE_DECISION=off to disable.
"""
from __future__ import annotations

import json
import math
import os
import urllib.request
from typing import Dict, List, Optional, Sequence

BASE = os.environ.get("NIM_BASE_URL", "https://integrate.api.nvidia.com/v1")
MODEL = os.environ.get("NIM_DECISION_MODEL",
                       "nvidia/nemotron-3.5-decision-8b")
TIMEOUT = float(os.environ.get("NIM_DECISION_TIMEOUT", "8"))


def available() -> bool:
    return bool(os.environ.get("NVIDIA_API_KEY")) and \
        os.environ.get("DOCWISE_DECISION", "on").lower() != "off"


def _noul(instructions: str, true: str, false: str) -> dict:
    return {"type": "noul", "instructions": instructions,
            "criteria": {"true": true, "false": false}}


def decide(state: str, questions: Dict[str, dict]) -> Optional[Dict[str, dict]]:
    """One /v1/systemone call. Returns {name: {prob, confidence}}
    or None on any failure (caller falls back deterministically)."""
    if not available() or not questions:
        return None
    key = os.environ["NVIDIA_API_KEY"]
    payload = {"model": MODEL, "state": state, "questions": questions}
    req = urllib.request.Request(
        BASE + "/systemone", data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            out = json.loads(r.read().decode())
    except Exception:
        return None
    answers = out.get("answers") if isinstance(out, dict) else None
    if not isinstance(answers, dict):
        return None
    parsed = {}
    for name in questions:
        a = answers.get(name)
        if not isinstance(a, dict):
            continue
        prob = a.get("noul")
        if prob is None and isinstance(a.get("probabilities"), dict):
            prob = a["probabilities"].get("true")
        try:
            prob = float(prob)
        except (TypeError, ValueError):
            continue
        if not 0.0 <= prob <= 1.0:
            continue
        conf = a.get("confidence")
        try:
            conf = float(conf) if conf is not None else max(prob, 1 - prob)
        except (TypeError, ValueError):
            conf = max(prob, 1 - prob)
        parsed[name] = {"prob": round(prob, 4),
                        "confidence": round(conf, 4)}
    return parsed or None


def _fallback(prob: float) -> dict:
    return {"prob": round(prob, 4),
            "confidence": round(max(prob, 1 - prob), 4),
            "source": "deterministic_fallback"}


def judge_answer(question: str, answer: Optional[str], abstained: bool,
                 citations: Sequence[dict],
                 chunk_texts: Sequence[str]) -> dict:
    """Citation judge + abstention decision for one ask() result.

    citations/chunk_texts are parallel: the sentence shown and the
    chunk it cites. Deterministic verification already gated what is
    shown; this only scores agreement for logging/calibration."""
    questions: Dict[str, dict] = {}
    state_lines = [f"Question: {question}",
                   f"Answer shown: {answer or '(abstained - no answer)'}"]
    for i, (cit, text) in enumerate(zip(citations, chunk_texts)):
        state_lines.append(
            f"Citation {i}: [{cit.get('title', '')}, "
            f"p.{cit.get('page', '?')}] excerpt: {text[:1500]}")
        questions[f"citation_{i}_supported"] = _noul(
            f"Is the answer's claim cited to excerpt {i} fully "
            "supported by that excerpt, including every number?",
            "Every claim and number attributed to this excerpt "
            "appears in or follows directly from it.",
            "Some claim or number is absent from, or contradicted "
            "by, this excerpt.")
    questions["should_abstain"] = _noul(
        "Should the system abstain (show no answer) for this question "
        "given the excerpts?",
        "The excerpts do not contain enough evidence to answer.",
        "The excerpts contain enough evidence to answer with citations.")
    got = decide("\n".join(state_lines), questions)
    out = {"model": MODEL if got else None,
           "source": "nemotron-decision" if got
                     else "deterministic_fallback",
           "advisory": True,
           "authoritative": "deterministic_citation_verification",
           "citations": [], "should_abstain": None}
    for i in range(len(citations)):
        name = f"citation_{i}_supported"
        # Shown sentences passed deterministic verification by
        # construction, so the fallback probability is high, not 1:
        # overlap checks can pass a sentence a human would reject.
        entry = dict(got[name]) if got and name in got else _fallback(0.9)
        entry["supported"] = entry["prob"] >= 0.5
        out["citations"].append(entry)
    if got and "should_abstain" in got:
        out["should_abstain"] = dict(got["should_abstain"])
    else:
        out["should_abstain"] = _fallback(0.9 if abstained else 0.1)
    out["should_abstain"]["value"] = out["should_abstain"]["prob"] >= 0.5
    out["agrees_with_system"] = \
        out["should_abstain"]["value"] == bool(abstained) and \
        all(c["supported"] for c in out["citations"])
    return out


def _intent_fallback_prob(signal: dict) -> float:
    score = float(signal.get("intent_score", 0.0))
    return 1.0 / (1.0 + math.exp(-(score - 4.0)))  # 0.5 at alert line


def judge_intent(signals: Sequence[dict], doc_title: str = "") -> List[dict]:
    """High-intent probability per viewer signal (parallel list).
    One batched call for up to 20 viewers; deterministic logistic
    fallback on the existing intent_score otherwise."""
    signals = list(signals)
    if not signals:
        return []
    batch = signals[:20]
    lines = [f"Document: {doc_title or '(shared document)'}"]
    questions = {}
    for i, s in enumerate(batch):
        lines.append(
            f"Viewer {i}: {s.get('views', 0)} views, "
            f"{round(float(s.get('seconds', 0)), 1)} seconds total, "
            f"{s.get('forwards', 0)} forwards, deterministic intent "
            f"score {s.get('intent_score', 0)}.")
        questions[f"viewer_{i}_high_intent"] = _noul(
            f"Is viewer {i} showing high intent to act on this "
            "document (buy, invest, sign, reply)?",
            "Sustained/repeated engagement suggesting serious "
            "evaluation, e.g. long reading, revisits, forwards.",
            "Casual or accidental engagement: brief single view, "
            "no revisits or forwards.")
    got = decide("\n".join(lines), questions)
    out = []
    for i, s in enumerate(signals):
        name = f"viewer_{i}_high_intent"
        if got and name in got:
            entry = dict(got[name])
            entry["source"] = "nemotron-decision"
        else:
            entry = _fallback(_intent_fallback_prob(s))
        entry["high_intent"] = entry["prob"] >= 0.5
        out.append(entry)
    return out
