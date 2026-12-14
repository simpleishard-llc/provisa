# Copyright (c) 2026 Kenneth Stott
# Canary: 7d55e786-e05e-457b-808f-53a06a634e66
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A where on a virtual column (_name_, _domain_) keeps the rows the same where keeps on a column
that holds the table's name or its domain in every row: no source has the column, so the compiler
compares the value itself, and answers each operator as PostgreSQL does."""

# Requirements: REQ-2398, REQ-2136

from __future__ import annotations

import json
from typing import Any

import duckdb
import psycopg
import pytest
import sqlglot.expressions as exp
from graphql import parse, validate

from provisa.compiler.params import ParamCollector
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_nodes import all_of, col
from provisa.compiler.sql_where import _compile_column_filter, _compile_virtual_col_filter
from provisa.executor import json_encoders as je
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.nested_values import answer, model
from tests.sql_text import rewrite_semantic_to_physical

# --- Each operator, as PostgreSQL answers it of a column ----------------------------------------

_NAMES = ["Sales_orders", "a*b?[c]", "two\nlines", "back\\slash", "None"]
_PATTERNS = [
    *("%", "", "_", "Sales%", "sales%", "%ORDERS", "Sales_orders", "Sales?orders", "S*", "%s"),
    *("Sales\\_orders", "Sales\\%", "S\\ales%", "[S]ales%", "[!x]%", "a*b?[c]", "a%[c]", "a_b%"),
    *("two%", "two_lines", "back\\\\slash", "back\\slash", "%\\\\%"),
]
_VALUES = [*_NAMES, "", "A", "zz", None]
_FILTERS: list[dict[str, Any]] = [
    *({op: v} for op in ("eq", "neq", "gt", "gte", "lt", "lte") for v in _VALUES),
    *({op: p} for op in ("like", "nlike", "ilike", "nilike") for p in [*_PATTERNS, None]),
    *(
        {op: values}
        for op in ("in", "nin")
        for values in ([], ["x"], ["x", "Sales_orders"], ["x", None], ["Sales_orders", None])
    ),
    {"is_null": True},
    {"is_null": False},
    {"is_null": False, "eq": "Sales_orders"},
    {"is_null": False, "neq": None},
]


@pytest.fixture(scope="module")
def postgres(embedded_postgres):
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as con:
        yield con


def _said(con: psycopg.Connection, name: str, conditions: list[exp.Expr], params: list) -> tuple:
    """What PostgreSQL answers the conditions, and their NOT, of one row whose column is ``name``."""
    held = all_of(conditions)
    read = exp.select(held.copy(), exp.Not(this=exp.Paren(this=held.copy()))).sql("postgres")
    literal = exp.Literal.string(name).sql("postgres")
    cur = psycopg.RawCursor(con)
    cur.execute(f'{read} FROM (SELECT CAST({literal} AS TEXT) COLLATE "C" AS c) AS t', params)  # pyright: ignore[reportArgumentType]
    row = cur.fetchone()
    assert row is not None
    return row


@pytest.mark.parametrize("name", _NAMES)
def test_each_operator_answers_as_on_a_column_of_the_value(postgres, name):
    wrong = []
    for filter_obj in _FILTERS:
        collector = ParamCollector()
        column = _compile_column_filter(col("c", "t"), filter_obj, collector, "text")
        want = _said(postgres, name, column, collector.params)
        got = _said(postgres, name, _compile_virtual_col_filter(name, filter_obj), [])
        if got != want:
            wrong.append(f"{filter_obj}: {got}, a column's {want}")
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("op", ["like", "nlike", "ilike", "nilike"])
def test_a_pattern_that_ends_in_its_escape_is_refused_by_name(op):
    """PostgreSQL's 22025: LIKE pattern must not end with escape character."""
    with pytest.raises(ValueError, match=f"operator '{op}': .* ends in its escape"):
        _compile_virtual_col_filter("orders", {op: "orders\\"})


@pytest.mark.parametrize(
    ("op", "value", "held"),
    [("in", "vals", True), ("in", "v", False), ("nin", "vals", False), ("nin", "v", True)],
)
def test_a_single_value_for_a_list_is_the_list_of_it(op, value, held):
    """GraphQL's input coercion: _in: "vals" is _in: ["vals"]."""
    assert [b.this for b in _compile_virtual_col_filter("vals", {op: value})] == [held]


