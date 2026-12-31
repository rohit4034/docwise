"""DeepEval pytest suite over the golden set (deepeval==4.3.7).

  PYTHONPATH=src python -m pytest evals/test_deepeval_golden.py -q
  PYTHONPATH=src deepeval test run evals/test_deepeval_golden.py

Judge: NIM/OpenAI LLM when a key is configured, else the deterministic
no-key judge (src/docwise/harness_deepeval.py) — the fixture prints
which judge ran; deterministic scores are not LLM-judge scores.
Thresholds come from evals/harness_thresholds.json (per-case floors).
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from docwise.harness import (build_store_for_rows,  # noqa: E402
                             collect_case_results,
                             golden_rows_with_promoted)
from docwise.harness_deepeval import (ABSTAIN_METRICS,  # noqa: E402
                                      ANSWERABLE_METRICS,
                                      build_test_cases, make_metrics,
                                      select_judge)

with open(os.path.join(os.path.dirname(__file__),
                       "harness_thresholds.json")) as f:
    THRESHOLDS = json.load(f)["deepeval_per_case"]


@pytest.fixture(scope="module")
def harness():
    rows = golden_rows_with_promoted()
    store = build_store_for_rows(rows)
    cases = collect_case_results(store, rows)
    judge, kind, note = select_judge(
        os.environ.get("DOCWISE_EVAL_JUDGE", "auto"))
    print(f"\nDeepEval judge: {kind} — {note}")
    return {"items": build_test_cases(cases), "judge": judge,
            "metrics": make_metrics(judge, THRESHOLDS)}


_ROWS = golden_rows_with_promoted()

# Known finding (2026-12-31 harness run): typo questions g069/g074 get
# correct answers padded with extra sentences that do not address the
# question, so per-case answer_relevancy fails (0.33/0.50 < 0.7) while
# the mean gate passes. strict=True so fixing answer padding turns
# this into a loud XPASS instead of a silently stale marker.
_KNOWN_RELEVANCY = {"g069", "g074"}


def _param(index, row):
    marks = [pytest.mark.xfail(
        strict=True,
        reason="answer padding: extra sentences fail per-case "
               "answer_relevancy (see docs/EVAL_HARNESS.md)")] \
        if row["id"] in _KNOWN_RELEVANCY else []
    return pytest.param(index, id=row["id"], marks=marks)


@pytest.mark.parametrize("index", [_param(i, r) for i, r in enumerate(_ROWS)])
def test_golden_case_deepeval(harness, index):
    """One pytest case per golden row, promoted cases included."""
    item = harness["items"][index]
    case, tc = item["case"], item["test_case"]
    judge = harness["judge"]
    if hasattr(judge, "bind"):
        judge.bind(case, tc)
    names = (ANSWERABLE_METRICS if case["expect"] is not None
             else ABSTAIN_METRICS)
    failures = []
    for name in names:
        metric = harness["metrics"][name]
        metric.measure(tc)
        if not metric.is_successful():
            failures.append(f"{name}={metric.score:.3f} < "
                            f"{metric.threshold} ({case['q']})")
    assert not failures, "; ".join(failures)
