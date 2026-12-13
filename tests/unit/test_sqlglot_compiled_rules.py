# Copyright (c) 2026 Kenneth Stott
# Canary: de20a9ad-f550-4c80-8a7d-6465c9537427
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2242, REQ-2403: what sqlglot's compiled build (scripts/build_sqlglot_compiled.py, mypyc)
refuses, held to on the plain build: an interpreted subclass of a compiled class, a compiled
subclass of an interpreted one, and a weak reference to a tree."""

# Requirements: REQ-2242, REQ-2403

from __future__ import annotations

import ast
import importlib
import importlib.util
import weakref
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import sqlglot
from sqlglot import exp
from sqlglot.parser import Parser
from sqlglot.tokenizer_core import TokenizerCore

from provisa.compiler.nf_extractor import kept_table_names
from provisa.mv.aggregate_catalog import shape_of
from provisa.mv.models import MVDefinition
from provisa.transpiler.bind_style import DIALECT
from provisa.transpiler.kept_on_tree import kept_on
from provisa.transpiler.transpile import Lowered

_ROOT = Path(__file__).resolve().parents[2]
#: sqlglot's classes that its compiled build compiles and that Provisa may subclass only there.
_COMPILED_BASES = (exp.Expr, Parser, TokenizerCore)


def _build_script() -> ModuleType:
    path = _ROOT / "scripts" / "build_sqlglot_compiled.py"
    spec = importlib.util.spec_from_file_location("build_sqlglot_compiled", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_COMPILED = [_ROOT / path for path in _build_script().PROVISA_COMPILED]
_COMPILED_MODULES = [".".join(p.relative_to(_ROOT).with_suffix("").parts) for p in _COMPILED]


def _imported(tree: ast.Module) -> dict[str, str]:
    """Each name a module imports, at any level, to the dotted path it stands for."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                names[alias.asname or top] = alias.name if alias.asname else top
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


def _resolved(dotted: str) -> Any:
    """The object ``dotted`` names in sqlglot or a compiled Provisa module; None for any other."""
    first, *rest = dotted.split(".")
    if first != "sqlglot" and not any(dotted.startswith(m + ".") for m in _COMPILED_MODULES):
        return None
    found: Any = importlib.import_module(first)
    path = first
    for part in rest:
        path = f"{path}.{part}"
        if not hasattr(found, part):
            importlib.import_module(path)
        found = getattr(found, part)
    return found


def _bases(path: Path) -> list[tuple[str, type]]:
    """``path``'s classes with each base of theirs that is sqlglot's or a compiled one."""
    tree = ast.parse(path.read_text())
    names = _imported(tree)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for base in node.bases:
            head, _, rest = ast.unparse(base).partition(".")
            if head not in names:
                continue
            cls = _resolved(names[head] + ("." + rest if rest else ""))
            if isinstance(cls, type):
                found.append((f"{path.relative_to(_ROOT)}: {node.name}", cls))
    return found


def test_a_subclass_of_a_compiled_sqlglot_class_is_compiled_with_it() -> None:
    """Anywhere else its import raises ``interpreted classes cannot inherit from compiled``."""
    refused = [
        where
        for path in sorted((_ROOT / "provisa").rglob("*.py"))
        if path not in _COMPILED
        for where, base in _bases(path)
        if issubclass(base, _COMPILED_BASES)
    ]
    assert refused == []


def test_a_compiled_class_has_only_compiled_bases() -> None:
    """sqlglot's Tokenizer is interpreted and has ``__slots__``: a compiled subclass's import
    raises ``mypyc classes can't have __slots__``."""
    bases = [found for path in _COMPILED for found in _bases(path)]
    assert bases
    assert [where for where, base in bases if not issubclass(base, _COMPILED_BASES)] == []


@pytest.fixture
def no_weak_reference_to_a_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tree refuses a weak reference, as a mypyc class does; weakref's own collections and
    ``finalize`` make theirs through the same name."""
    real = weakref.ref

    class Refusing(real):  # type: ignore[valid-type,misc]
        def __new__(cls, target: object, *args: object) -> Any:  # object-ok: any referent
            if isinstance(target, exp.Expr):
                raise TypeError(f"cannot create weak reference to '{type(target).__name__}' object")
            return super().__new__(cls, target, *args)

    monkeypatch.setattr(weakref, "ref", Refusing)


def _tree(sql: str, dialect: str = "postgres") -> exp.Expr:
    tree = sqlglot.parse_one(sql, read=dialect)
    assert isinstance(tree, exp.Expr)
    return tree


@pytest.mark.usefixtures("no_weak_reference_to_a_tree")
def test_a_kept_statement_is_written_with_no_weak_reference() -> None:
    tree = _tree("SELECT a FROM t WHERE b = $1", "duckdb")
    assert Lowered(tree, "duckdb").bound(DIALECT, ["x"]).values == ("x",)


@pytest.mark.usefixtures("no_weak_reference_to_a_tree")
def test_a_kept_statements_tables_are_read_with_no_weak_reference() -> None:
    assert kept_table_names(_tree("SELECT a FROM t")) == ("t",)


@pytest.mark.usefixtures("no_weak_reference_to_a_tree")
def test_a_views_shape_is_worked_out_once_with_no_weak_reference() -> None:
    view = MVDefinition(
        id="v",
        source_tables=["t"],
        target_catalog="c",
        target_schema="s",
        sql='SELECT a, SUM(b) AS total FROM "c"."s"."t" GROUP BY a',
    )
    shape = shape_of(view)
    assert shape is not None and shape.measures == {("sum", "b"): "total"}
    assert shape_of(view) is shape


def test_what_is_held_on_a_tree_is_not_on_its_copy() -> None:
    """A stage changes its own copy of a kept statement, which starts with nothing held."""
    tree = _tree("SELECT a FROM t")
    tree.meta["mark"] = 1
    assert kept_table_names(tree) == ("t",)
    copy = tree.copy()
    assert copy.meta["mark"] == 1
    assert kept_on(copy) == {}
    table = copy.find(exp.Table)
    assert table is not None
    table.set("this", exp.to_identifier("u"))
    assert (kept_table_names(copy), kept_table_names(tree)) == (("u",), ("t",))


def test_a_tree_may_be_copied_while_another_thread_first_holds_something_on_it() -> None:
    """``copy`` reads the node's ``meta``; a dict that grew while it was read would raise."""
    tree = _tree("SELECT a FROM t")
    tree.meta["mark"] = 1
    reading = iter(tree.meta.items())
    kept_on(tree)["k"] = 2
    assert list(reading) == [("mark", 1)]
    assert kept_on(tree) == {"k": 2}
