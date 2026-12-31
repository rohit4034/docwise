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
        # Possessives are not distinct entities/attributes:
        # "Alphabet's" must tokenise as "alphabet", or the entity
        # guard rejects every sentence in Alphabet's own report.
        t = t.rstrip("'")
        if t.endswith("'s"):
            t = t[:-2]
        if not t or t in STOP:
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


# ------------------------------------------------------- table-aware chunking
# Real documents (annual reports, statements) carry their key numbers in
# tables. Flattening a page into prose chunks glues every row between two
# full stops into one giant "sentence": coverage then matches any table,
# the year header is severed from its rows, and the answer either abstains
# or cites the wrong table. So chunking is line-aware:
#   * prose lines are unwrapped and chunked by sentence as before;
#   * table rows are detected (label + numeric cells, no sentence verb)
#     and grouped a few per chunk under their caption/header context
#     (units + column years), so a row chunk always carries the years
#     its values belong to;
#   * when the header is a simple year-column header, each row is also
#     linearised ("Net income: 2023 $ 73,795; 2024 $ 100,118 (in
#     millions)") — the standard table-linearisation step that makes a
#     row answerable and unambiguous about which value is which year.
# Page provenance is never crossed, so citations stay page-accurate.
_VALUE_RE = re.compile(r"\(?\$?\s?\d[\d,]*(?:\.\d+)?\s?%?\)?")
_YEAR_RE = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
_FOOTER_RE = re.compile(
    r"(annual report|form 10-k|part [ivx]+)\b.*\d*\s*$", re.I)
_CAPTION_RE = re.compile(
    r"(following table|table (presents|summarizes|shows)|"
    r"presented below|summarized below)", re.I)


def _row_values(line: str):
    """(label, [value strings]) for a table-row line, else None.
    The label may contain parentheticals/footnotes ("Other income
    (expense), net", "Diluted EPS(2)"), so candidate value starts are
    tried left to right and the first whose tail is purely numeric
    cells wins."""
    s = line.strip().lstrip("•·- ").strip()
    if not s or len(s) > 160 or s.endswith("."):
        return None
    words = s.split()
    if len(words) > 16 or not re.match(r"[A-Za-z]", s):
        return None
    if _FOOTER_RE.search(s) and len(words) <= 7:
        return None
    for m in re.finditer(r"(?<=\s)(?:\$|\(?\d)", s):
        label = s[:m.start()].strip(" :")
        if not label or not re.search(r"[A-Za-z]{2,}", label):
            continue
        rest = s[m.start():]
        values = [v.strip() for v in _VALUE_RE.findall(rest)
                  if any(c.isdigit() for c in v)]
        if not values:
            continue
        tail = _VALUE_RE.sub(" ", rest)
        tail_words = [w for w in re.findall(r"[A-Za-z]{3,}", tail)
                      if w.lower() not in ("million", "billion", "thousand")]
        if tail_words:
            continue
        if re.search(r"\b(was|were|increased|decreased|compared)\b", label, re.I):
            return None
        return label, values
    return None


def _header_years(line: str):
    """Column years if line is a simple year header, else [].
    Accepts "2023 2024", "2023 2024 $ Change % Change",
    "(in millions) 2023 2024", "Year Ended December 31, 2023 2024".
    Rejects compound headers ("... 2023 Year Ended ... 2024" with a
    Shares/Amount sub-header) where values-per-year is not 1: those
    rows stay raw under their context instead of being mislabelled."""
    years = _YEAR_RE.findall(line)
    if len(years) < 2 or len(set(years)) != len(years):
        return []
    if years != sorted(years):
        return []
    rest = _YEAR_RE.sub(" ", line)
    rest = re.sub(r"[\$\%\(\)\d,\.]", " ", rest)
    allowed = {"year", "ended", "december", "change", "in", "millions",
               "thousands", "billions", "except", "per", "share",
               "amounts", "percentages", "as", "of", "unaudited", "par", "value"}
    words = {w.lower() for w in re.findall(r"[A-Za-z]+", rest)}
    if words - allowed:
        return []
    return years


