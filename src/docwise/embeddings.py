"""Open-source HuggingFace embeddings (sentence-transformers, CPU).

Primary embedding path for Docwise v2, replacing NIM embeddings (not
entitled on the account) and hashing vectors (no semantics).

Model: BAAI/bge-small-en-v1.5 by default — 33M params, 384 dims,
~133 MB on disk, MIT licensed, strong retrieval quality for its size
and comfortably CPU-friendly on a small Oracle instance. Override with
DOCWISE_EMBED_MODEL. Set DOCWISE_EMBEDDINGS=hashing to force the
deterministic fallback (tests, offline, tiny machines).

Behaviour:
- Lazy load: the model loads on first embed call, never at import.
- Cached: in-process text->vector cache; model files cached by
  sentence-transformers under HF_HOME / DOCWISE_MODEL_CACHE.
- Fallback: any failure (package missing, download blocked, OOM)
  marks the backend unavailable and callers get hashing vectors.
  The product never hard-depends on the model being present.
- bge retrieval instruction is prepended to queries only, per the
  model card; passages are embedded raw.
"""
from __future__ import annotations

import os
import threading
from typing import List, Optional, Sequence

from .core import embed as _hashing_embed

MODEL_NAME = os.environ.get("DOCWISE_EMBED_MODEL", "BAAI/bge-small-en-v1.5")
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "
_CACHE_MAX = 4096

_lock = threading.Lock()
_model = None
_failed = False
_cache: dict = {}


def _forced_hashing() -> bool:
    return os.environ.get("DOCWISE_EMBEDDINGS", "").lower() in (
        "hashing", "off", "none", "0")


def _load():
    """Load the model once; return None (and remember) on any failure."""
    global _model, _failed
    if _model is not None or _failed or _forced_hashing():
        return _model
    with _lock:
        if _model is not None or _failed:
            return _model
        try:
            cache_dir = os.environ.get("DOCWISE_MODEL_CACHE") or None
            from sentence_transformers import SentenceTransformer
            _model = SentenceTransformer(MODEL_NAME, device="cpu",
                                         cache_folder=cache_dir)
        except Exception:
            _failed = True
            _model = None
    return _model


def available() -> bool:
    """True when the HF model is loaded (triggers lazy load)."""
    return _load() is not None


def backend_name() -> str:
    if _forced_hashing():
        return "hashing"
    return f"hf:{MODEL_NAME}" if _load() is not None else "hashing"


def dimension() -> Optional[int]:
    model = _load()
    if model is None:
        return None
    try:
        fn = getattr(model, "get_embedding_dimension", None) or \
            model.get_sentence_embedding_dimension
        return int(fn())
    except Exception:
        return None


def embed_texts(texts: Sequence[str], is_query: bool = False) -> List[List[float]]:
    """Embed passages (or queries) as L2-normalised vectors.

    Falls back to hashing vectors when the model is unavailable, so
    callers always get one vector per input. Note the fallback vectors
    are a different dimension (256 vs 384); cosine() returns 0.0 on a
    dimension mismatch, so a mixed store degrades to BM25 instead of
    producing garbage scores.
    """
    texts = list(texts)
    if not texts:
        return []
    model = _load()
    if model is None:
        return [_hashing_embed(t) for t in texts]
    prefix = QUERY_INSTRUCTION if is_query else ""
    keys = [(is_query, t) for t in texts]
    missing = [t for k, t in zip(keys, texts) if k not in _cache]
    if missing:
        try:
            vecs = model.encode([prefix + t for t in missing],
                                normalize_embeddings=True,
                                show_progress_bar=False)
        except Exception:
            global _failed
            _failed = True
            return [_hashing_embed(t) for t in texts]
        if len(_cache) > _CACHE_MAX:
            _cache.clear()
        for t, v in zip(missing, vecs):
            _cache[(is_query, t)] = [float(x) for x in v]
    return [_cache[k] for k in keys]


def embed_passages(texts: Sequence[str]) -> List[List[float]]:
    return embed_texts(texts, is_query=False)


def embed_query(text: str) -> List[float]:
    return embed_texts([text], is_query=True)[0]
