# docwise — document Q&A with citations, tenant isolation, evals, MCP

v4 adds OCR (docTR), data rooms, analytics, API keys, webhooks and
usage metering on top of the v3 app — see "v4" at the bottom. The
Postgres + pgvector is the live store when `DATABASE_URL` is set
(server deployment); the JSON file store remains the fallback when it
is unset (local dev, tests, rollback) — see
`docs/POSTGRES_MIGRATION.md`.

A small but real exercise in the shape of a document-sharing AI product:
customers share fundraising/acquisition documents, ask questions answered
only from those documents with page citations, and see which viewers are
actually engaged. Built as trial preparation; sample documents are
synthetic.

Core is stdlib-only Python (3.9+) and runs with no API keys and no
network (hashing-embedding fallback). The v2 service layer adds
open-source HuggingFace embeddings and optional NIM chat/rerank.

## Run it

```bash
python3 scripts/demo.py                       # cited Q&A, abstention, signals, evals
PYTHONPATH=src:. python3 -m unittest discover -s tests -v   # 126 tests
PYTHONPATH=src python3 scripts/run_evals.py --gate           # eval regression gate (CI)
PYTHONPATH=src DOCWISE_TOKEN=demo python3 -m docwise.mcp_server   # MCP over stdio
```

## Architecture

```
ingest (PDF/text, page provenance)
  -> chunk by structure (headings = sections, never cross a page)
  -> embed (HF bge-small-en-v1.5 via sentence-transformers, CPU;
     hashing fallback; prod: + pgvector)
  -> hybrid retrieval (vector cosine + BM25) -> rerank stub (prod: cross-encoder)
  -> extractive cited answer -> citation verification -> abstain if unsupported
```

- **Citations are verified, not decorative.** Every answer sentence must
  resolve to a real chunk of the same tenant, cover a real share of the
  question, and every number in the sentence must appear in the chunk.
  Unsupported sentences drop; if nothing survives, the system abstains.
  (First version answered "Acme churn?" with any Acme sentence — caught by
  the eval set, fixed with a coverage rule. That loop is the point.)
- **Tenant isolation is structural.** Store keyed by tenant, cache keys
  include tenant, share/signal lookups check tenant, MCP tenant scope
  comes from the auth token and is never a tool argument. Tests prove
  search, ask, cache, share and signals cannot cross tenants.
- **Evals before opinions.** Eval framework v2: a 74-question golden set
  (`evals/golden_v2.jsonl`) over a multi-document corpus — pitch deck, CIM,
  financials with tables, a contract, an OCR-style scanned memo, and a
  vendor guide containing a prompt-injection page — plus a second tenant.
  Categories: answerable, table, ocr, unanswerable, near-miss numbers,
  wrong-entity, cross-tenant, prompt-injection, terse/typo. Metrics:
  retrieval recall@1/3/5, answer accuracy + exactness, citation
  coverage/precision, abstention precision/recall/F1, latency and cost per
  question, per-category pass rates. Graders are calibrated against hand
  labels, not trusted: the deterministic grader and the optional Nemotron
  Decision judge (`--with-decision`) both report agreement and a
  disagreement log. A regression gate (`evals/thresholds.json`) floors
  every headline metric; `scripts/run_evals.py --gate` exits 1 below the
  bar, `--write-report --append-history` writes `evals/latest.{json,md}`
  and the trend the dashboard shows.
- **Costs are tracked per document and per question** (tokens, model tier,
  USD, latency) so "accuracy up, cost tripled" is a decision with numbers.

### Eval baseline v2 (golden set, 74 questions, hashing embeddings)

Before security hardening (2026-12-29): overall 0.757, accuracy 0.923,
citation precision 0.519, abstention P/R 0.727/0.364, wrong-entity 0/6,
prompt-injection 1/4, unanswerable 4/10. The system answered too often
when it should abstain, and an injected instruction page leaked.

