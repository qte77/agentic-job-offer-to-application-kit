"""Pin the tailor workflow's CV clean-up against the bad shapes the cv agent has returned.

`cc-workflow-tailor-offer.js` runs inside the Claude Code Workflow tool, so it has no module to
import. The test cuts the marked `cv-normalise` block out of the script and runs it in node.
Each fixture is synthetic, but its shape was seen in a re-tailor run on 2026-12-04: the CV as a
JSON string literal, the CV wrapped in stray quotes, and a lead-in before the name line
("markdown", "hello", a sentence about the draft).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

WORKFLOW = Path(__file__).parents[1] / ".claude" / "workflows" / "cc-workflow-tailor-offer.js"
BODY = (
    "# [Your Name]\n\n[city, country] | [email] | [phone]\n\n## Summary\n\n"
    + "Builds and ships agent tooling end to end. " * 25
    + "\n\n## Education\n\n[NEEDS HUMAN INPUT: degree, institution, year]"
)


def _normalise(texts: list[str]) -> list[tuple[str, bool]]:
    """Run each text through the script's cleanCv, then usableCv, in node."""
    src = WORKFLOW.read_text()
    block = src[src.index("// BEGIN cv-normalise") : src.index("// END cv-normalise")]
    harness = (
        block
        + "\nconst texts = JSON.parse(require('fs').readFileSync(0, 'utf8'))\n"
        + "console.log(JSON.stringify(texts.map((t) => { const c = cleanCv(t); "
        + "return [c, usableCv(c)] })))\n"
    )
    node = shutil.which("node")
    assert node, "node is required: the GitHub ubuntu runner ships it"
    out = subprocess.run(  # noqa: S603 - node from PATH runs our own script block
        [node, "-e", harness], input=json.dumps(texts), capture_output=True, text=True, check=True
    )
    return [tuple(pair) for pair in json.loads(out.stdout)]


def test_clean_cv_is_kept_as_is() -> None:
    openers = [BODY, BODY.replace("# [Your Name]", "[Your Name]", 1)]
    openers.append(BODY.replace("# [Your Name]", "**[Your Name]**", 1))
    openers.append(BODY.replace("# [Your Name]", "# **[Your Name]**", 1))
    assert _normalise(openers) == [(text, True) for text in openers]


def test_json_encoded_cv_is_decoded() -> None:
    encoded = [json.dumps(BODY), json.dumps({"cv": BODY}), '"' + BODY + '\n"']
    assert _normalise(encoded) == [(BODY, True)] * 3


def test_short_lead_in_before_the_name_line_is_cut() -> None:
    lead_ins = [
        "markdown\n",
        "hello",
        "I've drafted the CV below. Education is a placeholder.\n\n",
        "Here is the CV for [Your Name]:\n\n",  # the name in the lead-in is not the name line
    ]
    assert _normalise([lead + BODY for lead in lead_ins]) == [(BODY, True)] * 4


def test_code_fence_around_the_cv_is_removed() -> None:
    own_block = BODY + "\n```\ncode\n```"  # the CV's own closed code block stays
    texts = ["```markdown\n" + BODY + "\n```", "```markdown\n" + own_block]
    assert _normalise(texts) == [(BODY, True), (own_block, True)]


def test_unusable_cv_triggers_the_retry() -> None:
    long_lead_in = "## Experience\n\n" + "Real CV content that must not be cut away. " * 10 + "\n"
    texts = [
        '{"placeholder":"see below"}',
        BODY.replace("[Your Name]", "AI Engineer"),
        long_lead_in + BODY,
        BODY.replace("# [Your Name]", "## Summary\n\nContact [Your Name] today.", 1),
        BODY.replace("# [Your Name]", "Draft for [Your Name] below", 1),
    ]
    results = _normalise(texts)
    assert [usable for _, usable in results] == [False] * 5
    assert results[2][0] == long_lead_in + BODY  # a long lead-in is left in place, never cut
