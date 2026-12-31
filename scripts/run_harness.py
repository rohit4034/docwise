#!/usr/bin/env python3
"""One-command Docwise eval harness.

  PYTHONPATH=src python3 scripts/run_harness.py
  PYTHONPATH=src python3 scripts/run_harness.py --gate
  PYTHONPATH=src python3 scripts/run_harness.py --golden evals/golden_real_doc.jsonl
  PYTHONPATH=src python3 scripts/run_harness.py --judge nim --skip-promptfoo

Runs, in order:
1. Deterministic golden metrics vs evals/thresholds.json (existing gate).
2. DeepEval metrics (faithfulness, supported-claims G-Eval, answer
   relevancy, contextual precision/recall) vs evals/harness_thresholds.json.
   Judge: NIM/OpenAI LLM when a key is configured, else the
   deterministic no-key judge — the report names which ran.
3. Promptfoo gate (npx promptfoo@0.128.0) with page-exact citation +
   abstention assertions, including static prompt-injection and
   cross-tenant cases.
4. Self-learning: failures/abstentions/grader disagreements are mined
   into the human review queue (deduped), failure clusters are
   computed, and threshold-calibration proposals are generated from
   history. Nothing is promoted or re-thresholded without approval.

Writes evals/reports/harness_<ts>.json + .md and
evals/reports/latest_harness.json/.md. --gate exits 1 on any failure.
"""
import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

from docwise.evals import (append_history, load_history, load_thresholds,  # noqa: E402
                           run_evals, save_report)
from docwise.harness import (ReviewQueue, build_store_for_rows,  # noqa: E402
                             cluster_failures, collect_case_results,
                             golden_rows_with_promoted, load_golden_file)

PROMPTFOO_VERSION = "0.128.0"


def run_promptfoo(out_path: str) -> dict:
    env = dict(os.environ)
    env.setdefault("PROMPTFOO_DISABLE_TELEMETRY", "1")
    env.setdefault("npm_config_cache",
                   os.path.expanduser("~/.cache/npm"))
    cmd = ["npx", "-y", f"promptfoo@{PROMPTFOO_VERSION}", "eval",
           "--no-cache", "--no-table", "-o", out_path]
    try:
        proc = subprocess.run(cmd, cwd=REPO, env=env, capture_output=True,
                              text=True, timeout=900)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"status": "not_run", "reason": f"{type(e).__name__}: {e}",
                "command": " ".join(cmd)}
    result = {"status": "ran", "version": PROMPTFOO_VERSION,
              "command": " ".join(cmd), "exit_code": proc.returncode,
              "report": os.path.relpath(out_path, REPO)}
    try:
        with open(out_path) as f:
            data = json.load(f)
        stats = data.get("results", {}).get("stats", {})
        result.update({
            "successes": stats.get("successes"),
            "failures": stats.get("failures"),
            "errors": stats.get("errors"),
            "total": (stats.get("successes") or 0) +
                     (stats.get("failures") or 0) +
                     (stats.get("errors") or 0)})
        rows = data.get("results", {}).get("results", [])
        result["failed_cases"] = [
            {"description": r.get("testCase", {}).get("description"),
             "reason": (r.get("gradingResult") or {}).get("reason")}
            for r in rows if not r.get("success")]
        total = result["total"] or 0
        result["pass_rate"] = (round(result["successes"] / total, 4)
                               if total else None)
    except (OSError, ValueError) as e:
        result.update(status="error",
                      reason=f"could not parse promptfoo report: {e}",
                      stderr_tail=proc.stderr[-2000:])
    return result


def deepeval_gate(deepeval_result: dict, thresholds: dict) -> dict:
    checks = []
    for name, floor in thresholds.get("deepeval_mean", {}).items():
        mean = deepeval_result["metrics"].get(name, {}).get("mean")
        checks.append({"metric": f"deepeval:{name}:mean", "value": mean,
                       "floor": floor,
                       "pass": mean is not None and mean >= floor})
    return {"pass": all(c["pass"] for c in checks), "checks": checks}


