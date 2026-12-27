#!/usr/bin/env python3
"""Refuse to publish trend files that hold anything but known keyword or place-and-field counts.

`make trends_data` runs this before it pushes to the public `data` branch. Standard library only:
the nightly run calls it outside any virtual environment. Messages name the file and line, never
the refused text, because the nightly log is public.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

BUCKETS = {"week": r"\d{4}-W\d{2}", "date": r"\d{4}-\d{2}-\d{2}", "month": r"\d{4}-\d{2}"}
# Backstop: `companies_trend.geo_field_key` already maps such places to "Unknown".
NOT_A_PLACE = re.compile(r"@|://|www\.|[\r\n]|(?:\d[ ()./-]{0,2}){7}")
MAX_KEY = 200


def _key_ok(name: str, key: str, vocabulary: set[str], fields: set[str]) -> bool:
    if name.startswith("trends"):
        return key in vocabulary
    place, sep, field = key.rpartition(" · ")
    clean = len(key) <= MAX_KEY and not NOT_A_PLACE.search(key)
    return bool(place and sep) and field in fields and clean


def _no_repeats(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Refuse a repeated name: only its last value is read, but the raw file is published."""
    if len(dict(pairs)) != len(pairs):
        raise ValueError("repeated name")
    return dict(pairs)


def _line_problem(name: str, line: str, vocabulary: set[str], fields: set[str]) -> str | None:
    try:
        record = json.loads(line, object_pairs_hook=_no_repeats)
    except ValueError:
        return "not JSON, or a repeated name"
    bucket = next((b for b in BUCKETS if isinstance(record, dict) and b in record), None)
    if bucket is None or set(record) != {bucket, "counts"}:
        return "needs exactly one bucket (week, date or month) and counts"
    if not re.fullmatch(BUCKETS[bucket], str(record[bucket])):
        return f"bad {bucket}"
    counts = record["counts"]
    if not isinstance(counts, dict) or any(type(n) is not int or n < 0 for n in counts.values()):
        return "counts must map names to whole numbers"
    unknown = sum(not _key_ok(name, key, vocabulary, fields) for key in counts)
    return f"{unknown} name(s) not allowed" if unknown else None


def problems(name: str, text: str, vocabulary: set[str], fields: set[str]) -> list[str]:
    """Return one message per line of an NDJSON trend file that must not be published."""
    checked = (
        (number, _line_problem(name, line, vocabulary, fields))
        for number, line in enumerate(text.split("\n"), 1)
        if line.strip()
    )
    return [f"{name}:{number}: {problem}" for number, problem in checked if problem]


def _show(spec: str, *, check: bool) -> str:
    cmd = ["git", "show", spec]
    return subprocess.run(cmd, check=check, stdout=subprocess.PIPE, encoding="utf-8").stdout  # noqa: S603 - fixed command, no shell


def _published_names(path: str) -> set[str]:
    """Names already public, so that dropping a keyword does not block its own history."""
    lines = _show(f"origin/data:{path}", check=False).split("\n")
    return {key for line in lines if line.strip() for key in json.loads(line)["counts"]}


def main(paths: list[str]) -> int:
    """Check each existing file; return 1 if any must not be published."""
    # The committed files: an uncommitted edit may be a private vocabulary.
    keywords = json.loads(_show("HEAD:config/keywords.json", check=True))["interest"]
    vocabulary = {word.lower() for word in keywords}  # the snapshot writes lower case
    lanes = json.loads(_show("HEAD:config/lanes.json", check=True))
    fields = {lane["key"] for lane in lanes} | {"unscored"}
    found: list[str] = []
    for path in filter(lambda p: Path(p).is_file(), paths):
        published = _published_names(path)
        known_fields = fields | {key.rpartition(" · ")[2] for key in published if " · " in key}
        text = Path(path).read_text("utf-8")
        found += problems(Path(path).name, text, vocabulary | published, known_fields)
    for line in found:
        print(f"check_trends: {line}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
