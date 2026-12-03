"""Nightly step 2: find twisty candidates in one state's OSM extract and upsert them into
data/switchback.db. Reuses the existing geometry scan (switchback.discover / scan_region.scan_chain)
and ranking (switchback.rank) unchanged -- this script only generalizes the enrichment step in
scripts/mvp_build.py from the hand-picked VA/MD/WV region to an arbitrary single state, and swaps
the flat app/data/candidates.json for a SQLite store so nightly runs can upsert one state at a
time without rebuilding or restarting the server (see scripts/export_candidates.py).

State-specific traffic (AADT) lookups from scripts/mvp_build.py are VA/MD-only government APIs and
are not available for most states; candidates from this pipeline carry aadt=None, which rank.py
already treats as a neutral 0.5 score.

Usage: python scripts/ingest_state.py <geofabrik-slug>   (e.g. colorado)
"""
import hashlib
import json
import pickle
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import yaml
from scipy.spatial import cKDTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from switchback.discover import continue_road, corner_chains, dedupe, merge_adjacent, merge_touching, scan, stretch_nodes, way_graph
from switchback.rank import components, score
from switchback.roadctx import analyse, read_context
from switchback.scan import chain_ways, read_region

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "switchback.db"
MANIFEST = ROOT / "data" / "derived" / "ingest_manifest.json"
MIN_M = 3000.0
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]

sys.path.insert(0, str(ROOT / "scripts"))
from download_state import STATES  # noqa: E402


