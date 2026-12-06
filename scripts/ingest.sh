#!/usr/bin/env bash
# Stage-2 ingestion runner. Borrows polyfetch's uv environment so `polyfetch_scrape`
# imports without installing anything into this repo. Output goes to the results dir that
# scripts/results_dir.sh resolves (AJOA_RESULTS_DIR, then .env, then <repo>/results), regardless of
# the working directory `uv run --directory` switches to (which would hide the repo's .env).
#
#   POLYFETCH_DIR=../polyfetch-scrape scripts/ingest.sh
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" # repo root
POLYFETCH_DIR="${POLYFETCH_DIR:-${HERE}/../polyfetch-scrape}"
export AJOA_CONFIG_DIR="${HERE}/config"
AJOA_RESULTS_DIR="$("${HERE}/scripts/results_dir.sh")"
export AJOA_RESULTS_DIR
export PYTHONPATH="${HERE}/src"
# --with lists every ajoa_kit dep polyfetch's env doesn't ship (defusedxml stopped being
# transitive when polyfetch dropped its arXiv vertical, 6f42aa2).
exec uv run --directory "${POLYFETCH_DIR}" \
  --with pydantic --with pydantic-settings --with defusedxml \
  python -m ajoa_kit ingest "$@"