After hardening (same day, same set): **overall 1.000, accuracy 1.000,
citation coverage/precision 1.000/0.905, abstention P/R/F1 1.000,
wrong-entity 6/6, prompt-injection 4/4, unanswerable 10/10,
cross-tenant 4/4**, retrieval recall@1/3/5 0.923/1.000/1.000.
Gate floors in `evals/thresholds.json` were raised to lock this in
(prompt-injection/wrong-entity/cross-tenant floored at 1.0).

Honest read: this synthetic set is now saturated — 1.000 proves the
guards handle these shapes, not real-world quality. Novel adversarial
cases that are *not* in the golden set live in `tests/test_security.py`
(21 tests) so generalisation is tested separately from the comparable
baseline. Next eval step is a harder golden set from real documents.
(v1's 20-question set also scores 1.000, `--dataset legacy`.)

## Security: prompt injection and platform hardening

Document content is data, never instructions. Defence in depth
(`src/docwise/security.py`, `answer.py`, `service.py`):

1. **Ingest quarantine** — high-confidence instruction-like sentences
   (override/reveal/role-play/answer-manipulation patterns, tuned to
   not flag ordinary contract language) are stripped before chunking
   and embedding: never indexed, retrieved, quoted, summarised, or
   sent to an LLM. The count is recorded per document and audit-logged.
   Documents persisted before this defence are re-screened on load.
2. **Answer guards** — a sentence is shown only if its citation
   resolves in-tenant, numbers verify, the *entity* matches the
   question (wrong-document attributes abstain), the question's
   *attributes* are covered (same-company-name is not enough), any
   year/quarter named appears in the chunk, and the sentence is not
   instruction-like.
3. **LLM fencing** — wrong-entity/wrong-year chunks never reach the
   model; excerpts are delimited with breakout neutralised; the system
   prompt states the hierarchy and that excerpts/question are untrusted
   data; model output sentences pass the same guards + citation
   verification. Question-side injection is detected and flagged, never
   obeyed. MCP `search_documents` strips instruction-like sentences
   before passages reach a calling model.
4. **Optional Decision gate** — `DOCWISE_DECISION_GATE=on` lets a
   high-confidence Nemotron Decision should-abstain verdict (live model
   only, threshold `DOCWISE_DECISION_GATE_THRESHOLD`, default 0.8)
   convert an answer to an abstention. Default off: advisory + logged.

Platform pass, same change: share tokens are now
`secrets.token_urlsafe(32)` (was a guessable time hash); email-restricted
share links have no default-viewer bypass and are rate-limited;
webhooks have an SSRF guard (private/loopback/metadata destinations and
redirects refused, re-checked at dispatch); login is rate-limited on
failures with timing equalisation; API keys follow the user's *current*
role; admin user lists are tenant-scoped; user ids are random; uploads
are size-capped with zip-bomb/parser limits in extractors; security
headers + CSP on web and API; CSRF exceptions removed (all forms carry
tokens); secure session cookie by default; FastAPI docs/OpenAPI disabled.

Residual risks, honestly: pattern quarantine cannot catch every
paraphrased instruction (layers 2-3 do not depend on it); webhook DNS
rebinding TOCTOU is narrowed, not eliminated (IP pinning is the full
fix); API keys have no expiry yet; rate-limit buckets are in-memory;
the JSON store is not encrypted at rest. See `docs/SECURITY.md`.

## MCP server

Five composable tools over stdio JSON-RPC (`initialize`, `tools/list`,
`tools/call`): `list_documents`, `search_documents`, `ask_document`,
`share_document`, `get_viewer_signals`.

Design choices worth defending:
- Tenant scope from the bearer token, never an argument — a model or a
  prompt injection inside a document cannot request another tenant.
- Structured errors `{code, message, hint}` so models recover from wrong
  types, oversized queries, unknown doc_ids instead of looping.
- `ask_document` documents its abstention contract in the tool description:
  do not reword to force an answer.
- Auth is a token→tenant stub; production is OAuth 2.1 + PKCE,
  audience-bound tokens, per-tool scopes.

## Trade-offs and what breaks at scale

- Hashing embeddings have no semantics ("revenue" ≠ "sales"); they are
  now only the fallback. Primary embeddings are open-source
  `BAAI/bge-small-en-v1.5` (33M params, 384 dims, ~133 MB, MIT) via
  sentence-transformers on CPU, lazy-loaded and cached, baked into the
  backend Docker image. `DOCWISE_EMBED_MODEL` overrides the model;
  `DOCWISE_EMBEDDINGS=hashing` forces the fallback. Chunks persisted
  under an old backend are re-embedded on load.
- Extractive answers cannot synthesise across pages; generative answers
  can, and then citation verification matters even more (claim-level).
- Minimal PDF extraction fails on scanned/image PDFs — loudly, by design;
  OCR + layout-aware parsing owns that path, with bounding-box provenance.
- Chunking changes cause citation drift; chunk ids are content-derived so
  drift is detectable in evals before customers see it.
- In-memory store: production is Postgres + pgvector, tenant_id on every
  row, row-level security as a second wall, cache keys tenant-scoped.
- Viewer intent score is a transparent heuristic (log time + revisits +
  forwards); production tunes weights against actual follow-up outcomes.

## v2 — Laravel frontend + Python backend (29 Dec 2026)

**What:** document Q&A with verified page citations and viewer-engagement
signals. **For:** founders fundraising, M&A sellers, sales teams,
consultants. **Problem:** emailed PDFs give no signal and viewers miss
key numbers; Docwise makes the document answer for itself, drops
unsupported claims, and ranks viewers by intent.

- `frontend/` — Laravel (Blade) UI: upload, documents, ask, share links,
  signals dashboard. Calm, responsive, light/dark.
- `backend/` — Python FastAPI API wrapping the v1 core; tenant from
  `X-Tenant-Key`, share tokens resolve tenant server-side.
- `src/docwise/embeddings.py` — open-source HuggingFace embeddings
  (`BAAI/bge-small-en-v1.5`, sentence-transformers, CPU, lazy load,
  text cache, hashing fallback). NIM embedding models were not
  entitled/degraded for this account, so embeddings moved open-source;
  no key, no per-call cost, works offline once the model is cached.
- `src/docwise/nim.py` — NVIDIA NIM rerank/LLM with deterministic
  fallback on any failure. LLM answers pass the same citation
  verification as extractive ones; unsupported sentences drop.
  Live-verified 29 Dec 2026: NIM chat (`qwen/qwen4-35b-a3b`) answer
  verified against p.1 citation, unanswerable question abstained.
- Persistence: JSON store on a Docker volume (production slot: Postgres
  + pgvector + RLS).
- Tests: 38 passing (incl. 6 embeddings tests).
  Evals: 20 questions, accuracy 1.0, citation correctness 1.0,
  abstention 4/4 (synthetic set — proves harness, not production).
- Deploy: `docker compose up` (api + web), domain docwise.shiptek.space
  via Dokploy. Secrets only in server `.env` (chmod 600), never in repo.

## v3: landing, RBAC, delete, indexing status

- Public landing at `/`; app behind login at `/app`; share links `/s/{token}` stay public for viewers.
- Roles: `viewer` (read/ask shared), `user` (upload/ask/delete own),
  `admin` (manage users + all docs), `super_admin` (everything, role
  assignment). Backend enforces tenant + owner + role on every endpoint;
  passwords PBKDF2-hashed, session tokens stored hashed with expiry.
- Super user seeded from `DOCWISE_SUPERADMIN_EMAIL` /
  `DOCWISE_SUPERADMIN_PASSWORD` env (Dokploy env in production).
- Delete removes document, chunks, share links and viewer signals.
- Uploads index asynchronously: status `indexing -> ready|failed`,
  UI polls with an animated loader; upload errors surface in the UI.

## v4: OCR, data rooms, analytics, API keys, webhooks, usage

v4 turns the single-document tool into something a team can run a
process on: scanned documents ingest instead of failing, documents
group into shareable data rooms, owners see engagement analytics
instead of raw signals, and other systems can integrate through
scoped API keys, signed webhooks and metered usage. Everything below
keeps the v1–v3 invariants: tenant scope comes from auth (session,
share token or API key), never from a request argument; answers cite
verified chunks or abstain; the JSON store stays the default until
the Postgres cutover is done deliberately.

### Features

- **OCR ingest (docTR).** Scanned/image PDFs and images no longer
  fail loudly — they go through OCR (below). `.xlsx` spreadsheets
  ingest via openpyxl with sheet/row provenance standing in for page
  numbers, so citations still point somewhere checkable.
- **Data rooms.** A room groups documents under one share link with
  its own viewer list, expiry and revocation. Viewers ask across the
  whole room; citations name the document and page. Removing a
  document from a room (or deleting it) takes effect for existing
  room links immediately.
- **Analytics.** Per-document and per-room engagement: views, unique
  viewers, time spent, questions asked, downloads/forwards, and the
  intent ranking from v1 (log time + revisits + forwards) rolled up
  per viewer and per room, over a selectable window.
- **API keys.** Per-tenant keys with scopes (e.g. `docs:read`,
  `docs:write`, `ask`, `rooms:read`, `analytics:read`), optional
  expiry, last-used tracking and instant revocation. Keys are shown
  once at creation and stored hashed, like session tokens.
- **Webhooks.** Per-tenant endpoints subscribed to events
  (`document.ready`, `document.failed`, `room.viewed`,
  `question.asked`, `share.revoked`, …), HMAC-signed, retried with
  backoff, with a delivery log.
- **Usage metering.** Every ingest/OCR/embed/ask/rerank/LLM call is
  recorded per tenant (and per API key): tokens, model tier, USD,
  latency — the v1 cost ledger, exposed as an API and an analytics
  view, so quotas and billing have numbers to stand on.
- **Evals as a product surface.** The labelled-set harness (below)
  runs on demand and per release, storing runs so regressions are
  visible as a trend, not rediscovered by customers.

### Architecture (v4)

```
upload (PDF / text / xlsx / image)
  -> extract text per page (pypdfium2 render + docTR OCR for
     pages with little/no extractable text; openpyxl for sheets)
  -> chunk by structure (headings = sections, never cross a page)
  -> embed (HF bge-small-en-v1.5, CPU; hashing fallback)
  -> store: Postgres + pgvector (live, DATABASE_URL set; vector
     cosine computed in DB) | JSON file fallback (DATABASE_URL unset)
  -> hybrid retrieval (vector cosine + BM25) -> rerank (NIM, fallback)
  -> cited answer -> citation verification -> abstain if unsupported
  -> side effects: viewer/usage events, analytics rollups,
     webhook deliveries (signed, retried)
```

- `frontend/` — Laravel UI (landing, app, rooms, analytics, keys,
  webhooks) calling the API; no business rules of its own.
- `backend/` — FastAPI service; auth by session token, share token
  or API key, all resolving tenant server-side; RBAC from v3 applies
  to sessions, scopes apply to API keys.
- `src/docwise/` — core: chunking, embeddings, retrieval, verified
  answers, evals, MCP server (tenant from token, as before).

### OCR with docTR

- Pipeline: `pypdfium2` renders each PDF page; pages whose embedded
  text falls under `DOCWISE_OCR_MIN_CHARS_PER_PAGE` (default 40) are
  OCR'd with docTR (detection `db_resnet50` + recognition
  `crnn_vgg16_bn` by default, CPU torch — same runtime as the
  embeddings, no extra service, no per-page API cost).
