"""Fetch FHWA HPMS AADT segments for one state directly from the live, public Socrata API and
join them onto that state's candidates in data/switchback.db.

Earlier investigation (see git history / docs/TRAFFIC.md) assumed FHWA had no public nationwide
live API and that this step needed a manual shapefile download. That was wrong: USDOT publishes
HPMS as a normal Socrata dataset per year, each with ~17-20M rows nationwide, filterable by state
and carrying line geometry directly -- an ordinary SODA query, no auth required for this volume.
This script uses the 2025 release (resource id 6uzi-vq42, all 17.4M rows confirmed year_record
2025); it supersedes scripts/import_hpms.py for the common case, which stays for a manually
downloaded release (a different vintage, or if this dataset ever moves).

Usage: python scripts/fetch_hpms.py <state_abbr> [--app-token TOKEN]
"""
import argparse
import sys
import time
from pathlib import Path

import requests
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from switchback.hpms import update_candidates_with_aadt

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "switchback.db"
RESOURCE = "https://data.transportation.gov/resource/6uzi-vq42.json"   # HPMS Spatial All Sections - 2025
PAGE = 50000

# FIPS numeric state codes, as the Socrata "stateid" field stores them (unpadded, e.g. "1" not "01").
STATE_FIPS = {
    "AL": 1, "AK": 2, "AZ": 4, "AR": 5, "CA": 6, "CO": 8, "CT": 9, "DE": 10, "DC": 11, "FL": 12,
    "GA": 13, "HI": 15, "ID": 16, "IL": 17, "IN": 18, "IA": 19, "KS": 20, "KY": 21, "LA": 22,
    "ME": 23, "MD": 24, "MA": 25, "MI": 26, "MN": 27, "MS": 28, "MO": 29, "MT": 30, "NE": 31,
    "NV": 32, "NH": 33, "NJ": 34, "NM": 35, "NY": 36, "NC": 37, "ND": 38, "OH": 39, "OK": 40,
    "OR": 41, "PA": 42, "RI": 44, "SC": 45, "SD": 46, "TN": 47, "TX": 48, "UT": 49, "VT": 50,
    "VA": 51, "WA": 53, "WV": 54, "WI": 55, "WY": 56,
}


def fetch_state(stateid, app_token=None):
    feats, offset = [], 0
    headers = {"X-App-Token": app_token} if app_token else {}
    where = f"stateid='{stateid}' AND aadt > '0'"   # resource is single-year (2025); no year filter needed
    while True:
        params = {"$where": where, "$select": "aadt,line", "$limit": PAGE, "$offset": offset}
        r = requests.get(RESOURCE, params=params, headers=headers, timeout=120)
        r.raise_for_status()
        rows = r.json()
        for row in rows:
            geom, aadt = row.get("line"), row.get("aadt")
            if not geom or not aadt:
                continue
            feats.append({"properties": {"AADT": float(aadt)}, "geometry": geom})
        offset += len(rows)
        print(f"  fetched {offset} rows, {len(feats)} with usable geometry+AADT", flush=True)
        if len(rows) < PAGE:
            break
    return {"features": feats}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("state", help="USPS state abbreviation, e.g. CO")
    ap.add_argument("--app-token", default=None, help="Socrata app token (raises the unauthenticated rate limit; optional)")
    ap.add_argument("--max-dist", type=float, default=30.0)
    args = ap.parse_args()

    stateid = STATE_FIPS.get(args.state.upper())
    if stateid is None:
        sys.exit(f"unknown state abbreviation: {args.state}")

    if not DB.exists():
        sys.exit(f"no database at {DB}; run scripts/ingest_state.py for this state first")

    print(f"fetching 2025 HPMS AADT for {args.state} (stateid={stateid}) from data.transportation.gov ...", flush=True)
    segs = fetch_state(stateid, app_token=args.app_token)
    if not segs["features"]:
        sys.exit(f"no AADT segments returned for {args.state}")

    import sqlite3
    cfg = yaml.safe_load(open(ROOT / "config" / "mvp.yml"))
    con = sqlite3.connect(DB)
    updated, total = update_candidates_with_aadt(con, cfg, args.state.upper(), segs, max_dist=args.max_dist)
    con.close()
    print(f"updated aadt on {updated}/{total} candidates in {args.state.upper()}", flush=True)


if __name__ == "__main__":
    main()
