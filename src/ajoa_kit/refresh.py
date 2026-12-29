"""Reconcile a lane's shortlist with current reality — flag (or remove) dead offers (#214).

After a relevance run, ``results/<lane>/shortlist.json`` is a snapshot; offers get filled/closed and
go stale. ``refresh`` re-checks every entry two ways and marks the dead ones:

  - **corpus-delisted** — the #164 ``results/corpus.json`` no longer saw it in the latest pull
    (``last_seen`` frozen below the newest pull date), and
  - **the ad's own source** (#562) — a Greenhouse or Ashby board no longer lists it
    (:mod:`ajoa_kit.board_lists`; only for ids in ``corpus.json``); without such an answer, a direct
    read-only GET of the ad returns a definitively-gone status (404/410) or redirects to a listing.

``closed_at_source`` records the second answer on every entry, because a delisted entry only missed
the latest pull: ``true`` = closed, ``false`` = still listed there, ``null`` = no proof.

Dead entries are flagged ``stale`` by default (kept as an audit trail; the dashboard hides them) or
dropped with ``--delete``. An inconclusive probe (network error / timeout) never flags an entry,
so a flaky network can't expire a live shortlist. Run::

    ajoa-kit refresh [--lane <name>] [--delete] [--dry-run]

The decision core (:func:`is_delisted`, :func:`classify`, :func:`mark`) takes both checks and
``today`` as arguments, so it is deterministic and importable without the network — polyfetch is
reached lazily via :func:`ajoa_kit.slug_probe.fetch_status` only when :func:`main` runs.
"""

from __future__ import annotations

import json
from datetime import date
from typing import TYPE_CHECKING

from ajoa_kit.board_lists import closed_on_board
from ajoa_kit.ingest import load_lanes
from ajoa_kit.persist_scored import load_shortlist, write_lane
from ajoa_kit.settings import AppSettings
from ajoa_kit.slug_probe import fetch_status

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

    from ajoa_kit.models import ScoredItem


def is_delisted(corpus_rec: dict | None, latest_pull: str) -> bool:
    """True if the corpus has this entry but it missed the latest pull (``last_seen`` frozen).

    Absent from the corpus entirely (``corpus_rec is None`` — e.g. a source we stopped tracking)
    yields False here: the URL re-probe, not the corpus, decides those.
    """
    return corpus_rec is not None and corpus_rec.get("last_seen") != latest_pull


GONE_STATUSES = frozenset({404, 410})
"""Statuses that prove a posting is gone. Nothing else does — see :func:`classify`."""


def classify(corpus_delisted: bool, status: int | None) -> bool:
    """Return True if an entry is stale: corpus-delisted, or a re-probe that proves it is gone.

    Only :data:`GONE_STATUSES` prove death. ``status is None`` (inconclusive — non-http(s), network
    error, timeout) and every other status are *not* stale, so nothing short of proof expires a live
    entry: boards routinely 3xx to the canonical posting, answer an unattended probe with 403, or
    fault with a 5xx, while postings that simply vanish are already caught as corpus-delisted.
    """
    return corpus_delisted or status in GONE_STATUSES


def closed_at_source(
    ad: ScoredItem,
    in_corpus: bool,
    probe: Callable[[str], int | None],
    on_board: Callable[[str], bool | None],
) -> bool | None:
    """Ask the ad's own source: True = closed, False = still listed, ``None`` = no proof (#562).

    The ad page is only probed when the board list can't answer. An id that ingest never saw may be
    mangled, so its absence from the board proves nothing.
    """
    closed = on_board(ad.id)
    if closed is False or (closed and in_corpus):
        return closed
    return True if classify(corpus_delisted=False, status=probe(ad.url)) else None


