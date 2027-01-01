# Copyright (c) 2026 Kenneth Stott
# Canary: 8bbabacb-c233-44ce-8c84-1b1371adeeaa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A module first imported by a pytest run inside a test stays the process's one copy of it.

pytester puts ``sys.modules`` back when such a run ends, which drops every module the run was the
first to import, while the module's package still names it. A later test that patches it by its
dotted name then patches the dropped copy, and the product code's own import makes a second one:
Unit Tests run 52849911533, where a PostgreSQL pool's cap was divided over one worker, not four.
"""

# Requirements: REQ-1909

from __future__ import annotations

import sys

import pytest

import provisa.core
from provisa.federation.connector_duckdb import pg_pool_max_connections

pytest_plugins = ("pytester",)

_IMPORTS_IT = """
def test_imports_the_module():
    import provisa.core.boot_lock  # noqa: F401
"""


@pytest.fixture
def _a_later_test(monkeypatch: pytest.MonkeyPatch):
    """Named before ``pytester`` in a test, so it starts before pytester does and ends after it has
    put everything back: it begins as in a worker no test of which has imported the module yet,
    and ends as the next test there."""
    monkeypatch.delitem(sys.modules, "provisa.core.boot_lock", raising=False)
    monkeypatch.delattr(provisa.core, "boot_lock", raising=False)
    yield
    assert hasattr(provisa.core, "boot_lock"), "the inner run did not import the module"
    monkeypatch.setattr("provisa.core.boot_lock.expected_workers", lambda: 4)
    assert pg_pool_max_connections("orders-pg", 8) == 2


def test_a_module_an_inner_run_imports_first_is_the_one_a_later_patch_reaches(
    _a_later_test, pytester: pytest.Pytester
):
    pytester.makepyfile(test_inner=_IMPORTS_IT)

    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:xdist")

    result.assert_outcomes(passed=1)


def test_an_inner_runs_own_files_are_not_kept(pytester: pytest.Pytester):
    pytester.makeconftest("")
    pytester.makepyfile(test_inner_own_file="def test_passes():\n    pass\n")

    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:xdist")

    result.assert_outcomes(passed=1)
    assert "test_inner_own_file" not in sys.modules
