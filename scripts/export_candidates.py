"""Nightly step 3: regenerate app/data/candidates.json from data/switchback.db.

Keeps app/server.py unchanged (it only ever reads the JSON file) while the DB becomes the
source of truth that nightly ingests upsert into. This is the seed of "ready for realtime":
once a realtime updater exists, it upserts into the same candidates table and calls this
script (or the server reads the DB directly) instead of a full offline rebuild.
"""
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "switchback.db"
OUT = ROOT / "app" / "data" / "candidates.json"


def public_id(stored_id):
    """Keep legacy ride references and use a separate, JS-safe range for state imports."""
    if stored_id.startswith("legacy:"):
        return int(stored_id.removeprefix("legacy:"))
    digest = hashlib.sha256(stored_id.encode()).hexdigest()
    return -int(digest[:13], 16) - 1


def main():
    if not DB.exists():
        sys.exit(f"no database at {DB}; run scripts/ingest_state.py for at least one state first")
    cfg = yaml.safe_load(open(ROOT / "config" / "mvp.yml"))
    con = sqlite3.connect(DB)
    candidates = []
    ids = set()
    for stored_id, payload in con.execute("SELECT id, payload FROM candidates ORDER BY score DESC, id"):
        candidate = json.loads(payload)
        candidate["id"] = public_id(stored_id)
        if candidate["id"] in ids:
            sys.exit(f"duplicate exported road ID for {stored_id}")
        ids.add(candidate["id"])
        candidates.append(candidate)
    states = [dict(zip(("slug", "abbr", "ingested_at", "candidate_count"), row))
              for row in con.execute("SELECT slug, abbr, ingested_at, candidate_count FROM states ORDER BY slug")]
    con.close()

    coverage = ", ".join(s["abbr"] for s in states if s["candidate_count"]) or "none ingested yet"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    staged = OUT.with_suffix(".json.tmp")
    with staged.open("w") as output:
        json.dump({"weights": cfg["weights"], "candidates": candidates, "coverage": coverage,
                   "states_ingested": states}, output, separators=(",", ":"))
    staged.replace(OUT)
    print(f"wrote {len(candidates)} candidates across {len(states)} states to {OUT}")


if __name__ == "__main__":
    main()
