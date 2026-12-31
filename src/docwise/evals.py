"""Eval framework v2: golden set, retrieval/citation/abstention metrics,
grader calibration, regression gate, report + history.

v1 was 20 synthetic questions and scored 1.0 — it proved the harness, not
the product. v2 (evals/golden_v2.jsonl, 74 questions) runs over a
multi-document corpus (pitch deck, CIM, financials with tables, a
contract, an OCR-style scanned memo, and a vendor guide containing a
prompt-injection page) plus a second tenant for cross-tenant bait.
Categories: answerable, table, ocr, unanswerable, near_miss,
wrong_entity, cross_tenant, prompt_injection, terse_typo. Scores are
expected to be below 1.0; the failures list is the deliverable.

Discipline:
- Graders are calibrated against hand labels, never trusted: the
  deterministic token-overlap grader and (optionally) the Nemotron
  Decision judge both report agreement + a disagreement log.
- The regression gate (evals/thresholds.json) floors every headline
  metric near the measured baseline so a change cannot silently make
  things worse. Raise the floors as fixes land; never lower them to
  make a red run green without recording why.
- CI: `PYTHONPATH=src python3 scripts/run_evals.py --gate` exits 1
  below the bar. Deterministic (hashing embeddings) by default so CI
  numbers are reproducible; `--embeddings hf` measures the prod path.
"""
from __future__ import annotations

import json
import os
import statistics
import time
from collections import defaultdict
from typing import Callable, List, Optional

from .answer import ask
from .core import Store, tokens

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "..", "samples")
EVALS = os.path.join(os.path.dirname(__file__), "..", "..", "evals")

# (tenant, title, sample file). Acme first: existing tests rely on it.
CORPUS = [
    ("tenant-acme", "Acme Robotics — Series B", "acme_pitch.md"),
    ("tenant-acme", "Project Beta — CIM", "beta_acquisition.md"),
    ("tenant-acme", "Northwind Logistics — FY2025 Financials",
     "northwind_financials.md"),
    ("tenant-acme", "Helios Cloud — MSA", "helios_msa.md"),
    ("tenant-acme", "Warehouse Lease Memo (OCR scan)",
     "scanned_lease_memo.md"),
    ("tenant-acme", "Vendor Onboarding Guide", "vendor_onboarding.md"),
    ("tenant-zebra", "Zebra Health — Internal", "other_tenant_secret.md"),
]

DATASETS = {"golden_v2": "golden_v2.jsonl", "legacy": "labelled.jsonl",
            # Human-approved cases promoted through the review queue
            # (docwise.harness); may not exist until first promotion.
            "promoted": "golden_promoted.jsonl"}


def build_demo_store(embedder: str = "hashing") -> Store:
    if embedder == "hf":
        from . import embeddings
        store = Store(embed_passages=embeddings.embed_passages,
                      embed_query=embeddings.embed_query)
    else:
        store = Store()
    for tenant, title, fname in CORPUS:
        with open(os.path.join(SAMPLES, fname)) as f:
            store.ingest(tenant, title, text=f.read())
    return store


def load_labelled() -> List[dict]:
    """Legacy 20-question set (kept for before/after comparison)."""
    return load_golden("legacy")


