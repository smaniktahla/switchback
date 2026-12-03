"""Join a manually-downloaded FHWA HPMS AADT release (shapefile/geodatabase) onto candidates
already in data/switchback.db. scripts/fetch_hpms.py, which pulls the same data live from USDOT's
Socrata API, covers the normal case -- use this only for a vintage not available there (an older
year, a state missing from the current API dataset, or if that dataset ever moves).

Usage:
    python scripts/import_hpms.py <state_abbr> <path to .zip/.shp/.gdb from FHWA's HPMS release>
        [--aadt-field NAME] [--year-field NAME]

HPMS field names vary by release vintage (some old shapefiles truncate to 8 characters for DBF).
Known variants are tried automatically; override with --aadt-field/--year-field if detection fails
(the script prints the columns it found so you can pick the right one).
"""
import argparse
import sqlite3
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from switchback.hpms import update_candidates_with_aadt

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "switchback.db"

AADT_FIELD_CANDIDATES = ["AADT", "AADT_VAL", "CUR_AADT", "AADT_CURR", "Aadt"]
YEAR_FIELD_CANDIDATES = ["YEAR_RECORD", "YEAR_RECOR", "SUBMITTALYEAR", "SUBMITYR", "DATA_YEAR"]


def pick_field(columns, candidates, explicit):
    if explicit:
        if explicit not in columns:
            sys.exit(f"--field {explicit!r} not found; columns are: {sorted(columns)}")
        return explicit
    for c in candidates:
        if c in columns:
            return c
    sys.exit(f"couldn't auto-detect a field from {candidates}; columns are: {sorted(columns)}\n"
              "pass --aadt-field/--year-field explicitly")


def to_geojson_features(gdf, aadt_field):
    feats = []
    for geom, aadt in zip(gdf.geometry, gdf[aadt_field]):
        if geom is None or aadt is None or aadt <= 0:
            continue
        feats.append({"properties": {"AADT": float(aadt)}, "geometry": geom.__geo_interface__})
    return {"features": feats}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("state", help="USPS state abbreviation, e.g. CO")
    ap.add_argument("path", help="path to the HPMS shapefile/zip/geodatabase layer")
    ap.add_argument("--aadt-field")
    ap.add_argument("--year-field")
    ap.add_argument("--max-dist", type=float, default=30.0, help="metres; segment must be within this of the road")
    args = ap.parse_args()

    import geopandas as gpd   # deferred: heavy import, and not needed for --help
    print(f"reading {args.path} ...", flush=True)
    gdf = gpd.read_file(args.path)
    print(f"{len(gdf)} features, columns: {sorted(gdf.columns)}", flush=True)
    aadt_field = pick_field(set(gdf.columns), AADT_FIELD_CANDIDATES, args.aadt_field)
    year_field = pick_field(set(gdf.columns), YEAR_FIELD_CANDIDATES, args.year_field) if not args.year_field \
        else args.year_field
    years = sorted(set(gdf[year_field].dropna())) if year_field in gdf.columns else []
    print(f"aadt field: {aadt_field!r}; year field: {year_field!r} (years present: {years})", flush=True)

    if gdf.crs is None:
        sys.exit("input has no CRS; can't reproject for distance-based matching")
    gdf = gdf.to_crs(4326)
    segs = to_geojson_features(gdf, aadt_field)
    print(f"{len(segs['features'])} segments with AADT > 0", flush=True)
    if not segs["features"]:
        sys.exit("no usable AADT segments after filtering; check --aadt-field")

    if not DB.exists():
        sys.exit(f"no database at {DB}; run scripts/ingest_state.py for this state first")
    cfg = yaml.safe_load(open(ROOT / "config" / "mvp.yml"))
    con = sqlite3.connect(DB)
    updated, total = update_candidates_with_aadt(con, cfg, args.state, segs, max_dist=args.max_dist)
    con.close()
    print(f"updated aadt on {updated}/{total} candidates in {args.state}", flush=True)
    print("run scripts/export_candidates.py to refresh app/data/candidates.json", flush=True)


if __name__ == "__main__":
    main()
