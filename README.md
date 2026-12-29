# docwise — document Q&A with citations, tenant isolation, evals, MCP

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
python3 -m unittest discover -s tests -v      # 21 tests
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
- **Evals before opinions.** 20 hand-labelled questions over synthetic
  pitch/CIM documents, including hard cases: unanswerable questions,
  cross-tenant bait, terse queries. Metrics: answer accuracy, citation
  coverage, citation correctness, abstention, and model-grader agreement
  against human labels (graders are calibrated, not trusted).
- **Costs are tracked per document and per question** (tokens, model tier,
  USD, latency) so "accuracy up, cost tripled" is a decision with numbers.

### Eval baseline (synthetic set, 20 questions)

| metric | baseline | after stemming fix |
|---|---|---|
| answer accuracy | 0.938 | 1.000 |
| citation correctness | 1.000 | 1.000 |
| abstention | 4/4 | 4/4 |
| grader agreement vs human | 1.000 | 1.000 |

Perfect scores on 20 synthetic questions prove the harness works, not that
the system is good. Real documents, real questions, hand-labelled, are
where this earns trust.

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
- Tests: 33 passing (21 v1 + 6 API + 6 embeddings).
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
