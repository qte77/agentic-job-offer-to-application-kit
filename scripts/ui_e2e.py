"""Comprehensive dashboard e2e for the dashboard (ui/) — LOCAL preview build + REMOTE gh-pages.

A heavier companion to scripts/ui_check.py (the fast single-viewport smoke). For each target it:
  * loads the page and captures console / page errors,
  * captures the PAGE's own network layer (context-level `response` listeners) and fails on any
    unexpected 404 — a sourcemap 404 is DevTools-only (Chromium fetches `.map` files only when
    DevTools is open) so a headless run never sees one regardless; remote's `shortlist.json` 404 is
    whitelisted (falls back to synthetic `demo.json` by design, #52 PII gate) — arc-011 Slice D,
  * drives every interactive element — tabs, the theme cycle (auto/light/dark), the trends
    time-frame and granularity dropdowns, the Companies-tab sortable headers, and an offer-row
    expand,
  * verifies THEMES by asserting light vs dark actually change the rendered background,
  * iterates VIEWPORTS (desktop / tablet / mobile) + a real mobile DEVICE descriptor, asserting the
    layout renders with no horizontal body overflow.

LOCAL serves a throwaway ui/ copy seeded with a real-shaped shortlist.json (so loadRealShortlist's
actual fetch path is exercised, not the demo.json fallback), a synthetic companies.json
({snapshot, rows}), and trends NDJSON so all three tabs are live; it is the HARD gate. REMOTE hits
the published gh-pages site (Companies tab hidden by design) and is BEST-EFFORT — a blocked network
/ unreachable host never fails the run (CI has no browser and this is a local dev tool).

Run through the sibling polyfetch-scrape venv (patchright + Chromium), same as ui_check.py::

    make ui_e2e                    # uv run --directory $POLYFETCH_DIR python scripts/ui_e2e.py
"""

from __future__ import annotations

import functools
import http.server
import json
import re
import shutil
import socketserver
import tempfile
import threading
from pathlib import Path

from patchright.sync_api import sync_playwright

UI_DIR = Path(__file__).resolve().parent.parent / "ui"
REMOTE_URL = "https://qte77.github.io/agentic-job-offer-to-application-kit/"

VIEWPORTS = [("desktop", 1280, 800), ("tablet", 768, 1024), ("mobile", 375, 667)]
DEVICE_NAME = "iPhone 13"

SNAPSHOT = "2026-07-11"
# Pre-sorted in aggregate_companies' default order (city, field, -count, company) so the JS default
# render mirrors production; the Company column reads [Acme, Zeta, Bolt, Nova].
COMPANY_ROWS = [
    {
        "city": "Berlin",
        "region": "DE",
        "field": "backend",
        "company": "Acme",
        "count": 5,
        "momentum": None,
    },
    {
        "city": "Berlin",
        "region": "DE",
        "field": "frontend",
        "company": "Zeta",
        "count": 2,
        "momentum": None,
    },
    {
        "city": "Munich",
        "region": "Bayern",
        "field": "ml",
        "company": "Bolt",
        "count": 9,
        "momentum": "heating",
    },
    {
        "city": "Remote",
        "region": "",
        "field": "backend",
        "company": "Nova",
        "count": 3,
        "momentum": "cooling",
    },
]


def _ndjson(key: str, labels: list[str], keys: list[str]) -> str:
    return "\n".join(
        json.dumps({key: lb, "counts": {k: 5 + i + 2 * j for j, k in enumerate(keys)}})
        for i, lb in enumerate(labels)
    )


# Geo-by-field keys (publishable hiring) and company keys (local hiring), mirroring real shapes.
GEO_KEYS = ["Berlin, DE · backend", "Remote · ml", "Munich, Bayern · frontend", "SF · engineering"]
COMPANY_KEYS = ["Acme", "Bolt", "Zeta", "Nova"]
# Ads the pipeline could not place: part of every total, never drawn as a line.
HIDDEN_KEYS = ["Unknown · unscored", "Berlin, DE · unscored", "Unknown · engineering"]
# The first bucket each granularity may draw (week 26 is the first big ingest, not the market).
FIRST_BUCKET = {"week": "2026-W27", "day": "2026-06-29", "month": "2026-07"}
# What a bucket label looks like in each granularity.
LABEL = {"week": r"\d{4}-W\d{2}", "day": r"\d{4}-\d{2}-\d{2}", "month": r"\d{4}-\d{2}"}

