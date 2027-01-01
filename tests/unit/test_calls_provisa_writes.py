# Copyright (c) 2026 Kenneth Stott
# Canary: 5d1f7c0e-2b0a-4c53-9a0e-7f3a1c8e6b42
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A call Provisa writes into a statement in place of what its caller wrote is not judged as its
caller's, and the same name written by the caller is (REQ-870)."""

# Requirements: REQ-870, REQ-2167, REQ-2171

from __future__ import annotations

import ast
import re
import string
from pathlib import Path

import pytest
import sqlglot
import sqlglot.expressions as exp

import provisa
from provisa.compiler.called_functions import commands_of, names_called, refused_calls
from provisa.compiler.sql_validator import READ, postgres_functions
from provisa.core.pg_enum import SourceEnum
from provisa.pgcatalog_core.pg17_procs import PROCS
from provisa.pgwire import ext_surfaces
from provisa.pgwire.client_statement import ClientStatement
from provisa.transpiler import pg_forms_enum

_NONE = commands_of((), ())
_ENGINES = ("duckdb", "postgres", "clickhouse")
_MOOD = SourceEnum("public", "mood", 16412, 16411, ("sad", "ok", "happy"))
_ENUMS = {("public", "mood"): _MOOD}


def _said(statement: ClientStatement, engine: str) -> list[str]:
    """What the pipeline, which reads the statement's text, refuses of its calls."""
    tree = sqlglot.parse_one(statement.text, read=READ)
    refused = refused_calls(tree, _NONE, lambda: engine, names_written=statement.names_written())
    return [f"{v.code} {v.message}" for v in refused]


def _with_enums(arrived: ClientStatement) -> ClientStatement:
    named = pg_forms_enum.with_source_enums(arrived.text, arrived.required(), _ENUMS)
    return arrived.written(pg_forms_enum.marked_source_casts(named, _ENUMS))


#: Every name the enum step writes, as its module holds them.
_ENUM_NAMES = {name for name, _, _ in pg_forms_enum.ROWS} | {
    pg_forms_enum.TYPED_VALUE,
    pg_forms_enum.TYPED_ARRAY,
    pg_forms_enum.SOURCE_CAST,
}
_V = "'ok'::public.mood"
_ENUM_STATEMENTS = [
    f"SELECT enum_first({_V}), enum_last({_V}), enum_range({_V})",
    f"SELECT enum_range({_V}, NULL::public.mood)",
    f"SELECT enum_larger({_V}, {_V}), enum_smaller({_V}, {_V})",
    f"SELECT max({_V}), min({_V})",
    f"SELECT enum_eq({_V}, {_V}), hashenum({_V})",
]


@pytest.mark.parametrize("engine", _ENGINES)
def test_each_name_the_enum_step_writes_is_provisas_there_and_the_callers_where_typed(engine):
    seen: set[str] = set()
    for sql in _ENUM_STATEMENTS:
        written = _with_enums(ClientStatement(sql))
        assert _said(written, engine) == [], sql
        seen |= written.names_written()
        # The same words, written by the caller.
        assert any(v.startswith("V009") for v in _said(ClientStatement(written.text), engine)), sql
    assert seen == _ENUM_NAMES


@pytest.mark.parametrize("name", sorted(_ENUM_NAMES))
def test_a_name_the_caller_wrote_too_is_the_callers(name):
    arrived = ClientStatement(
        f"SELECT {name}(1, 2), " + ", ".join(s.removeprefix("SELECT ") for s in _ENUM_STATEMENTS)
    )
    written = _with_enums(arrived)
    assert name not in written.names_written()
    said = _said(written, "duckdb")
    assert len(said) == 1 and f"'{name}'" in said[0].lower(), said


def test_a_later_step_keeps_what_an_earlier_one_wrote_and_its_text_alone_does_too():
    first = _with_enums(ClientStatement(_ENUM_STATEMENTS[0]))
    again = first.written(first.required().copy().limit(1))  # pyright: ignore[reportAttributeAccessIssue]
    assert again.names_written() == first.names_written() != frozenset()
    assert ClientStatement(again.text, written_from=again).names_written() == first.names_written()


def test_a_call_inside_what_a_step_wrote_is_still_judged():
    written = _with_enums(ClientStatement("SELECT enum_larger(hidden_up(1)::public.mood, 'ok')"))
    (said,) = _said(written, "duckdb")
    assert said.startswith("V009 Function 'HIDDEN_UP'") or said.startswith(
        "V009 Function 'hidden_up'"
    )


