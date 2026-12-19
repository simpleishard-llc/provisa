# Copyright (c) 2026 Kenneth Stott
# Canary: e6b0d4a3-91c7-4f2e-8a5d-0c3f7b9e1d62
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2389 (amended 2026-12-19): the eval set of unstructured PDFs is what it says -- the rules
find no structure in any of them -- and each expected outline is reachable: a profile naming the
document's own heading styles and contents or index pages reads it exactly. The scoring of
scripts/eval_pdf_structure.py is checked here too."""

# Requirements: REQ-2389

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from provisa.reference_library import extract
from tests.fixtures.pdf_structure_eval import cases

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "eval_pdf_structure.py"
_spec = importlib.util.spec_from_file_location("eval_pdf_structure", _SCRIPT)
assert _spec is not None and _spec.loader is not None
evaluation = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(evaluation)

#: The profile a careful reader would give each case.
ORACLE = {
    "shade-larger": {"levels": [{"size": 10.6}]},
    "two-shades": {"levels": [{"size": 10.9}, {"size": 10.4}]},
    "small-bold": {"levels": [{"size": 8.5, "bold": True}]},
    "excerpt-numbers": {"levels": [{"numbered": "1.2"}]},
    "bare-contents": {"contents": {"first_page": 1, "last_page": 1}, "levels": [{"size": 10.6}]},
    "bare-index": {"index": {"first_page": 2, "last_page": 2}, "levels": [{"size": 10.6}]},
    "letter": None,
    "titled": {"levels": [{"size": 10.9}, {"size": 10.5}]},
}


@pytest.mark.parametrize("case", cases(), ids=lambda c: c.name)
def test_each_eval_pdf_is_unstructured_and_its_outline_is_reachable(case):
    lines = extract.pdf_lines(case.data, case.name)
    assert extract.read_pdf(lines, case.name).structure == extract.POSITION
    raw = ORACLE[case.name]
    if raw is None:
        assert evaluation.outline_of(extract.read_pdf(lines, case.name)) == list(case.outline)
        return
    profile = extract.ReadingProfile.from_json(raw)
    assert extract.misfit(profile, lines) is None
    read = extract.read_pdf(lines, case.name, profile)
    assert evaluation.outline_of(read) == list(case.outline)


def test_the_score_counts_level_and_heading_pairs():
    expected = [(1, "A"), (2, "B")]
    assert evaluation.score(expected, expected) == (1.0, 1.0, 1.0, True)
    assert evaluation.score([], []) == (1.0, 1.0, 1.0, True)
    assert evaluation.score([(1, "A"), (1, "B")], expected) == (0.5, 0.5, 0.5, False)
    assert evaluation.score([], expected) == (0.0, 0.0, 0.0, False)
