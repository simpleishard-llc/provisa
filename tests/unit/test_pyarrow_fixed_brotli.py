# Copyright (c) 2026 Kenneth Stott
# Canary: 58010453-9f86-4b0e-862a-0ad1e33c754e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Everything of Provisa's that names a pyarrow version names one with the fixed Brotli decoder.

CVE-2026-111497 is an out-of-bounds write in Brotli's decoder, which every pyarrow wheel bundles and
runs on a Brotli-compressed Parquet page. PyArrow 26.0.1 is the first release built with the fixed
Brotli (1.2.1). uv.lock is one of several places that choose the pyarrow an installation gets.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

from provisa.runtime_deps.code_runtimes import RUNTIMES

REPO = Path(__file__).resolve().parents[2]
FIRST_FIXED = Version("26.0.1")
LAST_AFFECTED = "26.0.0"


@pytest.mark.parametrize("lock", ["uv.lock", "provisa-pyspark/uv.lock"])
def test_a_lock_holds_only_a_fixed_pyarrow(lock):
    packages = tomllib.loads((REPO / lock).read_text())["package"]
    versions = [Version(p["version"]) for p in packages if p["name"] == "pyarrow"]
    assert versions
    assert min(versions) >= FIRST_FIXED


@pytest.mark.parametrize(
    "project", ["pyproject.toml", "provisa-client/pyproject.toml", "provisa-pyspark/pyproject.toml"]
)
def test_a_package_refuses_an_affected_pyarrow(project):
    """The bound a wheel carries, for an installer that resolves without the lock."""
    dependencies = tomllib.loads((REPO / project).read_text())["project"]["dependencies"]
    [pyarrow] = [r for r in map(Requirement, dependencies) if r.name == "pyarrow"]
    assert not pyarrow.specifier.contains(LAST_AFFECTED)
    assert pyarrow.specifier.contains(str(FIRST_FIXED))


@pytest.mark.parametrize(
    "pins",
    [
        "packaging/pypi/requirements-embedded.lock",
        "provisa/codehost/front_requirements.txt",
        "demo/named/provisioning/Dockerfile.consumer",
    ],
)
def test_a_pinned_install_names_a_fixed_pyarrow(pins):
    versions = re.findall(r"\bpyarrow==([\w.]+)", (REPO / pins).read_text())
    assert versions
    assert min(map(Version, versions)) >= FIRST_FIXED


def test_the_python_code_host_runs_a_fixed_pyarrow():
    pin = RUNTIMES["pyarrow"]
    assert Version(pin.version) >= FIRST_FIXED
    for asset in pin.assets.values():
        assert f"/pyarrow-{pin.version}-" in asset.filename
