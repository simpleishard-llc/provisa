# Copyright (c) 2026 Kenneth Stott
# Canary: fceff06d-4f58-4213-98f3-c29732b6fc40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The API process's imports leave out spaCy and torch (REQ-2006, REQ-194).

Every demo template and every visitor sandbox of the sandbox tier is an API process of its own,
each under a resident-memory budget (tests/integration/sandbox_rss.py). lemminflect's package
imports spaCy when it is installed, spaCy imports thinc, and thinc imports torch: ~250 MB resident
in every process from the import of provisa.core.inflection alone. They are imported only by what
uses them (the text scanner, a local embedding model). Each import runs in a fresh interpreter.
"""

# Requirements: REQ-2006, REQ-194

import subprocess
import sys

_HEAVY = ("spacy", "thinc", "torch", "sentence_transformers", "transformers")


def _imported_after(statement: str) -> list[str]:
    probe = (
        f"import importlib.util, sys\n{statement}\n"
        f"print('imported:' + ','.join(m for m in {_HEAVY!r} if m in sys.modules))\n"
        # Not left marked absent: a later import of spaCy (the text scanner's) finds it.
        "importlib.util.find_spec('spacy')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=300
    )
    line = next(line for line in out.stdout.splitlines() if line.startswith("imported:"))
    return [m for m in line.removeprefix("imported:").split(",") if m]


def test_inflection_imports_lemminflect_without_spacy_or_torch():
    assert _imported_after("import provisa.core.inflection") == []


def test_the_api_app_imports_neither_spacy_nor_torch():
    assert _imported_after("import provisa.api.app") == []


def test_inflection_still_answers_from_lemminflect():
    from provisa.core.inflection import regular_plural, rule_plural

    assert regular_plural("widget") == "widgets"
    assert rule_plural("mouse") == "mice"
