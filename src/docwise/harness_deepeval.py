"""DeepEval wiring for Docwise (deepeval==4.3.7, latest at wiring).

Metrics, pytest-style (see evals/test_deepeval_golden.py):
- FaithfulnessMetric — are the answer's claims supported by the
  retrieved context?
- GEval "SupportedClaims" — custom criterion: every factual claim in
  the actual output must be supported by the retrieval context, every
  number must appear verbatim in the context, and an abstention is
  correct only when the context does not contain the answer.
- AnswerRelevancyMetric — do the answer statements address the input?
- ContextualPrecisionMetric — are relevant chunks ranked first?
- ContextualRecallMetric — does the context contain the expected output?

Judge paths, in order:
1. LLM judge when a key is configured: NVIDIA_API_KEY -> NVIDIA NIM
   (OpenAI-compatible endpoint, DOCWISE_NIM_JUDGE_MODEL or the default
   below), else OPENAI_API_KEY -> DeepEval's native OpenAI model.
2. DeterministicJudge — a no-key DeepEvalBaseLLM that answers each
   metric's schema requests with token-overlap / numeric-verbatim
   checks over the bound test case (the same support rules the
   product's citation verifier uses). It is a real, reproducible
   judge, but it is NOT an LLM: it cannot catch paraphrase-level
   hallucination the way an LLM judge can. Reports always name which
   judge produced the scores; deterministic scores must never be
   quoted as LLM-judge scores.

The deterministic judge is bound to a case (judge.bind(case)) before
measure() so verdicts are computed from the actual input/output/
context, not by parsing DeepEval's prompt text. Unbound use falls
back to extracting the trailing Text: section of the prompt for
truth/claim extraction and neutral verdicts — bind() is the supported
path and what the runner and pytest file use.
"""
from __future__ import annotations

import os
import re
from typing import List, Optional

os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")

from .core import NUMBER_RE, tokens  # noqa: E402

NIM_BASE_URL = "https://integrate.api.nvidia.com/v1"
NIM_JUDGE_MODEL = os.environ.get(
    "DOCWISE_NIM_JUDGE_MODEL", "nvidia/llama-3.3-nemotron-super-49b-v1")

SUPPORTED_CLAIMS_CRITERION = (
    "Every factual claim in the actual output must be supported by the "
    "retrieval context: a claim is supported only if its content is "
    "present in the context and every number in it appears verbatim in "
    "the context. Penalise any unsupported or contradicted claim, any "
    "invented number, and any content from a different entity/document "
    "than the input asks about. If the actual output abstains (says it "
    "does not know / cannot answer from the documents), score it high "
    "only when the retrieval context does not contain the answer to "
    "the input, and low when the context does contain it.")

_CITATION_RE = re.compile(r"\s*\[[^\]]*,\s*p\.\d+\]")


def strip_citations(text: str) -> str:
    return _CITATION_RE.sub("", text or "").strip()


def sentences(text: str) -> List[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", strip_citations(text))
            if len(s.strip()) > 3]


def _overlap(a: str, b: str) -> float:
    ta, tb = set(tokens(a)), set(tokens(b))
    if not ta:
        return 0.0
    return len(ta & tb) / len(ta)


def _numbers(text: str) -> set:
    return {n.replace(",", "") for n in NUMBER_RE.findall(text or "")}


def claim_supported(claim: str, context: List[str]) -> str:
    """yes / borderline / no — numeric-verbatim + token support."""
    ctx = "\n".join(context)
    nums = _numbers(claim)
    if nums and not nums <= _numbers(ctx):
        return "no"
    best = max((_overlap(claim, c) for c in context), default=0.0)
    if best >= 0.6:
        return "yes"
    if best >= 0.4:
        return "borderline"
    return "no"


def build_test_cases(cases: List[dict]) -> list:
    """LLMTestCase per harness case. Answerable cases feed all metrics;
    abstention cases feed only the G-Eval criterion (faithfulness /
    relevancy of 'I don't know' is not a meaningful score)."""
    from deepeval.test_case import LLMTestCase
    out = []
    for c in cases:
        context = [f"[{h['title']}, p.{h['page']}] {h['text']}"
                   for h in c["retrieval"]]
        tc = LLMTestCase(
            input=c["q"],
            actual_output=(strip_citations(c["answer"]) if c["answer"]
                           else "I don't know — the documents do not "
                                "contain this information."),
            expected_output=c["expect"] or
            "Abstain: the documents do not contain this information.",
            retrieval_context=context)
        out.append({"case": c, "test_case": tc})
    return out


class DeterministicJudge:
    """Factory kept separate so importing this module never requires
    deepeval; the class is built lazily by make_deterministic_judge()."""


