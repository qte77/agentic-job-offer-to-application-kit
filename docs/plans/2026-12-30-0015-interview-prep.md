# Plan 015: interview preparation from an offer's pack (#452)

## Status (read this first)

- **Goal:** one command turns an existing offer pack into an interview briefing the candidate can
  read before the call: `offers/<slug>/interview-prep.md`.
- **DECIDED 2026-12-30 (owner):** save the job ads now, build the briefing at the first interview
  invitation. The briefing itself is not built; #452 stays open until then.
- **Timing:** no pack has a recorded application status yet, so no interview is waiting for this.
  The first invitation starts the work, because that posting is also the first real test. For that first interview, try one prompt over the pack before building the
  workflow, and start with the writer only; add the checking agent if the result needs it.
- **Boundary:** it only reads local files and writes one local file. No web research, no
  submission, no contact with the employer.

## What the briefing holds

1. **The role in short:** what the posting asks for, in the order it stresses it.
2. **Likely questions:** 8 to 12, each tied to a requirement in the posting, with the evidence to
   answer from. A question without evidence says so instead of inventing an answer.
3. **Stories:** 4 to 6 projects from the evidence library as situation, action, result. Each names
   its source project; numbers only where the library has them.
4. **Gaps:** each gap from the gap report with an honest answer and what to read up on.
5. **Questions to ask them:** 5 to 8, drawn from what the posting leaves open.
6. **Check before the call:** what the candidate has to look up or decide (company news, pay,
   start date), as open points, never filled in by the agent.

## Source map

| Area | Location | Reuse |
| --- | --- | --- |
| Workflow shape, prompt rules on untrusted ads | `.claude/workflows/cc-workflow-tailor-offer.js` | copy the `SOURCES` rules; read-only `jd-reader` agent |
| Finding the finished run | `src/ajoa_kit/workflow_runs.py` `find_offer_run` | give it the workflow name as a parameter |
| Finding the pack of an offer | `src/ajoa_kit/persist_offer.py` `_load_offer_index` | as is; do not require the shortlist entry, `refresh --delete` may have removed it |
| Link check | `src/ajoa_kit/persist_offer.py` `_enforce_links`, `src/ajoa_kit/apply_via.py` `check_links` | same allowlist as the gap report |
| Number check against the evidence library | `src/ajoa_kit/persist_offer.py` `_cv_grounding_check` | takes a pack today; let it take text |
| Application stage | `src/ajoa_kit/status.py` `STAGES` | unchanged |

## Approach

One pull request, tests first:

1. **Workflow** `cc-workflow-interview-prep.js` with `offerId`, `lane` and `resultsDir`. One agent
   writes the briefing, a second one checks it against the library and the posting and returns the
   corrected text. It reads the posting, the library, and the pack's CV, cover letter and gap report.
   The posting comes from the pack's own `job-ad.json` (`persist-offer` saves it), else from text the
   owner pastes. The invitation text and the interview round
   are optional input.
2. **Command** `ajoa-kit persist-interview --offer ID`. It reads the run, checks links, warns about
   numbers that are not in the library, and writes `interview-prep.md` into the offer's existing
   folder. It stops if the offer has no pack or the text is empty. Tailoring the offer again does not
   touch the file, so the briefing names the date of the pack it was written from.
3. **Docs:** quickstart, the CLI table in `CONTRIBUTING.md`, architecture, roadmap, changelog.
4. **Live check** on one real offer the owner picks, read by the owner before the merge.

**Left out on purpose:** mock interviews, company research on the web, a dashboard view, starting by
itself when a status changes. Each can follow if a real interview shows the need.

## Risks

- **Invented experience.** Same rule as the CV (only what the library holds), plus the second agent
  and the number check. The owner still reads it.
- **Text planted in a posting.** The agent can read but not run, write or open anything, and links
  are checked in code.
- **Cost.** Two agents instead of the tailor run's larger set, so it should cost less than a pack.
  Not measured; the live check gives the number.

## Owner gate

Decided: build at the first interview invitation. The owner names the offer and reads the result
before the merge.

The idea came from looking at the external project claude-job-hunt (noted in #452); nothing was
copied from it.