- `DOCWISE_OCR=auto|off|doctr`: auto (default) OCRs only text-poor
  pages, off restores the old fail-loudly behaviour, doctr forces OCR
  on every page. `DOCWISE_OCR_DPI` (default 200) trades speed for
  accuracy on small print.
- OCR text enters the same chunk/citation path as extracted text,
  flagged `ocr: true` on the chunk so answers and analytics can tell
  scanned provenance from native text. Page numbers are preserved;
  bounding-box provenance is not stored yet (see limits).
- Indexing stays asynchronous (`indexing -> ready|failed`); OCR is
  the slow step on CPU, so large scans take minutes, not seconds,
  and the UI status is the honest progress signal.

### Data rooms

- Room = named set of the tenant's documents + share settings
  (expiry, revoke, optional viewer email capture). One link per room
  (`/s/{token}` as with documents); the token resolves tenant + room
  server-side and can never reach documents outside the room.
- Asking in a room retrieves across its documents only; citations
  carry document title + page. Tenant isolation tests extend to
  rooms: a room link from tenant A cannot see tenant B, and a
  document removed from the room stops answering through it.
- Per-room analytics aggregate the member documents' viewer events.

### Analytics

- Events: view, ask, download, forward, revisit — each stamped with
  tenant, document/room, viewer and duration. Rollups: totals,
  unique viewers, questions per document, top viewers by intent
  score, activity over time.
