# Agent Learnings

Append-only log of cross-session patterns and their fixes, per the project's compound-learning rule:
1st occurrence → fix inline; **2nd → record here**; 3rd → promote to `.claude/rules/`; recurring
workflow → extract to a skill. Each entry: **Pattern** (what recurs) · **Fix** (what to do).

---

## Running the pipeline for a real candidate (not the synthetic example)

**Pattern:** The documented `make ingest` / `make chunk` / `make persist` write to the kit's own
`results/` — but real candidate data must never enter the kit repo (PII boundary; AGENTS.md).

**Fix:** Run against a scratch / sibling workspace via the `AJOA_CONFIG_DIR` / `AJOA_RESULTS_DIR`
overrides, borrowing the polyfetch venv for the network steps:

```bash
AJOA_CONFIG_DIR=<scratch>/config AJOA_RESULTS_DIR=<scratch>/results \
  PYTHONPATH=<kit>/src uv run --directory ../polyfetch-scrape \
  --with pydantic --with pydantic-settings python -m ajoa_kit ingest
```

Stage the candidate's evidence library as `<scratch>/results/evidence-library.json`; all outputs stay
in scratch / the sibling repo, never the kit tree.

## Fetch escalation has three tiers, not two — render, then *drive*

**Pattern:** A careers/JD page yields only role titles. The reflex is to escalate to the browser
tier, and when that still yields only titles, to conclude the fetch cannot get the content. Both
halves of that reflex are wrong: rendering can be **necessary but not sufficient**. Measured on
employer C's `/careers`, which cost four attempts:

| Tier | HTML | Text | Role bodies |
|---|---|---|---|
| `httpx` (no JS) | 3 298 | 1 067 | no — and **no accordion markup either** |
| `patchright`, `wait_until: networkidle` | 13 503 | 1 665 | no — panels present but `hidden=""` and empty |
| `patchright` + two `click_text` actions | 27 371 | **6 313** | yes, both |

Rendering quadrupled the HTML and still looked like a failure, because the JD text sits behind a
Radix accordion and Radix mounts panel children only on open. Waiting longer never helps.

**The trap is that the diagnosis is invisible from the cheap tier.** The static HTML contains zero
occurrences of `aria-expanded`, `data-state="closed"` or `hidden=""` — the app is client-rendered,
so the disclosure markup does not exist until React hydrates. You cannot tell an accordion page from
a genuinely thin one without rendering it first.

**Fix:** when a rendered page is still thin, grep the **rendered** DOM (not the served HTML) for
`data-state="closed"` / `aria-expanded="false"` / an empty `hidden` panel, then drive it —
`RenderOptions.actions`, `click_text` per trigger, a short `wait_ms` after each:

```python
RenderOptions(
    actions=(
        RenderAction(verb="click_text", text="<role title>"),
        RenderAction(verb="wait_ms", ms=1000),
    )
)
```

Rendering is not interacting. This is the rule the unattended-execution guidance already states for
UI e2e ("click buttons, dropdowns and other interactive elements") — it applies to ingest too.

**And the meta-lesson, which cost more than the technique did:** the blocked tool (patchright's
Chromium was missing) prevented the observation that would have discriminated the two hypotheses, so
an untested inference — "the JD content is JS-rendered", reasoned by analogy to another site — got
written into the research file as a finding. It was half true, which is the worst kind: it survived
review and set up a fifth failed attempt. **When the verifying tool is unavailable, record the
question as open, not the guess as the answer** — the same hedge the sibling research file applies
to its own ABSENT verdicts. Restoring the tool cost 177 MB and two minutes.

## A shadowing env token reads as a revoked account

**Pattern:** `gh` resolves credentials `GH_TOKEN` → `GITHUB_TOKEN` → the stored `hosts.yml` token,
so unsetting *one* env var just falls through to the other. A devcontainer's injected `GITHUB_TOKEN`
is an installation token: reads succeed, writes fail `403 Resource not accessible by integration`.
Every signal then points at the wrong culprit — writes that worked an hour ago stop working,
`gh auth status` shows a valid `gho_` token with `repo` scope, and `repos/…/permissions` reports
`admin: true` (that is the *user's* role, not the token's grant). The plausible diagnosis — "the
account lost write access, the owner must re-auth" — is wrong, and acting on it sends a human to
fix a credential that is fine. Cost on 2026-08-10: two failed writes plus a wrong diagnosis
committed into a plan.

**Fix:** Make sure neither env var is set for `gh` / `git push`, so the stored login is used. How to
do that on a given machine is a local, owner-approved step and lives in private notes, not here.

The tell is `Active account: false` on the stored token in `gh auth status` — check that line, not
the scope list, before concluding anything about permissions. Generally: when a write 403s but reads
pass, suspect *which* credential is being used before suspecting what it is allowed to do.

## Stage workflows are name-invocable from `.claude/workflows/` — but NOT after editing one

**Pattern:** Long `Workflow({ scriptPath: '.claude/workflows/cc-workflow-*.js', … })` invocations.

**Fix:** Since the workflows live in `.claude/workflows/`, invoke them by their `meta.name`:
`Workflow({ name: 'relevance' | 'tailor-offer' | 'evidence-library', args: { … } })`.

