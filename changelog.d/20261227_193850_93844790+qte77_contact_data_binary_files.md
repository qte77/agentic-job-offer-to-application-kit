### Fixed

- `scripts/check_contact_data.py` also reads the added lines of files that git treats as binary, no longer
  stops on text that is not UTF-8, and no longer reads a changed file's name as added text.
