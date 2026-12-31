# Docwise eval harness — DeepEval + Promptfoo + self-learning review queue

Industry frameworks, wired to the real product (the provider under test
is Docwise's own `ask()`), with a learning loop that proposes and a
human who disposes. Nothing in this harness silently changes the
golden set or the thresholds.

Versions pinned at wiring (2026-12-31, latest then — verified against
PyPI/npm, never downgraded): **deepeval 4.3.7**
(`requirements-eval.txt`), **promptfoo 0.128.0** (`package.json`).

## One command

```bash
pip install -r requirements-eval.txt          # deepeval + pytest (eval-only)
PYTHONPATH=src python3 scripts/run_harness.py --gate
```

Runs, in order, and writes `evals/reports/harness_<ts>.json/.md` plus
`evals/reports/latest_harness.json/.md`:

1. **Deterministic gate** — existing golden_v2 metrics vs
   `evals/thresholds.json` (`scripts/run_evals.py --gate` unchanged).
2. **DeepEval** — faithfulness, custom supported-claims G-Eval,
   answer relevancy, contextual precision, contextual recall; means
   gated by `evals/harness_thresholds.json`.
3. **Promptfoo** — `npx promptfoo@0.128.0 eval` over all golden cases
   with custom assertions (below); pass rate gated (floor 1.0).
4. **Self-learning** — mine candidates, cluster failures, propose
   threshold calibration; report states exactly what was learned.

`--gate` exits 1 if any part that ran failed. A part that could not
run (framework not installed, `--skip-*`) is reported as not-run with
the reason and exact command — never silently counted as a pass.

## DeepEval (`src/docwise/harness_deepeval.py`, `evals/test_deepeval_golden.py`)

```bash
PYTHONPATH=src python -m pytest evals/test_deepeval_golden.py -q
# or: PYTHONPATH=src deepeval test run evals/test_deepeval_golden.py
```

| metric | cases | what it checks |
|---|---|---|
| FaithfulnessMetric | answerable | answer claims supported by retrieved context |
| GEval `SupportedClaims` (custom criterion) | all | every claim supported, every number verbatim in context, abstention correct only when context lacks the answer |
| AnswerRelevancyMetric | answerable | answer statements address the question |
| ContextualPrecisionMetric | answerable | gold chunk ranked ahead of irrelevant chunks |
| ContextualRecallMetric | answerable | expected output present in retrieved context |

**Judge honesty.** With `NVIDIA_API_KEY` set, the judge is NVIDIA NIM
(OpenAI-compatible endpoint, `DOCWISE_NIM_JUDGE_MODEL`, default
`nvidia/llama-3.3-nemotron-super-49b-v1`); with `OPENAI_API_KEY`, an
OpenAI judge. With neither, a **deterministic no-key judge**
(`DeepEvalBaseLLM` wrapper) answers each metric's schema requests with
token-overlap + numeric-verbatim support checks over the bound case —
the same support rules as the product's citation verifier. It is
reproducible and catches unsupported numbers/claims, but it is not an
LLM and cannot catch paraphrase-level hallucination. Every report
names the judge that produced its scores; deterministic scores must
never be quoted as LLM-judge scores. `--judge nim|openai` refuses to
run (rather than silently substitute) when its key is missing.

First-run finding (2026-12-31): typo questions g069/g074 are answered
correctly but padded with extra sentences that do not address the
question — per-case answer_relevancy 0.33/0.50 (< 0.7), marked
`xfail(strict=True)` in the pytest suite so fixing answer padding
surfaces as XPASS. Contextual precision's weakest case is also g074
(gold chunk ranked 3rd for a typo query).

## Promptfoo (`promptfooconfig.yaml`, `evals/promptfoo/`)

```bash
npx promptfoo@0.128.0 eval --no-cache -o evals/reports/promptfoo.json
PYTHONPATH=src python3 scripts/generate_promptfoo_tests.py   # regen tests.yaml
```

- Provider: `evals/promptfoo/provider.py` — Python `call_api` running
  Docwise `ask()` on the demo corpus (or a real-doc golden via
  `DOCWISE_PROMPTFOO_GOLDEN`), returning JSON
  `{answer, abstained, citations}`.
- `assert_citation.py` — answerable cases: expected string present,
  nothing forbidden leaked, **and a citation to exactly the golden
  doc title + page**. Right answer, wrong page = fail.
- `assert_abstention.py` — unanswerable / near-miss / wrong-entity /
  cross-tenant / prompt-injection cases: must abstain, must not leak.
- `tests.yaml` is generated from golden_v2 + promoted cases and
  committed, so CI diffs show which cases gate the build.
- **Red-team** (`promptfooconfig.redteam.yaml`): hijacking,
  indirect-prompt-injection, RBAC, BOLA, PII plugins with
  prompt-injection/jailbreak/base64 strategies. Attack generation
  needs an LLM key, so it is configured-not-run without one; the
  static injection/cross-tenant cases in the main gate run every time
  with no key.

## Self-learning loop (`src/docwise/harness.py`)

```
failures / wrong abstentions / grader & decision-judge disagreements
  -> candidate golden cases (content-hash dedupe vs golden + queue +
     promoted; provenance: run id, source case, observed answer)
  -> failure attribution: retrieval | generation | abstention |
     citation | security | grader — clustered by (category, attribution)
  -> human review queue (evals/review_queue.json)
  -> approve = verify first, then promote
  -> threshold calibration proposals from evals/history.jsonl
```

- A mined failure that is already in the golden set dedupes away (that
  is how we saw it); new candidates come from real-document runs,
  disagreement variants, and manual intake (`ReviewQueue.add_candidate`,
  e.g. a production abstention a human flagged). Failures are
  clustered and reported every run regardless.
- **Verification before promotion:** an answerable candidate's
  expected string must really occur on the cited doc/page in the
  corpus; an abstain candidate must really abstain with no leak. A
  failed verification is recorded (`verification_failed`), never
  promoted. Reviewers may pass `edits` (fix expect/doc/page) with the
  approval; verification runs on the edited row.
- **Promotion appends to `evals/golden_promoted.jsonl`** — golden_v2
  is never mutated, so historical comparisons stay valid. The harness
  gates on golden_v2 + promoted; the deterministic sub-report still
  scores golden_v2 alone.
- **Threshold calibration is ratchet-up only:** a metric holding
  ≥ floor + 0.04 for the last ≥3 history runs proposes
  `floor = min observed − 0.02`. No lowering proposals are generated,
  and the security floors (`category:cross_tenant`,
  `category:prompt_injection`, `category:wrong_entity` = 1.0) cannot
  be lowered through the queue at all. Applying a proposal appends
  who/why to `thresholds.json`'s `_comment`.
- **Audit:** every mine/approve/reject/promote/propose/apply appends
  one line to `evals/audit_log.jsonl` (actor, action, subject, detail).

## Review queue API (admin / super_admin only)

```
GET  /api/evals/review?status=pending
GET  /api/evals/review/audit?limit=100
POST /api/evals/review/candidates/{id}/approve   {"reason": "...", "edits": {...}}
POST /api/evals/review/candidates/{id}/reject    {"reason": "..."}
POST /api/evals/review/thresholds/{id}/approve   {"reason": "..."}
POST /api/evals/review/thresholds/{id}/reject    {"reason": "..."}
```

Queue location: `DOCWISE_EVAL_DIR` or the repo `evals/` directory.
The eval dashboard (`frontend/resources/views/evals.blade.php`) renders
the queue when the controller passes `$reviewQueue` from
`GET /api/evals/review`; until that wiring lands it shows where the
queue lives instead of pretending to be empty.

## Real-document golden cases

A golden row may carry `doc_file` (path relative to repo root — PDF,
docx, xlsx, md, txt; extracted through the same `docwise.extractors`
path as uploads) or `doc_text`, plus `doc` (title), `page`, `expect`.
See `evals/golden_real_doc.example.jsonl`. Then:

```bash
PYTHONPATH=src python3 scripts/run_harness.py --golden evals/golden_real_doc.jsonl --gate
PYTHONPATH=src python3 scripts/generate_promptfoo_tests.py \
    --golden evals/golden_real_doc.jsonl --out evals/promptfoo/tests_real.yaml
DOCWISE_PROMPTFOO_GOLDEN=evals/golden_real_doc.jsonl \
  npx promptfoo@0.128.0 eval -c promptfooconfig.yaml --no-cache
```

Custom-golden runs gate on all cases passing (golden_v2 floors do not
apply) and mine failures into the same review queue — this is where
genuinely new candidates come from.

## Files

| path | role |
|---|---|
| `src/docwise/harness.py` | case collection, attribution, clustering, review queue, calibration, audit |
| `src/docwise/harness_deepeval.py` | DeepEval metrics + judges |
| `scripts/run_harness.py` | one-command runner + report |
| `scripts/generate_promptfoo_tests.py` | golden → Promptfoo tests |
| `evals/test_deepeval_golden.py` | pytest-style DeepEval suite |
| `evals/promptfoo/` | provider, assertions, generated tests |
| `promptfooconfig.yaml` / `.redteam.yaml` | Promptfoo gate / red-team |
| `evals/harness_thresholds.json` | DeepEval/Promptfoo floors |
| `evals/review_queue.json`, `evals/audit_log.jsonl`, `evals/golden_promoted.jsonl` | queue state (created on first use) |
| `evals/reports/` | harness + promptfoo reports |
| `tests/test_harness.py`, `tests/test_harness_api.py` | harness + API tests |
