"""Value-add tests for collecting headless relevance runs from their workflow journals (#342).

Claude Code appends one journal line per workflow agent event under
``~/.claude/projects/<cwd-slug>/<session>/subagents/workflows/<runId>/journal.jsonl``. That file is
not in the public docs, so these fixtures pin the fields the collector relies on (observed with
Claude Code 2.1.316): a run cut short still leaves its finished batches there, a timed-out batch is
a ``failed`` line, and re-runs of the same batch must not double-count a JD.
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

import pytest

from ajoa_kit import __main__ as cli
from ajoa_kit import chunk, workflow_runs
from ajoa_kit.persist_scored import parse_relevant
from ajoa_kit.pull import write_pull_date

if TYPE_CHECKING:
    from pathlib import Path


def _row(jd_id: str, score: int) -> dict:
    return {"id": jd_id, "title": "Engineer", "company": "Acme", "best_lane": "ml", "score": score}


def _journal(
    projects: Path, session: str, events: list[tuple[str, str, list[dict] | None]]
) -> None:
    """Write one run's journal: ``(label, kind, rows)`` per agent; kind is result or failed."""
    run = projects / session / "subagents" / "workflows" / "wf_test-1"
    run.mkdir(parents=True)
    lines: list[dict] = [{"type": "launched"}]  # the real first line carries no key
    for n, (label, kind, rows) in enumerate(events):
        key = f"v2:{session}-{n}"
        lines.append({"type": "started", "key": key, "agentId": f"a{n}", "label": label})
        done = {"type": kind, "key": key, "agentId": f"a{n}"}
        if kind == "result":
            done["result"] = {"relevant": rows, "dropped_count": 0}
        lines.append(done)
    (run / "journal.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")


S1 = "4b8ef9d2-1e0c-4444-b56a-f44e32890206"


def test_cwd_slug_matches_claude_code_project_dir_naming() -> None:
    cwd = "/workspaces/qte77/agentic-job-offer-to-application-kit"
    assert workflow_runs.cwd_slug(cwd) == "-workspaces-qte77-agentic-job-offer-to-application-kit"


def test_collects_finished_batches_and_reports_failed_ones_as_missing(tmp_path: Path) -> None:
    _journal(
        tmp_path,
        "s1",
        [
            ("batch-000", "result", [_row("a", 5)]),
            ("batch-001", "failed", None),
            ("batch-002", "result", [_row("b", 4), _row("c", 3)]),
        ],
    )
    got = workflow_runs.collect(["s1"], tmp_path)
    assert sorted(r.id for r in parse_relevant({"relevant": got.relevant})[0]) == ["a", "b", "c"]
    assert got.done == {0, 2}
    assert workflow_runs.missing_ranges(got.done, batch_count=4) == [(1, 1), (3, 1)]


def test_rerun_of_a_batch_keeps_one_row_per_jd_with_the_higher_score(tmp_path: Path) -> None:
    _journal(tmp_path, "first", [("batch-000", "result", [_row("a", 3), _row("b", 4)])])
    _journal(tmp_path, "rerun", [("batch-000", "result", [_row("a", 5)])])
    got = workflow_runs.collect(["first", "rerun"], tmp_path)
    assert {r.id: r.score for r in parse_relevant({"relevant": got.relevant})[0]} == {
        "a": 5,
        "b": 4,
    }


def test_missing_ranges_merges_consecutive_batches_into_start_limit_pairs() -> None:
    done = {0, 1, 5, 9}
    assert workflow_runs.missing_ranges(done, batch_count=10) == [(2, 3), (6, 3)]


