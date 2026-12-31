"""Promptfoo Python provider: the system under test is Docwise itself.

call_api(prompt, options, context) -> {"output": <json string>} where
the JSON carries answer/abstained/citations so custom assertions can
check page-exact citations and abstention structurally, not by
substring luck. The demo corpus store is built once per worker.
Real-document rows: set DOCWISE_PROMPTFOO_GOLDEN to a golden .jsonl
with doc_file rows and those documents are ingested too.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from docwise.answer import ask  # noqa: E402
from docwise.evals import build_demo_store  # noqa: E402

_STORE = None


def _store():
    global _STORE
    if _STORE is None:
        golden = os.environ.get("DOCWISE_PROMPTFOO_GOLDEN")
        if golden:
            from docwise.harness import build_store_for_rows, load_golden_file
            _STORE = build_store_for_rows(load_golden_file(golden))
        else:
            _STORE = build_demo_store()
    return _STORE


def call_api(prompt, options, context):
    vars_ = (context or {}).get("vars", {})
    tenant = vars_.get("tenant") or "tenant-acme"
    question = vars_.get("question") or prompt
    res = ask(_store(), tenant, question)
    return {"output": json.dumps({
        "answer": res["answer"], "abstained": res["abstained"],
        "citations": [{"title": c["title"], "page": c["page"]}
                      for c in res["citations"]]})}
