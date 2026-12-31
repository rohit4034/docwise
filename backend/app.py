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

from fastapi import FastAPI, Header, HTTPException, Request, UploadFile
from pydantic import BaseModel

from docwise import auth
from docwise.service import Service

# No interactive docs/OpenAPI in production: the API surface is not
# public documentation, and schema disclosure aids attackers.
app = FastAPI(title="Docwise API", version="4.0", docs_url=None,
              redoc_url=None, openapi_url=None)


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = \
        "default-src 'none'; frame-ancestors 'none'"
    return response
# DATABASE_URL set => Postgres+pgvector store; unset => JSON file.
svc = Service(os.environ.get("DOCWISE_DATA", "/data/docwise.json"),
              database_url=os.environ.get("DATABASE_URL", ""))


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


class RegisterIn(BaseModel):
    name: str
    email: str
    password: str


class TokenIn(BaseModel):
    token: str


class EmailIn(BaseModel):
    email: str


class ResetIn(BaseModel):
    token: str
    password: str


def client_ip(request: Request) -> str:
    # The Laravel frontend forwards the real visitor IP; the API itself
    # is not publicly exposed (compose expose only), so trusting the
    # forwarded header from the web container is safe here.
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else ""


class UserIn(BaseModel):
    email: str
    password: str
    role: str = "user"


class RoleIn(BaseModel):
    role: str


