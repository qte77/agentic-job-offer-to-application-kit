### Fixed

- The tailor workflow now cleans the CV draft before it checks it: it decodes a CV returned as a JSON string literal or `{"cv": ...}` object, drops stray wrapping quotes, and cuts a lead-in of up to 300 characters before the `[Your Name]` line ("markdown", "hello", a sentence about the draft).
  - A CV that is too short or does not open with the `[Your Name]` line now triggers the existing one-time retry, not only a stub; a second bad draft still stops the run.
  - A longer lead-in is left in place, since it may be real CV content, and triggers the retry instead.
  - The name line is the first line that opens with `[Your Name]` (also `# **[Your Name]**`); a mention of the name in a lead-in sentence or in running text is not taken as the name line. A code fence opened by the lead-in is closed off too.
  - `tests/test_tailor_cv_normalise.py` runs the marked block of the workflow script in node against each shape.
