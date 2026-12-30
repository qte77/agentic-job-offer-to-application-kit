"""Value-add tests for persist_scored parse-on-read (ADR-0003).

The relevance result is JSON-Schema-validated in the JS workflow, but that guarantee is lost when
Python re-reads the file (a human passes the path — it may be hand-edited, truncated, or wrong). So
persist re-validates: fail loud on a non-result, drop+count malformed items, flag un-laned ones.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ajoa_kit import persist_scored

if TYPE_CHECKING:
    from pathlib import Path


def _item(jid: str, lane: str, score: object, **kw: object) -> dict:
    return {
        "id": jid,
        "title": f"{jid} engineer",
        "company": "Acme",
        "best_lane": lane,
        "score": score,
        "verdict": "shortlist",
        "rationale": "fits",
        "url": f"https://x/{jid}",
        **kw,
    }


def _record(jid: str, **kw: object) -> dict:
    """A batch record as `chunk` writes it, matching what `_item` returns for the same id."""
    return {
        "id": jid,
        "title": f"{jid} engineer",
        "company": "Acme",
        "url": f"https://x/{jid}",
        **kw,
    }


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    result: dict,
    *,
    merge: bool = False,
    batches: list[list[dict]] | None = None,
    batch_set_id: str = "set-1",
) -> Path:
    """Persist ``result``; ``batches`` are the screened records (default: one per result item)."""
    results = tmp_path / "results"
    results.mkdir(exist_ok=True)  # exist_ok: a merge test persists twice into one results dir
    monkeypatch.setenv("AJOA_RESULTS_DIR", str(results))
    if batches is None:
        items = [r for r in result.get("relevant", []) if isinstance(r, dict)]
        batches = [[_record(r["id"]) for r in items]]
    out = results / "batches"
    out.mkdir(exist_ok=True)
    for stale in out.glob("batch-*.json"):  # as `chunk` does: a new run replaces the old batches
        stale.unlink()
    for i, recs in enumerate(batches):
        (out / f"batch-{i:03d}.json").write_text(json.dumps(recs))
    manifest = {"total_jobs": 1, "batch_size": 40, "batch_count": len(batches)}
    (out / "manifest.json").write_text(json.dumps({**manifest, "batch_set_id": batch_set_id}))
    src = tmp_path / "result.json"
    src.write_text(json.dumps(result))
    persist_scored.main(src=src, merge=merge)
    return results


def test_valid_result_writes_per_lane_shortlists_sorted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = _run(
        tmp_path,
        monkeypatch,
        {
            "relevant": [
                _item("a", "engineering", 3),
                _item("b", "engineering", 5),
                _item("c", "cloud", 4),
            ]
        },
    )
    eng = json.loads((results / "engineering" / "shortlist.json").read_text())
    assert [j["id"] for j in eng] == ["b", "a"]  # sorted by score desc
    assert (results / "cloud" / "shortlist.json").is_file()
    assert json.loads((results / "jobs-scored.json").read_text())["relevant"][0]["id"] == "a"


def test_rows_record_the_pull_they_were_scored_against(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #346: a shortlist row stamps the ingest pull it was scored against; a merge re-stamps only the
    # re-scored rows, so an old screen stays visibly old.
    results = tmp_path / "results"
    results.mkdir()
    (results / "last-pull.json").write_text(json.dumps({"date": "2026-07-01"}))
    _run(tmp_path, monkeypatch, {"relevant": [_item("a", "engineering", 4)]})
    (results / "last-pull.json").write_text(json.dumps({"date": "2026-10-19"}))
    _run(tmp_path, monkeypatch, {"relevant": [_item("b", "engineering", 5)]}, merge=True)
    eng = {j["id"]: j for j in json.loads((results / "engineering" / "shortlist.json").read_text())}
    assert eng["a"]["scored_against"] == "2026-07-01"
    assert eng["b"]["scored_against"] == "2026-10-19"


def test_unknown_result_field_survives_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A field the relevance schema grows beyond ScoredItem's known set must round-trip (#197):
    # extra="allow" keeps it through model_dump() into jobs-scored.json and the per-lane shortlist.
    results = _run(
        tmp_path, monkeypatch, {"relevant": [_item("a", "engineering", 4, confidence=0.9)]}
    )
    scored = json.loads((results / "jobs-scored.json").read_text())["relevant"][0]
    assert scored["confidence"] == 0.9
    eng = json.loads((results / "engineering" / "shortlist.json").read_text())[0]
    assert eng["confidence"] == 0.9  # survives into the per-lane bucket too


def test_malformed_items_are_dropped_and_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    results = _run(
        tmp_path,
        monkeypatch,
        {
            "relevant": [
                _item("a", "engineering", 4),
                "garbage",  # not a dict
                {"id": "b", "best_lane": "engineering", "score": "not-a-number"},  # bad score type
            ]
        },
    )
    eng = json.loads((results / "engineering" / "shortlist.json").read_text())
    assert [j["id"] for j in eng] == ["a"]  # the two malformed items dropped
    assert "dropped 2" in capsys.readouterr().out


def test_location_and_tenure_flagged_counts_surfaced_in_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # #370: the Workflow computes these per-batch and aggregates them (locationFlaggedCount /
    # tenureFlaggedCount), but persist_scored's summary line silently dropped both — fixed here.
    _run(
        tmp_path,
        monkeypatch,
        {
            "relevant": [_item("a", "engineering", 4)],
            "locationFlaggedCount": 2,
            "tenureFlaggedCount": 1,
        },
    )
    out = capsys.readouterr().out
    assert "2 location-flagged" in out
    assert "1 tenure-flagged" in out


def test_flagged_counts_omitted_from_summary_when_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A run with LOCATION_ACTIVE/TENURE_ACTIVE both off never includes either key -- the summary
    # must not print a stray "0 location-flagged" for a policy that was never evaluated.
    _run(tmp_path, monkeypatch, {"relevant": [_item("a", "engineering", 4)]})
    out = capsys.readouterr().out
    assert "location-flagged" not in out
    assert "tenure-flagged" not in out


def test_missing_relevant_array_fails_loud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setenv("AJOA_RESULTS_DIR", str(results))
    src = tmp_path / "r.json"
    src.write_text(json.dumps({"notes": "this is not a relevance result"}))
    with pytest.raises(ValueError, match="relevant"):
        persist_scored.main(src=src)


def test_unlaned_item_goes_to_unsorted_and_is_flagged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    results = _run(tmp_path, monkeypatch, {"relevant": [_item("a", "", 4)]})  # empty best_lane
    assert (results / "unsorted" / "shortlist.json").is_file()
    assert "un-laned" in capsys.readouterr().out


def test_persist_merge_unions_into_existing_buckets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # seed ml + fde buckets (default overwrite persist)
    _run(tmp_path, monkeypatch, {"relevant": [_item("a1", "ml", 3), _item("f1", "fde", 5)]})
    # --merge a new ml id + a re-scored existing ml id; fde is absent from this delta
    results = _run(
        tmp_path,
        monkeypatch,
        {"relevant": [_item("a2", "ml", 4), _item("a1", "ml", 9)]},
        merge=True,
    )
    ml = {j["id"]: j for j in json.loads((results / "ml" / "shortlist.json").read_text())}
    assert set(ml) == {"a1", "a2"}  # existing kept, new added
    assert ml["a1"]["score"] == 9  # same id -> the re-scored (incoming) item wins
    fde = json.loads((results / "fde" / "shortlist.json").read_text())
    assert [j["id"] for j in fde] == ["f1"]  # a lane absent from the delta is untouched


def test_persist_merge_unions_jobs_scored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _run(tmp_path, monkeypatch, {"relevant": [_item("a", "ml", 3)]})
    results = _run(
        tmp_path,
        monkeypatch,
        {"relevant": [_item("a", "ml", 9), _item("b", "ml", 4)]},
        merge=True,
    )
    rel = {j["id"]: j for j in json.loads((results / "jobs-scored.json").read_text())["relevant"]}
    assert set(rel) == {"a", "b"}  # relevant[] unioned by id
    assert rel["a"]["score"] == 9  # same id -> new wins


def test_persist_merge_evicts_relaned_offer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An offer that changes lane on --merge must move, not duplicate: it lands in its new lane only,
    # evicted from the old bucket (#236); an unrelated id in the old lane stays.
    _run(tmp_path, monkeypatch, {"relevant": [_item("x", "ml", 5), _item("keep", "ml", 3)]})
    results = _run(
        tmp_path,
        monkeypatch,
        {"relevant": [_item("x", "engineering", 6)]},
        merge=True,
    )
    eng = [j["id"] for j in json.loads((results / "engineering" / "shortlist.json").read_text())]
    ml = [j["id"] for j in json.loads((results / "ml" / "shortlist.json").read_text())]
    assert eng == ["x"]  # re-laned into engineering
    assert ml == ["keep"]  # evicted from ml; the unrelated ml id remains


def test_persist_routes_hallucinated_lane_to_unsorted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # a best_lane not in config/lanes.json is blanked and routed to unsorted/ (no junk
    # results/<bogus>/ dir) and tallied; a valid lane still buckets normally.
    results = _run(
        tmp_path,
        monkeypatch,
        {"relevant": [_item("a", "engineering", 4), _item("b", "nonsense-lane", 5)]},
    )
    assert not (results / "nonsense-lane").exists()  # no junk dir for the hallucinated lane
    unsorted = json.loads((results / "unsorted" / "shortlist.json").read_text())
    assert [j["id"] for j in unsorted] == ["b"]  # the bogus-lane JD kept, routed to unsorted
    assert (results / "engineering" / "shortlist.json").is_file()  # valid lane still buckets
    assert "invalid-lane" in capsys.readouterr().out  # tallied in the summary line


def test_deadline_and_deal_breaker_render_in_shortlist_md(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #271: the two GATE-2 flags surface in shortlist.md — deadline + a deal-breaker marker in the
    # row tag, plus a full deal-breaker bullet — and render nothing when unset.
    results = _run(
        tmp_path,
        monkeypatch,
        {
            "relevant": [
                _item(
                    "a", "engineering", 5, deadline="2026-07-31", deal_breaker="on-site NYC only"
                ),
                _item("b", "engineering", 4),  # neither flag set
            ]
        },
    )
    md = (results / "engineering" / "shortlist.md").read_text()
    assert "· due 2026-07-31 · deal-breaker]" in md  # flagged row's tag
    assert "  - deal-breaker: on-site NYC only" in md  # flagged row's detail bullet
    # 'b' adds neither: 'due ' appears once (a's tag), 'deal-breaker' twice (a's tag word + bullet)
    assert md.count("due ") == 1
    assert md.count("deal-breaker") == 2


def test_deadline_and_deal_breaker_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The two typed fields survive persist into jobs-scored.json and the per-lane shortlist.json.
    results = _run(
        tmp_path,
        monkeypatch,
        {
            "relevant": [
                _item(
                    "a", "engineering", 4, deadline="2026-07-31", deal_breaker="clearance required"
                )
            ]
        },
    )
    scored = json.loads((results / "jobs-scored.json").read_text())["relevant"][0]
    assert (scored["deadline"], scored["deal_breaker"]) == ("2026-07-31", "clearance required")
    eng = json.loads((results / "engineering" / "shortlist.json").read_text())[0]
    assert (eng["deadline"], eng["deal_breaker"]) == ("2026-07-31", "clearance required")


def _scored_ids(results: Path) -> set[str]:
    return {j["id"] for j in json.loads((results / "jobs-scored.json").read_text())["relevant"]}


def test_rows_are_matched_to_their_batch_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # #513: screen agents mangle ids and urls. The batch record, not the agent, is the source of
    # id/url/company/title; a row that matches no record is reported, never stored.
    records = [_record("a", url="https://jobs/a"), _record("c"), _record("d")]
    rows = [
        _item("a", "engineering", 4, url="https://wrong/a"),  # right id, wrong url
        _item("c-1f3", "engineering", 4, title="c engineer"),  # mangled id, unique company+title
        _item("zz", "engineering", 4, title="Ghost role", company="Nowhere"),  # matches nothing
    ]
    results = _run(tmp_path, monkeypatch, {"relevant": rows}, batches=[records])
    rel = {j["id"]: j for j in json.loads((results / "jobs-scored.json").read_text())["relevant"]}
    assert set(rel) == {"a", "c"}
    assert rel["a"]["url"] == "https://jobs/a"
    out = capsys.readouterr().out
    assert "1 unmatched" in out
    assert "Ghost role @ Nowhere" in out


def test_title_fallback_skips_a_record_already_claimed_by_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two rows must never collapse onto one record: a mangled row whose company+title points at a
    # record another row already matched by id stays unmatched.
    rows = [_item("a", "engineering", 4), _item("a-x", "engineering", 5, title="a engineer")]
    results = _run(tmp_path, monkeypatch, {"relevant": rows}, batches=[[_record("a")]])
    rel = json.loads((results / "jobs-scored.json").read_text())["relevant"]
    assert [(j["id"], j["score"]) for j in rel] == [("a", 4)]


def test_spacing_in_a_title_does_not_make_a_row_ambiguous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A posting title can carry stray spaces that the agent leaves out. With a sibling posting of
    # the same name, the row then named only the sibling, so its own correct id was refused.
    records = [
        _record("a", title="Engineer  II ", company="X"),
        _record("b", title="Engineer II", company="X"),
    ]
    rows = [_item(i, "engineering", 4, title="Engineer II", company="X") for i in ("a", "b")]
    results = _run(tmp_path, monkeypatch, {"relevant": rows}, batches=[records])
    rel = {j["id"]: j for j in json.loads((results / "jobs-scored.json").read_text())["relevant"]}
    assert set(rel) == {"a", "b"}
    assert rel["a"]["title"] == "Engineer  II "  # stored as the record has it


def test_persist_without_batch_records_fails_loud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No batch files means nothing to match against; persisting anyway would store agent ids
    # unchecked (or, matched against nothing, overwrite jobs-scored.json with an empty list).
    with pytest.raises(FileNotFoundError, match="batches"):
        _run(tmp_path, monkeypatch, {"relevant": [_item("a", "engineering", 4)]}, batches=[])
    assert not (tmp_path / "results" / "jobs-scored.json").exists()


def test_a_missing_manifest_says_to_run_chunk(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"manifest\.json.*chunk"):
        persist_scored.load_manifest(tmp_path)


def test_persist_fails_loud_when_no_row_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Batches from a later `chunk` run than the result: nothing matches, and nothing is written.
    rows = [_item("a", "engineering", 4)]
    with pytest.raises(ValueError, match="matched no"):
        _run(tmp_path, monkeypatch, {"relevant": rows}, batches=[[_record("other")]])
    assert not (tmp_path / "results" / "jobs-scored.json").exists()


def test_merge_removes_rows_the_rescreen_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # #515: a stored row whose JD was in a screened batch but did not come back was dropped by the
    # re-screen; it goes, as a fresh screen would drop it. Rows outside the screened batches stay.
    first = [_item("a", "ml", 5), _item("b", "ml", 4), _item("z", "ml", 4)]
    _run(tmp_path, monkeypatch, {"relevant": first})
    rescreen = {"relevant": [_item("a", "ml", 4)], "screenedBatches": [0], "batchSetId": "set-1"}
    results = _run(
        tmp_path, monkeypatch, rescreen, merge=True, batches=[[_record("a"), _record("b")]]
    )
    assert _scored_ids(results) == {"a", "z"}
    ml = [j["id"] for j in json.loads((results / "ml" / "shortlist.json").read_text())]
    assert sorted(ml) == ["a", "z"]
    assert "1 removed as dropped on re-screen" in capsys.readouterr().out


def test_merge_removes_nothing_from_batches_the_result_did_not_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A sliced run (startBatch/limitBatches) or a failed batch agent: only the batches the result
    # names were screened. Without that list nothing can be called dropped, so nothing is removed.
    _run(tmp_path, monkeypatch, {"relevant": [_item("a", "ml", 5), _item("b", "ml", 4)]})
    batches = [[_record("a")], [_record("b")]]
    results = _run(
        tmp_path,
        monkeypatch,
        {"relevant": [_item("a", "ml", 4)], "screenedBatches": [0], "batchSetId": "set-1"},
        merge=True,
        batches=batches,
    )
    assert _scored_ids(results) == {"a", "b"}  # b sat in batch 1, which this result did not screen
    results = _run(
        tmp_path, monkeypatch, {"relevant": [_item("a", "ml", 4)]}, merge=True, batches=batches
    )
    assert _scored_ids(results) == {"a", "b"}
    assert "no screenedBatches" in capsys.readouterr().out


def test_merge_removes_nothing_when_a_row_went_unmatched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # An unmatched row may be a kept JD whose id the agent mangled past recognition; its real id
    # would then look dropped. Removing nothing is the safe call, and the summary says why.
    _run(tmp_path, monkeypatch, {"relevant": [_item("a", "ml", 5), _item("b", "ml", 4)]})
    rescreen = {
        "relevant": [_item("a", "ml", 4), _item("b??", "ml", 4, title="garbled")],
        "screenedBatches": [0],
        "batchSetId": "set-1",
    }
    results = _run(
        tmp_path, monkeypatch, rescreen, merge=True, batches=[[_record("a"), _record("b")]]
    )
    assert _scored_ids(results) == {"a", "b"}
    assert "unmatched or malformed rows, none removed" in capsys.readouterr().out


def test_merge_removes_nothing_when_a_row_was_malformed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A kept row that fails validation is dropped as malformed before matching; its id would look
    # dropped by the re-screen, so the run removes nothing.
    _run(tmp_path, monkeypatch, {"relevant": [_item("a", "ml", 5), _item("b", "ml", 4)]})
    rescreen = {
        "relevant": [_item("a", "ml", 4), _item("b", "ml", "high")],
        "screenedBatches": [0],
        "batchSetId": "set-1",
    }
    results = _run(
        tmp_path, monkeypatch, rescreen, merge=True, batches=[[_record("a"), _record("b")]]
    )
    assert _scored_ids(results) == {"a", "b"}


def test_merge_removes_nothing_when_the_batches_were_rechunked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The result screened batch 0 = [a, b]; a later chunk moved b out and c in. A kept row now sits
    # outside the listed batch, so the indices no longer name what was read: remove nothing.
    _run(tmp_path, monkeypatch, {"relevant": [_item("b", "ml", 5), _item("c", "ml", 4)]})
    rescreen = {"relevant": [_item("b", "ml", 4)], "screenedBatches": [0], "batchSetId": "set-1"}
    results = _run(
        tmp_path, monkeypatch, rescreen, merge=True, batches=[[_record("c")], [_record("b")]]
    )
    assert _scored_ids(results) == {"b", "c"}
    assert "re-chunked since the screen" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("screened_set", "current"),
    # The last case: batches from before the id existed; two missing ids are no match.
    [({"batchSetId": "set-0"}, "set-1"), ({}, "set-1"), ({"batchSetId": ""}, "")],
)
def test_merge_removes_nothing_when_the_result_is_not_from_this_batch_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    screened_set: dict,
    current: str,
) -> None:
    # #344: batch 0 of an older set was screened and kept nothing. After a re-chunk, batch 0 holds
    # a stored offer that screen never read; no kept row can reveal it, only the set id does.
    _run(tmp_path, monkeypatch, {"relevant": [_item("a", "ml", 5)]})
    stale = {"relevant": [], "screenedBatches": [0], **screened_set}
    results = _run(
        tmp_path, monkeypatch, stale, merge=True, batches=[[_record("a")]], batch_set_id=current
    )
    assert _scored_ids(results) == {"a"}
    assert "none removed" in capsys.readouterr().out
