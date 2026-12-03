# Traffic (AADT) enrichment beyond VA/MD

`scripts/mvp_build.py`'s `traffic()` pulls AADT straight from VA's and MD's own open-data ArcGIS
layers. There's no equivalent for other states in that script, but a real nationwide source does
exist and is fully automated here: **FHWA's Highway Performance Monitoring System (HPMS)**,
published as an ordinary public Socrata dataset on `data.transportation.gov`.

(An earlier pass at this looked for a nationwide HPMS API under `fhwa.dot.gov`/`highways.dot.gov`
and `geo.dot.gov`'s ArcGIS services and found only single-state extracts, inconsistent schemas,
and auth walls — concluding, wrongly, that this needed a manual per-state download. The actual
dataset was just on a different host: `data.transportation.gov`, as the Socrata SODA API.)

## The dataset

- Resource id **`6uzi-vq42`**, "HPMS Spatial All Sections - 2025" — confirmed all 17.4M rows
  carry `year_record = "2025"`.
- Query endpoint: `https://data.transportation.gov/resource/6uzi-vq42.json` (standard Socrata
  SODA: `$where`, `$select`, `$limit`/`$offset` for pagination, no auth required at this volume;
  an app token via `--app-token` raises the unauthenticated rate limit if nightly runs ever need it).
- Relevant fields: `aadt`, `stateid` (unpadded numeric FIPS code as a string, e.g. `"1"` for
  Alabama), `route_id`, `county_id`, `f_system`, `line` (a GeoJSON `LineString` geometry —
  matching is purely by geometry, not by trying to reconcile route naming).
- FHWA publishes a new dataset id each year (there's a separate `42um-tgh5` for 2024); if 2025's
  id stops working, search `data.transportation.gov`'s catalog API for `HPMS Spatial All Sections`
  to find the current one and update `RESOURCE` in `scripts/fetch_hpms.py`.

## Workflow

`scripts/fetch_hpms.py <state_abbr>` fetches that state's HPMS segments by FIPS code, then calls
the shared `switchback.hpms.update_candidates_with_aadt()` (also used by `import_hpms.py` below)
to match each candidate's line geometry against nearby, similarly-oriented HPMS segments — same
approach as the existing VA/MD join in `switchback.traffic.join_road`, reprojected into whatever
UTM zone fits that state's longitude — and writes the median AADT + match coverage back onto that
state's candidates, then recomputes `components`/`score`.

`scripts/nightly_ingest.sh` now runs this automatically after every state's `ingest_state.py`
step, so traffic enrichment is nationwide and fully part of the nightly batch job — no manual
download needed for the common case.

```bash
python scripts/ingest_state.py colorado
python scripts/fetch_hpms.py CO
python scripts/export_candidates.py
```

## Fallback: a manually-downloaded release

`scripts/import_hpms.py <state_abbr> <path>` still exists for a shapefile/geodatabase you
downloaded by hand — useful for a year not in the live dataset, a state missing from it, or if
`data.transportation.gov` ever goes away and FHWA's bulk shapefile page (now under
`highways.dot.gov/policy/policy-information/hpms/...`) becomes the only option again. It shares
the same matching code, just reads a local file via geopandas instead of the API, and
auto-detects field-name variants since older shapefile vintages truncate DBF column names to 8
characters.

## Known limits either way

- Low-volume rural roads — exactly the twisty backroads this app cares about — are less likely to
  have a real traffic count and more likely to be interpolated/modeled between counted segments,
  sometimes a year or more stale. This is true of HPMS generally, not specific to how it's fetched
  here. `rank.py` already treats a missing match as neutral (0.5), not a zero.
- Matching is geometry-based (nearest, similarly-oriented segment within `--max-dist` metres), not
  an id join, since HPMS's `route_id` doesn't correspond to OSM's `ref`/`name`. A road with sparse
  HPMS coverage nearby may get `aadt_coverage` well under 1.0, or stay null if nothing matched.

## Metro-first alternative (not built)

If a specific metro area needs fresher data than HPMS's annual cycle, the other option is
replicating VA/MD's direct-DOT-API approach (`switchback.traffic`'s `LAYER` constant) for that
state's own open-data traffic layer — better freshness, but back to one-state-at-a-time glue
instead of the single nationwide HPMS pull.