def test_what_is_written_from_a_text_that_could_not_be_read_is_judged_as_the_callers():
    unread = ClientStatement("SELECT hidden_up(1) FROM (((")
    assert unread.tree() is None
    written = ClientStatement("SELECT hidden_up(1)", written_from=unread)
    assert written.names_written() == frozenset()
    (said,) = _said(written, "duckdb")
    assert said.startswith("V009 Function 'hidden_up'")


_SURFACE_STATEMENTS = {
    "pgvector": ["SELECT a <-> b, a <#> b, a <=> b FROM s.t ORDER BY a <=> b"],
    "json-ops": ["SELECT a -> 'k', a ->> 'k' FROM s.t"],
    "compat-fns": [
        "SELECT gen_random_uuid(), similarity(a, b) FROM s.t",
        *(f"SELECT digest(a, '{way}') FROM s.t" for way in ext_surfaces._DIGEST_FUNCS),
    ],
    "postgis": ["SELECT a && b FROM s.t"],
}


def test_each_surface_that_writes_calls_is_covered():
    assert set(_SURFACE_STATEMENTS) == set(ext_surfaces._MAPPERS)


@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize("surface", sorted(_SURFACE_STATEMENTS))
def test_what_an_enabled_surface_writes_is_not_the_callers(surface, engine, monkeypatch):
    monkeypatch.setenv(ext_surfaces._ENV_VAR, surface)
    for sql in _SURFACE_STATEMENTS[surface]:
        arrived = ClientStatement(sql)
        written = ext_surfaces.rewrite_surface_operators(arrived)
        assert written is not arrived
        assert _said(written, engine) == [], sql


#: The type of a trigger's function, which PostgreSQL itself lets no statement call.
_TRIGGER = 2279
#: Read as sqlglot's Hex, which is sent to a PostgreSQL server as HEX(...), a name it does not ship.
_SENT_BY_ANOTHER_NAME = {"to_hex"}
#: Not read with one plain argument: no statement to judge.
_NOT_READ = {"json_object"}


def test_no_name_postgresql_ships_is_read_as_one_it_does_not():
    """The reader may give a call another name (overlaps): each is judged as what was written."""
    refused: dict[str, list[str]] = {}
    unread: set[str] = set()
    calls = {(row[1], row[15]) for row in PROCS if row[17] != _TRIGGER}  # its name and arguments
    assert {name for name, _ in calls} <= postgres_functions()
    for name, count in sorted(calls):
        for spelled in (name, f'"{name}"', f"pg_catalog.{name}", f'pg_catalog."{name}"'):
            sql = f"SELECT {spelled}({', '.join(string.ascii_lowercase[:count])})"
            try:
                tree = sqlglot.parse_one(sql, read=READ)
            except sqlglot.errors.SqlglotError:
                unread.add(name)
                continue
            said = refused_calls(tree, _NONE, lambda: "postgres")
            if any(v.code == "V009" for v in said):
                refused.setdefault(name, []).append(sql)
    assert set(refused) == _SENT_BY_ANOTHER_NAME, refused
    assert unread == _NOT_READ


def test_a_seed_is_set_where_no_table_is_named():
    for engine in _ENGINES:
        assert _said(ClientStatement("SELECT pg_catalog.setseed(0.5) AS v"), engine) == []
        (said,) = _said(ClientStatement("SELECT setseed(0.5) FROM sales.orders"), engine)
        assert said.startswith("V007 Function 'setseed'")


def test_every_statement_a_step_writes_says_what_it_was_written_from():
    """A ClientStatement given a tree is one a step wrote: built by ``written``, or told its
    source, so no step's names are judged as its caller's."""
    untold = []
    root = Path(provisa.__file__).parent
    for path in sorted(root.rglob("*.py")):
        text = path.read_text()
        if "ClientStatement(" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            if node.func.id != "ClientStatement":
                continue
            told = {k.arg for k in node.keywords}
            if (len(node.args) > 1 or "tree" in told) and "written_from" not in told:
                untold.append(f"{path.relative_to(root)}:{node.lineno}")
    assert untold == []


def test_the_names_a_statement_calls_are_read_from_its_tree():
    tree = sqlglot.parse_one("SELECT Foo(lower(a)), public.bar(1) FROM t", read=READ)
    assert isinstance(tree, exp.Expr)
    assert {"foo", "bar"} <= names_called(tree)
    assert not [n for n in names_called(tree) if re.search("[A-Z]", n)]
