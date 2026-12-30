"""Read workflow results from the files Claude Code leaves behind (#342).

``scripts/relevance_headless.sh`` runs ``cc-workflow-relevance.js`` as detached ``claude -p``
slices, each started with ``--session-id <uuid>`` and that id written to a sessions file BEFORE
launch, so a slice that dies (container stop, ``-p`` wait limit) is still found. Claude Code
appends one line per workflow agent event to
``~/.claude/projects/<cwd-slug>/<session>/subagents/workflows/<runId>/journal.jsonl``: a
``started`` line with the agent's ``label`` (``batch-NNN``), then ``result`` or ``failed``.

The journal is the one source that survives every outcome: a completed run, a run stopped by the
``-p`` background wait limit, and a container that died mid-run all leave their finished batches
there. The script's own return value is a plain concatenation of the per-batch ``relevant`` arrays,
so nothing is lost by reading batches instead. The journal format is not in the public docs
(observed with Claude Code 2.1.316); entries are parsed into models so a format change fails loud.

A finished run also leaves ``<session>/workflows/<runId>.json``, a record with the script's
arguments and full return value. ``persist-offer --offer <id>`` finds a tailor run there, and
``persist --from-runs`` the relevance runs of the current batch set.

Run::

    make relevance_collect  # collect-relevance <sessions.txt> --out <file>, then persist
"""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from ajoa_kit.persist_scored import load_manifest, parse_relevant, persist_result
from ajoa_kit.settings import AppSettings

if TYPE_CHECKING:
    from ajoa_kit.models import BatchManifest

BATCH_LABEL = re.compile(r"batch-(\d+)$")
BATCH_SET = re.compile(r"^# batch set (\w+)$", re.M)
SESSION_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class JournalEntry(BaseModel):
    """One workflow journal line (``launched``, then ``started`` / ``result`` / ``failed``)."""

    model_config = ConfigDict(extra="ignore")
    type: str
    key: str = ""  # absent on the run's opening ``launched`` line
    label: str = ""
    result: object = None  # a dict from a schema agent, text from others


class RunRecord(BaseModel):
    """One finished workflow run (undocumented format, observed with Claude Code 2.1.358)."""

    model_config = ConfigDict(extra="ignore")
    runId: str  # noqa: N815 -- Claude Code's field names
    workflowName: str  # noqa: N815
    status: str
    startTime: int  # noqa: N815
    args: object = None
    result: object = None

    @field_validator("args")
    @classmethod
    def _decode_args(cls, v: object) -> object:
        """Decode args passed as a JSON string; any other string is some other workflow's own."""
        try:
            return json.loads(v) if isinstance(v, str) else v
        except json.JSONDecodeError:
            return v

    @property
    def started(self) -> str:
        """The start time, readable (the record holds milliseconds)."""
        return f"{datetime.fromtimestamp(self.startTime / 1000, UTC):%Y-%m-%d %H:%M} UTC"


class Collected(BaseModel):
    """Every row the collected runs kept and the batch numbers that finished.

    The rows are as the agents returned them: ``persist`` parses them, and it removes no stored
    offer when it cannot read or tie a row, so a bad row must reach it.
    """

    relevant: list[object]
    done: set[int]


