"""docwise core: ingest -> chunk -> embed -> hybrid retrieve -> cited answer.

Design notes (trial deliverable):
- Provenance is kept on every chunk: tenant_id, doc_id, page, section.
  A citation that cannot resolve back to a chunk of the same tenant is
  dropped, and an answer with no surviving citation becomes an abstention.
- Tenant isolation is structural, not a filter added later: the store is
  keyed by tenant, cache keys include tenant, and every public method
  takes tenant_id explicitly. There is no code path that searches across
  tenants.
- Embeddings default to hashing vectors (stdlib only, deterministic) so
  the exercise runs anywhere. The service layer injects open-source
  HuggingFace embeddings (docwise.embeddings) as the primary path;
  hashing remains the fallback. Retrieval interface is unchanged.
"""
from __future__ import annotations

import hashlib
import math
import secrets
import re
import time
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9\-']*")
NUMBER_RE = re.compile(
    r"\$?\d[\d,]*(?:\.\d+)?\s*(?:%|bn|m|k|x)?(?![a-z])", re.I)
PAGE_MARKER_RE = re.compile(r"^---\s*PAGE\s+(\d+)\s*---\s*$", re.M)
STOP = set("the a an and or of to in for on with is are was were be by at as it its this that from".split())


def tokens(text: str) -> List[str]:
    out = []
    for t in TOKEN_RE.findall(text.lower()):
        if t in STOP:
            continue
        if len(t) > 3 and t.endswith("s"):  # light stemming: takes->take
            t = t[:-1]
        out.append(t)
    return out


def approx_tokens(text: str) -> int:
    return max(1, len(text) // 4)


# ---------------------------------------------------------------- ingest
def extract_pdf_pages(data: bytes) -> List[str]:
    """Minimal PDF text extraction: FlateDecode streams, Tj/TJ operators.

    Production slot: layout-aware parser + OCR fallback for scanned pages.
    This handles simple generated PDFs and fails loudly (empty pages) on
    image-only PDFs, which is exactly the case OCR would own.
    """
    pages: List[str] = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", data, re.S):
        raw = m.group(1)
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            pass
        texts = re.findall(rb"\((?:\\.|[^()\\])*\)\s*Tj", raw)
        texts += [b"".join(re.findall(rb"\((?:\\.|[^()\\])*\)", tj))
                  for tj in re.findall(rb"\[(.*?)\]\s*TJ", raw, re.S)]
        page = " ".join(
            t[1:t.rindex(b")")].decode("latin-1").replace("\\(", "(").replace("\\)", ")")
            for t in texts if b")" in t)
        if page.strip():
            pages.append(page)
    return pages


def split_pages(text: str) -> List[str]:
    """Split text/markdown into pages on form feeds or --- PAGE n --- markers."""
    if "\f" in text:
        return [p for p in text.split("\f")]
    parts = PAGE_MARKER_RE.split(text)
    if len(parts) > 1:  # [pre, num, body, num, body, ...]
        return [parts[i] for i in range(2, len(parts), 2)]
    return [text]


@dataclass
class Chunk:
    chunk_id: str
    tenant_id: str
    doc_id: str
    page: int  # 1-based
    section: str
    text: str
    vector: List[float] = field(default_factory=list)
    term_freq: Counter = field(default_factory=Counter)
    quarantined: int = 0  # injection-like sentences stripped at ingest


def chunk_document(tenant_id: str, doc_id: str, pages: Sequence[str],
                   max_chars: int = 700) -> List[Chunk]:
    """Chunk by structure: headings set the section, paragraphs are units,
    oversized paragraphs split on sentence boundaries. Page provenance is
    never crossed — a chunk belongs to exactly one page, so citations are
    page-accurate by construction."""
    chunks: List[Chunk] = []
    for pno, page in enumerate(pages, start=1):
        section = ""
        buf: List[str] = []

        def flush():
            if not buf:
                return
            text = " ".join(buf).strip()
            buf.clear()
            if not text:
                return
            cid = hashlib.sha256(
                f"{tenant_id}|{doc_id}|{pno}|{len(chunks)}|{text[:80]}".encode()
            ).hexdigest()[:16]
            chunks.append(Chunk(cid, tenant_id, doc_id, pno, section, text))

        page = re.sub(r"(?m)^(#{1,6} .+)$", r"\1\n", page)
        for block in re.split(r"\n\s*\n", page):
            block = block.strip()
            if not block:
                continue
            if block.startswith("#"):
                flush()
                section = block.lstrip("# ").strip()
                continue
            if len(block) > max_chars:
                flush()
                for sent in re.split(r"(?<=[.!?])\s+", block):
                    if sum(len(b) for b in buf) + len(sent) > max_chars:
                        flush()
                    buf.append(sent)
                flush()
                continue
            if sum(len(b) for b in buf) + len(block) > max_chars:
                flush()
            buf.append(block)
        flush()
    return chunks


# ---------------------------------------------------------------- embed
DIM = 256


def embed(text: str) -> List[float]:
    """Deterministic hashing embedding over unigrams+bigrams, L2-normalised.
    Fallback when the HF embedding model is unavailable; no semantics."""
    vec = [0.0] * DIM
    toks = tokens(text)
    feats = toks + [f"{a} {b}" for a, b in zip(toks, toks[1:])]
    for f in feats:
        h = int(hashlib.md5(f.encode()).hexdigest(), 16)
        vec[h % DIM] += 1.0 if (h >> 8) % 2 == 0 else -1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):  # mixed embedding backends: no vector signal
        return 0.0
    return sum(x * y for x, y in zip(a, b))


