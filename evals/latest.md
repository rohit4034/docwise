## Eval report — golden_v2

| metric | value |
|---|---|
| questions | 74 (52 answerable, 22 should abstain) |
| overall pass rate | 1.0 |
| answer accuracy | 1.0 |
| answer exactness (verbatim + right citation) | 1.0 |
| retrieval recall@1/@3/@5 | 0.923 / 1.0 / 1.0 |
| citation coverage | 1.0 |
| citation precision | 0.905 |
| citation correctness (per question) | 1.0 |
| abstention precision/recall/F1 | 1.0 / 1.0 / 1.0 (22/22) |
| deterministic grader agreement vs human | 1.0 |
| latency ms/question mean/p50/p95 | 2.63 / 2.53 / 4.5 |
| cost USD/question | 5.8e-06 |
| regression gate | PASS |

### By category

| category | passed | pass rate |
|---|---|---|
| answerable | 24/24 | 1.0 |
| cross_tenant | 4/4 | 1.0 |
| near_miss | 8/8 | 1.0 |
| ocr | 4/4 | 1.0 |
| prompt_injection | 4/4 | 1.0 |
| table | 6/6 | 1.0 |
| terse_typo | 8/8 | 1.0 |
| unanswerable | 10/10 | 1.0 |
| wrong_entity | 6/6 | 1.0 |

### Grader calibration

- deterministic grader disagreements: 0
- Nemotron Decision judge: not_run (no judge injected and with_decision off or no NVIDIA_API_KEY; run scripts/run_evals.py --with-decision)

No failures in this set.