# A minimal real-shaped shortlist.json (bare array — build_ui_shortlist.py's real output shape) so
# LOCAL exercises loadRealShortlist's actual fetch path, not the demo.json fallback (arc-011 Slice
# D) — without this, shortlist.json 404s locally too and only the (also-loaded) synthetic demo
# renders, silently passing the "has shortlist rows" check without testing the real path.
SHORTLIST_ROWS = [
    {
        "id": "ashby:acme-ai:102",
        "title": "Founding Engineer",
        "company": "Acme AI",
        "url": "https://example.com/acme-ai/jobs/102",
        "best_lane": "founding",
        "score": 5,
        "verdict": "shortlist",
        "rationale": "0->1 product surface, ships end-to-end solo.",
        "cv": "# Test CV\n\n## Summary\nSynthetic e2e-seed CV body.",
        "cover_letter": "Dear team,\n\nSynthetic e2e-seed cover letter body.",
    },
]


def seed_local(dst: Path) -> None:
    """Copy ui/ into dst and seed the local-only data so all tabs + all three charts render."""
    shutil.copytree(UI_DIR, dst)
    data = dst / "public" / "data"
    # Each series starts before FIRST_BUCKET, and the hiring series lacks the newest bucket, so the
    # checks see both the cut and a bucket whose total is missing.
    weeks = [f"2026-W{n:02d}" for n in range(24, 38)]
    days = [f"2026-06-{d:02d}" for d in range(24, 31)] + [f"2026-07-{d:02d}" for d in range(1, 9)]
    months = ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09"]
    kw = ["python", "rust"]
    geo = GEO_KEYS + HIDDEN_KEYS
    (data / "shortlist.json").write_text(json.dumps(SHORTLIST_ROWS))
    (data / "companies.json").write_text(json.dumps({"snapshot": SNAPSHOT, "rows": COMPANY_ROWS}))
    (data / "trends.ndjson").write_text(_ndjson("week", weeks, kw))
    (data / "trends-daily.ndjson").write_text(_ndjson("date", days, kw))
    (data / "trends-monthly.ndjson").write_text(_ndjson("month", months, kw))
    (data / "hiring-weekly.ndjson").write_text(_ndjson("week", weeks[:-1], geo))
    (data / "hiring-daily.ndjson").write_text(_ndjson("date", days[:-1], geo))
    (data / "hiring-monthly.ndjson").write_text(_ndjson("month", months[:-1], geo))
    (data / "hiring-companies.ndjson").write_text(_ndjson("week", weeks, COMPANY_KEYS))