- The intent score stays a transparent heuristic (log time +
  revisits + forwards), shown with its inputs, not as a black-box
  grade. It ranks follow-ups; it does not predict outcomes.
- Retention via `DOCWISE_ANALYTICS_RETENTION_DAYS` (default 400).

### Evals

- Same harness as v1: 20 hand-labelled questions over synthetic
  pitch/CIM documents — answerable, unanswerable, cross-tenant bait,
  terse queries — scored on answer accuracy, citation coverage,
  citation correctness, abstention, and grader-vs-human agreement.
- v4 stores each run (dataset, metrics, timestamp) so embedding,
  chunking, OCR or rerank changes are compared against the previous
  run before they ship. OCR'd and spreadsheet documents need their
  own labelled cases before their numbers mean anything.
- Perfect scores on 20 synthetic questions still prove the harness,
  not the product. Real documents and real questions, hand-labelled,
  are where this earns trust.

### API (v4 surface)

Auth: `Authorization: Bearer <session-or-api-key>` for app/API
calls; share tokens only on `/api/shared/...`. Tenant is always
derived from the credential. Errors are structured
`{code, message, hint}`.

| area | endpoints |
|---|---|
| health/auth | `GET /health`, `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me` |
| users (RBAC) | `GET/POST /api/users`, `PATCH /api/users/{id}/role`, `DELETE /api/users/{id}` |
| documents | `GET /api/docs`, `POST /api/docs`, `POST /api/docs/upload`, `DELETE /api/docs/{id}`, `POST /api/ask` |
| sharing | `POST /api/docs/{id}/share`, `GET /api/docs/{id}/signals`, `GET /api/shared/{token}`, `POST /api/shared/{token}/ask` |
| data rooms | `GET/POST /api/rooms`, `GET/PATCH/DELETE /api/rooms/{id}`, `POST/DELETE /api/rooms/{id}/docs/{doc_id}`, `POST /api/rooms/{id}/share` |
| analytics | `GET /api/analytics/overview`, `GET /api/analytics/docs/{id}`, `GET /api/analytics/rooms/{id}`, `GET /api/analytics/viewers` |
| api keys | `GET/POST /api/api-keys`, `DELETE /api/api-keys/{id}` (revoke) |
| webhooks | `GET/POST /api/webhooks`, `PATCH/DELETE /api/webhooks/{id}`, `GET /api/webhooks/{id}/deliveries` |
| usage | `GET /api/usage` (per tenant/key, windowed), `GET /api/usage/summary` |
| evals | `POST /api/evals/run`, `GET /api/evals/runs` |

