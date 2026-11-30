### Changed

- `.claude/settings.json` allows `shellcheck` and a bare `actionlint` (no arguments) without a permission prompt. `lychee` and `actionlint` with arguments still prompt: their `--preprocess`/`--output`/`--header` and `-shellcheck`/`-pyflakes` flags can run programs, write files or send data. The existing deny list is unchanged.
