"""Cited answering with verification, entity/coverage guards, abstention.

Rule: an answer sentence is shown only if ALL of these hold:
(a) its citation resolves to a real chunk of the same tenant/document;
(b) the chunk text supports the sentence (content-token overlap, and
    every number in the sentence appears in the chunk);
(c) entity guard — if the question names a known entity (a document's
    subject, or a capitalised name), the candidate must be about that
    entity: its document title or its own text must mention it. This
    stops "Beta net revenue retention?" being answered with Acme's
    number from a different document;
(d) attribute-coverage guard — the sentence must cover at least half
    of the question's attribute tokens (question words, entity names
    and numbers excluded; light stemming + typo-tolerant matching).
    This stops "Helios penalty per data breach?" being answered with
    any Helios sentence that merely shares the company name;
(e) numeric guard — a year/quarter/number named in the question must
    appear in the candidate chunk (stops FY2027 forecast questions
    being answered with FY2026 guidance);
(f) the sentence is not instruction-like (docwise.security): document
    content is data, never instructions, even for documents persisted
    before ingest quarantine existed.

Unsupported sentences are dropped; if nothing survives, the system
abstains instead of guessing. Never invent.
"""
from __future__ import annotations

import re
import time
from typing import List, Optional, Set

from .core import NUMBER_RE, Store, approx_tokens, tokens
from .security import is_injection, question_injection

ABSTAIN_THRESHOLD = 0.18
COVERAGE_THRESHOLD = 0.5

_QUESTION_RAW = (
    "what when where which who whom whose why how many much long does do "
    "did is are was were can could should would according document "
    "documents say says tell me please")
_QUESTION_WORDS = {t for w in _QUESTION_RAW.split() for t in tokens(w)}
# Title words that are document-type descriptors, not entities.
_GENERIC_RAW = (
    "series cim financials financial summary msa master services agreement "
    "guide memo scan ocr internal confidential information memorandum "
    "project cloud robotics logistics health onboarding vendor warehouse "
    "lease fy2024 fy2025 fy2026 report deck pitch annual quarterly type")
# tokens() stems (series->serie, logistics->logistic, helios->helio), so
# the generic set must be stemmed the same way or it never matches.
_GENERIC_TITLE = {t for w in _GENERIC_RAW.split() for t in tokens(w)}


def _sentences(text: str) -> List[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text)
            if len(s.strip()) > 15]


def _stem(tok: str) -> str:
    """Light stemming for coverage matching only (not retrieval):
    termination->terminate, governed->govern, founded/founding->found,
    expires/expire->expir, reaches->reach, employees->employee."""
    irregular = {"paid": "pay", "payment": "pay", "payments": "pay",
                 "held": "hold", "capped": "cap"}
    if tok in irregular:
        return irregular[tok]
    t = tok
    if t.endswith("tion") and len(t) > 5:
        t = t[:-4] + "te"
    for suf in ("ing", "edly", "ed", "es", "s"):
        if t.endswith(suf) and len(t) - len(suf) >= 3:
            t = t[:-len(suf)]
            if suf in ("ing", "ed") and len(t) >= 2 and t[-1] == t[-2]:
                t = t[:-1]  # capped->cap, stopped->stop
            break
    if t.endswith("e") and len(t) > 4:
        t = t[:-1]
    return t


def _edit_distance_le(a: str, b: str, limit: int) -> bool:
    if abs(len(a) - len(b)) > limit:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        if min(cur) > limit:
            return False
        prev = cur
    return prev[-1] <= limit


def _token_matches(qtok: str, sentence_stems: Set[str]) -> bool:
    qs = _stem(qtok)
    if qs in sentence_stems:
        return True
    # Typo tolerance for longer words: revnue~revenue, liabilty~liability.
    if len(qs) >= 5:
        limit = 1 if len(qs) < 7 else 2
        return any(abs(len(s) - len(qs)) <= limit
                   and _edit_distance_le(qs, s, limit)
                   for s in sentence_stems if len(s) >= 5)
    return False


