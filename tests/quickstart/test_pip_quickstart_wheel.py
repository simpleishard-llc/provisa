# Copyright (c) 2026 Kenneth Stott
# Canary: 1c47d3d7-0fd9-4f3d-8540-2c535df89084
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pip quick start from the wheel built from this checkout, on a clean environment.

The wheel is named by PROVISA_QUICKSTART_WHEEL. Only .github/workflows/pip-quickstart.yml builds
it (scripts/build-wheel.sh, the release recipe) and sets it, so this file runs there and nowhere
else: a run that names it without the wheel fails on the unset variable. The PyPI release is
checked by test_pip_quickstart.py; the steps are tests/quickstart/harness.py.
"""

# Requirements: REQ-1126

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.quickstart.harness import (
    BARE,
    STARTING,
    check_bare_install_refuses,
    check_starts_the_demo,
)

pytestmark = [pytest.mark.local_platform]

_WHEEL_ENV = "PROVISA_QUICKSTART_WHEEL"


def _from_wheel(requirement: str) -> str:
    """``requirement`` (``provisa[...]``) installed from the wheel PROVISA_QUICKSTART_WHEEL names."""
    wheel = os.environ.get(_WHEEL_ENV)
    assert wheel, f"the wheel cases install the wheel named by {_WHEEL_ENV}, which is not set"
    path = Path(wheel).resolve()
    assert path.is_file(), f"{_WHEEL_ENV}={wheel} is not a file"
    return f"{requirement} @ {path.as_uri()}"


@pytest.mark.parametrize("name", list(STARTING))
def test_quickstart_starts_the_demo(name: str, tmp_path: Path) -> None:
    check_starts_the_demo(_from_wheel(STARTING[name]), tmp_path)


def test_bare_install_refuses_to_start_naming_the_extra(tmp_path: Path) -> None:
    """``pip install provisa`` carries no embedding library; startup names what to install."""
    check_bare_install_refuses(_from_wheel(BARE), tmp_path)