# --- The rows kept, wherever a where is read ----------------------------------------------------

#: Each condition on the virtual column, and what it is of every row.
_HELD = [
    ("_name_", "is_null", False, True),
    ("_name_", "is_null", True, False),
    ("_domain_", "is_null", False, True),
    ("_domain_", "is_null", True, False),
    ("_name_", "eq", None, None),
    ("_domain_", "neq", None, None),
    ("_domain_", "like", "sal\\es", True),
    ("_domain_", "like", "[s]ales", False),
]
#: Rows 1 and 2 are row 1's children; row 3 has no parent.
_ROWS = [(1, 1, "a"), (2, 1, "b"), (3, None, "a")]
_IDS = [1, 2, 3]
#: How the condition stands in the where, and the ids it keeps of ``ids`` for each of its answers.
_SHAPES = {
    "alone": ("%s", lambda held, ids: ids if held else []),
    "in _not": ("{_not: %s}", lambda held, ids: ids if held is False else []),
    "in _or": (
        "{_or: [{id: {eq: 2}}, %s]}",
        lambda held, ids: ids if held else [i for i in ids if i == 2],
    ),
    "not in _or": (
        "{_or: [{id: {eq: 2}}, {_not: %s}]}",
        lambda held, ids: ids if held is False else [i for i in ids if i == 2],
    ),
    "in _and": (
        "{_and: [{id: {eq: 2}}, %s]}",
        lambda held, ids: [i for i in ids if i == 2] if held else [],
    ),
}


def _of_relationship(kept: list[int]) -> list[int]:
    """The rows whose parent, row 1 or none, is among ``kept``."""
    return [i for i, parent, _ in _ROWS if parent in kept]


#: Where the where is read: the query over it, the ids it names, and those ``kept`` leaves.
_PLACES: dict[str, tuple[str, Any, Any]] = {
    "root": (
        "{ vals(where: %s, order_by: [{id: asc}]) { id } }",
        lambda a: [r["id"] for r in a],
        lambda keep: keep(_IDS),
    ),
    "nested": (
        "{ vals(order_by: [{id: asc}]) { children(where: %s, order_by: [{id: asc}]) { id } } }",
        lambda a: [[c["id"] for c in r["children"]] for r in a],
        lambda keep: [keep([1, 2]), [], []],
    ),
    "relationship": (
        "{ vals(where: {parent: %s}, order_by: [{id: asc}]) { id } }",
        lambda a: [r["id"] for r in a],
        lambda keep: _of_relationship(keep(_IDS)),
    ),
    "aggregate": (
        "{ valsAggregate(where: %s) { aggregate { count } } }",
        lambda a: a["aggregate"]["count"],
        lambda keep: len(keep(_IDS)),
    ),
}


@pytest.fixture(scope="module")
def vals():
    built = model(["txt"])
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA public")
        con.execute("CREATE TABLE public.vals (id INTEGER, parent_id INTEGER, txt VARCHAR)")
        con.executemany("INSERT INTO public.vals VALUES (?, ?, ?)", _ROWS)

        def read(query: str, variables: dict[str, Any] | None) -> Any:  # noqa: ANN401 -- an answer
            schema, ctx = built
            document = parse(query)
            assert not validate(schema, document)
            (root,) = compile_query(document, ctx, variables)
            sql = transpile_to_duckdb(rewrite_semantic_to_physical(root.sql, ctx), generated=True)
            rows = con.execute(sql, root.params).fetchall()
            return answer(root, je._encoders().RowBatches([rows], None))

        yield read


@pytest.mark.parametrize("place", list(_PLACES))
@pytest.mark.parametrize("shape", list(_SHAPES))
@pytest.mark.parametrize("by", ["written", "variable"])
@pytest.mark.parametrize(("column", "op", "value", "held"), _HELD)
def test_the_rows_kept(vals, column, op, value, held, by, shape, place):
    query, ids_of, kept_at = _PLACES[place]
    where, keeps = _SHAPES[shape]
    given = "$v" if by == "variable" else json.dumps(value)
    text = query % (where % ("{%s: {%s: %s}}" % (column, op, given)))
    variables = None
    if by == "variable":
        text = f"query($v: {'Boolean' if op == 'is_null' else 'String'}) {text}"
        variables = {"v": value}
    assert ids_of(vals(text, variables)) == kept_at(lambda ids: keeps(held, ids)), text
