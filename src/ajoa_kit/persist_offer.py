"""Persist a ``cc-workflow-tailor-offer.js`` result into a per-offer application pack.

The Workflow tool returns the tailored pack (it cannot write files); this turns that
returned JSON into on-disk markdown artifacts a human reviews before submitting. Run::

    python -m ajoa_kit.persist_offer <path-to-workflow-result.json> [--slug SLUG]

Writes ``results/offers/<slug>/{match,cv,cover-letter,gap-report,prefill-pack}.md`` (plus a
``coverage-report.md`` when the pack carries ``must_haves``, a ``cv-ats-check.md`` when the CV
trips the parse-safety pass, #75, a ``cv-stuffing-check.md`` when it trips the keyword-stuffing
pass, #272, a ``jd-truncation-check.md`` when the source JD sat at the ingest description cap,
#347, a ``lane-grounding-check.md`` when the evidence library lacks the pack's lane angle, #348, a
``cv-grounding-check.md`` when the CV cites a distinctive number absent from the evidence library,
an ``honesty-check.md`` when a must-have looks marked covered without real evidence — arc-011
Slice C — and an ``apply-via-check.md`` when a prefill pack line held a link or address its job
record, JD and the local evidence library do not allow, which is then replaced, #526, and a
``link-check.md`` when a line of the match, CV, cover letter or gap report did, #530), a
``meta.json``
recording the JD id so the local dashboard can join the pack back to its shortlist row (#209),
and ``result.json``, the pack itself, so a hand-edited artifact can be re-rendered from source
(#365), plus ``job-ad.json``, the ad's ``jobs-raw.json`` record, since every ingest rewrites that
file and drops ads that were taken down (#452). It is third-party text: read it as data, never
open it as a rendered document. The results root comes from
``AppSettings`` (``AJOA_RESULTS_DIR`` / CWD), so an alternate workspace works.

The input file is never rewritten or removed: it is unchecked agent output, kept as the only copy
of a line the link check replaced (a false positive can be recovered from it), and must be read as
text, never opened as a rendered document (#530).

No submission, no auto-apply: the prefill pack is a human-review artifact only — it lists
application fields for a person to fill and submit manually, never a script or link that
auto-submits (see ``research.md`` §Delivery for the safe/unsafe boundary, #8).
"""

from __future__ import annotations

import argparse
import functools
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from ajoa_kit.apply_via import LINK_REMOVED, Allowed, check_apply_via, check_links, own_links
from ajoa_kit.apply_via import OFF_HOST as APPLY_VIA_OFF_HOST
from ajoa_kit.apply_via import WARNING as APPLY_VIA_WARNING
from ajoa_kit.ats_check import parse_safety_warnings
from ajoa_kit.coverage import coverage_summary, honesty_warnings
from ajoa_kit.defaults import DESC_CAP
from ajoa_kit.evidence_diff import library_stamp
from ajoa_kit.grounding import grounding_warnings
from ajoa_kit.models import OfferMeta
from ajoa_kit.pull import pull_date
from ajoa_kit.settings import AppSettings
from ajoa_kit.stuffing import stuffing_warnings

if TYPE_CHECKING:
    from collections.abc import Callable

# (pack key, output filename, rendered H1 heading) — the order files are written in.
ARTIFACTS: list[tuple[str, str, str]] = [
    ("match", "match.md", "Match assessment"),
    ("cv", "cv.md", "Tailored CV"),
    ("cover_letter", "cover-letter.md", "Cover letter"),
    ("gap_report", "gap-report.md", "Gap report"),
    ("prefill_pack", "prefill-pack.md", "Prefill pack (human review — do not auto-submit)"),
]

# The pack's source, kept beside its rendered artifacts (#365); `persist-offer <dir>/result.json`
# re-renders them.
SOURCE = "result.json"

# The ad the pack was written for, as stored in jobs-raw.json (#452).
JOB_AD = "job-ad.json"

_NON_SLUG = re.compile(r"[^a-z0-9]+")


