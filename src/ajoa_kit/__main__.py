"""CLI entry point for ajoa-kit: dispatches subcommands to L1 library functions.

Usage::

    ajoa-kit ingest
    ajoa-kit chunk [--batch-size N] [--new]
    ajoa-kit collect-relevance <sessions.txt> --out <relevant.json>
    ajoa-kit persist <workflow-result.json> [--merge] | --from-runs
    ajoa-kit persist-offer <workflow-result.json> | --offer <id> [--slug SLUG]
    ajoa-kit drift-check
    ajoa-kit evidence-diff <old-library.json> [new-library.json]
    ajoa-kit refresh [--lane NAME] [--delete] [--dry-run]
    ajoa-kit verify-sources [--dry-run]
    ajoa-kit ats-check <cv.md>
    ajoa-kit render-pdf <cv.md> [--out OUT.pdf]
    ajoa-kit lanes [--json]
    ajoa-kit style [--json]
    ajoa-kit prefill-fields [--ats greenhouse --slug S --job-id ID]
    ajoa-kit probe
    ajoa-kit trend-snapshot
    ajoa-kit discover
    ajoa-kit status <slug> [--stage S] [--date D] [--notes N]

Each subcommand delegates to the corresponding L1 module's ``main()`` via its ``func``
default, without reimplementing any logic. ``polyfetch_scrape`` is imported lazily inside
the L1 functions, so this module stays importable offline.
"""

from __future__ import annotations

import argparse
from pathlib import Path


def _ingest(args: argparse.Namespace) -> None:
    """Run the ingest step (optionally folding into the incremental corpus)."""
    from ajoa_kit.ingest import main as run

    run(merge=args.merge)


def _chunk(args: argparse.Namespace) -> None:
    """Run the chunk step with the chosen batch size."""
    from ajoa_kit.chunk import DEFAULT_BATCH
    from ajoa_kit.chunk import main as run

    run(
        batch=args.batch_size if args.batch_size is not None else DEFAULT_BATCH,
        new=args.new,
        decision_gate=args.decision_gate,
    )


def _collect_relevance(args: argparse.Namespace) -> None:
    """Combine headless relevance slices from their workflow journals (#342)."""
    from ajoa_kit.workflow_runs import main as run

    raise SystemExit(run(Path(args.sessions), out=Path(args.out)))


def _persist(args: argparse.Namespace) -> None:
    """Persist a relevance workflow result into scored artifacts."""
    from ajoa_kit.persist_scored import main as run
    from ajoa_kit.workflow_runs import persist_runs

    if args.from_runs:
        raise SystemExit(persist_runs())
    run(src=Path(args.file), merge=args.merge)


def _persist_offer(args: argparse.Namespace) -> None:
    """Persist a tailor workflow result into a per-offer pack."""
    from ajoa_kit.persist_offer import main as run
    from ajoa_kit.workflow_runs import find_offer_run

    if args.offer is not None:
        src, record = find_offer_run(args.offer)
        print(f"reading tailor run started {record.started}: {src}")
    else:
        src = Path(args.file)
    run(src=src, slug=args.slug)


def _drift_check(args: argparse.Namespace) -> None:
    """Report offer packs whose rendered files differ from their result.json (#366)."""
    from ajoa_kit.drift import main as run

    raise SystemExit(run())


def _evidence_diff(args: argparse.Namespace) -> None:
    """Show which top-level evidence-library fields changed between two builds (#414)."""
    from ajoa_kit.evidence_diff import main as run

    run(old=Path(args.old), new=Path(args.new) if args.new else None)


def _status(args: argparse.Namespace) -> None:
    """Set or read a local offer's application-outcome status (#273)."""
    from ajoa_kit.status import main as run

    run(offer=args.offer, stage=args.stage, date=args.date, notes=args.notes)


def _ats_check(args: argparse.Namespace) -> None:
    """Check a CV markdown file for ATS parse-safety."""
    from ajoa_kit.ats_check import main as run

    run(src=Path(args.file))


def _render_pdf(args: argparse.Namespace) -> None:
    """Render a tailored .md (cv/cover-letter) to an ATS-safe PDF (needs the [pdf] extra)."""
    from ajoa_kit.render_pdf import main as run

    run(src=Path(args.file), out=Path(args.out) if args.out else None)


