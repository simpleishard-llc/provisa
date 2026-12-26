# Copyright (c) 2026 Kenneth Stott
# Canary: 323edf03-faff-4b80-9bc9-379950ed1e1e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A value the compiler read to decide a statement is bound in none kept for other values.

One GraphQL variable can stand in several conditions: bound as a parameter in one, and read while
compiling in another (a comparison with a virtual column is written as TRUE or FALSE). The compiler
records each use it makes of a value (``params.recorded_uses``); what keeps a statement for other
values, the plans of ``generated_plan`` and the compiled HTTP adapter's reads, binds no value with
such a use."""

# Requirements: REQ-1877, REQ-2404, REQ-1961

from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from graphql import get_named_type, is_list_type, parse

from provisa.api.http_graphql import _Binding
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.params import recorded_uses
from provisa.compiler.sql_gen import compile_query
from tests.unit.test_generated_plan import _ROLE, kept_plans
from tests.unit.test_jsonapi import _build_test_schema

_VIRTUAL = ("_name_", "_domain_")
#: The operators a virtual column refuses by name: no value decides anything.
_REFUSED = ("similar", "nsimilar", "regex", "nregex", "iregex", "niregex")
_ORDERS_OF_A_CUSTOMER = {
    "id": "cust-orders",
    "source_table_id": 2,
    "target_table_id": 1,
    "source_column": "id",
    "target_column": "customer_id",
    "cardinality": "one-to-many",
}


def _schema() -> tuple[Any, Any]:
    return _build_test_schema(more_relationships=(_ORDERS_OF_A_CUSTOMER,), enable_aggregates=True)


@pytest.fixture
def env(monkeypatch):
    return kept_plans(monkeypatch, *_schema())


def _operators(column: str) -> list[tuple[str, bool]]:
    """Every operator ``column``'s filter offers a text, and whether it takes a list."""
    schema, _ = _schema()
    where = schema.type_map["OrdersWhere"].fields  # pyright: ignore[reportAttributeAccessIssue]
    offered = get_named_type(where[column].type).fields
    return [
        (name, is_list_type(getattr(f.type, "of_type", f.type)) or is_list_type(f.type))
        for name, f in offered.items()
        if get_named_type(f.type).name == "String" and name not in _REFUSED
    ]


_EVERY = [(column, op, many) for column in _VIRTUAL for op, many in _operators(column)]


def test_every_comparison_a_virtual_column_answers_is_tried():
    texts = {"eq", "neq", "gt", "gte", "lt", "lte", "like", "nlike", "ilike", "nilike"}
    assert {(column, op) for column, op, _ in _EVERY} == {
        (column, op) for column in _VIRTUAL for op in (*texts, "in", "nin")
    }


def _held(ctx: Any, column: str) -> list[str]:
    return sorted({names[column] for names in ctx.virtual_columns.values()})


def _values(ctx: Any, column: str) -> list[str]:
    held = _held(ctx, column)
    return ["bar", *held, *(f"%{h}%" for h in held), *(h.upper() for h in held), "", "zzzz", "A"]


def _outcome(compiles: Any) -> Any:
    try:
        return [(c.sql, c.params) for c in compiles()]
    except ValueError as refused:
        return str(refused)


def _twice(column: str, op: str, many: bool) -> dict[str, str]:
    """``$v`` in a condition that binds it and in one on the virtual ``column``."""
    real = "{region: {eq: $v}}"
    virtual = "{%s: {%s: %s}}" % (column, op, "[$v]" if many else "$v")
    head = "query($v: String!) "
    return {
        "either": head + "{ orders(where: {_or: [%s, %s]}) { id } }" % (real, virtual),
        "both": head + "{ orders(where: {_and: [%s, %s]}) { id } }" % (real, virtual),
        "negated": head + "{ orders(where: {_or: [%s, {_not: %s}]}) { id } }" % (real, virtual),
        "two roots": head
        + "{ a: orders(where: %s) { id } b: orders(where: %s) { id } }" % (real, virtual),
        "virtual root first": head
        + "{ a: orders(where: %s) { id } b: orders(where: %s) { id } }" % (virtual, real),
        "beside a nested list": head
        + "{ customers(where: %s) { id orders(where: %s, order_by: {id: asc}) { id } } }"
        % (virtual, real),
        "both in a nested list": head
        + "{ customers { id orders(where: {_or: [%s, %s]}) { id } } }" % (real, virtual),
        "in an aggregate's rows": head
        + "{ ordersAggregate(where: {_or: [%s, %s]}) { aggregate { count } } }" % (real, virtual),
        "through a relationship": head
        + "{ orders(where: {_or: [{customer: {%s: {%s: %s}}}, %s]}) { id } }"
        % (column, op, "[$v]" if many else "$v", real),
    }


