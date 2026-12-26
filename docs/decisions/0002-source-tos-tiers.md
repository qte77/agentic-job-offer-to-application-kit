# ADR-0002 — Source ToS/ToU tiers for ingest adapters

**Status:** Accepted (2026-06-20)

**Relates to:** [ADR-0001](0001-backend-cli-ui-separation.md) (Layer 1 sourcing model + PII gate);
the safe/unsafe delivery boundary in [research.md §Delivery](../research.md#delivery); the shipped
[config/default-seed.json](../../config/default-seed.json) registry (#10). Issues #94 (aggregator
adapters), #95 (this ADR), #96 (company re-probe).

## Context

The kit ingests job descriptions by *reading* public, no-auth board endpoints (ADR-0001 Layer 1).
Which sources are safe to ship in `config/default-seed.json` was a recurring judgement scattered
across `_reason` / `_tos` strings in the seed file and prose in `research.md`. This ADR makes the
tiering explicit and records both the legal backbone and a 2026-06-20 empirical re-verification
(read-only `polyfetch` probes of each API + `robots.txt` + ToS page).

The loader (`sources.load_sources`) consumes **only** `feeds` + `ats` + `aggregators`; `_blocked` and
`_deferred` are documentation, never loaded — so this ADR governs what graduates *into* those loaded
keys.

`config/manual-jds.json` (#364) is **not** a source under this ADR. It holds individual postings a
human read and captured by hand; it is loaded by `ingest.load_manual_jds`, never by
`sources.load_sources`, and adds no adapter, endpoint or recurring poll to the registry. It is the
mechanism for the **paste-only** outcome this ADR already prescribes for BLOCKED sources — not a
fourth tier and not an exemption from the three.

## Decision

Classify every candidate source into one of three tiers. Only **OK** sources ship in `feeds` / `ats`.

### Tier table

| Tier | Sources | Basis |
| --- | --- | --- |
| **OK — ship/ingest** | Greenhouse, Lever, Ashby, Personio (no-auth public GET board APIs); RSS/Atom feeds (built for consumption); the arbeitnow + The Muse aggregator APIs (robots-allowed, attribution requested) | Documented public endpoints; Lever README states postings "may be scraped by third parties" |
| **CAUTION — keep in `_blocked` / `_deferred`, do not ship** | Recruitee, Workable; JSON aggregators jobicy / himalayas / remotive; freelancermap | API exists but a robots/ToS conflict is unresolved, or there is no clean read path (see per-source) |
| **BLOCKED — never ingest (paste-only or structurally impossible)** | LinkedIn, Indeed, StepStone, jobs.ch, jobup.ch, RemoteOK, Google for Jobs, Work at a Startup (workatastartup.com), hays.de, remote.com, Fiverr, Outlier | ToS bars automation, robots disallows job/api paths, or there is no public listings API |

### Per-source findings (read-only polyfetch probes, 2026-06-20)

- **arbeitnow** — *cleanest aggregator.* API is robots-allowed, returns HTTP 200 with
  `x-ratelimit-limit: 5`; ToS §11 asks for a link back to arbeitnow.com when reusing their content.
  Shipped in #94 under the loaded `aggregators` key. The published dashboard emits only aggregate
  `{week,counts}` facts (Feist), never arbeitnow listings, so no on-page backlink is required;
  attribution is recorded in `config/default-seed.json` + this ADR for provenance.
- **The Muse** — public `api/public/jobs` returns HTTP 200 no-auth with full JD + nested metadata;
  `robots.txt` `User-agent: *` disallows only `/api/users*` (**not** `/api/public`). API ToS requests
  attribution (a themuse.com link). Shipped via `from_themuse` (page-1 + an eng-relevant `category`
  filter); aggregate-only `{week,counts}` output reproduces no Muse content (Feist), so no on-page
  backlink is required — recorded in config + this ADR for provenance.
- **jobicy** — open API (`ai-train=yes`, full JD) **but** `robots.txt` `Disallow: /api/` + asks for
  ≤~1 poll/hour + bans redistribution to other aggregators. Robots conflict → CAUTION, not shipped.
- **himalayas** — public `/jobs/api` returns 200 unauthenticated, but the general ToS §30 requires
  *prior written approval* for automated tools; no dedicated API-ToS grant → CAUTION.
- **remotive** — `robots.txt` `Disallow: /api/*`; ToS requires attribution (follow link + name) +
  ≤4 req/day + a 24h delay, with a private *paid* API for heavier use → GATED (deferred).
- **RemoteOK** — JSON API returns 200 with an in-payload notice requiring a *follow* backlink; but
  `robots.txt` blocks `ClaudeBot` / `GPTBot` and declares `ai-train=no` → BLOCKED (AI-crawler-hostile).
- **Google for Jobs** — a search surface, **not** a data source: no public candidate-side listings
  API. The only path is scraping SERPs, which violates Google ToS + `robots.txt` (`Disallow: /search`)
  → BLOCKED.
- **LinkedIn / Indeed** — `robots.txt` disallows `/jobs*` + `/api/*`, and the User Agreement / ToS bar
  automation (see research.md §Delivery) → paste-only, BLOCKED.
- **Work at a Startup (workatastartup.com)** — re-verified 2026-08-25. `robots.txt` is fully
  permissive (`User-Agent: * / Disallow:`, unchanged from the 2026-08-07 finding), but that is only
  half of the test. Two independent grounds land BLOCKED:
  - **Structural.** Unauthenticated access serves one company's roles at a time behind a "Sign up to
    see more" gate — there is no public listings feed to poll, satisfying this ADR's own BLOCKED
    definition ("no public listings API") on its own.
  - **Legal.** Y Combinator's own Terms of Use (`ycombinator.com/legal#tou`, fetched 2026-08-25)
    states verbatim: *"You agree not to...engage in or use any data mining, robots, scraping or
    similar data gathering or extraction methods."* `workatastartup.com/terms` self-titles as
    *"Terms of Use | Y Combinator's Work at a Startup"* and YC's own legal hub lists no separate
    terms document for the product — strong evidence the same ToU governs. **One link in that chain
    is unverified**: `workatastartup.com/terms`'s own page body could not be directly read this
    session (it is client-rendered with no server-side text, and the local headless-Chromium
    reinstall needed to render it failed on `ENOSPC` — disk space, not a site or ToS block). The
    structural ground alone is sufficient for BLOCKED regardless of how that gap resolves.
  - **Hand capture remains available**, unchanged by this finding — a human reading and pasting one
    posting they were entitled to see is governed by conduct, not destination (see below), and this
    is exactly how HumanLayer's `config/manual-jds.json` entry was already captured.
- **Berlin Startup Jobs** (#212, 2026-06-30) — `berlinstartupjobs.com/feed/?cat=engineering-tech` RSS;
  `robots.txt` allows `/feed` (GPTBot/ClaudeBot permitted, 10s crawl-delay); ToS §3.13 acknowledges
  crawlers over public listings (only registered *customers* are barred from extraction scripts).
  OK → shipped under `feeds`.
- **2026-06-30 company batch** (#212) — 52 companies added on already-OK platforms (Greenhouse / Lever /
  Ashby), each re-probed live (200 + roles); no new platform tiering needed. Excluded as not-automatable
  or non-OK: **ai-jobs.net** (no public RSS/Atom/JSON feed — interactive CSV/JSON export only);
  `euremotejobs` / `nodesk` (`ai-train=no`, `ClaudeBot Disallow: /`); `jobs.heise.de` / `jobs.t3n.de`
  (whitelist-only `robots.txt`). High-fit companies reachable only on a non-OK ATS stay paste-only:
  Klarna / Zalando (Workday), Hugging Face / Snyk (Workable), Cognigy (SmartRecruiters), DeepMind
  (Google/Workday).
- **Cloudflare** (2026-09-01) — resolves to Greenhouse, slug `cloudflare` (`boards-api.greenhouse.io`
  200 via plain httpx, no bot-detection needed, 324 live roles verified). Already-OK platform, added to
  `ats` alongside the other Greenhouse companies — no new tiering needed.
- **AI Tinkerers San Francisco jobs** (`sf.aitinkerers.org/jobs`, 2026-09-01) — CAUTION, kept in
  `_deferred`, not shipped. It's a sponsored (paid-placement) community jobs board with no feed/API:
  `robots.txt` disallows `/api/` and the per-job "visit" link paths (both for every named user-agent,
  ClaudeBot/anthropic-ai included) — it does not disallow the `/jobs` listing page itself, but there is
  no clean read path to it either. The page carries no JSON-LD `JobPosting` schema (only
  `Organization`/`WebSite`), so the only extraction path is raw HTML scraping. A plain fetch (WebFetch,
  generic UA) gets HTTP 403; only polyfetch's `curl_cffi` tier (browser-TLS impersonation) clears it —
  i.e. the surface is bot-detection-gated even before ToS is considered. The ToS (`aitinkerers.org/eula`,
  "Last Updated" 2026-08-07/2026-05-15 depending on page) has no explicit automation/scraping clause,
  only a general "don't misuse the Services" line referencing an unpublished "Sloppy Joe Acceptable Use
  Policy" whose text could not be located. No explicit ban, but also no automation grant — same
  disposition as `ai-jobs.net` above: not automatable without a bespoke scraper against an undocumented,
  gated surface. Revisit only if the platform ships a documented feed/API.
- **Freelance sites** (2026-12-25) — five checked, none ships.
  - **freelancermap** — CAUTION, `_deferred`. `robots.txt` allows every path for `User-agent: *`, a
    plain GET of the project list returns listings, and the one project page opened shows its full
    text without login. Against that: the RSS feeds linked in the page head
    (`/feeds/projects/int-international.xml` on .com, `/feeds/projekte/int-international.xml` on .de)
    both answer 404, no API was found, and the German terms (December 2018) limit use to the user's
    own purposes (§4(5)) and bar trading in or commercially reprocessing the information (§11(2)).
    The terms have no clause on bots or scraping. Single ads can be captured by hand, and one
    bounded private reader is allowed (both below). Revisit if a feed answers or the operator agrees.
  - **hays.de** — BLOCKED, paste-only. The terms of use (1 November 2024, section I.3) bar collecting
    or extracting data from the services. They define the user as a registered visitor, so the reach
    for other visitors is unclear; the stricter reading applies. `robots.txt` leaves `/jobsuche/` open.
  - **remote.com** — BLOCKED. `remote.com/jobs` says the board has closed, and the terms of use
    (3 August 2026) bar scraping and automating the site.
  - **Fiverr** — BLOCKED. `robots.txt` disallows `/search/`, and its sitemaps name seller offers, not
    client job ads. The terms page answered 403, so **the terms are unverified**.
  - **Outlier** — BLOCKED. It lists its own AI-training contractor tasks, not employer postings, and no
    public listings API was found.

### Hand capture is bounded by conduct, not by destination

A `config/manual-jds.json` entry may carry only text a human was entitled to read, obtained by a
one-off read-only GET or render of a public page — including driving that page's own disclosure
controls (clicking an accordion open) when that is simply what a reader does. It must never be used
to:

- bypass a login, paywall or rate limit;
- run a recurring or bulk capture over a CAUTION/BLOCKED source — that is an ingest adapter wearing
  a different name, and it belongs in the tier table above;
- redistribute verbatim JD text. `config/` and `results/` are git-ignored and the published
  dashboard emits only aggregate `{week,counts}` facts (Feist), which is what keeps the paste-only
  path safe.

The test is what was done to obtain the text, not which file it landed in.

### Exception: the private freelancermap reader (2026-12-26)

The repo owner approved one narrow exception to the recurring-capture rule above, for freelancermap
only, and accepts that its terms are unclear on automated reading. `ajoa-kit freelance` may read its
search pages as long as all of these hold:

- **Off by default.** It runs only when the git-ignored `config/freelance.json` lists searches.
  Nothing ships in `feeds` / `ats` / `aggregators`, and no scheduled job runs it.
- **Few reads.** One request per search, no retry, and at most 20 searches a run, with `robots.txt` obeyed and
  requests spaced like every other fetch. The search page already embeds the full ad text, so
  project pages are not opened.
- **No workaround.** Plain HTTP only, with a User-Agent that names a script, not a browser. A refusal
  is reported as a failed search, never retried with a browser or a disguised client. The same limits
  hold for its `robots.txt` request. A redirect from the search page is not followed.
- **Private use.** Ads and their trend stay in `results/freelance/`, apart from the normal corpus, and
  are never published, not even as counts; the commands that write `public-data/` skip them. The name
  of the person who posted an ad is not stored.

The source stays CAUTION. The exception does not carry over to another site; each needs its own
entry here. It ends if the operator objects, the terms bar it, or `robots.txt` closes the path.

### Legal backbone

Reading a public, no-auth endpoint is not "unauthorized access" under the US CFAA (Van Buren, 2021;
hiQ v. LinkedIn, 9th Cir. 2022). Aggregate keyword counts — and the geo-by-field hiring counts
(plan 006) — are non-copyrightable facts (Feist); verbatim JD text and per-company breakdowns are
not, which is why the public dashboard ships only aggregate `{week, counts}` data (the per-company
hiring series stays local; ADR-0001 PII gate + #11). Full citations and the submit-side boundary live in
[research.md §Delivery](../research.md#delivery); this ADR does not restate them.

## Consequences

- `config/default-seed.json` `_comment` points here; `_blocked` gains Google for Jobs, and RemoteOK's
  `_reason` is corrected to match the probe (API 200 + attribution; AI-crawlers blocked — not a blanket
  403). Every `_blocked` / `_deferred` entry carries a `_date_verified` stamp (date of the last
  ToS/reachability check). crewai / latticeflow stay `_blocked` via the #96 re-probe, where their
  reasons are verified. `_blocked` also gains `workatastartup` (2026-08-25, plan-010 item 9) — no
  listings feed without auth, and YC's own Terms of Use bars data mining/robots/scraping; the
  plan's own prior "wanted, but opt-in" framing is superseded, since BLOCKED forecloses any adapter
  including one added to a user's personal `config/seed.json` — the sanctioned path stays paste-only
  hand capture under "conduct, not destination" below.
- `_blocked` gains `jobup.ch` (2026-11-24). It is run by JobCloud, like jobs.ch, and has no public
  feed or API. Its Terms of use for job seekers (December 2025, section 7) bar
  crawlers, scrapers, data mining, bots and automated access, so it is BLOCKED like jobs.ch, even
  though its robots.txt leaves the job detail pages open. Postings that name Jobup
  as the apply route stay paste-only hand captures.
- **Freshness upkeep (#217).** Every `feeds` / `ats` entry now also carries a `_date_verified` stamp
  (previously only `_blocked` / `_deferred` did), and it is **expected on new `feeds` / `ats`
  entries**. `ajoa-kit verify-sources [--dry-run]` re-probes them read-only (no auth) and re-stamps the
  live ones — feeds by a 2xx/3xx GET, ats boards by a live role count via `slug_probe.PROBES` — while
  reporting the rest for manual triage; a one-pass backfill dated all 142 sources (2026-07-04). It now
  runs **monthly** via `.github/workflows/verify-sources.yaml` (`schedule` + `workflow_dispatch`): the
  cron re-stamps the live ones and, when the seed changes, opens a review PR listing any
  dead/unconfirmed slugs to drop or triage. It can still be run by hand for an ad-hoc check.
- **Dead boards (#490, 2026-11-25).** Doctolib, Parloa and Wayve moved from Greenhouse to Ashby and
  are re-pointed there. Aircall, Mistral and Aiven answer 404 with no public board found elsewhere, and
  The Muse's public jobs API answers 404 since 2026-11-10; all four move to a `_deferred` block of kind
  `unreachable` with the reason and date, so they are not re-researched. The ToS tiers are unchanged;
  an entry goes back under `ats` / `aggregators` once its board answers again.
- #94 shipped the **arbeitnow** adapter (loaded `aggregators` key); attribution is recorded in
  config/ADR — the published dashboard emits only aggregate facts, not arbeitnow content, so no
  on-page backlink. jobicy / himalayas / remotive stay `_deferred` pending the robots/ToS resolutions
  above.
- The kit stays **no-auth / no-key**; keyed aggregators are out of model (see Out of scope).
- **Manual JDs sit largely outside the freshness loop.** They carry no `_date_verified` and
  `verify-sources` never sees them (it walks `feeds` / `ats` only). `refresh` cannot expire them via
  the corpus either — injection keeps `last_seen` at the newest pull date, so `is_delisted` is always
  False. Its URL re-probe is the one channel that can still fire, and only when the entry's `url` is
  the posting itself and the board answers 404/410; a careers-page or empty `url` is never
  provable-gone. **Prefer a role-specific `url` when capturing, and expect to retire a manual posting
  by deleting its entry.**

## Out of scope (future outlook)

- **Slug-discovery** (auto-deriving board tokens from public directories) — such directories are
  unofficial (their own ToS/quality risk) and it stays per-board underneath, so it only moves curation
  from a JSON file to a scraper. Deferred (roadmap outlook), not pursued now.
- **Jooble / Adzuna / Reed** — official APIs, but all **keyed + commercial ToS** (Adzuna covers FR/UK/
  US/IT; Reed is UK), outside the kit's no-auth/no-key model. Outlook only (#109). Welcome to the
  Jungle (FR) and similar SPA boards expose no public no-auth listings API → paste-only.
- **Operational gaps (closed by #454):** every fetch now goes through `polite_fetch`
  (`src/ajoa_kit/polite.py`). It checks robots.txt for `User-agent: *` (polyfetch rotates browser
  User-Agents, so no named group applies) and spaces requests per host by max(1 s, `Crawl-delay`).
  Per RFC 9309, a 4xx robots.txt means no rules, while a 5xx or network error means the host is
  skipped. A skipped source appears as a failure in ingest's `sources ok / failed` summary;
  `refresh` and `verify-sources` treat it as inconclusive, never as dead. Audit 2026-10-19:
  Greenhouse, Lever (crawl-delay 1), Workable, arbeitnow, The Muse, swissdevjobs, We Work Remotely
  and yc-oss allow the paths the kit reads; Ashby's robots.txt answers 401 (no rules).

## References

- [ADR-0001](0001-backend-cli-ui-separation.md) — four-layer split, Layer 1 sourcing model, PII gate.
- [research.md §Delivery](../research.md#delivery) — safe/unsafe boundary, per-platform READ/SUBMIT
  analysis, CFAA/GDPR citations, and primary sources (retrieved 2026-06-14).
- [config/default-seed.json](../../config/default-seed.json) — the shipped registry this ADR governs.
- Kit issues #10 (sources catalog), #94 (aggregator adapters), #95 (this ADR), #96 (company re-probe),
  #217 (`_date_verified` backfill + `verify-sources` re-probe verb).
