"""Docwise v2 service layer: framework-free, used by FastAPI + tests.

Adds over v1: JSON persistence, NIM embeddings/rerank/LLM generation
(all with deterministic fallback), share-link ask flow, signals.
Citation verification + abstention from v1 remain the gate: LLM
sentences that fail verification are dropped exactly like extractive
ones. The model proposes, verification disposes.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from typing import Optional

from . import nim
from .answer import ask as extractive_ask, verify_citation
from .core import Chunk, Document, Store, approx_tokens, cosine, embed, tokens

DATA_FILE = os.environ.get("DOCWISE_DATA", "/data/docwise.json")


class Service:
    def __init__(self, data_file: Optional[str] = None):
        self.store = Store()
        self.data_file = data_file
        if data_file and os.path.exists(data_file):
            self._load()

    # ------------------------------------------------ persistence
    def _save(self):
        if not self.data_file:
            return
        os.makedirs(os.path.dirname(self.data_file) or ".", exist_ok=True)
        data = {
            "docs": {t: [vars(d) for d in docs.values()]
                     for t, docs in self.store.docs.items()},
            "chunks": {t: [{**{k: getattr(c, k) for k in
                               ("chunk_id", "tenant_id", "doc_id", "page",
                                "section", "text", "vector")}}
                           for c in cs]
                       for t, cs in self.store.chunks.items()},
            "shares": self.store.shares,
            "views": self.store.views,
        }
        tmp = self.data_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, self.data_file)

    def _load(self):
        with open(self.data_file) as f:
            data = json.load(f)
        for t, docs in data.get("docs", {}).items():
            for d in docs:
                self.store.docs[t][d["doc_id"]] = Document(**d)
        for t, cs in data.get("chunks", {}).items():
            for c in cs:
                chunk = Chunk(c["chunk_id"], c["tenant_id"], c["doc_id"],
                              c["page"], c["section"], c["text"], c["vector"])
                chunk.term_freq = Counter(tokens(c["text"]))
                self.store.chunks[t].append(chunk)
        self.store.shares = data.get("shares", {})
        self.store.views = data.get("views", [])

    # ------------------------------------------------ ingest
    def ingest(self, tenant: str, title: str, text: str = None,
               pdf_bytes: bytes = None) -> dict:
        doc = self.store.ingest(tenant, title, text=text, pdf_bytes=pdf_bytes)
        self._nim_embed(tenant, doc.doc_id)
        self._save()
        return {"doc_id": doc.doc_id, "title": doc.title,
                "pages": doc.pages, "chunks": doc.chunks}

    def _nim_embed(self, tenant: str, doc_id: str) -> bool:
        chunks = [c for c in self.store.chunks[tenant] if c.doc_id == doc_id]
        vecs = nim.embed_texts([c.section + " " + c.text for c in chunks])
        if not vecs or len(vecs) != len(chunks):
            return False
        for c, v in zip(chunks, vecs):
            c.vector = v
        return True

    def list_docs(self, tenant: str) -> list:
        return [{"doc_id": d.doc_id, "title": d.title, "pages": d.pages,
                 "chunks": d.chunks}
                for d in self.store.docs.get(tenant, {}).values()]

    # ------------------------------------------------ ask
    def ask(self, tenant: str, question: str, doc_id: str = None) -> dict:
        t0 = time.time()
        hits = self.store.search(tenant, question, top_k=8, doc_id=doc_id)
        # NIM rerank over hybrid candidates when available
        scores = nim.rerank(question, [c.text for c, _ in hits]) if hits else None
        if scores:
            hits = sorted(zip([c for c, _ in hits], scores),
                          key=lambda x: -x[1])
        result = None
        if hits:
            result = self._llm_answer(tenant, question, hits[:5])
        if result is None:  # deterministic v1 path
            result = extractive_ask(self.store, tenant, question, doc_id=doc_id)
            result["engine"] = "extractive"
        result["latency_ms"] = round((time.time() - t0) * 1000, 1)
        self.store.costs.record(
            "question", tenant, doc_id or "*",
            approx_tokens(question) + approx_tokens(result.get("answer") or ""),
            "small", result["latency_ms"])
        return result

    def _llm_answer(self, tenant: str, question: str, hits) -> Optional[dict]:
        if not nim.available():
            return None
        context = "\n\n".join(
            f"[{i}] (p.{c.page}) {c.text}" for i, (c, _) in enumerate(hits))
        raw = nim.chat(
            "Answer ONLY from the numbered excerpts. Cite every sentence "
            "with its excerpt number like [0]. If the excerpts do not "
            "answer the question, reply exactly: NOT_IN_DOCUMENT.",
            f"Excerpts:\n{context}\n\nQuestion: {question}")
        if not raw or "NOT_IN_DOCUMENT" in raw:
            return None
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", raw)
                     if len(s.strip()) > 10]
        chosen, citations = [], []
        for sent in sentences:
            m = re.search(r"\[(\d+)\]", sent)
            if not m or int(m.group(1)) >= len(hits):
                continue
            chunk = hits[int(m.group(1))][0]
            clean = re.sub(r"\[\d+\]", "", sent).strip()
            if not verify_citation(self.store, tenant, chunk.chunk_id, clean):
                continue  # unsupported LLM sentence: dropped
            title = self.store.docs[tenant][chunk.doc_id].title
            chosen.append(f"{clean} [{title}, p.{chunk.page}]")
            citations.append({"doc_id": chunk.doc_id, "title": title,
                              "page": chunk.page, "section": chunk.section,
                              "chunk_id": chunk.chunk_id})
        if not chosen:
            return None
        return {"question": question, "abstained": False,
                "answer": " ".join(chosen), "citations": citations,
                "cached": False, "engine": "nim-llm-verified"}

    # ------------------------------------------------ share/signals
    def share(self, tenant: str, doc_id: str) -> dict:
        token = self.store.share(tenant, doc_id)
        self._save()
        return {"token": token}

    def shared_doc(self, token: str) -> dict:
        s = self.store.shares.get(token)
        if not s or s["revoked"]:
            raise KeyError("invalid or revoked share link")
        doc = self.store.docs[s["tenant_id"]][s["doc_id"]]
        return {"title": doc.title, "pages": doc.pages}

    def ask_shared(self, token: str, question: str, viewer: str = "viewer") -> dict:
        s = self.store.shares.get(token)
        if not s or s["revoked"]:
            raise KeyError("invalid or revoked share link")
        self.store.record_view(token, viewer, seconds=5)
        result = self.ask(s["tenant_id"], question, doc_id=s["doc_id"])
        self._save()
        return result

    def signals(self, tenant: str, doc_id: str) -> list:
        return self.store.viewer_signals(tenant, doc_id)

    def stats(self) -> dict:
        return {"nim_available": nim.available(),
                "tenants": len(self.store.docs),
                "documents": sum(len(d) for d in self.store.docs.values()),
                "costs": self.store.costs.summary()}
