"""Docwise v2 service layer: framework-free, used by FastAPI + tests.

Adds over v1: JSON persistence, open-source HuggingFace embeddings
(sentence-transformers, hashing fallback), NIM rerank/LLM generation
(deterministic fallback), share-link ask flow, signals.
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

from . import auth, embeddings, nim
from .answer import ask as extractive_ask, verify_citation
from .core import Chunk, Document, Store, approx_tokens, cosine, embed, tokens

DATA_FILE = os.environ.get("DOCWISE_DATA", "/data/docwise.json")


class Service:
    def __init__(self, data_file: Optional[str] = None):
        self.store = Store(embed_passages=embeddings.embed_passages,
                           embed_query=embeddings.embed_query)
        self.data_file = data_file
        self.users = {}      # id -> user dict (password hashed)
        self.sessions = {}   # token_hash -> {user_id, expires}
        if data_file and os.path.exists(data_file):
            self._load()
        self.seed_superadmin()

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
            "users": self.users,
            "sessions": self.sessions,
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
        self.users = data.get("users", {})
        self.sessions = data.get("sessions", {})
        self._reembed_stale()

    def _reembed_stale(self):
        """Chunks persisted under a different embedding backend (e.g.
        old 256-dim hashing vectors) are re-embedded with the current
        model so query/chunk dimensions match. No-op when the model
        is unavailable — cosine() then yields 0 and BM25 carries."""
        dim = embeddings.dimension()
        if dim is None:
            return
        stale = [c for cs in self.store.chunks.values() for c in cs
                 if len(c.vector) != dim]
        if not stale:
            return
        vecs = embeddings.embed_passages(
            [c.section + " " + c.text for c in stale])
        for c, v in zip(stale, vecs):
            c.vector = v
        self._save()

    # ------------------------------------------------ ingest
    def ingest(self, tenant: str, title: str, text: str = None,
               pdf_bytes: bytes = None, owner_id: str = "") -> dict:
        doc = self.store.ingest(tenant, title, text=text,
                                pdf_bytes=pdf_bytes, owner_id=owner_id)
        self._save()
        return {"doc_id": doc.doc_id, "title": doc.title,
                "pages": doc.pages, "chunks": doc.chunks,
                "owner_id": doc.owner_id,
                "status": doc.status}

    def ingest_async(self, tenant: str, title: str, text: str = None,
                     pdf_bytes: bytes = None, owner_id: str = "") -> dict:
        """Create doc in `indexing` state, process in a thread, then
        flip to ready/failed. UI polls list_docs for status."""
        import hashlib as _h, threading
        doc_id = _h.sha256(f"{tenant}|{title}".encode()).hexdigest()[:12]
        doc = Document(doc_id, tenant, title, 0, 0, owner_id,
                       status="indexing")
        self.store.docs[tenant][doc_id] = doc
        self._save()

        def _finish():
            try:
                self.store.ingest(tenant, title, text=text,
                                  pdf_bytes=pdf_bytes, owner_id=owner_id)
            except Exception as e:  # surfaced in UI as failed + reason
                d = self.store.docs[tenant].get(doc_id)
                if d:
                    d.status, d.error = "failed", str(e)[:200]
            self._save()

        threading.Thread(target=_finish, daemon=True).start()
        return {"doc_id": doc_id, "title": title, "pages": 0, "chunks": 0,
                "owner_id": owner_id, "status": "indexing"}

    def list_docs(self, tenant: str, owner_id: str = None) -> list:
        return [{"doc_id": d.doc_id, "title": d.title, "pages": d.pages,
                 "chunks": d.chunks, "owner_id": d.owner_id,
                 "status": getattr(d, "status", "ready"),
                 "error": getattr(d, "error", "")}
                for d in self.store.docs.get(tenant, {}).values()
                if owner_id is None or d.owner_id == owner_id]

    def get_doc(self, tenant: str, doc_id: str):
        return self.store.docs.get(tenant, {}).get(doc_id)

    def delete_doc(self, tenant: str, doc_id: str) -> dict:
        if doc_id not in self.store.docs.get(tenant, {}):
            raise KeyError("document not found")
        del self.store.docs[tenant][doc_id]
        before = len(self.store.chunks.get(tenant, []))
        self.store.chunks[tenant] = [c for c in self.store.chunks[tenant]
                                      if c.doc_id != doc_id]
        shares = [t for t, sh in self.store.shares.items()
                  if sh["tenant_id"] == tenant and sh["doc_id"] == doc_id]
        for t in shares:
            del self.store.shares[t]
        views_before = len(self.store.views)
        self.store.views = [v for v in self.store.views
                            if not (v["tenant_id"] == tenant
                                    and v["doc_id"] == doc_id)]
        self.store.cache = {k: v for k, v in self.store.cache.items()
                            if doc_id not in k}
        self._save()
        return {"deleted": doc_id,
                "chunks_removed": before - len(self.store.chunks[tenant]),
                "shares_removed": len(shares),
                "views_removed": views_before - len(self.store.views)}

    # ------------------------------------------------ ask
    def ask(self, tenant: str, question: str, doc_id: str = None,
            allowed_doc_ids=None) -> dict:
        t0 = time.time()
        hits = self.store.search(tenant, question, top_k=8, doc_id=doc_id,
                                 allowed_doc_ids=allowed_doc_ids)
        # NIM rerank over hybrid candidates when available
        scores = nim.rerank(question, [c.text for c, _ in hits]) if hits else None
        if scores:
            hits = sorted(zip([c for c, _ in hits], scores),
                          key=lambda x: -x[1])
        result = None
        if hits:
            result = self._llm_answer(tenant, question, hits[:5])
        if result is None:  # deterministic v1 path
            result = extractive_ask(self.store, tenant, question, doc_id=doc_id,
                                    allowed_doc_ids=allowed_doc_ids)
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
                "embedding_backend": embeddings.backend_name(),
                "tenants": len(self.store.docs),
                "documents": sum(len(d) for d in self.store.docs.values()),
                "costs": self.store.costs.summary()}


    # ------------------------------------------------ auth / RBAC
    def seed_superadmin(self):
        email = os.environ.get("DOCWISE_SUPERADMIN_EMAIL",
                               "rohitkhatri404@gmail.com").strip().lower()
        password = os.environ.get("DOCWISE_SUPERADMIN_PASSWORD", "")
        if not email or not password:
            return None
        existing = self._user_by_email(email)
        if existing:
            existing["role"] = "super_admin"
            if not auth.verify_password(password, existing["password_hash"]):
                existing["password_hash"] = auth.hash_password(password)
        else:
            existing = self._create_user(email, password, "super_admin",
                                         tenant="demo")
        self._save()
        return auth.public_user(existing)

    def _user_by_email(self, email):
        email = (email or "").strip().lower()
        for u in self.users.values():
            if u["email"] == email:
                return u
        return None

    def _create_user(self, email, password, role, tenant="demo"):
        import hashlib as _h
        uid = _h.sha256(email.encode()).hexdigest()[:12]
        u = {"id": uid, "email": email.strip().lower(), "role": role,
             "tenant": tenant, "password_hash": auth.hash_password(password)}
        self.users[uid] = u
        return u

    def create_user(self, email, password, role, tenant="demo"):
        if role not in auth.ROLES:
            raise ValueError("unknown role")
        if not email or "@" not in email or len(password or "") < 8:
            raise ValueError("valid email and password (8+ chars) required")
        if self._user_by_email(email):
            raise ValueError("user already exists")
        u = self._create_user(email, password, role, tenant)
        self._save()
        return auth.public_user(u)

    def authenticate(self, email, password):
        u = self._user_by_email(email)
        if not u or not auth.verify_password(password or "",
                                             u["password_hash"]):
            return None
        token = auth.new_session_token()
        self.sessions[auth.token_hash(token)] = {
            "user_id": u["id"], "expires": auth.session_expiry()}
        self._save()
        return {"token": token, "user": auth.public_user(u)}

    def user_for_token(self, token):
        if not token:
            return None
        sess = self.sessions.get(auth.token_hash(token))
        if not sess:
            return None
        import time as _t
        if sess["expires"] < _t.time():
            del self.sessions[auth.token_hash(token)]
            self._save()
            return None
        return self.users.get(sess["user_id"])

    def logout(self, token):
        self.sessions.pop(auth.token_hash(token or ""), None)
        self._save()
        return {"ok": True}

    def list_users(self):
        return [auth.public_user(u) for u in self.users.values()]

    def set_role(self, user_id, role):
        if role not in auth.ROLES:
            raise ValueError("unknown role")
        u = self.users.get(user_id)
        if not u:
            raise KeyError("user not found")
        u["role"] = role
        self._save()
        return auth.public_user(u)

    def delete_user(self, user_id):
        if user_id not in self.users:
            raise KeyError("user not found")
        del self.users[user_id]
        self.sessions = {k: v for k, v in self.sessions.items()
                         if v["user_id"] != user_id}
        self._save()
        return {"deleted": user_id}
