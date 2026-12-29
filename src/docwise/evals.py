"""Eval harness: accuracy, citation correctness, abstention, grader calibration.

Discipline (from the SendNow JD, and good practice generally):
- Model-graded evals are easy to fool, so the grader is calibrated against
  hand labels and agreement is reported, not assumed.
- Hard cases (abstentions, cross-tenant bait, terse queries) are a separate
  set a human reviews on every significant change.
- Every run emits a before/after-ready report: baseline numbers first,
  then the same table after a change. Ship only when numbers hold.
"""
from __future__ import annotations

import json
import os
from typing import List

from .answer import ask
from .core import Store, tokens

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "..", "samples")
EVALS = os.path.join(os.path.dirname(__file__), "..", "..", "evals")


def build_demo_store() -> Store:
    store = Store()
    with open(os.path.join(SAMPLES, "acme_pitch.md")) as f:
        store.ingest("tenant-acme", "Acme Robotics — Series B", text=f.read())
    with open(os.path.join(SAMPLES, "beta_acquisition.md")) as f:
        store.ingest("tenant-acme", "Project Beta — CIM", text=f.read())
    with open(os.path.join(SAMPLES, "other_tenant_secret.md")) as f:
        store.ingest("tenant-zebra", "Zebra Health — Internal", text=f.read())
    return store


def load_labelled() -> List[dict]:
    with open(os.path.join(EVALS, "labelled.jsonl")) as f:
        return [json.loads(line) for line in f if line.strip()]


def model_grader(answer: str, expect: str) -> bool:
    """Grader stub: token-overlap judge. Production slot: LLM grader with
    a written rubric. Calibration below measures how much to trust it."""
    if not answer or not expect:
        return False
    exp = set(tokens(expect)) | {expect.lower()}
    return expect.lower() in answer.lower() or len(exp & set(tokens(answer))) >= max(1, len(exp) - 1)


def run_evals(store: Store = None, tenant_id: str = "tenant-acme") -> dict:
    store = store or build_demo_store()
    rows = load_labelled()
    n_answerable = n_correct = n_cited = n_cite_correct = 0
    n_abstain_expected = n_abstain_correct = 0
    grader_agree = 0
    failures = []
    for row in rows:
        res = ask(store, tenant_id, row["q"])
        if row["expect"] is None:
            n_abstain_expected += 1
            ok = res["abstained"]
            n_abstain_correct += int(ok)
            grader_ok = ok
        else:
            n_answerable += 1
            ok = (not res["abstained"]) and row["expect"].lower() in (res["answer"] or "").lower()
            n_correct += int(ok)
            if res["citations"]:
                n_cited += 1
                cite_ok = any(c["page"] == row["page"] and c["title"] == row["doc"]
                              for c in res["citations"])
                n_cite_correct += int(cite_ok)
            else:
                cite_ok = False
            grader_ok = model_grader(res["answer"] or "", row["expect"]) == ok
            if ok and not cite_ok:
                failures.append({"q": row["q"], "why": "correct answer, wrong citation"})
        grader_agree += int(grader_ok)
        if not ok:
            failures.append({"q": row["q"], "why": "abstained" if res["abstained"] else "wrong answer",
                             "got": res["answer"]})
    return {
        "total": len(rows),
        "answerable": n_answerable,
        "accuracy": round(n_correct / n_answerable, 3) if n_answerable else None,
        "citation_coverage": round(n_cited / n_answerable, 3) if n_answerable else None,
        "citation_correctness": round(n_cite_correct / n_cited, 3) if n_cited else None,
        "abstention_expected": n_abstain_expected,
        "abstention_correct": n_abstain_correct,
        "grader_agreement_with_human": round(grader_agree / len(rows), 3),
        "failures": failures,
        "costs": store.costs.summary(),
    }


def format_report(metrics: dict, label: str = "baseline") -> str:
    lines = [f"## Eval report — {label}", "",
             f"| metric | value |", f"|---|---|",
             f"| questions | {metrics['total']} ({metrics['answerable']} answerable) |",
             f"| answer accuracy | {metrics['accuracy']} |",
             f"| citation coverage | {metrics['citation_coverage']} |",
             f"| citation correctness | {metrics['citation_correctness']} |",
             f"| abstention | {metrics['abstention_correct']}/{metrics['abstention_expected']} |",
             f"| grader agreement vs human labels | {metrics['grader_agreement_with_human']} |",
             f"| costs | {metrics['costs']} |", ""]
    if metrics["failures"]:
        lines.append("Failures (read these, not only the scores):")
        lines += [f"- {f['q']} — {f['why']}" for f in metrics["failures"]]
    else:
        lines.append("No failures in this set. Hard cases still reviewed by a human.")
    return "\n".join(lines)