API-key and webhook management require an admin session — a leaked
scoped key cannot mint more keys or redirect webhooks. Rate limiting
is per key/session (`DOCWISE_RATE_LIMIT_PER_MINUTE`, default 120).

### API keys, webhooks, usage — details

- **Keys:** created with name + scopes + optional expiry; the secret
  is returned once, only its hash and display prefix are stored.
  Revocation is immediate. `last_used_at` makes stale keys visible.
- **Webhooks:** payloads are JSON `{event, tenant_id, data,
  created_at}`, signed `HMAC-SHA256` with the endpoint secret
  (`X-Docwise-Signature` header) so receivers can verify origin.
  Delivery is at-least-once with exponential backoff up to
  `DOCWISE_WEBHOOK_MAX_RETRIES` (default 5) and
  `DOCWISE_WEBHOOK_TIMEOUT_SECONDS` (default 10) per attempt;
  receivers must deduplicate on event id. Every attempt lands in
  the delivery log. Endpoint URLs must be HTTPS outside local dev.
- **Usage:** one row per metered operation (ingest, OCR page, embed,
  ask, rerank, LLM) with tokens/model/USD/latency, attributed to
  tenant and API key. Retention `DOCWISE_USAGE_RETENTION_DAYS`
  (default 400). Usage is reporting, not enforcement — hard quotas
  are future work.

