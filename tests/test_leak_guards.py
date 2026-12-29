"""Guards that keep private data out of the public repo and off the `data` branch."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_contact_data as contact  # noqa: E402
import check_trends as trends  # noqa: E402

VOCAB = {"python", "ai"}
FIELDS = {"ml", "unscored"}

# Built at run time, so this file passes the scan it tests.
AT = "@"
REAL_MAIL = f"jane.doe{AT}somemail.net"


def _git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    cmd = ["git", "-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout  # noqa: S603 - fixed command, no shell


# --- content of the published trend files -------------------------------------------------------


@pytest.mark.parametrize(
    "record",
    [
        {"week": "2026-W30", "counts": {"python": 3}},
        {"date": "2026-07-20", "counts": {"ai": 0}},
        {"month": "2026-07", "counts": {}},
    ],
)
def test_keyword_records_pass(record: dict) -> None:
    assert trends.problems("trends.ndjson", json.dumps(record), VOCAB, FIELDS) == []


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        '["week"]',
        '{"week": "2026-W30", "counts": {"python": 1}, "company": "X"}',
        '{"week": "last week", "counts": {"python": 1}}',
        '{"week": "2026-W30", "counts": {"python": "many"}}',
        '{"week": "2026-W30", "counts": {"python": true}}',
        '{"week": "2026-W30", "counts": {"private word": 1}}',
        '{"week": "2026-W30", "counts": {"private word": 1}, "counts": {"ai": 1}}',
    ],
)
def test_anything_but_known_keyword_counts_is_refused(line: str) -> None:
    assert trends.problems("trends.ndjson", line, VOCAB, FIELDS)


def test_hiring_keys_need_a_place_and_a_known_field() -> None:
    def check(key: str) -> list[str]:
        line = json.dumps({"week": "2026-W30", "counts": {key: 1}})
        return trends.problems("hiring-weekly.ndjson", line, VOCAB, FIELDS)

    assert check("Zürich, ZH · ml") == []
    assert check("Unknown · unscored") == []
    assert check("Some Company GmbH")
    assert check("Berlin · Head of Sales at X")
    assert check(f"{REAL_MAIL} · ml")
    assert check("https://jobs.example.com/1 · ml")
    assert check("Jane Doe 079 " + "123 45 67 · ml")


def test_a_refusal_does_not_repeat_the_refused_text() -> None:
    line = json.dumps({"week": "2026-W30", "counts": {"private word": 1}})
    assert "private word" not in " ".join(trends.problems("trends.ndjson", line, VOCAB, FIELDS))


# --- `make trends_data`, against a throwaway clone ----------------------------------------------


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "--bare", "origin.git")
    work = tmp_path / "work"
    (work / "config").mkdir(parents=True)
    (work / "scripts").mkdir()
    (work / "public-data").mkdir()
    shutil.copy(ROOT / "Makefile", work)
    shutil.copy(ROOT / "scripts/check_trends.py", work / "scripts")
    for name in ("keywords.json", "lanes.json"):
        shutil.copy(ROOT / "config" / name, work / "config")
    _git(work, "init", "-q")
    _git(work, "config", "user.name", "t")
    _git(work, "config", "user.email", "t@example.org")
    _git(work, "remote", "add", "origin", str(tmp_path / "origin.git"))
    _commit_config(work)
    _write_week(work, {"engineer": 1})
    return work


def _commit_config(work: Path) -> None:
    _git(work, "add", "config")
    _git(work, "commit", "-q", "-m", "config")


def _write_week(work: Path, counts: dict[str, int]) -> None:
    record = {"week": "2026-W30", "counts": counts}
    (work / "public-data/trends.ndjson").write_text(json.dumps(record) + "\n")


def _publish(work: Path, **env: str) -> subprocess.CompletedProcess[str]:
    drop = ("GIT_", "GITHUB_", "TRENDS_", "MAKE", "MFLAGS")
    base = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    cmd = ["make", "trends_data"]
    return subprocess.run(cmd, cwd=work, env=base | env, capture_output=True, text=True)  # noqa: S603 - fixed command, no shell


def _published(work: Path) -> str:
    return _git(work, "ls-remote", "origin", "refs/heads/data").strip()


def test_publishing_from_a_local_machine_needs_an_explicit_override(clone: Path) -> None:
    refused = _publish(clone)
    assert refused.returncode != 0
    assert "TRENDS_LOCAL=1" in refused.stdout
    assert not _published(clone)

    assert _publish(clone, TRENDS_LOCAL="1").returncode == 0
    assert _published(clone)


def test_the_nightly_run_publishes_without_an_override(clone: Path) -> None:
    assert _publish(clone, GITHUB_ACTIONS="true").returncode == 0
    assert _published(clone)


def test_unknown_keywords_are_not_published(clone: Path) -> None:
    _write_week(clone, {"private word": 1})
    assert _publish(clone, GITHUB_ACTIONS="true").returncode != 0
    assert not _published(clone)


def test_a_keyword_dropped_from_the_config_does_not_block_its_published_history(
    clone: Path,
) -> None:
    assert _publish(clone, GITHUB_ACTIONS="true").returncode == 0
    (clone / "config/keywords.json").write_text('{"interest": ["ai"], "title_roles": []}')
    _commit_config(clone)
    assert _publish(clone, GITHUB_ACTIONS="true").returncode == 0

    # Once the branch is deleted, its old names are no longer allowed.
    _git(clone.parent / "origin.git", "update-ref", "-d", "refs/heads/data")
    assert _publish(clone, GITHUB_ACTIONS="true").returncode != 0
    assert not _published(clone)


def test_an_uncommitted_keyword_is_not_published(clone: Path) -> None:
    path = clone / "config/keywords.json"
    path.write_text('{"interest": ["private word"], "title_roles": []}')
    _write_week(clone, {"private word": 1})
    assert _publish(clone, GITHUB_ACTIONS="true").returncode != 0
    assert not _published(clone)


def test_an_upper_case_keyword_matches_its_lower_case_count(clone: Path) -> None:
    (clone / "config/keywords.json").write_text('{"interest": ["RAG"], "title_roles": []}')
    _commit_config(clone)
    _write_week(clone, {"rag": 1})
    assert _publish(clone, GITHUB_ACTIONS="true").returncode == 0


def test_nothing_is_published_when_the_data_branch_cannot_be_read(clone: Path) -> None:
    _git(clone, "remote", "set-url", "origin", str(clone / "missing.git"))
    refused = _publish(clone, GITHUB_ACTIONS="true")
    assert refused.returncode != 0
    assert "cannot read the data branch" in refused.stdout


# --- contact data in committed text --------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        REAL_MAIL,
        f"mail me: <{REAL_MAIL}>",
        "+49 " + "170 1234567",
        "+1 (415) " + "555-0134",
        "0170/" + "1234567",
        "(415) " + "555-0134",
        "079 " + "123 45 67",
        "0170 " + "123 4567",
        "030 " + "1234 5678",
        "(0170) " + "1234567",
        "0170" + "1234567",
        "0041 79 " + "123 45 67",
        "415." + "555.0134",
        "?tel=+4179" + "1234567",
        "+41\u00a079\u00a0" + "123\u00a045\u00a067",
        REAL_MAIL.replace(AT, "%40"),
        "0049 170 " + "1234567",
        "079 123 " + "45 67",
        "0151" + "12345678",
        "(415) 555-" + "0100",
        # a leading zero, in groups or without gaps
        "079" + "0000000",
        "079/000" + " 00 00",
        "079.000" + ".00.00",
        "079-000" + "-00-00",
        "079'000" + "'00'00",
        "01 23 45 " + "67 89",
        "020 7946 " + "0000",
        # an area code in brackets
        "(044) 000 " + "00 00",
        "(0121) 000 " + "0000",
        "(22) 000 " + "00 00",
        # no zero and no bracket, but a word for phone before it
        "Tel. 612 34 " + "56 78",
        "phone: 21 234 " + "5678",
        "Tel\u00e9fono: 912 " + "345 678",
        "mobile_number = '512 " + "345 678'",
        '"home_phone": "415' + '5550100"',
        "Handy Nr. 32 12 " + "34 56",
        "06 1234" + "5678",
        "06-1234" + "5678",
        "030 / 123 4" + "5 67",
        "0171 - 123" + "4567",
        "(415) 555" + "0100",
        "415/555-" + "0100",
        "1-800-555-" + "0100",
        "0151 " + "123 456 78",
        "0176 " + "12 34 56 78",
        "0151 / " + "12 34 56 78",
        "Tel: 34-10-" + "1234",
    ],
)
def test_contact_data_is_found(text: str) -> None:
    assert contact.findings(text)


@pytest.mark.parametrize(
    "text",
    [
        "[email] [phone]",
        "jobs@example.org",
        "Co-Authored-By: Claude <noreply@anthropic.com>",
        "1+dependabot[bot]@users.noreply.github.com",
        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
        "2026-12-27 06:00, 1,234,567 ads, W27 to 2026-W52",
        "https://stripe.com/jobs/8047789?gh_jid=8047789",
        "git@github.com:qte77/polyfetch-scrape.git",
        "icon@2x.png chart.js@latest.tgz",
        "+1 2026-12-27 06:00, +3 (2026-12-27)",
        "Co-authored-by: github-actions <github-actions@github.com>, action@github.com",
        "Co-authored-by: github-actions <github-actions@github.com>",
        "uses: actions/checkout@v7.0.1",
        "https://user:password@db.internal/x and root@localhost.localdomain and a@b.test",
        "logo@2x.avif",
        "+12 2026-12-27 10:00",
        "2026-12-27T10:00:00+01:00",
        "see plans 013/014/015 and minutes 05/15/25/35/45",
        "0123456789",
        "BITMAP: 0110011001,01100110011",
        "phone: 192.168.1.10",
        "mobile 29-12-2026",
        "mobile 2026.12.29",
        "class=cell-12345678",
        "00 00 01 00 00 00",
        "00000000: 01 02 03 04 05 06",
        "00 25 50 75 100",
        "from 01.02.2026 to 03.04.2026, 01.02.2026 10:30",
        "0.0123456789 and v0.10.20.30",
        "601 123 456 rows",
        "mobile 2026-12-29, mobile 29.12.2026, mobile: 320/375/414",
        "https://host.test/on-your-phone/123456789",
        "microphone 1234567, automobile 1234567",
    ],
)
def test_placeholders_and_plain_numbers_pass(text: str) -> None:
    assert contact.findings(text) == []


def test_commit_authors_and_messages_are_checked(tmp_path: Path) -> None:
    def commit(mail: str, message: str) -> None:
        ident = ("-c", "user.name=t", "-c", f"user.email={mail}")
        _git(tmp_path, *ident, "commit", "-q", "--allow-empty", "-m", message)

    _git(tmp_path, "init", "-q")
    commit("t@example.org", "start")
    base = _git(tmp_path, "rev-parse", "HEAD").strip()
    commit("t@example.org", "clean")
    assert contact.scan_commits(f"{base}..HEAD", tmp_path) == []

    commit("t@example.org", f"squash\n\nCo-authored-by: Jane <{REAL_MAIL}>")
    commit(REAL_MAIL, "clean message")
    found = contact.scan_commits(f"{base}..HEAD", tmp_path)
    assert len(found) == 2
    assert REAL_MAIL not in " ".join(found)


def test_text_added_and_removed_again_is_still_found(tmp_path: Path) -> None:
    def commit(text: str) -> None:
        (tmp_path / "a.md").write_text(text)
        _git(tmp_path, "add", "a.md")
        _git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "x")

    _git(tmp_path, "init", "-q")
    commit("start\n")
    base = _git(tmp_path, "rev-parse", "HEAD").strip()
    commit(f"{REAL_MAIL}\n")
    commit("clean\n")
    assert len(contact.scan_commits(f"{base}..HEAD", tmp_path)) == 1


@pytest.fixture
def history(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _commit_all(tmp_path)
    return tmp_path


def _commit_all(root: Path) -> None:
    _git(root, "add", "-A")
    ident = ("-c", "user.name=t", "-c", "user.email=t@example.org")
    _git(root, *ident, "commit", "-q", "--allow-empty", "-m", "x")


@pytest.mark.parametrize(
    ("attributes", "before"),
    [("*.md -diff", b""), ("* binary", b""), ("", b"\0\n"), ("", b"caf\xe9 ")],
    ids=["no-diff", "binary", "nul-byte", "latin-1"],
)
def test_files_git_does_not_show_as_text_are_checked(
    history: Path, attributes: str, before: bytes
) -> None:
    (history / ".gitattributes").write_text(attributes)
    (history / "a.md").write_bytes(before + REAL_MAIL.encode())
    _commit_all(history)
    assert len(contact.scan_commits("HEAD~1..HEAD", history)) == 1


@pytest.mark.parametrize("before", ["x\r", "x\rdiff --\n"])
def test_text_after_a_bare_carriage_return_is_checked(history: Path, before: str) -> None:
    (history / "a.md").write_bytes((before + REAL_MAIL).encode())
    _commit_all(history)
    assert len(contact.scan_commits("HEAD~1..HEAD", history)) == 1


def test_a_file_name_that_is_not_utf8_does_not_hide_the_file(history: Path) -> None:
    (history / os.fsdecode(b"caf\xe9.md")).write_text(REAL_MAIL)
    _commit_all(history)
    assert len(contact.scan_files(history)) == 1


def test_text_added_while_resolving_a_merge_is_checked(history: Path) -> None:
    main = _git(history, "branch", "--show-current").strip()
    for branch in ("side", main):
        _git(history, "checkout", "-q", *(["-b"] if branch == "side" else []), branch)
        (history / "a.md").write_text(branch)
        _commit_all(history)
    with pytest.raises(subprocess.CalledProcessError):
        _git(history, "merge", "-q", "side")
    (history / "a.md").write_text("+49 " + "170 1234567")
    _commit_all(history)
    assert len(contact.scan_commits("HEAD~1..HEAD", history)) == 1


def test_file_names_and_vendored_files_do_not_count(history: Path) -> None:
    (history / f"getty{AT}tty1.service").write_text("a")
    (history / "vendor").mkdir()
    (history / "vendor/a.txt").write_text(REAL_MAIL)
    _commit_all(history)
    assert contact.scan_commits("HEAD~1..HEAD", history) == []
    assert contact.scan_files(history) == []


def test_fonts_are_not_read(history: Path) -> None:
    for name in ("a.ttf", "sub/b.woff2"):
        (history / name).parent.mkdir(exist_ok=True)
        (history / name).write_text(REAL_MAIL)
    _commit_all(history)
    assert contact.scan_commits("HEAD~1..HEAD", history) == []
    assert contact.scan_files(history) == []


def test_an_added_line_that_looks_like_a_diff_header_is_checked(history: Path) -> None:
    (history / "a.md").write_text(f"++ {REAL_MAIL}\n")
    _commit_all(history)
    assert len(contact.scan_commits("HEAD~1..HEAD", history)) == 1


def test_a_very_long_word_does_not_hang_the_scan() -> None:
    assert contact.findings("a" * 500_000) == []


def test_no_contact_data_in_tracked_files() -> None:
    assert contact.scan_files(ROOT) == []


# --- which data files may be tracked -------------------------------------------------------------


def test_only_approved_data_files_are_tracked() -> None:
    private = ("config", "results", "public-data", "library", "input", "ui/public/data")
    approved = {
        "config/.gitkeep",
        "config/default-seed.json",
        "config/keywords.json",
        "config/lanes.json",
        "results/.gitkeep",
        "ui/public/data/demo.json",
    }
    assert set(_git(ROOT, "ls-files", *private).split()) <= approved


def test_real_dashboard_data_is_ignored() -> None:
    path = "ui/public/data/shortlist.json"
    assert _git(ROOT, "check-ignore", "--no-index", path).strip() == path