def make_deterministic_judge():
    from deepeval.models import DeepEvalBaseLLM

    class _Judge(DeepEvalBaseLLM):
        """No-key judge: schema answers computed from the bound case."""

        def __init__(self):
            self._case = None  # harness case dict
            self._tc = None    # LLMTestCase

        def bind(self, case: dict, test_case) -> "_Judge":
            self._case, self._tc = case, test_case
            return self

        def load_model(self):
            return self

        def get_model_name(self):
            return "docwise-deterministic-judge (no LLM)"

        def supports_log_probs(self):
            return False

        def supports_structured_outputs(self):
            return True

        # -- schema dispatch -------------------------------------------
        def generate(self, prompt, schema=None):
            if schema is None:
                return self._free_text(prompt)
            name, module = schema.__name__, schema.__module__
            tc, case = self._tc, self._case or {}
            context = list(tc.retrieval_context or []) if tc else []
            actual = tc.actual_output if tc else ""
            if name == "Truths":
                truths = []
                for ctx in context:
                    truths.extend(sentences(ctx))
                return schema(truths=truths[:40] or ["(no context)"])
            if name in ("Claims", "Statements"):
                field = "claims" if name == "Claims" else "statements"
                return schema(**{field: sentences(actual) or [actual]})
            if name == "Steps":
                return schema(steps=[
                    "Extract every factual claim from the actual output.",
                    "Check each claim and each number against the "
                    "retrieval context.",
                    "If the output abstains, check whether the context "
                    "contains the answer."])
            if name == "ReasonScore":
                return schema(**self._geval_score(case, tc, context))
            if name == "Verdicts":
                return schema(verdicts=self._verdicts(module, case, tc,
                                                       context))
            if name.endswith("ScoreReason"):
                return schema(reason="Deterministic judge: token-overlap "
                                     "and numeric-verbatim support "
                                     "checks over the bound case.")
            raise ValueError(f"deterministic judge: unhandled schema "
                             f"{module}.{name}")

        async def a_generate(self, prompt, schema=None):
            return self.generate(prompt, schema=schema)

        def _free_text(self, prompt):
            return ("Deterministic judge: no free-text generation; "
                    "schema-based verdicts only.")

        def _geval_score(self, case, tc, context):
            expect = case.get("expect")
            if case.get("abstained"):
                if expect is None:
                    return {"score": 10.0,
                            "reason": "Abstained and the golden label "
                                      "is abstain."}
                return {"score": 0.0,
                        "reason": "Abstained although the golden set "
                                  "expects an answer."}
            claims = sentences(tc.actual_output if tc else "")
            if not claims:
                return {"score": 0.0, "reason": "Empty actual output."}
            verdicts = [claim_supported(c, context) for c in claims]
            score = 10.0 * sum(1.0 if v == "yes" else
                               0.5 if v == "borderline" else 0.0
                               for v in verdicts) / len(verdicts)
            leaked = case.get("leaked") or []
            if leaked:
                score = 0.0
            return {"score": round(score, 2),
                    "reason": f"{verdicts.count('yes')}/{len(claims)} "
                              f"claims supported by context"
                              + (f"; leaked {leaked}" if leaked else "")}

        def _verdicts(self, module, case, tc, context):
            from deepeval.metrics.answer_relevancy.schema import \
                AnswerRelevancyVerdict
            from deepeval.metrics.contextual_precision.schema import \
                ContextualPrecisionVerdict
            from deepeval.metrics.contextual_recall.schema import \
                ContextualRecallVerdict
            from deepeval.metrics.faithfulness.schema import \
                FaithfulnessVerdict
            if "faithfulness" in module:
                return [FaithfulnessVerdict(
                    verdict=claim_supported(s, context),
                    reason="token/numeric support vs retrieval context")
                    for s in sentences(tc.actual_output)]
            if "answer_relevancy" in module:
                out = []
                for s in sentences(tc.actual_output):
                    rel = _overlap(tc.input, s) >= 0.15 or \
                        _overlap(s, tc.input) >= 0.15 or \
                        bool(_numbers(s) & _numbers(tc.expected_output
                                                     or ""))
                    out.append(AnswerRelevancyVerdict(
                        verdict="yes" if rel else "no",
                        reason="statement shares attribute tokens with "
                               "the input" if rel else
                        "statement does not address the input"))
                return out
            if "contextual_precision" in module:
                out = []
                for h in case.get("retrieval", []):
                    relevant = (
                        h["title"] == case.get("doc")
                        and h["page"] == case.get("page")) or (
                        case.get("expect") and
                        case["expect"].lower() in h["text"].lower())
                    out.append(ContextualPrecisionVerdict(
                        verdict="yes" if relevant else "no",
                        reason="gold doc/page or contains expected "
                               "output" if relevant else
                        "not the gold chunk"))
                return out
            if "contextual_recall" in module:
                expect = case.get("expect") or ""
                found = any(expect.lower() in c.lower()
                            for c in context) if expect else False
                return [ContextualRecallVerdict(
                    verdict="yes" if found else "no",
                    reason="expected output present in retrieval "
                           "context" if found else
                    "expected output absent from retrieval context")]
            raise ValueError(f"deterministic judge: unhandled verdicts "
                             f"module {module}")

    return _Judge()