def test_main_writes_the_result_and_fails_listing_the_rerun_ranges(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    projects = tmp_path / "projects"
    _journal(projects, S1, [("batch-000", "result", [_row("a", 5)])])
    sessions = tmp_path / "sessions.txt"
    sessions.write_text(f"{S1}  # batches 0..2\n\n")
    out = tmp_path / "relevant.json"
    assert workflow_runs.main(sessions, out=out, projects=projects, batch_count=3) == 1
    written = json.loads(out.read_text())
    assert [r["id"] for r in written["relevant"]] == ["a"]
    assert written["screenedBatches"] == [0]  # persist --merge removes drops from these only (#515)
    assert 'RANGES="1:2"' in capsys.readouterr().out


def test_sessions_file_with_a_non_uuid_line_fails_loud(tmp_path: Path) -> None:
    bad = tmp_path / "sessions.txt"
    bad.write_text("not-a-session\n")
    with pytest.raises(ValueError, match="session UUID"):
        workflow_runs.main(bad, out=tmp_path / "o.json", projects=tmp_path, batch_count=1)


def _collect_with_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, screened: str) -> int:
    """Collect one finished slice of set ``screened`` while results/batches holds ``now``."""
    batches = tmp_path / "results" / "batches"
    batches.mkdir(parents=True)
    manifest = {"total_jobs": 1, "batch_size": 40, "batch_count": 1, "batch_set_id": "now"}
    (batches / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setenv("AJOA_RESULTS_DIR", str(tmp_path / "results"))
    _journal(tmp_path / "projects", S1, [("batch-000", "result", [_row("a", 5)])])
    sessions = tmp_path / "sessions.txt"
    sessions.write_text(f"# batch set {screened}\n{S1}  # batches 0..0\n")
    return workflow_runs.main(
        sessions, out=tmp_path / "relevant.json", projects=tmp_path / "projects"
    )


def test_collected_result_names_the_batch_set_it_was_screened_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _collect_with_set(tmp_path, monkeypatch, "now") == 0
    assert json.loads((tmp_path / "relevant.json").read_text())["batchSetId"] == "now"


def test_collect_stops_when_the_batches_were_rechunked_since_the_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # #344: "1/1 batches done" would be a lie, the finished batch belongs to another set. The rows
    # are still written, since the screen was paid for.
    assert _collect_with_set(tmp_path, monkeypatch, "before") == 1
    written = json.loads((tmp_path / "relevant.json").read_text())
    assert [r["id"] for r in written["relevant"]] == ["a"]
    assert written["batchSetId"] == "before"
    out = capsys.readouterr().out
    assert "re-chunked" in out
    assert "RANGES" not in out


def _run_record(projects: Path, run_id: str, offer: str, start: int, **over: object) -> Path:
    """Write one finished tailor run record, the file ``persist-offer --offer`` looks up."""
    record = {
        "runId": run_id,
        "workflowName": "tailor-offer",
        "status": "completed",
        "startTime": start,
        "args": {"offerId": offer, "lane": "ml"},
        "result": {"offer_id": offer, "match": run_id},
        **over,
    }
    path = projects / f"session-{run_id}" / "workflows" / f"{run_id}.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(record))
    return path


def test_offer_run_is_the_newest_tailor_run_of_that_offer(tmp_path: Path) -> None:
    # File order is the reverse of run order, so picking by name or by any newest run fails.
    # The Workflow tool may pass args as a JSON string.
    newest = _run_record(tmp_path, "wf_a", "x:1", 20, args='{"offerId": "x:1"}')
    _run_record(tmp_path, "wf_b", "x:1", 10)
    _run_record(tmp_path, "wf_c", "x:2", 30)
    _run_record(tmp_path, "wf_d", "x:1", 40, workflowName="relevance")
    _run_record(tmp_path, "wf_e", "x:1", 50, args=None)
    _run_record(tmp_path, "wf_f", "x:1", 60, args="not json")
    assert workflow_runs.find_offer_run("x:1", tmp_path)[0] == newest


@pytest.mark.parametrize("over", [{"status": "killed"}, {"result": None}])
def test_offer_run_that_did_not_finish_fails_instead_of_using_an_older_one(
    tmp_path: Path, over: dict
) -> None:
    _run_record(tmp_path, "wf_old", "x:1", 10)
    _run_record(tmp_path, "wf_new", "x:1", 20, **over)
    with pytest.raises(ValueError, match="wf_new"):
        workflow_runs.find_offer_run("x:1", tmp_path)


def test_offer_without_a_run_fails_loud(tmp_path: Path) -> None:
    _run_record(tmp_path, "wf_a", "x:2", 10)
    with pytest.raises(FileNotFoundError, match=r"x:1.*FILE"):
        workflow_runs.find_offer_run("x:1", tmp_path)


@pytest.mark.parametrize("by_id", [True, False])
def test_persist_offer_cli_writes_the_pack_from_the_run_or_the_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    by_id: bool,
) -> None:
    pack = {k: f"# {k}" for k in ("match", "cv", "cover_letter", "gap_report", "prefill_pack")}
    result = {**pack, "slug": "x:1", "offer_id": "x:1"}
    record = _run_record(tmp_path, "wf_a", "x:1", 1_798_542_000_000, result=result)
    monkeypatch.setenv("AJOA_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setattr(workflow_runs, "default_projects_dir", lambda: tmp_path)
    source = ["--offer", "x:1"] if by_id else [str(record)]
    monkeypatch.setattr("sys.argv", ["ajoa-kit", "persist-offer", *source, "--slug", "one"])
    cli.main()
    assert (tmp_path / "results" / "offers" / "one" / "cv.md").is_file()
    # The printed start time lets the user see that an older run was read.
    assert ("started 2026-12-29 11:00 UTC" in capsys.readouterr().out) == by_id


def test_persist_offer_with_an_empty_id_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflow_runs, "default_projects_dir", lambda: tmp_path)
    monkeypatch.setattr("sys.argv", ["ajoa-kit", "persist-offer", "--offer", ""])
    with pytest.raises(FileNotFoundError, match="no tailor run"):
        cli.main()


