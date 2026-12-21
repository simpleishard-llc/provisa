# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 38a7006a-af03-430d-9eb8-e20b54bbe41e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every source driver's ``execute`` registers a cancel with the request's deadline, or says in
the code why it has none (REQ-1882, REQ-1905).

A read that registers no cancel runs on at the source after the request's time limit. The rule
reads each declared driver's ``execute`` and what it calls, transitively through Provisa's own
code, for a call of ``request_deadline.cancel_on_deadline`` or ``request_deadline.submitted``. A
driver that reaches neither names its row of ``statement_cancel.NO_CANCEL`` in its ``no_cancel``.
"""

# Requirements: REQ-1882, REQ-1905

from __future__ import annotations

import ast
import asyncio
import importlib
import inspect
import sys
import textwrap
import typing
from types import ModuleType
from typing import Any

import pytest

from provisa.core import request_deadline
from provisa.core.source_type_descriptor import declared
from provisa.executor.drivers.base import DirectDriver
from provisa.executor.statement_cancel import NO_CANCEL

#: What registers a cancel with the request's deadline (the functions under their decorators).
_REGISTERS = tuple(
    inspect.unwrap(f) for f in (request_deadline.cancel_on_deadline, request_deadline.submitted)
)

#: The methods of a class a reference to it reaches: making it, and using it as a context.
_CLASS_ENTRIES = ("__init__", "__enter__", "__exit__", "__aenter__", "__aexit__", "__call__")


#: Code the walk does not enter: the deadline itself, and the app, whose cancels are its own work's
#: (building an org's runtime, copying a schema), never a driver's statement's.
_NOT_ENTERED = (request_deadline.__name__, "provisa.api.")


def _own(obj: object) -> bool:
    module = getattr(obj, "__module__", None) or ""
    return module.startswith(("provisa.", "tests.unit.")) and not module.startswith(_NOT_ENTERED)


def _tree(fn: Any) -> ast.AST | None:  # noqa: ANN401 -- a function of any kind
    try:
        source = inspect.getsource(fn)
    except (OSError, TypeError):
        return None
    return ast.parse(textwrap.dedent(source))


def _imported_in(tree: ast.AST) -> dict[str, Any]:
    """The names a function's own imports bind (a driver imports its client lazily, inside the
    function), Provisa's alone: a library's import is not followed."""
    names: dict[str, Any] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("provisa"):
            held = importlib.import_module(node.module or "")
            for alias in node.names:
                name = alias.name
                bound = getattr(held, name, None)
                if bound is None:
                    bound = importlib.import_module(f"{node.module}.{name}")
                names[alias.asname or name] = bound
    return names


class _Walk:
    """The functions reached from one driver's ``execute``, read until one registers a cancel."""

    def __init__(self, driver: type) -> None:
        self.driver = driver
        self.seen: set[int] = set()

    def reaches_cancel(self, fn: Any) -> bool:  # noqa: ANN401
        fn = inspect.unwrap(fn)
        if fn in _REGISTERS:
            return True
        if id(fn) in self.seen or not _own(fn):
            return False
        self.seen.add(id(fn))
        tree = _tree(fn)
        if tree is None:
            return False
        module = sys.modules[fn.__module__]
        names = {**vars(module), **_imported_in(tree)}
        return any(self._reached(node, module, names) for node in ast.walk(tree))

    def _reached(self, node: ast.AST, module: ModuleType, names: dict[str, Any]) -> bool:
        if isinstance(node, ast.Name):
            return self._object(names.get(node.id))
        if not isinstance(node, ast.Attribute):
            return False
        owner = node.value
        if isinstance(owner, ast.Name) and owner.id in ("self", "cls"):
            return self._object(inspect.getattr_static(self.driver, node.attr, None))
        if isinstance(owner, ast.Name) and isinstance(names.get(owner.id), ModuleType):
            return self._object(getattr(names[owner.id], node.attr, None))
        # Another object's method: any class of this module with a method of that name.
        return any(
            self._object(inspect.getattr_static(held, node.attr, None))
            for held in vars(module).values()
            if isinstance(held, type) and held.__module__ == module.__name__
        )

    def _object(self, obj: object) -> bool:
        if obj is None:
            return False
        if isinstance(obj, (staticmethod, classmethod)):
            obj = obj.__func__
        if isinstance(obj, property):
            return any(self.reaches_cancel(f) for f in (obj.fget, obj.fset) if f is not None)
        if isinstance(obj, type):
            return _own(obj) and any(
                self._object(inspect.getattr_static(obj, name, None))
                for name in _CLASS_ENTRIES
                if name in vars(obj)
            )
        if inspect.isfunction(obj) or inspect.ismethod(obj):
            return self.reaches_cancel(obj)
        return False