def db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS states (
        slug TEXT PRIMARY KEY, abbr TEXT, ingested_at TEXT, candidate_count INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS candidates (
        id TEXT PRIMARY KEY, state TEXT, payload TEXT NOT NULL, score REAL, updated_at TEXT)""")
    return con


def stable_id(state, road_key, lon, lat):
    h = hashlib.sha1(f"{state}:{road_key}:{round(lon, 4)}:{round(lat, 4)}".encode()).hexdigest()[:16]
    return f"{state}:{h}"


def places_lookup(places):
    """Nearest named place to a point, using a flat projection centred on this state's own places
    (fine at state scale; the old DC-fixed projection in mvp_build.py didn't generalize)."""
    cities = [p for p in places if p[3] in ("city", "town", "village")] or places
    if not cities:
        return None
    lat0 = float(np.mean([p[2] for p in cities]))
    scale_x = 111.32 * np.cos(np.radians(lat0))
    pk = np.array([[p[1] * scale_x, p[2] * 111.2] for p in cities])
    tree = cKDTree(pk)

    def nearest(lon, lat):
        x, y = lon * scale_x, lat * 111.2
        d, j = tree.query([x, y])
        p = cities[j]
        ang = (np.degrees(np.arctan2(x - pk[j][0], y - pk[j][1])) + 360) % 360
        return f"{d:.0f} km {COMPASS[int((ang + 22.5) // 45) % 8]} of {p[0]}" if d >= 1.5 else f"at {p[0]}"

    return nearest


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: ingest_state.py <geofabrik-slug>")
    slug = sys.argv[1]
    abbr = STATES.get(slug)
    if not abbr:
        sys.exit(f"unknown state slug: {slug}")

    pbf = ROOT / "data" / "raw" / f"{slug}-latest.osm.pbf"
    if not pbf.exists():
        sys.exit(f"missing extract: {pbf} (run scripts/download_state.py first)")

    out_dir = ROOT / "data" / "derived" / "by_state" / slug
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = yaml.safe_load(open(ROOT / "config" / "mvp.yml"))

    print(f"{slug}: reading ways ...", flush=True)
    ways, places = read_region(str(pbf), abbr)   # center=None: whole state, no DC-radius clip
    print(f"{slug}: {len(ways)} ways, {len(places)} named places", flush=True)
    ways_pkl = out_dir / "region_ways.pkl"
    pickle.dump((ways, places), open(ways_pkl, "wb"))

    res, long_ = scan(str(ways_pkl), cfg)
    print(f"{slug}: {len(res)} raw stretches from {len(long_)} chains", flush=True)
    stretches = dedupe(merge_adjacent(res), cfg["discovery"]["dedupe_km"])
    print(f"{slug}: {len(stretches)} candidate stretches after dedupe", flush=True)
    if not stretches:
        _record_state(slug, abbr, 0)
        return

    roads = [{**stretch_nodes(long_[s["chain_idx"]], s["lon"], s["lat"], s["s0"], s["s1"]), "state": s["state"]} for s in stretches]
    n0 = len(stretches)
    stretches, roads = merge_touching(stretches, roads, ways=ways)
    print(f"{slug}: merged {n0 - len(stretches)} touching stretches", flush=True)
    adj, loc = way_graph(ways, {s["road_key"] for s in stretches})

    print(f"{slug}: road context ...", flush=True)
    tags, way_tags = read_context(str(pbf), {n for r in roads for n in r["node_ids"]})
    nearest_place = places_lookup(places)

    con = db()
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    written = 0
    for s, r in zip(stretches, roads):
        c = analyse(r, tags, way_tags)
        cc = corner_chains(s["lon"], s["lat"])
        ev = c["event_positions"]
        hard = sorted(x for k in ("signal", "stop", "give_way", "mini_roundabout", "level_crossing") for x in ev[k])
        cum = np.array(c["cum_m"])
        L = c["length_km"] or 0.001
        gl, ga = r["node_lon"], r["node_lat"]
        pos = lambda mm: [round(float(np.interp(mm, cum, gl)), 5), round(float(np.interp(mm, cum, ga)), 5)]
        mid_lon, mid_lat = gl[len(gl) // 2], ga[len(ga) // 2]
        names = {}
        for t in c["own_way_tags"].values():
            n = t.get("name") or t.get("ref")
            if n:
                names[n] = names.get(n, 0) + 1
        refs = {t.get("ref") for t in c["own_way_tags"].values() if t.get("ref")}
        fam = sorted(refs)[0] if refs else (max(names, key=names.get) if names else s["road_key"])
        surf = {t.get("surface") for t in c["own_way_tags"].values() if t.get("surface")}
        m = {"deg_per_km": round(s["deg_per_km"]), "turns_per_km_45": round(s["turns_per_km_45"], 1), "radius_p50": round(s["radius_p50"]),
             "frac_straight": round(s["frac_straight"], 2), **cc,
             "hard_per_km": round(len(hard) / L, 2), "hard_events": {k: len(ev[k]) for k in ("signal", "stop", "give_way", "mini_roundabout", "level_crossing")},
             "pub_junctions_per_km": c["per_km"]["pub_junction"], "pub_junctions": c["counts"]["pub_junction"],
             "crossings": c["counts"]["crossing"], "longest_clear_m": round(c["runs_hard"]["longest_incl_ends_m"]),
             "speed_median_mph": c.get("speed_median_mph"), "speed_known_share": round(c["speed_known_share"], 2),
             "speed_mph_range": [min(v for v in c["edge_speed_mph"] if v), max(v for v in c["edge_speed_mph"] if v)] if any(c["edge_speed_mph"]) else None,
             "aadt": None, "aadt_coverage": 0.0, "length_km": round(L, 2)}
        comps = components(m)
        cid = stable_id(abbr, s["road_key"], mid_lon, mid_lat)
        cand = {"id": cid, "family": fam, "name": max(names, key=names.get) if names else s["road_key"], "ref": "/".join(sorted(refs)),
                "highway": s["highway"], "state": s["state"],
                "note": next((v for k, v in cfg.get("notes", {}).items() if k.lower() in (max(names, key=names.get) if names else s["road_key"]).lower()), ""),
                "where": nearest_place(mid_lon, mid_lat) if nearest_place else "",
                "surface": "/".join(sorted(surf)) or "untagged (assumed paved)",
                "metrics": m, "components": {k: round(v, 3) for k, v in comps.items()},
                "score": round(score(comps, cfg["weights"]), 3),
                "line": [[round(a, 5), round(b, 5)] for a, b in zip(r["node_lon"], r["node_lat"])],
                "ext_end": continue_road(adj[s["road_key"]], loc, r["node_ids"], r["node_ids"][-1], r["node_ids"][-2]),
                "ext_start": continue_road(adj[s["road_key"]], loc, r["node_ids"], r["node_ids"][0], r["node_ids"][1]),
                "events": {"hard": [pos(x) for x in hard]}}
        con.execute("INSERT INTO candidates (id, state, payload, score, updated_at) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, score=excluded.score, updated_at=excluded.updated_at",
                    (cid, abbr, json.dumps(cand, separators=(",", ":")), cand["score"], now))
        written += 1
    con.commit()
    print(f"{slug}: upserted {written} candidates", flush=True)
    _record_state(slug, abbr, written, con)
    con.close()


def _record_state(slug, abbr, count, con=None):
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    owns = con is None
    con = con or db()
    con.execute("INSERT INTO states (slug, abbr, ingested_at, candidate_count) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(slug) DO UPDATE SET ingested_at=excluded.ingested_at, candidate_count=excluded.candidate_count",
                (slug, abbr, now, count))
    con.commit()
    if owns:
        con.close()
    if MANIFEST.exists():
        manifest = json.loads(MANIFEST.read_text())
        if slug in manifest:
            manifest[slug]["ingested"] = True
            manifest[slug]["ingested_at"] = now
            MANIFEST.write_text(json.dumps(manifest, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