# ---------------------------------------------------------------- costs
# USD per 1M tokens, illustrative small/large model tiers.
PRICES = {"embed": 0.02, "small": 0.15, "large": 2.50}


@dataclass
class CostLedger:
    rows: List[dict] = field(default_factory=list)

    def record(self, kind: str, tenant_id: str, ref: str, n_tokens: int,
               model: str, latency_ms: float) -> dict:
        row = {"kind": kind, "tenant_id": tenant_id, "ref": ref,
               "tokens": n_tokens, "model": model,
               "cost_usd": round(n_tokens * PRICES[model] / 1_000_000, 8),
               "latency_ms": round(latency_ms, 2)}
        self.rows.append(row)
        return row

    def summary(self) -> dict:
        out: Dict[str, dict] = {}
        for kind in ("ingest", "question"):
            rows = [r for r in self.rows if r["kind"] == kind]
            if rows:
                out[kind] = {
                    "count": len(rows),
                    "total_cost_usd": round(sum(r["cost_usd"] for r in rows), 8),
                    "avg_cost_usd": round(sum(r["cost_usd"] for r in rows) / len(rows), 8),
                    "avg_latency_ms": round(sum(r["latency_ms"] for r in rows) / len(rows), 2),
                }
        return out


# ---------------------------------------------------------------- store
@dataclass
class Document:
    doc_id: str
    tenant_id: str
    title: str
    pages: int
    chunks: int
    owner_id: str = ""
    status: str = "ready"  # uploading|indexing|ready|failed
    error: str = ""
    room_id: str = ""
    source_type: str = "text"
    summary: str = ""
    suggested_questions: list = field(default_factory=list)
    created_at: float = 0.0
    quarantined_sentences: int = 0


