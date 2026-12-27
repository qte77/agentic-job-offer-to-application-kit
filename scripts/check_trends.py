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
NOT_A_PLACE = re.compile(r"@|://|www\.|[\r\n]")
MAX_KEY = 200


def _key_ok(name: str, key: str, vocabulary: set[str], fields: set[str]) -> bool:
    if name.startswith("trends"):
        return key in vocabulary
    place, sep, field = key.rpartition(" · ")
    clean = len(key) <= MAX_KEY and not NOT_A_PLACE.search(key)
    return bool(place and sep) and field in fields and clean


def _line_problem(name: str, line: str, vocabulary: set[str], fields: set[str]) -> str | None:
    try:
        record = json.loads(line)
    except json.JSONDecodeError:
        return "not JSON"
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


def _published_names(path: str) -> set[str]:
    """Names already public, so that dropping a keyword does not block its own history."""
    cmd = ["git", "show", f"origin/data:{path}"]
    shown = subprocess.run(cmd, capture_output=True, encoding="utf-8")  # noqa: S603 - fixed command, no shell
    lines = shown.stdout.split("\n") if shown.returncode == 0 else []
    return {key for line in lines if line.strip() for key in json.loads(line)["counts"]}


def main(paths: list[str]) -> int:
    """Check each existing file; return 1 if any must not be published."""
    vocabulary = set(json.loads(Path("config/keywords.json").read_text("utf-8"))["interest"])
    lanes = json.loads(Path("config/lanes.json").read_text("utf-8"))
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
