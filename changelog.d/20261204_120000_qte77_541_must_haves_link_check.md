### Security

- `persist-offer` now link-checks the `must_haves` cells (`requirement`, `evidence` and each `resources` entry) before `coverage-report.md` and `honesty-check.md` render them (#541).
  - They get the gap report's allowlist: the job record's url, the posting's links and emails, and the candidate's own links.
  - A failing cell is replaced whole by the fixed note. A clean string cell is kept in the normalised form it was checked in, as for the other artifacts (NFKC can split a character into a space and a combining mark); a clean table of plain text is unchanged.
  - The count is stored under `links_replaced.must_haves` in `result.json`, and `link-check.md` reports it without repeating the removed text.
  - Same known limit as the other artifacts: re-rendering after the record has left `jobs-raw.json` replaces a cell that cites a posting link.
