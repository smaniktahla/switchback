"""Nightly step 1: download the next US state/DC extract from Geofabrik's daily mirror.

Geofabrik publishes static *-latest.osm.pbf files that refresh once a day; this is a plain
file download, not the rate-limited Overpass API, so one state a night is simply a polite,
predictable cadence (not a limit we're dodging). A rotation manifest tracks what's been
pulled so each run advances to the next state and, once all 51 are done, starts refreshing
the oldest one.

Usage: python scripts/download_state.py [--pick-only]
Prints the chosen state slug to stdout on success.
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
MANIFEST = ROOT / "data" / "derived" / "ingest_manifest.json"
SOURCES = ROOT / "config" / "sources.yml"
BASE = "https://download.geofabrik.de/north-america/us"
UA = "Mozilla/5.0 (+switchback nightly ingest; contact: see github.com/smaniktahla/switchback)"

# Geofabrik slug -> USPS abbreviation, for every US state extract plus the District of Columbia.
STATES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "district-of-columbia": "DC",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new-hampshire": "NH", "new-jersey": "NJ", "new-mexico": "NM", "new-york": "NY",
    "north-carolina": "NC", "north-dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode-island": "RI", "south-carolina": "SC", "south-dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA",
    "washington": "WA", "west-virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
}


def load_manifest():
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text())
    return {}


def save_manifest(m):
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(m, indent=2, sort_keys=True))


def pick_next(manifest):
    """Alphabetically next never-downloaded state, else the state downloaded longest ago."""
    missing = [s for s in STATES if s not in manifest]
    if missing:
        return sorted(missing)[0]
    return min(manifest, key=lambda s: manifest[s]["downloaded_at"])


def update_sources_yml(slug, url, sha256, nbytes):
    doc = yaml.safe_load(SOURCES.read_text()) if SOURCES.exists() else {"sources": {}}
    doc.setdefault("sources", {})
    doc["sources"][slug] = {"url": url, "sha256": sha256, "bytes": nbytes}
    header = f"# OSM extracts used (last refreshed by nightly ingest {time.strftime('%Y-%m-%d')})\n"
    SOURCES.write_text(header + yaml.safe_dump(doc, sort_keys=False))


def download(slug):
    url = f"{BASE}/{slug}-latest.osm.pbf"
    RAW.mkdir(parents=True, exist_ok=True)
    dest = RAW / f"{slug}-latest.osm.pbf"
    tmp = dest.with_suffix(".pbf.tmp")
    h = hashlib.sha256()
    nbytes = 0
    with requests.get(url, headers={"User-Agent": UA}, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                f.write(chunk); h.update(chunk); nbytes += len(chunk)
    tmp.replace(dest)
    return url, h.hexdigest(), nbytes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", choices=STATES, help="download a specific state instead of the next nightly state")
    ap.add_argument("--pick-only", action="store_true", help="print the next slug without downloading")
    args = ap.parse_args()

    manifest = load_manifest()
    slug = args.state or pick_next(manifest)
    if args.pick_only:
        print(slug)
        return

    print(f"downloading {slug} ...", file=sys.stderr, flush=True)
    url, sha256, nbytes = download(slug)
    manifest[slug] = {"downloaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       "sha256": sha256, "bytes": nbytes, "ingested": False}
    save_manifest(manifest)
    update_sources_yml(slug, url, sha256, nbytes)
    print(f"{slug}: {nbytes / 1e6:.0f} MB, sha256={sha256[:12]}...", file=sys.stderr, flush=True)
    print(slug)


if __name__ == "__main__":
    main()