@pytest.mark.parametrize("content", ["{", '{"runId": "wf_x"}', '{"other": "format"}'])
def test_an_unreadable_run_record_does_not_block_the_others(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    # A half-written record, or one from another Claude Code version, may belong to any workflow.
    good = _run_record(tmp_path, "wf_a", "x:1", 10)
    _run_record(tmp_path, "wf_bad", "x:1", 20).write_text(content)
    assert workflow_runs.find_offer_run("x:1", tmp_path)[0] == good
    assert "wf_bad.json" in capsys.readouterr().err  # the skipped one could be the wanted run


def _screen(
    projects: Path,
    run_id: str,
    start: int,
    events: list[tuple[str, str, list[dict] | None]],
    *,
    set_id: str = "now",
    **over: object,
) -> None:
    """Write one relevance run as Claude Code leaves it: the run record and the agents' journal."""
    session = f"session-{run_id}"
    _journal(projects, session, events)
    runs = projects / session / "subagents" / "workflows"
    (runs / "wf_test-1").rename(runs / run_id)
    args = {"batchCount": 3, "batchSetId": set_id}
    _run_record(projects, run_id, "", start, **{"workflowName": "relevance", "args": args, **over})


def _batches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, set_id: str = "now") -> Path:
    """A results dir with three one-JD batches (a, b, c) and a run folder beside it."""
    results = tmp_path / "results"
    (results / "batches").mkdir(parents=True)
    for i, jd in enumerate("abc"):
        record = {k: v for k, v in _row(jd, 0).items() if k in ("id", "title", "company")}
        (results / "batches" / f"batch-{i:03d}.json").write_text(
            json.dumps([{**record, "url": f"https://x/{jd}"}])
        )
    manifest = {"total_jobs": 3, "batch_size": 1, "batch_count": 3, "batch_set_id": set_id}
    (results / "batches" / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setenv("AJOA_RESULTS_DIR", str(results))
    monkeypatch.setattr(workflow_runs, "default_projects_dir", lambda: tmp_path / "projects")
    return results


def _persist_from_runs(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr("sys.argv", ["ajoa-kit", "persist", "--from-runs"])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert isinstance(stop.value.code, int)
    return stop.value.code


def _stored(results: Path) -> dict[str, int]:
    rows = json.loads((results / "jobs-scored.json").read_text())["relevant"]
    return {r["id"]: r["score"] for r in rows}


def test_persist_from_runs_joins_the_slices_of_the_current_batch_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The newest run alone would lose the first slice; every run would mix in another batch set,
    # whose batch numbers mean other JDs. A stopped run has no result but keeps finished batches.
    results = _batches(tmp_path, monkeypatch)
    projects = tmp_path / "projects"
    _screen(projects, "wf_1", 10, [("batch-000", "result", [_row("a", 5)])])
    second = [("batch-001", "result", [_row("b", 4)]), ("batch-002", "result", [_row("c", 3)])]
    _screen(projects, "wf_2", 1_798_542_000_000, second, status="killed", result=None)
    _screen(projects, "wf_3", 30, [("batch-000", "result", [_row("b", 5)])], set_id="before")
    assert _persist_from_runs(monkeypatch) == 0
    assert _stored(results) == {"a": 5, "b": 4, "c": 3}
    out = capsys.readouterr().out
    assert "started 2026-12-29 11:00 UTC" in out
    assert "wf_3" not in out


def test_persist_from_runs_takes_the_newest_screen_of_a_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Screened again, say after the evidence library changed: the older verdict must not win by
    # its higher score, nor bring back a JD the newer screen dropped.
    results = _batches(tmp_path, monkeypatch)
    projects = tmp_path / "projects"
    new = [("batch-000", "result", [_row("a", 3)]), ("batch-001", "result", [])]
    _screen(projects, "wf_a", 20, new)
    old = [(f"batch-00{i}", "result", [_row(jd, 5)]) for i, jd in enumerate("abc")]
    _screen(projects, "wf_b", 10, old)
    assert _persist_from_runs(monkeypatch) == 0
    assert _stored(results) == {"a": 3, "c": 5}


def test_persist_from_runs_keeps_stored_rows_of_a_failed_batch_and_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    results = _batches(tmp_path, monkeypatch)
    (results / "jobs-scored.json").write_text(json.dumps({"relevant": [_row("b", 4)]}))
    events = [("batch-000", "result", [_row("a", 5)]), ("batch-001", "failed", None)]
    _screen(tmp_path / "projects", "wf_1", 10, events)
    assert _persist_from_runs(monkeypatch) == 1
    assert _stored(results) == {"a": 5, "b": 4}
    assert "startBatch: 1, limitBatches: 2" in capsys.readouterr().out


@pytest.mark.parametrize(("set_id", "says"), [("", "no batch set id"), ("now", "no relevance run")])
def test_persist_from_runs_never_uses_runs_it_cannot_tie_to_the_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, set_id: str, says: str
) -> None:
    # Runs and manifests from before #344 carry no id: equal, but not a match.
    _batches(tmp_path, monkeypatch, set_id)
    done = [("batch-000", "result", [_row("a", 5)])]
    _screen(tmp_path / "projects", "wf_1", 10, done, set_id="")
    monkeypatch.setattr("sys.argv", ["ajoa-kit", "persist", "--from-runs"])
    with pytest.raises((ValueError, FileNotFoundError), match=rf"{says}.*FILE"):
        cli.main()


def _store(results: Path, monkeypatch: pytest.MonkeyPatch, **flags: object) -> None:
    """Persist a first screen that kept a, b and c, then set ``flags`` on the stored rows."""
    projects = results.parent / "projects"
    rows = [{**_row(jd, 5), "rationale": f"fits {jd}"} for jd in "abc"]
    _screen(projects, "wf_1", 10, [(f"batch-00{i}", "result", [r]) for i, r in enumerate(rows)])
    assert _persist_from_runs(monkeypatch) == 0
    for path in (results / "jobs-scored.json", results / "ml" / "shortlist.json"):
        data = json.loads(path.read_text())
        for row in data["relevant"] if isinstance(data, dict) else data:
            row.update(flags)
        path.write_text(json.dumps(data))


def test_kept_rows_with_the_same_mangled_id_do_not_delete_an_offer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two batch agents both answer id "1" (#513). Merging them by that id hid one kept row, and
    # its stored offer was then removed as dropped.
    results = _batches(tmp_path, monkeypatch)
    _name_roles(results)
    _store(results, monkeypatch)
    again = [
        (f"batch-00{i}", "result", [{**_row("1", 4), "title": f"Role {jd}"}])
        for i, jd in enumerate("ab")
    ]
    _screen(tmp_path / "projects", "wf_2", 20, again)
    assert _persist_from_runs(monkeypatch) == 0
    assert _stored(results) == {"a": 4, "b": 4, "c": 5}


def test_collect_keeps_rows_with_the_same_mangled_id_from_different_batches(
    tmp_path: Path,
) -> None:
    rows = [("batch-000", "result", [_row("1", 5)]), ("batch-001", "result", [_row("1", 4)])]
    _journal(tmp_path, S1, rows)
    assert len(workflow_runs.collect([S1], tmp_path).relevant) == 2


def test_a_malformed_kept_row_does_not_delete_its_offer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    results = _batches(tmp_path, monkeypatch)
    _store(results, monkeypatch)
    bad = [("batch-000", "result", [{**_row("a", 0), "score": "x"}])]
    _screen(tmp_path / "projects", "wf_2", 20, bad)
    assert _persist_from_runs(monkeypatch) == 0
    assert _stored(results) == {"a": 5, "b": 5, "c": 5}
    assert "dropped 1 malformed" in capsys.readouterr().out


def test_a_journal_cut_off_in_its_last_line_loses_only_that_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = _batches(tmp_path, monkeypatch)
    _screen(tmp_path / "projects", "wf_1", 10, [("batch-000", "result", [_row("a", 5)])])
    journal = next((tmp_path / "projects").glob("*/subagents/workflows/wf_1/journal.jsonl"))
    whole = journal.read_text()
    journal.write_bytes(whole.encode() + '{"type":"resü'.encode()[:-1])  # inside a character
    assert _persist_from_runs(monkeypatch) == 1
    assert _stored(results) == {"a": 5}
    # Damage elsewhere is not a cut-off: fail loud.
    for damaged in (b'{"type":"resu\n', b'{"type":"\xc3"}\n'):
        journal.write_bytes(damaged + whole.encode())
        with pytest.raises(ValueError, match="validation error"):
            workflow_runs.persist_runs()


def test_persisting_the_same_screen_again_keeps_what_refresh_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Screen the gaps, persist again: every earlier batch is re-applied, and must not mark a
    # closed ad as open. A new verdict replaces the row.
    results = _batches(tmp_path, monkeypatch)
    _store(results, monkeypatch, stale=True, closed_at_source=True, scored_against="2026-12-01")
    newer = [("batch-002", "result", [{**_row("c", 4), "rationale": "judged again"}])]
    _screen(tmp_path / "projects", "wf_2", 20, newer)
    assert _persist_from_runs(monkeypatch) == 0
    scored = json.loads((results / "jobs-scored.json").read_text())["relevant"]
    lane = json.loads((results / "ml" / "shortlist.json").read_text())
    for rows in (scored, lane):
        assert {r["id"]: r["stale"] for r in rows} == {"a": True, "b": True, "c": False}
        assert next(r for r in rows if r["id"] == "a")["scored_against"] == "2026-12-01"


def _name_roles(results: Path) -> None:
    """Give each batch record its own title, "Role a" to "Role c"."""
    for i, jd in enumerate("abc"):
        path = results / "batches" / f"batch-{i:03d}.json"
        path.write_text(json.dumps([{**json.loads(path.read_text())[0], "title": f"Role {jd}"}]))


@pytest.mark.parametrize("first_batch", [[{**_row("a", 5), "title": "Role a"}], []])
def test_a_kept_row_under_another_jds_id_neither_deletes_nor_overwrites_an_offer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    first_batch: list[dict],
) -> None:
    # The agent of batch 1 kept b but answered with a's id: b looked dropped, and a got b's verdict.
    results = _batches(tmp_path, monkeypatch)
    _name_roles(results)
    _store(results, monkeypatch)
    again = [
        ("batch-000", "result", first_batch),
        ("batch-001", "result", [{**_row("a", 1), "title": "Role b"}]),
    ]
    _screen(tmp_path / "projects", "wf_2", 20, again)
    assert _persist_from_runs(monkeypatch) == 0
    assert _stored(results) == {"a": 5, "b": 5, "c": 5}
    assert "a Role b @ Acme" in capsys.readouterr().out


def test_two_kept_rows_with_one_jds_id_are_both_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Agents reword titles, so nothing says which of the two rows is really a.
    results = _batches(tmp_path, monkeypatch)
    _name_roles(results)
    _store(results, monkeypatch)
    again = [
        (f"batch-00{i}", "result", [{**_row("a", score), "title": "Reworded"}])
        for i, score in enumerate((2, 1))
    ]
    _screen(tmp_path / "projects", "wf_2", 20, again)
    assert _persist_from_runs(monkeypatch) == 0
    assert _stored(results) == {"a": 5, "b": 5, "c": 5}


def test_an_ad_listed_twice_under_its_own_id_and_name_is_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = _batches(tmp_path, monkeypatch)
    _name_roles(results)
    _store(results, monkeypatch)
    twice = {**_row("a", 3), "title": "Role a", "company": "Acme"}
    rows = [{**twice, "best_lane": "other"}, twice]
    _screen(tmp_path / "projects", "wf_2", 20, [("batch-000", "result", rows)])
    assert _persist_from_runs(monkeypatch) == 0
    assert _stored(results) == {"a": 3, "b": 5, "c": 5}
    lanes = [json.loads(p.read_text()) for p in results.glob("*/shortlist.json")]
    assert sorted(it["id"] for lane in lanes for it in lane) == ["a", "b", "c"]


@pytest.mark.parametrize(
    "lines",
    [
        # another workflow: a plain text result, then a result of its own shape
        [
            {"type": "started", "key": "k", "label": "batch-000"},
            {"type": "result", "key": "k", "result": "done"},
        ],
        [
            {"type": "started", "key": "k", "label": "batch-000"},
            {"type": "result", "key": "k", "result": {"summary": "done"}},
        ],
        ["damaged", {"type": "launched"}],
    ],
)
def test_a_newer_journal_that_is_no_relevance_screen_does_not_stop_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: list[object]
) -> None:
    results = _batches(tmp_path, monkeypatch)
    _store(results, monkeypatch)
    journal = tmp_path / "projects" / "s" / "subagents" / "workflows" / "wf_x" / "journal.jsonl"
    journal.parent.mkdir(parents=True)
    text = [line if isinstance(line, str) else json.dumps(line) for line in lines]
    journal.write_text("\n".join(text) + "\n")
    assert _persist_from_runs(monkeypatch) == 0
    assert _stored(results) == {"a": 5, "b": 5, "c": 5}


