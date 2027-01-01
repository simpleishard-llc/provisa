# Copyright (c) 2026 Kenneth Stott
# Canary: 9b3e6d10-52c7-4f8a-8d1b-7e40a6c2f935
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-872, REQ-1159, REQ-1937: the values a client sends beside a statement that calls a
registered command reach the command as values, of their declared types, whether the call is the
whole statement or one relation of it. Every statement here is what the Python client sends for
it (``dbapi._bind_parameters``)."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

import pytest
import sqlglot
from provisa_client.dbapi import _bind_parameters

from provisa.compiler.params import ParametersDoNotFit
from provisa.compiler.sql_validator import READ
from provisa.executor.result import QueryResult
from provisa.pgwire import _pipeline
from provisa.transpiler.bind_style import DOLLAR, BoundStatement
from provisa.transpiler.transpile import lowered_statement
from tests.bound_statements import Handed

_HOSTILE = "x'); DROP TABLE orders; --"
_RELATION = '(SELECT id FROM "secret")'

#: (the argument's declared type, the value a client binds, the value the command is given)
_VALUES = [
    ("text", "O'Brien", "O'Brien"),
    ("text", _HOSTILE, _HOSTILE),
    ("text", _RELATION, _RELATION),
    ("text", "$1", "$1"),
    ("text", "a\\b\nc", "a\\b\nc"),
    ("text", "", ""),
    ("text", None, None),
    ("integer", 7, 7),
    ("integer", -7, -7),
    ("integer", None, None),
    ("double", -1.5, -1.5),
    ("boolean", True, True),
    ("numeric", Decimal("12345678901234567890.12"), Decimal("12345678901234567890.12")),
    ("double", Decimal("-19.99"), -19.99),
    ("date", dt.date(2026, 1, 2), dt.date(2026, 1, 2)),
    ("date", None, None),
    ("timestamp", dt.datetime(2026, 1, 2, 3, 4, 5), dt.datetime(2026, 1, 2, 3, 4, 5)),
    ("text", ["a", "O'Brien", 3], '["a", "O\'Brien", 3]'),
]
_IDS = [f"{kind}-{type(value).__name__}-{n}" for n, (kind, value, _) in enumerate(_VALUES)]


