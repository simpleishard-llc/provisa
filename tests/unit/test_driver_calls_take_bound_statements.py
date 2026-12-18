# Copyright (c) 2026 Kenneth Stott
# Canary: d26907dd-a7ca-4266-b97d-763a25de16a6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""No test hands a source driver or a ``SourcePool`` a statement as plain text (REQ-913).

A driver takes a ``BoundStatement``. A test of a live account runs seldom, so one that still
passes text is found here, from its syntax tree, and not weeks later by its lane.

The rule follows names within a module: what a driver class, ``create_driver`` or ``SourcePool``
is assigned to, what a function or fixture returning one gives, and an argument that takes such a
fixture's name. A name that is a driver or a pool anywhere in a module is one throughout it. The
statement is text when it is a string, an f-string, strings joined or formatted, a name bound to
one, or a parameter or local function annotated ``str``.
"""

# Requirements: REQ-913

from __future__ import annotations

import ast
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPES = (*_FUNCTIONS, ast.Lambda, ast.Module)

#: The methods of a driver that take a statement first; a pool's take the source's id before it.
_RUNS = {"execute", "execute_ddl", "execute_reporting_generated", "open_stream"}
#: The functions over a pool: ``(pool, source_id, statement)``.
_DIRECT = {"execute_direct", "open_direct_stream"}
#: The methods of a string that give a string.
_STRING_METHODS = {"format", "join", "replace", "strip"}


def _last(node: ast.AST | None) -> str:
    """The name ``node`` ends in: ``x`` of ``x`` and of ``state.x``, empty for anything else."""
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else ""


def _driver_classes() -> set[str]:
    """Every class of the product that is a ``DirectDriver``, by name."""
    bases = {
        node.name: {_last(base) for base in node.bases}
        for path in sorted((ROOT / "provisa").rglob("*.py"))
        if "Driver" in (text := path.read_text())
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.ClassDef)
    }
    found = {"DirectDriver"}
    while more := {name for name, of in bases.items() if of & found} - found:
        found |= more
    return found


def _bindings(scope: ast.AST) -> Iterator[tuple[ast.expr, ast.expr]]:
    """Each target in ``scope`` (inner functions included) and the value it is bound to."""
    for node in ast.walk(scope):
        if isinstance(node, ast.Assign):
            yield from ((target, node.value) for target in node.targets)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            yield node.target, node.value
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            if isinstance(node.iter, (ast.Tuple, ast.List)):
                yield from ((node.target, item) for item in node.iter.elts)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            yield from (
                (item.optional_vars, item.context_expr) for item in node.items if item.optional_vars
            )


def _arguments(scope: ast.AST) -> list[ast.arg]:
    if not isinstance(scope, (*_FUNCTIONS, ast.Lambda)):
        return []
    return [*scope.args.posonlyargs, *scope.args.args, *scope.args.kwonlyargs]


class _Module:
    def __init__(self, source: str, drivers: set[str]) -> None:
        self.tree = ast.parse(source)
        self.functions = [n for n in ast.walk(self.tree) if isinstance(n, _FUNCTIONS)]
        self.text_functions = {f.name for f in self.functions if _last(f.returns) == "str"}
        self.drivers = self._names_of({*drivers, "create_driver"}, pool=False)
        self.pools = self._names_of({"SourcePool"}, pool=True) | {"source_pools"}
        self.scopes: dict[ast.AST, ast.AST] = {}
        self._place(self.tree, self.tree)

    def _place(self, node: ast.AST, scope: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            self.scopes[child] = scope
            self._place(child, child if isinstance(child, _SCOPES) else scope)

    def _names_of(self, makers: set[str], *, pool: bool) -> set[str]:
        """The names that hold what one of ``makers`` (classes and functions) makes."""
        made: set[str] = set()
        while True:
            names, makers_before = set(made), set(makers)

            def makes(value: ast.AST | None) -> bool:
                if isinstance(value, ast.Await):
                    value = value.value
                if isinstance(value, ast.Call):
                    return _last(value.func) in makers
                name = _last(value)
                return name in made or (pool and name == "source_pools")

            for target, value in _bindings(self.tree):
                if _last(target) and makes(value):
                    made.add(_last(target))
            for function in self.functions:
                for node in ast.walk(function):
                    if isinstance(node, (ast.Return, ast.Yield)) and makes(node.value):
                        makers.add(function.name)
                for arg in _arguments(function):
                    if arg.arg in makers or _last(arg.annotation) in makers:
                        made.add(arg.arg)
            if names == made and makers_before == makers:
                return made

    def is_text(self, node: ast.AST | None, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Constant):
            return isinstance(node.value, str)
        if isinstance(node, ast.JoinedStr):
            return True
        if isinstance(node, ast.BinOp):
            return self.is_text(node.left, seen) or self.is_text(node.right, seen)
        if isinstance(node, ast.IfExp):
            return self.is_text(node.body, seen) or self.is_text(node.orelse, seen)
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                return node.func.id in self.text_functions
            return isinstance(node.func, ast.Attribute) and (
                node.func.attr in _STRING_METHODS and self.is_text(node.func.value, seen)
            )
        if not isinstance(node, ast.Name) or node.id in seen:
            return False
        scope = self.scopes[node]
        while True:
            held = [v for t, v in _bindings(scope) if isinstance(t, ast.Name) and t.id == node.id]
            args = [a for a in _arguments(scope) if a.arg == node.id]
            # A lambda's argument (``lambda s=s: ...``) is the name outside it.
            if held or (args and not isinstance(scope, ast.Lambda)):
                return any(_last(a.annotation) == "str" for a in args) or any(
                    self.is_text(v, seen | {node.id}) for v in held
                )
            if isinstance(scope, ast.Module):
                return False
            scope = self.scopes[scope]

    def _statement(self, call: ast.Call) -> ast.AST | None:
        """What ``call`` gives a driver to run, None when it gives none."""
        method = _last(call.func)
        if method in _DIRECT:
            place = 2
        elif method in _RUNS and isinstance(call.func, ast.Attribute):
            receiver = call.func.value
            if _last(receiver) in self.pools:
                place = 1
            elif _last(receiver) in self.drivers or (
                isinstance(receiver, ast.Call)  # pool.get(source_id).execute(...)
                and isinstance(receiver.func, ast.Attribute)
                and receiver.func.attr == "get"
                and _last(receiver.func.value) in self.pools
            ):
                place = 0
            else:
                return None
        else:
            return None
        if len(call.args) > place:
            return call.args[place]
        return next((k.value for k in call.keywords if k.arg == "statement"), None)

    def plain_text_calls(self) -> list[int]:
        return sorted(
            node.lineno
            for node in ast.walk(self.tree)
            if isinstance(node, ast.Call) and self.is_text(self._statement(node))
        )


@pytest.fixture(scope="module")
def drivers() -> set[str]:
    return _driver_classes()


def test_every_test_gives_a_driver_a_bound_statement(drivers: set[str]) -> None:
    found = [
        f"{path.relative_to(ROOT)}:{line}"
        for path in sorted((ROOT / "tests").rglob("*.py"))
        if any(
            name in (text := path.read_text()) for name in ("Driver", "ource_pool", "SourcePool")
        )
        or any(name in text for name in ("create_driver", *_DIRECT))
        for line in _Module(text, drivers).plain_text_calls()
    ]
    assert not found, (
        "a source driver is given plain text; it takes a BoundStatement (write it with "
        "pool.bound, or tests.bound_statements.bound or authored): " + ", ".join(found)
    )


@pytest.mark.parametrize(
    "body",
    [
        """
        async def test_it():
            d = AthenaDriver()
            await d.execute("SELECT 1")
        """,
        """
        @pytest.fixture
        async def driver():
            d = AthenaDriver()
            yield d

        async def test_it(driver):
            await driver.execute(f"SELECT {1}", [2])
        """,
        """
        async def made():
            d = AthenaDriver()
            for s in ("DROP TABLE a", "DROP TABLE b"):
                steps.append(lambda s=s: d.execute(s))
        """,
        """
        async def made():
            yield state.source_pools

        async def read(pool, sql: str):
            return await pool.execute("src", sql)

        async def test_it(made):
            pool = made
        """,
        """
        async def test_it():
            pool = SourcePool()
            sql = "SELECT " + "1"
            await execute_direct(pool, "src", sql)
        """,
        """
        async def test_it():
            pool = SourcePool()
            await pool.get("src").execute_ddl("DROP TABLE a")
        """,
    ],
)
def test_the_rule_finds_plain_text(body: str, drivers: set[str]) -> None:
    assert len(_Module(textwrap.dedent(body), drivers).plain_text_calls()) == 1


@pytest.mark.parametrize(
    "body",
    [
        """
        async def test_it():
            pool = SourcePool()
            await pool.execute("src", pool.bound("src", "SELECT 1", ()))
            statement = pool.bound("src", "SELECT 1", ())
            await pool.execute("src", statement)
        """,
        """
        async def test_it(conn):
            d = AthenaDriver()
            await d.execute(authored("SELECT 1", "athena"))
            await conn.execute("SELECT 1")
        """,
    ],
)
def test_the_rule_passes_a_bound_statement(body: str, drivers: set[str]) -> None:
    assert _Module(textwrap.dedent(body), drivers).plain_text_calls() == []
