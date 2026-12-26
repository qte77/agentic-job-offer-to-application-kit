"""Private freelance reader: freelancermap search pages -> ``results/freelance/`` (local-only).

An owner-approved, bounded exception to the CAUTION tier (ADR-0002): off unless the git-ignored
``config/freelance.json`` lists searches, one page per search, plain HTTP only, robots.txt obeyed.
It is a separate command on purpose. The normal ingest never reads these files, so freelance ads
cannot reach the corpus or the published trends.

``results/freelance/`` mirrors the layout of ``results/``, so ``chunk`` works on it when
``AJOA_RESULTS_DIR`` points there. The parse logic is offline-testable; only :func:`_fetch` needs
the network layer.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from ajoa_kit.atomic import write_text_atomic
from ajoa_kit.corpus import merge_corpus
from ajoa_kit.ingest import dedupe, load_keywords
from ajoa_kit.models import FreelanceConfig, FreelancermapProject, WeekCounts
from ajoa_kit.normalize import build_patterns, html_to_text, record
from ajoa_kit.polite import polite_fetch
from ajoa_kit.settings import AppSettings
from ajoa_kit.trend_snapshot import bucket_by_week

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any

    from ajoa_kit.models import FreelanceSearch

# site -> (list URL, project URL prefix)
_SITES = {
    "de": ("https://www.freelancermap.de/projekte", "https://www.freelancermap.de/projekt/"),
    "com": ("https://www.freelancermap.com/projects", "https://www.freelancermap.com/project/"),
}
# The search page embeds its results, full descriptions included, as JSON in this script tag.
_STATE = re.compile(r'data-component-name="ProjectSearch"[^>]*>(.*?)</script>', re.DOTALL)


# polyfetch sends a browser User-Agent by default; this reader says it is a script (ADR-0002).
_HEADERS = {"User-Agent": "python-httpx"}


def load_config(config_dir: Path) -> FreelanceConfig:
    """Return the searches from ``config_dir/freelance.json``; an absent file is inert."""
    path = config_dir / "freelance.json"
    if not path.is_file():
        return FreelanceConfig()
    return FreelanceConfig.model_validate_json(path.read_text())


def search_url(search: FreelanceSearch) -> str:
    """URL of the first (newest) results page for ``search``."""
    return f"{_SITES[search.site][0]}?{urlencode({'query': search.query})}"


def _to_record(p: FreelancermapProject, site: str) -> dict[str, Any]:
    country = p.country.name_en if p.country else ""
    percent = p.contract.remote_in_percent if p.contract else None
    return record(
        id=f"freelancermap:{p.id}",
        source="freelancermap",
        ats="freelancermap",
        company=p.company or "",
        department=(p.contract.type if p.contract else None) or "",
        fetched_backend="httpx",
        title=p.title.strip(),
        location=", ".join(x for x in (p.city, country) if x),
        remote=None if percent is None else percent == 100,
        url=_SITES[site][1] + p.slug,
        posted_at=p.created or "",
        description=html_to_text(p.description or ""),
    )


def parse_projects(html: str, search: FreelanceSearch) -> list[dict[str, Any]]:
    """Read the projects embedded in a search page into normalized records.

    Raises:
        ValueError: If the page does not have the expected layout. A redesign must not look like
            a search without results.
    """
    m = _STATE.search(html)
    if m is None:
        raise ValueError("no project data in the page: layout changed?")
    try:
        rows = json.loads(m.group(1))["initialState"]["result"]["projects"]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"unexpected project data in the page: layout changed? ({exc})") from exc
    return [_to_record(FreelancermapProject.model_validate(r), search.site) for r in rows]


def _fetch(search: FreelanceSearch) -> str:
    """GET one results page: plain HTTP, one attempt, no redirect followed (ADR-0002)."""
    from polyfetch_scrape import RetryPolicy  # pyright: ignore[reportMissingImports]

    r = polite_fetch(
        search_url(search),
        tier="httpx",
        headers=_HEADERS,
        retry=RetryPolicy(max_attempts=1),
        follow_redirects=False,  # a redirect target would skip the robots.txt check
    )
    if r.status != 200:
        raise OSError(f"HTTP {r.status}")
    return r.body.decode("utf-8", "replace")


def _collect(config: FreelanceConfig) -> tuple[list[dict[str, Any]], int]:
    """Run every search (warn-and-continue); return the deduped records and the failure count."""
    jobs: list[dict[str, Any]] = []
    failed = 0
    for s in config.freelancermap:
        try:
            jobs += parse_projects(_fetch(s), s)
        except Exception as e:  # warn-and-continue: one bad search must not lose the others
            failed += 1
            print(f"  FAIL {s.site}/{s.query}: {type(e).__name__}: {e}")
    return dedupe(jobs), failed


def _render_trend(corpus: list[dict[str, Any]], config: FreelanceConfig, config_dir: Path) -> str:
    """Weekly counts of the kit keywords plus the search words, by posting date, as NDJSON."""
    interest, title_roles = load_keywords(config_dir)
    weeks, _ = bucket_by_week(corpus, build_patterns(interest, title_roles)[0])
    # One pass per search word: in a shared pattern "azure architect" would swallow "azure".
    for word in {s.query.lower() for s in config.freelancermap}:
        hits, _ = bucket_by_week(corpus, build_patterns([word], title_roles)[0])
        for week, counts in hits.items():
            weeks.setdefault(week, {}).update(counts)
    return "".join(
        WeekCounts(week=w, counts=c).model_dump_json() + "\n" for w, c in sorted(weeks.items())
    )


def main(today: str | None = None) -> None:
    """Read the configured searches into ``results/freelance/`` (jobs-raw, corpus, trends).

    A project missing from today's first page has usually only moved down, so the corpus keeps it.

    Args:
        today: ISO date stamp for the corpus; defaults to the current date.
    """
    settings = AppSettings()
    config = load_config(settings.config_dir)
    if not config.freelancermap:
        print("freelance: no searches in config/freelance.json - nothing to do")
        return
    jobs, failed = _collect(config)
    if not jobs:
        raise SystemExit("freelance: no projects read; existing files left unchanged")
    out = settings.results_dir / "freelance"
    out.mkdir(parents=True, exist_ok=True)
    corpus_path = out / "corpus.json"
    prior = json.loads(corpus_path.read_text()) if corpus_path.is_file() else []
    corpus = merge_corpus(prior, jobs, today or date.today().isoformat())
    write_text_atomic(out / "jobs-raw.json", json.dumps(jobs, indent=2, ensure_ascii=False))
    write_text_atomic(corpus_path, json.dumps(corpus, indent=2, ensure_ascii=False))
    write_text_atomic(out / "trends.ndjson", _render_trend(corpus, config, settings.config_dir))
    print(
        f"freelance: {len(jobs)} projects ({len(corpus) - len(prior)} new) from "
        f"{len(config.freelancermap) - failed}/{len(config.freelancermap)} searches -> {out}"
    )