class Store:
    """Tenant-keyed in-memory store. Production slot: Postgres + pgvector
    with tenant_id on every row and row-level security as a second wall."""

    def __init__(self, embed_passages=None, embed_query=None,
                 vector_scorer=None) -> None:
        # Injectable embedding backend: embed_passages(texts)->vectors,
        # embed_query(text)->vector. Defaults to hashing vectors.
        # vector_scorer(tenant_id, qvec, doc_id, allowed_doc_ids)
        # -> {chunk_id: cosine} optionally computes vector scores in
        # the database (pgvector); chunks it does not return fall back
        # to in-Python cosine, so ranking is identical either way.
        self._embed_passages = embed_passages
        self._embed_query = embed_query
        self.vector_scorer = vector_scorer
        self.docs: Dict[str, Dict[str, Document]] = defaultdict(dict)
        self.chunks: Dict[str, List[Chunk]] = defaultdict(list)
        self.cache: Dict[str, dict] = {}
        self.shares: Dict[str, dict] = {}   # token -> {tenant_id, doc_id, revoked}
        self.views: List[dict] = []
        self.costs = CostLedger()

    # -- ingest
    def ingest(self, tenant_id: str, title: str, text: Optional[str] = None,
               pdf_bytes: Optional[bytes] = None, owner_id: str = "",
               pages: Optional[Sequence[str]] = None,
               room_id: str = "", source_type: str = "text") -> Document:
        t0 = time.time()
        if pages is not None:
            pages = [p for p in pages if p and p.strip()]
            if not pages:
                raise ValueError("no extractable text in document")
        elif pdf_bytes is not None:
            pages = extract_pdf_pages(pdf_bytes)
            if not pages:
                raise ValueError("no extractable text (scanned PDF? OCR required)")
        elif text is not None:
            pages = split_pages(text)
        else:
            raise ValueError("ingest needs text or pdf_bytes")
        # Prompt-injection quarantine: instruction-like sentences are
        # stripped before chunking/embedding, so they are never
        # indexed, retrieved, quoted or sent to an LLM. Document
        # content is data, never instructions (docwise.security).
        from .security import quarantine_pages
        pages, quarantined = quarantine_pages(pages)
        # Keep emptied pages as placeholders: page numbers are citation
        # provenance and must not shift.
        if not any(p.strip() for p in pages):
            raise ValueError(
                "no indexable text (document was empty or consisted "
                "only of instruction-like content, which is quarantined)")
        doc_id = hashlib.sha256(f"{tenant_id}|{title}".encode()).hexdigest()[:12]
        chunks = chunk_document(tenant_id, doc_id, pages)
        texts = [c.section + " " + c.text for c in chunks]
        vecs = (self._embed_passages(texts) if self._embed_passages
                else [embed(t) for t in texts])
        for c, v in zip(chunks, vecs):
            c.vector = v
            c.term_freq = Counter(tokens(c.text))
        # re-ingest replaces, never duplicates
        self.chunks[tenant_id] = [c for c in self.chunks[tenant_id] if c.doc_id != doc_id]
        self.chunks[tenant_id].extend(chunks)
        doc = Document(doc_id, tenant_id, title, len(pages), len(chunks), owner_id,
                       room_id=room_id, source_type=source_type,
                       created_at=time.time(),
                       quarantined_sentences=quarantined)
        self.docs[tenant_id][doc_id] = doc
        self.costs.record("ingest", tenant_id, doc_id,
                          sum(approx_tokens(c.text) for c in chunks), "embed",
                          (time.time() - t0) * 1000)
        return doc

    # -- retrieval: hybrid vector + BM25, then rerank stub
    def search(self, tenant_id: str, query: str, top_k: int = 5,
               doc_id: Optional[str] = None,
               allowed_doc_ids=None) -> List[Tuple[Chunk, float]]:
        pool = [c for c in self.chunks.get(tenant_id, [])
                if (doc_id is None or c.doc_id == doc_id)
                and (allowed_doc_ids is None or c.doc_id in allowed_doc_ids)]
        if not pool:
            return []
        qvec = self._embed_query(query) if self._embed_query else embed(query)
        qtoks = tokens(query)
        n = len(pool)
        df = Counter()
        for c in pool:
            df.update(set(c.term_freq))
        avg_len = sum(sum(c.term_freq.values()) for c in pool) / n or 1.0

        db_scores = {}
        if self.vector_scorer is not None:
            try:
                db_scores = self.vector_scorer(
                    tenant_id, qvec, doc_id, allowed_doc_ids) or {}
            except Exception:
                db_scores = {}  # DB hiccup: Python cosine still answers
        scored = []
        for c in pool:
            vec_score = max(0.0, db_scores.get(
                c.chunk_id, cosine(qvec, c.vector)))
            bm25 = 0.0
            dl = sum(c.term_freq.values()) or 1
            for t in qtoks:
                if t not in c.term_freq:
                    continue
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                tf = c.term_freq[t]
                bm25 += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * dl / avg_len))
            bm25_norm = bm25 / (bm25 + 4.0) if bm25 else 0.0
            score = 0.55 * vec_score + 0.45 * bm25_norm
            scored.append((c, score))
        scored.sort(key=lambda x: -x[1])
        return self._rerank(query, scored[: max(top_k * 3, top_k)])[:top_k]

    @staticmethod
    def _rerank(query: str, scored: List[Tuple[Chunk, float]]) -> List[Tuple[Chunk, float]]:
        """Rerank stub: exact-phrase and number-presence boosts.
        Production slot: cross-encoder reranker over top-N."""
        qnums = set(NUMBER_RE.findall(query.lower()))
        out = []
        for c, s in scored:
            low = c.text.lower()
            if query.lower().strip("?") in low:
                s += 0.15
            if qnums and qnums & set(NUMBER_RE.findall(low)):
                s += 0.10
            out.append((c, s))
        out.sort(key=lambda x: -x[1])
        return out

    # -- sharing + viewer signals
    def share(self, tenant_id: str, doc_id: str, viewer_email: str = "",
              expires_at: float = 0.0, allow_download: bool = True,
              allow_ask: bool = True) -> str:
        if doc_id not in self.docs.get(tenant_id, {}):
            raise KeyError("document not found for tenant")
        # Unpredictable: a share token is a bearer credential. The old
        # sha256(tenant|doc|time) form was guessable from public ids.
        token = secrets.token_urlsafe(32)
        self.shares[token] = {"tenant_id": tenant_id, "doc_id": doc_id,
                              "revoked": False, "viewer_email": viewer_email,
                              "expires_at": expires_at,
                              "allow_download": allow_download,
                              "allow_ask": allow_ask,
                              "created_at": time.time()}
        return token

    def revoke_share(self, tenant_id: str, token: str) -> bool:
        s = self.shares.get(token)
        if not s or s["tenant_id"] != tenant_id:
            return False
        s["revoked"] = True
        return True

    def record_view(self, token: str, viewer: str, seconds: float,
                    forwarded: bool = False) -> dict:
        s = self.shares.get(token)
        if not s or s["revoked"]:
            raise KeyError("invalid or revoked share link")
        ev = {"tenant_id": s["tenant_id"], "doc_id": s["doc_id"], "viewer": viewer,
              "seconds": seconds, "forwarded": forwarded, "ts": time.time()}
        self.views.append(ev)
        return ev

    def viewer_signals(self, tenant_id: str, doc_id: str) -> List[dict]:
        """Rank viewers by intent: time on doc, revisits, forwards."""
        if doc_id not in self.docs.get(tenant_id, {}):
            raise KeyError("document not found for tenant")
        agg: Dict[str, dict] = {}
        for v in self.views:
            if v["tenant_id"] != tenant_id or v["doc_id"] != doc_id:
                continue
            a = agg.setdefault(v["viewer"], {"viewer": v["viewer"], "views": 0,
                                             "seconds": 0.0, "forwards": 0})
            a["views"] += 1
            a["seconds"] += v["seconds"]
            a["forwards"] += int(v["forwarded"])
        for a in agg.values():
            a["intent_score"] = round(
                math.log1p(a["seconds"]) + 1.5 * (a["views"] - 1) + 3.0 * a["forwards"], 3)
        return sorted(agg.values(), key=lambda x: -x["intent_score"])
