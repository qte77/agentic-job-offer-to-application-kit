"""Value-add tests for the Stage-3 offer-pack writer (``persist_offer``).

Cover the sharp edges only: slug path-traversal confinement (the slug originates in
third-party JD data), all-or-nothing writes on an incomplete pack, and results-root
resolution via ``AppSettings`` / ``AJOA_RESULTS_DIR`` — not trivial getters.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ajoa_kit import persist_offer
from ajoa_kit.defaults import DESC_CAP

if TYPE_CHECKING:
    from pathlib import Path

PACK = {
    "match": "Strong overlap on agentic LLM workflows, retrieval, and Python ownership.",
    "cv": "## Summary\nInfrastructure-first AI engineer.\n\n## Experience\n- Built an engine.",
    "cover_letter": "Dear hiring team, I am excited to apply...",
    "gap_report": "Gap: production-at-scale ops and on-call rotations.",
    # Reason: contact fields are placeholders (owner rule); a real address would be removed (#526)
    "prefill_pack": (
        "**Apply via:** [NEEDS HUMAN INPUT]\n\nFirst name: Alexis\nEmail: [email]\n"
        "(Human reviews + submits.)"
    ),
}


def test_safe_slug_confines_traversal_and_separators() -> None:
    out = persist_offer.safe_slug("../../etc/passwd")
    assert "/" not in out
    assert ".." not in out
    assert persist_offer.safe_slug("ashby:acme-ai:101") == "ashby-acme-ai-101"


def test_safe_slug_rejects_empty_after_sanitizing() -> None:
    for bad in ["", "..", "///", "  "]:
        with pytest.raises(ValueError, match="slug"):
            persist_offer.safe_slug(bad)


def test_write_pack_emits_one_md_per_artifact(tmp_path: Path) -> None:
    offer_dir = persist_offer.write_pack(PACK, slug="acme-ai-101", results_dir=tmp_path)
    assert offer_dir == tmp_path / "offers" / "acme-ai-101"
    names = sorted(p.name for p in offer_dir.glob("*.md"))
    assert names == ["cover-letter.md", "cv.md", "gap-report.md", "match.md", "prefill-pack.md"]
    assert "Dear hiring team" in (offer_dir / "cover-letter.md").read_text()
    assert (offer_dir / "match.md").read_text().startswith('---\ntitle: "Match assessment"\n')


def test_write_pack_emits_coverage_report_only_with_must_haves(tmp_path: Path) -> None:
    pack = {
        **PACK,
        "must_haves": [{"requirement": "Python", "covered": True, "evidence": "Acme"}],
    }
    offer_dir = persist_offer.write_pack(pack, slug="acme-ai-101", results_dir=tmp_path)
    names = sorted(p.name for p in offer_dir.glob("*.md"))
    assert "coverage-report.md" in names
    assert len(names) == 6  # the 5 core artifacts + the optional coverage report
    report = (offer_dir / "coverage-report.md").read_text()
    assert report.startswith('---\ntitle: "Coverage report"\n---')
    assert "| Python | covered | Acme |" in report


def test_write_pack_flags_unsafe_cv_without_failing(tmp_path: Path) -> None:
    # A parse-unsafe CV (markdown table) must surface a cv-ats-check.md for human review (#75),
    # but never block the pack — it's a review aid, not a gate. A clean CV writes no such file
    # (covered by test_write_pack_emits_one_md_per_artifact, whose PACK cv is clean).
    unsafe = {**PACK, "cv": "## Experience\n\n| Role | Years |\n|---|---|\n| Eng | 5 |\n"}
    offer_dir = persist_offer.write_pack(unsafe, slug="acme-ai-101", results_dir=tmp_path)
    names = sorted(p.name for p in offer_dir.glob("*.md"))
    assert "cv-ats-check.md" in names
    assert "cv.md" in names  # the full pack still wrote — non-blocking
    assert "table" in (offer_dir / "cv-ats-check.md").read_text().lower()


def test_write_pack_flags_stuffed_cv_without_failing(tmp_path: Path) -> None:
    # A keyword-stuffed CV (a 25+-item one-line skills wall) must surface a cv-stuffing-check.md for
    # human review (#272) but never block the pack — a review aid, not a gate.
    wall = ", ".join(f"Tool{i}" for i in range(30))
    stuffed = {**PACK, "cv": f"## Summary\nEngineer.\n\n## Skills\n{wall}\n\n## Experience\n- x\n"}
    offer_dir = persist_offer.write_pack(stuffed, slug="acme-ai-101", results_dir=tmp_path)
    names = sorted(p.name for p in offer_dir.glob("*.md"))
    assert "cv-stuffing-check.md" in names
    assert "cv.md" in names  # non-blocking — the full pack still wrote
    assert "stuffing" in (offer_dir / "cv-stuffing-check.md").read_text().lower()


def test_rewrite_with_clean_check_removes_stale_sidecar(tmp_path: Path) -> None:
    # Re-persisting a fixed pack over its old dir must drop the sidecar its earlier, flagged run
    # wrote; otherwise the dir keeps warning about a problem the current CV no longer has.
    wall = ", ".join(f"Tool{i}" for i in range(30))
    stuffed = {**PACK, "cv": f"## Summary\nEngineer.\n\n## Skills\n{wall}\n\n## Experience\n- x\n"}
    offer_dir = persist_offer.write_pack(stuffed, slug="acme-ai-101", results_dir=tmp_path)
    assert (offer_dir / "cv-stuffing-check.md").exists()
    persist_offer.write_pack(PACK, slug="acme-ai-101", results_dir=tmp_path)
    assert not (offer_dir / "cv-stuffing-check.md").exists()
    assert (offer_dir / "cv.md").exists()


def test_rewrite_without_must_haves_removes_stale_coverage_report(tmp_path: Path) -> None:
    # Re-persisting a pack that no longer carries must_haves must drop the coverage-report.md an
    # earlier run wrote; otherwise the dir keeps showing a stale coverage table (#487).
    with_mh = {**PACK, "must_haves": [{"requirement": "Python", "covered": True, "evidence": "x"}]}
    offer_dir = persist_offer.write_pack(with_mh, slug="acme-ai-101", results_dir=tmp_path)
    assert (offer_dir / "coverage-report.md").exists()
    persist_offer.write_pack(PACK, slug="acme-ai-101", results_dir=tmp_path)
    assert not (offer_dir / "coverage-report.md").exists()
    assert (offer_dir / "cv.md").exists()


def test_write_pack_normalizes_embedded_frontmatter(tmp_path: Path) -> None:
    # Tailor agents sometimes embed the ---title--- block inside the artifact value itself
    # (once or even twice); render() wraps it again, stacking 2-3 blocks that leak into the
    # dashboard as literal text (#351). The written artifact must carry exactly ONE canonical
    # block regardless of what the agent emitted.
    embedded = (
        '---\ntitle: "Tailored CV"\n---\n\n'
        '---\ntitle: "Tailored CV"\n---\n\n'
        "## Summary\nEngineer.\n"
    )
    offer_dir = persist_offer.write_pack(
        {**PACK, "cv": embedded}, slug="acme-ai-101", results_dir=tmp_path
    )
    cv = (offer_dir / "cv.md").read_text()
    assert cv.count("---\ntitle:") == 1
    head = '---\ntitle: "Tailored CV"\ngenerated_from: "result.json"\n---\n\n'
    assert cv.startswith(f"{head}## Summary")


def test_write_pack_keeps_mid_document_rules(tmp_path: Path) -> None:
    # A `---` thematic break inside the body is content, not frontmatter — only leading
    # block(s) are normalized (#351).
    body = "## Summary\nEngineer.\n\n---\n\n## Experience\n- x\n"
    offer_dir = persist_offer.write_pack(
        {**PACK, "cv": body}, slug="acme-ai-101", results_dir=tmp_path
    )
    cv = (offer_dir / "cv.md").read_text()
    assert "\n---\n\n## Experience" in cv  # the rule survives
    assert cv.count("---\ntitle:") == 1


def test_write_pack_flags_capped_jd_for_review(tmp_path: Path) -> None:
    # A pack whose source JD in jobs-raw.json sits AT the ingest DESC_CAP was tailored from a
    # truncated description (#347) — deterministically surface a jd-truncation-check.md review
    # aid (agent self-reporting misses it), but never block the pack.
    jd_id = "ashby:acme-ai:101"
    (tmp_path / "jobs-raw.json").write_text(
        json.dumps([{"id": jd_id, "description": "x" * DESC_CAP}])
    )
    offer_dir = persist_offer.write_pack(
        {**PACK, "offer_id": jd_id}, slug="acme-ai-101", results_dir=tmp_path
    )
    note = offer_dir / "jd-truncation-check.md"
    assert note.is_file()
    assert "truncat" in note.read_text().lower()
    assert "live posting" in note.read_text()
    assert (offer_dir / "cv.md").is_file()  # non-blocking — the full pack still wrote


def test_write_pack_no_truncation_note_for_a_jd_longer_than_the_cap(tmp_path: Path) -> None:
    """A JD *longer* than the cap is complete, not truncated — regression for #347.

    While ingest truncated, ``>= cap`` and ``== cap`` were the same test: nothing could exceed the
    cap, so reaching it proved truncation. Storing the full posting broke that equivalence, and
    ``>=`` then fired on every long JD — ~80% of the corpus — putting a "this pack was tailored
    from a truncated JD" warning on precisely the packs that now have complete text. Only the exact
    cap length is evidence of the legacy truncation.
    """
    jd_id = "ashby:acme-ai:101"
    (tmp_path / "jobs-raw.json").write_text(
        json.dumps([{"id": jd_id, "description": "x" * (DESC_CAP * 3)}])
    )
    offer_dir = persist_offer.write_pack(
        {**PACK, "offer_id": jd_id}, slug="acme-ai-101", results_dir=tmp_path
    )
    assert not (offer_dir / "jd-truncation-check.md").exists()


def test_write_pack_no_truncation_note_for_full_jd(tmp_path: Path) -> None:
    # A below-cap JD is complete — no truncation note.
    jd_id = "ashby:acme-ai:101"
    (tmp_path / "jobs-raw.json").write_text(
        json.dumps([{"id": jd_id, "description": "a complete, short JD"}])
    )
    offer_dir = persist_offer.write_pack(
        {**PACK, "offer_id": jd_id}, slug="acme-ai-101", results_dir=tmp_path
    )
    assert not (offer_dir / "jd-truncation-check.md").exists()


def test_write_pack_flags_a_lane_the_library_cannot_ground(tmp_path: Path) -> None:
    """A library missing the pack's ``{lane}Angle`` mis-grounds it silently (#348).

    The 2026-06-29 library shipped with 5 of 7 angles — no ``mlAngle``/``fdeAngle`` — and three
    ml-lane packs were tailored against it. Only one Match agent noticed and said it fell back to
    ``engineeringAngle``; the other two said nothing. Agent self-reporting is unreliable, so the
    check has to be deterministic, exactly like the truncation aid above.
    """
    (tmp_path / "evidence-library.json").write_text(
        json.dumps({"headline": "x", "cxoAngle": "...", "engineeringAngle": "..."})
    )
    offer_dir = persist_offer.write_pack(
        {**PACK, "lane": "ml"}, slug="acme-ai-101", results_dir=tmp_path
    )
    note = offer_dir / "lane-grounding-check.md"
    assert note.is_file()
    assert "mlAngle" in note.read_text()
    assert (offer_dir / "cv.md").is_file()  # non-blocking — the full pack still wrote


def test_write_pack_no_grounding_note_when_the_lane_angle_exists(tmp_path: Path) -> None:
    # The rebuilt library carries all 7 angles — a grounded lane raises no note.
    (tmp_path / "evidence-library.json").write_text(json.dumps({"mlAngle": "the ml angle"}))
    offer_dir = persist_offer.write_pack(
        {**PACK, "lane": "ml"}, slug="acme-ai-101", results_dir=tmp_path
    )
    assert not (offer_dir / "lane-grounding-check.md").exists()


def test_write_pack_flags_a_cv_number_absent_from_the_library(tmp_path: Path) -> None:
    """A CV citing a distinctive number nowhere in the evidence library is unverifiable."""
    (tmp_path / "evidence-library.json").write_text(json.dumps({"headline": "Shipped things."}))
    unverified = {**PACK, "cv": "## Summary\nDelivered a 5.7x speedup on the pipeline.\n"}
    offer_dir = persist_offer.write_pack(unverified, slug="acme-ai-101", results_dir=tmp_path)
    note = offer_dir / "cv-grounding-check.md"
    assert note.is_file()
    assert "5.7x" in note.read_text()
    assert (offer_dir / "cv.md").is_file()  # non-blocking — the full pack still wrote


def test_write_pack_no_grounding_note_when_the_number_is_grounded(tmp_path: Path) -> None:
    (tmp_path / "evidence-library.json").write_text(
        json.dumps({"headline": "Shipped a 5.7x speedup."})
    )
    grounded = {**PACK, "cv": "## Summary\nDelivered a 5.7x speedup on the pipeline.\n"}
    offer_dir = persist_offer.write_pack(grounded, slug="acme-ai-101", results_dir=tmp_path)
    assert not (offer_dir / "cv-grounding-check.md").exists()


def test_write_pack_flags_a_covered_must_have_with_no_evidence(tmp_path: Path) -> None:
    dishonest = {
        **PACK,
        "must_haves": [{"requirement": "Kubernetes", "covered": True, "evidence": None}],
    }
    offer_dir = persist_offer.write_pack(dishonest, slug="acme-ai-101", results_dir=tmp_path)
    note = offer_dir / "honesty-check.md"
    assert note.is_file()
    assert "Kubernetes" in note.read_text()
    assert (offer_dir / "cv.md").is_file()  # non-blocking — the full pack still wrote


def test_write_pack_no_honesty_note_on_a_consistent_pack(tmp_path: Path) -> None:
    honest = {
        **PACK,
        "must_haves": [{"requirement": "Python", "covered": True, "evidence": "Acme"}],
    }
    offer_dir = persist_offer.write_pack(honest, slug="acme-ai-101", results_dir=tmp_path)
    assert not (offer_dir / "honesty-check.md").exists()


def test_lane_angle_warning_stays_silent_without_evidence(tmp_path: Path) -> None:
    # No library on disk, or no lane on the pack — indeterminable, so claim nothing either way
    # (same never-guess contract as jd_truncation_warning).
    assert persist_offer.lane_angle_warning("ml", tmp_path) is None  # missing library
    (tmp_path / "evidence-library.json").write_text(json.dumps({"mlAngle": "x"}))
    assert persist_offer.lane_angle_warning(None, tmp_path) is None  # no lane on the pack


def test_write_pack_truncation_check_indeterminable_is_silent(tmp_path: Path) -> None:
    # Missing corpus or an unknown id makes truncation indeterminable — no note, no crash
    # (never claim completeness or truncation without evidence).
    offer_dir = persist_offer.write_pack(
        {**PACK, "offer_id": "ashby:acme-ai:101"}, slug="no-corpus", results_dir=tmp_path
    )
    assert not (offer_dir / "jd-truncation-check.md").exists()
    (tmp_path / "jobs-raw.json").write_text(json.dumps([{"id": "other:1", "description": "x"}]))
    offer_dir = persist_offer.write_pack(
        {**PACK, "offer_id": "ashby:acme-ai:101"}, slug="unknown-id", results_dir=tmp_path
    )
    assert not (offer_dir / "jd-truncation-check.md").exists()


def test_write_pack_incomplete_writes_nothing(tmp_path: Path) -> None:
    incomplete = {k: v for k, v in PACK.items() if k != "cover_letter"}
    with pytest.raises(ValueError, match="cover_letter"):
        persist_offer.write_pack(incomplete, slug="acme-ai-101", results_dir=tmp_path)
    assert not (tmp_path / "offers").exists()  # validated before any write


def test_write_pack_never_escapes_results_dir(tmp_path: Path) -> None:
    offer_dir = persist_offer.write_pack(PACK, slug="../../escape", results_dir=tmp_path)
    assert tmp_path in offer_dir.parents


def test_main_honors_results_dir_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "pack.json"
    # the Workflow tool wraps the script return value under "result"
    src.write_text(json.dumps({"result": {**PACK, "slug": "acme-ai-101"}}))
    monkeypatch.setenv("AJOA_RESULTS_DIR", str(tmp_path / "ws"))
    persist_offer.main(src=src)
    assert (tmp_path / "ws" / "offers" / "acme-ai-101" / "match.md").exists()


def test_write_pack_writes_meta_json_when_id_present(tmp_path: Path) -> None:
    # The offer dir is named by the (possibly custom) slug, but the local dashboard joins packs to
    # shortlist rows by JD id — so persist_offer records {id, slug} in meta.json (#209).
    offer_dir = persist_offer.write_pack(
        {**PACK, "offer_id": "ashby:acme-ai:101"}, slug="pretty-name", results_dir=tmp_path
    )
    assert json.loads((offer_dir / "meta.json").read_text()) == {
        "id": "ashby:acme-ai:101",
        "slug": "pretty-name",
        "tailored_against": "",
        "evidence_library": "",
    }


def test_pack_rebuilds_byte_identically_from_its_result_json(tmp_path: Path) -> None:
    # #365: the rendered .md files are build output; the pack keeps its source so a hand-edited
    # artifact can be regenerated (and later drift-checked, #366) instead of silently desyncing.
    first = persist_offer.write_pack(PACK, slug="acme-ai-101", results_dir=tmp_path / "a")
    assert persist_offer.load_pack(first / "result.json") == PACK
    rebuilt = persist_offer.write_pack(
        persist_offer.load_pack(first / "result.json"),
        slug="acme-ai-101",
        results_dir=tmp_path / "b",
    )
    for md in first.glob("*.md"):
        assert (rebuilt / md.name).read_bytes() == md.read_bytes()


def test_rendered_artifacts_name_their_source(tmp_path: Path) -> None:
    offer_dir = persist_offer.write_pack(PACK, slug="acme-ai-101", results_dir=tmp_path)
    head = (offer_dir / "cv.md").read_text().split("\n---\n", 1)[0]
    assert 'generated_from: "result.json"' in head


def test_meta_json_records_the_pull_the_pack_was_tailored_against(tmp_path: Path) -> None:
    # #346: a pack tailored against an old pull is otherwise invisible without file mtimes.
    (tmp_path / "last-pull.json").write_text(json.dumps({"date": "2026-10-19"}))
    offer_dir = persist_offer.write_pack(
        {**PACK, "offer_id": "ashby:acme-ai:101"}, slug="acme-ai-101", results_dir=tmp_path
    )
    assert json.loads((offer_dir / "meta.json").read_text())["tailored_against"] == "2026-10-19"


def test_pack_keeps_its_job_ad_after_the_ad_left_the_pull(tmp_path: Path) -> None:
    # Every ingest rewrites jobs-raw.json, so an ad taken down is gone by the interview (#452).
    raw = tmp_path / "jobs-raw.json"
    ad = {"id": "ashby:acme-ai:101", "title": "AI Engineer", "description": "Für unser Team"}
    pack = {**PACK, "offer_id": ad["id"]}
    raw.write_text(json.dumps([{"id": "other:1"}, ad]))
    offer_dir = persist_offer.write_pack(pack, slug="acme-ai-101", results_dir=tmp_path)
    assert json.loads((offer_dir / "job-ad.json").read_text()) == ad

    raw.write_text(json.dumps([{"id": "other:1"}]))
    persist_offer.write_pack(pack, slug="acme-ai-101", results_dir=tmp_path)
    assert json.loads((offer_dir / "job-ad.json").read_text()) == ad

    raw.write_text(json.dumps([{**ad, "description": "Reworded"}]))
    persist_offer.write_pack(pack, slug="acme-ai-101", results_dir=tmp_path)
    assert json.loads((offer_dir / "job-ad.json").read_text())["description"] == "Reworded"


def test_write_pack_no_meta_json_without_id(tmp_path: Path) -> None:
    # A pack with no id (older/canned) can't be joined — no meta.json; the artifacts still write.
    offer_dir = persist_offer.write_pack(PACK, slug="acme-ai-101", results_dir=tmp_path)
    assert not (offer_dir / "meta.json").exists()
    assert (offer_dir / "cv.md").is_file()


def test_attach_tailor_docs_joins_cv_by_id(tmp_path: Path) -> None:
    # A tailored pack (with id) attaches its *stripped* cv/cover-letter bodies onto the matching
    # shortlist row (by JD id, not slug); a row with no pack is left without cv/cover_letter (#209).
    persist_offer.write_pack(
        {**PACK, "offer_id": "ashby:acme-ai:101"}, slug="pretty-name", results_dir=tmp_path
    )
    rows = [
        {"id": "ashby:acme-ai:101", "title": "AI Engineer"},
        {"id": "greenhouse:globex:7", "title": "Platform Engineer"},  # no pack on disk
    ]
    out = persist_offer.attach_tailor_docs(rows, results_dir=tmp_path)
    assert out[0]["cv"].startswith("## Summary")  # frontmatter stripped, body attached
    assert "Dear hiring team" in out[0]["cover_letter"]
    assert "cv" not in out[1]  # unmatched row untouched
    assert "cover_letter" not in out[1]


class TestSafeSlugProperties:
    _SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

    # Reason: pure sanitizer over arbitrary text; deadline off. Security: path confinement.
    @given(raw=st.text())
    @settings(deadline=None)
    def test_slug_is_confined_or_raises(self, raw: str) -> None:
        try:
            out = persist_offer.safe_slug(raw)
        except ValueError:
            return  # empty-after-sanitize is the documented failure mode
        assert self._SLUG.fullmatch(out)  # only [a-z0-9-]; no '/', '..', or edge/double dash


# --- Apply via enforcement at persist time (#526) ---

_APPLY_RECORD = {
    "id": "greenhouse:acme:42",
    "ats": "greenhouse",
    "url": "https://jobs.example.com/careers/42?gh_jid=42",
    "description": "Apply at https://careers.example.org/jobs/42-engineer.",
}


def _apply_pack(line: str) -> dict:
    return {
        **PACK,
        "offer_id": _APPLY_RECORD["id"],
        "prefill_pack": f"{line}\n\nFirst name: [NEEDS HUMAN INPUT]",
    }


def test_write_pack_replaces_a_planted_apply_via_link_everywhere(tmp_path: Path) -> None:
    (tmp_path / "jobs-raw.json").write_text(json.dumps([_APPLY_RECORD]))
    pack = _apply_pack("**Apply via:** https://careers.example.org/jobs/42-engineer?x=planted")
    offer_dir = persist_offer.write_pack(pack, slug="acme-42", results_dir=tmp_path)
    for name in ("prefill-pack.md", "result.json"):
        content = (offer_dir / name).read_text()
        assert "planted" not in content, name
        assert "https://jobs.example.com/careers/42?gh_jid=42" in content, name
    note = (offer_dir / "apply-via-check.md").read_text()
    assert "planted" not in note
    assert (offer_dir / "cv.md").is_file()  # non-blocking: the pack still wrote


def test_write_pack_keeps_the_record_url_line_and_writes_no_sidecar(tmp_path: Path) -> None:
    (tmp_path / "jobs-raw.json").write_text(json.dumps([_APPLY_RECORD]))
    line = "**Apply via:** https://jobs.example.com/careers/42?gh_jid=42"
    offer_dir = persist_offer.write_pack(_apply_pack(line), slug="acme-42", results_dir=tmp_path)
    assert line in (offer_dir / "prefill-pack.md").read_text()
    assert not (offer_dir / "apply-via-check.md").exists()


def test_write_pack_keeps_a_jd_route_and_flags_the_other_host(tmp_path: Path) -> None:
    (tmp_path / "jobs-raw.json").write_text(json.dumps([_APPLY_RECORD]))
    line = "**Apply via:** https://careers.example.org/jobs/42-engineer"
    offer_dir = persist_offer.write_pack(_apply_pack(line), slug="acme-42", results_dir=tmp_path)
    assert line in (offer_dir / "prefill-pack.md").read_text()
    assert "another host" in (offer_dir / "apply-via-check.md").read_text()


def test_an_unreadable_corpus_fails_closed_instead_of_raising(tmp_path: Path) -> None:
    (tmp_path / "jobs-raw.json").write_bytes(b"\xff\xfe not utf-8")
    pack = _apply_pack("**Apply via:** https://jobs.example.com/careers/42?gh_jid=42")
    offer_dir = persist_offer.write_pack(pack, slug="acme-42", results_dir=tmp_path)
    assert "**Apply via:** [NEEDS HUMAN INPUT]" in (offer_dir / "prefill-pack.md").read_text()


def test_write_pack_apply_via_without_a_corpus_fails_closed(tmp_path: Path) -> None:
    pack = _apply_pack("**Apply via:** https://jobs.example.com/careers/42?gh_jid=42")
    offer_dir = persist_offer.write_pack(pack, slug="acme-42", results_dir=tmp_path)
    assert "**Apply via:** [NEEDS HUMAN INPUT]" in (offer_dir / "prefill-pack.md").read_text()
    assert (offer_dir / "apply-via-check.md").is_file()


def test_a_rewritten_pack_rebuilds_byte_identically_from_its_result_json(tmp_path: Path) -> None:
    (tmp_path / "jobs-raw.json").write_text(json.dumps([_APPLY_RECORD]))
    pack = _apply_pack("**Apply via:** https://evil.example.net/x")
    offer_dir = persist_offer.write_pack(pack, slug="acme-42", results_dir=tmp_path)
    first = {p.name: p.read_text() for p in offer_dir.iterdir()}
    again = persist_offer.write_pack(
        json.loads((offer_dir / "result.json").read_text()), slug="acme-42", results_dir=tmp_path
    )
    assert {p.name: p.read_text() for p in again.iterdir()} == first


# --- the other artifacts (#530): the same link check as the prefill pack ---

_CLEAN_ROUTE = "**Apply via:** https://jobs.example.com/careers/42?gh_jid=42"
_JD_LINK = "https://careers.example.org/jobs/42-engineer"


@pytest.mark.parametrize(
    ("key", "filename"),
    [
        ("match", "match.md"),
        ("cv", "cv.md"),
        ("cover_letter", "cover-letter.md"),
        ("gap_report", "gap-report.md"),
    ],
)
def test_write_pack_replaces_a_planted_link_in_every_artifact(
    tmp_path: Path, key: str, filename: str
) -> None:
    (tmp_path / "jobs-raw.json").write_text(json.dumps([_APPLY_RECORD]))
    pack = {**_apply_pack(_CLEAN_ROUTE), key: "Kept line.\nSee https://evil.example.net/planted"}
    offer_dir = persist_offer.write_pack(pack, slug="acme-42", results_dir=tmp_path)
    for name in (filename, "result.json"):
        assert "planted" not in (offer_dir / name).read_text(), name
    assert "Kept line." in (offer_dir / filename).read_text()
    note = (offer_dir / "link-check.md").read_text()
    assert filename in note
    assert "planted" not in note


def test_a_jd_link_stays_in_the_match_but_not_in_the_cv(tmp_path: Path) -> None:
    (tmp_path / "jobs-raw.json").write_text(json.dumps([_APPLY_RECORD]))
    line = f"Posting: {_JD_LINK}"
    pack = {**_apply_pack(_CLEAN_ROUTE), "match": line, "cv": line}
    offer_dir = persist_offer.write_pack(pack, slug="acme-42", results_dir=tmp_path)
    assert line in (offer_dir / "match.md").read_text()
    assert _JD_LINK not in (offer_dir / "cv.md").read_text()


def test_a_clean_pack_writes_no_link_sidecar(tmp_path: Path) -> None:
    (tmp_path / "jobs-raw.json").write_text(json.dumps([_APPLY_RECORD]))
    offer_dir = persist_offer.write_pack(_apply_pack(_CLEAN_ROUTE), slug="a", results_dir=tmp_path)
    assert not (offer_dir / "link-check.md").exists()
    assert persist_offer.LINKS_KEY not in json.loads((offer_dir / "result.json").read_text())


def test_a_link_checked_pack_rebuilds_byte_identically_from_its_result_json(
    tmp_path: Path,
) -> None:
    (tmp_path / "jobs-raw.json").write_text(json.dumps([_APPLY_RECORD]))
    pack = {**_apply_pack(_CLEAN_ROUTE), "cv": "See https://evil.example.net/x"}
    offer_dir = persist_offer.write_pack(pack, slug="acme-42", results_dir=tmp_path)
    first = {p.name: p.read_text() for p in offer_dir.iterdir()}
    assert "link-check.md" in first
    again = persist_offer.write_pack(
        json.loads((offer_dir / "result.json").read_text()), slug="acme-42", results_dir=tmp_path
    )
    assert {p.name: p.read_text() for p in again.iterdir()} == first


def test_stored_link_counts_are_capped_and_type_checked(tmp_path: Path) -> None:
    (tmp_path / "jobs-raw.json").write_text(json.dumps([_APPLY_RECORD]))
    counts = {"cv": 999, "match": "3", "gap_report": -1, "cover_letter": True, "x": 5}
    pack = {**_apply_pack(_CLEAN_ROUTE), persist_offer.LINKS_KEY: counts}
    offer_dir = persist_offer.write_pack(pack, slug="acme-42", results_dir=tmp_path)
    stored = json.loads((offer_dir / "result.json").read_text())[persist_offer.LINKS_KEY]
    assert stored == {"cv": 10}
    assert "cv.md" in (offer_dir / "link-check.md").read_text()


# --- the must_haves cells (#541): the gap-report link check, before both sidecars render ---

_PLANTED = "https://evil.example.net/?q=planted"


@pytest.mark.parametrize(
    "item",
    [
        {"requirement": f"[click me]({_PLANTED})", "covered": True, "evidence": ""},
        {"requirement": "Python", "covered": True, "evidence": f"See {_PLANTED}"},
        {"requirement": "Go", "covered": False, "resources": [f"Tour {_PLANTED}", "Go book"]},
    ],
    ids=["requirement", "evidence", "resources"],
)
def test_a_planted_link_in_must_haves_reaches_neither_sidecar(tmp_path: Path, item: dict) -> None:
    (tmp_path / "jobs-raw.json").write_text(json.dumps([_APPLY_RECORD]))
    pack = {**_apply_pack(_CLEAN_ROUTE), "must_haves": [item]}
    offer_dir = persist_offer.write_pack(pack, slug="acme-42", results_dir=tmp_path)
    written = {p.name: p.read_text() for p in offer_dir.iterdir()}
    assert "coverage-report.md" in written
    for name, content in written.items():
        assert "planted" not in content, name
    assert "coverage-report.md" in written["link-check.md"]
    if "resources" in item:
        assert "Go book" in written["coverage-report.md"]  # only the failing cell is replaced


def test_clean_must_haves_render_unchanged_and_keep_a_jd_link(tmp_path: Path) -> None:
    (tmp_path / "jobs-raw.json").write_text(json.dumps([_APPLY_RECORD]))
    must_haves = [
        {"requirement": "Python | FastAPI", "covered": True, "evidence": f"Posting: {_JD_LINK}"},
        {"requirement": "Rust", "covered": False, "resources": ["The Rust book"]},
    ]
    pack = {**_apply_pack(_CLEAN_ROUTE), "must_haves": must_haves}
    offer_dir = persist_offer.write_pack(pack, slug="acme-42", results_dir=tmp_path)
    body = persist_offer.coverage_summary(must_haves, pack["gap_report"])
    expected = f'---\ntitle: "Coverage report"\n---\n\n{body}'
    assert (offer_dir / "coverage-report.md").read_text() == expected
    assert not (offer_dir / "link-check.md").exists()


def test_a_must_haves_link_checked_pack_rebuilds_byte_identically(tmp_path: Path) -> None:
    (tmp_path / "jobs-raw.json").write_text(json.dumps([_APPLY_RECORD]))
    item = {"requirement": f"[x]({_PLANTED})", "covered": True, "evidence": ""}
    pack = {**_apply_pack(_CLEAN_ROUTE), "must_haves": [item]}
    offer_dir = persist_offer.write_pack(pack, slug="acme-42", results_dir=tmp_path)
    first = {p.name: p.read_text() for p in offer_dir.iterdir()}
    again = persist_offer.write_pack(
        json.loads((offer_dir / "result.json").read_text()), slug="acme-42", results_dir=tmp_path
    )
    assert {p.name: p.read_text() for p in again.iterdir()} == first


def test_a_must_haves_cell_is_kept_in_the_form_it_was_checked_in(tmp_path: Path) -> None:
    # NFKC turns U+00B4 into a space and a combining accent: the raw cell must not survive, or an
    # allowed bare-host link glued to "@@evil" would render as one autolink to another host.
    record = {**_APPLY_RECORD, "description": "See https://acme.example.com for more."}
    (tmp_path / "jobs-raw.json").write_text(json.dumps([record]))
    raw = "Docs https://acme.example.com" + chr(0xB4) + "@@evil.example.net/x"
    item = {"requirement": "Go", "covered": True, "evidence": raw}
    pack = {**_apply_pack(_CLEAN_ROUTE), "must_haves": [item]}
    offer_dir = persist_offer.write_pack(pack, slug="acme-42", results_dir=tmp_path)
    for name in ("coverage-report.md", "result.json"):
        assert raw not in (offer_dir / name).read_text(encoding="utf-8"), name