def current_user(authorization: str = Header(default=""), x_api_key: str = Header(default="")) -> dict:
    if isinstance(x_api_key, str) and x_api_key:
        user = svc.user_for_api_key(x_api_key)
        if user:
            return user
        raise HTTPException(401, "invalid api key")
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
@app.post("/api/auth/register")
def register(body: RegisterIn, request: Request):
    try:
        return svc.register(body.name, body.email, body.password,
                            client_ip=client_ip(request))
    except PermissionError as e:
        raise HTTPException(429, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/auth/verify-email")
def verify_email(body: TokenIn):
    try:
        return svc.verify_email(body.token)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/auth/resend-verification")
def resend_verification(body: EmailIn, request: Request):
    try:
        return svc.resend_verification(body.email,
                                       client_ip=client_ip(request))
    except PermissionError as e:
        raise HTTPException(429, str(e))


@app.post("/api/auth/forgot-password")
def forgot_password(body: EmailIn, request: Request):
    try:
        return svc.request_password_reset(body.email,
                                          client_ip=client_ip(request))
    except PermissionError as e:
        raise HTTPException(429, str(e))


@app.post("/api/auth/reset-password")
def reset_password(body: ResetIn):
    try:
        return svc.reset_password(body.token, body.password)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/auth/login")
def login(body: LoginIn, request: Request):
    try:
        result = svc.authenticate(body.email, body.password,
                                  client_ip=client_ip(request))
    except PermissionError as e:
        if str(e).startswith("email_not_verified"):
            raise HTTPException(403, str(e))
        raise HTTPException(429, str(e))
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
    return svc.list_users(actor=user)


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
def docs(authorization: str = Header(default=""), x_api_key: str = Header(default="")):
    user = current_user(authorization, x_api_key)
    if auth.can(user["role"], "docs.read_all"):
        return svc.list_docs(user.get("tenant", "demo"))
    require(user, "docs.read_own")
    return svc.list_docs(user.get("tenant", "demo"), owner_id=user["id"])


@app.post("/api/docs")
def ingest(body: IngestIn, authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "docs.upload")
    if len(body.title) > 300 or len(body.text) > 2_000_000:
        raise HTTPException(413, "title or text too large")
    try:
        svc.check_usage(user, "uploads")
    except PermissionError as e:
        raise HTTPException(429, str(e))
    try:
        return svc.ingest(user.get("tenant", "demo"), body.title,
                          text=body.text, owner_id=user["id"])
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/docs/upload")
async def upload(file: UploadFile, room_id: str = "",
                 authorization: str = Header(default=""),
                 x_api_key: str = Header(default="")):
    user = current_user(authorization, x_api_key)
    require(user, "docs.upload")
    try:
        svc.check_usage(user, "uploads")
    except PermissionError as e:
        raise HTTPException(429, str(e))
    max_bytes = int(os.environ.get("DOCWISE_MAX_UPLOAD_BYTES",
                                   str(25 * 1024 * 1024)))
    if file.size is not None and file.size > max_bytes:
        raise HTTPException(413, "file too large")
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(413, "file too large")
    try:
        return svc.ingest_async(user.get("tenant", "demo"), file.filename,
                                data=data, filename=file.filename,
                                owner_id=user["id"], room_id=room_id)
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
def ask(body: AskIn, authorization: str = Header(default=""), x_api_key: str = Header(default="")):
    user = current_user(authorization, x_api_key)
    require(user, "docs.ask")
    try:
        svc.check_usage(user, "questions")
    except PermissionError as e:
        raise HTTPException(429, str(e))
    if len(body.question or "") > 2000:
        raise HTTPException(413, "question too long")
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


class ShareIn(BaseModel):
    viewer_email: str = ""
    expires_in_days: float = 0
    allow_download: bool = True
    allow_ask: bool = True


@app.post("/api/docs/{doc_id}/share")
def share(doc_id: str, body: ShareIn = ShareIn(),
          authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "docs.share")
    visible_doc(user, doc_id)
    return svc.share(user.get("tenant", "demo"), doc_id,
                     viewer_email=body.viewer_email,
                     expires_in_days=body.expires_in_days,
                     allow_download=body.allow_download,
                     allow_ask=body.allow_ask, actor=user["id"])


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
    except KeyError as e:
        raise HTTPException(404, str(e))


class PageViewIn(BaseModel):
    viewer: str = "viewer"
    page: int = 1
    seconds: float = 0


@app.post("/api/shared/{token}/page-view")
def shared_page_view(token: str, body: PageViewIn):
    try:
        s = svc._valid_share(token)
    except KeyError as e:
        raise HTTPException(404, str(e))
    svc.record_page_view(s["tenant_id"], s["doc_id"],
                         body.viewer[:200], body.page, body.seconds)
    svc._save()
    return {"ok": True}


@app.post("/api/shared/{token}/ask")
def ask_shared(token: str, body: AskIn):
    if len(body.question or "") > 2000:
        raise HTTPException(413, "question too long")
    try:
        return svc.ask_shared(token, body.question, body.viewer)
    except PermissionError as e:
        raise HTTPException(
            429 if "too many" in str(e) else 403, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


# ------------------------------------------------------------- v4
class RoomIn(BaseModel):
    name: str


class RoomAssignIn(BaseModel):
    room_id: str = ""


class ApiKeyIn(BaseModel):
    name: str = "default"


class WebhookIn(BaseModel):
    url: str
    events: list = None


@app.get("/api/rooms")
def rooms(authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "rooms.manage")
    return svc.list_rooms(user.get("tenant", "demo"))


@app.post("/api/rooms")
def create_room(body: RoomIn, authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "rooms.manage")
    try:
        return svc.create_room(user.get("tenant", "demo"), body.name,
                               owner_id=user["id"])
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/docs/{doc_id}/room")
def assign_room(doc_id: str, body: RoomAssignIn,
                authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "rooms.manage")
    visible_doc(user, doc_id)
    try:
        return svc.assign_room(user.get("tenant", "demo"), doc_id,
                               body.room_id, actor=user["id"])
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/docs/{doc_id}/summary")
def doc_summary(doc_id: str, authorization: str = Header(default="")):
    user = current_user(authorization)
    doc = visible_doc(user, doc_id)
    return {"doc_id": doc_id, "summary": getattr(doc, "summary", ""),
            "suggested_questions":
                getattr(doc, "suggested_questions", [])}


@app.get("/api/analytics")
def analytics(authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "analytics.read")
    owner = None if auth.can(user["role"], "docs.read_all") else user["id"]
    return svc.analytics(user.get("tenant", "demo"), owner_id=owner)


@app.get("/api/evals")
def evals(authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "analytics.read")
    return svc.eval_dashboard()


# ---- eval review queue (self-learning harness, docs/EVAL_HARNESS.md)
# Candidates mined from failures/abstentions/grader disagreements and
# threshold-calibration proposals wait here for a human. Admin and
# super_admin only. Approving a candidate runs verification first and
# promotes to evals/golden_promoted.jsonl; approving a threshold
# proposal is the only path that changes evals/thresholds.json. Every
# decision is audit-logged (evals/audit_log.jsonl).
class ReviewDecisionIn(BaseModel):
    reason: str = ""
    edits: dict = None


def _review_queue():
    from docwise.harness import ReviewQueue
    return ReviewQueue()


def _require_admin(user: dict):
    if user["role"] not in ("admin", "super_admin"):
        raise HTTPException(
            403, "eval review queue is admin/super_admin only")


@app.get("/api/evals/review")
def evals_review(status: str = "",
                 authorization: str = Header(default="")):
    user = current_user(authorization)
    _require_admin(user)
    return _review_queue().list(status=status or None)


@app.get("/api/evals/review/audit")
def evals_review_audit(limit: int = 100,
                       authorization: str = Header(default="")):
    user = current_user(authorization)
    _require_admin(user)
    return {"audit": _review_queue().audit_log(limit)}


@app.post("/api/evals/review/candidates/{cand_id}/approve")
def evals_review_approve_candidate(cand_id: str, body: ReviewDecisionIn,
                                   authorization: str = Header(default="")):
    user = current_user(authorization)
    _require_admin(user)
    try:
        return _review_queue().decide_candidate(
            cand_id, approve=True, actor=user["email"],
            reason=body.reason, edits=body.edits)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/evals/review/candidates/{cand_id}/reject")
def evals_review_reject_candidate(cand_id: str, body: ReviewDecisionIn,
                                  authorization: str = Header(default="")):
    user = current_user(authorization)
    _require_admin(user)
    try:
        return _review_queue().decide_candidate(
            cand_id, approve=False, actor=user["email"],
            reason=body.reason)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/evals/review/thresholds/{prop_id}/approve")
def evals_review_approve_threshold(prop_id: str, body: ReviewDecisionIn,
                                   authorization: str = Header(default="")):
    user = current_user(authorization)
    _require_admin(user)
    try:
        return _review_queue().decide_threshold(
            prop_id, approve=True, actor=user["email"],
            reason=body.reason)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/evals/review/thresholds/{prop_id}/reject")
def evals_review_reject_threshold(prop_id: str, body: ReviewDecisionIn,
                                  authorization: str = Header(default="")):
    user = current_user(authorization)
    _require_admin(user)
    try:
        return _review_queue().decide_threshold(
            prop_id, approve=False, actor=user["email"],
            reason=body.reason)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/api/audit")
def audit(authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "audit.read")
    return svc.audit_log(user.get("tenant", "demo"))


@app.get("/api/usage")
def usage(authorization: str = Header(default="")):
    return svc.usage_for(current_user(authorization))


@app.get("/api/api-keys")
def api_keys(authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "platform.manage")
    return svc.list_api_keys(user)


@app.post("/api/api-keys")
def create_api_key(body: ApiKeyIn = ApiKeyIn(),
                   authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "platform.manage")
    return svc.create_api_key(user, body.name)


@app.delete("/api/api-keys/{key_id}")
def revoke_api_key(key_id: str, authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "platform.manage")
    try:
        return svc.revoke_api_key(user, key_id)
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/webhooks")
def webhooks(authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "platform.manage")
    return svc.list_webhooks(user.get("tenant", "demo"))


@app.post("/api/webhooks")
def create_webhook(body: WebhookIn,
                   authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "platform.manage")
    try:
        return svc.create_webhook(user, body.url, body.events)
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.delete("/api/webhooks/{webhook_id}")
def delete_webhook(webhook_id: str,
                   authorization: str = Header(default="")):
    user = current_user(authorization)
    require(user, "platform.manage")
    try:
        return svc.delete_webhook(user.get("tenant", "demo"), webhook_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