def mark(
    items: list[ScoredItem],
    corpus_by_id: dict[str, dict],
    latest_pull: str,
    probe: Callable[[str], int | None],
    on_board: Callable[[str], bool | None],
    today: str,
) -> tuple[list[ScoredItem], int]:
    """Annotate each entry with ``stale``, ``last_checked`` and ``closed_at_source``.

    Returns (items, stale count). A delisted entry stays stale even if its source still lists it.
    """
    n_stale = 0
    for it in items:
        delisted = is_delisted(corpus_by_id.get(it.id), latest_pull)
        it.closed_at_source = closed_at_source(it, it.id in corpus_by_id, probe, on_board)
        stale = delisted or it.closed_at_source is True
        it.stale = stale
        it.last_checked = today
        if stale:
            n_stale += 1
    return items, n_stale


def refresh_lane(
    lane: str,
    results_dir: Path,
    corpus_by_id: dict[str, dict],
    latest_pull: str,
    probe: Callable[[str], int | None],
    on_board: Callable[[str], bool | None],
    today: str,
    *,
    delete: bool,
    dry_run: bool,
) -> dict:
    """Mark (or, with ``delete``, drop) one lane's stale shortlist entries; return a report."""
    path = results_dir / lane / "shortlist.json"
    if not path.is_file():
        return {"lane": lane, "live": 0, "stale": 0, "closed": 0, "still_open": [], "missing": True}
    items = load_shortlist(path)
    items, n_stale = mark(items, corpus_by_id, latest_pull, probe, on_board, today)
    out = [it for it in items if not it.stale] if delete else items
    if not dry_run:
        write_lane(lane, out, results_dir)
    return {
        "lane": lane,
        "live": len(items) - n_stale,
        "stale": n_stale,
        "closed": sum(it.closed_at_source is True for it in items),
        "still_open": [it.id for it in items if it.stale and it.closed_at_source is False],
        "missing": False,
    }


def _lane_dirs(results_dir: Path) -> Iterable[str]:
    """Yield the lane names that actually have a ``shortlist.json`` under ``results_dir``."""
    return sorted(p.parent.name for p in results_dir.glob("*/shortlist.json"))


def _targets(lane: str | None, results_dir: Path, config_dir: Path) -> list[str]:
    """Resolve which lanes to sweep: a validated single ``--lane``, else every existing bucket."""
    if lane is None:
        return list(_lane_dirs(results_dir))
    valid = {ln.key for ln in load_lanes(config_dir)}
    if lane not in valid:
        raise SystemExit(f"unknown lane: {lane} (known: {', '.join(sorted(valid))})")
    return [lane]


def _load_corpus(results: Path) -> list[dict]:
    """Load results/corpus.json, or [] when absent."""
    path = results / "corpus.json"
    return json.loads(path.read_text()) if path.is_file() else []


def _report_line(ln: str, rep: dict, verb: str) -> str:
    """Render one lane's refresh report line."""
    if rep["missing"]:
        return f"{ln}: no shortlist.json"
    still_open = rep["still_open"]
    unknown = rep["stale"] - rep["closed"] - len(still_open)
    head = (
        f"{ln}: {rep['live']} live, {verb} {rep['stale']} stale "
        f"({rep['closed']} closed at source, {len(still_open)} still open there, "
        f"{unknown} not confirmed)"
    )
    return "\n".join([head, *(f"  still open at source: {ad_id}" for ad_id in still_open)])


def main(
    lane: str | None = None,
    *,
    delete: bool = False,
    dry_run: bool = False,
    today: str | None = None,
) -> None:
    """Refresh per-lane shortlists against the corpus + each ad's own source (CLI entry, #214)."""
    settings = AppSettings()
    results = settings.results_dir
    today = today or date.today().isoformat()
    corpus = _load_corpus(results)
    corpus_by_id = {r["id"]: r for r in corpus}
    latest_pull = max((r.get("last_seen", "") for r in corpus), default=today)

    verb = "would flag" if dry_run else ("deleted" if delete else "flagged")
    for ln in _targets(lane, results, settings.config_dir):
        rep = refresh_lane(
            ln,
            results,
            corpus_by_id,
            latest_pull,
            fetch_status,
            closed_on_board,
            today,
            delete=delete,
            dry_run=dry_run,
        )
        print(_report_line(ln, rep, verb))


if __name__ == "__main__":
    main()
