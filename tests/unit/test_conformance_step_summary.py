# Copyright (c) 2026 Kenneth Stott
# Canary: 3db5efe4-5269-479e-b8dc-f364c64cfbc1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Conformance (functions) reports reach the step summary under GitHub's 1024k per-step
limit (run 46353107290 wrote 1231k and GitHub showed none of it)."""

# Requirements: REQ-2236

from __future__ import annotations

import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "conformance"))

import step_summary  # noqa: E402

_GITHUB_LIMIT = 1024 * 1024
_WORKFLOW = REPO / ".github/workflows/conformance-functions.yml"


def test_a_report_that_fits_is_written_whole():
    text = "## Report\n\n| a | b |\n"
    assert step_summary.bounded(text) == text


def test_a_report_past_the_limit_is_cut_at_a_line_and_says_so():
    line = "| `f(x)` | pg | native | error | " + "x" * 200 + " |\n"
    text = "## Report\n" + line * 8000  # about 1.9 MB, the size of a run with every leg failing
    out = step_summary.bounded(text)
    assert len(out.encode()) < _GITHUB_LIMIT
    assert out.startswith("## Report\n")
    body, note = out.rsplit("\n\n", 1)
    assert all(row == line.rstrip("\n") for row in body.splitlines()[1:] if row)
    assert "more lines are not shown" in note and "artifact" in note


def test_main_appends_the_bounded_report(tmp_path: Path):
    report, summary = tmp_path / "r.md", tmp_path / "summary"
    summary.write_text("before\n")
    report.write_text("x\n" * (step_summary.LIMIT))  # twice the limit
    assert step_summary.main(["step_summary.py", str(report), str(summary)]) == 0
    written = summary.read_text()
    assert written.startswith("before\n")
    assert len(written.encode()) < _GITHUB_LIMIT


def test_every_report_the_workflow_puts_on_the_summary_is_bounded():
    """A report reaches $GITHUB_STEP_SUMMARY only through step_summary.py: no step appends one
    with a shell redirect, and the leg, merge and polyfill reports each go through it."""
    workflow = yaml.safe_load(_WORKFLOW.read_text())
    runs = [
        step.get("run", "") for job in workflow["jobs"].values() for step in job.get("steps", [])
    ]
    assert not [r for r in runs if '>> "$GITHUB_STEP_SUMMARY"' in r]
    bounded = [r for r in runs if "scripts/conformance/step_summary.py" in r]
    for report in ("function-support-$LEG.md", "function-support.md", "polyfill-check.md"):
        assert any(report in r for r in bounded), report