_FORMS = list(_twice("_name_", "eq", False))


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize(
    ("column", "op", "many"), _EVERY, ids=lambda v: v if isinstance(v, str) else ""
)
def test_a_kept_plan_holds_no_constant_of_another_value(env, column, op, many, form):
    query = _twice(column, op, many)[form]
    env.run(query, {"v": "foo"})
    for value in _values(env.state.contexts[_ROLE], column):
        kept = _outcome(lambda: env.run(query, {"v": value}))
        assert kept == _outcome(lambda: env.fresh(query, {"v": value})), value


def _bound(
    ctx: Any, query: str, variables: dict[str, Any], *, as_sent: bool = False
) -> tuple[list[Any], _Binding]:
    """What the adapter binds of a read on PostgreSQL, or, ``as_sent``, on a SQLite file."""
    compiled = compile_query(parse(query), ctx, variables)
    request = SimpleNamespace(query=query, variables=variables)
    return compiled, _Binding.of(request, ctx, compiled, as_sent=as_sent)


def test_a_default_read_and_bound_is_not_another_texts(env):
    text = (
        'query($v: String = "%s") { orders(where: {_or: [{region: {eq: $v}}, {_name_: {eq: $v}}]})'
        " { id } }"
    )
    for value in ("foo", "bar", "orders"):
        assert env.run(text % value) == env.fresh(text % value), value


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize(
    ("column", "op", "many"), _EVERY, ids=lambda v: v if isinstance(v, str) else ""
)
def test_the_adapter_binds_no_variable_the_compiler_read(env, column, op, many, form):
    query = _twice(column, op, many)[form]
    for as_sent in (False, True):
        _, binding = _bound(env.state.contexts[_ROLE], query, {"v": "foo"}, as_sent=as_sent)
        assert binding.names == [], as_sent


def test_the_adapter_binds_the_variables_beside_one_the_compiler_read(env):
    query = (
        "query($v: String!, $id: Int!, $r: String!) { a: orders(where: {_or: [{region: {eq: $v}}, "
        "{_name_: {eq: $v}}, {id: {gt: $id}}]}) { id } b: orders(where: {region: {eq: $r}, "
        "id: {lt: $id}}) { id } }"
    )
    ctx = env.state.contexts[_ROLE]
    compiled, binding = _bound(ctx, query, {"v": "foo", "id": 3, "r": "EU"})
    assert binding.names == ["id", "r"]
    at = [
        {compiled[n].params[i]: name for i, name in held.items()}
        for n, held in enumerate(binding.variables)
    ]
    assert at == [{3: "id"}, {"EU": "r", 3: "id"}]


# -- what is recorded --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "variables", "read"),
    [
        ("query($v: String) { orders(where: {region: {eq: $v}}) { id } }", {"v": "x"}, []),
        ("query($v: String) { orders(where: {region: {in: [$v, $v]}}) { id } }", {"v": "x"}, []),
        ("query($v: String) { orders(where: {region: {ilike: $v}}) { id } }", {"v": "x"}, []),
        ("query($v: Int) { orders(limit: $v, offset: $v) { id } }", {"v": 4}, []),
        # REQ-1961: bound as the decimal its digits spell
        ("query($v: String) { orders(where: {amount: {gt: $v}}) { id } }", {"v": "1.5"}, []),
        # a value within a variable's object
        ("query($w: OrdersWhere) { orders(where: $w) { id } }", {"w": {"id": {"in": [1, 2]}}}, []),
        (
            "query($w: OrdersWhere) { orders(where: $w) { id } }",
            {"w": {"id": {"eq": 1}, "_name_": {"eq": "x"}}},
            [("w", "x")],
        ),
        # an ordered, limited nested read: each of its arguments is read once
        (
            "query($v: String) { customers { id orders(where: {region: {eq: $v}}, "
            "order_by: {id: asc}) { id } } }",
            {"v": "x"},
            [],
        ),
        # a relationship's condition, found by its name before its value is compiled
        (
            "query($v: String) { orders(where: {customer: {name: {eq: $v}}}) { id } }",
            {"v": "x"},
            [],
        ),
        # folded, and written into the statement
        (
            "query($v: String) { orders(where: {region: {eq: $v}, _name_: {neq: $v}}) { id } }",
            {"v": "x"},
            [("v", "x")],
        ),
        # REQ-1877 (amended 2026-12-14): a date compared with a text column is text, bound
        (
            "query($v: String) { orders(where: {region: {eq: $v}}) { id } }",
            {"v": "2026-01-01"},
            [],
        ),
        # a variable's default is used where the variable is
        (
            'query($v: String = "x") { orders(where: {region: {eq: $v}, _name_: {eq: $v}}) '
            "{ id } }",
            None,
            [("v", "x")],
        ),
        (
            'query($v: String = "x") { orders(where: {region: {eq: $v}}) { id } }',
            None,
            [],
        ),
        ('{ orders(where: {region: {eq: "a"}, _name_: {eq: "b"}}) { id } }', None, [(None, "b")]),
    ],
)
def test_a_use_is_a_bound_one_or_one_the_compiler_read(env, query, variables, read):
    ctx = env.state.contexts[_ROLE]
    with recorded_uses() as uses:
        recorded = compile_query(parse(query), ctx, variables)
    assert [(use.variable, use.value) for use in uses.deciding()] == read
    plain = compile_query(parse(query), ctx, variables)
    assert recorded == plain
    for mine, theirs in zip(recorded, plain):
        assert [type(p) for p in mine.params] == [type(p) for p in theirs.params]


