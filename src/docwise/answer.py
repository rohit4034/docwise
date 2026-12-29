"""Cited answering with verification and abstention.

Rule: an answer sentence is shown only if its citation (a) resolves to a
real chunk of the same tenant/document and (b) the chunk text supports the
sentence (content-token overlap, and every number in the sentence appears
in the chunk). Unsupported sentences are dropped; if nothing survives, the
system abstains instead of guessing. This is the same human-in-the-loop
line as routing undecidable cases to a person: never invent.
"""
from __future__ import annotations

import time
from typing import List, Optional

from .core import NUMBER_RE, Store, approx_tokens, tokens

ABSTAIN_THRESHOLD = 0.18


def _sentences(text: str) -> List[str]:
    import re
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) > 15]


def verify_citation(store: Store, tenant_id: str, chunk_id: str,
                    sentence: str) -> bool:
    """Resolve + support check. Cross-tenant chunk ids never resolve."""
    chunk = next((c for c in store.chunks.get(tenant_id, [])
                  if c.chunk_id == chunk_id), None)
    if chunk is None:
        return False
    sent_toks, chunk_toks = set(tokens(sentence)), set(tokens(chunk.text))
    if not sent_toks:
        return False
    if len(sent_toks & chunk_toks) / len(sent_toks) < 0.6:
        return False
    sent_nums = {n.replace(",", "").strip() for n in NUMBER_RE.findall(sentence)}
    chunk_nums = {n.replace(",", "").strip() for n in NUMBER_RE.findall(chunk.text)}
    return sent_nums <= chunk_nums


def ask(store: Store, tenant_id: str, question: str,
        doc_id: Optional[str] = None, max_sentences: int = 3,
        allowed_doc_ids=None) -> dict:
    t0 = time.time()
    cache_key = f"{tenant_id}|{doc_id or '*'}|{sorted(allowed_doc_ids) if allowed_doc_ids is not None else '*'}|{question.strip().lower()}"
    if cache_key in store.cache:
        hit = dict(store.cache[cache_key])
        hit["cached"] = True
        return hit

    hits = store.search(tenant_id, question, top_k=5, doc_id=doc_id,
                        allowed_doc_ids=allowed_doc_ids)
    result = {"question": question, "abstained": True, "answer": None,
              "citations": [], "cached": False}
    if hits and hits[0][1] >= ABSTAIN_THRESHOLD:
        qtoks = set(tokens(question))
        candidates = []
        for chunk, score in hits:
            for sent in _sentences(chunk.text):
                overlap = len(qtoks & set(tokens(sent)))
                candidates.append((overlap, score, sent, chunk))
        candidates.sort(key=lambda x: (-x[0], -x[1]))
        chosen, seen = [], set()
        # A sentence must cover a real share of the question, not just the
        # company name — otherwise "Acme churn?" answers with any Acme line.
        min_overlap = 2 if len(qtoks) >= 3 else 1
        for overlap, score, sent, chunk in candidates:
            if overlap < min_overlap or sent in seen:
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
