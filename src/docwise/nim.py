"""NVIDIA NIM client with graceful fallback.

Env: NVIDIA_API_KEY (never logged), NIM_EMBED_MODEL, NIM_CHAT_MODEL,
NIM_RERANK_MODEL. Every call returns None on any failure so callers fall
back to the deterministic v1 path (hashing embeddings / extractive
answers / stub rerank). The product never hard-depends on the network.
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import List, Optional, Sequence

BASE = os.environ.get("NIM_BASE_URL", "https://integrate.api.nvidia.com/v1")
EMBED_MODEL = os.environ.get("NIM_EMBED_MODEL", "nvidia/llama-3.2-nv-embedqa-1b-v1")
CHAT_MODEL = os.environ.get("NIM_CHAT_MODEL", "qwen/qwen4-35b-a3b")
RERANK_MODEL = os.environ.get("NIM_RERANK_MODEL", "nvidia/nv-rerankqa-mistral-4b-v3")
TIMEOUT = float(os.environ.get("NIM_TIMEOUT", "20"))


def available() -> bool:
    return bool(os.environ.get("NVIDIA_API_KEY"))


def _post(path: str, payload: dict) -> Optional[dict]:
    key = os.environ.get("NVIDIA_API_KEY")
    if not key:
        return None
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def embed_texts(texts: Sequence[str], input_type: str = "passage") -> Optional[List[List[float]]]:
    out = _post("/embeddings", {"model": EMBED_MODEL, "input": list(texts),
                                "input_type": input_type, "truncate": "END"})
    if not out or "data" not in out:
        return None
    try:
        return [d["embedding"] for d in sorted(out["data"], key=lambda d: d["index"])]
    except Exception:
        return None


def chat(system: str, user: str) -> Optional[str]:
    out = _post("/chat/completions", {
        "model": CHAT_MODEL, "temperature": 0.1, "max_tokens": 600,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}]})
    if not out:
        return None
    try:
        return out["choices"][0]["message"]["content"]
    except Exception:
        return None


def rerank(query: str, passages: Sequence[str]) -> Optional[List[float]]:
    """Cross-encoder scores via NIM retrieval endpoint; None = use stub."""
    key = os.environ.get("NVIDIA_API_KEY")
    if not key:
        return None
    url = ("https://ai.api.nvidia.com/v1/retrieval/nvidia/"
           "nv-rerankqa-mistral-4b-v3/reranking")
    req = urllib.request.Request(url, data=json.dumps({
        "model": RERANK_MODEL,
        "query": {"text": query},
        "passages": [{"text": p} for p in passages]}).encode(),
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            out = json.loads(r.read().decode())
        scores = [0.0] * len(passages)
        for item in out.get("rankings", []):
            scores[item["index"]] = float(item["logit"])
        return scores
    except Exception:
        return None
