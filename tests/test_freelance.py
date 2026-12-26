"""Value-add tests for the private freelance reader (:mod:`ajoa_kit.freelance`)."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from ajoa_kit import companies_trend, freelance, polite, trend_snapshot
from ajoa_kit.models import FreelanceConfig, FreelanceSearch

if TYPE_CHECKING:
    from pathlib import Path

SEARCH = FreelanceSearch(site="com", query="microsoft 365")


def _project(**kw: object) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": 7,
        "slug": "azure-architect-7",
        "title": " Azure Architect ",
        "company": "Acme Agency",
        "description": "<p>Build <strong>Azure</strong> &amp; agents</p>",
        "created": "2026-12-25T16:46:16+01:00",
        "city": "London",
        "country": {"nameEn": "United Kingdom"},
        "projectContractType": {"type": "contracting", "remoteInPercent": 100},
        "firstName": "Jane",
        "lastName": "Recruiter",
        "poster": {"firstName": "Jane", "lastName": "Recruiter", "username": "jrec"},
    }
    return {**base, **kw}


def _page(*projects: dict[str, Any]) -> str:
    state = {"initialState": {"result": {"projects": list(projects), "count": len(projects)}}}
    return (
        '<html><script type="application/json" data-component-name="Header">{"a":1}</script>'
        '<script type="application/json" class="x" data-component-name="ProjectSearch" '
        f'data-dom-id="y">{json.dumps(state)}</script></html>'
    )


def _write_config(config_dir: Path, *searches: dict[str, str]) -> None:
    config_dir.mkdir(exist_ok=True)
    (config_dir / "freelance.json").write_text(json.dumps({"freelancermap": list(searches)}))


@pytest.fixture
def dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    config, results = tmp_path / "config", tmp_path / "results"
    monkeypatch.setenv("AJOA_CONFIG_DIR", str(config))
    monkeypatch.setenv("AJOA_RESULTS_DIR", str(results))
    monkeypatch.setenv("AJOA_PUBLIC_DATA_DIR", str(tmp_path / "public"))
    return config, results


def test_project_becomes_a_record_without_the_posters_name() -> None:
    (rec,) = freelance.parse_projects(_page(_project()), SEARCH)
    assert rec["id"] == "freelancermap:7"
    assert rec["title"] == "Azure Architect"
    assert rec["location"] == "London, United Kingdom"
    assert rec["remote"] is True
    assert rec["department"] == "contracting"
    assert rec["url"] == "https://www.freelancermap.com/project/azure-architect-7"
    assert rec["description"] == "Build Azure & agents"
    assert "Jane" not in json.dumps(rec)
    assert "jrec" not in json.dumps(rec)


def test_sparse_project_and_german_site_url() -> None:
    sparse = _project(company=None, city=None, country=None, projectContractType=None)
    (rec,) = freelance.parse_projects(_page(sparse), FreelanceSearch(site="de", query="ki"))
    assert rec["url"] == "https://www.freelancermap.de/projekt/azure-architect-7"
    assert (rec["company"], rec["location"], rec["remote"]) == ("", "", None)


def test_changed_page_layout_fails_loudly_instead_of_reading_as_empty() -> None:
    with pytest.raises(ValueError, match="layout"):
        freelance.parse_projects("<html>new design</html>", SEARCH)


def test_search_url_encodes_the_query() -> None:
    assert freelance.search_url(SEARCH) == (
        "https://www.freelancermap.com/projects?query=microsoft+365"
    )


def test_config_caps_searches_and_rejects_unknown_sites() -> None:
    with pytest.raises(ValidationError):
        FreelanceConfig(freelancermap=[SEARCH] * 21)
    with pytest.raises(ValidationError):
        FreelanceConfig.model_validate({"freelancermap": [{"site": "evil.example", "query": "x"}]})


def test_absent_config_makes_no_request(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(freelance, "_fetch", lambda _s: pytest.fail("must not fetch"))
    freelance.main(today="2026-12-26")
    assert not dirs[1].exists()


def test_run_dedupes_writes_only_private_files_and_keeps_history(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config, results = dirs
    _write_config(config, {"site": "com", "query": "azure"}, {"site": "de", "query": "azure"})
    monkeypatch.setattr(freelance, "_fetch", lambda _s: _page(_project()))
    freelance.main(today="2026-12-26")
    monkeypatch.setattr(freelance, "_fetch", lambda _s: _page(_project(id=8, slug="b-8")))
    freelance.main(today="2026-12-27")

    out = results / "freelance"
    assert [r["id"] for r in json.loads((out / "jobs-raw.json").read_text())] == ["freelancermap:8"]
    corpus = json.loads((out / "corpus.json").read_text())
    assert [r["id"] for r in corpus] == ["freelancermap:7", "freelancermap:8"]
    (week,) = [json.loads(x) for x in (out / "trends.ndjson").read_text().splitlines()]
    assert week["week"] == "2026-W52"
    assert week["counts"]["azure"] == 2
    assert not (results / "jobs-raw.json").exists()
    assert not (tmp_path / "public").exists()


def test_one_failed_search_is_reported_and_total_failure_keeps_old_data(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, results = dirs
    _write_config(config, {"site": "com", "query": "azure"}, {"site": "de", "query": "ki"})

    def flaky(s: FreelanceSearch) -> str:
        if s.site == "de":
            raise OSError("refused")
        return _page(_project())

    monkeypatch.setattr(freelance, "_fetch", flaky)
    freelance.main(today="2026-12-26")
    assert "FAIL de/ki" in capsys.readouterr().out

    raw = results / "freelance" / "jobs-raw.json"
    before = raw.read_text()
    monkeypatch.setattr(freelance, "_fetch", lambda _s: "<html></html>")
    with pytest.raises(SystemExit):
        freelance.main(today="2026-12-27")
    assert raw.read_text() == before


def test_every_request_is_plain_single_try_and_honest(monkeypatch: pytest.MonkeyPatch) -> None:
    # ADR-0002 exception, checked at the fetch library: robots.txt has to obey the same limits.
    seen: list[tuple[str, dict[str, Any]]] = []

    def fetch(url: str, **kwargs: Any) -> SimpleNamespace:  # noqa: ANN401
        seen.append((url, kwargs))
        return SimpleNamespace(status=200 if url.endswith("robots.txt") else 302, body=b"")

    stub = SimpleNamespace(fetch=fetch, RetryPolicy=SimpleNamespace)
    monkeypatch.setitem(sys.modules, "polyfetch_scrape", stub)
    monkeypatch.setattr(polite, "_ROBOTS", {})
    monkeypatch.setattr(polite, "_LAST", {})
    monkeypatch.setattr(polite.time, "sleep", lambda _s: None)
    with pytest.raises(OSError, match="302"):
        freelance._fetch(SEARCH)
    urls = [u for u, _ in seen]
    assert urls == ["https://www.freelancermap.com/robots.txt", freelance.search_url(SEARCH)]
    for _, kwargs in seen:
        assert kwargs["tier"] == "httpx"
        assert kwargs["retry"].max_attempts == 1
        assert kwargs["headers"] == {"User-Agent": "python-httpx"}
    assert seen[1][1]["follow_redirects"] is False


def test_trend_counts_a_keyword_inside_a_longer_search_word(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config, results = dirs
    _write_config(
        config, {"site": "com", "query": "azure architect"}, {"site": "com", "query": "azure"}
    )
    page = _page(_project(title="Azure Architect", description="Plan the move"))
    monkeypatch.setattr(freelance, "_fetch", lambda _s: page)
    freelance.main(today="2026-12-26")
    week = json.loads((results / "freelance" / "trends.ndjson").read_text())
    assert week["counts"]["azure"] == 1
    assert week["counts"]["azure architect"] == 1


def test_publishing_commands_skip_freelance_ads_when_pointed_at_their_folder(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config, results = dirs
    _write_config(config, {"site": "com", "query": "azure"})
    monkeypatch.setattr(freelance, "_fetch", lambda _s: _page(_project()))
    freelance.main(today="2026-12-26")
    monkeypatch.setenv("AJOA_RESULTS_DIR", str(results / "freelance"))
    monkeypatch.setenv("AJOA_PUBLIC_DATA_DIR", str(tmp_path / "public"))
    trend_snapshot.main()
    companies_trend.main()
    assert not list((tmp_path / "public").glob("*.ndjson"))