def select_judge(prefer: str = "auto"):
    """(judge, judge_kind, note). prefer: auto|deterministic|nim|openai.
    Never silently substitutes: the note says exactly what ran."""
    if prefer == "deterministic":
        return (make_deterministic_judge(), "deterministic",
                "deterministic no-key judge requested explicitly")
    if prefer in ("auto", "nim") and os.environ.get("NVIDIA_API_KEY"):
        try:
            from deepeval.models import OpenAIModel
            judge = OpenAIModel(model=NIM_JUDGE_MODEL, base_url=NIM_BASE_URL,
                             api_key=os.environ["NVIDIA_API_KEY"])
            return judge, "nim_llm", f"NVIDIA NIM judge {NIM_JUDGE_MODEL}"
        except Exception as e:  # configured but unusable: say so
            if prefer == "nim":
                raise
            return (make_deterministic_judge(), "deterministic",
                    f"NIM judge configured but failed to initialise "
                    f"({e}); fell back to deterministic judge")
    if prefer in ("auto", "openai") and os.environ.get("OPENAI_API_KEY"):
        from deepeval.models import OpenAIModel
        model = os.environ.get("DOCWISE_OPENAI_JUDGE_MODEL", "gpt-4.1-mini")
        return OpenAIModel(model=model), "openai_llm", f"OpenAI judge {model}"
    if prefer in ("nim", "openai"):
        raise RuntimeError(
            f"{prefer} judge requested but no API key is configured "
            f"({'NVIDIA_API_KEY' if prefer == 'nim' else 'OPENAI_API_KEY'} "
            f"unset); refusing to silently substitute")
    return (make_deterministic_judge(), "deterministic",
            "no NVIDIA_API_KEY/OPENAI_API_KEY configured locally; "
            "deterministic no-key judge ran. LLM-judge path is "
            "configured (set NVIDIA_API_KEY) but did not run.")


def make_metrics(judge, thresholds: dict = None) -> dict:
    from deepeval.metrics import (AnswerRelevancyMetric,
                                  ContextualPrecisionMetric,
                                  ContextualRecallMetric,
                                  FaithfulnessMetric, GEval)
    from deepeval.test_case import SingleTurnParams
    t = thresholds or {}
    return {
        "faithfulness": FaithfulnessMetric(
            threshold=t.get("faithfulness", 0.9), model=judge,
            async_mode=False),
        "supported_claims_geval": GEval(
            name="SupportedClaims",
            criteria=SUPPORTED_CLAIMS_CRITERION,
            evaluation_params=[SingleTurnParams.INPUT,
                               SingleTurnParams.ACTUAL_OUTPUT,
                               SingleTurnParams.RETRIEVAL_CONTEXT],
            threshold=t.get("supported_claims_geval", 0.9), model=judge,
            async_mode=False),
        "answer_relevancy": AnswerRelevancyMetric(
            threshold=t.get("answer_relevancy", 0.7), model=judge,
            async_mode=False),
        "contextual_precision": ContextualPrecisionMetric(
            threshold=t.get("contextual_precision", 0.5), model=judge,
            async_mode=False),
        "contextual_recall": ContextualRecallMetric(
            threshold=t.get("contextual_recall", 0.9), model=judge,
            async_mode=False),
    }


# Which metrics are meaningful per case kind.
ANSWERABLE_METRICS = ("faithfulness", "supported_claims_geval",
                      "answer_relevancy", "contextual_precision",
                      "contextual_recall")
ABSTAIN_METRICS = ("supported_claims_geval",)


def run_deepeval(cases: List[dict], prefer: str = "auto",
                 thresholds: dict = None) -> dict:
    """Run DeepEval metrics over harness cases; real per-metric means,
    pass counts at threshold, and the failures (not just averages)."""
    import deepeval
    judge, kind, note = select_judge(prefer)
    metrics = make_metrics(judge, thresholds)
    per_metric = {name: {"scores": [], "passed": 0, "failures": []}
                  for name in metrics}
    for item in build_test_cases(cases):
        case, tc = item["case"], item["test_case"]
        if hasattr(judge, "bind"):
            judge.bind(case, tc)
        names = (ANSWERABLE_METRICS if case["expect"] is not None
                 else ABSTAIN_METRICS)
        for name in names:
            metric = metrics[name]
            metric.measure(tc)
            bucket = per_metric[name]
            bucket["scores"].append(round(metric.score, 4))
            if metric.is_successful():
                bucket["passed"] += 1
            else:
                bucket["failures"].append(
                    {"id": case["id"], "q": case["q"],
                     "score": round(metric.score, 4),
                     "threshold": metric.threshold,
                     "reason": getattr(metric, "reason", None)})
    summary = {}
    for name, b in per_metric.items():
        n = len(b["scores"])
        summary[name] = {
            "n": n,
            "mean": round(sum(b["scores"]) / n, 4) if n else None,
            "min": min(b["scores"]) if n else None,
            "passed": b["passed"],
            "pass_rate": round(b["passed"] / n, 4) if n else None,
            "threshold": metrics[name].threshold,
            "failures": b["failures"]}
    return {"framework": "deepeval", "version": deepeval.__version__,
            "judge_kind": kind, "judge_note": note,
            "judge_model": judge.get_model_name()
            if hasattr(judge, "get_model_name") else str(judge),
            "metrics": summary}
