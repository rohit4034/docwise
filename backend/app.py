"""Docwise API — Python FastAPI backend. Laravel frontend calls this.

Auth: Bearer session token from POST /api/auth/login. RBAC enforced here
on every endpoint (viewer/user/admin/super_admin); tenant + owner scope
checked server-side. Share-link endpoints are public by token (viewer
read/ask), tenant resolved from the token, never from the client.
Super user seeded from DOCWISE_SUPERADMIN_EMAIL/PASSWORD env.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from fastapi import FastAPI, Header, HTTPException, UploadFile
from pydantic import BaseModel

from docwise import auth
from docwise.service import Service

app = FastAPI(title="Docwise API", version="3.0")
svc = Service(os.environ.get("DOCWISE_DATA", "/data/docwise.json"))


class IngestIn(BaseModel):
    title: str
    text: str


class AskIn(BaseModel):
    question: str
    doc_id: str = None
    viewer: str = "viewer"


class LoginIn(BaseModel):
    email: str
    password: str


class UserIn(BaseModel):
    email: str
    password: str
    role: str = "user"


class RoleIn(BaseModel):
    role: str


def current_user(authorization: str = Header(default="")) -> dict:
    token = authorization[7:] if authorization.startswith("Bearer ") else ""
    user = svc.user_for_token(token)
    if not user:
        raise HTTPException(401, "login required")
    return user


def require(user: dict, permission: str):
    if not auth.can(user["role"], permission):
        raise HTTPException(403, f"role {user['role']} cannot {permission}")


def visible_doc(user: dict, doc_id: str):
    doc = svc.get_doc(user.get("tenant", "demo"), doc_id)
    if not doc:
        raise HTTPException(404, "document not found")
    if auth.can(user["role"], "docs.read_all"):
        return doc
    if doc.owner_id == user["id"]:
        return doc
    raise HTTPException(404, "document not found")


@app.get("/health")
def health():
    return {"ok": True, **svc.stats()}


# ------------------------------------------------------------- auth
@app.post("/api/auth/login")
def login(body: LoginIn):
    result = svc.authenticate(body.email, body.password)
    if not result:
        raise HTTPException(401, "invalid email or password")
    return result


@app.post("/api/auth/logout")
def logout(authorization: str = Header(default="")):
    token = authorization[7:] if authorization.startswith("Bearer ") else ""
    return svc.logout(token)


@app.get("/api/auth/me")
def me(authorization: str = Header(default="")):
    return auth.public_user(current_user(authorization))


# ------------------------------------------------------------- users
@app.get("/api/users")
def list_users(authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "users.manage")
    return svc.list_users()


@app.post("/api/users")
def create_user(body: UserIn, authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "users.manage")
    if body.role in ("admin", "super_admin") and \
            not auth.can(user["role"], "users.assign_role"):
        raise HTTPException(403, "only super_admin assigns admin roles")
    try:
        return svc.create_user(body.email, body.password, body.role,
                               tenant=user.get("tenant", "demo"))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.patch("/api/users/{user_id}/role")
def set_role(user_id: str, body: RoleIn,
             authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "users.assign_role")
    if user_id == user["id"]:
        raise HTTPException(422, "cannot change your own role")
    try:
        return svc.set_role(user_id, body.role)
    except KeyError:
        raise HTTPException(404, "user not found")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.delete("/api/users/{user_id}")
def delete_user(user_id: str, authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "users.delete")
    if user_id == user["id"]:
        raise HTTPException(422, "cannot delete yourself")
    try:
        return svc.delete_user(user_id)
    except KeyError:
        raise HTTPException(404, "user not found")


# ------------------------------------------------------------- docs
@app.get("/api/docs")
def docs(authorization: str = Header(default="")):
    user = current_user(authorization)
    if auth.can(user["role"], "docs.read_all"):
        return svc.list_docs(user.get("tenant", "demo"))
    require(user, "docs.read_own")
    return svc.list_docs(user.get("tenant", "demo"), owner_id=user["id"])


@app.post("/api/docs")
def ingest(body: IngestIn, authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "docs.upload")
    try:
        return svc.ingest(user.get("tenant", "demo"), body.title,
                          text=body.text, owner_id=user["id"])
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/docs/upload")
async def upload(file: UploadFile, authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "docs.upload")
    data = await file.read()
    try:
        if file.filename.lower().endswith(".pdf"):
            return svc.ingest_async(user.get("tenant", "demo"), file.filename,
                                    pdf_bytes=data, owner_id=user["id"])
        return svc.ingest_async(user.get("tenant", "demo"), file.filename,
                                text=data.decode("utf-8", "replace"),
                                owner_id=user["id"])
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.delete("/api/docs/{doc_id}")
def delete_doc(doc_id: str, authorization: str = Header(default="")):
    user = current_user(authorization)
    doc = visible_doc(user, doc_id)
    if doc.owner_id == user["id"]:
        require(user, "docs.delete_own")
    else:
        require(user, "docs.delete_any")
    return svc.delete_doc(user.get("tenant", "demo"), doc_id)


@app.post("/api/ask")
def ask(body: AskIn, authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "docs.ask")
    tenant = user.get("tenant", "demo")
    if body.doc_id:
        doc = visible_doc(user, body.doc_id)
        if getattr(doc, "status", "ready") != "ready":
            raise HTTPException(409, f"document is {doc.status}")
        return svc.ask(tenant, body.question, body.doc_id)
    if auth.can(user["role"], "docs.read_all"):
        return svc.ask(tenant, body.question)
    own = {d["doc_id"] for d in svc.list_docs(tenant, owner_id=user["id"])}
    return svc.ask(tenant, body.question, allowed_doc_ids=own)


@app.post("/api/docs/{doc_id}/share")
def share(doc_id: str, authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "docs.share")
    visible_doc(user, doc_id)
    return svc.share(user.get("tenant", "demo"), doc_id)


@app.get("/api/docs/{doc_id}/signals")
def signals(doc_id: str, authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "docs.share")
    visible_doc(user, doc_id)
    return svc.signals(user.get("tenant", "demo"), doc_id)


# ------------------------------------------------------------- shared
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