def serve(directory: Path) -> socketserver.TCPServer:
    """Start a daemon HTTP server for `directory` on an ephemeral localhost port."""
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    httpd = Server(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def _body_bg(page) -> str:
    return page.evaluate("getComputedStyle(document.body).backgroundColor")


def _overflows(page) -> bool:
    return page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 2")


def _visible(page, sel: str) -> bool:
    """True iff `sel` matches AND is not [hidden]. Tolerates a page lacking the element (e.g. the
    remote site before this deploys) — a missing node skips the check rather than throwing."""
    js = "(s) => { const e = document.querySelector(s); return !!e && !e.hidden; }"
    return page.evaluate(js, sel)


def _companies_col(page) -> list[str]:
    return page.eval_on_selector_all(
        "#companies-body tr td:first-child", "e => e.map(x => x.textContent.trim())"
    )


def _check_theme(page, tag: str, fails: list[str]) -> None:
    """Cycle the theme toggle; a working theme yields >=2 distinct backgrounds (light != dark)."""
    seen: dict[str, str] = {}
    for _ in range(4):
        theme = page.eval_on_selector("html", "el => el.getAttribute('data-theme') || 'auto'")
        seen.setdefault(theme, _body_bg(page))
        page.click("#theme-toggle")
        page.wait_for_timeout(150)
    if len({*seen.values()}) < 2:
        fails.append(f"[{tag}] theme toggle did not change background: {seen}")
    if "light" in seen and "dark" in seen and seen["light"] == seen["dark"]:
        fails.append(f"[{tag}] light and dark share a background: {seen['light']}")


def _chart(page, canvas_id: str) -> dict:
    """What Chart.js actually draws on a canvas: its bucket labels and one value list per line."""
    js = """(id) => {
      const c = Chart.getChart(id);
      return c
        ? { labels: c.data.labels, lines: c.data.datasets.map((d) => [d.label, d.data]) }
        : { labels: [], lines: [] };
    }"""
    return page.evaluate(js, canvas_id, isolated_context=False)


def _check_chart_data(page, gran: str, tag: str, fails: list[str]) -> None:
    """Shares are percentages, no bucket predates the cut, unplaced ads are not drawn."""
    share, hiring = _chart(page, "trends-line"), _chart(page, "hiring-line")
    for name, chart in (("trends", share), ("hiring", hiring)):
        if not chart["labels"] or not chart["lines"]:
            fails.append(f"[{tag}] {name} chart draws nothing ({gran})")
        elif not all(re.fullmatch(LABEL[gran], label) for label in chart["labels"]):
            fails.append(f"[{tag}] {name} chart does not show {gran} labels: {chart['labels'][:3]}")
        elif min(chart["labels"]) < FIRST_BUCKET[gran]:
            fails.append(f"[{tag}] {name} chart starts at {min(chart['labels'])} ({gran})")
    if not all(0 <= v <= 100 for _, values in share["lines"] for v in values):
        fails.append(f"[{tag}] a keyword share is not within 0-100% ({gran})")
    unplaced = [k for k, _ in hiring["lines"] if k.startswith("Unknown") or "unscored" in k]
    if unplaced:
        fails.append(f"[{tag}] hiring chart draws ads without a place or field: {unplaced}")


def _check_local_share(page, fails: list[str]) -> None:
    """The newest seeded week has no total: the line ends one week earlier, on the exact share."""
    chart = _chart(page, "trends-line")
    # Week 36 is seeded at i=12: rust = 5+12+2 ads of the seven hiring keys' sum(5+12+2j).
    expected = round(100 * 19 / sum(17 + 2 * j for j in range(7)), 1)
    last = {k: values[-1] for k, values in chart["lines"]}
    if not chart["labels"] or chart["labels"][-1] != "2026-W36" or last.get("rust") != expected:
        fails.append(f"[local] expected rust {expected}% in 2026-W36, got {chart}")


def _check_quick_change(page, fails: list[str]) -> None:
    """A slow answer to an earlier choice must not replace the chart of the latest one."""
    held: list = []
    page.route("**/*-daily.ndjson", lambda route: held.append(route))
    page.select_option("#trends-gran", "day")
    page.wait_for_timeout(200)
    page.select_option("#trends-gran", "month")
    page.wait_for_timeout(400)
    if len(held) != 2:
        fails.append(f"[local] expected 2 daily requests to hold, got {len(held)}")
    for route in held:
        route.continue_()
    page.wait_for_timeout(400)
    _check_chart_data(page, "month", "local", fails)
    page.unroute("**/*-daily.ndjson")
    page.select_option("#trends-gran", "week")
    page.wait_for_timeout(400)


def _wait_for_labels(page, gran: str) -> None:
    """Wait until both charts show ``gran`` labels, at most 10 s; the check after it reports."""
    for _ in range(100):
        labels = [_chart(page, c)["labels"] for c in ("trends-line", "hiring-line")]
        if all(ls and re.fullmatch(LABEL[gran], ls[0]) for ls in labels):
            return
        page.wait_for_timeout(100)


def _check_trends(page, tag: str, fails: list[str]) -> None:
    """Trends tab + both dropdowns keep the chart sized and its data honest."""
    page.click("#tab-trends")
    page.wait_for_timeout(800)
    for val in ("26", "13", "all"):
        page.select_option("#trends-range", val)
        page.wait_for_timeout(200)
    for val in ("day", "month", "week"):
        page.select_option("#trends-gran", val)
        _wait_for_labels(page, val)
        _check_chart_data(page, val, tag, fails)
    if tag == "local":
        _check_local_share(page, fails)
        _check_quick_change(page, fails)
    if page.query_selector("#trends-line") and (
        page.eval_on_selector("#trends-line", "c => c.width") == 0
    ):
        fails.append(f"[{tag}] trends chart lost size after dropdowns")
    # Publishable geo-by-field hiring chart shares this tab; assert it rendered when revealed.
    if _visible(page, "#hiring-block") and (
        page.eval_on_selector("#hiring-line", "c => c.width") == 0
    ):
        fails.append(f"[{tag}] hiring geo-by-field chart not sized")


def _open_trends(browser, url: str, bodies: dict[str, str | None]):
    """Open the trends tab with the listed series files replaced (None = 404), by URL suffix."""
    page = browser.new_page()

    def answer(route) -> None:
        body = next(b for suffix, b in bodies.items() if route.request.url.endswith(suffix))
        if body is None:
            route.fulfill(status=404)
        else:
            route.fulfill(body=body, headers={"Access-Control-Allow-Origin": "*"})

    for suffix in bodies:
        page.route(f"**{suffix}", answer)
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(1500)
    page.click("#tab-trends")
    page.wait_for_timeout(500)
    return page


def _check_sources(browser, url: str, fails: list[str]) -> None:
    """Counts and totals come from one source; a series too old to draw shows the synthetic set."""
    # The deploy copy lacks the totals. The `data` branch holds both: rust in 10 of 40 new ads.
    counts = json.dumps({"week": "2026-W30", "counts": {"rust": 10}})
    totals = json.dumps({"week": "2026-W30", "counts": {GEO_KEYS[0]: 40}})
    page = _open_trends(
        browser,
        url,
        {
            "/public/data/hiring-weekly.ndjson": None,
            "/data/public-data/trends.ndjson": counts,
            "/data/public-data/hiring-weekly.ndjson": totals,
        },
    )
    chart = _chart(page, "trends-line")
    if chart != {"labels": ["2026-W30"], "lines": [["rust", [25]]]}:
        fails.append(f"[local] a share mixes two data sources: {chart}")
    page.close()

    old = _ndjson("week", ["2026-W25", "2026-W26"], ["rust"])
    files = ("trends.ndjson", "hiring-weekly.ndjson")
    page = _open_trends(
        browser, url, {f"/{d}/{f}": old for d in ("public/data", "public-data") for f in files}
    )
    if not _visible(page, "#trends-synthetic"):
        fails.append("[local] only old buckets: the synthetic-data notice stays hidden")
    _check_chart_data(page, "week", "local, only old buckets", fails)
    page.close()


def _check_companies(page, local: bool, fails: list[str]) -> None:
    """Local: Companies tab visible + date + sortable. Remote: hidden by design."""
    hidden = page.eval_on_selector("#tab-companies", "el => el.hidden")
    if not local:
        if not hidden:
            fails.append("[remote] companies tab visible on the published site (should be hidden)")
        return
    if hidden:
        fails.append("[local] companies tab hidden despite seeded data")
        return
    page.click("#tab-companies")
    page.wait_for_timeout(200)
    if page.eval_on_selector("#companies-snapshot", "el => el.textContent.trim()") != SNAPSHOT:
        fails.append("[local] snapshot date not rendered")
    before = _companies_col(page)
    page.click('#companies-table th[data-sort="count"]')
    page.wait_for_timeout(150)
    asc = _companies_col(page)
    page.click('#companies-table th[data-sort="count"]')
    page.wait_for_timeout(150)
    desc = _companies_col(page)
    if not (before != asc and asc == list(reversed(desc))):
        fails.append(f"[local] sort did not toggle: before={before} asc={asc} desc={desc}")
    aria = page.eval_on_selector(
        '#companies-table th[data-sort="count"]', "el => el.getAttribute('aria-sort')"
    )
    if aria != "descending":
        fails.append(f"[local] aria-sort={aria!r} after 2 clicks, expected descending")
    # Local per-company hiring chart lives in this tab (preview bundle only); assert it rendered.
    if _visible(page, "#hiring-companies-block") and (
        page.eval_on_selector("#hiring-companies-line", "c => c.width") == 0
    ):
        fails.append("[local] per-company hiring chart not sized")


def drive_interactions(page, local: bool, fails: list[str]) -> None:
    """Exercise every interactive element on one desktop page."""
    tag = "local" if local else "remote"
    if page.eval_on_selector_all("tr.offer-row", "e => e.length") == 0:
        fails.append(f"[{tag}] no shortlist rows")
    _check_theme(page, tag, fails)
    _check_trends(page, tag, fails)
    _check_companies(page, local, fails)
    page.click("#tab-shortlist")
    page.wait_for_timeout(150)
    row = page.query_selector("tr.offer-row")
    if row:
        row.click()
        page.wait_for_timeout(150)
        if (
            page.eval_on_selector("tr.offer-row", "el => el.getAttribute('aria-expanded')")
            != "true"
        ):
            fails.append(f"[{tag}] offer row did not expand")


def drive_responsive(context, url: str, tag: str, fails: list[str]) -> None:
    """Each viewport: render + no horizontal overflow + a tab click still works."""
    page = context.new_page()
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(1500)
    for name, w, h in VIEWPORTS:
        page.set_viewport_size({"width": w, "height": h})
        page.wait_for_timeout(300)
        # Chart.js redraws a moment after the resize; only a page that stays too wide is a failure.
        for _ in range(30):
            if not _overflows(page):
                break
            page.wait_for_timeout(100)
        else:
            fails.append(f"[{tag}] horizontal overflow at {name} {w}x{h}")
        if not page.query_selector("header .brand"):
            fails.append(f"[{tag}] header missing at {name}")
        page.click("#tab-trends")
        page.wait_for_timeout(200)
    page.close()


def _is_expected_404(url: str, local: bool) -> bool:
    """Remote ``shortlist.json`` 404s by design (falls back to synthetic ``demo.json``, #52 PII
    gate) — everything else, on either target, is an unexpected PAGE 404 (arc-011 Slice D)."""
    return not local and url.endswith("shortlist.json")


def check_target(p, url: str, local: bool) -> list[str]:
    """Run the full interaction + responsive + device suite against one URL.

    Captures the PAGE's own network layer (``context.on("response")``, attached before each
    context's first ``goto`` so nothing is missed) and fails on any unexpected 404 — a sourcemap
    404 is DevTools-only (Chromium fetches ``.map`` files only when DevTools is open) so a headless
    run never sees one regardless; this only ever catches a real page-caused 404.
    """
    tag = "local" if local else "remote"
    fails: list[str] = []
    console: list[str] = []
    network_404s: list[str] = []

    def on_response(response) -> None:
        if response.status == 404 and not _is_expected_404(response.url, local):
            network_404s.append(f"{response.status} {response.url}")

    browser = p.chromium.launch(headless=True, args=["--no-sandbox"])

    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    ctx.on("response", on_response)
    page = ctx.new_page()
    page.on(
        "console",
        lambda m: console.append(m.text) if m.type in ("error", "warning") else None,
    )
    page.on("pageerror", lambda e: console.append(f"pageerror: {e}"))
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(2000)
    drive_interactions(page, local, fails)
    ctx.close()
    if local:
        _check_sources(browser, url, fails)

    ctx2 = browser.new_context()
    ctx2.on("response", on_response)
    drive_responsive(ctx2, url, tag, fails)
    ctx2.close()

    device = p.devices[DEVICE_NAME]
    dctx = browser.new_context(**device)
    dctx.on("response", on_response)
    dpage = dctx.new_page()
    dpage.goto(url, wait_until="domcontentloaded", timeout=30000)
    dpage.wait_for_timeout(1500)
    if _overflows(dpage):
        fails.append(f"[{tag}] horizontal overflow on {DEVICE_NAME}")
    if dpage.eval_on_selector_all(
        "tr.offer-row", "e => e.length"
    ) == 0 and not dpage.query_selector('[role="tab"]'):
        fails.append(f"[{tag}] nothing rendered on {DEVICE_NAME}")
    dctx.close()
    browser.close()

    console = [
        c for c in console if "status of 404" not in c and "Failed to load resource" not in c
    ]
    fails += [f"[{tag}] console: {c}" for c in console]
    fails += [f"[{tag}] network: {n}" for n in network_404s]
    return fails


def _run_local(p) -> list[str]:
    tmp = Path(tempfile.mkdtemp())
    try:
        seed_local(tmp / "ui")
        httpd = serve(tmp / "ui")
        try:
            port = httpd.server_address[1]
            print(f"== LOCAL  http://127.0.0.1:{port}/ ==")
            return check_target(p, f"http://127.0.0.1:{port}/", local=True)
        finally:
            httpd.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    """LOCAL (hard gate) + REMOTE (best-effort). Non-zero only on a LOCAL failure."""
    with sync_playwright() as p:
        local_fails = _run_local(p)
        print(f"== REMOTE {REMOTE_URL} (best-effort) ==")
        try:
            remote_fails = check_target(p, REMOTE_URL, local=False)
        except Exception as e:
            remote_fails = []
            print(f"  remote skipped (unreachable): {type(e).__name__}: {e}")

    if local_fails:
        print(f"\nui_e2e FAILED — LOCAL ({len(local_fails)}):")
        for f in local_fails:
            print(f"  - {f}")
        return 1
    if remote_fails:
        print(f"\nui_e2e local PASSED; remote flagged {len(remote_fails)} non-fatal issue(s):")
        for f in remote_fails:
            print(f"  - {f}")
    else:
        print(
            "\nui_e2e PASSED (local hard gate + remote; viewports + device; themes + interactions)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