### Storage: Postgres + pgvector live, JSON fallback

The backend reads `DATABASE_URL`: set, Postgres 16 + pgvector (the
compose `db` service, internal network only, named volume) is the
durable store — tenant-keyed tables for users/sessions/tokens,
documents/chunks (embeddings in a `vector(384)` column, cosine
computed in the DB), shares, rooms, audit, API keys, webhooks,
usage, logs and the cost ledger. Unset, the JSON file store behaves
exactly as before. On first start against an empty database the API
imports the existing JSON store and leaves the file untouched as the
rollback source; `scripts/migrate_json_to_postgres.py` does the same
explicitly with a backup and count verification. Server secrets
(`DATABASE_URL`, `POSTGRES_PASSWORD`, super-admin password) are
generated server-side into a host env file referenced by compose —
never in git or the Dokploy env tab. Schema, cutover and rollback:
[`docs/POSTGRES_MIGRATION.md`](docs/POSTGRES_MIGRATION.md).

### Configuration (new in v4)

All optional; unset keeps current behaviour. See `.env.example`.

| var | default | meaning |
|---|---|---|
| `DATABASE_URL` | empty | empty = JSON store; set = Postgres+pgvector store |
| `POSTGRES_DB/USER/PASSWORD` | `docwise`/`docwise`/— | compose `db` service; password via server env file |
| `DOCWISE_OCR` | `auto` | `auto` \| `off` \| `doctr` |
| `DOCWISE_OCR_MIN_CHARS_PER_PAGE` | `40` | below this, a page is OCR'd |
| `DOCWISE_OCR_DPI` | `200` | render DPI for OCR |
| `DOCWISE_DOCTR_DET_MODEL` / `DOCWISE_DOCTR_RECO_MODEL` | `db_resnet50` / `crnn_vgg16_bn` | docTR models |
| `DOCWISE_SHARE_LINK_TTL_DAYS` / `DOCWISE_ROOM_LINK_TTL_DAYS` | `0` | 0 = no expiry |
| `DOCWISE_RATE_LIMIT_PER_MINUTE` | `120` | per API key / session |
| `DOCWISE_WEBHOOK_TIMEOUT_SECONDS` / `DOCWISE_WEBHOOK_MAX_RETRIES` | `10` / `5` | webhook delivery |
| `DOCWISE_USAGE_RETENTION_DAYS` / `DOCWISE_ANALYTICS_RETENTION_DAYS` | `400` / `400` | retention |
| `DOCWISE_EVALS_ENABLED` | `true` | eval run endpoint |

Secrets (super-admin password, `APP_KEY`, `NVIDIA_API_KEY`, Postgres
password) live only in the server `.env` / Dokploy env, never in the
repo; `.env.example` carries names and placeholders only.

### Honest limits (v4)