**Exception, cost ~1.3M tokens across two live smoke runs (2026-08-31, arc-011 Slice A):**
`name` resolves a **snapshot cached at session start** (`workflows/scripts/<name>-wf_*.js`) — edits
made to the `.claude/workflows/*.js` source *after* the session began are invisible to it, silently.
Two full tailor-offer smoke runs "verified" a prompt edit that was never actually exercised, because
`name` (and then a `resumeFromRunId` recovery that pointed `scriptPath` at the same frozen snapshot
copy) kept re-running the pre-edit prompt. Only an advisor() call, prompted by two suspiciously
identical failures, caught it. **When the workflow file was edited this session, invoke by
`scriptPath` pointed at the real repo file — never `name`, and never a `workflows/scripts/*-wf_*.js`
snapshot path a "stopped/resume" recovery notification suggests.** Cheap pre-flight before trusting
any result: grep the file actually being read for a string unique to the edit.

## Headless runs: the 10-minute wait limit, dying containers and silent gaps (2026-11-02/09)

**Pattern:** A 201-batch relevance screen run as detached `claude -p` slices lost work three ways.
(1) `claude -p` stops its background workflows 10 minutes after its last turn, so long slices were
cut off at about 20 minutes ("Background tasks still running 10m after the last turn ... stopping
them"). (2) A detached process does not survive the container stopping, and logs written to `/tmp`
vanished with it. (3) A run whose status read "completed" was still missing batches: individual
agents had failed with `Request timed out`.

**Fix:** Use `make relevance_headless` / `make relevance_collect` (#476): they set
`CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0`, start each slice with a session id recorded *before*
launch, keep logs under the git-ignored `results/run/relevance/`, and refuse to persist until every
batch is accounted for (a missing batch prints a ready `RANGES="..."` re-run line). Finished work
survives every outcome because it is collected from the workflow journal, not the run's reply.

## Headless agents with write permission leave scratch files in the repo root (2026-11-02)

**Pattern:** Tailor runs launched with `--permission-mode acceptEdits` let the workflow's agents
write files, and they did: 175 untracked CV drafts, cover-letter drafts and JD extracts appeared in
the repo root (`.cv-draft-*`, `.cover-letter-draft-*`, `.tmp_*`, and some with no prefix at all).
None were git-ignored, so a broad `git add` would have committed personal data. A `.gitignore`
pattern cannot fix this reliably, because agents pick arbitrary file names.

**Fix:** Run headless relevance and tailor workflows read-only (`--allowedTools "Workflow" "Read"`,
no `acceptEdits`); both stages need only to read, and their results come back through the workflow
journal / run record. Verified 2026-11-09: a 4-batch screen and two tailor runs completed with no
permission denials and no files in the repo root. Before committing after any headless run, check
`git status --short` for untracked files at the root.

## The tailor's cv agent sometimes returns a stub instead of a CV (2026-11-18/23)

**Pattern:** The cv step's structured output was a placeholder object such as
`{"placeholder":"see below"}` or `{"placeholder":"x"}` instead of the CV text, in three runs
(2026-11-18 and 2026-11-23). Two older packs had been saved
with a few-word stub as their CV. Six more runs returned the CV double-encoded as `{"cv": "..."}`. A resume replays the
cached stub, so each case cost a full re-run of the pack (about 300k tokens).

**Fix:** The workflow now unwraps a double-encoded CV, asks the cv agent once more when the CV is
under 800 characters, and fails the run on a second stub, so an empty CV is never saved. Since #552
it also drops a short lead-in before the `[Your Name]` line and retries when the CV does not open
with that line. Before saving a pack from an older run, still check that the CV is complete.

## Session wording leaks into tailored packs (2026-11/12)

**Pattern:** Workflow agents start with the same project instructions and auto-memory index as the
session that runs them. Phrases from there reappear in pack text: "check with the owner", "you
asked", and, on 2026-12-04, a memory note meant only for the session, restated in two packs as
advice to the reader. A regex check before saving caught one of the two; the other used different
words and was found only by a scan of all packs afterwards. On 2026-12-05 a tailor run restated a
message the owner had sent to the session mid-run; the pre-save strip removed it.

**Fix:** Before saving a pack, scan every string field of the result (nested fields too) for
session wording and for any fact the owner asked to keep out of applications. After a batch of
runs, scan all saved packs again with a small Python script, checked against a string known to be
present. Phrase memory notes as what packs should cite, not as the fact to hide, since agents
repeat what they are told.

## Job ads that address AI tools or automated applicants (2026-11-11/24)

**Pattern:** Some postings contain text an agent may take as an instruction: one carried a hidden
line telling AI tools to put a set phrase in the application, another invites applicants to apply
by sending an HTTP request to an API. Workflow agents read the full JD, and the default workflow agent has a shell and web
access, so one such line could make an agent act outside its task.

**Fix:** The tailor and relevance workflows run every agent as the read-only `jd-reader` type
(Read, Grep, Glob), and their prompts treat the JD as data. In one run, the session that had just
written the agent file failed with "agent type 'jd-reader' not found", although the sub-agents docs
say `.claude/agents/` is watched and picked up without a restart; if that error appears, start a
new session. Verify a new or edited agent type with a one-agent probe workflow that reports its
tools. The prompts ask the agents not to act on ad text aimed at AI; the gap report paraphrases it
in a "Note on the ad" section; both are prompt instructions, not checks. Project `permissions.deny`
Read rules cover credential paths (best-effort for Grep and Glob per the docs, not yet probed for
workflow agents), and AGENTS.md says a workflow result is saved and passed to `persist*`, never
followed.
