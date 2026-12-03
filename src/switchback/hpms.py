"""Join FHWA HPMS AADT line segments (as GeoJSON features: {"properties": {"AADT": ...}, "geometry": {...}})
onto candidates already in data/switchback.db for one state. Shared by scripts/fetch_hpms.py (the
live Socrata API) and scripts/import_hpms.py (a manually downloaded shapefile/geodatabase)."""
import json
import math
import time

import numpy as np

from .rank import components, score
from .traffic import join_road


def utm_epsg_for(lon):
    """UTM zone for a longitude, northern hemisphere (fine for the continental US + AK + HI)."""
    zone = int((lon + 180) / 6) + 1
    return 32600 + zone


def update_candidates_with_aadt(con, cfg, state_abbr, segs, max_dist=30.0, log=print):
    """segs: {"features": [{"properties": {"AADT": float}, "geometry": {"type": ..., "coordinates": ...}}, ...]}.
    Updates metrics.aadt/aadt_coverage, components and score in place for every candidate of
    state_abbr whose geometry has a nearby, similarly-oriented HPMS segment. Returns (updated, total)."""
    rows = con.execute("SELECT id, payload FROM candidates WHERE state = ?", (state_abbr,)).fetchall()
    if not rows:
        log(f"no candidates for state={state_abbr}; ingest that state first")
        return 0, 0
    if not segs["features"]:
        log("no AADT segments to join")
        return 0, len(rows)

    lons = [c[1] for f in segs["features"] for c in _coords(f["geometry"])]
    epsg = utm_epsg_for(float(np.mean(lons))) if lons else 32618
    log(f"matching {len(rows)} candidates against {len(segs['features'])} segments (epsg {epsg})")

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    updated = 0
    for cid, payload in rows:
        cand = json.loads(payload)
        lon = np.array([p[0] for p in cand["line"]]); lat = np.array([p[1] for p in cand["line"]])
        if len(lon) < 2:
            continue
        _, assigned = join_road(lon, lat, segs, max_dist=max_dist, utm_epsg=epsg)
        vals = [a["AADT"] for a in assigned if a]
        if not vals:
            continue
        cand["metrics"]["aadt"] = float(np.median(vals))
        cand["metrics"]["aadt_coverage"] = round(len(vals) / len(assigned), 2)
        comps = components(cand["metrics"])
        cand["components"] = {k: round(v, 3) for k, v in comps.items()}
        cand["score"] = round(score(comps, cfg["weights"]), 3)
        con.execute("UPDATE candidates SET payload = ?, score = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(cand, separators=(",", ":")), cand["score"], now, cid))
        updated += 1
    con.commit()
    return updated, len(rows)


def _coords(geom):
    if geom["type"] == "LineString":
        return geom["coordinates"]
    if geom["type"] == "MultiLineString":
        return [p for part in geom["coordinates"] for p in part]
    return []