def safe_slug(raw: str) -> str:
    """Reduce an arbitrary offer id to one confined path segment (no traversal).

    Lowercases, collapses every non-alphanumeric run to ``-``, and trims dashes — so
    separators, ``..`` and absolute paths cannot escape ``results/offers/``.

    Args:
        raw: Untrusted slug source (e.g. a JD id like ``ashby:acme-ai:101``).

    Returns:
        A safe single-segment slug.

    Raises:
        ValueError: If nothing slug-worthy remains after sanitizing.
    """
    slug = _NON_SLUG.sub("-", raw.lower()).strip("-")
    if not slug:
        raise ValueError(f"empty slug after sanitizing: {raw!r}")
    return slug


def render(pack: dict) -> list[tuple[str, str]]:
    """Validate the pack and render each artifact to ``(filename, markdown)``.

    Args:
        pack: The tailor result; must hold a non-empty string for every artifact key.

    Returns:
        One ``(filename, content)`` pair per artifact, in ``ARTIFACTS`` order.

    Raises:
        ValueError: If any artifact field is missing or not a non-empty string.
    """
    rendered: list[tuple[str, str]] = []
    for key, filename, heading in ARTIFACTS:
        value = pack.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"pack missing required artifact: {key}")
        # Tailor agents sometimes embed the title block inside the value itself (#351) — strip
        # any LEADING frontmatter block(s) so the canonical wrap below is the only one; a `---`
        # rule mid-body is content and stays.
        body = value.strip()
        stripped = strip_frontmatter(body)
        while stripped != body:
            body = stripped.strip()
            stripped = strip_frontmatter(body)
        # Title as YAML frontmatter (not a wrapping `# H1`) so each artifact keeps a single H1
        # from its own body — markdownlint strips frontmatter, so no MD025 "multiple H1" noise.
        rendered.append(
            (filename, f'---\ntitle: "{heading}"\ngenerated_from: "{SOURCE}"\n---\n\n{body}\n')
        )
    return rendered


def _find_jd_record(jd_id: str, records: object) -> dict | None:
    """Find the ``jobs-raw.json`` record matching ``jd_id``, or ``None`` if absent/malformed."""
    for rec in records if isinstance(records, list) else []:
        if isinstance(rec, dict) and rec.get("id") == jd_id:
            return rec
    return None


def jd_truncation_warning(jd_id: str | None, results_dir: Path, cap: int = DESC_CAP) -> str | None:
    """Detect a source JD that sits at the legacy ingest description cap (#347).

    The tailor pass grounds on ``results/jobs-raw.json``. Ingest used to truncate ``description``
    at :data:`ajoa_kit.defaults.DESC_CAP` chars, so a pack built from such a record silently lost
    whatever requirements sat past the cap, and the Match agents notice it only sometimes. The cap
    has since moved to :func:`ajoa_kit.chunk.main`, so freshly pulled records are complete and this
    check goes quiet on its own — it still matters for rows not yet re-pulled (delisted postings
    can never be re-pulled, so theirs stay truncated permanently).

    The length test is ``== cap``, not ``>= cap``. While ingest truncated, the two were equivalent
    because nothing could exceed the cap; once full text is stored, ``>=`` fires on every long
    posting — ~80% of the corpus — flagging exactly the packs that are now complete. Only the exact
    cap length is evidence of the legacy truncation.

    Deterministic check: a warning when the recorded description length is exactly the cap,
    ``None`` when the JD is complete or indeterminable (missing corpus / unknown id — never
    raises, never claims either way without evidence).

    Args:
        jd_id: The pack's JD id (``offer_id``/``id``); ``None``/empty skips the check.
        results_dir: The results root holding ``jobs-raw.json``.
        cap: The ingest description cap to compare against.

    Returns:
        A human-facing warning string, or ``None``.
    """
    if not jd_id:
        return None
    try:
        records = json.loads((results_dir / "jobs-raw.json").read_text())
    except (
        OSError,
        ValueError,
    ):  # Reason: also UnicodeDecodeError; never raise from a sidecar check
        return None
    rec = _find_jd_record(jd_id, records)
    if rec is None:
        return None
    desc = rec.get("description")
    if isinstance(desc, str) and len(desc) == cap:
        return (
            f"the ingested JD description sits at the {cap}-char ingest cap, so this "
            "pack was tailored from a truncated JD — open the live posting and check "
            "the requirements past the cut before submitting"
        )
    return None


