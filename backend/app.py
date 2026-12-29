"""Docwise API — Python FastAPI backend. Laravel frontend calls this.

Tenant scope comes from X-Tenant-Key header (demo auth; production slot:
OAuth 2.1). Share-link endpoints are public by token, tenant resolved
server-side from the token, never from the client.
"""
import base64
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from fastapi import FastAPI, Header, HTTPException, UploadFile
from pydantic import BaseModel

from docwise.service import Service

app = FastAPI(title="Docwise API", version="2.0")
svc = Service(os.environ.get("DOCWISE_DATA", "/data/docwise.json"))


class IngestIn(BaseModel):
    title: str
    text: str


class AskIn(BaseModel):
    question: str
    doc_id: str = None
    viewer: str = "viewer"


def tenant(x_tenant_key: str = Header(default="demo")) -> str:
    return x_tenant_key or "demo"


@app.get("/health")
def health():
    return {"ok": True, **svc.stats()}


@app.get("/api/docs")
def docs(x_tenant_key: str = Header(default="demo")):
    return svc.list_docs(tenant(x_tenant_key))


@app.post("/api/docs")
def ingest(body: IngestIn, x_tenant_key: str = Header(default="demo")):
    try:
        return svc.ingest(tenant(x_tenant_key), body.title, text=body.text)
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/docs/upload")
async def upload(file: UploadFile, x_tenant_key: str = Header(default="demo")):
    data = await file.read()
    try:
        if file.filename.lower().endswith(".pdf"):
            return svc.ingest(tenant(x_tenant_key), file.filename, pdf_bytes=data)
        return svc.ingest(tenant(x_tenant_key), file.filename,
                          text=data.decode("utf-8", "replace"))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/ask")
def ask(body: AskIn, x_tenant_key: str = Header(default="demo")):
    return svc.ask(tenant(x_tenant_key), body.question, body.doc_id)


@app.post("/api/docs/{doc_id}/share")
def share(doc_id: str, x_tenant_key: str = Header(default="demo")):
    try:
        return svc.share(tenant(x_tenant_key), doc_id)
    except KeyError:
        raise HTTPException(404, "document not found")


@app.get("/api/docs/{doc_id}/signals")
def signals(doc_id: str, x_tenant_key: str = Header(default="demo")):
    try:
        return svc.signals(tenant(x_tenant_key), doc_id)
    except KeyError:
        raise HTTPException(404, "document not found")


@app.get("/api/shared/{token}")
def shared(token: str):
    try:
        return svc.shared_doc(token)
    except KeyError:
        raise HTTPException(404, "invalid or revoked share link")


@app.post("/api/shared/{token}/ask")
def ask_shared(token: str, body: AskIn):
    try:
        return svc.ask_shared(token, body.question, body.viewer)
    except KeyError:
        raise HTTPException(404, "invalid or revoked share link")
