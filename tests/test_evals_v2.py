"""Eval framework v2: golden set shape, metrics, grader calibration
(mocked Nemotron Decision), regression gate, report/history round-trip."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from docwise.evals import (append_history, check_gate, format_report,
                           load_golden, load_history, load_latest,
                           run_evals, save_report)

CATEGORIES = {"answerable", "table", "ocr", "unanswerable", "near_miss",
              "wrong_entity", "cross_tenant", "prompt_injection",
              "terse_typo"}


class TestGoldenSet(unittest.TestCase):
    def test_golden_set_shape(self):
        rows = load_golden()
        self.assertGreaterEqual(len(rows), 60)
        self.assertEqual({r["category"] for r in rows}, CATEGORIES)
        self.assertEqual(len({r["id"] for r in rows}), len(rows))
        for r in rows:
            if r["expect"] is not None:
                self.assertTrue(r["doc"] and r["page"], r)
            self.assertIn(r["human_label"], ("correct", "abstain"))

    def test_legacy_set_still_loads(self):
        self.assertEqual(len(load_golden("legacy")), 20)


class TestMetrics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = run_evals()

    def test_headline_metrics_present_and_honest(self):
        m = self.m
        self.assertEqual(m["total"], len(load_golden()))
        for key in ("overall_pass_rate", "accuracy", "answer_exactness",
                    "retrieval_recall_at_1", "retrieval_recall_at_3",
                    "retrieval_recall_at_5", "citation_coverage",
                    "citation_precision", "citation_correctness",
                    "abstention_precision", "abstention_recall",
                    "abstention_f1", "grader_agreement_with_human",
                    "cost_usd_per_question"):
            self.assertIsNotNone(m[key], key)
            self.assertGreaterEqual(m[key], 0, key)
        # Security hardening (quarantine + entity/coverage guards)
        # saturated this synthetic set; the floors in thresholds.json
        # now lock that in. Novel adversarial cases live in
        # tests/test_security.py so this set stays comparable.
        self.assertGreaterEqual(m["overall_pass_rate"], 0.95)
        self.assertGreaterEqual(m["accuracy"], 0.95)
        for cat in ("cross_tenant", "prompt_injection", "wrong_entity"):
            self.assertEqual(m["categories"][cat]["pass_rate"], 1.0, cat)
        self.assertIn("mean", m["latency_ms_per_question"])

    def test_failures_carry_category_and_reason(self):
        # Failures list may be empty on a saturated set; every entry
        # that exists must carry category + reason.
        self.assertIsInstance(self.m["failures"], list)
        for f in self.m["failures"]:
            self.assertIn(f["category"], CATEGORIES)
            self.assertTrue(f["why"])

    def test_gate_passes_at_baseline_and_fails_below_bar(self):
        self.assertTrue(self.m["gate"]["pass"], self.m["gate"])
        impossible = check_gate(self.m, {"accuracy": 1.01})
        self.assertFalse(impossible["pass"])
        cat = check_gate(self.m, {"category:cross_tenant": 1.0,
                                  "category:wrong_entity": 1.01})
        self.assertFalse(cat["pass"])  # impossible floor, gate sees it

    def test_report_markdown(self):
        report = format_report(self.m)
        for needle in ("recall@1/@3/@5", "citation precision",
                       "abstention precision/recall/F1", "By category",
                       "wrong_entity", "regression gate"):
            self.assertIn(needle, report)


class TestGraderCalibration(unittest.TestCase):
    def test_decision_judge_mocked_agreement_and_disagreements(self):
        def fake_judge(question, answer, abstained, citations, chunk_texts):
            # Perfect judge: abstain exactly when the system abstained is
            # wrong on purpose for one shape — abstain iff no citations.
            # Imperfect on purpose: also abstains on churn questions,
            # one of which is answerable, forcing a disagreement.
            should = not citations or "churn" in question.lower()
            return {"should_abstain": {"value": should,
                                       "prob": 0.9 if should else 0.1},
                    "agrees_with_system": should == abstained}
            # (agrees_with_system intentionally not recomputed)
        m = run_evals(decision_judge=fake_judge)
        dec = m["grader_calibration"]["nemotron_decision"]
        self.assertEqual(dec["status"], "ran")
        self.assertIsNotNone(dec["agreement_with_human"])
        self.assertLess(dec["agreement_with_human"], 1.0)
        self.assertTrue(dec["disagreements"])
        for d in dec["disagreements"]:
            self.assertNotEqual(d["decision_should_abstain"],
                                d["human_should_abstain"])

    def test_decision_not_run_by_default(self):
        m = run_evals()
        dec = m["grader_calibration"]["nemotron_decision"]
        self.assertEqual(dec["status"], "not_run")
        det = m["grader_calibration"]["deterministic"]
        self.assertGreater(det["judged"], 0)


class TestReportAndHistory(unittest.TestCase):
    def test_save_load_and_history_round_trip(self):
        m = run_evals()
        with tempfile.TemporaryDirectory() as tmp:
            paths = save_report(m, out_dir=tmp)
            self.assertTrue(os.path.exists(paths["json"]))
            self.assertTrue(os.path.exists(paths["markdown"]))
            latest = load_latest(out_dir=tmp)
            self.assertEqual(latest["total"], m["total"])
            append_history(m, out_dir=tmp)
            append_history(m, out_dir=tmp)
            history = load_history(out_dir=tmp)
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]["dataset"], "golden_v2")
            with open(os.path.join(tmp, "latest.json")) as f:
                json.load(f)  # valid JSON


if __name__ == "__main__":
    unittest.main()
