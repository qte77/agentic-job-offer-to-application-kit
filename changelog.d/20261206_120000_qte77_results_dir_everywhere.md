### Changed

- `AJOA_RESULTS_DIR` is now honored everywhere, so the results data can live outside the kit repo.
  - The Makefile, `scripts/ingest.sh` and `scripts/relevance_headless.sh` resolve the results dir through the new `scripts/results_dir.sh` (the environment, then the `AJOA_RESULTS_DIR` line in `.env`, then `results/`, the same order as `AppSettings`). `ingest.sh` used to always write to the repo's `results/`.
  - `make preview` (`scripts/build_ui_shortlist.py`, `scripts/build_ui_companies.py`) reads the configured dir instead of a hard-coded `results/`, which made it fall back to the synthetic demo when the data was elsewhere.
  - The relevance and tailor workflows take an optional `resultsDir` arg (default `<rootDir>/results`); `make relevance_headless` passes it, and adds the dir to each `claude -p` slice with `--add-dir` (a headless probe confirmed the slice's read-only agents can read it).
  - The command examples in `CONTRIBUTING.md` and `docs/quickstart.md` note the `resultsDir` arg, and `make help` says "results dir" where it named `results/`.
