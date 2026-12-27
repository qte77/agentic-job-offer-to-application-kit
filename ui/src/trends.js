// Keyword-trends chart (vendored Chart.js — no CDN) (#249 slice E).
// State this module OWNS: the Chart.js instance and the rendered-once flag; the trend payload
// ({records, gran}) and range window are passed in by the orchestrator. `Chart` stays a bare global from the vendored
// UMD <script defer> — set on window before DOMContentLoaded, so no import is needed.
//
// Trends load at runtime from the deployment's own `data` branch (mirrors qte77/analyze-stock-kpi) —
// the data is never bundled into ui/. Auto-derive the base from the GitHub Pages origin so every
// fork self-hosts its own data; `?base=` overrides (local dev / custom domain), else the qte77 default.

import { cssVar } from "./dom-utils.js";

function defaultDataBase() {
  const m = location.hostname.match(/^([^.]+)\.github\.io$/);
  const repo = location.pathname.split("/").filter(Boolean)[0];
  return m && repo
    ? `https://raw.githubusercontent.com/${m[1]}/${repo}/data`
    : "https://raw.githubusercontent.com/qte77/agentic-job-offer-to-application-kit/data";
}
const DATA_BASE_URL = (
  new URLSearchParams(location.search).get("base") ?? defaultDataBase()
).replace(/\/$/, "");

// Where the charts start. In 2026-W26 the first big ingest stamped every ad that was already open as
// new, so the buckets up to there show how the collection grew, not the market. The `data` branch
// keeps them.
export const FIRST_BUCKET = { week: "2026-W27", day: "2026-06-29", month: "2026-07" };

// Trend granularities (#187/#188): each maps to its published NDJSON (same list as the Makefile
// TRENDS_PUBLISH allowlist), the per-record label key, a label→Date parser so the time-window
// filter works uniformly across all three, and the first bucket worth drawing. Weekly is the default
// (and the synthetic-fallback shape).
// `isoWeekToDate` is a hoisted function declaration below, so it's already bound here.
export const GRANULARITIES = {
  week: { file: "trends.ndjson", key: "week", toDate: isoWeekToDate, from: FIRST_BUCKET.week },
  day: { file: "trends-daily.ndjson", key: "date", toDate: (d) => new Date(`${d}T00:00:00Z`), from: FIRST_BUCKET.day },
  month: { file: "trends-monthly.ndjson", key: "month", toDate: (m) => new Date(`${m}-01T00:00:00Z`), from: FIRST_BUCKET.month },
};

/** @type {any} Chart.js instance (rebuilt on theme flip to re-read tokens). */
let lineChart = null;
let trendsRendered = false; // charts in a hidden tab panel size to 0 → render on first reveal

// The orchestrator reads this before first reveal / re-render decisions…
export function trendsPainted() {
  return trendsRendered;
}

// …and calls this on themechange (Chart.js caches CSS-variable colors at construction time).
export function invalidateTrends() {
  trendsRendered = false;
}

// Categorical zero-blue palette from the data arc + accent (re-read each render so a theme flip
// repaints the chart).
const chartPalette = () => [
  cssVar("--data-positive"),
  cssVar("--data-alt"),
  cssVar("--data-caution"),
  cssVar("--primary"),
  cssVar("--data-negative"),
];

// The union of keywords across buckets, ordered by latest-bucket share (desc).
function keywordsByLatest(records) {
  const latest = records.length ? records[records.length - 1].counts : {};
  return [...new Set(records.flatMap((r) => Object.keys(r.counts)))].sort(
    (a, b) => (latest[b] || 0) - (latest[a] || 0) || a.localeCompare(b),
  );
}

// Turn keyword counts into the percentage of that bucket's new ads that mention the keyword. The
// hiring series holds every new ad exactly once, so its sum is the total. That includes the ads whose
// place or field is unknown. A bucket without a total is left out: a raw count is not a share.
export function toShares(trends, hiring) {
  const key = trends.gran.key;
  const totals = new Map(
    hiring.records.map((r) => [r[key], Object.values(r.counts).reduce((a, b) => a + b, 0)]),
  );
  const records = trends.records
    .filter((r) => totals.get(r[key]) > 0)
    .map((r) => ({
      [key]: r[key],
      counts: Object.fromEntries(
        Object.entries(r.counts).map(([k, n]) => [
          k,
          Math.round((1000 * n) / totals.get(r[key])) / 10,
        ]),
      ),
    }));
  return { records, gran: trends.gran };
}

// Fetch one trends source (NDJSON of {<label>,counts}). Returns the parsed records, or null on any miss
// (absent / non-200 / bad line / network error) so the caller can try the next source. Exported so the
// hiring charts (hiring.js) reuse the identical NDJSON parse — including the same-origin-only path for
// the LOCAL per-company series (which must never fall back cross-origin).
export async function fetchTrends(url) {
  try {
    const res = await fetch(url);
    if (!res.ok) return null;
    const records = (await res.text())
      .split("\n")
      .filter((line) => line.trim())
      .map((line) => JSON.parse(line));
    return records.length ? records : null;
  } catch {
    return null;
  }
}

