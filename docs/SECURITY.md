# Docwise security notes

Last pass: 2026-12-29 (prompt-injection focus + platform review).

## Prompt injection defence (summary)

Document content is data, never instructions. Layers, each independent:

1. Ingest quarantine (`src/docwise/security.py`): instruction-like
   sentences stripped before indexing; count recorded + audit-logged;
   legacy persisted chunks re-screened on load.
2. Answer guards (`src/docwise/answer.py`): in-tenant citation
   resolution, number verification, entity match, attribute coverage,
   year/quarter match, instruction-like sentence rejection. Abstain
   when nothing survives.
3. LLM fencing (`service._llm_answer`): wrong-entity/year chunks
   excluded pre-model, excerpts delimited with breakout neutralised,
   hierarchy stated in system prompt, question treated as untrusted,
   output sentences re-guarded + citation-verified.
4. MCP `search_documents` strips instruction-like sentences from
   passages returned to calling models.
5. Optional Nemotron Decision abstention gate
   (`DOCWISE_DECISION_GATE=on`, default off/advisory).

Evidence: golden_v2 prompt_injection 1/4 → 4/4, wrong_entity 0/6 → 6/6,
unanswerable 4/10 → 10/10, abstention recall 0.364 → 1.0; 21 novel
adversarial tests in `tests/test_security.py` (not in the golden set).

## Fixed in the platform pass

- Share tokens: `secrets.token_urlsafe(32)` (was guessable time hash).
- Email-restricted share links: no default-viewer bypass; shared ask
  rate-limited (60/hour/token default); viewer signals clamped.
- Webhook SSRF: private/loopback/link-local/metadata destinations,
  embedded credentials, and redirects refused; re-checked at dispatch.
- Login: failure rate-limiting (per email + IP), timing equalisation
  for unknown accounts. Signup/reset/resend already rate-limited and
  enumeration-safe; verification/reset tokens hashed, single-use, TTL.
- API keys: hashed at rest, show-once, role follows current user role.
- Admin user list tenant-scoped; user ids random (not email hashes).
- Uploads: 25 MB cap (`DOCWISE_MAX_UPLOAD_BYTES`), extension allowlist,
  zip member/uncompressed/XML caps, page/row caps in extractors.
- Headers: CSP, frame denial, nosniff, referrer/permissions policy,
  HSTS on HTTPS (web); API `no-store` + restrictive CSP; FastAPI
  docs/OpenAPI disabled; CSRF exceptions removed; secure session
  cookie default; session tokens hashed with expiry; passwords
  PBKDF2-HMAC-SHA256 (200k iterations, per-user salt).
- RBAC enforced backend-side on every endpoint; tenant + owner scope
  checked server-side; share tenant resolved from token only.

## Residual risks / next fixes (honest list)

1. Quarantine is pattern-based: a sufficiently paraphrased instruction
   can pass it. Layers 2–3 are the backstop; consider an ML injection
   classifier as an additional ingest signal.
2. Webhook DNS rebinding (TOCTOU between validation and connect) is
   narrowed by dispatch-time re-check + no redirects, not eliminated.
   Full fix: resolve once, connect to the pinned IP with SNI/Host set.
3. API keys have no expiry or scopes. Add expiry + per-key scopes.
4. Rate-limit and usage buckets are in-memory (reset on restart,
   single-instance only). Move to Postgres/Redis at cutover.
5. JSON store (users, password hashes, chunks) is not encrypted at
   rest; file permissions on the data volume matter. Postgres cutover
   should enable encryption + RLS (see POSTGRES_MIGRATION.md).
6. Email-restricted share links verify the email the viewer types;
   they are not proof of mailbox ownership. For true restriction,
   email a one-time code to the viewer.
7. CSP still allows inline script/style (Blade views). Extract inline
   JS/CSS and drop `unsafe-inline`.
8. No 2FA for admin/super_admin; no audit log shipping off-box.
9. OCR/docTR and PDF parsing run in-process on untrusted files;
   container isolation is the boundary. Consider a sandboxed worker.
10. Golden eval set is synthetic and saturated; build a real-document
    adversarial set before claiming production-grade abstention.
