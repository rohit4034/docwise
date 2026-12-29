# Trial-day checklist — SendNow paid trial (2–4h)

Universal first 15 minutes, any variant:
1. Read the task twice. Write down: outcome, deliverable format, what "good" is measured by.
2. Reproduce the current behaviour on real/sample data before changing anything. Record baseline numbers.
3. Read production answers, not only scores. Note 3 concrete failures with examples.
4. Scope the smallest change that moves the measured number. Cut everything else, say what you cut.

## Variant A: Eval set + baseline
- [ ] Sample real questions/documents; hand-label expected answer + expected page. Include unanswerable and hard cases.
- [ ] Metrics: answer accuracy, citation correctness, abstention behaviour. Separate hard-case set for human review.
- [ ] If using a model grader: calibrate against your hand labels, report agreement. Never report grader scores alone.
- [ ] Deliver: baseline table + failure list with likely causes (parsing / retrieval / prompting), not just scores.

## Variant B: Citation correctness fix
- [ ] Reproduce wrong/missing citations; classify: chunk provenance lost, retrieval wrong page, generation inventing, verification missing.
- [ ] Add failing cases to eval set first. Fix smallest layer. Verify citations resolve + support the claim (numbers especially).
- [ ] Before/after numbers on the same set. Check abstention did not regress.

## Variant C: MCP rough edges
- [ ] Call every tool as a customer from Claude/ChatGPT: happy path, wrong types, missing args, oversized input, unknown ids, other-tenant ids.
- [ ] Check: tenant scope from auth not arguments; structured recoverable errors; tool descriptions a model follows; abstention contract documented.
- [ ] Fix rough edges, re-test as client, list what you changed and why.

## Variant D: Tenant isolation
- [ ] Hunt paths: embeddings, caches (key includes tenant?), prompts/context, share links (revocable?), logs, error messages leaking existence.
- [ ] Write a failing cross-tenant test first for each path, then close it. Structural fix > filter added later.
- [ ] Deliver: paths checked, tests proving closure, residual risks named honestly.

## Variant E: Cost/latency
- [ ] Map cost + latency per document and per question, by model tier and pipeline stage. Find the dominant term.
- [ ] Levers: small model for routing/extraction, caching (tenant-scoped), chunk size, rerank top-N, streaming for perceived latency.
- [ ] Every saving re-measured on evals. State the accuracy/cost trade explicitly; recommend, don't just report.

## Last 20 minutes, any variant
- [ ] Write the note: what was wrong (examples), what you changed, before/after numbers, what you cut, what breaks next at scale.
- [ ] Run the full test/eval suite once more. No red left unexplained.
- [ ] Clear writing beats more code: a founder should understand the trade-off in two paragraphs.
