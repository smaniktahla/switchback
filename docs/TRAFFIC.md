# Traffic (AADT) enrichment beyond VA/MD

`scripts/mvp_build.py`'s `traffic()` pulls AADT straight from VA's and MD's own open-data ArcGIS
layers. There's no equivalent for other states — not because it wasn't built, but because
nothing equivalent at nationwide scope actually exists as a live API. What we found chasing
FHWA's Highway Performance Monitoring System (HPMS), the standard nationwide AADT source:

- **No public nationwide live feature service.** The ArcGIS REST layers that come up searching
  for "HPMS AADT" are either single-state extracts someone named confusingly (an Arizona-only
  layer under a generic `HPMS_2024_Data` service name) or ad hoc per-state uploads on
  `geo.dot.gov` with inconsistent schemas and, for most folders there (`HPMS_Public_Release`,
  `NonPublicHPMS`, `HPMS_Measure`), a "Token Required" auth wall.
- **The real nationwide channel is FHWA's annual bulk release**, now under
  `highways.dot.gov/policy/policy-information/hpms/...` (moved from the old
  `fhwa.dot.gov/policyinformation/hpms/shapefiles.cfm`), distributed as per-state shapefiles/
  geodatabases you download by hand. Automated fetches from this environment got a 403 (looked
  like bot-blocking, not a real access restriction — likely fine from an ordinary browser).

So this is a **manual-download, then automated-join** workflow, not something `nightly_ingest.sh`
can do on its own: there's no stable URL to poll, and the per-state files aren't small.

## Workflow

1. Download the HPMS release for a state from FHWA (`highways.dot.gov/policy/policy-information/hpms`)
   — a shapefile .zip or file geodatabase layer with line geometry and an AADT attribute.
2. Make sure that state has already been through `scripts/ingest_state.py` (candidates need to
   exist in `data/switchback.db` before there's anything to join AADT onto).
3. Run:

   ```bash
   python scripts/import_hpms.py CO /path/to/colorado_hpms.zip
   python scripts/export_candidates.py
   ```

   `import_hpms.py` reprojects to a local UTM zone computed from the data itself (so it works
   anywhere in the US, not just VA/MD's UTM 18N), matches each candidate road's geometry against
   nearby, similarly-oriented HPMS segments (same approach as the existing VA/MD join in
   `switchback.traffic.join_road`), and writes the median AADT + match coverage back onto that
   state's candidates. Re-running it for the same state just overwrites those fields.
4. HPMS field names vary by release vintage (older shapefiles truncate to 8-character DBF names).
   The script tries several known variants (`AADT`, `AADT_VAL`, `CUR_AADT`, ...) and prints the
   actual columns it found if none match, so you can pass `--aadt-field`/`--year-field` explicitly.

## Alternative: metro-first direct state DOT APIs

If a state's HPMS release is awkward to get, or you want *more current* data than HPMS's annual
cycle for specific high-value metro areas, the other option is replicating VA/MD's approach
directly: most state DOTs publish their own AADT layer via an open ArcGIS REST endpoint (that's
literally what `src/switchback/traffic.py`'s `LAYER` constant and `mvp_build.py`'s `SHA` constant
already are, for VA and MD respectively). Adding a state means finding that state's equivalent
endpoint and adding a small `fetch_segments`-style function for it — no new infrastructure, just
more per-state glue, same tradeoff as the original VA/MD code: good freshness, zero nationwide
coverage until each state gets done by hand.

Not built here: no state DOT endpoints beyond VA/MD have been identified or wired up yet. This is
a reasonable next step if a specific metro area turns out to matter more than nationwide HPMS
coverage.