def test_nothing_is_recorded_unasked(env):
    query = '{ orders(where: {region: {eq: "a"}}) { id } }'
    with recorded_uses() as uses:
        pass
    (compiled,) = env.fresh(query)
    assert uses.uses == []
    assert type(compiled.params[0]) is str


def test_a_decimal_is_bound_exactly_while_uses_are_recorded(env):
    with recorded_uses():
        (compiled,) = env.fresh('{ orders(where: {amount: {eq: "12345678.91"}}) { id } }')
    assert compiled.params == [Decimal("12345678.91")]
    assert type(compiled.params[0]) is Decimal


# -- a value bound everywhere is still one plan's ----------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "query($v: String) { orders(where: {_or: [{region: {eq: $v}}, {region: {like: $v}}]}) "
        "{ id } }",
        "query($v: String) { a: orders(where: {region: {eq: $v}}) { id } "
        "b: orders(where: {region: {neq: $v}}) { id } }",
        "query($v: String) { customers(where: {name: {eq: $v}}) { id orders(where: "
        "{region: {eq: $v}}, order_by: {id: asc}) { id } } }",
        "query($v: String) { customers(where: {name: {eq: $v}}) { id orders(where: "
        "{region: {eq: $v}}) { id } } }",
        "query($v: String) { orders(where: {customer: {name: {eq: $v}}, region: {eq: $v}}, "
        "limit: 5, offset: 2) { id } }",
        "query($v: String) { ordersAggregate(where: {region: {eq: $v}}) { aggregate { count } } }",
    ],
)
def test_a_value_bound_at_every_use_keeps_one_plan(env, query):
    env.run(query, {"v": "foo"})
    parses = len(env.parses)
    for value in ("bar", "orders", "sales"):
        assert env.run(query, {"v": value}) == env.fresh(query, {"v": value})
    assert len(env.parses) == parses, "a kept shape was parsed again"


def test_a_nested_limit_below_nothing_is_refused_after_one_that_is_kept(env):
    """The compiler refuses a nested limit by its value; a plan kept for another refuses it too."""
    query = "{ customers { id orders(limit: %d, order_by: {id: asc}) { id } } }"
    env.run(query % 3)
    assert env.run(query % 4) == env.fresh(query % 4)
    with pytest.raises(ValueError, match="must be non-negative"):
        env.fresh(query % -1)
    with pytest.raises(ValueError, match="must be non-negative"):
        env.run(query % -1)


# -- every caller of the kept plan -------------------------------------------------------------


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize("column", _VIRTUAL)
def test_a_flight_ticket_is_compiled_for_the_value_it_gives(env, column, form):
    """A GraphQL ticket is answered from the plan kept for its shape (REQ-1877)."""
    pytest.importorskip("pyarrow.flight")
    from provisa.api.flight.server import ProvisaFlightServer

    srv = ProvisaFlightServer.__new__(ProvisaFlightServer)
    srv._state = env.state  # pyright: ignore[reportAttributeAccessIssue]
    query = _twice(column, "eq", False)[form]

    def compiled(value: str) -> tuple[str, list[Any]]:
        ticket = {"query": query, "role": _ROLE, "variables": {"v": value}}
        made = srv._compile_query(json.dumps(ticket).encode())
        return made.sql, made.params

    def alone(value: str) -> tuple[str, list[Any]]:
        env.state.compiled_query_cache = CompiledQueryCache()
        return compiled(value)

    values = ["foo", *_values(env.state.contexts[_ROLE], column)]
    right = [alone(value) for value in values]
    env.state.compiled_query_cache = CompiledQueryCache()
    assert [compiled(value) for value in values] == right


def test_the_adapter_binds_no_variable_bound_by_a_step_of_the_compilers(env):
    """A nested limit is refused by its value as it is bound, which the adapter does not do."""
    query = (
        "query($n: Int, $r: String) { customers { id orders(limit: $n, where: {region: {eq: $r}}, "
        "order_by: {id: asc}) { id } } }"
    )
    _, binding = _bound(env.state.contexts[_ROLE], query, {"n": 3, "r": "EU"})
    assert binding.names == ["r"]


