#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
git rev-parse HEAD
python3 --version
python3 -m pytest tests/ -q
