# Copyright (c) 2026 Kenneth Stott
# Canary: c1b83c0b-d470-403e-af7f-bb1c096a71c5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The driver registry learns whether a driver is installed without importing it (REQ-2403 cold
start, job 6): building the engine's set of direct drivers imports no driver module and no driver
dependency, and answers what importing them would."""

# Requirements: REQ-2403, REQ-550, REQ-229

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from provisa.core.source_type_descriptor import declared, resolve
from provisa.executor.drivers import registry

_PROBE = """
import json, sys
from provisa.core.source_type_descriptor import declared
from provisa.executor.drivers.registry import available_drivers
modules = sorted({spec.partition(":")[0] for spec in declared("driver").values()})
before = set(sys.modules)
available_drivers()
print(json.dumps({"modules": modules, "new": sorted(set(sys.modules) - before)}))
"""


def test_available_drivers_imports_no_driver_module() -> None:
    out = subprocess.run(
        [sys.executable, "-c", _PROBE], capture_output=True, text=True, check=True
    ).stdout
    probe = json.loads(out.strip().splitlines()[-1])
    imported = [m for m in probe["modules"] if m in probe["new"]]
    assert imported == []
    # Nor any of their third-party Python packages (the cost the cold-start analysis measured).
    # pyodbc, a bare C extension, is loaded to learn whether unixODBC is there.
    for dependency in ("psycopg", "pymysql", "duckdb", "oracledb", "pyathena", "pyarrow"):
        assert dependency not in probe["new"]


def _imports(source_type: str) -> bool:
    """The answer importing the driver gives: its factory runs without ImportError."""
    spec = declared("driver").get(source_type)
    try:
        if spec is not None:
            resolve(spec)()
            return True
        from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver

        SQLAlchemyDriver(declared("sqlalchemy_driver")[source_type])
        return True
    except ImportError:
        return False


@pytest.mark.parametrize(
    "source_type", sorted(set(declared("driver")) | set(declared("sqlalchemy_driver")))
)
def test_has_driver_matches_importing(source_type: str) -> None:
    assert registry.has_driver(source_type) == _imports(source_type)


def test_missing_dependency_means_no_native_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    assert registry.has_native_driver("postgresql")
    monkeypatch.setitem(sys.modules, "psycopg", None)  # an absent package, as importlib sees it
    assert not registry.has_native_driver("postgresql")
    assert not registry.has_driver("postgresql")
