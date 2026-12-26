# Copyright (c) 2026 Kenneth Stott
# Canary: cebadaf2-dafa-4136-affb-7dad3d6098f8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The check that no unit test leaves a product module bound to its stand-in state
(tests/stand_in_state.py)."""

# Requirements: REQ-1301

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import provisa.licensing.state
from provisa.api import app, startup_seed
from provisa.api.admin import _text_proposal, schema_helpers
from tests.stand_in_state import (
    give_back_the_methods,
    give_back_the_pool,
    give_back_the_state,
    pool_replacements,
    pytest_runtest_teardown,
)

_UNIT = Path(__file__).parent
# This file replaces it to prove the check. test_admin_read_gates.py, itself a guard, replaces the
# name schema_query holds, which no product module takes from there.
_REPLACES_THE_POOL = {"test_stand_in_state.py", "test_admin_read_gates.py"}


def test_a_module_first_imported_under_a_stand_in_is_named_and_given_the_process_state(monkeypatch):
    monkeypatch.delitem(sys.modules, "provisa.api.startup_seed")
    monkeypatch.setattr("provisa.api.startup_seed", startup_seed)  # put back with the module
    with monkeypatch.context() as replaced:
        replaced.setattr(app, "state", app.AppState())
        from provisa.api.startup_seed import state as bound

        assert bound is app.state
    again = sys.modules["provisa.api.startup_seed"]
    assert again is not startup_seed and again.state is bound is not app.state

    assert give_back_the_state() == ["provisa.api.startup_seed"]
    assert again.state is app.state
    assert give_back_the_state() == []


def test_a_module_given_the_stand_in_by_the_test_is_not_named(monkeypatch):
    with monkeypatch.context() as replaced:
        made = app.AppState()
        replaced.setattr(app, "state", made)
        replaced.setattr(startup_seed, "state", made)
    assert startup_seed.state is app.state
    assert give_back_the_state() == []


def test_a_packages_own_state_submodule_is_neither_named_nor_replaced():
    # ``provisa.licensing`` has a state.py, so its ``state`` is that module, not the process's state.
    submodule = sys.modules["provisa.licensing.state"]
    assert provisa.licensing.state is submodule
    assert give_back_the_state() == []
    assert provisa.licensing.state is submodule


def test_a_package_with_a_state_submodule_that_holds_a_stand_in_is_named(monkeypatch):
    monkeypatch.setattr(provisa.licensing, "state", app.AppState())
    assert give_back_the_state() == ["provisa.licensing"]


def test_a_module_first_imported_under_a_stand_in_pool_is_named_and_given_the_real_one(monkeypatch):
    async def _pool():
        return None

    name = "provisa.api.admin._text_proposal"
    monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(name, _text_proposal)  # put back with the module
    with monkeypatch.context() as replaced:
        replaced.setattr(schema_helpers, "_get_pool", _pool)
        from provisa.api.admin._text_proposal import _get_pool as bound

        assert bound is _pool
    again = sys.modules[name]
    assert again is not _text_proposal and vars(again)["_get_pool"] is _pool

    assert give_back_the_pool() == [name]
    assert vars(again)["_get_pool"] is schema_helpers._get_pool
    assert give_back_the_pool() == []


def test_a_method_replaced_on_the_state_itself_leaves_the_classs_own_in_place(monkeypatch):
    with monkeypatch.context() as replaced:
        replaced.setattr(app.state, "_active_runtime", lambda: "one test's")
        assert give_back_the_methods() == []  # still replaced: the test's own stays
        assert app.state._active_runtime() == "one test's"
    assert give_back_the_methods() == ["_active_runtime"]
    assert give_back_the_methods() == []
    monkeypatch.setattr(type(app.state), "_active_runtime", lambda _state: "a later test's")
    assert app.state._active_runtime() == "a later test's"


def test_the_end_of_a_test_gives_back_the_methods_it_replaced(request):
    replaced = pytest.MonkeyPatch()
    replaced.setattr(app.state, "_active_runtime", lambda: None)
    replaced.undo()
    assert "_active_runtime" in vars(app.state)
    ending = pytest_runtest_teardown(request.node)
    next(ending)
    with pytest.raises(StopIteration):
        next(ending)
    assert "_active_runtime" not in vars(app.state)


@pytest.mark.parametrize(
    "line",
    [
        'monkeypatch.setattr(schema_mutation, "_get_pool", _pool)',
        'monkeypatch.setattr("provisa.api.admin.schema._get_pool", _pool)',
        'patch("provisa.api.admin.schema_query._get_pool", new=fake)',
        'patch.object(schema_query, attribute="_get_pool", new=fake)',
        "patch.multiple(schema_query, _get_pool=fake)",
        "schema_helpers._get_pool = _pool",
    ],
)
def test_each_way_of_replacing_the_pool_is_named_by_its_line(line):
    assert pool_replacements(f"x = 1\n{line}\n") == [2]


def test_reading_the_pool_or_setting_the_store_it_reads_is_no_replacement():
    source = 'pool = schema_mutation._get_pool()\nmonkeypatch.setattr(app.state, "model_db", db)\n'
    assert pool_replacements(source) == []


def test_no_unit_test_replaces_the_pool():
    replaced = [
        f"{path.relative_to(_UNIT)}:{line}"
        for path in sorted(_UNIT.rglob("*.py"))
        if path.name not in _REPLACES_THE_POOL
        for line in pool_replacements(path.read_text(encoding="utf-8"))
    ]
    assert replaced == [], (
        "set provisa.api.app.state.model_db, which the real _get_pool reads, in place of "
        f"replacing _get_pool: {', '.join(replaced)}"
    )
