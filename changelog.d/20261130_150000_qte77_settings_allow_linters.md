### Changed

- `.claude/settings.json` allows a bare `actionlint` (no arguments) without a permission prompt. Wildcard allows for `actionlint`, `lychee` and `shellcheck` were left out: `lychee --preprocess`/`--output`/`--header` and `actionlint -shellcheck`/`-pyflakes` can run programs, write files or send data, and `shellcheck` echoes the lines of any file it is pointed at, which would get round the `.env` read deny. The existing deny list is unchanged.