def lane_angle_warning(lane: str | None, results_dir: Path) -> str | None:
    """Detect an evidence library that cannot ground the pack's lane (#348).

    ``cc-workflow-evidence-library.js`` derives a ``{lane}Angle`` field per lane in its ``lanes``
    arg, so a library built with a stale or partial lane set silently lacks angles that
    ``config/lanes.json`` defines. The 2026-06-29 library carried 5 of 7 — no ``mlAngle`` or
    ``fdeAngle`` — and the tailor agents fell back to a neighbouring lane's angle, only sometimes
    saying so. Deterministic check instead, in the same never-guess shape as
    :func:`jd_truncation_warning`: ``None`` when the angle is present or the situation is
    indeterminable (no lane, missing/unreadable library), a warning only on positive evidence.

    Args:
        lane: The pack's lane key (e.g. ``"ml"``); ``None``/empty skips the check.
        results_dir: The results root holding ``evidence-library.json``.

    Returns:
        A human-facing warning string, or ``None``.
    """
    if not lane:
        return None
    try:
        library = json.loads((results_dir / "evidence-library.json").read_text())
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(library, dict):
        return None
    field = f"{lane}Angle"
    if isinstance(library.get(field), str) and library[field].strip():
        return None
    return (
        f"the evidence library has no `{field}`, so this pack could not be grounded in the "
        f"{lane} lane's positioning and the tailor pass fell back to another lane — rebuild the "
        "library with the full lane set before relying on this pack"
    )


def _cv_ats_check(pack: dict, results_dir: Path) -> list[str]:
    return parse_safety_warnings(pack["cv"])


def _cv_stuffing_check(pack: dict, results_dir: Path) -> list[str]:
    return stuffing_warnings(pack["cv"])


def _jd_truncation_check(pack: dict, results_dir: Path) -> list[str]:
    jd_id = pack.get("offer_id") or pack.get("id")
    warning = jd_truncation_warning(jd_id, results_dir)
    return [warning] if warning else []


def _lane_grounding_check(pack: dict, results_dir: Path) -> list[str]:
    warning = lane_angle_warning(pack.get("lane"), results_dir)
    return [warning] if warning else []


def _cv_grounding_check(pack: dict, results_dir: Path) -> list[str]:
    try:
        library = json.loads((results_dir / "evidence-library.json").read_text())
    except (OSError, json.JSONDecodeError):
        return []
    return grounding_warnings(pack["cv"], library)


def _honesty_check(pack: dict, results_dir: Path) -> list[str]:
    return honesty_warnings(pack.get("must_haves") or [])


# Counts behind the "Apply via" sidecar (#526): lines replaced, and an off-host route (0 or 1). Kept
# in result.json so a re-render from it re-emits the sidecar; capped, since the keys could also
# arrive in agent output (they only add fixed warnings).
APPLY_VIA_KEY = "apply_via_replaced"
APPLY_VIA_OFF_HOST_KEY = "apply_via_off_host"
_APPLY_VIA_CAP = 10


def _replaced_count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return min(value, _APPLY_VIA_CAP) if value > 0 else 0


def _job_record(pack: dict, results_dir: Path) -> dict | None:
    """The pack's record from ``jobs-raw.json`` (never from the pack), or ``None`` (fail closed)."""
    jd_id = pack.get("offer_id") or pack.get("id")
    if not jd_id:
        return None
    return _find_jd_record(str(jd_id), _records(results_dir / "jobs-raw.json"))


def _records(path: Path) -> object:
    """Parsed ``jobs-raw.json`` (``[]`` when missing or unreadable), reused while unchanged."""
    try:
        st = path.stat()
        return _parse_records(str(path), st.st_mtime_ns, st.st_size)
    except (OSError, ValueError):  # Reason: a non-UTF-8 file raises UnicodeDecodeError
        return []


