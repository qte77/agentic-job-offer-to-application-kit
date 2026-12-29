"""Probe candidate company slugs across ATS platforms; report which return live jobs.

Discovery helper for ``config/seed.json`` — instead of guessing one ATS per company, try
each candidate slug against Greenhouse / Ashby / Lever / Recruitee and print every hit
with its open-role count. Copy the winners into ``config/seed.json``.

Candidates are read from ``config/seed-candidates.json``. Run via polyfetch's env::

    uv run --directory "$POLYFETCH_DIR" python "$KIT_ROOT/src/ajoa_kit/slug_probe.py"
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

from ajoa_kit.polite import polite_fetch
from ajoa_kit.settings import AppSettings

PROBE_TIMEOUT = 8.0


def _bounces_to_listing(url: str, location: str) -> bool:
    """True if a redirect from ``url`` lands on its board listing (#488).

    Some ATS boards answer a closed posting with a 302 to the board root, e.g. Greenhouse's
    ``/<board>?error=true``, instead of a 404. That is the posting's parent path (or an explicit
    ``error=true`` bounce). A redirect to the same or another posting path (http to https,
    trailing slash, canonical id) is not. Neither is a redirect to another host or to a non-http(s)
    target (#499): only the posting's own host can serve its listing, so both checks need it.
    """
    source, target = urlsplit(url), urlsplit(urljoin(url, location))
    if target.scheme not in ("http", "https") or target.hostname != source.hostname:
        return False
    if "true" in parse_qs(target.query).get("error", []):
        return True
    src_path, dst_path = source.path.rstrip("/"), target.path.rstrip("/")
    return dst_path != src_path and src_path.startswith(dst_path + "/")


def _leaves_ad(url: str, location: str) -> bool:
    """True if a feed ad's redirect leads away from the ad, e.g. to ``/jobs/<Category>/all`` (#562).

    The ad's last path segment names it, so a target that still holds that segment (language
    prefix, canonical slug, ``?next=`` of a login page) is the same ad. Same host only (#499).
    """
    source, target = urlsplit(url), urlsplit(urljoin(url, location))
    if target.scheme not in ("http", "https") or target.hostname != source.hostname:
        return False
    own = unquote(source.path).rstrip("/").rsplit("/", 1)[-1].lower()
    return bool(own) and own not in unquote(f"{target.path}?{target.query}").lower()


def fetch_status(url: str, *, feed_ad: bool = False) -> int | None:
    """GET ``url`` and return its HTTP status, or ``None`` when it can't be determined.

    A read-only liveness probe (no auth, no body) shared by the shortlist refresh (#214) and the
    source freshness re-probe (#217). ``None`` means inconclusive (non-http(s), network error,
    5xx or timeout) — treated as *not dead*, so a flaky network never expires a live entry.
    polyfetch raises some terminal 4xx (404/410 ``GoneError``, 401/403 ``AuthRequired``) as typed
    errors carrying ``.status``; that status is the answer, so it is returned, not swallowed.
    A redirect to the board listing counts as 404; with ``feed_ad`` (``url`` is one ad from an RSS
    feed) so does any redirect away from the ad.
    """
    if not url.lower().startswith(("http://", "https://")):  # sec: no file:/javascript:/… schemes
        return None
    try:
        # polyfetch follows redirects by default; the rules below need the 3xx and its Location.
        resp = polite_fetch(url, timeout=PROBE_TIMEOUT, follow_redirects=False)
    except Exception as exc:  # unreachable, blocked or robots-disallowed is inconclusive
        status = getattr(exc, "status", None)
        return status if isinstance(status, int) and 400 <= status < 500 else None
    if resp.redirect_to and (
        _bounces_to_listing(url, resp.redirect_to)
        or (feed_ad and _leaves_ad(url, resp.redirect_to))
    ):
        return 404  # a closed posting that redirects to a listing is gone (#488, #562)
    return resp.status


def _count(url: str, key: str | None) -> int | None:
    """GET ``url``; return the item count, or None if it is not a live board."""
    try:
        r = polite_fetch(url, headers={"Accept": "application/json"}, timeout=PROBE_TIMEOUT)
    except Exception:  # a dead/blocked board is just "not a hit"
        return None
    if r.status != 200:
        return None
    try:
        data = json.loads(r.body)
    except json.JSONDecodeError:
        return None
    if key is None:  # Lever returns a bare array
        return len(data) if isinstance(data, list) else None
    return len(data.get(key, [])) if isinstance(data, dict) else None


PROBES = {
    "greenhouse": lambda s: _count(f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs", "jobs"),
    "ashby": lambda s: _count(f"https://api.ashbyhq.com/posting-api/job-board/{s}", "jobs"),
    "lever": lambda s: _count(f"https://api.lever.co/v0/postings/{s}?mode=json", None),
    "recruitee": lambda s: _count(f"https://{s}.recruitee.com/api/offers/", "offers"),
}


def load_candidates() -> list[str]:
    """Load candidate slugs from ``config/seed-candidates.json``; fail loud if missing."""
    path = AppSettings().config_dir / "seed-candidates.json"
    if not path.is_file():
        raise FileNotFoundError(
            f"missing {path} — create it (key: candidates; see README)",
        )
    return json.loads(path.read_text()).get("candidates", [])


def main() -> None:
    """Probe every configured candidate slug and print live boards with role counts."""
    candidates = load_candidates()
    hits = 0
    for s in candidates:
        found = [(ats, n) for ats, fn in PROBES.items() if (n := fn(s)) is not None and n > 0]
        if found:
            hits += 1
            print(f"{s:16} -> " + ", ".join(f"{a}:{n}" for a, n in found))
        else:
            print(f"{s:16} -> (none)")
    print(f"\n{hits}/{len(candidates)} candidates have a live board")


if __name__ == "__main__":
    main()