- **Postgres sync is full-state per save.** Writes are transactional
  and vector search runs in the DB, but the service still loads state
  into memory and syncs it back on each mutation (serialised by a
  lock), so multi-replica API scaling still needs per-row writes.
  One Postgres container on the same host is also a single point of
  failure; scheduled `pg_dump` backups are the next ops step.
- **OCR quality is docTR-on-CPU quality:** good on clean printed
  scans, weak on handwriting, dense tables, stamps and low-contrast
  copies; numbers can be misread, and citation verification checks
  the answer against the OCR text — if OCR misread the page, the
  citation faithfully points at a wrong number. No bounding-box
  highlighting yet, so viewers verify by page, not by region.
- **OCR is slow on CPU** (seconds per page); bulk scan ingest is a
  batch job, not an interactive one. docTR models download on first
  use unless baked into the image/cache.
- **Analytics intent is a heuristic**, untuned against real
  follow-up outcomes; small viewer counts make rankings noisy.
- **Webhooks are at-least-once**, not exactly-once; receivers must
  dedupe. No webhook replay UI beyond the delivery log yet.
- **Usage metering reports; it does not enforce.** No hard quotas,
  no billing integration, USD figures for open-source models are
  compute estimates, not invoices.
- **API keys are bearer secrets** — no OAuth client-credentials flow,
  no IP allowlisting, no per-key document scoping beyond tenant +
  scopes. SSO/SAML and audit logs are not in v4.
- **Evals are still 20 synthetic questions.** OCR, xlsx and room
  Q&A need their own labelled sets; until then their quality is
  asserted, not measured.
- Extractive/verified answers still cannot synthesise freely across
  pages; generative answers pass the same citation verification and
  unsupported sentences drop — by design, some true-but-uncitable
  answers will abstain.

## Decision/grader layer — Nemotron 3.5 Decision 8B

`src/docwise/decision.py` wires NVIDIA's decision model
(`nvidia/nemotron-3.5-decision-8b`, `POST /v1/systemone`, same
`NVIDIA_API_KEY`) as an advisory grader. It is not a chat model: it
takes evidence (`state`) plus named yes/no (`noul`) questions with
true/false criteria and returns P(yes) per question — one pass, no
generated text to parse.

Three uses, all advisory and logged (`decision_log`, agreement rate
on the eval dashboard):

- **Citation judge** — per cited sentence: is the claim, including
  every number, supported by the cited excerpt?
- **Abstention decision** — should the system have abstained?
- **Viewer intent** — P(high intent) per viewer, batched, shown next
  to the deterministic intent score.

Deterministic citation verification stays authoritative: shown
sentences pass token-overlap + number checks regardless of the
model's opinion, and disagreements are logged for calibration
against human labels before the model ever gates anything. No key,
`DOCWISE_DECISION=off`, timeout or API error → deterministic fallback
values marked `deterministic_fallback`. `/health` reports
`decision_available` + `decision_model`.

## Self-serve signup + email verification

`/signup` (name/email/password) creates a `user` account in its own
tenant (`user-<id>`), so new accounts see none of anyone else's
documents. Login is blocked until the Resend verification link
(`RESEND_FROM_EMAIL`, default `Docwise <noreply@shiptek.space>`) is
clicked; tokens are stored only as SHA-256 hashes, expire in 24h,
are single-use, and issuing a new one revokes the old. Resend
verification and password reset (1h tokens, sessions invalidated on
reset) live on the login page. Signup/resend/reset responses are
identical whether or not the email is registered — no account
enumeration — and all three are rate-limited per IP and per email
(`DOCWISE_AUTH_RATE_LIMIT_IP`/`_EMAIL` per
`DOCWISE_AUTH_RATE_WINDOW` seconds, defaults 10/3 per hour). The
Laravel frontend forwards the visitor IP (`X-Forwarded-For`) since
the API is internal-only. Admin-created accounts and the super user
are verified by construction. Requires `RESEND_API_KEY` in the API
env for the emails to actually send (`/health` reports
`mailer_available`).
