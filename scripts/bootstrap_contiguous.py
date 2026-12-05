"""Build a staged ranked-road catalog for the lower 48 states and DC."""

import argparse
from contextlib import closing
import sqlite3
import subprocess
import sys

from download_state import RAW, ROOT, STATES
from ingest_state import DB


def main():
    regions = [state for state in STATES if state not in {"alaska", "hawaii"}]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first", choices=regions, default="colorado", help="state to process first")
    args = parser.parse_args()
    if not DB.exists() and (ROOT / "app/data/candidates.json").exists():
        run("migrate_candidates_to_db.py")
    if DB.exists():
        run("export_candidates.py")
    for state in [args.first, *(region for region in regions if region != args.first)]:
        if DB.exists():
            with closing(sqlite3.connect(DB)) as conn:
                if conn.execute("SELECT 1 FROM states WHERE slug=?", (state,)).fetchone():
                    continue
        print(f"Building ranked roads for {state}", flush=True)
        if not (RAW / f"{state}-latest.osm.pbf").exists():
            run("download_state.py", "--state", state)
        run("ingest_state.py", state)
        run("export_candidates.py")


def run(script, *args):
    subprocess.run([sys.executable, str(ROOT / "scripts" / script), *args], check=True)


if __name__ == "__main__":
    main()
