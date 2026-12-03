"""Nightly step 3: regenerate app/data/candidates.json from data/switchback.db.

Keeps app/server.py unchanged (it only ever reads the JSON file) while the DB becomes the
source of truth that nightly ingests upsert into. This is the seed of "ready for realtime":
once a realtime updater exists, it upserts into the same candidates table and calls this
script (or the server reads the DB directly) instead of a full offline rebuild.
"""
import json
import sqlite3
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "switchback.db"
OUT = ROOT / "app" / "data" / "candidates.json"


def main():
    if not DB.exists():
        sys.exit(f"no database at {DB}; run scripts/ingest_state.py for at least one state first")
    cfg = yaml.safe_load(open(ROOT / "config" / "mvp.yml"))
    con = sqlite3.connect(DB)
    candidates = [json.loads(row[0]) for row in con.execute("SELECT payload FROM candidates ORDER BY score DESC")]
    states = [dict(zip(("slug", "abbr", "ingested_at", "candidate_count"), row))
              for row in con.execute("SELECT slug, abbr, ingested_at, candidate_count FROM states ORDER BY slug")]
    con.close()

    coverage = ", ".join(s["abbr"] for s in states if s["candidate_count"]) or "none ingested yet"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    json.dump({"weights": cfg["weights"], "candidates": candidates, "coverage": coverage,
               "states_ingested": states},
              open(OUT, "w"), separators=(",", ":"))
    print(f"wrote {len(candidates)} candidates across {len(states)} states to {OUT}")


if __name__ == "__main__":
    main()
