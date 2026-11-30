### Changed

- `.claude/settings.json` allows `shellcheck`, `actionlint` and `lychee` without a permission prompt. All three are linters; `lychee` also sends read-only HTTP requests to the linked URLs. The existing deny list is unchanged.
