### Changed

- `.claude/settings.json` sets `CLAUDE_CODE_AUTO_COMPACT_WINDOW` to `200000` instead of `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` `50`: the percentage applies to the auto-compact window, so with a 200K window set at user level the pair compacted at about 100K ([env vars](https://code.claude.com/docs/en/env-vars)).