@functools.lru_cache(maxsize=1)
def _parse_records(path: str, mtime_ns: int, size: int) -> object:
    # Reason: drift-check re-renders every pack against the ~64 MB corpus; parse it once per change
    return json.loads(Path(path).read_text())


def _enforce_apply_via(pack: dict, record: dict | None, own: tuple[str, ...]) -> dict:
    """Return ``pack`` with its prefill pack checked and its route line written by code (#526).

    The returned copy carries :data:`APPLY_VIA_KEY` when a line was replaced.
    """
    text = pack.get("prefill_pack")
    if not isinstance(text, str):
        return pack  # render() rejects it
    checked, warnings = check_apply_via(text, record, own)
    out = {**pack, "prefill_pack": checked}
    counts = {
        APPLY_VIA_KEY: warnings.count(APPLY_VIA_WARNING),
        APPLY_VIA_OFF_HOST_KEY: min(warnings.count(APPLY_VIA_OFF_HOST), 1),
    }
    for key, now in counts.items():
        count = max(now, _replaced_count(pack.get(key)))
        out.pop(key, None)
        if count:
            out[key] = count
    return out


# The other artifacts (#530) and whether the record's url and the JD's links and emails are allowed
# in them: a CV and a cover letter keep only the candidate's own links. Per-artifact counts of
# replaced lines are kept in result.json under LINKS_KEY, capped like the Apply via counts.
LINK_ARTIFACTS = {"match": True, "cv": False, "cover_letter": False, "gap_report": True}
LINKS_KEY = "links_replaced"
LINK_WARNING = (
    "{count} line(s) of {filename} held a link or address that is not allowed there, so each was "
    "replaced by a fixed note. A CV and a cover letter keep only your own links from the evidence "
    "library; the match and the gap report also keep the job record's url and the posting's links "
    "and emails. This can be a false positive: the original text is only in the tailor workflow's "
    "result file, which is unchecked agent output, so read it as text, never open it as a document"
)
# The must_haves cells (#541) render in coverage-report.md and honesty-check.md; they get the gap
# report's allowlist, and a failing cell is replaced whole. Counted under LINKS_KEY like the rest.
MUST_HAVES_KEY = "must_haves"
MUST_HAVES_WARNING = (
    "{count} must-have value(s) in coverage-report.md held a link or address that is not the "
    "job record's url, a link or email from the posting, or one of your own links, so each was "
    "replaced by a fixed note there and in honesty-check.md. This can be a false positive: the "
    "original text is only in the tailor workflow's result file, which is unchecked agent output, "
    "so read it as text, never open it as a document"
)


def _stored_link_counts(pack: dict) -> dict[str, int]:
    stored = pack.get(LINKS_KEY)
    if not isinstance(stored, dict):
        return {}
    counts = {key: _replaced_count(stored.get(key)) for key in (*LINK_ARTIFACTS, MUST_HAVES_KEY)}
    return {key: count for key, count in counts.items() if count}


def _checked_cell(value: object, allowed: Allowed) -> tuple[object, int]:
    """``value`` in the form it was checked in, or :data:`LINK_REMOVED` (#541).

    A string is kept normalised, as the other artifacts are: the raw text can differ from what
    was scanned (NFKC can split a character into a space and a combining mark). Any other value
    renders as ``str(value)``, so it is kept only when normalising leaves that text unchanged.
    """
    if value is None:
        return value, 0
    text = str(value)
    checked, replaced = check_links(text, allowed)
    if replaced or not (isinstance(value, str) or checked == text):
        return LINK_REMOVED, 1
    return (checked if isinstance(value, str) else value), 0


def _checked_must_have(item: object, allowed: Allowed) -> tuple[object, int]:
    """One must_haves entry with each cell that coverage-report.md renders link-checked."""
    if not isinstance(item, dict):
        return item, 0
    out, replaced = dict(item), 0
    for field in ("requirement", "evidence"):
        if field in item:
            out[field], n = _checked_cell(item[field], allowed)
            replaced += n
    resources = item.get("resources")
    if isinstance(resources, list):
        pairs = [_checked_cell(r, allowed) for r in resources]
        out["resources"] = [v for v, _ in pairs]
        replaced += sum(n for _, n in pairs)
    return out, replaced


