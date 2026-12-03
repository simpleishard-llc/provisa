# Copyright (c) 2026 Kenneth Stott
# Canary: 6f1d2c0e-3b7a-4c5e-9a41-5d8e2b7c9f13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The SDK's committed services stubs equal the ones generated from the services module. The same
check is provisa-sdk/python/tests/test_markers_only.py, which only the packaging build ran; here it
runs in the unit lane, so a services change that forgets the stubs fails when it lands."""

# Requirements: REQ-1984
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

GENERATOR = Path(__file__).resolve().parents[2] / "provisa-sdk" / "python" / "gen_services_stubs.py"


def test_the_committed_stubs_are_the_generated_ones():
    done = subprocess.run(
        [sys.executable, str(GENERATOR), "--check"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
