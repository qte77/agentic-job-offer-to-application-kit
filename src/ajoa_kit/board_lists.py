"""Ask an employer's public job board whether it still lists an ad (#562).

Greenhouse and Ashby publish every open ad of a board in one list, the same one ``ingest`` reads. An
ad missing from it is closed. One call answers for every ad on the board, so a refresh does not have
to fetch each ad page, and Ashby's page answers 200 even for a closed ad.
"""

from __future__ import annotations

from functools import cache

from pydantic import BaseModel

from ajoa_kit.sources import ASHBY_JOBS, GREENHOUSE_JOBS, get_json

BOARD_URLS = {"greenhouse": GREENHOUSE_JOBS, "ashby": ASHBY_JOBS}


class _Job(BaseModel):
    id: int | str


class _Board(BaseModel):
    jobs: list[_Job]


@cache
def open_ids(ats: str, slug: str) -> frozenset[str] | None:
    """The ids of every open ad on a board, or ``None`` when the list proves nothing.

    An unreadable, malformed or empty list is not proof: a board that moved answers 404 and an
    outage can look empty, and neither may close all of its ads.
    """
    try:
        data, _backend = get_json(BOARD_URLS[ats].format(slug=slug))
        jobs = _Board.model_validate(data).jobs
    except Exception:  # unreachable, robots-disallowed, not JSON or not a job list
        return None
    return frozenset(str(j.id) for j in jobs) or None


def closed_on_board(ad_id: str) -> bool | None:
    """True if the ad's board no longer lists it, False if it does, ``None`` if unknown.

    Only ``greenhouse:<slug>:<id>`` and ``ashby:<slug>:<id>`` have such a list.
    """
    ats, _, rest = ad_id.partition(":")
    slug, _, job_id = rest.partition(":")
    if ats not in BOARD_URLS or not job_id:
        return None
    ids = open_ids(ats, slug)
    return None if ids is None else job_id not in ids
