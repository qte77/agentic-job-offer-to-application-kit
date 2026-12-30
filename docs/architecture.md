# Architecture — agentic-job-offer-to-application-kit

A generic pipeline (config → Python engine → results) with LLM/agent phases. Claude Code is the
on-demand orchestrator (Workflow-tool scripts), but the phases are described agent-agnostically so
other coding agents can drive them.

The repo follows a four-layer separation — backend / CLI / orchestration / UI, one-way imports
only — per [ADR-0001](decisions/0001-backend-cli-ui-separation.md). Ingest source ToS/ToU tiers are
governed by [ADR-0002](decisions/0002-source-tos-tiers.md).

## Pipeline

```mermaid
flowchart TD
  ext[("ATS / feed / aggregator APIs<br/>public no-auth GET")] -->|fetch| poly[("polyfetch-scrape<br/>httpx → curl_cffi → headless")]
  seed["config/seed.json<br/>(+ default-seed.json)"] --> ingest["ingest.py<br/>adapters · pre-filter · dedupe"]
  kw["config/keywords.json"] -. vocab .-> ingest
  poly --> ingest
  ingest --> raw["results/jobs-raw.json<br/>active pull"]
  ingest -->|"--merge"| corpus["results/corpus.json<br/>incremental corpus #164"]
  corpus --> digest["results/daily-summary.md<br/>local-only #175"]
  raw --> chunk["chunk.py"] --> batches["results/batches/*.json"]
  ev["results/evidence-library.json<br/>Stage 1"] --> rel["cc-workflow-relevance.js<br/>parallel LLM screen"]
  batches --> rel --> short["results/LANE/shortlist (json + md)"]
  short --> refresh["refresh.py<br/>flag/expire stale (#214)"]
  corpus --> refresh
  short --> tailor["cc-workflow-tailor-offer.js<br/>per-offer tailor"]
  ev --> tailor --> offers["results/offers/SLUG/*.md<br/>+ ats-check"]
  corpus --> trends["trend-snapshot.py<br/>keyword-only, by first_seen"]
  raw -. fallback .-> trends
  trends --> ndjson["public-data/trends.ndjson<br/>week + counts"]
  trends --> dndjson["public-data/trends-daily.ndjson<br/>date + counts"]
  ndjson -->|aggregate only| dbranch["data branch"] --> ui["ui/ dashboard"]
  dndjson -->|aggregate only| dbranch
```

