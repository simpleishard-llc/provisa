# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 0d23fc07-a4d6-4b0c-a566-498f042e92c1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""chdb's engine reads Brotli files with the fixed decoder (CVE-2026-111497) from chdb-core 26.11.1,
which chdb 4.5.1 asks for. A plain ``pip install`` reads the wheel's own requirement, not the lock."""

import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]


def test_an_install_cannot_pick_a_chdb_before_the_fix() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    (chdb,) = [r for r in map(Requirement, project["dependencies"]) if r.name == "chdb"]
    assert not chdb.specifier.contains("4.4.0")
    assert chdb.specifier.contains("4.5.1")
    locked = {
        p["name"]: p["version"] for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    }
    assert Version(locked["chdb-core"]) >= Version("26.11.1")