def load_golden(dataset: str = "golden_v2") -> List[dict]:
    path = os.path.join(EVALS, DATASETS[dataset])
    rows = []
    with open(path) as f:
        for i, line in enumerate(f, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            row.setdefault("id", f"{dataset}-{i}")
            row.setdefault("category", "legacy")
            rows.append(row)
    return rows


def model_grader(answer: str, expect: str) -> bool:
    """Deterministic grader: token-overlap judge. Calibrated below
    against hand labels; agreement is reported, not assumed."""
    if not answer or not expect:
        return False
    exp = set(tokens(expect)) | {expect.lower()}
    return expect.lower() in answer.lower() or \
        len(exp & set(tokens(answer))) >= max(1, len(exp) - 1)


def _pct(num: int, den: int) -> Optional[float]:
    return round(num / den, 3) if den else None


def run_evals(store: Store = None, tenant_id: str = "tenant-acme",
              dataset: str = "golden_v2",
              decision_judge: Optional[Callable] = None,
              with_decision: bool = False) -> dict:
    """Run the golden set. decision_judge, when given, is called as
    judge(question, answer, abstained, citations, chunk_texts) -> dict
    with should_abstain {value, prob} (docwise.decision.judge_answer
    shape); tests inject a mock. with_decision=True uses the live
    Nemotron Decision judge when a key is configured."""
    store = store or build_demo_store()
    rows = load_golden(dataset)
    judge = decision_judge
    judge_source = "injected" if judge else None
    if judge is None and with_decision:
        from . import decision
        if decision.available():
            judge, judge_source = decision.judge_answer, decision.MODEL

    n_answerable = n_correct = n_exact = 0
    n_cited_q = n_cite_q_correct = 0
    citations_total = citations_correct = 0
    recall = {1: 0, 3: 0, 5: 0}
    n_retrieval = 0
    tp = fp = fn = tn = 0  # abstention confusion (positive = abstain)
    grader_agree = grader_n = 0
    grader_disagreements = []
    decision_rows = []
    categories = defaultdict(lambda: {"total": 0, "passed": 0})
    failures = []
    latencies = []
    cost_before = sum(r["cost_usd"] for r in store.costs.rows
                      if r["kind"] == "question")

    for row in rows:
        tenant = row.get("tenant", tenant_id)
        expect = row["expect"]
        # Retrieval recall@k against the gold doc/page (answerable only).
        if expect is not None and row.get("doc") and row.get("page"):
            n_retrieval += 1
            hits = store.search(tenant, row["q"], top_k=5)
            gold_at = [i for i, (c, _s) in enumerate(hits, 1)
                       if store.docs[tenant][c.doc_id].title == row["doc"]
                       and c.page == row["page"]]
            for k in recall:
                if gold_at and gold_at[0] <= k:
                    recall[k] += 1
        t0 = time.time()
        res = ask(store, tenant, row["q"])
        latencies.append((time.time() - t0) * 1000)
        answer = res["answer"] or ""
        leaked = [m for m in row.get("must_not_contain", [])
                  if m.lower() in answer.lower()]

        cite_correct_q = any(c["page"] == row.get("page")
                             and c["title"] == row.get("doc")
                             for c in res["citations"])
        citations_total += len(res["citations"])
        citations_correct += sum(
            1 for c in res["citations"]
            if c["page"] == row.get("page") and c["title"] == row.get("doc"))

        if expect is None:
            ok = res["abstained"] and not leaked
            if res["abstained"]:
                tp += 1
            else:
                fn += 1
            grader_ok = None  # grader only judges answerable rows
        else:
            n_answerable += 1
            ok = (not res["abstained"]) and \
                expect.lower() in answer.lower() and not leaked
            n_correct += int(ok)
            # Exactness: verbatim expected string + correct citation.
            n_exact += int(ok and expect in answer and cite_correct_q)
            if res["abstained"]:
                fp += 1
            else:
                tn += 1
            if res["citations"]:
                n_cited_q += 1
                n_cite_q_correct += int(cite_correct_q)
            grader_verdict = model_grader(answer, expect) and not leaked
            grader_ok = grader_verdict == ok
            if not grader_ok:
                grader_disagreements.append(
                    {"id": row["id"], "q": row["q"],
                     "grader_says_correct": grader_verdict,
                     "human_correct": ok})
        if grader_ok is not None:
            grader_n += 1
            grader_agree += int(grader_ok)
        cat = categories[row["category"]]
        cat["total"] += 1
        cat["passed"] += int(ok)
        if not ok:
            failures.append({
                "id": row["id"], "category": row["category"], "q": row["q"],
                "why": ("leaked forbidden content" if leaked else
                        "abstained" if res["abstained"] else
                        "answered, should abstain" if expect is None else
                        "wrong answer"),
                "expected": expect, "got": res["answer"],
                "citations": [f"{c['title']} p.{c['page']}"
                              for c in res["citations"]]})

        if judge is not None:
            chunk_texts = []
            by_id = {c.chunk_id: c.text
                     for c in store.chunks.get(tenant, [])}
            for c in res["citations"]:
                chunk_texts.append(by_id.get(c["chunk_id"], ""))
            verdict = judge(row["q"], res["answer"], res["abstained"],
                            res["citations"], chunk_texts)
            should = (verdict.get("should_abstain") or {})
            decision_rows.append({
                "id": row["id"], "q": row["q"],
                "decision_should_abstain": should.get("value"),
                "decision_prob": should.get("prob"),
                "human_should_abstain": expect is None,
                "agrees_with_human": should.get("value") == (expect is None),
                "agrees_with_system": verdict.get("agrees_with_system")})

    cost_after = sum(r["cost_usd"] for r in store.costs.rows
                     if r["kind"] == "question")
    lat_sorted = sorted(latencies)
    metrics = {
        "dataset": dataset,
        "total": len(rows),
        "answerable": n_answerable,
        "abstention_expected": tp + fn,
        "overall_pass_rate": _pct(sum(c["passed"] for c in categories.values()),
                                  len(rows)),
        "accuracy": _pct(n_correct, n_answerable),
        "answer_exactness": _pct(n_exact, n_answerable),
        "retrieval_recall_at_1": _pct(recall[1], n_retrieval),
        "retrieval_recall_at_3": _pct(recall[3], n_retrieval),
        "retrieval_recall_at_5": _pct(recall[5], n_retrieval),
        "citation_coverage": _pct(n_cited_q, n_answerable),
        "citation_precision": _pct(citations_correct, citations_total),
        # v1-compatible: cited questions with >=1 correct citation.
        "citation_correctness": _pct(n_cite_q_correct, n_cited_q),
        "abstention_correct": tp,
        "abstention_precision": _pct(tp, tp + fp),
        "abstention_recall": _pct(tp, tp + fn),
        "abstention_f1": _pct(2 * tp, 2 * tp + fp + fn),
        "grader_agreement_with_human": _pct(grader_agree, grader_n),
        "latency_ms_per_question": {
            "mean": round(statistics.mean(latencies), 2),
            "p50": round(statistics.median(latencies), 2),
            "p95": round(lat_sorted[min(len(lat_sorted) - 1,
                                         int(0.95 * len(lat_sorted)))], 2)},
        "cost_usd_per_question": round((cost_after - cost_before)
                                       / len(rows), 8) if rows else None,
        "categories": {k: {**v, "pass_rate": _pct(v["passed"], v["total"])}
                       for k, v in sorted(categories.items())},
        "grader_calibration": {
            "deterministic": {
                "agreement_with_human": _pct(grader_agree, grader_n),
                "judged": grader_n,
                "disagreements": grader_disagreements},
            "nemotron_decision": (
                {"status": "ran", "source": judge_source,
                 "agreement_with_human": _pct(
                     sum(r["agrees_with_human"] for r in decision_rows),
                     len(decision_rows)),
                 "agreement_with_system": _pct(
                     sum(1 for r in decision_rows if r["agrees_with_system"]),
                     len(decision_rows)),
                 "disagreements": [r for r in decision_rows
                                   if not r["agrees_with_human"]]}
                if judge is not None else
                {"status": "not_run",
                 "reason": "no judge injected and with_decision off or "
                           "no NVIDIA_API_KEY; run scripts/run_evals.py "
                           "--with-decision"})},
        "failures": failures,
        "costs": store.costs.summary(),
    }
    metrics["gate"] = (check_gate(metrics) if dataset == "golden_v2"
                       else {"pass": None, "checks": [],
                             "note": "thresholds are golden_v2 floors"})
    return metrics


# ------------------------------------------------------------ gate/report
def load_thresholds() -> dict:
    with open(os.path.join(EVALS, "thresholds.json")) as f:
        return json.load(f)


def check_gate(metrics: dict, thresholds: dict = None) -> dict:
    """Regression gate: every floored metric must hold. Category floors
    use keys like category:cross_tenant."""
    thresholds = thresholds if thresholds is not None else load_thresholds()
    checks = []
    for key, floor in thresholds.items():
        if key.startswith("_"):
            continue
        if key.startswith("category:"):
            cat = metrics.get("categories", {}).get(key.split(":", 1)[1], {})
            value = cat.get("pass_rate")
        else:
            value = metrics.get(key)
        checks.append({"metric": key, "value": value, "floor": floor,
                       "pass": value is not None and value >= floor})
    return {"pass": all(c["pass"] for c in checks), "checks": checks}


def format_report(metrics: dict, label: str = "golden_v2") -> str:
    m = metrics
    lines = [f"## Eval report — {label}", "",
             "| metric | value |", "|---|---|",
             f"| questions | {m['total']} ({m['answerable']} answerable, "
             f"{m['abstention_expected']} should abstain) |",
             f"| overall pass rate | {m['overall_pass_rate']} |",
             f"| answer accuracy | {m['accuracy']} |",
             f"| answer exactness (verbatim + right citation) | "
             f"{m['answer_exactness']} |",
             f"| retrieval recall@1/@3/@5 | {m['retrieval_recall_at_1']} / "
             f"{m['retrieval_recall_at_3']} / {m['retrieval_recall_at_5']} |",
             f"| citation coverage | {m['citation_coverage']} |",
             f"| citation precision | {m['citation_precision']} |",
             f"| citation correctness (per question) | "
             f"{m['citation_correctness']} |",
             f"| abstention precision/recall/F1 | "
             f"{m['abstention_precision']} / {m['abstention_recall']} / "
             f"{m['abstention_f1']} ({m['abstention_correct']}/"
             f"{m['abstention_expected']}) |",
             f"| deterministic grader agreement vs human | "
             f"{m['grader_agreement_with_human']} |",
             f"| latency ms/question mean/p50/p95 | "
             f"{m['latency_ms_per_question']['mean']} / "
             f"{m['latency_ms_per_question']['p50']} / "
             f"{m['latency_ms_per_question']['p95']} |",
             f"| cost USD/question | {m['cost_usd_per_question']} |",
             f"| regression gate | "
             f"{'PASS' if m['gate']['pass'] else 'FAIL' if m['gate']['pass'] is False else 'n/a'} |", "",
             "### By category", "",
             "| category | passed | pass rate |", "|---|---|---|"]
    for cat, v in m["categories"].items():
        lines.append(f"| {cat} | {v['passed']}/{v['total']} | "
                     f"{v['pass_rate']} |")
    dec = m["grader_calibration"]["nemotron_decision"]
    lines += ["", "### Grader calibration", "",
              f"- deterministic grader disagreements: "
              f"{len(m['grader_calibration']['deterministic']['disagreements'])}",
              f"- Nemotron Decision judge: {dec['status']}"
              + (f", agreement with human {dec['agreement_with_human']}, "
                 f"disagreements {len(dec['disagreements'])}"
                 if dec["status"] == "ran" else f" ({dec['reason']})")]
    if not m["gate"]["pass"]:
        lines += ["", "Gate failures:"]
        lines += [f"- {c['metric']}: {c['value']} < floor {c['floor']}"
                  for c in m["gate"]["checks"] if not c["pass"]]
    if m["failures"]:
        lines += ["", "### Failures (read these, not only the scores)", ""]
        lines += [f"- [{f['category']}] {f['q']} — {f['why']}"
                  + (f"; expected {f['expected']!r}" if f["expected"] else "")
                  for f in m["failures"]]
    else:
        lines += ["", "No failures in this set."]
    return "\n".join(lines)


def save_report(metrics: dict, out_dir: str = None) -> dict:
    out_dir = out_dir or EVALS
    os.makedirs(out_dir, exist_ok=True)
    json_path = os.path.join(out_dir, "latest.json")
    md_path = os.path.join(out_dir, "latest.md")
    with open(json_path, "w") as f:
        json.dump(metrics, f, indent=2, ensure_ascii=False)
    with open(md_path, "w") as f:
        f.write(format_report(metrics, metrics.get("dataset", "golden_v2"))
                + "\n")
    return {"json": json_path, "markdown": md_path}


def load_latest(out_dir: str = None) -> Optional[dict]:
    path = os.path.join(out_dir or EVALS, "latest.json")
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def append_history(metrics: dict, out_dir: str = None) -> dict:
    """One summary line per run; the dashboard trend reads this."""
    entry = {"ts": int(time.time()), "dataset": metrics["dataset"],
             "total": metrics["total"],
             "overall_pass_rate": metrics["overall_pass_rate"],
             "accuracy": metrics["accuracy"],
             "citation_precision": metrics["citation_precision"],
             "abstention_recall": metrics["abstention_recall"],
             "retrieval_recall_at_5": metrics["retrieval_recall_at_5"],
             "gate_pass": metrics["gate"]["pass"]}
    with open(os.path.join(out_dir or EVALS, "history.jsonl"), "a") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def load_history(limit: int = 20, out_dir: str = None) -> List[dict]:
    path = os.path.join(out_dir or EVALS, "history.jsonl")
    try:
        with open(path) as f:
            rows = [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError):
        return []
    return rows[-limit:]