def _style(args: argparse.Namespace) -> None:
    """Preview the resolved writing-style directives."""
    from ajoa_kit.settings import AppSettings
    from ajoa_kit.style import main as run

    run(config_dir=AppSettings().config_dir, as_json=args.json)


def _lanes(args: argparse.Namespace) -> None:
    """Emit the position lanes (config/lanes.json) as the workflow `lanes` arg."""
    import json

    from ajoa_kit.ingest import load_lanes
    from ajoa_kit.settings import AppSettings

    lanes = load_lanes(AppSettings().config_dir)
    if args.json:
        payload = [lane.model_dump(by_alias=True) for lane in lanes]
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    for lane in lanes:
        print(f"{lane.key}\t{lane.label}")


def _location(args: argparse.Namespace) -> None:
    """Emit the candidate location policy (config/location.json) as the workflow `location` arg."""
    import json

    from ajoa_kit.ingest import load_location
    from ajoa_kit.settings import AppSettings

    policy = load_location(AppSettings().config_dir)
    if args.json:
        print(json.dumps(policy.model_dump(by_alias=True), indent=2, ensure_ascii=False))
        return
    if not policy.is_active:
        print("no location policy — the relevance screen will not filter on location")
        print("create config/location.json (untracked; see README) to enable it")
        return
    print(f"based_in\t{policy.based_in}")
    print(f"authorized_in\t{', '.join(policy.authorized_in)}")
    print(f"remote_ok\t{policy.remote_ok}")
    print(f"relocate_to\t{', '.join(policy.relocate_to) or '-'}")


def _tenure(args: argparse.Namespace) -> None:
    """Emit the candidate tenure policy (config/tenure.json) as the workflow `tenure` arg."""
    import json

    from ajoa_kit.ingest import load_tenure
    from ajoa_kit.settings import AppSettings

    policy = load_tenure(AppSettings().config_dir)
    if args.json:
        print(json.dumps(policy.model_dump(by_alias=True), indent=2, ensure_ascii=False))
        return
    if not policy.is_active:
        print("no tenure policy — the relevance screen will not flag tenure")
        print("create config/tenure.json (untracked; see README) to enable it")
        return
    print(f"longest_tenure_years\t{policy.longest_tenure_years}")
    print(f"notes\t{policy.notes or '-'}")


def _prefill_fields(args: argparse.Namespace) -> None:
    """Print the application-field checklist for an offer (Greenhouse schema or generic)."""
    from ajoa_kit.prefill import main as run

    run(ats=args.ats, slug=args.slug, job_id=args.job_id)


def _probe(_args: argparse.Namespace) -> None:
    """Run the candidate-slug probe."""
    from ajoa_kit.slug_probe import main as run

    run()


def _trend_snapshot(_args: argparse.Namespace) -> None:
    """Snapshot keyword-only trends from the ingested corpus."""
    from ajoa_kit.trend_snapshot import main as run

    run()


def _companies_snapshot(_args: argparse.Namespace) -> None:
    """Snapshot company-hiring trends (geo-x-field public + local per-company) from the corpus."""
    from ajoa_kit.companies_trend import main as run

    run()


def _discover(_args: argparse.Namespace) -> None:
    """Derive an emerging/hiring company signal from the discovery source (local-only, #292)."""
    from ajoa_kit.discover import main as run

    run()


def _discover_yc(args: argparse.Namespace) -> None:
    """Follow the yc-oss hiring feed to public YC job pages -> results/yc-jobs.json (local)."""
    from ajoa_kit.yc_jobs import main as run

    terms = [t for t in (args.terms or "").split(",") if t.strip()]
    run(terms=terms, limit=args.limit)


def _freelance(_args: argparse.Namespace) -> None:
    """Read the private freelancermap searches into results/freelance/ (local-only)."""
    from ajoa_kit.freelance import main as run

    run()


def _discover_slugs(args: argparse.Namespace) -> None:
    """List first-party ATS slugs from startups.gallery in results/emerging-slugs.json."""
    from ajoa_kit.models import SgFilters
    from ajoa_kit.startups_gallery import main as run

    run(SgFilters(location=args.location, job_title=args.job_title, company_name=args.company_name))


def _pack_plan(args: argparse.Namespace) -> None:
    """Write the missing-pack work list across every lane (arc-011 Slice B)."""
    from ajoa_kit.pack_plan import main as run

    run(
        min_score=args.min_score,
        max_packs=args.max_packs,
        lanes=args.lanes.split(",") if args.lanes else None,
        json_output=args.json,
        dry_run=args.dry_run,
    )