# -- a date is a value (REQ-1877, amended 2026-12-14) -----------------------------------------

#: ISO dates and timestamps in each form the compiler reads as one, and a UUID.
_DATES = (
    "2026-01-01",
    "2026-01-01T10:00:00",
    "2026-01-01 10:00:00.25",
    "2026-01-01T10:00:00Z",
    "2026-01-01T10:00:00+05:30",
    "00000000-0000-0000-0000-000000000007",
)
#: ``$v`` compared with a column of a registered type, on a root field and on a nested list.
_COMPARED_WITH_A_COLUMN = (
    "query($v: DateTime) { orders(where: {created_at: {gte: $v}}) { id } }",
    "query($v: String) { orders(where: {region: {eq: $v}}) { id } }",
    "query($v: DateTime) { customers { id orders(where: {created_at: {lt: $v}}, "
    "order_by: {id: asc}) { id } } }",
)


@pytest.mark.parametrize("value", _DATES)
@pytest.mark.parametrize("query", _COMPARED_WITH_A_COLUMN)
def test_a_date_compared_with_a_column_is_bound(env, query, value):
    """Bound as its column's type, the compiler reads nothing of it: the statement is the same
    for every date, and the adapter binds the variable."""
    ctx = env.state.contexts[_ROLE]
    with recorded_uses() as uses:
        compiled = compile_query(parse(query), ctx, {"v": value})
    assert [(use.variable, use.value) for use in uses.deciding()] == []
    other = compile_query(parse(query), ctx, {"v": "2001-02-03"})
    assert [c.sql for c in compiled] == [c.sql for c in other]
    _, binding = _bound(ctx, query, {"v": value})
    assert binding.names == ["v"]


@pytest.mark.parametrize("value", _DATES)
def test_a_date_in_a_list_is_bound(env, value):
    query = "query($v: DateTime) { orders(where: {created_at: {in: [$v, $v]}}) { id } }"
    with recorded_uses() as uses:
        (compiled,) = compile_query(parse(query), env.state.contexts[_ROLE], {"v": value})
    assert uses.deciding() == []
    assert len(compiled.params) == 2


@pytest.mark.parametrize("value", _DATES)
def test_a_date_written_in_the_text_is_bound(env, value):
    query = '{ orders(where: {created_at: {gt: "%s"}, region: {neq: "%s"}}) { id } }'
    _, binding = _bound(env.state.contexts[_ROLE], query % (value, value), {})
    assert binding.names == ["0", "1"]


@pytest.mark.parametrize("value", _DATES)
def test_a_file_read_binds_no_timestamp_the_compiler_respells(env, value):
    """REQ-2444: SQLite compares a timestamp as text, so a read of its file binds only a value the
    statement holds as it was sent. The compiler respells a timestamp compared with a timestamp
    column, and leaves text compared with a text column alone."""
    ctx = env.state.contexts[_ROLE]
    on_a_timestamp, on_text, nested = _COMPARED_WITH_A_COLUMN
    for query, names in ((on_a_timestamp, []), (on_text, ["v"]), (nested, [])):
        _, binding = _bound(ctx, query, {"v": value}, as_sent=True)
        assert binding.names == names, query


def test_a_timestamp_is_bound_as_every_engine_reads_it(env):
    """ISO 8601's 'T' is not read by every engine's cast of text to a timestamp: the compiler
    binds the timestamp with a space in its place, and that is still a bound value."""
    query = "query($v: DateTime) { orders(where: {created_at: {gte: $v}}) { id } }"
    with recorded_uses() as uses:
        (compiled,) = compile_query(
            parse(query), env.state.contexts[_ROLE], {"v": "2026-01-01T10:00:00Z"}
        )
    assert compiled.params == ["2026-01-01 10:00:00Z"]
    assert type(compiled.params[0]) is str
    assert uses.deciding() == []


def test_a_date_the_compiler_reads_stays_in_the_key(env):
    """A date compared with a virtual column is folded into TRUE or FALSE as the statement is
    compiled: no statement is kept for another date."""
    query = (
        "query($v: DateTime) { orders(where: {_or: [{created_at: {gte: $v}}, "
        "{_name_: {eq: $v}}]}) { id } }"
    )
    ctx = env.state.contexts[_ROLE]
    with recorded_uses() as uses:
        compile_query(parse(query), ctx, {"v": "2026-01-01"})
    assert [(use.variable, use.value) for use in uses.deciding()] == [("v", "2026-01-01")]
    _, binding = _bound(ctx, query, {"v": "2026-01-01"})
    assert binding.names == []
