#!/usr/bin/env bash
# Nightly batch job: download one new/stale state from Geofabrik, scan it for twisty
# candidates, and regenerate the candidates file the app serves. See docs/INGEST.md.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "=== nightly_ingest $(date -u +%FT%TZ) ==="
slug=$(python3 scripts/download_state.py)
echo "ingesting: $slug"
python3 scripts/ingest_state.py "$slug"
python3 scripts/export_candidates.py
echo "=== done ==="