Everything under `results/` stays off every branch (git-ignored locally; a GHA artifact across runs, which anyone signed in to GitHub can download on a public repo) —
it holds your private application data, plus public job ads that can name a recruiter or their contact
details. The aggregate counts are written to `public-data/` (PII-free) and are the only data that crosses to the public `data` branch — see
[Systems & data boundaries](#systems--data-boundaries).

Run-once upstream: `cc-workflow-evidence-library.js` → `results/evidence-library.json`.

Side branch (any time after ingest): `ajoa-kit trend-snapshot` reads `results/corpus.json` when present
(bucketing by each JD's `first_seen`), else falls back to `results/jobs-raw.json` (`posted_at`) →
aggregate keyword-only `public-data/trends.ndjson` (per ISO week) **and** `public-data/trends-daily.ndjson` (per
day). Weekly is **rolled up from the daily buckets** (`weekly_from_daily`), so the two series can't
disagree; counts are the config-driven vocabulary — no JD content.

> **Trend-history caveat (#191).** Buckets are keyed by `first_seen` (when we first saw a JD), stored
> only in the running `results/corpus.json` — a time-limited GHA artifact. The **first** run stamps
> every JD with the run date: an inherent one-off **seed spike** (2026-06-27) that dwarfs daily inflow.
> Not every jump is an artifact, though — a large rise can be **genuine** new inflow (2026-07-01 was
> ~1.6k real new postings, verified absent from the 06-30 corpus), and a failed-cron day leaves a gap
> (2026-07-04). The real hazard is a cron lapse past the artifact retention re-stamping every JD (a
> **silent reset**); the cron now fails loud rather than reseeding (#270), and a durable corpus store
> is the fuller fix (#191). These effects are baked in — the true first-seen history can't be
> reconstructed from the aggregate series.

**Two-stage trim (cost model):** cheap deterministic pre-filter → LLM relevance screen →
expensive tailoring only on the shortlist. Optionally, `chunk --decision-gate` adds a step before
the LLM screen: a decision model (TypeSafe Jev) scores each JD's fit for cents, and confident
misfits (below 0.25) are left out of the batches (`src/ajoa_kit/decision_prefilter.py`).

## User flow

```mermaid
flowchart TD
  ev["Build evidence library<br/>(Stage 1 workflow)"] --> g1{"GATE 1<br/>review evidence-library.json"}
  g1 --> cfg["Author config/seed.json<br/>(+ style / keywords)"]
  cfg --> ing["ajoa-kit ingest (--merge)"] --> chu["ajoa-kit chunk"]
  chu --> rel["relevance workflow (LLM screen)"]
  rel --> g2{"GATE 2<br/>persist + review shortlist"}
  g2 --> pick["pick an offer to tailor"] --> tai["tailor workflow (LLM)"]
  tai --> g3{"GATE 3<br/>review CV / cover / gap / ats-check"}
  g3 --> g4{"GATE 4<br/>fill prefill-pack by hand"}
  g4 -.->|"optional"| open["ajoa-kit open-offers<br/>tier 1: webbrowser.open, #417"]
  g4 --> sub["manual submit on the ATS site"]
  open -.-> sub
  ing -. any time .-> tr["trend-snapshot → data branch → dashboard"]
```

The pipeline is **human-gated at four points** and ends in a manual submission — no automation crosses
into actually applying (see [research.md §Delivery](research.md#delivery)). `open-offers` (#417,
plan 012) is an optional convenience before that manual step — it opens each selected offer's URL
in the human's own browser via stdlib `webbrowser.open`, with zero automated interaction with the
target site. Plan 012 also designed two further tiers (locate/highlight fields, then script values
into fields) but deferred both: any headless-browser interaction with a real ATS form — even
read-only field-location — carries a bot-detection/account-flagging risk to the candidate, so
they're not built; see the plan's "Scope change" section.

## Three mechanics that define it

1. **Orchestration = Claude Code Workflow tool, not make/node.** Workflows run via
   `Workflow({ scriptPath: '.claude/workflows/cc-workflow-*.js', args })`, resumable and cached by run
   id; subagents are inline `agent()` calls — no `.claude/agents/*.md`, no team mode. The `.js`
   scripts are the reference implementation; the phases are documented agent-agnostically.
2. **The evidence library is structured data.** `cc-workflow-evidence-library.js` returns the `LIB`
   object (skill clusters, master CV bullets, per-lane angles, gaps) written to
   `results/evidence-library.json` — the retrieval source of truth the relevance and tailor steps read.
3. **A web-access layer wraps polyfetch.** `src/ajoa_kit/sources.py` fetches via `polyfetch-scrape`
   (httpx → curl_cffi → headless), invoked with `uv run --directory $POLYFETCH_DIR` — never vendored.
   Feed/API-first, no-auth, GET only; each record carries `fetched_backend` for tier monitoring.
   Every fetch goes through `src/ajoa_kit/polite.py` `polite_fetch`, which obeys robots.txt
   (`User-agent: *`) and spaces requests per host by max(1 s, `Crawl-delay`) (#454).

## Data contracts

What crosses each boundary, and whether it is validated. Only a handful are pydantic today (see
**Typed today** below); the L3 workflows validate `agent()` outputs with inline JSON Schema, but that guarantee
is **lost when Python reads the result file back**. The future direction — pydantic parse-on-read at
every cross-layer boundary — is [ADR-0003](decisions/0003-data-contract-enforcement.md) (designed, not
built).

| Contract | Defined at | Typed? | Producer → consumer | Artifact |
|---|---|---|---|---|
| JD record | `normalize.record()` | dict — untyped | adapters → corpus / chunk / trends | `results/jobs-raw.json` |
| Corpus record | `corpus.merge_corpus` | dict + `first_seen` / `last_seen` / `last_changed` / `content_hash` | ingest `--merge` → trends / chunk / next run | `results/corpus.json` |
| Daily digest | `corpus.summarize_changes` + `render_daily_summary` | dict → markdown | ingest `--merge` → human | `results/daily-summary.md` (local-only) |
| Trends week | `models.WeekCounts` | **pydantic** (write-side) | trend-snapshot → dashboard | `public-data/trends.ndjson` |
| Trends day | `models.DayCounts` | **pydantic** (write-side) | trend-snapshot → dashboard (#187) | `public-data/trends-daily.ndjson` |
| Trends month | `models.MonthCounts` | **pydantic** (write-side) | trend-snapshot → dashboard (#188) | `public-data/trends-monthly.ndjson` |
| Batches + manifest | `chunk.main` | batches: dict, read back as **pydantic** `ScreenedJd`; manifest: **pydantic** `BatchManifest` (`batch_set_id`, #344) | chunk → relevance → persist | `results/batches/*.json` |
| Shortlist | relevance.js schema / `persist_scored` / `refresh` | JSON-Schema (JS) → **pydantic** `ScoredItem` parse-on-read (persist + merge/refresh re-reads) + `stale`/`last_checked` (#214) + `closed_at_source` (#562) + `deadline`/`deal_breaker` (#271) | relevance → persist → refresh → dashboard | `results/LANE/shortlist.json` / `.md` |
| Workflow journal | Claude Code (undocumented format) / `workflow_runs` | JSONL → **pydantic** `JournalEntry`, rows via `parse_relevant` (parse-on-read) | relevance → `collect-relevance` (headless) / `persist --from-runs` (#342) | `~/.claude/projects/<cwd-slug>/<session>/subagents/workflows/*/journal.jsonl` |
| Workflow run record | Claude Code (undocumented format) / `workflow_runs` | JSON → **pydantic** `RunRecord` (parse-on-read) | tailor → `persist-offer --offer`; relevance → `persist --from-runs` (#342) | `~/.claude/projects/<cwd-slug>/<session>/workflows/<runId>.json` |
| Offer pack | tailor.js schema / `persist_offer` | JSON-Schema (JS) → dict (Py) | tailor → persist | `results/offers/SLUG/*.md` |
| `must_haves` | tailor.js / `coverage.py` | JSON-Schema (JS) → dict (Py) | tailor → coverage | `coverage-report.md` |
| Evidence library `LIB` | `cc-workflow-evidence-library.js` | JSON-Schema (JS) | Stage 1 → relevance / tailor | `results/evidence-library.json` |
| App settings | `settings.AppSettings` | **pydantic-settings** | every entry point | — (env / cwd) |
| Position lanes | `ingest.load_lanes` / `models.Lane` | **pydantic** | human → relevance / evidence (`cfg.lanes`) | `config/lanes.json` |
| Location policy | `ingest.load_location` / `models.LocationPolicy` | **pydantic** | human → relevance (`args.location`; advisory, inert without `authorizedIn`) | `config/location.json` |
| Tenure policy | `ingest.load_tenure` / `models.SeniorityPolicy` | **pydantic** | human → relevance (`args.tenure`; advisory, inert without `longestTenureYears > 0`) | `config/tenure.json` |
| Manual JDs | `ingest.load_manual_jds` / `models.ManualJd` | **pydantic** | human → ingest (injected into every pull) | `config/manual-jds.json` |
| seed / keywords / style | `sources.load_sources` / `ingest.load_keywords`, `models.StyleBrief` | untyped / **pydantic** | human → ingest / tailor | `config/*.json` |

**Typed today:** `AppSettings`, `WeekCounts` (write), `Lane` + `LocationPolicy` + `SeniorityPolicy` + `ManualJd` (config), `StyleBrief` (tailor), and the
shortlist items (`ScoredItem`, parse-on-read through persist + merge/refresh, #271). **JS-schema'd at the `agent()`
boundary but untyped on Python re-read:** offer pack, `must_haves`, evidence library.
**Untyped:** the JD/corpus records (the highest-volume boundary), batches, and the remaining config
files. ADR-0003 ranks the hardening: `JobRecord` → `ScoredResult` envelope → shared
`must_haves` model → config-entry models. The single `config/lanes.json` lane source shipped (#195 —
pydantic `Lane` + `load_lanes`), the `persist_scored` lane-membership check against it ships too
(a hallucinated `best_lane` is blanked to `unsorted/`), and the shortlist items are now typed
`ScoredItem` end-to-end (#271); `JobRecord` typing remains the next ADR-0003 item.

## Patterns

- **Pure core, injected `today`** — `corpus.merge_corpus` / `summarize_changes` take the date as an
  argument (the caller passes `date.today()`), so L1 is deterministic and testable; no `datetime.now()`.
- **Lazy `polyfetch_scrape` import** — `sources.get_json` / `get_bytes` import the fetch stack *inside*
  the function, so the pure logic (and its tests) import offline.
- **Warn-and-continue** — `ingest.collect` wraps each source pull; one bad source lands in `failures`
  and never aborts the run.
- **Dispatch tables** — `sources.ATS` / `sources.AGGREGATORS` map a source-type string to its adapter;
  `load_sources` drives them from the seed.
- **Config-SSOT vocabulary** — the tracked `config/keywords.json` is canonical;
  `ingest.load_keywords` falls back to the in-code mirror in `defaults.py` (a drift-guard test keeps
  file and mirror equal); `trend_snapshot` reuses it. `ingest.load_lanes` follows the same shape
  (`config/lanes.json` → `defaults.DEFAULT_LANES`).
- **Upsert-by-key** — `corpus.merge_corpus` (by JD `id`, four states) and `trend_snapshot.upsert_week`
  (by ISO week) replace in place while preserving the rest.
- **Record factory** — `normalize.record()` is the single fixed-shape dict every adapter emits
  (`canonical_url` applied at construction).
- **Run-scoped artifacts** — `results/` is git-ignored and handed between steps (and across CI runs) as
  a GHA artifact, never inlined into the orchestrator.
- **Defensive `args` parse** — each L3 workflow script `JSON.parse`s `args` when the Workflow tool
  passes it as a string.
- **Pydantic for published / config contracts** — `WeekCounts` (keeps JD content out of the trends feed
  by construction) and `AppSettings`.

## Systems & data boundaries

**External systems:** `polyfetch-scrape` (the fetch stack, borrowed via `uv run --directory`, never
vendored); public no-auth ATS / feed / aggregator endpoints (read-only GET); GitHub Actions (CI + the
daily `ingest-daily` cron); the orphan `data` branch; gh-pages (the dashboard).

**Data / PII boundary** (paths in [Data layout](#data-layout)):

- `config/` and `results/` are git-ignored — your inputs and every generated artifact stay off `main`.
- The corpus crosses runs only as a **GHA artifact**. On a public repo that is **not private**: it holds only
  public job ads, no candidate data. Those ads can include a recruiter's contact details. The local-only `daily-summary.md` (#175)
  names companies/titles and is never uploaded or pushed.
- `results/` is private; the publishable aggregate counts live in a
  separate git-ignored, PII-free **`public-data/`** dir (#210). Only those reach the **`data` branch**
  — `make trends_data` builds the tree from `public-data/` and a **tree-allowlist guard** aborts the
  push unless it contains only the six `TRENDS_PUBLISH` files, `scripts/check_trends.py` refuses any content that is not a
  committed keyword or `place · field` count (it knows the fields, but can't tell a place from other short
  text), and a local push needs `TRENDS_LOCAL=1`.
- `scripts/check_contact_data.py` fails CI on an email address or phone number in a tracked file, or
  in the author, committer, message or added lines of new commits. It runs after the push, so run
  `python3 scripts/check_contact_data.py origin/main..HEAD` first. It finds numbers with a country
  code, common European and US formats, and other numbers only after a word such as "phone"; it cannot
  recognise names or CV text. It skips `*.lock` and font files, `vendor/` folders, UTF-16
  text, text added while resolving a merge in a file git treats as binary and, in the scan of current
  files, any file with a NUL byte.
- **No automated submission** — the pipeline ends at a human-reviewed prefill pack; there is no
  auto-submit path.

## Position lanes

Seven configurable lanes scored by the relevance screen: `cxo`, `founding`, `engineering`, `ml`
(applied AI / LLM apps / agentic), `fde` (forward-deployed / solutions), `cloud`, `architect`. The
canonical set (each with a focus and an honest gap note) lives in **`config/lanes.json`** — the
cross-runtime single source of truth (#195). Python loads it via `ingest.load_lanes()` (pydantic
`Lane`); `ajoa-kit lanes --json` emits the payload to pass the relevance/evidence workflows as
`cfg.lanes`, so one file feeds both runtimes. The two JS scripts keep an in-code `LANES` array only as
a no-config fallback that mirrors the file (`cc-workflow-relevance.js` derives just the keys).
`cfg.lanes` remains the runtime SSOT, written into the evidence library.

**Re-bucket rule.** Each JD is assigned exactly one `best_lane`, so adding or removing a lane requires
a **full relevance re-run** to re-bucket — there is no correct "incrementally score only the new lane"
(an existing `engineering` JD could legitimately become `ml`). `ajoa-kit refresh` (#214) is the
complement: it keeps a lane's *existing* shortlist current (flags/expires filled-or-closed offers via
the corpus `delisted` state + a read-only URL re-probe) but never re-buckets.

The incremental screen `ajoa-kit chunk --new` → relevance → `persist --merge` (#226) is the *inbound*
complement: `chunk --new` batches offers new or changed in the latest pull
(`last_changed == max(last_seen)` in the corpus, #235) and `persist --merge` unions them by id into the
existing shortlists — new offers into current lanes, never a re-bucket. If a `--merge` re-screen does
reassign an offer's `best_lane`, `persist` evicts it from the old lane bucket so it never
double-buckets (#236). A stored offer that a re-screened batch read but did not keep is removed, as a
fresh screen would drop it; only the batches the result lists in `screenedBatches` count, and a run
with an unmatched or malformed row, or with a kept row outside those batches, removes nothing (#515). Neither does a result whose
`batchSetId` is missing or differs from the manifest's `batch_set_id`: its batch numbers may name other
offers since a re-chunk (#344). Every persist first ties each row to the batch record
it was screened from and takes the id, url, company and title from that record, not from the agent;
unmatched rows are reported and not stored (#513).

## Repo structure

```text
agentic-job-offer-to-application-kit/
├── README.md / AGENTS.md / CHANGELOG.md / SECURITY.md / LICENSE
├── docs/
│   └── architecture.md / roadmap.md / userstory.md / research.md
├── src/ajoa_kit/               # engine: ingest, corpus, chunk, persist_scored, persist_offer, ats_check,
│                               #   style, prefill, slug_probe, refresh, settings, open_offers, __main__ (CLI)
├── scripts/ingest.sh           # thin env shim -> ajoa-kit ingest (borrows polyfetch's uv env via POLYFETCH_DIR)
├── scripts/relevance_headless.sh # relevance screen as detached `claude -p` slices (make relevance_headless)
├── config/                     # your inputs — git-ignored except the tracked default-seed.json
│                               #   default-seed.json (shipped sources) · your seed.json overrides it
├── tests/                      # value-add suite (pre-filter, canonical_url, dedup, adapters)
├── examples/alexis-doe/        # self-contained example mirroring config/ + results/ (committed)
├── results/                    # generated outputs (PII) — git-ignored, dir kept via .gitkeep
│                               #   evidence-library.json, jobs-raw.json, last-pull.json (#346), corpus.json, batches/, <lane>/shortlist.*, offers/<slug>/ (pack .md + meta.json #209 + result.json source #365 + job-ad.json #452)
├── public-data/                # PII-free publishable aggregates (trends) — git-ignored; the only data published (#210)
├── pyproject.toml / uv.lock    # uv project; ruff + pyright + complexipy + pytest + scriv config
├── .claude/
│   └── workflows/
│       ├── cc-workflow-evidence-library.js   # Stage 1 (built)
│       ├── cc-workflow-relevance.js          # Stage 2 screen (built)
│       └── cc-workflow-tailor-offer.js       # Stage 3 tailor (built)
└── .github/                    # codeql + dependabot + ci + lint-md-links + issue-triage + ingest-daily + CODEOWNERS (SHA-pinned)
```

## Data layout

The authoritative list of git-ignored, never-committed paths (so no PII is ever committed) — the
single source of truth that AGENTS.md, README.md, and SECURITY.md link to:

- `config/` — inputs you author (`seed.json`, optional `style.json`); git-ignored
  **except** the tracked, PII-free `config/default-seed.json` (the shipped, ToS-vetted default
  source list of public board slugs; tiers per [ADR-0002](decisions/0002-source-tos-tiers.md)),
  the tracked `config/keywords.json` (the canonical pre-filter vocabulary — generic terms only,
  they become the published trend keys) and
  `config/lanes.json` (the canonical position lanes, #195). Your `config/seed.json` overrides the
  default-seed when present; absent it, ingest falls back to the default.
- `results/` — everything generated and **PII-bearing** (`jobs-raw.json`, `corpus.json`,
  `daily-summary.md`, `<lane>/shortlist.*`, `offers/<slug>/` (incl. optional `render-pdf` PDFs
  written beside each `.md`, #275), `hiring-companies.ndjson`,
  `emerging-companies.json`, `yc-jobs.json`, `emerging-slugs.json`); git-ignored (dir kept via
  `.gitkeep`), **never published**. The
  `daily-summary.md` digest (#175) names companies/titles → **local-only**; the per-company
  `hiring-companies.ndjson` series and the discovery outputs `emerging-companies.json` (#292),
  `yc-jobs.json` (public YC JDs) and `emerging-slugs.json` (first-party ATS-slug leads, ADR-0004
  Phase 2) are likewise business data, never a CI artifact or branch.
  `results/` is the default location; set `AJOA_RESULTS_DIR` to keep this data in a separate,
  private place outside the kit repo, so the repo holds code and the data has its own home
  ([CONTRIBUTING §Environment](../CONTRIBUTING.md#environment)).
- `public-data/` — the **PII-free** publishable aggregates only (`trends{,-daily,-monthly}.ndjson`,
  keyword `{week,counts}`; `hiring-{weekly,daily,monthly}.ndjson`, geo-by-field hiring `{week,counts}`
  with **no company names**); git-ignored, generated (#210). The one place anything crosses to the
  `data` branch (via `git add -f`, guarded by `make trends_data`'s tree allowlist).
- `library/`, `input/` — additional generated/working directories; git-ignored.
- `examples/alexis-doe/` — a committed, self-contained example mirroring `config/` + `results/`.

**Corpus durability — accepted limitation (#191).** `results/corpus.json` — the source of every JD's
`first_seen`, which the digest (#175) and the keyword/hiring trend series bucket by — persists **only**
as a GitHub Actions artifact (90-day retention), restored each `ingest-daily` run. The
*aggregate* series on the `data` branch are durable; the corpus itself is not. If the daily cron lapses
longer than the retention window (repo dormant, Actions disabled, billing), the next restore finds
nothing → the corpus rebuilds from empty → every JD is re-stamped `first_seen = run date`: a one-off
backfill spike, and the real first-seen history is **permanently lost** (it cannot be reconstructed
from the aggregate public trends). Mitigated by `retention-days: 90`; a robust durable backup (a private
store via a secret) is **deferred while the cron runs daily** (YAGNI) — and the corpus can never go to a
public branch (ADR-0001 PII). Revisit if dormancy becomes a real risk.

## Boundary failure policy

| Boundary | Policy |
|---|---|
| ATS/feed fetch (per source) | wrap-continue (one source down ≠ run fails) |
| JD parse (per record) | wrap-continue (skip malformed) — typing planned in [ADR-0003](decisions/0003-data-contract-enforcement.md) |
| config load (seed) | fail-loud (missing/invalid config stops the run) |
| evidence-library load (relevance) | fail-loud (clear "run Stage 1 first") |
| shortlist liveness probe (`refresh`, #214) | wrap-continue; an inconclusive probe (network error/timeout) keeps the entry — never expire on a flaky network |

## Built vs designed

- **Built:** `src/ajoa_kit/` engine; `AppSettings` config + `ajoa-kit` CLI (ADR-0001 L1/L2);
  `cc-workflow-evidence-library.js`; `cc-workflow-relevance.js`; `cc-workflow-tailor-offer.js` Stage-3
  tailor pack (match/CV/cover-letter/gap-report/prefill-pack + optional coverage-report on JD
  must-have coverage with per-gap upskilling pointers, #55/#274, + an optional draft→critique→revise
  pass, #272); **voice + private mitigation baked into the workflow prompt** (plan 011 Slice A) —
  `match`/`cv`/`cover_letter` stay outward-only (a named value proposition, synergy framing, gaps
  reframed as deliberate growth rather than listed directly), while `must_haves` gains per-gap
  `mitigation` (grounded in the evidence library's `gapNarrative`, never inventing beyond it) and
  `suggestion` fields that flow into `gap_report` alone, closing with a "Top-3 prep actions" digest;
  `ajoa-kit ats-check`
  parse-safety (#9) + a deterministic `cv-stuffing-check.md` keyword-stuffing backstop (#272)
  and a deterministic `jd-truncation-check.md` source-JD-cap backstop (#347); a deterministic
  `cv-grounding-check.md` flagging a CV's distinctive numbers absent from the evidence library and
  an `honesty-check.md` flagging a must-have marked covered without real evidence (plan 011 Slice
  C) — both run through a `CHECKS` registry in `persist_offer.write_pack` alongside the other
  sidecar checks, including an `apply-via-check.md` (#526) and a `link-check.md` (#530) for lines
  holding a link or address the job record, its JD or the candidate's own links do not allow (and
  for `must_haves` cells, which `coverage-report.md` and `honesty-check.md` render, #541), which
  are replaced in code before anything renders (the workflow-result input file is never rewritten:
  it is unchecked agent output, read as text only), each check writing its file only when it
  flags something and removing a stale one from
  an earlier persist when it comes back clean (#485); a config-driven
  **`PackPolicy`** (`min_score`/`max_packs`/`lanes`/`per_company_cap`/`dedup`, `config/pack-policy.json`
  overridden by CLI flags) and `ajoa-kit pack-plan` reporting the shortlist rows the policy selects
  that have no pack yet (`results/pack-plan.json`) — the coverage guarantee is an orchestrator looping
  `pack-plan` → tailor Workflow → `persist-offer` until `missing: []` (plan 011 Slice B, ADR-0005);
  `ajoa-kit render-pdf` optional Markdown→PDF export of a tailored pack (#275, lazy `[pdf]` extra —
  fpdf2 + markdown-it, no LaTeX / no build; single-column ATS-safe selectable text, bundled DejaVu font);
  style/tone tailoring (#16); `ajoa-kit status` local application-outcome tracker (#273);
  cited delivery safety note (research.md §Delivery, #8); structured board
  catalog (#10) with ToS/ToU tiers (ADR-0002, #95); runtime-configurable pre-filter keywords (`config/keywords.json`, #31);
  `ajoa-kit trend-snapshot` → keyword-only `public-data/trends.ndjson` (#11 PR-A) rendered by the two-tab
  no-build `ui/` dashboard (#11 PR-B, vendored Chart.js — synthetic Tab A + aggregate `{week,counts}`
  Tab B); `ajoa-kit companies-snapshot` → geo-by-field hiring `public-data/hiring-*.ndjson` (aggregate,
  no company names) + local per-company `results/hiring-companies.ndjson` (plan 006);
  `ajoa-kit discover` → local emerging/who's-hiring company signal `results/emerging-companies.json`
  (one OK-tier source, aggregate-only, never published — #292, ADR-0004); `ajoa-kit discover-yc` →
  public YC JDs from the yc-oss hiring feed (`results/yc-jobs.json`) + `ajoa-kit discover-slugs` →
  first-party ATS-slug leads from startups.gallery (`results/emerging-slugs.json`), both CAUTION-tier
  read-only + local-only (ADR-0004 Phase 2); `ajoa-kit freelance` → private freelancermap searches with
  their own corpus and trend in `results/freelance/` (off by default, never published, ADR-0002 exception);
  the reusable `run-with-keywords` workflow (#79); `ajoa-kit refresh` shortlist liveness sweep
  (#214, #562 — corpus-delisted + the ad's own source, flag-`stale`-or-`--delete`); `ajoa-kit open-offers`
  (#417, plan 012) — tier 1 of a planned browser-assist arc: opens each selected shortlist offer's
  URL in the human's own browser via stdlib `webbrowser.open` (no automation on the target site,
  deliberately not `render_session`, which is headless-only); the two further tiers (locate/
  highlight fields, then script values into fields) were designed but deferred — any headless
  interaction with a real ATS form risks bot-detection/account-flagging, even read-only; baseline
  gates (ruff, pyright, complexipy, pytest, CodeQL/Dependabot/CI, markdownlint+lychee).
- **Built (dashboard UX + CI):** trends bundled **same-origin** at deploy (the ingest cron dispatches
  a redeploy after each `data` push — no cross-origin fetch); expandable shortlist rows → tailored CV + cover
  letter; **`make preview` shows your real local shortlist** (#209 — aggregated from
  `results/<lane>/shortlist.json`, same-origin, never published); a market-trends time-frame picker;
  hiring charts (plan 006 — a publishable geo-by-field top-10 in Market-trends + a local per-company
  top-10 in the Companies tab); a `make ui_e2e` local+remote headless e2e
  ([dos & don'ts](testing-headless-ui.md)) that asserts **zero unexpected page network 404s**
  (context-level `response` listeners; remote's `shortlist.json` 404 is the one whitelisted,
  by-design fallback) — `build_ui_companies.py` now always bundles a `companies.json` (an empty
  `[]` when there's no corpus) so its fetch never 404s, gh-pages bundles the same empty file, and
  the two vendored libs' trailing `//# sourceMappingURL=` comments are stripped (DevTools-only
  404s, invisible to a headless run either way; arc-011 Slice D); Repo/Issues header links; `make preview` serves a throwaway copy keeping real data out of the source `ui/`; AI issue-triage CI (`issue-triage.yaml`,
  SHA-pinned, GitHub Models, zero-secret).
- **Designed:** #71 Vite intentionally not adopted (no-build).
- **Dropped (YAGNI):** team mode, dual modes, validation ceremony, slide decks, locale-aware document conventions (#12, not planned); a multi-column
  dashboard rework + AG-UI/A2UI generative-UI (the no-build `ui/` renders fixed data — shortlist +
  trends — so agent-emitted dynamic UI isn't needed; multi-column is a trivial CSS-Grid change if ever
  wanted, no framework).
