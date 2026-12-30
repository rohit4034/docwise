# Docwise email (Resend) — routing and debugging

## The 30–31 Dec 2026 signup-email failure

Symptom: fresh signup said "Check your email" but no verification
email arrived (30 Dec, and again 31 Dec ~02:38 IST, waited 15+ min).
A diagnostic send using `RESEND_API_KEY` from the server file
`/home/opc/projects/docwise/.env` arrived in <15s from
`Docwise <noreply@shiptek.space>`. So the server key, the sender
domain, and Resend itself all work — the key effective inside the
api container was the problem.

Root cause (routing, not the key's validity): `docker-compose.yml`
had `RESEND_API_KEY=${RESEND_API_KEY}` in the api service's
`environment:` block, fed from the Dokploy env tab. Compose
`environment:` overrides `env_file:`, and `backend/entrypoint.py`
only filled gaps from the host-mounted secrets file — so whatever
value that route produced (stale, truncated, whitespace-mangled, or
empty-but-set) always won over the proven-working server key, and
the mailer failure was invisible in the UI.

## Fix (31 Dec 2026)

1. `RESEND_API_KEY` removed from compose `environment:` (do not
   re-add). `RESEND_FROM_EMAIL` keeps its compose default
   `Docwise <noreply@shiptek.space>`.
2. The working `RESEND_API_KEY` (and `RESEND_FROM_EMAIL`) were
   seeded server-side from `/home/opc/projects/docwise/.env` into
   `/home/opc/projects/docwise/.deploy/dokploy.env` (chmod 600,
   timestamped backup taken first; values never printed — verified
   by sha256 fingerprint prefix match only).
3. `backend/entrypoint.py`: non-empty values in the mounted secrets
   file (`/run/secrets/docwise.env`) now WIN over the inherited
   environment, for all keys. One predictable rule; the file is
   server-side, chmod 600, and already solely owned `DATABASE_URL`,
   `POSTGRES_PASSWORD`, `DOCWISE_SUPERADMIN_PASSWORD`. Empty file
   values never clobber a set env value. Only key names are logged.
4. Accepted ≠ delivered: live `/health` on 31 Dec showed
   `mailer_last_ok=true, mailer_last_reason=null` while nothing
   arrived in Gmail (`in:anywhere`). Either Resend accepted then
   bounced/suppressed/dropped it, or that `last_ok` was a different
   send. So the mailer now records the Resend message `id` in
   `last_status()` and, with `RESEND_DELIVERY_CHECK=on` (compose
   default), polls `GET /emails/{id}` from a daemon thread
   (+5s/+20s/+50s) logging `delivery status id=… last_event=…`
   (`delivered`/`bounced`/`complained`/`delivery_delayed`/…) and
   storing it as `last_status()["delivery"]`. Non-blocking; a
   failed check never affects signup. Note `/health` currently
   surfaces only `mailer_last_ok`/`mailer_last_reason` (service.py);
   id/delivery are in api logs + `last_status()` until health is
   extended to expose them.
5. `src/docwise/mailer.py`: failures capture Resend's error
   name **and** message (sanitized: key/Bearer/`re_…` redacted,
   length-capped), network errors include their detail, timeout is
   clamped 1–30s (default 10) and a malformed `RESEND_TIMEOUT`
   can't crash import. Logs and `mailer.last_status()` carry
   `key_fingerprint` = first 8 hex of sha256(key) so you can prove
   which key is effective without exposing it.

`NVIDIA_API_KEY` deliberately still routes via the Dokploy env tab:
that path is verified working (decision grader answering live
30 Dec) and there is no evidence the server `.env` copy is the
same/newer key. Move it the same way only after fingerprint-
comparing the two copies.

## Verify after redeploy

1. Redeploy the Docwise compose app in Dokploy (rebuild api; the
   entrypoint/compose/mailer changes must be in the pushed commit).
2. Check api container logs for
   `entrypoint: applied … RESEND_API_KEY …` (names only). If a
   Dokploy-tab value still exists, you'll also see
   `secrets file overrode inherited env for: RESEND_API_KEY` —
   that's the fix working.
3. Sign up with a fresh address (e.g. a `+tag` alias). Verification
   email should arrive within ~1 minute.
4. Api logs: `mail sent … id=<msg_id> key_fp=…` then within ~1 min
   `delivery status id=<msg_id> last_event=delivered`. Anything
   else (`bounced`, `suppressed`, still `sent`/`delivery_delayed`
   after the last poll, or `delivery still unconfirmed`) is the
   exact Resend-side reason to chase in the Resend dashboard under
   that message id.
5. `GET /health` → `mailer_last_ok: true`,
   `mailer_last_reason: null` after that send. On failure the
   reason now reads like
   `HTTPError:401:invalid_api_key:<message>` instead of silence.
6. Optional proof of key identity: compare the `key_fp=` in the
   api log line `mail sent … key_fp=6563e737` with a server-side
   fingerprint of the `.env` key:
   `python3 -c` reading the key and printing
   `hashlib.sha256(v.encode()).hexdigest()[:8]` — never print the
   key itself. (Fingerprint recorded 31 Dec 2026; it changes if the
   key is rotated.)

## Rules

- Never put `RESEND_API_KEY` back in compose `environment:` or rely
  on the Dokploy env tab for it; rotate it by editing the server
  `.env` + `.deploy/dokploy.env` (chmod 600) and redeploying.
- Never log or print key values; fingerprints and names only.
