# Copyright (c) 2026 Kenneth Stott
# Canary: 001f327a-2263-42c5-a741-ad01deb6d4c2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pip quick start from PyPI on a clean environment: a fresh venv, one pip install,
``provisa run --demo``, as a user gets the current release (the steps: tests/quickstart/harness.py).

The wheel built from this checkout is checked by test_pip_quickstart_wheel.py, which runs only
where the wheel is built (.github/workflows/pip-quickstart.yml).

Run it on a CI runner or a test machine only, by naming it (tests/quickstart/conftest.py):

    .venv/bin/python -m pytest tests/quickstart/test_pip_quickstart.py --no-cov -v
"""

# Requirements: REQ-1126, REQ-2443

from __future__ import annotations

from pathlib import Path

import pytest

from tests.quickstart.harness import STARTING, check_starts_the_demo

pytestmark = [pytest.mark.local_platform]


#: Every release from v0.1.0-alpha.522 carries REQ-2443: the bare ``pip install provisa`` starts
#: the demo, and its catalog search is refused naming the vector extra (harness.WITHOUT_VECTOR).
#: Run 52104877659 was the first on alpha.522; the bare case's old check, that startup stopped
#: naming the extra, waited on a demo that now starts and serves.
@pytest.mark.parametrize("name", list(STARTING))
def test_quickstart_starts_the_demo(name: str, tmp_path: Path) -> None:
    check_starts_the_demo(STARTING[name], tmp_path)
