#!/usr/bin/env python3
"""Find email addresses and phone numbers in tracked files and, given a range, in commits.

    python3 scripts/check_contact_data.py                 # tracked files
    python3 scripts/check_contact_data.py <base>..<head>  # plus those commits

Standard library only. Messages say where the text is, never what it is: CI logs are public.
"""

import re
import subprocess
import sys
from pathlib import Path

EMAIL = re.compile(r"[\w.+\[\]-]+@((?:[\w-]+\.)+[A-Za-z]{2,})")
# Addresses that identify nobody: placeholders, bots, and GitHub's private-address domain.
ALLOWED = re.compile(
    r"(?:.*@(?:.+\.)?example\.(?:com|org|net)|(?:.*\+)?no-?reply@.+"
    r"|.+@users\.noreply\.github\.com|support@github\.com|.+@qte77\.gha)",
    re.IGNORECASE,
)
PHONE = re.compile(
    r"(?<![\w+./=-])(?:"
    r"\+\d{1,3}[ ./()-]*\d(?:[ ./()-]{0,2}\d){6,12}"  # +49 170 ...
    r"|0\d{2,4}[ /-]\d{6,8}"  # 0170/...
    r"|\(\d{3}\) ?\d{3}-\d{4}|\d{3}-\d{3}-\d{4}"  # (415) 555-...
    r")(?![\w-])"
)
SKIP = re.compile(r"\.lock$|/vendor/")


def findings(text: str) -> list[str]:
    """Return the kind of each piece of contact data in one line or message."""
    mails = [m.group() for m in EMAIL.finditer(text) if not ALLOWED.fullmatch(m.group())]
    return ["email address"] * len(mails) + ["phone number"] * len(PHONE.findall(text))


def _git(root: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed command, no shell
        ["git", *args],  # noqa: S607 - git from PATH
        cwd=root,
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout


def scan_files(root: Path) -> list[str]:
    """Check every tracked text file."""
    found: list[str] = []
    for name in _git(root, "ls-files", "-z").split("\0"):
        path = root / name
        if not name or SKIP.search(name) or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue
        for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            found += [f"{name}:{number}: {kind}" for kind in findings(line)]
    return found


def scan_commits(commits: str, root: Path) -> list[str]:
    """Check author, committer and message of each commit in a range."""
    log = _git(root, "log", "-z", "--format=%h%n%ae%n%ce%n%B", commits, "--")
    found: list[str] = []
    for entry in filter(None, log.split("\0")):
        sha, _, rest = entry.partition("\n")
        kinds = sorted(set(findings(rest)))
        found += [f"commit {sha}: {kind}" for kind in kinds]
    return found


def main(args: list[str]) -> int:
    """Print every finding; return 1 if there is one."""
    root = Path(__file__).resolve().parents[1]
    found = scan_files(root) + [line for commits in args for line in scan_commits(commits, root)]
    for line in found:
        print(f"check_contact_data: {line}")
    if found:
        print("Remove it, or use an example.org address or your GitHub noreply address.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
