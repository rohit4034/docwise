#!/usr/bin/env python3
"""Demo: cited Q&A, abstention, sharing, viewer signals, costs."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from docwise import ask
from docwise.evals import build_demo_store, format_report, run_evals

store = build_demo_store()
for q in ["How much is Acme raising in its Series B?",
          "What was Beta logo churn in 2025?",
          "What is Acme churn rate?",
          "What is Zebra Health revenue?"]:
    res = ask(store, "tenant-acme", q)
    print(f"Q: {q}\nA: {res['answer'] or 'ABSTAINED — documents do not support an answer.'}\n")

doc = next(iter(store.docs["tenant-acme"].values()))
token = store.share("tenant-acme", doc.doc_id)
store.record_view(token, "partner@fund.example", 420, forwarded=True)
store.record_view(token, "partner@fund.example", 180)
store.record_view(token, "analyst@fund.example", 45)
print("Viewer signals:", store.viewer_signals("tenant-acme", doc.doc_id))
print()
print(format_report(run_evals(store)))
