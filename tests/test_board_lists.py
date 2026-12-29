"""Is an ad still on its employer's public job board? (#562)

Only a readable, non-empty board list may answer. Every failure shape must stay "unknown", because
a wrong "closed" retires an application that is still open.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from ajoa_kit import board_lists

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    board_lists.open_ids.cache_clear()
    yield
    board_lists.open_ids.cache_clear()


def _serve(monkeypatch: pytest.MonkeyPatch, answer: Callable[[str], Any]) -> list[str]:
    calls: list[str] = []

    def get_json(url: str) -> tuple[Any, str]:
        calls.append(url)
        return answer(url), "httpx"

    monkeypatch.setattr(board_lists, "get_json", get_json)
    return calls


@pytest.mark.parametrize(
    ("listed", "open_ad", "closed_ad", "host"),
    [
        (
            123,
            "greenhouse:acme:123",
            "greenhouse:acme:456",
            "greenhouse.io",
        ),  # Greenhouse ids are numbers
        ("a1-b2", "ashby:Acme:a1-b2", "ashby:Acme:c3-d4", "ashbyhq.com"),
    ],
)
def test_a_listed_ad_is_open_and_an_absent_one_closed(
    monkeypatch: pytest.MonkeyPatch, listed: object, open_ad: str, closed_ad: str, host: str
) -> None:
    calls = _serve(monkeypatch, lambda _u: {"jobs": [{"id": listed, "title": "x"}]})
    assert board_lists.closed_on_board(open_ad) is False
    assert board_lists.closed_on_board(closed_ad) is True
    assert len(calls) == 1  # one list call per board, not one per ad
    assert host in calls[0]


@pytest.mark.parametrize(
    "answer",
    [
        {"jobs": []},  # an outage can look like an empty board: leave it to the ad's own page
        {"error": "nope"},
        {"jobs": [{"title": "no id"}]},
        [],
    ],
)
def test_an_unusable_list_is_unknown(monkeypatch: pytest.MonkeyPatch, answer: object) -> None:
    _serve(monkeypatch, lambda _u: answer)
    assert board_lists.closed_on_board("ashby:acme:a1") is None


def test_a_board_that_cannot_be_read_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_url: str) -> object:
        raise OSError("404: board moved or network down")

    _serve(monkeypatch, fail)
    assert board_lists.closed_on_board("greenhouse:acme:1") is None


@pytest.mark.parametrize("ad_id", ["lever:acme:1", "swissdevjobs:https://x/jobs/1", "ashby:a", ""])
def test_other_sources_are_unknown_without_a_request(
    monkeypatch: pytest.MonkeyPatch, ad_id: str
) -> None:
    calls = _serve(monkeypatch, lambda _u: {"jobs": [{"id": 1}]})
    assert board_lists.closed_on_board(ad_id) is None
    assert calls == []