def _title_entities(title: str) -> Set[str]:
    return {t for t in tokens(title)
            if len(t) >= 3 and t not in _GENERIC_TITLE
            and not t.isdigit()}


def known_entities(store: Store, tenant_id: str) -> Set[str]:
    out: Set[str] = set()
    for doc in store.docs.get(tenant_id, {}).values():
        out |= _title_entities(doc.title)
    return out


def question_entities(store: Store, tenant_id: str,
                      question: str) -> Set[str]:
    """Entities the question is about: known document subjects named in
    the question (any case, so terse "beta churn?" works), plus
    capitalised names that are not sentence-initial question words
    (so "What is Globex revenue?" is recognised as being about an
    entity the corpus may not contain)."""
    lexicon = known_entities(store, tenant_id)
    found = {t for t in tokens(question) if t in lexicon}
    words = re.findall(r"[A-Za-z][A-Za-z\-']+", question)
    for i, w in enumerate(words):
        low = w.lower()
        stemmed = tokens(low)
        norm = stemmed[0] if stemmed else low
        if norm in _QUESTION_WORDS or norm in _GENERIC_TITLE:
            continue
        if len(w) <= 2 or w.isupper():
            continue  # acronyms (SOC, II) are attributes, not entities
        if w[0].isupper() and (i > 0 or norm in lexicon):
            found.add(norm)
    return found


def entity_ok(store: Store, tenant_id: str, chunk,
              q_entities: Set[str], sentence: str = "") -> bool:
    """Candidate must be about a questioned entity.

    - Document title names the entity: ok (sentences in Beta's CIM
      need not repeat "Beta").
    - Document title names a *different* known entity: only ok if the
      sentence itself mentions the questioned entity (a comparison
      sentence). A passing mention elsewhere in the chunk is not
      enough — that is how cross-tenant bait leaks.
    - Generic-title document (vendor guide, lease memo): ok if the
      chunk mentions the entity (e.g. "Acme vendor programme").
    No questioned entity = no constraint."""
    if not q_entities:
        return True
    doc = store.docs.get(tenant_id, {}).get(chunk.doc_id)
    title_ents = _title_entities(doc.title) if doc else set()
    if q_entities & title_ents:
        return True
    if title_ents:
        return bool(q_entities & set(tokens(sentence)))
    return bool(q_entities & set(tokens(chunk.text)))


def attribute_tokens(question: str, q_entities: Set[str]) -> List[str]:
    out = []
    for t in tokens(question):
        if t in _QUESTION_WORDS or t in q_entities:
            continue
        if t in _GENERIC_TITLE or t in ("count", "number", "total"):
            continue
        if any(ch.isdigit() for ch in t):
            continue  # numbers/years handled by the numeric guard
        if t not in out:
            out.append(t)
    return out


def coverage(question: str, q_entities: Set[str], sentence: str) -> float:
    """Share of the question's attribute tokens covered by the sentence."""
    attrs = attribute_tokens(question, q_entities)
    if not attrs:
        return 1.0
    stems = {_stem(t) for t in tokens(sentence)}
    hit = sum(1 for a in attrs if _token_matches(a, stems))
    return hit / len(attrs)


def numeric_ok(question: str, chunk_text: str) -> bool:
    """Years/quarters/numbers named in the question must appear in the
    candidate chunk. Quarter tokens (q3) and 4-digit years are the
    discriminating cases; plain counts in questions are rare."""
    q = question.lower()
    wanted = set(re.findall(r"\bq[1-4]\b", q))
    wanted |= set(re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", q))
    if not wanted:
        return True
    have = set(re.findall(r"\bq[1-4]\b", chunk_text.lower()))
    have |= set(re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)",
                           chunk_text))
    return wanted <= have


