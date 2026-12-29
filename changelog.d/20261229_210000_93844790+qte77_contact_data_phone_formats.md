### Changed

- `scripts/check_contact_data.py` finds more phone formats: European numbers in groups or with an area
  code in brackets, more US forms, and most numbers of 7 to 13 digits directly after a word such as
  "phone". It skips font files and no longer reports addresses at reserved local domains such as
  `.internal`, or names ending in `.avif`, `.ico` or `.pdf`.
