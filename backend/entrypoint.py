"""Container entrypoint: load host-mounted secrets, then exec uvicorn.

Dokploy runs `docker compose` inside its own container, so a host
absolute path in `env_file:` does not exist there and is silently
skipped when `required: false` (this took Docwise down on
2026-12-31: db never received POSTGRES_PASSWORD). Bind-mount
sources, by contrast, are resolved by the Docker daemon on the
host, so the compose file mounts the server env file at
/run/secrets/docwise.env and this entrypoint loads it into the
environment before starting the API. Existing environment values
(from Dokploy's env tab) win; the file only fills gaps.
"""
import os

SECRETS_ENV = "/run/secrets/docwise.env"


def load_env_file(path=SECRETS_ENV, environ=None):
    environ = os.environ if environ is None else environ
    loaded = []
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return loaded
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in environ:
            environ[key] = value
            loaded.append(key)
    return loaded


if __name__ == "__main__":
    keys = load_env_file()
    if keys:
        print(f"entrypoint: loaded {len(keys)} vars from {SECRETS_ENV}: "
              + ", ".join(sorted(keys)), flush=True)
    os.execvp("uvicorn", ["uvicorn", "backend.app:app",
                          "--host", "0.0.0.0", "--port", "8000"])