def format_harness_report(report: dict) -> str:
    d = report["deterministic"]
    lines = [f"# Docwise harness report — {report['run_id']}", "",
             f"Dataset: {report['dataset']} ({report['total_cases']} cases)"
             f" · gate: **{'PASS' if report['gate']['pass'] else 'FAIL'}**",
             "", "## Deterministic metrics vs thresholds", "",
             "| metric | value | floor | pass |", "|---|---|---|---|"]
    for c in d["gate"]["checks"]:
        lines.append(f"| {c['metric']} | {c['value']} | {c['floor']} | "
                     f"{'yes' if c['pass'] else 'NO'} |")
    lines += [f"| overall_pass_rate | {d['overall_pass_rate']} | — | — |",
              f"| accuracy | {d['accuracy']} | — | — |",
              f"| citation_precision | {d['citation_precision']} | — | — |",
              "", "## DeepEval", ""]
    de = report["deepeval"]
    if de.get("status") == "not_run":
        lines.append(f"Not run: {de['reason']}")
    else:
        lines += [f"deepeval {de['version']} · judge: {de['judge_kind']} "
                  f"({de['judge_model']})", f"_{de['judge_note']}_", "",
                  "| metric | n | mean | min | passed | threshold |",
                  "|---|---|---|---|---|---|"]
        for name, m in de["metrics"].items():
            lines.append(f"| {name} | {m['n']} | {m['mean']} | {m['min']} "
                         f"| {m['passed']}/{m['n']} | {m['threshold']} |")
        for name, m in de["metrics"].items():
            for f in m["failures"]:
                lines.append(f"- FAIL {name} [{f['id']}] {f['q']} — "
                             f"{f['score']} < {f['threshold']}")
    lines += ["", "## Promptfoo", ""]
    pf = report["promptfoo"]
    if pf.get("status") == "ran":
        lines.append(f"promptfoo {pf['version']}: {pf['successes']}/"
                     f"{pf['total']} passed, {pf['failures']} failed, "
                     f"{pf['errors']} errors (pass rate "
                     f"{pf['pass_rate']})")
        for f in pf.get("failed_cases", []):
            lines.append(f"- FAIL {f['description']} — {f['reason']}")
    else:
        lines.append(f"Not run: {pf.get('reason')}. Command: "
                     f"`{pf.get('command')}`")
    lines += ["", "## Failure clusters", ""]
    if report["failure_clusters"]:
        for cl in report["failure_clusters"]:
            lines.append(f"- [{cl['category']}/{cl['attribution']}] "
                         f"x{cl['count']} {cl['case_ids']} — "
                         f"{'; '.join(cl['examples'])}")
    else:
        lines.append("No failures or grader disagreements this run.")
    learn = report["learning"]
    lines += ["", "## What was learned this run", "",
              f"- New review-queue candidates: "
              f"{len(learn['new_candidates'])}"
              + (": " + ", ".join(c["id"] for c in learn["new_candidates"])
                 if learn["new_candidates"] else
                 " (failures, if any, already in golden/queue — deduped)"),
              f"- Pending candidates awaiting human review: "
              f"{learn['pending_candidates']}",
              f"- New threshold-calibration proposals: "
              f"{len(learn['new_threshold_proposals'])}"
              + (": " + ", ".join(
                  f"{p['metric']} {p['current_floor']}->{p['proposed_floor']}"
                  for p in learn["new_threshold_proposals"])
                 if learn["new_threshold_proposals"] else ""),
              f"- Pending threshold proposals: "
              f"{learn['pending_threshold_proposals']}",
              "- Nothing was promoted or re-thresholded automatically; "
              "approval happens in the review queue "
              "(GET /api/evals/review, docs/EVAL_HARNESS.md).",
              "", "## Gate", ""]
    for name, g in report["gate"]["parts"].items():
        lines.append(f"- {name}: "
                     f"{'PASS' if g['pass'] else 'FAIL' if g['pass'] is False else 'not run'}"
                     + (f" ({g['note']})" if g.get("note") else ""))
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--golden", default=None,
                    help="golden .jsonl (real-doc rows supported); "
                         "default golden_v2 + promoted")
    ap.add_argument("--judge", default="auto",
                    choices=["auto", "deterministic", "nim", "openai"])
    ap.add_argument("--skip-promptfoo", action="store_true")
    ap.add_argument("--skip-deepeval", action="store_true")
    ap.add_argument("--no-learn", action="store_true",
                    help="do not mine candidates/proposals this run")
    ap.add_argument("--gate", action="store_true")
    ap.add_argument("--write-latest", action="store_true",
                    help="also refresh evals/latest.json + history "
                         "(deterministic run)")
    args = ap.parse_args()

    run_id = time.strftime("harness-%Y%m%d-%H%M%S", time.gmtime())
    if args.golden:
        rows = load_golden_file(args.golden)
        dataset = os.path.basename(args.golden)
    else:
        rows = golden_rows_with_promoted()
        dataset = "golden_v2+promoted"
    store = build_store_for_rows(rows)

    deterministic = run_evals(store, dataset="golden_v2") \
        if not args.golden else None
    cases = collect_case_results(store, rows)
    if deterministic is None:
        # Real-doc / custom set: aggregate from cases, no golden_v2 floors.
        passed = sum(c["ok"] for c in cases)
        deterministic = {
            "dataset": dataset, "total": len(cases),
            "overall_pass_rate": round(passed / len(cases), 3)
            if cases else None,
            "accuracy": None, "citation_precision": None,
            "gate": {"pass": passed == len(cases), "checks": [],
                     "note": "custom golden set: all cases must pass"}}
    elif args.write_latest:
        save_report(deterministic)
        append_history(deterministic)

    with open(os.path.join(REPO, "evals", "harness_thresholds.json")) as f:
        harness_thresholds = json.load(f)

    if args.skip_deepeval:
        deepeval_result = {"status": "not_run",
                           "reason": "--skip-deepeval"}
        deepeval_part = {"pass": None, "note": "skipped"}
    else:
        try:
            from docwise.harness_deepeval import run_deepeval
            deepeval_result = run_deepeval(
                cases, prefer=args.judge,
                thresholds=harness_thresholds.get("deepeval_per_case"))
            deepeval_result["status"] = "ran"
            deepeval_part = deepeval_gate(deepeval_result,
                                          harness_thresholds)
        except ImportError as e:
            deepeval_result = {"status": "not_run",
                               "reason": f"deepeval not installed ({e}); "
                                         f"pip install -r "
                                         f"requirements-eval.txt"}
            deepeval_part = {"pass": None, "note": "not installed"}

    reports_dir = os.path.join(REPO, "evals", "reports")
    os.makedirs(reports_dir, exist_ok=True)
    if args.skip_promptfoo or args.golden:
        reason = ("--skip-promptfoo" if args.skip_promptfoo else
                  "custom golden set: generate tests first with "
                  "scripts/generate_promptfoo_tests.py --golden ...")
        promptfoo_result = {"status": "not_run", "reason": reason,
                            "command": f"npx promptfoo@{PROMPTFOO_VERSION} "
                                       f"eval --no-cache"}
        promptfoo_part = {"pass": None, "note": reason}
    else:
        promptfoo_result = run_promptfoo(
            os.path.join(reports_dir, "promptfoo.json"))
        floor = harness_thresholds.get("promptfoo_pass_rate", 1.0)
        promptfoo_part = {
            "pass": (promptfoo_result.get("pass_rate") is not None
                     and promptfoo_result["pass_rate"] >= floor),
            "note": f"pass_rate {promptfoo_result.get('pass_rate')} "
                    f"vs floor {floor}"}

    queue = ReviewQueue()
    if args.no_learn:
        new_candidates, new_proposals = [], []
    else:
        new_candidates = queue.mine_candidates(cases, run_id,
                                               golden_rows=rows)
        new_proposals = queue.propose_thresholds(
            load_history(limit=20), load_thresholds())
    queue_state = queue.list()
    learning = {
        "new_candidates": [{"id": c["id"], "category": c["category"],
                            "attribution": c["attribution"],
                            "reasons": c["reasons"]}
                           for c in new_candidates],
        "pending_candidates": sum(
            1 for c in queue_state["candidates"]
            if c["status"] == "pending"),
        "new_threshold_proposals": new_proposals,
        "pending_threshold_proposals": sum(
            1 for p in queue_state["threshold_proposals"]
            if p["status"] == "pending")}

    parts = {"deterministic": {"pass": deterministic["gate"]["pass"]},
             "deepeval": deepeval_part, "promptfoo": promptfoo_part}
    gate_pass = all(p["pass"] for p in parts.values()
                    if p["pass"] is not None)
    report = {
        "run_id": run_id, "ts": int(time.time()), "dataset": dataset,
        "total_cases": len(cases),
        "deterministic": {k: deterministic.get(k) for k in
                          ("dataset", "total", "overall_pass_rate",
                           "accuracy", "answer_exactness",
                           "retrieval_recall_at_5", "citation_precision",
                           "abstention_precision", "abstention_recall",
                           "grader_agreement_with_human", "categories",
                           "failures", "gate")},
        "deepeval": deepeval_result,
        "promptfoo": promptfoo_result,
        "failure_clusters": cluster_failures(cases),
        "learning": learning,
        "gate": {"pass": gate_pass, "parts": parts}}

    json_path = os.path.join(reports_dir, f"{run_id}.json")
    md_path = os.path.join(reports_dir, f"{run_id}.md")
    for path, content in (
            (json_path, json.dumps(report, indent=2, ensure_ascii=False)),
            (md_path, format_harness_report(report)),
            (os.path.join(reports_dir, "latest_harness.json"),
             json.dumps(report, indent=2, ensure_ascii=False)),
            (os.path.join(reports_dir, "latest_harness.md"),
             format_harness_report(report))):
        with open(path, "w") as f:
            f.write(content)
    queue.audit("harness", "harness_run", run_id,
                {"gate_pass": gate_pass, "dataset": dataset,
                 "new_candidates": len(new_candidates),
                 "new_threshold_proposals": len(new_proposals)})
    print(format_harness_report(report))
    print(f"Report: {os.path.relpath(md_path, REPO)} / "
          f"{os.path.relpath(json_path, REPO)}", file=sys.stderr)
    if args.gate and not gate_pass:
        print("HARNESS GATE: FAIL", file=sys.stderr)
        return 1
    if args.gate:
        print("HARNESS GATE: PASS", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