def registers_cancel(driver: type) -> bool:
    """Whether ``driver``'s ``execute`` reaches a registration of a cancel with the request's
    deadline."""
    return _Walk(driver).reaches_cancel(inspect.getattr_static(driver, "execute"))


def _driver_class(spec: str) -> type:
    module_name, _, name = spec.partition(":")
    made = getattr(importlib.import_module(module_name), name)
    if isinstance(made, type):
        return made
    made_by = typing.get_type_hints(made)["return"]  # a factory names the class it makes
    assert isinstance(made_by, type), spec
    return made_by


def _declared_drivers() -> dict[str, type]:
    """Every source type's driver class: its descriptor's own, else the SQLAlchemy driver."""
    from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver

    drivers = {t: _driver_class(spec) for t, spec in declared("driver").items()}
    drivers |= {t: SQLAlchemyDriver for t in declared("sqlalchemy_driver") if t not in drivers}
    return drivers


_DRIVERS = _declared_drivers()


@pytest.mark.parametrize("source_type", sorted(_DRIVERS))
def test_a_drivers_execute_registers_a_cancel_or_says_why_it_has_none(source_type):
    driver = _DRIVERS[source_type]
    reason = driver.no_cancel
    if reason is not None:
        assert reason in NO_CANCEL, f"{driver.__name__}.no_cancel names no NO_CANCEL row"
        assert not registers_cancel(driver), f"{driver.__name__} registers a cancel after all"
        return
    assert registers_cancel(driver), (
        f"{source_type}: {driver.__module__}.{driver.__name__}.execute registers no cancel with "
        "the request's deadline (request_deadline.cancel_on_deadline or submitted), and its "
        "no_cancel names no NO_CANCEL row saying why: its read runs on at the source after the "
        "request's time limit"
    )


# -- the rule itself ----------------------------------------------------------------------------


class _QuietSession:
    def run_quietly(self) -> None:
        pass


class _StoppableSession:
    def run_stoppably(self) -> None:
        with request_deadline.cancel_on_deadline(lambda: None):
            pass


class _ReadsOnPastItsLimit(DirectDriver):
    def __init__(self) -> None:
        self._session = _QuietSession()

    async def connect(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def execute(self, statement: Any) -> Any:  # noqa: ANN401
        return await asyncio.to_thread(self._session.run_quietly)

    async def close(self) -> None:
        pass

    @property
    def is_connected(self) -> bool:
        return True


class _StopsAtItsLimit(_ReadsOnPastItsLimit):
    def __init__(self) -> None:
        self._held = _StoppableSession()

    async def execute(self, statement: Any) -> Any:  # noqa: ANN401
        return await asyncio.to_thread(self._run)

    def _run(self) -> None:
        self._held.run_stoppably()


def test_the_rule_finds_a_cancel_registered_on_another_object():
    assert registers_cancel(_StopsAtItsLimit)


def test_the_rule_fails_an_execute_that_registers_none():
    assert not registers_cancel(_ReadsOnPastItsLimit)
