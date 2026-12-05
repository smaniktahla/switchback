# Nightly OSM ingest

Goal: keep expanding Switchback's road coverage past the original VA/MD/WV/TN/NC "within ~110
miles of DC" dataset, one US state a night, and lay the groundwork to go from a nightly batch
job to something closer to realtime.

## Why Geofabrik, not the Overpass API

Switchback already used [Geofabrik](https://download.geofabrik.de/) daily `*-latest.osm.pbf`
state extracts for its initial dataset (see `config/sources.yml`). That's the right source for
this job, not OSM's live Overpass API:

- Overpass (`overpass-api.de` and friends) is a shared, rate- and size-limited query service
  meant for small, ad-hoc queries. A "give me every highway way in a whole state" query against
  it, run nightly, is exactly the kind of bulk load its usage policy asks people not to do, and
  public instances will throttle or ban an IP that does it repeatedly.
- Geofabrik's extracts are plain static file downloads that already refresh once a day from the
  OSM planet. There's no API quota to exceed. The only "limit" that matters is being a good
  citizen of their bandwidth — one state a night, sequentially, with a real User-Agent, is well
  within that.

So "the maximum download without running afoul of OSM API limits" isn't really an API-limits
question here: a single nightly Geofabrik file fetch has no meaningful ceiling to worry about.
We still do it one state at a time because that matches the processing cost (each state scan
takes real CPU time) and gives a clean, resumable rotation.

## Pipeline

```
scripts/download_state.py   -> data/raw/<slug>-latest.osm.pbf        (one state/night, rotates
                                data/derived/ingest_manifest.json      through all 51, then refreshes
                                config/sources.yml                     the oldest)
scripts/ingest_state.py     -> data/derived/by_state/<slug>/*.pkl     (reuses the existing
                                data/switchback.db [candidates, states] geometry scan + ranking
                                                                        unchanged: switchback.discover,
                                                                        switchback.scan, switchback.rank)
scripts/fetch_hpms.py       -> data/switchback.db [candidates.aadt]   (nationwide traffic context;
                                                                        see docs/TRAFFIC.md)
scripts/export_candidates.py -> app/data/candidates.json              (what app/server.py reads;
                                                                        unchanged file format/shape)
```

`scripts/nightly_ingest.sh` runs all three in order. Install it as a systemd timer with the unit
files in `deploy/nightly-ingest/` (copy to `/etc/systemd/system/`, adjust `WorkingDirectory` to
wherever the repo is checked out on the server, then `systemctl enable --now switchback-ingest.timer`).

Twisty detection itself is **not** new: it's the same geometry-based heuristic already in
`switchback.discover.scan` / `switchback.geometry` / `config/mvp.yml` (heading change per km,
median corner radius, turn density, straight-section fraction). `ingest_state.py` only
generalizes the enrichment step from `scripts/mvp_build.py` — which was hardcoded to the VA/MD/WV
region around DC — to run against any single state's extract.

### One-time setup

If a host already has a hand-built `app/data/candidates.json` from the old
`scripts/mvp_scan.py` + `scripts/mvp_build.py` region pipeline, migrate it into the DB **once**
before the first nightly run, or the first `export_candidates.py` will overwrite it:

```bash
python scripts/migrate_candidates_to_db.py
```

### Known gaps in the generalized pipeline

- **Traffic (AADT):** `scripts/mvp_build.py`'s traffic lookup hits VA- and MD-specific
  government APIs. Those don't exist for other states, so nightly-ingested candidates carry
  `aadt: null`, which `rank.py` already scores as neutral (0.5) — not a crash, just a missing
  signal outside VA/MD.
- **Place-name proximity ("X km NE of ...")** used a flat projection fixed on DC in the old
  script; `ingest_state.py` instead centers the projection on each state's own named places, so
  it stays accurate at state scale.

## Why SQLite now, as the realtime on-ramp

The old pipeline's only datastore was a single flat `candidates.json`, rebuilt from scratch and
requiring a server restart to pick up. That doesn't survive "download overnight, add one state at
a time" without clobbering everything scanned so far, so `data/switchback.db` now holds:

- `candidates`: one row per road stretch, keyed by a **stable id** (`state:hash-of-road+midpoint`),
  upserted — so re-ingesting a state (refresh, or a future realtime updater) replaces just its own
  rows, not the whole dataset.
- `states`: which states have been ingested, when, and how many candidates came out — the
  metadata a future incremental/realtime updater needs to know what's stale.

This is deliberately the smallest step up from a flat file, not a jump to Postgres/PostGIS:
there's no current need for geo-indexed queries (the app loads the whole candidates file today),
and the existing OSM-extract-based scan is still a batch process either way. If/when "realtime"
means something more specific — e.g. consuming OSM's minutely diffs instead of daily extracts, or
serving candidates from a live spatial query instead of a JSON blob — the natural next steps are:

1. Point `app/server.py` at the DB directly (drop the JSON export step) once incremental reads
   matter more than the current "load one JSON file at startup" simplicity.
2. Replace `download_state.py`'s daily Geofabrik pull with OSM's
   [replication diffs](https://wiki.openstreetmap.org/wiki/Planet.osm/diffs) for states already
   ingested, so a changed road re-scans within minutes instead of waiting for the next rotation.

Neither is built yet — this just makes the storage shape not need to change again when they are.

## Initial contiguous U.S. catalog

Run `python scripts/bootstrap_contiguous.py --first colorado` in a staging checkout with
the production `app/data/candidates.json` copied in. This scans the lower 48 states and
DC serially, publishes a staged JSON after each successful scan, and skips completed
states when restarted. The staged export preserves existing numeric road IDs and assigns
new state roads stable negative IDs that do not conflict with hand-added roads.
This bootstrap computes road geometry and ranking. Traffic enrichment can run separately.

The catalog is independent of the GraphHopper routing graph. A state listed in the
catalog does not imply that the currently deployed router can route there.
