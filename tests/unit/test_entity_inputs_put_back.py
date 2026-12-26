# Copyright (c) 2026 Kenneth Stott
# Canary: 7c0b5d92-3e64-4f1a-9a87-51d2c8e6f0b4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a test's schema build says the entity tables were copied from is put back when the test
ends (tests/unit/conftest.py ``_a_worker_forgets_what_a_test_gave_its_runtimes``). Kept, it names
table ids of that test's control plane, and a later test's table of the same id is governed as an
entity's: a view of its own was refused as "entity values copied from a table" (run 51877414008)."""

# Requirements: REQ-203, REQ-2281

from __future__ import annotations

import pytest

import provisa.api.app as appmod

pytest_plugins = ("pytester",)

# A lane of its own that puts the runtimes back as tests/unit/conftest.py does.
_CONFTEST = """
import tests.unit.conftest as unit

_put_back = unit._a_worker_forgets_what_a_test_gave_its_runtimes
"""

_TESTS = """
from types import SimpleNamespace

from provisa.api.app import state


def test_a_build_gives_the_entity_inputs():
    state.entity_link_inputs = [SimpleNamespace(link_table_id=8, table_id=4)]
    state.entity_value_inputs = {7: frozenset({4})}
    state.entity_held_inputs = [SimpleNamespace(table_id=7)]
    state.entity_held_whole = frozenset({("analyst", 7)})


def test_the_next_test_reads_none_of_them():
    from provisa.entities.governance import tables_copied

    assert tables_copied({7, 8}, state) == set()
    assert state.entity_held_inputs == []
    assert state.entity_held_whole == frozenset()
"""


def test_the_entity_inputs_of_one_test_reach_no_other(pytester: pytest.Pytester, monkeypatch):
    for name, none in {
        "entity_link_inputs": [],
        "entity_value_inputs": {},
        "entity_held_inputs": [],
        "entity_held_whole": frozenset(),
    }.items():
        monkeypatch.setattr(appmod.state, name, none)
    pytester.makeconftest(_CONFTEST)
    pytester.makepyfile(test_inputs=_TESTS)

    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:xdist")

    result.assert_outcomes(passed=2)
