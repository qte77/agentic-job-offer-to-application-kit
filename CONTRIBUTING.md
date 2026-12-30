# Contributing

This guide is for **human contributors**. The full command reference — run, dev, and release — is in
[§Commands](#commands) below; for the project overview see [README.md](README.md); for the
machine-facing rulebook — principles, constraints, quality gates, and the value-add-TDD rule — see
[AGENTS.md](AGENTS.md).

## Commands

The **Makefile is the source of truth** for commands — `make help` lists every target. This section
documents them; the rest of the docs link here instead of repeating commands.

### Dev loop

```bash
make install     # sync the dev environment (uv)
make check       # ruff + format-check + pyright + complexipy + offline pytest + coverage (CI parity)
make docs_lint   # markdownlint + lychee link check
make ui_check    # fast headless dashboard smoke (CSP/render/console)
make ui_e2e      # full dashboard e2e — local + remote, viewports/device/themes/interactions
make ui_shots    # regenerate the README screencast GIFs (light + dark)
```

`make docs_lint` needs two tools `uv sync` does **not** install —
[`markdownlint-cli2`](https://github.com/DavidAnson/markdownlint-cli2) (npm) and
[`lychee`](https://github.com/lycheeverse/lychee) (cargo) — run `make install_docs_tools` once
(needs `npm` + `cargo` on `PATH`). The `ui_*` targets borrow the sibling `polyfetch-scrape`
patchright venv (set `POLYFETCH_DIR`); the headless-testing dos & don'ts are in
[docs/testing-headless-ui.md](docs/testing-headless-ui.md).

### Pipeline

The full per-search run. The orchestration steps run via the Claude Code Workflow tool — see each
script's header in [`.claude/workflows/`](.claude/workflows/) for the exact `args`:

```bash
POLYFETCH_DIR=../polyfetch-scrape make ingest         # -> results/jobs-raw.json
#   scripts/ingest.sh --merge  also folds the pull into results/corpus.json (the daily-cron corpus)
make chunk                                            # -> results/batches/ + manifest.json
# With AJOA_RESULTS_DIR set, `results/` below means that dir; also pass it to both workflows as `resultsDir`.
# relevance (Workflow tool) — `make chunk` prints batchCount / batchSetId (also in results/batches/manifest.json):
#   Workflow({ scriptPath: ".claude/workflows/cc-workflow-relevance.js", args: { rootDir: ".", batchCount: <N>, batchSetId: "<id>" } })
make persist                                          # merges the recorded screens of these batches -> results/<lane>/shortlist.*
make persist FILE=<workflow-output.json>              # the same from a saved result file
# or headless: detached `claude -p` slices (SLICES / RANGES / MAX_AGENTS / MIN_FREE_MB), then
# collect them from their workflow journals + persist --merge (#342):
make relevance_headless                               # log + sessions.txt in results/run/relevance/
make relevance_collect                                # stops with a RANGES="..." re-run line on gaps
uv run ajoa-kit pack-plan --min-score 5 --json        # -> results/pack-plan.json (missing-pack work list, ADR-0005)
# tailor one shortlisted offer (Workflow tool); add `critique: true` for the draft→critique→revise pass (#272):
#   Workflow({ scriptPath: ".claude/workflows/cc-workflow-tailor-offer.js", args: { rootDir: ".", lane: "engineering", offerId: "<id>" } })
uv run ajoa-kit persist-offer --offer "<id>"          # newest recorded tailor run of that offer -> results/offers/<slug>/*.md + result.json + job-ad.json
uv run ajoa-kit persist-offer <workflow-output.json>  # the same from a saved result file
uv run ajoa-kit persist-offer results/offers/<slug>/result.json --slug <slug>  # re-render a hand-edited pack
uv run ajoa-kit ats-check results/offers/<slug>/cv.md # ATS parse-safety gate
uv run ajoa-kit render-pdf results/offers/<slug>/cv.md # optional -> cv.pdf (needs: uv sync --extra pdf)
```

Build the evidence library once, upstream, via the Stage-1 Workflow
(`.claude/workflows/cc-workflow-evidence-library.js`) → `results/evidence-library.json`.

### Polyfetch venv-borrow

The network-touching subcommands (`ingest`, `probe`, `refresh`, `verify-sources`, `discover`,
`discover-yc`, `discover-slugs`, `freelance`) lazy-import `polyfetch_scrape` and run inside the sibling
[polyfetch-scrape](https://github.com/qte77/polyfetch-scrape) venv rather than this repo's.
`scripts/ingest.sh` wraps the recipe for ingest; for the others run it directly:

```bash
AJOA_CONFIG_DIR="$PWD/config" AJOA_RESULTS_DIR="$PWD/results" PYTHONPATH="$PWD/src" \
  uv run --directory "${POLYFETCH_DIR:-../polyfetch-scrape}" \
  --with pydantic --with pydantic-settings --with defusedxml \
  python -m ajoa_kit <subcommand> [flags]
```

The borrow provides only the heavy fetch stack; the `--with` trio adds ajoa-kit's own light
deps onto that env, and the absolute `AJOA_*` paths keep output in this repo after
`--directory` switches the working directory.

### CLI subcommands

Every step is also a subcommand — `uv run ajoa-kit <cmd>` (the `make` targets wrap the
ingest/chunk/persist ones). Most take a positional path or no args; the flags:

| Subcommand | Flags / args |
|---|---|
| `ingest` | `--merge` — also fold the pull into a running `results/corpus.json` (4-state dedup-merge) · reads `config/seed.json`, else `config/default-seed.json` · injects `config/manual-jds.json` into every pull (hand-captured postings, including freelance ads from sites that are [paste-only](docs/decisions/0002-source-tos-tiers.md#tier-table); absent file is inert — see [`examples/alexis-doe`](examples/alexis-doe/README.md#adding-a-posting-no-adapter-can-reach)) |
| `chunk` | prints the relevance workflow's `args` · `--batch-size N` (default 40) · `--new` — batch only the latest-pull `corpus.json` delta (offers new or changed this pull) for an incremental re-screen (#226/#235) · `--decision-gate` — skip JDs the Jev decision model scores below 0.25 before batching; a failed call keeps the JD; skips listed in `results/decision-prefilter/skipped.jsonl` (needs `TYPESAFE_API_KEY`) |
| `collect-relevance` | `SESSIONS` — the slices' session-id file `scripts/relevance_headless.sh` writes · `--out FILE` — the combined `{"relevant": [...], "screenedBatches": [...], "batchSetId": "..."}` for `persist --merge` · reads each session's workflow journal under `~/.claude/projects/<cwd-slug>/`; exits 1 with a `RANGES="..."` re-run line when batches are missing (#342), or without one when the batches were re-chunked since the screen (#344) |
| `persist` | `FILE` — the relevance workflow result, or `--from-runs` — read every recorded screen of the current batch set (`batchSetId`) from Claude Code's run records and journals, slices included, and stopped runs that left a run record (one without a readable record cannot be used: when it screened a batch later than the recorded runs, nothing is stored; use `collect-relevance`, which keeps the higher score of two screens, not the newest); the newest screen of a batch counts, it always merges, and it exits 1 naming the missing batches (run it from the directory the session was started in; one of the two is required, #342) · `--merge` — union into the existing shortlists / `jobs-scored.json` by id instead of overwriting (#226) |
| `persist-offer` | `FILE` — the tailor workflow result, or `--offer ID` — read the newest recorded tailor run of that offer from Claude Code's run records; it prints when that run started, as a run still going may have no record yet (run it from the directory the session was started in; one of the two is required, #342) · `--slug <slug>` · writes a `jd-truncation-check.md` review aid when the source JD sat at the ingest description cap (#347) |
| `pack-plan` | writes `results/pack-plan.json`, the shortlist rows the policy selects that have no pack yet · `--min-score N` · `--max-packs N` (0 = unlimited) · `--lanes L1,L2` · `--json` — print the list · `--dry-run` — don't write the file |
| `drift-check` | — reports packs whose rendered files no longer match their `result.json` (#366) |
| `evidence-diff` | `OLD` `[NEW]` — evidence-library fields a rebuild added, removed or changed; `NEW` defaults to the live library (#414) |
| `refresh` | reconcile shortlists vs the corpus `delisted` state + each ad's own source (board list or a read-only URL re-probe), recorded as `closed_at_source` · `--lane <name>` (default: all buckets) · `--delete` (remove vs flag `stale`) · `--dry-run` · runs via the [venv-borrow](#polyfetch-venv-borrow) (the re-probe imports `polyfetch_scrape`) |
| `verify-sources` | re-probe every `config/default-seed.json` `feeds`/`ats` source (read-only, no auth), stamp `_date_verified` on the live ones, report the rest for manual triage · `--dry-run` (#217) · runs via the [venv-borrow](#polyfetch-venv-borrow) |
| `ats-check` | `FILE` — a CV markdown file |
| `render-pdf` | `FILE` — a tailored markdown file · `--out <path>` (default `<file>.pdf`) — optional Markdown→PDF export; needs the `[pdf]` extra (`uv sync --extra pdf`) |
| `lanes` | `--json` — emit the workflow `lanes` arg from `config/lanes.json` (the canonical 7 lanes) |
| `location` | `--json` — emit the workflow `location` arg from `config/location.json` (advisory; absent file is inert) |
| `tenure` | `--json` — emit the workflow `tenure` arg from `config/tenure.json` (advisory; absent file is inert, mirrors `location`) |
| `style` | `--json` — emit the tailor `style` arg from `config/style.json` |
| `prefill-fields` | `--ats <name> --slug <board> --job-id <id>` (Greenhouse schema lookup) |
| `open-offers` | tier 1 (#417, plan 012) — opens each selected shortlist offer's URL in a browser tab via stdlib `webbrowser.open` (not `render_session`, which is headless-only) · `--min-score N` · `--lanes L1,L2` · `--dry-run` — print title/company/url without opening a browser |
| `probe` | — (probe candidate slugs across ATS platforms) |
| `trend-snapshot` | — (see [§Trends data branch](#trends-data-branch)) |
| `companies-snapshot` | — company-hiring series: publishable geo-by-field + local per-company (see [§Trends data branch](#trends-data-branch)) |
| `discover` | — reads the config `discovery` source (yc-oss) → emerging/hiring company signal in `results/emerging-companies.json` (local business data, never published; needs polyfetch env) (#292) |
| `discover-yc` | follows the yc-oss hiring feed to public YC job pages → `results/yc-jobs.json` (local, never published; needs polyfetch env) · `--terms CSV` — keep only companies matching these keywords (default: all) · `--limit N` — cap the companies followed (default 0 = no cap) |
| `discover-slugs` | reads a filtered startups.gallery jobs page → the ATS slugs on it in `results/emerging-slugs.json` for human review, not compared with your seed (needs polyfetch env) · `--location LOC` · `--job-title TITLE` · `--company-name NAME` |
| `freelance` | — reads the freelancermap searches in the git-ignored `config/freelance.json`, one page each, into `results/freelance/` (`jobs-raw.json`, `corpus.json`, weekly `trends.ndjson`); never published, off when the file is absent. Format: `{"freelancermap": [{"site": "com", "query": "azure"}]}`, `site` is `de` (Germany, Austria, Switzerland) or `com` (elsewhere), at most 20 searches. Allowed only within the [ADR-0002 exception](docs/decisions/0002-source-tos-tiers.md#exception-the-private-freelancermap-reader-2026-12-26). To batch these ads for screening, set `AJOA_RESULTS_DIR` to that folder for that one `chunk` command only · runs via the [venv-borrow](#polyfetch-venv-borrow) |
| `status` | `<slug>` — set/read a local application-outcome status per offer · `--stage <applied/responded/interview/offer/rejected>` `--date <YYYY-MM-DD>` `--notes <text>` (#273) |
| `decision-prefilter` | shadow-tests a decision-model pre-filter against the last relevance screen: scores a stratified sample (half kept, half dropped) with one "fits any lane?" question and prints recall of kept offers and the share of JDs a gate would drop, per threshold · `--backend jev\|clef` (default `jev`) · `--sample N` (default 500) · `--seed N` · writes `results/decision-prefilter/<backend>.jsonl` · sends the JD text and a short candidate summary to the chosen API · gates nothing yet |

Per-adapter endpoint URLs live in `src/ajoa_kit/sources.py`; sources are ToS-tiered per
[ADR-0002](docs/decisions/0002-source-tos-tiers.md).

### Environment

| Variable | Default | Purpose |
|---|---|---|
| `AJOA_CONFIG_DIR` | `config` | where `seed.json` / `keywords.json` / `style.json` are read (the tracked `keywords.json` is canonical + published as trend keys — keep it generic; use a private dir for personal vocab) |
| `AJOA_RESULTS_DIR` | `results` | where ingest/chunk/persist artifacts (PII) are written; may be outside the repo (an absolute path, set in the shell or `.env`). The CLI, the Makefile, `scripts/*.sh` and `make preview` all honor it (shell side: `scripts/results_dir.sh`); pass the same path to the relevance and tailor workflows as `resultsDir` |
| `AJOA_PUBLIC_DATA_DIR` | `public-data` | where PII-free publishable trends are written (the only data published, #210) |
| `POLYFETCH_DIR` | `../polyfetch-scrape` | the [polyfetch-scrape](https://github.com/qte77/polyfetch-scrape) checkout the network-touching subcommands borrow (see [§Polyfetch venv-borrow](#polyfetch-venv-borrow)) |
| `PORT` | `8000` | port for `make preview` |
| `TRENDS_FORCE` | *(unset)* | `1` skips `make trends_data`'s shrink guard (which refuses a push that would drop bucket counts) for an intentional prune |
| `TRENDS_LOCAL` | *(unset)* | `1` lets `make trends_data` publish from your machine; without it only the nightly run can |
| `TYPESAFE_API_KEY` | *(unset)* | key for the TypeSafe Jev decision model used by `chunk --decision-gate` and `decision-prefilter --backend jev`; keep it in `.env` |
| `CLOUDFLARE_API_TOKEN` / `CLOUDFLARE_ACCOUNT_ID` | *(unset)* | token (Workers AI scope) and account id for `decision-prefilter --backend clef` (Cloudflare Clef-flash); keep them in `.env` |
| `.env` file | *(none)* | optional dotenv (`AppSettings.env_file`, `src/ajoa_kit/settings.py`) that sets any `AJOA_*` override above; git-ignored — keep private paths out of the repo |

The issue-triage workflow reads two repo secrets, set in the GitHub repo settings and not in `.env`:
`CF_WORKERS_AI_TOKEN` (key for the model endpoint) and `LLM_BASE_URL` (its address).

## Opening a PR

1. Branch off `main` — one topic branch per slice (`feat/…`, `docs/…`, `ci/…`).
2. Commit by topic; keep `make check` and `make docs_lint` green before pushing.
3. Add a changelog fragment (below).
4. Open the PR against `main`; wait for CI (`gh pr checks <n> --watch`).
5. Squash-merge once green.

## Changelog (per behaviour-changing PR)

Every **behaviour-changing** PR adds one [scriv](https://scriv.readthedocs.io/) fragment under
`changelog.d/` (pure docs / roadmap / CI-config tweaks are exempt):

```bash
make changelog_new   # create + stage a fragment
```

Edit it under a `### Added` / `### Changed` / `### Fixed` heading. Fragments collect into
`CHANGELOG.md` at release (see below).

## Releasing

SemVer; the version lives in `pyproject.toml` `[project].version` (mirrored in the README badge,
`src/ajoa_kit/__init__.py`, and the dashboard footer `ui/index.html` `#app-version`). `CHANGELOG.md`
is assembled by scriv from the per-PR fragments above.

**Cutting a release** (maintainer):

1. Run **bump-my-version** (`patch` / `minor` / `major`) from the Actions tab —
   `gh workflow run bump-my-version.yaml -f bump_type=patch`. It bumps `pyproject.toml` + the README
   badge + `src/ajoa_kit/__init__.py` + the dashboard footer, syncs `uv.lock`, collects the
   `changelog.d/` fragments into `CHANGELOG.md`, and opens a `chore(release): bump …` PR.
2. **Run the PR's checks.** It is bot-authored (`GITHUB_TOKEN`), so its Actions checks idle at
   `action_required` until a real-user event — push an empty commit to the bump branch
   (`git commit --allow-empty -m "ci: run checks" && git push origin HEAD:<bump-branch>`) or close +
   reopen the PR.
3. Merge on green — `gh pr merge <n> --squash --delete-branch`. **tag-release** then fires on
   `main` and tags the merge commit `vX.Y.Z` (always reachable from `main` — no tag drift).
4. Optionally publish a GitHub Release with notes from the `CHANGELOG.md` block —
   `gh workflow run publish-release.yaml -f tag=vX.Y.Z`. The default flow is tag-only.

**Releasing the current version without bumping** (e.g. the first `v0.1.0`, already declared in
`pyproject.toml`) — `tag-release` only fires on a version *change*, so collect and tag manually:

```bash
make changelog_release VERSION=0.1.0       # scriv collect -> CHANGELOG.md (deletes fragments)
# commit + merge the changelog PR, then on main:
git -c tag.gpgSign=false tag -a v0.1.0 -m "Release v0.1.0" && git push origin v0.1.0
gh workflow run publish-release.yaml -f tag=v0.1.0
```

## Trends data branch

The dashboard's real **market-trends** data lives only on the orphan **`data`** branch (never in
`ui/` or `main`). On the published site the deploy bundles it **same-origin** — `gh-pages.yaml`
copies it from the `data` branch at deploy time — so the live charts refresh whenever the site
redeploys (trigger details below). Local dev and forks fall back to fetching it at runtime from
`raw.githubusercontent.com/<owner>/<repo>/data/public-data/trends.ndjson` (auto-derived from the Pages
origin, so a fork self-hosts its own). The geo-by-field **company-hiring** series
(`hiring-{weekly,daily,monthly}.ndjson`) rides the same branch and same-origin bundling — aggregate,
**no company names** (same category as the keyword counts); the per-company breakdown stays **local**
in git-ignored `results/hiring-companies.ndjson`, never published. The nightly
`ingest-daily.yaml` refreshes and publishes them. By hand, only if that run cannot:

```bash
uv run ajoa-kit trend-snapshot      # -> public-data/trends{,-daily,-monthly}.ndjson (needs the polyfetch venv)
uv run ajoa-kit companies-snapshot  # -> public-data/hiring-{weekly,daily,monthly}.ndjson (geo-by-field) + local results/hiring-companies.ndjson
TRENDS_LOCAL=1 make trends_data     # force-push the $(TRENDS_PUBLISH) files -> the `data` branch
```

`make trends_data` refuses a push from your machine without `TRENDS_LOCAL=1`, and refuses keywords that
are neither in the tracked `config/keywords.json` nor already published. A **local** push re-triggers the Pages deploy directly, which re-bundles the fresh
same-origin trends (Pages may serve the prior copy for up to ~10 min while its cache expires). The
nightly `ingest-daily.yaml` cron pushes with `GITHUB_TOKEN`, and a `GITHUB_TOKEN` push can't
self-trigger a workflow (GitHub loop prevention), so the cron **dispatches** `gh-pages.yaml`
explicitly after its push.

The dashboard auto-derives this URL from its own Pages origin (so a fork self-hosts); append
`?base=<raw-githubusercontent-prefix>` to override it for local dev, a fork, or a custom domain.
