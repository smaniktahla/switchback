#!/usr/bin/env bash
# Nightly batch job: download one new/stale state from Geofabrik, scan it for twisty
# candidates, and regenerate the candidates file the app serves. See docs/INGEST.md.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "=== nightly_ingest $(date -u +%FT%TZ) ==="
slug=$(python3 scripts/download_state.py)
echo "ingesting: $slug"
python3 scripts/ingest_state.py "$slug"
abbr=$(python3 -c "import sys; sys.path.insert(0,'scripts'); from download_state import STATES; print(STATES['$slug'])")
python3 scripts/fetch_hpms.py "$abbr" || echo "HPMS fetch failed for $abbr; candidates keep aadt=null (neutral score)"
python3 scripts/export_candidates.py
echo "=== done ==="
