"""Aggregate the local corpus into a company-hiring snapshot for the dashboard (#284).

Thin glue for ``make preview`` only: writes a throwaway ``public/data/companies.json`` (who's hiring
by geo x field, per-company active-role counts) into the temp serve dir. LOCAL-ONLY — company + geo
are business data the ``data``-branch boundary guard forbids, so gh-pages bundles none: the
dashboard's Companies tab stays hidden on the published site and shows the real snapshot locally.

Mirrors ``scripts/build_ui_shortlist.py`` (the aggregate-for-preview pattern); all logic lives in
the tested :mod:`ajoa_kit.companies` module, so this script stays untested glue.
"""

import glob
import json
import pathlib
import sys

from ajoa_kit.companies import aggregate_companies
from ajoa_kit.settings import AppSettings


def lane_by_id(results_glob: str | None = None) -> dict[str, str]:
    """Map JD id -> scored ``best_lane`` from the non-stale shortlist rows (refines the field).

    ``results_glob`` defaults to the shortlists under the ``AppSettings`` results dir.
    """
    if results_glob is None:
        results_glob = str(AppSettings().results_dir / "*" / "shortlist.json")
    out: dict[str, str] = {}
    for path in sorted(glob.glob(results_glob)):
        for item in json.loads(pathlib.Path(path).read_text()):
            if item.get("stale"):
                continue
            jid, lane = item.get("id"), item.get("best_lane")
            if jid and lane:
                out[jid] = lane
    return out


def main(out_path: str, corpus_path: str | None = None) -> None:
    corpus_file = pathlib.Path(corpus_path or AppSettings().results_dir / "corpus.json")
    corpus = json.loads(corpus_file.read_text()) if corpus_file.exists() else []
    rows = aggregate_companies(corpus, lane_by_id=lane_by_id()) if corpus else []
    if rows:
        # Newest last_seen = the snapshot's "as of" date (#3). ISO YYYY-MM-DD sorts lexically, so a
        # plain string max is the date max — no parsing needed. {snapshot, rows} is consumed only by
        # ui/src/companies.js (the tab is never published), so the array->object change stays local.
        snapshot = max((r["last_seen"] for r in corpus if r.get("last_seen")), default="")
        payload = {"snapshot": snapshot, "rows": [r.model_dump() for r in rows]}
        pathlib.Path(out_path).write_text(json.dumps(payload))
        msg = f"preview: bundled {len(rows)} company rows (as of {snapshot or 'n/a'}) -> {out_path}"
    else:
        # Still write a file — an empty `[]` (no business data, so safe even on the published
        # site) rather than nothing, so `fetch("public/data/companies.json")` never 404s
        # (`loadRealCompanies` already handles a rows-less payload; arc-011 Slice D).
        pathlib.Path(out_path).write_text("[]")
        msg = f"preview: no corpus ({corpus_file}) -> bundled empty companies.json"
    sys.stdout.write(msg + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
