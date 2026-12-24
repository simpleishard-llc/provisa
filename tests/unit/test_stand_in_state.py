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

import provisa.licensing.state
from provisa.api import app, startup_seed
from provisa.api.admin import _text_proposal, schema_helpers
from tests.stand_in_state import give_back_the_pool, give_back_the_state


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
