# Copyright (c) 2026 Kenneth Stott
# Canary: 7188afb3-9784-433e-a868-1a69876c4cda
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A test leaves every product module bound to the process's own state.

A few product modules take the state at import (``from provisa.api.app import state``: startup_seed,
the profiler's router and others). In the product there is one, so they hold it. A test that replaces
``provisa.api.app.state`` and is the first in its worker to import such a module leaves the module
holding the stand-in for good: the replacement is undone, the module's own name for it is not. Every
later test then sets the process's state and the module reads another one. So the test that leaves
one bound fails, by name.
"""

from __future__ import annotations

import sys
from collections.abc import Generator

import pytest


def give_back_the_state() -> list[str]:
    """The product modules whose ``state`` is not the process's, each given the process's here so it
    is reported once and reaches no other test. (pgwire's modules hold None until a test says. The
    ``state`` of a package with a state.py, ``provisa.licensing``, is that submodule.)"""
    app = sys.modules.get("provisa.api.app")
    if app is None:
        return []
    left = [
        name
        for name, module in list(sys.modules.items())
        if name.startswith("provisa.")
        and vars(module).get("state") is not None
        and vars(module)["state"] is not app.state
        and vars(module)["state"] is not sys.modules.get(f"{name}.state")
    ]
    for name in left:
        setattr(sys.modules[name], "state", app.state)
    return sorted(left)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, object, object]:
    """After every fixture's own teardown, ``monkeypatch``'s included: what is still replaced then
    stays replaced. A fixture's teardown would run before some of them."""
    result = yield
    left = give_back_the_state()
    if left:
        pytest.fail(
            f"{item.nodeid} left {', '.join(left)} bound to its stand-in for provisa.api.app.state. "
            "Import the module before replacing the state, and give it the stand-in too "
            '(monkeypatch.setattr(module, "state", ...)).',
            pytrace=False,
        )
    return result