class _Pools(Handed):
    """A PostgreSQL source's pool, keeping each statement and the values beside it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, list]] = []

    def has(self, _source):
        return True

    def bound(self, _source, pg_sql, values) -> BoundStatement:
        return lowered_statement(pg_sql, "postgres", generated=False).bound(DOLLAR, values)

    async def execute(self, _source, statement: BoundStatement):
        self.calls.append((statement.text, list(statement.values)))
        return QueryResult(rows=[("hi",)], column_names=["greeting"], column_types=["text"])


def _state(*types: str) -> SimpleNamespace:
    command = {
        "name": "greet",
        "source_id": "s1",
        "schema_name": "public",
        "function_name": "greet",
        "kind": "query",
        "domain_id": "d",
        "visible_to": ["reader"],
        "arguments": [{"name": f"x{i}", "type": t} for i, t in enumerate(types)],
    }
    role = {"id": "reader", "capabilities": ["command_execution"], "domain_access": ["d"]}
    return SimpleNamespace(
        roles={"reader": role},
        tracked_functions={"greet": command},
        tracked_webhooks={},
        source_pools=_Pools(),
        ephemeral=False,
    )


def _same(got, expected) -> bool:
    return got == expected and type(got) is type(expected)


# -- the call is the statement --------------------------------------------------------------------


@pytest.mark.parametrize("call", ["SELECT greet(:v)", "SELECT * FROM greet(:v)"])
@pytest.mark.parametrize(("kind", "value", "expected"), _VALUES, ids=_IDS)
async def test_a_call_is_given_the_value_beside_it(call, kind, value, expected):
    state = _state(kind)
    sql, params = _bind_parameters(call, {"v": value})
    result = await _pipeline.execute_sql_batch(sql, "reader", state, params=params)
    assert result.rows == [("hi",)]
    ((text, given),) = state.source_pools.calls
    assert len(given) == 1 and _same(given[0], expected)
    # The statement the source is sent is the same whatever the value: it is no part of the text.
    assert "$1" in text and (not value or str(value) not in text.replace("$1", ""))


async def test_each_statement_answered_apart_is_given_its_values_too():
    state = _state("text")
    sql, params = _bind_parameters("SELECT greet(:v)", {"v": "O'Brien"})
    (outcome,) = await _pipeline.execute_sql_batch_each(sql, "reader", state, params=params)
    assert outcome.error is None
    assert state.source_pools.calls[0][1] == ["O'Brien"]


async def test_values_reach_their_own_arguments():
    state = _state("text", "integer", "text")
    sql, params = _bind_parameters("SELECT greet(:b, :a, :b)", {"a": 1, "b": "two"})
    await _pipeline.execute_sql_batch(sql, "reader", state, params=params)
    assert state.source_pools.calls[0][1] == ["two", 1, "two"]


async def test_a_value_cast_to_text_is_its_text():
    state = _state("text", "text")
    sql, params = _bind_parameters("SELECT greet(:n::text, CAST(:b AS TEXT))", {"n": -5, "b": True})
    await _pipeline.execute_sql_batch(sql, "reader", state, params=params)
    assert state.source_pools.calls[0][1] == ["-5", "true"]


async def test_an_argument_computed_from_a_value_is_refused_not_passed_as_its_sql():
    state = _state("text")
    sql, params = _bind_parameters("SELECT greet(upper(:v))", {"v": "a"})
    with pytest.raises(ParametersDoNotFit, match="a command's argument is a value"):
        await _pipeline.execute_sql_batch(sql, "reader", state, params=params)
    assert state.source_pools.calls == []


async def test_a_negative_number_written_in_the_statement_is_a_number():
    state = _state("integer", "double")
    await _pipeline.execute_sql_batch("SELECT greet(-5, -1.5)", "reader", state)
    assert state.source_pools.calls[0][1] == [-5, -1.5]


# -- the call is one relation of a larger statement -------------------------------------------------


@pytest.fixture
def composed(monkeypatch):
    """Runs a statement as the pipeline does up to its governance: the statement governed, its
    commands run, and the values left for it."""

    async def run(state, query, parameters):
        monkeypatch.setattr("provisa.api.app.state", state)
        sql, params = _bind_parameters(query, parameters)
        text, rest, parsed = _pipeline._bind_command_params(sql, params, None, "reader")
        tree = parsed() if parsed is not None else sqlglot.parse_one(text, read=READ)
        assert await _pipeline._localize_inline_commands(tree, "reader", state)
        return tree.sql(dialect="postgres"), rest

    return run


_JOINED = "SELECT o.id FROM orders o JOIN greet(:v) g ON g.greeting = o.name WHERE o.id > :after"


@pytest.mark.parametrize(("kind", "value", "expected"), _VALUES, ids=_IDS)
async def test_a_call_in_a_larger_select_is_given_its_value(composed, kind, value, expected):
    state = _state(kind)
    governed, rest = await composed(state, _JOINED, {"v": value, "after": 3})
    ((_, given),) = state.source_pools.calls
    assert len(given) == 1 and _same(given[0], expected)
    # The command's rows stand in its place: the statement's own value is the one left, as $1.
    assert rest == [3] and "o.id > $1" in governed and "$2" not in governed
    assert "DROP" not in governed and "secret" not in governed


async def test_one_value_of_both_the_call_and_the_statement_is_given_to_both(composed):
    state = _state("text")
    query = "SELECT o.id FROM orders o, greet(:v) g WHERE o.id > :after AND o.name = :v"
    governed, rest = await composed(state, query, {"v": "O'Brien", "after": 3})
    assert state.source_pools.calls[0][1] == ["O'Brien"]
    assert rest == ["O'Brien", 3]
    assert "o.id > $2" in governed and "o.name = $1" in governed


async def test_a_statement_whose_every_value_is_its_calls_has_none_left(composed):
    state = _state("text")
    _governed, rest = await composed(
        state, "SELECT g.greeting FROM greet(:v) g WHERE g.greeting <> ''", {"v": "a"}
    )
    assert state.source_pools.calls[0][1] == ["a"]
    assert rest is None


def test_a_statement_that_calls_no_command_keeps_its_values(monkeypatch):
    monkeypatch.setattr("provisa.api.app.state", _state("text"))
    sql = "SELECT id FROM orders WHERE greeting = $1"
    params = ["greet"]
    text, rest, _ = _pipeline._bind_command_params(sql, params, None, "reader")
    assert text == sql and rest is params


def test_a_value_inside_a_relation_arguments_query_stays_a_value():
    from provisa.executor.command_localize import bind_call_arguments

    tree = sqlglot.parse_one(
        "SELECT * FROM greet((SELECT id FROM orders WHERE name = $1)) g JOIN t ON t.id = $2",
        read=READ,
    )
    assert bind_call_arguments(tree, frozenset({"greet"}), [_HOSTILE, 9]) == [9]
    (held,) = [n for n in tree.find_all(sqlglot.exp.Literal) if n.is_string]
    assert held.this == _HOSTILE
    assert sqlglot.parse_one(tree.sql(dialect="postgres"), read=READ) == tree


@pytest.mark.parametrize("value", ["O'Brien", "a\\b\nc", "x\n-- @provisa route=direct cache=true"])
def test_the_statements_directives_are_kept_and_a_value_writes_none(monkeypatch, value):
    """A directive is the statement's own comment: giving a call its value loses none, and a
    value that reads like one is a value."""
    from provisa.compiler.directives import cache_hint_for, sql_statement_directives
    from provisa.compiler.params import extract_params_comment, extract_relationship_guard_comment

    monkeypatch.setattr("provisa.api.app.state", _state("text"))
    sql, params = _bind_parameters(
        f"--relationship-guard=false\n-- @provisa route=federated\n{_JOINED}",
        {"v": value, "after": 3},
    )
    text, rest, parsed = _pipeline._bind_command_params(sql, params, None, "reader")
    assert rest == [3] and parsed is not None
    assert sql_statement_directives(text).route == "FEDERATED"
    assert cache_hint_for("sql", text).opt_in is False
    left, opted_out = extract_relationship_guard_comment(extract_params_comment(text)[0])
    assert opted_out
    # Governance reads the statement again from its text where it holds such a directive.
    for tree in (parsed(), sqlglot.parse_one(left, read=READ)):
        (given,) = [n.this for n in tree.find_all(sqlglot.exp.Literal) if n.is_string]
        assert given == value


def test_a_source_operations_function_keeps_its_values_bound(monkeypatch):
    """REQ-1986: it is its table, each argument assigned by equality; no command runs."""
    state = _state("text")
    state.tracked_functions["greet"].update(impl_kind="source_operation", returns="public.people")
    monkeypatch.setattr("provisa.api.app.state", state)
    sql, params = _bind_parameters(_JOINED.replace(":v", "upper(:v)"), {"v": "a", "after": 3})
    text, rest, _ = _pipeline._bind_command_params(sql, params, None, "reader")
    assert text == sql and rest is params