def _enforce_must_haves(pack: dict, allowed: Allowed) -> tuple[dict, int]:
    """``pack`` with its must_haves cells link-checked, and the number of cells replaced."""
    items = pack.get(MUST_HAVES_KEY)
    if not isinstance(items, list):
        return pack, 0
    pairs = [_checked_must_have(item, allowed) for item in items]
    return {**pack, MUST_HAVES_KEY: [v for v, _ in pairs]}, sum(n for _, n in pairs)


def _enforce_links(pack: dict, record: dict | None, own: tuple[str, ...]) -> dict:
    """Return ``pack`` with the match, CV, cover letter, gap report and must_haves link-checked."""
    allowed = {True: Allowed(record, own), False: Allowed(None, own)}
    stored = _stored_link_counts(pack)
    out, must_haves = _enforce_must_haves(pack, allowed[True])
    out = {k: v for k, v in out.items() if k != LINKS_KEY}
    now_counts = {MUST_HAVES_KEY: must_haves}
    for key, with_jd in LINK_ARTIFACTS.items():
        text = pack.get(key)
        if isinstance(text, str):  # render() rejects anything else
            out[key], now_counts[key] = check_links(text, allowed[with_jd])
    counts: dict[str, int] = {}
    for key in (*LINK_ARTIFACTS, MUST_HAVES_KEY):
        count = min(max(now_counts.get(key, 0), stored.get(key, 0)), _APPLY_VIA_CAP)
        if count:
            counts[key] = count
    if counts:
        out[LINKS_KEY] = counts
    return out


def enforce_links(pack: dict, results_dir: Path) -> dict:
    """Return ``pack`` with the five artifacts and the must_haves cells link-checked (#526, #530).

    The record (url and JD text) comes only from ``jobs-raw.json``, never from the pack, and is
    read once for both checks; an unknown record fails closed. The candidate's own links come from
    the local evidence library.
    """
    record = _job_record(pack, results_dir)
    own = own_links(results_dir / "evidence-library.json")
    return _enforce_links(_enforce_apply_via(pack, record, own), record, own)


def _apply_via_check(pack: dict, results_dir: Path) -> list[str]:
    off_host = [APPLY_VIA_OFF_HOST] if _replaced_count(pack.get(APPLY_VIA_OFF_HOST_KEY)) else []
    return [APPLY_VIA_WARNING] * _replaced_count(pack.get(APPLY_VIA_KEY)) + off_host


def _link_check(pack: dict, results_dir: Path) -> list[str]:
    counts = _stored_link_counts(pack)
    warnings = [
        LINK_WARNING.format(count=counts[key], filename=filename)
        for key, filename, _ in ARTIFACTS
        if key in counts
    ]
    if MUST_HAVES_KEY in counts:
        warnings.append(MUST_HAVES_WARNING.format(count=counts[MUST_HAVES_KEY]))
    return warnings


# (sidecar title, filename, check) — each check takes (pack, results_dir) and returns warnings;
# an empty list writes nothing and removes that check's stale file. Registry so a new deterministic
# check is one more entry, not a new inline block (arc-011 Slice C).
CHECKS: list[tuple[str, str, Callable[[dict, Path], list[str]]]] = [
    ("CV ATS parse-safety", "cv-ats-check.md", _cv_ats_check),
    ("CV keyword-stuffing check", "cv-stuffing-check.md", _cv_stuffing_check),
    ("Source JD truncation check", "jd-truncation-check.md", _jd_truncation_check),
    ("Lane grounding check", "lane-grounding-check.md", _lane_grounding_check),
    ("CV grounding check", "cv-grounding-check.md", _cv_grounding_check),
    ("Honesty check", "honesty-check.md", _honesty_check),
    ("Apply via check", "apply-via-check.md", _apply_via_check),
    ("Link check", "link-check.md", _link_check),
]