def _is_title_line(line: str) -> bool:
    """Short heading-like line: "Executive Overview", "Share Repurchase
    Program", "Revenues". Wrapped prose fragments start lowercase or
    end with sentence punctuation, so they are not mistaken for titles."""
    s = line.strip()
    if not s or len(s) > 70 or s[-1] in ".,;:!?":
        return False
    words = s.split()
    if len(words) > 8 or not s[0].isupper():
        return False
    if any(c.isdigit() for c in s):
        return False
    caps = sum(1 for w in words if w[0].isupper() or w.isupper())
    return caps >= max(1, len(words) - 1)


def _linearise(label: str, values, years, units: str) -> str:
    """Row + year columns -> one unambiguous answerable sentence.
    Only when value count fits years (+ optional change/% columns)."""
    if not years or not (len(years) <= len(values) <= len(years) + 2):
        return ""
    parts = [f"{y} {v}" for y, v in zip(years, values)]
    extra = values[len(years):]
    text = f"{label}: " + "; ".join(parts)
    if extra:
        text += "; change " + ", ".join(extra)
    if units and not all(v.endswith("%") for v in values) \
            and not re.search(r"\b(eps|per share|margin|rate)\b",
                              label, re.I):
        text += f" ({units})"
    return text + "."


def chunk_document(tenant_id: str, doc_id: str, pages: Sequence[str],
                   max_chars: int = 700) -> List[Chunk]:
    chunks: List[Chunk] = []

    for pno, page in enumerate(pages, start=1):
        section = ""
        context: List[str] = []      # caption/header lines for tables
        years: List[str] = []        # current table column years
        years_stale = False  # title seen since header: don't linearise
                             # until a sub-header/caption confirms table
        units = ""
        prose: List[str] = []        # unwrapped prose sentences/blocks
        rows: List[str] = []         # linearised/raw row lines
        rows_context: List[str] = []  # context snapshot for buffered rows
        rows_section = ""

        def emit(text: str, sec=None):
            text = text.strip()
            if not text:
                return
            cid = hashlib.sha256(
                f"{tenant_id}|{doc_id}|{pno}|{len(chunks)}|{text[:80]}".encode()
            ).hexdigest()[:16]
            chunks.append(Chunk(cid, tenant_id, doc_id, pno,
                                section if sec is None else sec, text))

        def flush_rows():
            if not rows:
                return
            head_lines = rows_context[-3:]
            for cl in rows_context:
                if (_YEAR_RE.search(cl) or "december" in cl.lower()
                        or "as of" in cl.lower()) \
                        and cl not in head_lines:
                    head_lines = [cl] + head_lines[-2:]
            head = "\n".join(head_lines)
            buf: List[str] = []
            size = len(head)
            for row in rows:
                if buf and (len(buf) >= 4 or size + len(row) > max_chars):
                    emit((head + "\n" if head else "") + "\n".join(buf),
                         sec=rows_section)
                    buf, size = [], len(head)
                buf.append(row)
                size += len(row) + 1
            if buf:
                emit((head + "\n" if head else "") + "\n".join(buf),
                     sec=rows_section)
            rows.clear()
            rows_context.clear()

        def flush_prose():
            if not prose:
                return
            buf: List[str] = []
            for block in prose:
                for sent in re.split(r"(?<=[.!?])\s+", block):
                    sent = sent.strip()
                    if not sent:
                        continue
                    if buf and sum(len(b) for b in buf) + len(sent) > max_chars:
                        emit(" ".join(buf))
                        buf = []
                    buf.append(sent)
            if buf:
                emit(" ".join(buf))
            prose.clear()

        def flush_all():
            flush_prose()
            flush_rows()

        page = page.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
        lines = page.split("\n")
        para: List[str] = []  # wrapped prose lines being unwrapped

        def flush_para():
            if para:
                prose.append(" ".join(para))
                para.clear()

        for raw in lines:
            line = raw.strip()
            if not line:
                flush_para()
                flush_all()
                continue
            if line.startswith("#"):
                flush_para(); flush_all()
                section = line.lstrip("# ").strip()
                context, years, units = [section], [], ""
                continue
            hy = _header_years(line)
            if hy:
                flush_para(); flush_prose()
                years = hy
                years_stale = False
                if line not in context:
                    context.append(line)
                continue
            if re.match(r"\(in (millions|thousands|billions)", line, re.I) \
                    or ("(in millions" in line and len(line) < 90
                        and not _row_values(line)):
                flush_para()
                m = re.search(r"in (millions|thousands|billions)", line, re.I)
                units = f"in {m.group(1).lower()}" if m else units
                if line not in context:
                    context.append(line)
                continue
            if _CAPTION_RE.search(line) and len(line) < 220:
                flush_para(); flush_all()
                context = ([section] if section else []) + [line]
                m = re.search(r"in (millions|thousands|billions)", line, re.I)
                units = f"in {m.group(1).lower()}" if m else ""
                years = []
                years_stale = False
                continue
            row = _row_values(line)
            if row:
                flush_para(); flush_prose()
                label, values = row
                lin = _linearise(label, values,
                                 [] if years_stale else years, units)
                if not rows:
                    rows_context[:] = list(context)
                    rows_section = section
                rows.append(lin if lin else line)
                continue
            if _FOOTER_RE.search(line) and len(line.split()) <= 8:
                continue  # running footer: "Alphabet 2024 Annual Report 31"
            if context and line.endswith(":") and len(line.split()) <= 4 \
                    and not para and (line[0].islower() or years):
                context.append(line)  # wrapped caption tail: "percentages):"
                years_stale = False
                continue
            if years and not rows and not para and _is_title_line(line) \
                    and len(set(line.lower().split())) < len(line.split()):
                context.append(line)  # "Shares Amount Shares Amount"
                years = []  # compound columns: rows stay raw, context kept
                continue
            if _is_title_line(line) and (not para
                    or " ".join(para).rstrip().endswith((".", "!", "?"))):
                flush_para(); flush_all()
                section = line
                if years:
                    # In-table sub-title ("Assets", "Liabilities and
                    # Stockholders' Equity"): keep header context, but
                    # rows linearise again only after a colon sub-header
                    # or new header confirms the table continues — a
                    # genuinely new section must not inherit old years.
                    context.append(line)
                    years_stale = True
                else:
                    context, units = [line], ""
                continue
            # prose: unwrap wrapped lines; a bullet starts a new block
            if line.startswith("•") and para:
                flush_para()
            para.append(line)
            if line.endswith((".", "!", "?", ":")) and len(" ".join(para)) > 400:
                flush_para()
        flush_para()
        flush_all()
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
            c.term_freq = Counter(tokens(c.section + " " + c.text))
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
        return self._rerank(query, scored[: max(top_k * 5, top_k)])[:top_k]

    @staticmethod
    def _rerank(query: str, scored: List[Tuple[Chunk, float]]) -> List[Tuple[Chunk, float]]:
        """Rerank stub: exact-phrase and number-presence boosts.
        Production slot: cross-encoder reranker over top-N."""
        qnums = set(NUMBER_RE.findall(query.lower()))
        qtoks = tokens(query)
        bigrams = {f"{a} {b}" for a, b in zip(qtoks, qtoks[1:])}
        out = []
        for c, s in scored:
            low = c.text.lower()
            if query.lower().strip("?") in low:
                s += 0.15
            if qnums and qnums & set(NUMBER_RE.findall(low)):
                s += 0.10
            if bigrams:
                ctoks = tokens(c.section + " " + c.text)
                cb = {f"{a} {b}" for a, b in zip(ctoks, ctoks[1:])}
                s += 0.05 * min(4, len(bigrams & cb))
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
