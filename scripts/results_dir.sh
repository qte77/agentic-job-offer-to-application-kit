#!/usr/bin/env bash
# Print the results directory (PII, git-ignored) for the shell side: the Makefile and scripts/*.sh.
# Same order as ajoa_kit.settings.AppSettings: $AJOA_RESULTS_DIR, else the AJOA_RESULTS_DIR line in
# the repo's .env, else <repo>/results. A relative value is taken from the repo root.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" # repo root
dir="${AJOA_RESULTS_DIR:-}"
if [[ -z "$dir" && -f "$HERE/.env" ]]; then
  # Plain or `export`-prefixed KEY=value, optionally quoted; no inline comments.
  dir="$(sed -n 's/^\(export \)\{0,1\}AJOA_RESULTS_DIR=//p' "$HERE/.env" | tail -n 1 | tr -d '\r')"
  dir="${dir%[\"\']}"
  dir="${dir#[\"\']}"
fi
dir="${dir:-results}"
[[ "$dir" == /* ]] || dir="$HERE/$dir"
printf '%s\n' "$dir"