def _emit_check(offer_dir: Path, title: str, filename: str, warnings: list[str]) -> None:
    """Write one sidecar review-aid file when its check flags something, else remove a stale one.

    A re-persist over an existing offer dir must not keep a warning an earlier run wrote for a
    problem the current pack no longer has.
    """
    if not warnings:
        (offer_dir / filename).unlink(missing_ok=True)
        return
    items = "\n".join(f"- {w}" for w in warnings)
    (offer_dir / filename).write_text(
        f'---\ntitle: "{title}"\n---\n\n'
        "Review before submitting — non-blocking warnings, not errors.\n\n"
        f"{items}\n"
    )


def save_job_ad(offer_dir: Path, record: dict | None) -> None:
    """Keep the ad beside the pack (#452); without a record, a copy saved earlier stays."""
    if record is not None:
        (offer_dir / JOB_AD).write_text(json.dumps(record, indent=2, ensure_ascii=False))


def write_pack(pack: dict, slug: str, results_dir: Path, source_dir: Path | None = None) -> Path:
    """Write the validated pack to ``results_dir/offers/<safe-slug>/``.

    Validation happens before any write, so an incomplete pack leaves the disk untouched.
    When the pack carries ``must_haves``, a ``coverage-report.md`` is also written — outside
    the all-or-nothing artifact set, so packs without it are unaffected. :data:`CHECKS` then runs
    each deterministic review-aid check (CV parse-safety #75, keyword-stuffing #272, source-JD
    truncation #347, lane grounding #348, CV number-grounding and honesty, both arc-011 Slice C),
    writing its sidecar only when it flags something and removing a stale one from an earlier
    run when it does not — all non-blocking, outside the all-or-nothing set.

    Args:
        pack: The tailor result.
        slug: Untrusted offer slug (sanitized via :func:`safe_slug`).
        results_dir: The results root (from ``AppSettings``).
        source_dir: The root holding ``jobs-raw.json`` and the evidence library for the link
            check and the saved ad (default ``results_dir``); the drift check renders elsewhere
            but reads here.

    Returns:
        The offer directory that was written.
    """
    # The five artifacts are link-checked in code before anything renders, and the prefill pack's
    # route line is written by code, so a detected planted link never reaches their .md files,
    # their text in result.json or the dashboard (#526, #530); so are the must_haves cells that
    # coverage-report.md and honesty-check.md render (#541).
    pack = enforce_links(pack, source_dir or results_dir)
    files = render(pack)  # validate first — all-or-nothing
    offer_dir = results_dir / "offers" / safe_slug(slug)
    offer_dir.mkdir(parents=True, exist_ok=True)
    # The .md files are build output; keep their source so a hand-edit can be regenerated (#365).
    (offer_dir / SOURCE).write_text(json.dumps(pack, indent=2, ensure_ascii=False))
    for filename, content in files:
        (offer_dir / filename).write_text(content)
    save_job_ad(offer_dir, _job_record(pack, source_dir or results_dir))
    # Optional 6th artifact — kept OUT of ARTIFACTS so render()'s all-or-nothing
    # validation never requires it (older packs carry no must_haves).
    if pack.get("must_haves"):
        body = coverage_summary(pack["must_haves"], pack.get("gap_report", ""))
        cov = f'---\ntitle: "Coverage report"\n---\n\n{body}'
        (offer_dir / "coverage-report.md").write_text(cov)
    else:
        # A re-persist without must_haves must not keep an earlier run's coverage table (#487).
        (offer_dir / "coverage-report.md").unlink(missing_ok=True)
    # Deterministic review-aid sidecars (#75, #272, #347, #348; arc-011 Slice C) — each is
    # non-blocking, opt-out-free, and appears only when it flags something; never raises.
    for title, filename, check in CHECKS:
        _emit_check(offer_dir, title, filename, check(pack, results_dir))
    jd_id = pack.get("offer_id") or pack.get("id")
    # Sidecar for the local dashboard join (#209): the dir is named by the (maybe custom) slug, so
    # record the JD id -> this offer so build_ui_shortlist can attach cv/cover-letter by id.
    if jd_id:
        meta = OfferMeta(
            id=str(jd_id),
            slug=safe_slug(slug),
            tailored_against=pull_date(results_dir),
            evidence_library=library_stamp(results_dir / "evidence-library.json"),
        )
        (offer_dir / "meta.json").write_text(meta.model_dump_json())
    return offer_dir