def _decision_prefilter(args: argparse.Namespace) -> None:
    """Shadow-score screened JDs with a decision model and print the go/no-go report."""
    from ajoa_kit.decision_prefilter import main as run

    run(backend=args.backend, sample=args.sample, seed=args.seed)


def _open_offers(args: argparse.Namespace) -> None:
    """Open each selected shortlist offer's URL in a browser tab (tier 1, #417)."""
    from ajoa_kit.open_offers import main as run

    run(
        min_score=args.min_score,
        lanes=args.lanes.split(",") if args.lanes else None,
        dry_run=args.dry_run,
    )


def _refresh(args: argparse.Namespace) -> None:
    """Reconcile per-lane shortlists: flag (or --delete) filled/closed offers (#214)."""
    from ajoa_kit.refresh import main as run

    run(lane=args.lane, delete=args.delete, dry_run=args.dry_run)


def _verify_sources(args: argparse.Namespace) -> None:
    """Re-probe seed feeds/ats and stamp _date_verified on the live ones (#217)."""
    from ajoa_kit.verify_sources import main as run

    run(dry_run=args.dry_run)


def main() -> None:
    """Parse the chosen subcommand and run the matching L1 pipeline step."""
    parser = argparse.ArgumentParser(
        prog="ajoa-kit",
        description="Agentic job-offer-to-application kit pipeline CLI.",
    )
    sub = parser.add_subparsers(dest="cmd", metavar="SUBCOMMAND", required=True)

    ingest_p = sub.add_parser(
        "ingest", help="Fetch JDs into results/jobs-raw.json (needs polyfetch env)."
    )
    ingest_p.add_argument(
        "--merge",
        action="store_true",
        help="Also fold the pull into results/corpus.json (incremental dedup-merge, #164).",
    )
    ingest_p.set_defaults(func=_ingest)

    chunk_p = sub.add_parser("chunk", help="Split jobs-raw.json into results/batches/.")
    chunk_p.add_argument(
        "--batch-size", type=int, default=None, metavar="N", help="Records per batch (default: 40)."
    )
    chunk_p.add_argument(
        "--new",
        action="store_true",
        help="Batch only the latest-pull delta from results/corpus.json (#226 re-screen).",
    )
    chunk_p.add_argument(
        "--decision-gate",
        action="store_true",
        help="Skip JDs the Jev decision model scores below 0.25 (needs TYPESAFE_API_KEY).",
    )
    chunk_p.set_defaults(func=_chunk)

    collect_p = sub.add_parser(
        "collect-relevance",
        help="Combine headless relevance slices from their workflow journals (#342).",
    )
    collect_p.add_argument("sessions", metavar="SESSIONS", help="File of slice session ids.")
    collect_p.add_argument("--out", required=True, help="Combined result for `persist --merge`.")
    collect_p.set_defaults(func=_collect_relevance)

    persist_p = sub.add_parser(
        "persist", help="Write scored artifacts from a workflow-result JSON."
    )
    screen = persist_p.add_mutually_exclusive_group(required=True)
    screen.add_argument("file", metavar="FILE", nargs="?", help="Path to workflow-result.json.")
    screen.add_argument(
        "--from-runs",
        action="store_true",
        help="Read the recorded screens of the current batch set; always merges (#342).",
    )
    persist_p.add_argument(
        "--merge",
        action="store_true",
        help="Union into existing shortlists / jobs-scored by id instead of overwriting (#226).",
    )
    persist_p.set_defaults(func=_persist)

    offer_p = sub.add_parser(
        "persist-offer", help="Write a per-offer application pack from a workflow-result JSON."
    )
    source = offer_p.add_mutually_exclusive_group(required=True)
    source.add_argument("file", metavar="FILE", nargs="?", help="Path to workflow-result.json.")
    source.add_argument(
        "--offer", metavar="ID", help="Read the newest tailor run of this offer id instead (#342)."
    )
    offer_p.add_argument("--slug", default=None, help="Offer slug (default: pack slug/id).")
    offer_p.set_defaults(func=_persist_offer)

    drift_p = sub.add_parser(
        "drift-check",
        help="Report offer packs whose rendered files no longer match result.json (#366).",
    )
    drift_p.set_defaults(func=_drift_check)

    ediff_p = sub.add_parser(
        "evidence-diff",
        help="List evidence-library fields a rebuild added/removed/changed (#414).",
    )
    ediff_p.add_argument("old", metavar="OLD", help="The earlier evidence-library.json.")
    ediff_p.add_argument(
        "new", metavar="NEW", nargs="?", default=None, help="Default: the live library."
    )
    ediff_p.set_defaults(func=_evidence_diff)

    status_p = sub.add_parser(
        "status", help="Set/read a local application-outcome status per offer (#273)."
    )
    status_p.add_argument("offer", help="Offer slug (the results/offers/<slug>/ dir).")
    status_p.add_argument(
        "--stage", default=None, help="applied | responded | interview | offer | rejected."
    )
    status_p.add_argument("--date", default=None, help="Application/update date (YYYY-MM-DD).")
    status_p.add_argument("--notes", default=None, help="Free-text note.")
    status_p.set_defaults(func=_status)

    pack_plan_p = sub.add_parser(
        "pack-plan",
        help="Write the missing-pack work list across every lane (arc-011 Slice B, ADR-0005).",
    )
    pack_plan_p.add_argument(
        "--min-score", type=int, default=None, help="Override the policy's min_score."
    )
    pack_plan_p.add_argument(
        "--max-packs",
        type=int,
        default=None,
        help="Override the policy's max_packs (0 = unlimited).",
    )
    pack_plan_p.add_argument(
        "--lanes", default=None, help="Comma-separated lane keys (default: policy lanes / all)."
    )
    pack_plan_p.add_argument(
        "--json", action="store_true", help="Print the work list as JSON instead of a summary line."
    )
    pack_plan_p.add_argument(
        "--dry-run", action="store_true", help="Report without writing results/pack-plan.json."
    )
    pack_plan_p.set_defaults(func=_pack_plan)

    decision_p = sub.add_parser(
        "decision-prefilter",
        help="Shadow-test a decision-model pre-filter (Jev / Clef) on the last screen.",
    )
    decision_p.add_argument("--backend", choices=("jev", "clef"), default="jev")
    decision_p.add_argument(
        "--sample", type=int, default=500, help="JDs to score, half kept, half dropped."
    )
    decision_p.add_argument(
        "--seed", type=int, default=0, help="Sample seed (same seed, same JDs)."
    )
    decision_p.set_defaults(func=_decision_prefilter)

    open_offers_p = sub.add_parser(
        "open-offers",
        help="Open each selected shortlist offer's URL in a browser tab (tier 1, #417).",
    )
    open_offers_p.add_argument(
        "--min-score", type=int, default=None, help="Override the policy's min_score."
    )
    open_offers_p.add_argument(
        "--lanes", default=None, help="Comma-separated lane keys (default: policy lanes / all)."
    )
    open_offers_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be opened (title/company/url) without opening a browser.",
    )
    open_offers_p.set_defaults(func=_open_offers)

    refresh_p = sub.add_parser(
        "refresh",
        help="Flag (or --delete) shortlist offers that are filled/closed (#214).",
    )
    refresh_p.add_argument("--lane", default=None, help="Only this lane (default: all buckets).")
    refresh_p.add_argument(
        "--delete", action="store_true", help="Remove stale rows instead of flagging them."
    )
    refresh_p.add_argument(
        "--dry-run", action="store_true", help="Report what would change without writing."
    )
    refresh_p.set_defaults(func=_refresh)

    verify_p = sub.add_parser(
        "verify-sources",
        help="Re-probe seed feeds/ats, stamp _date_verified on the live ones (#217).",
    )
    verify_p.add_argument(
        "--dry-run", action="store_true", help="Report what would change without writing."
    )
    verify_p.set_defaults(func=_verify_sources)

    ats_p = sub.add_parser(
        "ats-check", help="Check a CV markdown file for ATS parse-safety (non-zero if unsafe)."
    )
    ats_p.add_argument("file", metavar="FILE", help="Path to a CV markdown file.")
    ats_p.set_defaults(func=_ats_check)

    rp = sub.add_parser(
        "render-pdf", help="Render a tailored .md to an ATS-safe PDF. Needs the [pdf] extra."
    )
    rp.add_argument("file", metavar="FILE", help="Path to a tailored markdown file.")
    rp.add_argument("--out", default="", help="Output PDF path (default: <file>.pdf).")
    rp.set_defaults(func=_render_pdf)

    style_p = sub.add_parser("style", help="Preview the resolved writing-style directives (#16).")
    style_p.add_argument(
        "--json", action="store_true", help="Emit the workflow `style` arg object."
    )
    style_p.set_defaults(func=_style)

    lanes_p = sub.add_parser(
        "lanes", help="Emit position lanes (config/lanes.json) as the workflow lanes arg (#195)."
    )
    lanes_p.add_argument(
        "--json",
        action="store_true",
        help="Emit the JSON `args.lanes` payload (else a key->label list).",
    )
    lanes_p.set_defaults(func=_lanes)

    location_p = sub.add_parser(
        "location",
        help="Emit the candidate location policy (config/location.json) as the workflow arg.",
    )
    location_p.add_argument(
        "--json",
        action="store_true",
        help="Emit the JSON `args.location` payload (else a readable summary).",
    )
    location_p.set_defaults(func=_location)

    tenure_p = sub.add_parser(
        "tenure",
        help="Emit the candidate tenure policy (config/tenure.json) as the workflow arg.",
    )
    tenure_p.add_argument(
        "--json",
        action="store_true",
        help="Emit the JSON `args.tenure` payload (else a readable summary).",
    )
    tenure_p.set_defaults(func=_tenure)

    prefill_p = sub.add_parser(
        "prefill-fields",
        help="Print an offer's application-field checklist (Greenhouse or generic).",
    )
    prefill_p.add_argument(
        "--ats", default="", help="ATS name; 'greenhouse' fetches the live schema."
    )
    prefill_p.add_argument("--slug", default="", help="Greenhouse board slug.")
    prefill_p.add_argument("--job-id", default="", help="Greenhouse job id.")
    prefill_p.set_defaults(func=_prefill_fields)

    sub.add_parser(
        "probe",
        help=(
            "Probe candidate slugs across ATS platforms. "
            "Requires polyfetch env (run via scripts/ingest.sh or set POLYFETCH_DIR)."
        ),
    ).set_defaults(func=_probe)

    sub.add_parser(
        "trend-snapshot",
        help="Snapshot keyword-only trends into public-data/trends{,-daily,-monthly}.ndjson.",
    ).set_defaults(func=_trend_snapshot)

    sub.add_parser(
        "companies-snapshot",
        help=(
            "Snapshot company-hiring trends: geo-by-field into "
            "public-data/hiring-{weekly,daily,monthly}.ndjson + local per-company into "
            "results/hiring-companies.ndjson."
        ),
    ).set_defaults(func=_companies_snapshot)

    sub.add_parser(
        "discover",
        help=(
            "Derive an emerging/who's-hiring company signal from the config 'discovery' source "
            "into results/emerging-companies.json (local business data, never published). "
            "Requires polyfetch env (set POLYFETCH_DIR)."
        ),
    ).set_defaults(func=_discover)

    dyc = sub.add_parser(
        "discover-yc",
        help=(
            "Follow the yc-oss hiring feed to public YC job pages into results/yc-jobs.json "
            "(local business data, never published). Requires polyfetch env."
        ),
    )
    dyc.add_argument(
        "--terms",
        default="",
        metavar="CSV",
        help="Comma-separated relevance keywords to screen hiring companies (default: keep all).",
    )
    dyc.add_argument(
        "--limit",
        type=int,
        default=0,
        metavar="N",
        help="Cap the number of companies followed (default: 0 = no cap).",
    )
    dyc.set_defaults(func=_discover_yc)

    sub.add_parser(
        "freelance",
        help=(
            "Read the freelancermap searches in config/freelance.json into results/freelance/ "
            "(local, never published; off without that file). Requires polyfetch env."
        ),
    ).set_defaults(func=_freelance)

    dsg = sub.add_parser(
        "discover-slugs",
        help=(
            "Render a filtered startups.gallery jobs page and list its first-party ATS slugs in "
            "results/emerging-slugs.json (local, for human review; not compared with your seed). "
            "Requires polyfetch env."
        ),
    )
    dsg.add_argument(
        "--location", default="", metavar="LOC", help="Location filter (e.g. 'san francisco')."
    )
    dsg.add_argument(
        "--job-title", default="", metavar="TITLE", help="Job-title filter (e.g. 'designer')."
    )
    dsg.add_argument("--company-name", default="", metavar="NAME", help="Company-name filter.")
    dsg.set_defaults(func=_discover_slugs)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
