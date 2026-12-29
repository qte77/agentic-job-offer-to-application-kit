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
from urllib.parse import unquote

# Bounded, and started only at a word start, so that a very long word stays cheap.
EMAIL = re.compile(r"(?<![\w.+\[\]-])[\w.+\[\]-]{1,64}@(?:[\w-]{1,63}\.){1,8}[A-Za-z]{2,24}")
# Not a person's address: placeholders, bots, GitHub's private-address domain, SSH URLs,
# local hosts, file names.
ALLOWED = re.compile(
    r"(?:.*@(?:.+\.)?example\.(?:com|org|net)|(?:.*\+)?no-?reply@.+"
    r"|.+@users\.noreply\.github\.com|(?:support|action|github-actions)@github\.com|.+@qte77\.gha"
    r"|git@.+|.+\.(?:test|invalid|local|localdomain|internal)"
    r"|.+\.(?:png|jpe?g|svg|gif|webp|avif|ico|pdf|js|css|json|tgz|zip))",
    re.IGNORECASE,
)
_GAP = r"[ \u00a0\u202f./()\u2010-\u2013-]"
_SEP = r"[ \u00a0\u202f.'\u2019\u2010-\u2013-]"  # no slash: 013/014/015 is a list
_CUT = rf"(?: ?[/\u2010-\u2013-] ?|{_SEP})"  # after the area code
_WORD = (
    r"(?<![^\W_])(?:tel|tlf|(?:tele)?phone|telefoo?n"
    r"|tel[e\u00e9]fono|t[e\u00e9]l[e\u00e9]phone|mobile?|m[o\u00f3]vil"
    r"|handy|cell|fax|gsm|whatsapp)(?:[ _-]?(?:no|nr|number|nummer))?"
)
PHONE = re.compile(
    r"(?:(?<![\w+])\+|(?<![\w+./=-])00)(?=[1-9])"  # any country code, after + or 00
    rf"(?!\d{{1,3}}{_GAP}{{1,2}}\d{{4}}-\d\d-\d\d)"  # not a count before a date
    rf"\d{{1,3}}{_GAP}{{0,3}}\d(?:{_GAP}{{0,2}}\d){{6,12}}(?![\w-])"
    r"|(?<![\w+./=-])(?:"
    r"\(?0[1-9]\d{0,3}\)?(?: ?[/-] ?| )\d{6,8}"  # 0170/...
    r"|0[1-9]\d{1,2} \d{3,4} (?:\d{4}|\d\d \d\d)"  # 079 ... .. ..
    rf"|01[567]\d{_CUT}(?=(?:\d{_SEP}?){{8}}(?!{_SEP}?\d))"
    rf"\d{{2,4}}(?:{_SEP}\d{{2,4}}){{1,3}}(?![.,:/]\d)"  # 0151 ...
    r"|01[567]\d{8,9}|(?!0123456789|[01]+\b)0[1-9]\d{8,9}"  # without gaps
    # Any country's own format, in groups: 9 to 11 digits that start with one zero, or an area
    # code in brackets.
    r"|(?!\d\d(?P<date>[./-])\d\d(?P=date)(?:19|20)\d\d)"  # not a date
    rf"(?<!\b0\d )(?=(?:\d{_CUT}?){{9,11}}(?!{_SEP}?\d))"
    rf"0[1-9]\d{{0,3}}{_CUT}\d{{2,4}}(?:{_SEP}\d{{2,4}}){{1,4}}(?![.,:/]\d)"
    rf"|\(0?\d{{2,4}}\) ?(?=(?:\d{_SEP}?){{5,8}}(?!{_SEP}?\d))"
    rf"\d{{2,4}}(?:{_SEP}\d{{2,4}}){{1,3}}(?![.,:/]\d)"
    r"|\(\d{3}\) ?\d{3}-?\d{4}|\d{3}/\d{3}-\d{4}"  # (415) 555-...
    r"|(?:1[-. ])?\d{3}(?P<gap>[-. ])\d{3}(?P=gap)\d{4}"
    r")(?![\w-])"
    # Most of Europe writes numbers that look like any other number: they need a word for phone
    # before them.
    rf"|(?i:{_WORD})(?!-\d)[^\w\n/]{{1,6}}"
    r"(?!(?:19|20)\d\d[./-]\d\d[./-]\d\d(?!\d)"
    r"|\d\d?[./-]\d\d?[./-](?:19|20)\d\d(?!\d)"
    r"|\d+/\d+/|(?:10|127|172|192)(?:\.\d{1,3}){3}(?!\d))"
    rf"\(?\d(?:{_GAP}{{0,2}}\d){{6,12}}(?![\w-])"
)
# Fonts are skipped because their bytes, read as text, can look like a phone number.
FONTS = ("ttf", "otf", "woff", "woff2")
SKIP = re.compile(rf"\.(?:lock|{'|'.join(FONTS)})$|(?:^|/)vendor/")
SKIP_PATHS = tuple(
    f":(exclude){path}" for path in ("*.lock", "vendor/*", "*/vendor/*", *(f"*.{f}" for f in FONTS))
)
# Read every file as text: a .gitattributes entry could otherwise hide one as binary.
AS_TEXT = ("--text", "--no-textconv", "--no-ext-diff", "--no-color")


def findings(text: str) -> list[str]:
    """Return the kind of each piece of contact data in one line or message."""
    text = unquote(text)  # %40 in links
    mails = [m.group() for m in EMAIL.finditer(text) if not ALLOWED.fullmatch(m.group())]
    return ["email address"] * len(mails) + ["phone number"] * sum(1 for _ in PHONE.finditer(text))


def _git(root: Path, *args: str) -> str:
    # Decoded here: text mode would turn a bare carriage return in a file into a new diff line.
    out = subprocess.run(["git", *args], cwd=root, check=True, capture_output=True).stdout  # noqa: S603, S607 - fixed command, git from PATH
    return out.decode("utf-8", "surrogateescape")  # keeps odd file names usable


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


def _added(diff: str) -> list[str]:
    """Return the added lines of a diff, without the file names above each file's first @@ line.

    A merge has one marker column per parent, and one @ more per parent in its @@@ line.
    """
    lines: list[str] = []
    columns = 0
    for line in diff.split("\n"):
        if line.startswith("diff --"):
            columns = 0
        elif line.startswith("@@"):
            columns = len(line) - len(line.lstrip("@")) - 1
        elif "+" in line[:columns]:
            lines.append(line[columns:])
    return lines


def scan_commits(commits: str, root: Path) -> list[str]:
    """Check author, committer, message and added lines of each commit in a range.

    Text added in one commit and removed in the next stays public, so files alone are not enough.
    """
    found: list[str] = []
    for sha in _git(root, "rev-list", "--abbrev-commit", commits, "--").split():
        head = _git(root, "show", "-s", "--format=%an%n%ae%n%cn%n%ce%n%B", sha)
        show = ("show", "--format=", "--unified=0", *AS_TEXT)
        diff = _git(root, *show, sha, "--", ".", *SKIP_PATHS)
        kinds = {kind for line in [*head.split("\n"), *_added(diff)] for kind in findings(line)}
        found += [f"commit {sha}: {kind}" for kind in sorted(kinds)]
    return found


def main(args: list[str]) -> int:
    """Print every finding; return 1 if there is one."""
    root = Path(__file__).resolve().parents[1]
    found = scan_files(root) + [line for commits in args for line in scan_commits(commits, root)]
    for line in found:
        print(f"check_contact_data: {line}".encode(errors="replace").decode())
    if found:
        print("Remove it, or use an example.org address or your GitHub noreply address.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
