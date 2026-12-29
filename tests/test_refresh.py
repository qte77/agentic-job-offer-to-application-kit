"""Value-add tests for the shortlist liveness sweep (#214).

Cover the pure decision core (``is_delisted`` / ``classify``), ``refresh_lane``'s three write modes
with an injected probe (no network), and the ``--lane`` validation. The key guard: an inconclusive
probe (``None``) never expires a live entry.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from ajoa_kit import refresh

if TYPE_CHECKING:
    from pathlib import Path


def _no_board(_ad_id: str) -> bool | None:
    return None


def test_is_delisted_only_when_absent_from_latest_pull() -> None:
    assert refresh.is_delisted({"last_seen": "2026-06-20"}, "2026-06-30") is True  # delisted
    assert refresh.is_delisted({"last_seen": "2026-06-30"}, "2026-06-30") is False  # seen this pull
    assert refresh.is_delisted(None, "2026-06-30") is False  # absent from corpus -> probe decides


def test_classify_stale_rules() -> None:
    assert refresh.classify(corpus_delisted=True, status=None) is True  # corpus says gone
    assert refresh.classify(corpus_delisted=False, status=404) is True  # definitive dead URL
    assert refresh.classify(corpus_delisted=False, status=410) is True  # explicitly gone
    assert refresh.classify(corpus_delisted=False, status=200) is False  # live
    assert refresh.classify(corpus_delisted=False, status=None) is False  # inconclusive kept
    assert refresh.classify(corpus_delisted=True, status=200) is True  # corpus wins over a live URL


def test_classify_keeps_entries_a_non_2xx_cannot_prove_dead() -> None:
    """Only 404/410 prove death; a redirect, a bot-block, or a server fault must not expire.

    Board URLs commonly 301 to the canonical posting (Stripe/Databricks ``gh_jid`` links), and
    WeWorkRemotely answers an unattended probe with 403 — treating either as dead buried 56 live
    offers in the 2026-07-28 sweep.
    """
    assert refresh.classify(corpus_delisted=False, status=301) is False  # moved, not gone
    assert refresh.classify(corpus_delisted=False, status=302) is False  # moved, not gone
    assert refresh.classify(corpus_delisted=False, status=403) is False  # bot-block, not gone
    assert refresh.classify(corpus_delisted=False, status=429) is False  # throttled, not gone
    assert refresh.classify(corpus_delisted=False, status=503) is False  # server fault, not gone


def _bucket(tmp_path: Path, items: list[dict]) -> Path:
    d = tmp_path / "ml"
    d.mkdir(parents=True)
    (d / "shortlist.json").write_text(json.dumps(items))
    return d


def test_refresh_lane_flags_stale_keeps_rows(tmp_path: Path) -> None:
    _bucket(
        tmp_path,
        [
            {"id": "a", "url": "https://x/a", "score": 5, "confidence": 0.9},  # 200 -> live
            {"id": "b", "url": "https://x/b", "score": 4},  # 404 -> stale
            {"id": "c", "url": "https://x/c", "score": 3},  # corpus-delisted -> stale (not probed)
            {"id": "d", "url": "https://x/d", "score": 2},  # unreachable (None) -> stays live
        ],
    )
    corpus = {"c": {"id": "c", "last_seen": "2026-06-20"}}

    def probe(url: str) -> int | None:
        return {"https://x/a": 200, "https://x/b": 404}.get(url)  # c/d -> None

    rep = refresh.refresh_lane(
        "ml",
        tmp_path,
        corpus,
        "2026-06-30",
        probe,
        _no_board,
        "2026-06-30",
        delete=False,
        dry_run=False,
    )
    assert rep == {
        "lane": "ml",
        "live": 2,
        "stale": 2,
        "closed": 1,  # b: 404
        "still_open": [],
        "missing": False,
    }
    written = json.loads((tmp_path / "ml" / "shortlist.json").read_text())
    by_id = {it["id"]: it for it in written}
    assert by_id["a"]["stale"] is False  # 200 -> live
    assert by_id["d"]["stale"] is False  # inconclusive -> live
    assert by_id["b"]["stale"] is True
    assert by_id["c"]["stale"] is True
    assert all(it["last_checked"] == "2026-06-30" for it in written)
    assert [it["id"] for it in written] == ["a", "d", "b", "c"]  # live (by score) above stale
    assert by_id["a"]["confidence"] == 0.9  # extra="allow" fields survive the model round-trip


def test_refresh_lane_delete_drops_stale(tmp_path: Path) -> None:
    _bucket(tmp_path, [{"id": "a", "url": "https://x/a"}, {"id": "b", "url": "https://x/b"}])

    def probe(url: str) -> int | None:
        return {"https://x/a": 200, "https://x/b": 410}.get(url)

    refresh.refresh_lane(
        "ml", tmp_path, {}, "2026-06-30", probe, _no_board, "2026-06-30", delete=True, dry_run=False
    )
    written = json.loads((tmp_path / "ml" / "shortlist.json").read_text())
    assert [it["id"] for it in written] == ["a"]  # the 410 row is removed, not flagged


def test_refresh_lane_dry_run_leaves_files_untouched(tmp_path: Path) -> None:
    d = _bucket(tmp_path, [{"id": "b", "url": "https://x/b"}])
    before = (d / "shortlist.json").read_text()

    def probe(_url: str) -> int | None:
        return 404

    rep = refresh.refresh_lane(
        "ml", tmp_path, {}, "2026-06-30", probe, _no_board, "2026-06-30", delete=False, dry_run=True
    )
    assert rep["stale"] == 1
    assert (d / "shortlist.json").read_text() == before  # reported, not written


def test_refresh_lane_fails_loud_on_wrong_typed_row(tmp_path: Path) -> None:
    # #271 model pipeline: refresh validates on-disk rows, so a corrupt (wrong-typed score) row
    # surfaces loudly instead of silently rendering through.
    _bucket(tmp_path, [{"id": "x", "url": "https://x/x", "score": "high"}])

    def probe(_url: str) -> int | None:
        return 200

    with pytest.raises(ValidationError):
        refresh.refresh_lane(
            "ml",
            tmp_path,
            {},
            "2026-06-30",
            probe,
            _no_board,
            "2026-06-30",
            delete=False,
            dry_run=False,
        )


def test_targets_validates_lane_and_globs_existing_buckets(tmp_path: Path) -> None:
    # No lanes.json -> load_lanes falls back to DEFAULT_LANES, whose keys include "ml".
    assert refresh._targets("ml", tmp_path, tmp_path) == ["ml"]
    with pytest.raises(SystemExit):
        refresh._targets("bogus", tmp_path, tmp_path)
    for lane in ("ml", "cloud"):
        (tmp_path / lane).mkdir()
        (tmp_path / lane / "shortlist.json").write_text("[]")
    assert refresh._targets(None, tmp_path, tmp_path) == ["cloud", "ml"]  # sorted bucket dirs


def test_refresh_records_whether_the_source_confirms_each_stale_entry(tmp_path: Path) -> None:
    # #562: "missed the latest pull" is not "closed". The source is asked for delisted entries too.
    _bucket(
        tmp_path,
        [
            {"id": "listed-live", "url": "https://x/1"},
            {"id": "listed-delisted", "url": "https://x/2"},
            {"id": "absent-live", "url": "https://x/3"},
            {"id": "absent-delisted", "url": "https://x/4"},
            {"id": "url-gone-delisted", "url": "https://x/5"},
            {"id": "unknown-delisted", "url": "https://x/6"},
            {"id": "unknown-live", "url": "https://x/7"},
            {"id": "absent-cut-id", "url": "https://x/8"},
        ],
    )
    corpus = {
        i: {"id": i, "last_seen": "2026-06-20"}
        for i in ("listed-delisted", "absent-delisted", "url-gone-delisted", "unknown-delisted")
    }
    corpus["absent-live"] = {"id": "absent-live", "last_seen": "2026-06-30"}
    probed: list[str] = []

    def probe(url: str) -> int | None:
        probed.append(url[-1])
        return 410 if url == "https://x/5" else 200

    def closed_on_board(ad_id: str) -> bool | None:
        return {"listed": False, "absent": True}.get(ad_id.split("-")[0])

    rep = refresh.refresh_lane(
        "ml",
        tmp_path,
        corpus,
        "2026-06-30",
        probe,
        closed_on_board,
        "2026-06-30",
        delete=False,
        dry_run=False,
    )
    rows = json.loads((tmp_path / "ml" / "shortlist.json").read_text())
    assert {r["id"]: (r["stale"], r["closed_at_source"]) for r in rows} == {
        "listed-live": (False, False),
        "listed-delisted": (True, False),  # stays stale, but the source still lists it
        "absent-live": (True, True),  # closed since the latest pull
        "absent-delisted": (True, True),
        "url-gone-delisted": (True, True),
        "unknown-delisted": (True, None),
        "unknown-live": (False, None),  # inconclusive never expires an entry
        "absent-cut-id": (False, None),  # an id ingest never saw may be mangled: no proof
    }
    # A board answer settles the ad; only ads without a usable one are fetched.
    assert probed == ["5", "6", "7", "8"]
    assert rep["closed"] == 3
    assert rep["still_open"] == ["listed-delisted"]
    line = refresh._report_line("ml", rep, "flagged")
    assert "3 closed at source, 1 still open there, 1 not confirmed" in line
    assert "listed-delisted" in line