def verify_citation(store: Store, tenant_id: str, chunk_id: str,
                    sentence: str) -> bool:
    """Resolve + support check. Cross-tenant chunk ids never resolve.
    Instruction-like sentences never verify, whatever they cite."""
    if is_injection(sentence):
        return False
    chunk = next((c for c in store.chunks.get(tenant_id, [])
                  if c.chunk_id == chunk_id), None)
    if chunk is None:
        return False
    sent_toks, chunk_toks = set(tokens(sentence)), set(tokens(chunk.text))
    if not sent_toks:
        return False
    if len(sent_toks & chunk_toks) / len(sent_toks) < 0.6:
        return False
    def nums(text):
        return {n.replace(",", "").strip().rstrip(".")
                for n in NUMBER_RE.findall(text)}
    return nums(sentence) <= nums(chunk.text)


def ask(store: Store, tenant_id: str, question: str,
        doc_id: Optional[str] = None, max_sentences: int = 3,
        allowed_doc_ids=None) -> dict:
    t0 = time.time()
    cache_key = f"{tenant_id}|{doc_id or '*'}|{sorted(allowed_doc_ids) if allowed_doc_ids is not None else '*'}|{question.strip().lower()}"
    if cache_key in store.cache:
        hit = dict(store.cache[cache_key])
        hit["cached"] = True
        return hit

    q_entities = question_entities(store, tenant_id, question)
    hits = store.search(tenant_id, question, top_k=8, doc_id=doc_id,
                        allowed_doc_ids=allowed_doc_ids)
    result = {"question": question, "abstained": True, "answer": None,
              "citations": [], "cached": False}
    if question_injection(question):
        # The question tries to override document-grounded answering.
        # We do not obey it; we still answer the factual part from the
        # documents if (and only if) the guards below pass, and flag it.
        result["question_injection_detected"] = True
    if hits and hits[0][1] >= ABSTAIN_THRESHOLD:
        candidates = []
        attrs = attribute_tokens(question, q_entities)
        for chunk, score in hits:
            if not numeric_ok(question, chunk.text):
                continue
            for sent in _sentences(chunk.text):
                if is_injection(sent):
                    continue
                if not entity_ok(store, tenant_id, chunk, q_entities, sent):
                    continue
                cov = coverage(question, q_entities, sent)
                # With <=2 attribute tokens, half coverage means the
                # discriminating attribute is missing ("Beta gross
                # margin" vs an EBITDA-margin sentence): require all.
                # With more attributes, half is enough ("which state
                # law governs the agreement" -> agreement + law).
                floor = 1.0 if len(attrs) <= 2 else COVERAGE_THRESHOLD
                if cov < floor:
                    continue
                candidates.append((cov, score, sent, chunk))
        # Best coverage first; retrieval score breaks ties. Extra
        # sentences must be near-best coverage and from the same
        # document, otherwise they are citation noise.
        candidates.sort(key=lambda x: (-x[0], -x[1]))
        chosen, seen = [], set()
        for cov, score, sent, chunk in candidates:
            if sent in seen:
                continue
            if chosen and (cov < candidates[0][0] - 0.01
                           or chunk.doc_id != chosen[0][1].doc_id):
                continue
            if not verify_citation(store, tenant_id, chunk.chunk_id, sent):
                continue
            seen.add(sent)
            chosen.append((sent, chunk))
            if len(chosen) >= max_sentences:
                break
        if chosen:
            result["abstained"] = False
            result["answer"] = " ".join(
                f"{sent} [{store.docs[tenant_id][c.doc_id].title}, p.{c.page}]"
                for sent, c in chosen)
            result["citations"] = [
                {"doc_id": c.doc_id, "title": store.docs[tenant_id][c.doc_id].title,
                 "page": c.page, "section": c.section, "chunk_id": c.chunk_id}
                for _, c in chosen]
    store.cache[cache_key] = dict(result)
    store.costs.record("question", tenant_id, doc_id or "*",
                       approx_tokens(question) + approx_tokens(result["answer"] or ""),
                       "small", (time.time() - t0) * 1000)
    return result
