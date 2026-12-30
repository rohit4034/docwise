#!/usr/bin/env python3
"""Migrate the Docwise JSON store into Postgres+pgvector.

Usage (DATABASE_URL must be set in the environment; never pass it on
the command line where it lands in shell history / process lists):

    DATABASE_URL=... python3 scripts/migrate_json_to_postgres.py \
        [--json /data/docwise.json] [--backup-dir /data/backups] \
        [--replace]

Idempotent: re-running when Postgres already holds the same counts is
a no-op. Refuses to overwrite a non-empty database with different
counts unless --replace is given. The JSON file is never modified; a
timestamped backup copy is written first. Rollback is simply unsetting
DATABASE_URL and restarting the api (JSON store resumes; anything
written only to Postgres after cutover is not in the JSON).
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from docwise.pgstore import migrate_json_to_postgres


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", default=os.environ.get(
        "DOCWISE_DATA", "/data/docwise.json"))
    ap.add_argument("--backup-dir", default=None)
    ap.add_argument("--replace", action="store_true",
                    help="overwrite a non-empty Postgres store")
    args = ap.parse_args()
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        print("DATABASE_URL is not set; nothing to migrate into.",
              file=sys.stderr)
        return 2
    result = migrate_json_to_postgres(
        args.json, url, backup_dir=args.backup_dir,
        replace=args.replace)
    print(f"status: {result['status']}")
    print(f"json counts:     {result['before']}")
    print(f"postgres counts: {result['after']}")
    if result["backup"]:
        print(f"json backup: {result['backup']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