def strip_frontmatter(md: str) -> str:
    r"""Drop the ``---\ntitle: "..."\n---`` block :func:`render` prepends, returning the body."""
    if md.startswith("---\n"):
        end = md.find("\n---\n", 4)
        if end != -1:
            return md[end + len("\n---\n") :].lstrip("\n")
    return md


# The artifacts the dashboard expand shows (cv, cover letter, prefill pack); filenames sourced from
# ARTIFACTS (single source). The prefill pack is the human-review field list — a local Copy target
# for manual paste, never auto-submitted (research.md §Delivery).
_JOIN_KEYS = {"cv", "cover_letter", "prefill_pack"}
_JOIN_DOCS = {key: filename for key, filename, _ in ARTIFACTS if key in _JOIN_KEYS}


def _load_offer_index(results_dir: Path) -> dict[str, Path]:
    """Map each offer's JD id to its dir, from ``results_dir/offers/*/meta.json`` (#209)."""
    index: dict[str, Path] = {}
    for meta_path in (results_dir / "offers").glob("*/meta.json"):
        try:
            meta = OfferMeta.model_validate_json(meta_path.read_text())
        except (OSError, ValidationError):
            continue
        if meta.id:
            index[meta.id] = meta_path.parent
    return index


def _read_offer_docs(offer_dir: Path) -> dict[str, str]:
    """Read + strip the ``offer_dir`` join docs (cv / cover_letter / prefill_pack bodies)."""
    docs: dict[str, str] = {}
    for key, filename in _JOIN_DOCS.items():
        doc = offer_dir / filename
        if doc.is_file():
            docs[key] = strip_frontmatter(doc.read_text())
    return docs


def attach_tailor_docs(rows: list[dict], results_dir: Path) -> list[dict]:
    """Attach each row's cv / cover_letter / prefill_pack from its offer pack, joined by id (#209).

    Uses :func:`_load_offer_index` (id -> offer dir) + :func:`_read_offer_docs`; rows without a
    tailored pack stay untouched.
    """
    index = _load_offer_index(results_dir)
    for row in rows:
        rid = str(row.get("id") or "")
        offer_dir = index.get(rid) if rid else None
        if offer_dir is not None:
            row.update(_read_offer_docs(offer_dir))
    return rows


def load_pack(src: Path) -> dict:
    """Parse the workflow output JSON, tolerating the ``result`` wrapper.

    Args:
        src: Path to the workflow-result JSON.

    Returns:
        The pack dict (unwrapped from ``result`` when present).
    """
    data = json.loads(src.read_text())
    if "match" not in data and isinstance(data.get("result"), dict):
        data = data["result"]
    return data


def main(src: Path | None = None, slug: str | None = None) -> None:
    """Write an offer pack to results/; reads args from argv when called directly.

    Args:
        src: Path to the workflow-result JSON (defaults to the first CLI arg).
        slug: Offer slug override (defaults to ``--slug`` or the pack's ``slug``/``id``).
    """
    if src is None:
        parser = argparse.ArgumentParser(prog="ajoa-kit persist-offer")
        parser.add_argument("file", metavar="FILE", help="Path to workflow-result.json.")
        parser.add_argument("--slug", default=None, help="Offer slug (default: pack slug/id).")
        ns = parser.parse_args()
        src = Path(ns.file)
        slug = ns.slug
    pack = load_pack(src)
    slug = slug or pack.get("slug") or pack.get("id") or pack.get("company")
    if not slug:
        raise ValueError("no slug: pass --slug or include slug/id/company in the pack")
    results = AppSettings().results_dir
    offer_dir = write_pack(pack, slug=slug, results_dir=results)
    print(f"wrote offer pack -> {offer_dir} ({len(ARTIFACTS)} artifacts)")


if __name__ == "__main__":
    main()
