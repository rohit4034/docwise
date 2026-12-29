#!/usr/bin/env python3
"""Docwise eval runner + regression gate (CI-ready).

  PYTHONPATH=src python3 scripts/run_evals.py --gate
  PYTHONPATH=src python3 scripts/run_evals.py --gate --write-report --append-history
  PYTHONPATH=src python3 scripts/run_evals.py --embeddings hf --with-decision

Exit code 1 when --gate is set and any floored metric
(evals/thresholds.json) is below the bar. Deterministic hashing
embeddings by default so CI numbers are reproducible; --embeddings hf
measures the production embedding path. --with-decision additionally
calibrates the Nemotron Decision judge against human labels (needs
NVIDIA_API_KEY; advisory only, never gates).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from docwise.evals import (append_history, build_demo_store, format_report,
                           run_evals, save_report)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dataset", default="golden_v2",
                    choices=["golden_v2", "legacy"])
    ap.add_argument("--embeddings", default="hashing",
                    choices=["hashing", "hf"])
    ap.add_argument("--gate", action="store_true",
                    help="exit 1 if any metric is below its floor")
    ap.add_argument("--with-decision", action="store_true",
                    help="calibrate Nemotron Decision judge (needs key)")
    ap.add_argument("--write-report", action="store_true",
                    help="write evals/latest.json + evals/latest.md")
    ap.add_argument("--append-history", action="store_true",
                    help="append one summary line to evals/history.jsonl")
    ap.add_argument("--json", action="store_true",
                    help="print metrics JSON instead of markdown")
    args = ap.parse_args()

    store = build_demo_store(embedder=args.embeddings)
    metrics = run_evals(store, dataset=args.dataset,
                        with_decision=args.with_decision)
    if args.write_report:
        save_report(metrics)
    if args.append_history:
        append_history(metrics)
    print(json.dumps(metrics, indent=2, ensure_ascii=False) if args.json
          else format_report(metrics, args.dataset))
    if args.gate and metrics["gate"]["pass"] is False:
        print("\nREGRESSION GATE: FAIL", file=sys.stderr)
        return 1
    if args.gate:
        print("\nREGRESSION GATE: PASS", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
