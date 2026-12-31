"""Self-learning harness: mining, dedupe, attribution, clustering,
review-queue verification/promotion, threshold proposals, audit trail,
real-document golden rows, DeepEval deterministic judge."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from docwise.evals import build_demo_store, load_golden  # noqa: E402
from docwise.harness import (ReviewQueue, build_store_for_rows,  # noqa: E402
                             candidate_hash, cluster_failures,
                             collect_case_results)


def _case(**over):
    base = {"id": "x1", "category": "answerable", "q": "Q?",
            "tenant": "tenant-acme", "expect": "$1", "doc": "D",
            "page": 1, "must_not_contain": [], "answer": None,
            "abstained": True, "citations": [], "retrieval": [],
            "gold_rank": None, "ok": False, "why": "abstained",
            "leaked": [], "grader_says_correct": False,
            "grader_disagrees": False, "attribution": "retrieval",
            "row": {"id": "x1", "category": "answerable", "q": "Q?",
                    "expect": "$1", "doc": "D", "page": 1}}
    base.update(over)
    return base


class TestMining(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.q = ReviewQueue(self.dir)

    def test_mines_failures_and_disagreements_deduped(self):
        cases = [_case(),
                 _case(id="x2", ok=True, why=None, attribution=None,
                       grader_disagrees=True,
                       row={"id": "x2", "category": "answerable",
                            "q": "Other?", "expect": "$2", "doc": "D",
                            "page": 2}),
                 _case(id="x3", ok=True, why=None, attribution=None,
                       row={"id": "x3", "category": "answerable",
                            "q": "Fine?", "expect": "$3", "doc": "D",
                            "page": 3})]
        added = self.q.mine_candidates(cases, "run-1", golden_rows=[])
        self.assertEqual(len(added), 2)
        self.assertEqual({c["attribution"] for c in added},
                         {"retrieval", "grader"})
        # Re-mining the same run adds nothing (hash dedupe).
        self.assertEqual(
            self.q.mine_candidates(cases, "run-2", golden_rows=[]), [])
        # A case already in the golden set dedupes away too.
        golden = [{"q": "New?", "expect": "$9", "doc": "D", "page": 1}]
        case = _case(id="x9", row=dict(golden[0], id="x9"))
        self.assertEqual(self.q.mine_candidates(
            [case], "run-3", golden_rows=golden), [])
        audit = self.q.audit_log()
        self.assertEqual([a["action"] for a in audit],
                         ["candidate_mined", "candidate_mined"])

    def test_candidate_hash_stable_and_sensitive(self):
        a = {"q": " What  is X? ", "expect": "$1", "doc": "D", "page": 1}
        b = {"q": "what is x?", "expect": "$1", "doc": "D", "page": 1}
        c = {"q": "what is x?", "expect": "$2", "doc": "D", "page": 1}
        self.assertEqual(candidate_hash(a), candidate_hash(b))
        self.assertNotEqual(candidate_hash(a), candidate_hash(c))

    def test_clustering(self):
        cases = [_case(id="a"), _case(id="b"),
                 _case(id="c", category="cross_tenant",
                       attribution="security", why="leaked")]
        clusters = cluster_failures(cases)
        by_key = {(c["category"], c["attribution"]): c for c in clusters}
        self.assertEqual(by_key[("answerable", "retrieval")]["count"], 2)
        self.assertEqual(by_key[("cross_tenant", "security")]["count"], 1)


class TestReviewDecisions(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.q = ReviewQueue(self.dir)
        self.store = build_demo_store()

    def _add(self, row):
        cand = self.q.add_candidate(row, {"reasons": ["test"]})
        self.assertIsNotNone(cand)
        return cand

    def test_approve_verifies_and_promotes(self):
        cand = self._add({"id": "real-1", "category": "answerable",
                          "q": "How much is Acme raising in its Series B?",
                          "expect": "$40 million",
                          "doc": "Acme Robotics — Series B", "page": 1})
        decided = self.q.decide_candidate(
            cand["id"], approve=True, actor="admin@test",
            reason="verified in deck", store=self.store)
        self.assertEqual(decided["status"], "promoted")
        with open(self.q.promoted_path) as f:
            promoted = [json.loads(l) for l in f if l.strip()]
        self.assertEqual(len(promoted), 1)
        self.assertEqual(promoted[0]["promoted_by"], "admin@test")
        # golden_v2 itself is never mutated by promotion.
        self.assertEqual(len(load_golden()), 74)
        actions = [a["action"] for a in self.q.audit_log()]
        self.assertIn("candidate_promoted", actions)
        with self.assertRaises(ValueError):
            self.q.decide_candidate(cand["id"], approve=True,
                                    actor="admin@test", store=self.store)

    def test_approve_with_wrong_expect_fails_verification(self):
        cand = self._add({"id": "bad-1", "category": "answerable",
                          "q": "How much is Acme raising?",
                          "expect": "$999 million",
                          "doc": "Acme Robotics — Series B", "page": 1})
        decided = self.q.decide_candidate(
            cand["id"], approve=True, actor="admin@test",
            store=self.store)
        self.assertEqual(decided["status"], "verification_failed")
        self.assertFalse(os.path.exists(self.q.promoted_path))

    def test_reject_and_abstain_candidate(self):
        cand = self._add({"id": "abs-1", "category": "unanswerable",
                          "q": "What is Acme churn rate in Europe?",
                          "expect": None, "doc": None, "page": None})
        decided = self.q.decide_candidate(
            cand["id"], approve=True, actor="admin@test",
            store=self.store)
        self.assertEqual(decided["status"], "promoted")
        cand2 = self._add({"id": "rej-1", "category": "answerable",
                           "q": "Nope?", "expect": "$1", "doc": "D",
                           "page": 1})
        decided2 = self.q.decide_candidate(
            cand2["id"], approve=False, actor="admin@test",
            reason="not a real question")
        self.assertEqual(decided2["status"], "rejected")


class TestThresholdProposals(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.q = ReviewQueue(self.dir)
        self.thresholds_path = os.path.join(self.dir, "thresholds.json")
        with open(self.thresholds_path, "w") as f:
            json.dump({"_comment": "base", "accuracy": 0.95,
                       "category:cross_tenant": 1.0}, f)

    def test_ratchet_up_proposal_and_apply(self):
        history = [{"accuracy": 1.0}, {"accuracy": 1.0},
                   {"accuracy": 0.99}]
        props = self.q.propose_thresholds(
            history, {"accuracy": 0.95, "category:cross_tenant": 1.0})
        self.assertEqual(len(props), 1)
        self.assertEqual(props[0]["proposed_floor"], 0.97)
        # Dedupe while pending.
        self.assertEqual(self.q.propose_thresholds(
            history, {"accuracy": 0.95}), [])
        decided = self.q.decide_threshold(
            props[0]["id"], approve=True, actor="admin@test",
            reason="held for 3 runs",
            thresholds_path=self.thresholds_path)
        self.assertEqual(decided["status"], "applied")
        with open(self.thresholds_path) as f:
            thresholds = json.load(f)
        self.assertEqual(thresholds["accuracy"], 0.97)
        self.assertIn("admin@test", thresholds["_comment"])
        self.assertIn("threshold_applied",
                      [a["action"] for a in self.q.audit_log()])

    def test_no_proposal_when_not_held_or_too_few_runs(self):
        self.assertEqual(self.q.propose_thresholds(
            [{"accuracy": 1.0}, {"accuracy": 0.96},
             {"accuracy": 1.0}], {"accuracy": 0.95}), [])
        self.assertEqual(self.q.propose_thresholds(
            [{"accuracy": 1.0}], {"accuracy": 0.95}), [])

    def test_security_floor_cannot_be_lowered(self):
        data = self.q._load()
        data["threshold_proposals"].append(
            {"id": "thr-evil", "metric": "category:cross_tenant",
             "current_floor": 1.0, "proposed_floor": 0.5,
             "status": "pending"})
        self.q._save(data)
        with self.assertRaises(ValueError):
            self.q.decide_threshold(
                "thr-evil", approve=True, actor="admin@test",
                thresholds_path=self.thresholds_path)


class TestRealDocRows(unittest.TestCase):
    def test_doc_text_row_runs_and_attributes(self):
        rows = [{"id": "rd1", "category": "real_doc",
                 "q": "What was Alphabet revenue in 2024?",
                 "expect": "$350 billion", "doc": "Alphabet 2024",
                 "page": 2,
                 "doc_text": "--- PAGE 1 ---\nAlphabet annual report.\n"
                             "--- PAGE 2 ---\nAlphabet revenue in 2024 "
                             "was $350 billion, up from prior year."},
                {"id": "rd2", "category": "real_doc",
                 "q": "What was Alphabet revenue in 2024?",
                 "expect": "$999 billion", "doc": "Alphabet 2024",
                 "page": 2}]
        store = build_store_for_rows(rows)
        cases = collect_case_results(store, rows)
        self.assertTrue(cases[0]["ok"], cases[0])
        self.assertFalse(cases[1]["ok"])
        self.assertIn(cases[1]["attribution"],
                      ("generation", "retrieval", "citation"))


class TestDeepEvalJudge(unittest.TestCase):
    def test_deterministic_judge_scores_and_names_itself(self):
        try:
            import deepeval  # noqa: F401
        except ImportError:
            self.skipTest("deepeval not installed "
                          "(requirements-eval.txt)")
        from docwise.harness_deepeval import run_deepeval
        rows = load_golden()[:6] + [r for r in load_golden()
                                    if r["expect"] is None][:2]
        store = build_store_for_rows(rows)
        cases = collect_case_results(store, rows)
        result = run_deepeval(cases, prefer="deterministic")
        self.assertEqual(result["judge_kind"], "deterministic")
        self.assertIn("no LLM", result["judge_model"])
        for name in ("faithfulness", "supported_claims_geval",
                     "answer_relevancy", "contextual_precision",
                     "contextual_recall"):
            self.assertGreater(result["metrics"][name]["n"], 0, name)
            self.assertIsNotNone(result["metrics"][name]["mean"], name)

    def test_llm_judge_refuses_silent_substitution(self):
        try:
            import deepeval  # noqa: F401
        except ImportError:
            self.skipTest("deepeval not installed")
        from docwise.harness_deepeval import select_judge
        saved = os.environ.pop("NVIDIA_API_KEY", None)
        try:
            with self.assertRaises(RuntimeError):
                select_judge("nim")
        finally:
            if saved is not None:
                os.environ["NVIDIA_API_KEY"] = saved


if __name__ == "__main__":
    unittest.main()