// Load the real aggregate trends, preferring a SAME-ORIGIN copy bundled into the Pages deploy by
// gh-pages.yaml. That avoids the cross-origin request to raw.githubusercontent that some networks /
// extensions block (a CORS failure that otherwise drops the dashboard silently to synthetic data).
// Falls back to the `data` branch over raw.githubusercontent (freshest; the local-dev / fork path),
// then to null so the caller uses the synthetic set. An explicit `?base=` is honored first.
// Load one publishable NDJSON series by filename, preferring the SAME-ORIGIN deploy copy, then the
// `data` branch over raw.githubusercontent (honoring an explicit `?base=`), then null. Shared by the
// keyword loader below and hiring.js's publishable geo-by-field loader — one place owns the fallback
// order so `?base=` behaves identically for both.
export async function loadSeries(file) {
  const sameOrigin = `public/data/${file}`;
  const dataBranch = `${DATA_BASE_URL}/public-data/${file}`;
  const order = new URLSearchParams(location.search).has("base")
    ? [dataBranch, sameOrigin]
    : [sameOrigin, dataBranch];
  for (const url of order) {
    const records = await fetchTrends(url);
    if (records) return records;
  }
  return null;
}

// `{records, gran}`: the gran travels with the records, so the two cannot drift apart.
export async function loadRealTrends(gran = "week") {
  const g = GRANULARITIES[gran] ?? GRANULARITIES.week;
  const records = await loadSeries(g.file);
  return records ? { records, gran: g } : null;
}

// Resolves the canvas and re-reads the theme tokens each call (so a theme flip repaints). Destroys the
// old chart only once it's safe to rebuild (the canvas / Chart.js may not be ready).
function renderLine(records, gran) {
  const canvas = document.getElementById("trends-line");
  if (!canvas || typeof Chart === "undefined") return;
  const pal = chartPalette();
  const grid = cssVar("--border");
  const tick = cssVar("--text-muted");
  const percent = (v) => `${v}%`;

  if (lineChart) lineChart.destroy();
  lineChart = new Chart(canvas, {
    type: "line",
    data: {
      labels: records.map((r) => r[gran.key]),
      datasets: keywordsByLatest(records).map((k, i) => ({
        label: k,
        data: records.map((r) => r.counts[k] || 0),
        borderColor: pal[i % pal.length],
        backgroundColor: pal[i % pal.length],
        tension: 0.3,
        pointRadius: 2,
        borderWidth: 2,
      })),
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      scales: {
        x: { grid: { color: grid }, ticks: { color: tick } },
        y: { beginAtZero: true, grid: { color: grid }, ticks: { color: tick, callback: percent } },
      },
      plugins: {
        legend: { labels: { color: cssVar("--text") } },
        tooltip: {
          callbacks: { label: (c) => `${c.dataset.label}: ${percent(c.parsed.y)}` },
        },
      },
    },
  });
}

// Monday (UTC) of an ISO week "YYYY-Www" — Jan 4 is always in ISO week 1. Lets the (sparse) series
// be windowed by calendar time rather than record count. Exported so hiring.js windows its weekly
// series with the identical calendar math.
export function isoWeekToDate(week) {
  const [y, w] = week.split("-W").map(Number);
  const jan4 = new Date(Date.UTC(y, 0, 4));
  const mondayW1 = new Date(jan4);
  mondayW1.setUTCDate(jan4.getUTCDate() - ((jan4.getUTCDay() + 6) % 7));
  const d = new Date(mondayW1);
  d.setUTCDate(mondayW1.getUTCDate() + (w - 1) * 7);
  return d;
}

// The buckets to draw: sorted, from the first one worth drawing, trimmed to the trailing calendar
// window. The NDJSON is upsert-appended so it may not be in order; every label format ("YYYY-Www" /
// "YYYY-MM-DD" / "YYYY-MM", zero-padded) sorts and compares chronologically as a string. `range` is
// the time frame as a trailing ISO-week count (the dropdown labels: 3mo=13, 1y=52, …), applied to
// every granularity by converting each label to a Date, so "3mo" trims weekly, daily and monthly to
// the same ~91-day span. "all" keeps everything. Exported so hiring.js draws the same buckets.
export function windowRecords({ records, gran }, range) {
  const sorted = records
    .filter((r) => r[gran.key] >= gran.from)
    .sort((a, b) => a[gran.key].localeCompare(b[gran.key]));
  if (range === "all" || sorted.length === 0) return sorted;
  const toMs = (r) => gran.toDate(r[gran.key]).getTime();
  const cutoff = toMs(sorted[sorted.length - 1]) - (Number(range) - 1) * 7 * 86400000;
  return sorted.filter((r) => toMs(r) >= cutoff);
}

export function renderTrends(payload, range) {
  if (!payload) return;
  renderLine(windowRecords(payload, range), payload.gran);
  trendsRendered = true;
}
