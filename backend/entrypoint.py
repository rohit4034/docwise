"""Container entrypoint: load host-mounted secrets, then exec uvicorn.

Dokploy runs `docker compose` inside its own container, so a host
absolute path in `env_file:` does not exist there and is silently
skipped when `required: false` (this took Docwise down on
2026-12-31: db never received POSTGRES_PASSWORD). Bind-mount
sources, by contrast, are resolved by the Docker daemon on the
host, so the compose file mounts the server env file at
/run/secrets/docwise.env and this entrypoint loads it into the
environment before starting the API.

Precedence: non-empty values in the secrets file WIN over the
inherited environment (Dokploy env tab / compose `environment:`).

Why all keys, not just RESEND_API_KEY: the secrets file is the
server-side, chmod-600, operator-controlled source of truth - it
already solely owns DATABASE_URL / POSTGRES_PASSWORD /
DOCWISE_SUPERADMIN_PASSWORD, and it is now also where the proven-
working RESEND_API_KEY is seeded (the Dokploy-routed value's sends
never arrived on 30-31 Dec 2026 while the server .env key delivered
in <15s; see docs/EMAIL.md). A single rule ("the file wins") is
predictable and auditable; per-key exceptions are how a stale
Dokploy-tab value silently shadows the good one again. The file is
only ever written server-side, so anything in it is there on
purpose. Empty values in the file never clobber a set environment
value, so a blank placeholder line cannot blank out a working key.

Only key NAMES are ever printed, never values.
"""
import os

SECRETS_ENV = "/run/secrets/docwise.env"


def _parse_value(raw):
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


def load_env_file(path=SECRETS_ENV, environ=None):
    """Apply `path` to `environ`; file values win. Returns
    (applied, overridden) key-name lists. Missing file is a no-op
    (local dev without the bind mount)."""
    environ = os.environ if environ is None else environ
    applied, overridden = [], []
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return applied, overridden
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, _, raw = line.partition("=")
        key = key.strip()
        value = _parse_value(raw)
        if not key or not value:
            continue  # never blank out an existing value
        if key in environ and environ[key] != value:
            overridden.append(key)
        environ[key] = value
        applied.append(key)
    return applied, overridden


if __name__ == "__main__":
    applied, overridden = load_env_file()
    if applied:
        print(f"entrypoint: applied {len(applied)} vars from "
              f"{SECRETS_ENV}: " + ", ".join(sorted(applied)),
              flush=True)
    if overridden:
        print("entrypoint: secrets file overrode inherited env for: "
              + ", ".join(sorted(overridden)), flush=True)
    os.execvp("uvicorn", ["uvicorn", "backend.app:app",
                          "--host", "0.0.0.0", "--port", "8000"])
