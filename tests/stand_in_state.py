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

The admin modules take ``schema_helpers._get_pool`` at import the same way (``schema_query``,
``schema_mutation``), and it reads the process's state on every call. A test that replaces it and is
the first to import one of them leaves that module reading the test's own database. Which test is
first depends on how the tests are split, so the replacement itself is refused
(``pool_replacements``): a test sets ``state.model_db``, which the real one reads.

A test may replace a method of the process's state on the state itself
(``monkeypatch.setattr(state, "_active_runtime", ...)``). The undo sets back what it read, the
method bound to the state, as an attribute of the state's own. It answers as the class's does, but
hides the class's: a later test that replaces the method on the class then has no effect. So the
state is given back without it (``give_back_the_methods``).
"""

from __future__ import annotations

import ast
import sys
import types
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


def give_back_the_pool() -> list[str]:
    """The product modules whose ``_get_pool`` is no product function but a test's stand-in, each
    given ``schema_helpers``' own here."""
    left = [
        name
        for name, module in list(sys.modules.items())
        if name.startswith("provisa.")
        and vars(module).get("_get_pool") is not None
        and not vars(module)["_get_pool"].__module__.startswith("provisa.")
    ]
    if left:
        from provisa.api.admin import schema_helpers

        for name in left:
            setattr(sys.modules[name], "_get_pool", schema_helpers._get_pool)
    return sorted(left)


def give_back_the_methods() -> list[str]:
    """The methods an undone replacement left on the process's state itself, each removed so the
    class's own answers. Only the class's own function bound to that state is one: a replacement
    still in place is left."""
    app = sys.modules.get("provisa.api.app")
    if app is None:
        return []
    own = vars(app.state)
    left = [
        name
        for name, value in own.items()
        if isinstance(value, types.MethodType)
        and value.__self__ is app.state
        and value.__func__ is getattr(type(app.state), name, None)
    ]
    for name in left:
        del own[name]
    return sorted(left)


def pool_replacements(source: str) -> list[int]:
    """The lines of ``source`` that replace a ``_get_pool`` by name: the name (or a dotted path that
    ends in it) given to a call as text, as ``monkeypatch.setattr`` and ``patch`` take it; a keyword
    of that name; or an assignment to an attribute of that name. Calling it is no replacement."""
    lines: set[int] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            given = [*node.args, *(keyword.value for keyword in node.keywords)]
            by_text = any(
                isinstance(arg, ast.Constant)
                and isinstance(arg.value, str)
                and arg.value.split(".")[-1] == "_get_pool"
                for arg in given
            )
            if by_text or any(keyword.arg == "_get_pool" for keyword in node.keywords):
                lines.add(node.lineno)
        elif isinstance(node, ast.Attribute) and node.attr == "_get_pool":
            if isinstance(node.ctx, ast.Store):
                lines.add(node.lineno)
    return sorted(lines)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, object, object]:
    """After every fixture's own teardown, ``monkeypatch``'s included: what is still replaced then
    stays replaced. A fixture's teardown would run before some of them."""
    result = yield
    give_back_the_methods()
    left = give_back_the_state()
    pools = give_back_the_pool()
    if left:
        pytest.fail(
            f"{item.nodeid} left {', '.join(left)} bound to its stand-in for provisa.api.app.state. "
            "Import the module before replacing the state, and give it the stand-in too "
            '(monkeypatch.setattr(module, "state", ...)).',
            pytrace=False,
        )
    if pools:
        pytest.fail(
            f"{item.nodeid} left {', '.join(pools)} bound to its stand-in for _get_pool. Set "
            "provisa.api.app.state.model_db, which the real one reads, in place of replacing it.",
            pytrace=False,
        )
    return result
