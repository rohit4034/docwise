import json
import os
import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ["DOCWISE_EMBEDDINGS"] = "hashing"

from docwise import decision  # noqa: E402
from docwise.service import Service  # noqa: E402

ENV = {"NVIDIA_API_KEY": "test-key-not-real"}


def fake_response(answers):
    fake = mock.MagicMock()
    fake.__enter__.return_value.read.return_value = json.dumps(
        {"model": decision.MODEL, "answers": answers}).encode()
    return fake


class DecisionTest(unittest.TestCase):
    def test_decide_payload_and_parse(self):
        answers = {"safe": {"noul": 0.0311, "confidence": 0.9689,
                            "probabilities": {"true": 0.0311,
                                              "false": 0.9689}}}
        with mock.patch.dict(os.environ, ENV), \
                mock.patch("urllib.request.urlopen",
                           return_value=fake_response(answers)) as call:
            out = decision.decide(
                "state text",
                {"safe": decision._noul("Safe?", "yes", "no")})
        self.assertEqual(out["safe"]["prob"], 0.0311)
        req = call.call_args[0][0]
        self.assertTrue(req.full_url.endswith("/v1/systemone"))
        self.assertEqual(req.headers["Authorization"],
                         "Bearer test-key-not-real")
        body = json.loads(req.data)
        self.assertEqual(body["model"],
                         "nvidia/nemotron-3.5-decision-8b")
        self.assertEqual(body["questions"]["safe"]["type"], "noul")
        self.assertEqual(
            body["questions"]["safe"]["criteria"],
            {"true": "yes", "false": "no"})

    def test_no_key_fallback(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(decision.available())
            self.assertIsNone(decision.decide(
                "s", {"q": decision._noul("?", "y", "n")}))
            verdict = decision.judge_answer(
                "Raising?", "Raising $40M [Acme, p.1]", False,
                [{"title": "Acme", "page": 1}],
                ["Acme is raising $40 million."])
        self.assertEqual(verdict["source"], "deterministic_fallback")
        self.assertTrue(verdict["citations"][0]["supported"])
        self.assertFalse(verdict["should_abstain"]["value"])
        self.assertTrue(verdict["agrees_with_system"])
        self.assertTrue(verdict["advisory"])

    def test_disabled_via_env(self):
        with mock.patch.dict(os.environ,
                             {**ENV, "DOCWISE_DECISION": "off"}):
            self.assertFalse(decision.available())

    def test_http_error_fallback(self):
        with mock.patch.dict(os.environ, ENV), \
                mock.patch("urllib.request.urlopen",
                           side_effect=urllib.error.URLError("down")):
            verdict = decision.judge_answer(
                "Churn?", None, True, [], [])
        self.assertEqual(verdict["source"], "deterministic_fallback")
        self.assertTrue(verdict["should_abstain"]["value"])
        self.assertTrue(verdict["agrees_with_system"])

    def test_judge_answer_mocked_model(self):
        answers = {
            "citation_0_supported": {"noul": 0.97, "confidence": 0.97},
            "should_abstain": {"noul": 0.04, "confidence": 0.96}}
        with mock.patch.dict(os.environ, ENV), \
                mock.patch("urllib.request.urlopen",
                           return_value=fake_response(answers)):
            verdict = decision.judge_answer(
                "Raising?", "Raising $40M [Acme, p.1]", False,
                [{"title": "Acme", "page": 1}],
                ["Acme is raising $40 million."])
        self.assertEqual(verdict["source"], "nemotron-decision")
        self.assertEqual(verdict["citations"][0]["prob"], 0.97)
        self.assertTrue(verdict["agrees_with_system"])

    def test_judge_disagreement_is_advisory_only(self):
        # Model says unsupported + abstain; verdict records the
        # disagreement but carries no power to change the answer.
        answers = {
            "citation_0_supported": {"noul": 0.1, "confidence": 0.9},
            "should_abstain": {"noul": 0.9, "confidence": 0.9}}
        with mock.patch.dict(os.environ, ENV), \
                mock.patch("urllib.request.urlopen",
                           return_value=fake_response(answers)):
            verdict = decision.judge_answer(
                "Raising?", "Raising $40M [Acme, p.1]", False,
                [{"title": "Acme", "page": 1}], ["Unrelated text."])
        self.assertFalse(verdict["agrees_with_system"])
        self.assertEqual(verdict["authoritative"],
                         "deterministic_citation_verification")

    def test_intent_mocked_and_fallback(self):
        signals = [{"viewer": "a@x.com", "views": 5, "seconds": 900,
                    "forwards": 2, "intent_score": 9.0},
                   {"viewer": "b@x.com", "views": 1, "seconds": 5,
                    "forwards": 0, "intent_score": 1.79}]
        answers = {"viewer_0_high_intent": {"noul": 0.93,
                                            "confidence": 0.93},
                   "viewer_1_high_intent": {"noul": 0.08,
                                            "confidence": 0.92}}
        with mock.patch.dict(os.environ, ENV), \
                mock.patch("urllib.request.urlopen",
                           return_value=fake_response(answers)):
            out = decision.judge_intent(signals, "Acme deck")
        self.assertTrue(out[0]["high_intent"])
        self.assertFalse(out[1]["high_intent"])
        with mock.patch.dict(os.environ, {}, clear=True):
            out = decision.judge_intent(signals, "Acme deck")
        self.assertEqual(out[0]["source"], "deterministic_fallback")
        self.assertTrue(out[0]["high_intent"])   # score 9 >> alert 4
        self.assertFalse(out[1]["high_intent"])

    def test_service_ask_attaches_and_logs_decision(self):
        svc = Service(data_file=None)
        svc.ingest("demo", "Acme", text=(
            "--- PAGE 1 ---\n# Overview\nAcme is raising $40 million "
            "in its Series B round to expand warehouse automation.\n"
            "--- PAGE 2 ---\n# Traction\nAcme revenue reached "
            "$12 million in 2025 with 140 paying customers."))
        with mock.patch.dict(os.environ, {}, clear=True):
            res = svc.ask("demo", "How much is Acme raising?")
        self.assertFalse(res["abstained"])
        self.assertIn("decision", res)
        self.assertEqual(res["decision"]["source"],
                         "deterministic_fallback")
        self.assertEqual(len(svc.decision_log), 1)
        self.assertTrue(svc.decision_log[0]["agrees_with_system"])

    def test_service_signals_carry_decision(self):
        svc = Service(data_file=None)
        doc = svc.ingest("demo", "Acme",
                         text="# Deck\nAcme revenue is $12 million.")
        token = svc.share("demo", doc["doc_id"])["token"]
        svc.store.record_view(token, "vc@example.com", seconds=600,
                              forwarded=True)
        with mock.patch.dict(os.environ, {}, clear=True):
            sig = svc.signals("demo", doc["doc_id"])
        self.assertEqual(sig[0]["viewer"], "vc@example.com")
        self.assertIn("decision", sig[0])
        self.assertTrue(sig[0]["decision"]["high_intent"])


if __name__ == "__main__":
    unittest.main()
