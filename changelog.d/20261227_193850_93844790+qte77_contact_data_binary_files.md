### Fixed

- `scripts/check_contact_data.py` also reads the added lines of files that git treats as binary, text after
  a bare carriage return and text added while resolving a merge (not in binary files), and no longer stops on text that is not
  UTF-8. It no longer reads a changed file's name as added text, skips a top-level `vendor/` folder like
  nested ones, and accepts two more GitHub bot addresses.