@pytest.mark.parametrize("record", [None, "{"])
def test_a_newer_screen_without_a_run_record_stops_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: str | None
) -> None:
    # Its results may be stored already (collect-relevance): replaying the older recorded run would
    # delete them. Screening the batch once more makes the recorded run the newest again.
    results = _batches(tmp_path, monkeypatch)
    projects = tmp_path / "projects"
    _screen(projects, "wf_1", 10, [("batch-000", "result", [])])
    _screen(projects, "wf_2", 20, [("batch-000", "result", [_row("a", 5)])])
    lost = projects / "session-wf_2" / "workflows" / "wf_2.json"
    lost.unlink() if record is None else lost.write_text(record)
    (results / "jobs-scored.json").write_text(json.dumps({"relevant": [_row("a", 5)]}))
    with pytest.raises(ValueError, match=r"wf_2.*collect-relevance"):
        workflow_runs.persist_runs()
    assert _stored(results) == {"a": 5}
    later = 1000 * (int(time.time()) + 60)
    _screen(projects, "wf_3", later, [("batch-000", "result", [_row("a", 4)])])
    assert _persist_from_runs(monkeypatch) == 1  # batches 1 and 2 are still missing
    assert _stored(results) == {"a": 4}


@pytest.mark.parametrize(("pull", "stale"), [("2026-12-01", True), ("2026-12-03", False)])
def test_a_new_verdict_keeps_what_refresh_found_unless_a_later_pull_saw_the_ad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pull: str, stale: bool
) -> None:
    # Judging an old copy of the ad again does not prove that it is open. a also changes lanes.
    results = _batches(tmp_path, monkeypatch)
    found = {"stale": True, "closed_at_source": True, "last_checked": "2026-12-02"}
    _store(results, monkeypatch, **found)
    write_pull_date(results, pull)
    again = [
        ("batch-000", "result", [{**_row("a", 4), "best_lane": ""}]),
        ("batch-001", "result", [_row("b", 4)]),
    ]
    _screen(tmp_path / "projects", "wf_2", 20, again)
    assert _persist_from_runs(monkeypatch) == 0
    for lane, jd in (("unsorted", "a"), ("ml", "b")):
        rows = json.loads((results / lane / "shortlist.json").read_text())
        row = next(r for r in rows if r["id"] == jd)
        assert (row["score"], row["stale"], bool(row["closed_at_source"])) == (4, stale, stale)


def test_chunk_prints_the_args_that_tie_a_screen_to_its_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    results = _batches(tmp_path, monkeypatch)
    (results / "jobs-raw.json").write_text(json.dumps([{"id": "a"}, {"id": "b"}]))
    chunk.main(batch=1)
    printed = capsys.readouterr().out.splitlines()[-1]
    args = json.loads(printed[printed.index("{") :])
    manifest = json.loads((results / "batches" / "manifest.json").read_text())
    assert args["batchCount"] == 2
    assert args["batchSetId"] == manifest["batch_set_id"]
    assert args["resultsDir"] == str(results)
