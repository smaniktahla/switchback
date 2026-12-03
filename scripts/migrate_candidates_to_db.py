"""One-time migration: import an existing app/data/candidates.json (e.g. the hand-built VA/MD/WV
DC-region set from scripts/mvp_build.py) into data/switchback.db, so scripts/export_candidates.py
doesn't clobber it once nightly ingests switch the server to a DB-backed export.

Run this ONCE, before the first nightly ingest, on any host that already has a generated
app/data/candidates.json from the old region-only pipeline. Safe to re-run (upserts by id).
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "switchback.db"
SRC = ROOT / "app" / "data" / "candidates.json"


def main():
    if not SRC.exists():
        sys.exit(f"nothing to migrate: {SRC} does not exist")
    data = json.load(open(SRC))
    sys.path.insert(0, str(ROOT / "scripts"))
    from ingest_state import db  # reuse schema

    con = db()
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    n = 0
    for c in data["candidates"]:
        cid = f"legacy:{c['id']}"   # keep distinct from new stable ids; avoids collisions
        con.execute("INSERT INTO candidates (id, state, payload, score, updated_at) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, score=excluded.score, updated_at=excluded.updated_at",
                    (cid, c.get("state", ""), json.dumps({**c, "id": cid}, separators=(",", ":")), c.get("score", 0), now))
        n += 1
    con.execute("INSERT INTO states (slug, abbr, ingested_at, candidate_count) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(slug) DO UPDATE SET ingested_at=excluded.ingested_at, candidate_count=excluded.candidate_count",
                ("dc-region-legacy", "VA/MD/WV", now, n))
    con.commit(); con.close()
    print(f"migrated {n} legacy candidates into {DB}")


if __name__ == "__main__":
    main()
