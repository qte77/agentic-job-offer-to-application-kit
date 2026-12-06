"""Value-add test for the preview glue ``scripts/build_ui_companies.py``: it reads the configured
results dir (``AJOA_RESULTS_DIR``), not a hard-coded ``results/`` under the working directory.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from build_ui_companies import lane_by_id

if TYPE_CHECKING:
    import pytest


def test_lane_by_id_default_reads_the_configured_results_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lane_dir = tmp_path / "data" / "ml"
    lane_dir.mkdir(parents=True)
    (lane_dir / "shortlist.json").write_text(
        json.dumps([{"id": "a", "best_lane": "ml"}, {"id": "b", "best_lane": "ml", "stale": True}])
    )
    monkeypatch.setenv("AJOA_RESULTS_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)

    assert lane_by_id() == {"a": "ml"}