def cwd_slug(cwd: str | Path) -> str:
    """Claude Code's per-project folder name: the absolute cwd, non-alphanumerics as ``-``."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(cwd))


def default_projects_dir(cwd: Path | None = None) -> Path:
    """``~/.claude/projects/<cwd-slug>`` for ``cwd`` (default: the current directory)."""
    return Path.home() / ".claude" / "projects" / cwd_slug((cwd or Path.cwd()).resolve())


def _read_runs(projects: Path, workflow: str, arg: str, value: str) -> list[tuple[Path, RunRecord]]:
    """The recorded runs of ``workflow`` whose argument ``arg`` is ``value``, oldest first.

    An unreadable record (half-written, or another Claude Code version's) is skipped so that it
    does not block every other run, and named on stderr because it could be the wanted one.
    """
    runs: list[tuple[Path, RunRecord]] = []
    for path in sorted(projects.glob("*/workflows/*.json")):
        try:
            run = RunRecord.model_validate_json(path.read_bytes())
        except ValidationError:
            print(f"skipped an unreadable run record: {path}", file=sys.stderr)
            continue
        args = run.args if isinstance(run.args, dict) else {}
        if run.workflowName == workflow and args.get(arg) == value:
            runs.append((path, run))
    return sorted(runs, key=lambda r: r[1].startTime)


def find_offer_run(offer_id: str, projects: Path | None = None) -> tuple[Path, RunRecord]:
    """Return the newest recorded tailor run for ``offer_id`` and its file.

    Fails loud when there is none, or when the newest one has no result. A run that is still going
    may have no record yet, so the caller shows when the run it got was started.
    """
    projects = projects or default_projects_dir()
    runs = _read_runs(projects, "tailor-offer", "offerId", offer_id)
    if not runs:
        msg = f"no tailor run for {offer_id} under {projects}; pass the saved result as FILE"
        raise FileNotFoundError(msg)
    path, run = runs[-1]
    if run.status != "completed" or not isinstance(run.result, dict):
        msg = f"the newest tailor run for {offer_id} ({run.runId}) has no result: {run.status}"
        raise ValueError(msg)
    return path, run


def read_sessions(path: Path) -> list[str]:
    """Session ids from a sessions file: one UUID per line; blanks and ``#`` comments skipped."""
    ids = [line.split("#")[0].strip() for line in path.read_text().splitlines()]
    ids = [i for i in ids if i]
    bad = [i for i in ids if not SESSION_ID.fullmatch(i)]
    if bad or not ids:
        msg = f"{path}: expected one session UUID per line, got {bad or 'none'}"
        raise ValueError(msg)
    return ids


def read_batch_set(path: Path) -> str:
    """The batch set the slices screened, from the sessions file's ``# batch set <id>`` line."""
    match = BATCH_SET.search(path.read_text())
    return match.group(1) if match else ""


def _journal_entries(journal: Path) -> list[JournalEntry]:
    """The journal's lines; a last line cut off by a dying process is skipped and named."""
    text = journal.read_text(encoding="utf-8", errors="replace")  # it may end inside a character
    *lines, last = text.split("\n")  # a finished line ends in a newline
    entries = [JournalEntry.model_validate_json(line) for line in lines if line]
    if last:
        try:
            entries.append(JournalEntry.model_validate_json(last))
        except ValidationError:
            print(f"skipped a cut-off last line: {journal}", file=sys.stderr)
    return entries


def _batch_results(journal: Path) -> list[tuple[int, object]]:
    """``(batch number, raw result)`` for every finished batch agent in one journal."""
    labels: dict[str, str] = {}
    out: list[tuple[int, object]] = []
    for entry in _journal_entries(journal):
        if entry.type == "started":
            labels[entry.key] = entry.label
            continue
        match = BATCH_LABEL.match(labels.get(entry.key, ""))
        if entry.type == "result" and entry.result is not None and match:
            out.append((int(match.group(1)), entry.result))
    return out


def _is_screen(result: object) -> bool:
    """Whether an agent's result has the shape of a relevance batch."""
    return isinstance(result, dict) and isinstance(result.get("relevant"), list)


def _journal_results(journal: Path) -> list[tuple[int, list[object]]]:
    """``(batch number, kept rows)`` per finished batch; fails loud on any other result."""
    out: list[tuple[int, list[object]]] = []
    for batch, result in _batch_results(journal):
        data = result if isinstance(result, dict) else {}
        parse_relevant(data)
        out.append((batch, data["relevant"]))
    return out


def _screened(journal: Path) -> set[int]:
    """The batches a journal of an unknown workflow screened; none when it cannot be read."""
    try:
        return {batch for batch, result in _batch_results(journal) if _is_screen(result)}
    except ValidationError:
        print(f"skipped an unreadable run journal: {journal}", file=sys.stderr)
        return set()


def _id_and_score(row: object) -> tuple[str, float] | None:
    """A kept row's id and score, or None for a malformed row."""
    items, _ = parse_relevant({"relevant": [row]})
    return (items[0].id, items[0].score or 0) if items else None


def _add_screen(kept: list[object], screen: list[object]) -> list[object]:
    """Add another screen of the same batch; a JD in both keeps its higher-scored row.

    Rows are compared between screens only. Two rows of one screen, or of two batches, with the
    same id are different JDs with a mangled id (#513).
    """
    seen = {key[0]: (i, key[1]) for i, row in enumerate(kept) if (key := _id_and_score(row))}
    out = list(kept)
    for row in screen:
        key = _id_and_score(row)
        if key is None or key[0] not in seen:
            out.append(row)
        elif key[1] > seen[key[0]][1]:
            out[seen[key[0]][0]] = row
    return out


def collect(sessions: list[str], projects: Path) -> Collected:
    """Gather finished batches across sessions; a JD seen twice keeps its higher-scored row."""
    journals = [
        journal
        for sid in sessions
        for journal in sorted((projects / sid).glob("subagents/workflows/*/journal.jsonl"))
    ]
    batches: dict[int, list[object]] = {}
    for batch, rows in (result for journal in journals for result in _journal_results(journal)):
        batches[batch] = _add_screen(batches.get(batch, []), rows)
    return Collected(relevant=[r for rows in batches.values() for r in rows], done=set(batches))


def _has_record(journal: Path) -> bool:
    """Whether the run that wrote ``journal`` has a readable run record."""
    path = journal.parents[3] / "workflows" / f"{journal.parent.name}.json"
    try:
        RunRecord.model_validate_json(path.read_bytes())
    except (FileNotFoundError, ValidationError):
        return False
    return True


def _refuse_newer_unrecorded(projects: Path, started: dict[int, int]) -> None:
    """Fail loud when a run without a record screened a batch after the recorded run we would use.

    Its journal does not name the batch set, so its rows cannot be used, but they may be stored
    already (``collect-relevance``), and the older recorded screen would undo them. Only the
    journal's last write is dated, so this can also stop when that run was the earlier one.

    Args:
        projects: The Claude Code project folder.
        started: Per batch, when the recorded run we would use was started (milliseconds).
    """
    for journal in sorted(projects.glob("*/subagents/workflows/*/journal.jsonl")):
        written = journal.stat().st_mtime * 1000
        if written <= min(started.values(), default=written) or _has_record(journal):
            continue
        newer = [b for b in _screened(journal) if b in started and written > started[b]]
        if newer:
            msg = (
                f"batches {sorted(newer)} may have been screened later, by a run without a "
                f"readable record (still going, or dead): {journal}. Nothing was stored. Wait, "
                "take its result with collect-relevance, or screen these batches again"
            )
            raise ValueError(msg)


def collect_runs(manifest: BatchManifest, projects: Path | None = None) -> Collected:
    """Gather the finished batches of every recorded relevance run of the current batch set.

    A screen may be split over several runs, so all of them count. A batch screened more than once
    keeps its newest screen only: an older one may have judged against another evidence library.
    Rows come from the journals, which also hold the finished batches of a stopped run.
    """
    projects = projects or default_projects_dir()
    if not manifest.batch_set_id:
        msg = "the manifest has no batch set id to find the runs by; pass the saved result as FILE"
        raise ValueError(msg)
    runs = _read_runs(projects, "relevance", "batchSetId", manifest.batch_set_id)
    if not runs:
        msg = (
            f"no relevance run with batchSetId {manifest.batch_set_id} under {projects}; "
            "pass the saved result as FILE"
        )
        raise FileNotFoundError(msg)
    batches: dict[int, list[object]] = {}
    started: dict[int, int] = {}
    for path, run in runs:
        journal = path.parent.parent / "subagents" / "workflows" / path.stem / "journal.jsonl"
        got = dict(_journal_results(journal)) if journal.is_file() else {}
        print(f"relevance run started {run.started} ({run.status}): {len(got)} batches, {path}")
        batches.update(got)
        started.update(dict.fromkeys(got, run.startTime))
    _refuse_newer_unrecorded(projects, started)
    return Collected(relevant=[r for rows in batches.values() for r in rows], done=set(batches))


def _as_result(got: Collected, batch_set_id: str) -> dict:
    """The collected rows in the shape of the workflow's own return value, for ``persist``.

    screenedBatches: the batches that returned, so persist --merge removes re-screen drops from
    those only and leaves rows in unfinished batches alone (#515).
    """
    return {
        "relevant": got.relevant,
        "screenedBatches": sorted(got.done),
        "batchSetId": batch_set_id,
    }


def persist_runs() -> int:
    """Merge the recorded screens of the current batch set; return 1 if batches are missing."""
    manifest = load_manifest(AppSettings().results_dir)
    got = collect_runs(manifest)
    persist_result(_as_result(got, manifest.batch_set_id), merge=True)
    print(f"{len(got.done)}/{manifest.batch_count} batches done")
    gaps = missing_ranges(got.done, manifest.batch_count)
    if gaps:
        print("missing batches (a run still going may have no record yet); screen them with:")
        for start, limit in gaps:
            print(f"  startBatch: {start}, limitBatches: {limit}")
    return 1 if gaps else 0


def missing_ranges(done: set[int], batch_count: int) -> list[tuple[int, int]]:
    """Unfinished batches as ``(start, limit)`` runs, the form ``RANGES`` takes for a re-run."""
    ranges: list[tuple[int, int]] = []
    for batch in range(batch_count):
        if batch in done:
            continue
        if ranges and sum(ranges[-1]) == batch:
            ranges[-1] = (ranges[-1][0], ranges[-1][1] + 1)
        else:
            ranges.append((batch, 1))
    return ranges


def main(
    sessions_file: Path,
    *,
    out: Path,
    projects: Path | None = None,
    batch_count: int | None = None,
) -> int:
    """Write ``{"relevant": [...]}`` to ``out``; return 1 and print re-run ranges if batches miss.

    Also returns 1 when ``chunk`` replaced the batches after the screen started: the finished batch
    numbers then belong to another set, so neither coverage nor gaps can be told (#344).

    Args:
        sessions_file: The slices' session ids, one per line (written by the headless script).
        out: Where to write the combined result (feed it to ``ajoa-kit persist --merge``).
        projects: The Claude Code project folder (default: derived from the current directory).
        batch_count: Batches in the screened set (default: ``results/batches/manifest.json``).
    """
    got = collect(read_sessions(sessions_file), projects or default_projects_dir())
    screened = current = read_batch_set(sessions_file)
    if batch_count is None:
        manifest = load_manifest(AppSettings().results_dir)
        batch_count, current = manifest.batch_count, manifest.batch_set_id
    out.write_text(json.dumps(_as_result(got, screened)))
    if screened != current:
        print(f"{len(got.relevant)} JDs kept -> {out}, but the batches were re-chunked since")
        print("the screen, so its coverage is unknown. Store the rows that still match with:")
        print(f"  ajoa-kit persist {out} --merge")
        return 1
    print(f"{len(got.done)}/{batch_count} batches done, {len(got.relevant)} JDs kept -> {out}")
    gaps = missing_ranges(got.done, batch_count)
    if gaps:
        print("missing batches; re-run with:")
        print(f'  make relevance_headless RANGES="{" ".join(f"{s}:{n}" for s, n in gaps)}"')
        return 1
    return 0
