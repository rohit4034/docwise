"""Docwise RBAC: roles, permissions, password + session-token hashing.

Roles (ascending): viewer < user < admin < super_admin.
Backend enforces on every endpoint; the frontend only hides UI.
Passwords: PBKDF2-HMAC-SHA256 with per-user salt. Session tokens are
random, stored only as SHA-256 hashes, with expiry.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

ROLES = ("viewer", "user", "admin", "super_admin")
RANK = {r: i for i, r in enumerate(ROLES)}

PERMISSIONS = {
    "viewer": {"shared.ask"},
    "user": {"shared.ask", "docs.read_own", "docs.upload", "docs.ask",
             "docs.delete_own", "docs.share", "rooms.manage",
             "analytics.read", "platform.manage"},
    "admin": {"shared.ask", "docs.read_own", "docs.read_all", "docs.upload",
              "docs.ask", "docs.delete_own", "docs.delete_any",
              "docs.share", "users.manage", "rooms.manage",
              "analytics.read", "platform.manage", "audit.read"},
    "super_admin": {"shared.ask", "docs.read_own", "docs.read_all",
                    "docs.upload", "docs.ask", "docs.delete_own",
                    "docs.delete_any", "docs.share", "users.manage",
                    "users.assign_role", "users.delete", "rooms.manage",
                    "analytics.read", "platform.manage", "audit.read"},
}

SESSION_TTL = 7 * 24 * 3600


def can(role: str, permission: str) -> bool:
    return permission in PERMISSIONS.get(role, set())


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"pbkdf2${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, dk_hex = stored.split("$")
    except (ValueError, AttributeError):
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(),
                              bytes.fromhex(salt_hex), 200_000)
    return hmac.compare_digest(dk.hex(), dk_hex)


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def session_expiry() -> float:
    return time.time() + SESSION_TTL


def public_user(u: dict) -> dict:
    return {"id": u["id"], "email": u["email"], "role": u["role"],
            "name": u.get("name", ""),
            # Accounts created before self-serve signup (admin-created,
            # super user) have no flag and count as verified.
            "email_verified": bool(u.get("email_verified", True)),
            "tenant": u.get("tenant", "demo"),
            "permissions": sorted(PERMISSIONS.get(u["role"], set()))}
