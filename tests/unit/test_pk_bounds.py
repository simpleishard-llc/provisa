# Copyright (c) 2026 Kenneth Stott
# Canary: a8cce4f2-a71f-4f2e-9ecd-d7ac9f141a29
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1865: extract_pk_bounds's sqlglot predicate resolution — equality, IN-list, OR-chain, and
unbounded shapes falling back correctly (absent from the result, never an error)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.pk_bounds import (
    _BOUND_NODES,
    extract_filter_bound,
    extract_pk_bounds,
    key_value,
    scope_predicates,
)


@dataclass
class _Col:
    name: str
    is_primary_key: bool = False
    data_type: str = "varchar"


@dataclass
class _Table:
    source_id: str
    schema_name: str
    table_name: str
    columns: list[_Col] = field(default_factory=list)


def _orders_table(extra_pk: str | None = None) -> dict[str, _Table]:
    cols = [_Col("id", is_primary_key=True, data_type="integer"), _Col("status")]
    if extra_pk:
        cols.append(_Col(extra_pk, is_primary_key=True))
    return {"orders": _Table("neo4j_src", "public", "orders", cols)}


def _ast(sql: str):
    return sqlglot.parse_one(sql, read="postgres")


def test_single_equality_resolves_bound():
    ast = _ast("SELECT * FROM orders WHERE id = 42")
    bounds = extract_pk_bounds(ast, _orders_table())
    assert len(bounds) == 1
    b = bounds[0]
    assert b.table_name == "orders"
    assert b.pk_columns == ("id",)
    assert b.values == ((42,),)


def test_in_list_resolves_bound():
    ast = _ast("SELECT * FROM orders WHERE id IN (1, 2, 3)")
    bounds = extract_pk_bounds(ast, _orders_table())
    assert len(bounds) == 1
    assert set(bounds[0].values) == {(1,), (2,), (3,)}


def test_or_chain_of_equalities_resolves_bound():
    ast = _ast("SELECT * FROM orders WHERE id = 1 OR id = 2")
    bounds = extract_pk_bounds(ast, _orders_table())
    assert len(bounds) == 1
    assert set(bounds[0].values) == {(1,), (2,)}


def test_or_with_non_pk_disjunct_is_unbounded_absent_from_result():
    # `id = 1 OR status = 'x'` is NOT a bounded set -- rows matching status='x' regardless of id
    # also satisfy the real predicate, which the row cache cannot represent. Must fall back
    # (absent), never silently narrow to just id=1 (that would under-populate the cache and the
    # physical query would then silently return too few rows).
    ast = _ast("SELECT * FROM orders WHERE id = 1 OR status = 'shipped'")
    bounds = extract_pk_bounds(ast, _orders_table())
    assert bounds == []


def test_or_across_different_pk_columns_is_unbounded_absent_from_result():
    # `id = 1 OR sku = 2` (two DIFFERENT pk columns) is a disjunction, not a composite point
    # lookup -- must not be treated as bounded to the tuple (1, 2).
    ast = _ast("SELECT * FROM orders WHERE id = 1 OR sku = 2")
    bounds = extract_pk_bounds(ast, _orders_table(extra_pk="sku"))
    assert bounds == []


def test_range_predicate_is_unbounded_absent_from_result():
    ast = _ast("SELECT * FROM orders WHERE id > 100")
    bounds = extract_pk_bounds(ast, _orders_table())
    assert bounds == []


def test_non_pk_predicate_is_unbounded_absent_from_result():
    ast = _ast("SELECT * FROM orders WHERE status = 'shipped'")
    bounds = extract_pk_bounds(ast, _orders_table())
    assert bounds == []


def test_full_scan_is_unbounded_absent_from_result():
    ast = _ast("SELECT * FROM orders")
    bounds = extract_pk_bounds(ast, _orders_table())
    assert bounds == []


def test_join_on_equality_resolves_bound():
    ast = _ast("SELECT * FROM orders o JOIN customers c ON o.id = c.order_id WHERE o.id = 7")
    bounds = extract_pk_bounds(ast, _orders_table())
    assert len(bounds) == 1
    assert bounds[0].values == ((7,),)


def test_no_row_materialized_tables_returns_empty():
    ast = _ast("SELECT * FROM orders WHERE id = 1")
    assert extract_pk_bounds(ast, {}) == []


def test_composite_pk_requires_singleton_per_column():
    tables = _orders_table(extra_pk="region")
    ast = _ast("SELECT * FROM orders WHERE id = 1 AND region = 'us'")
    bounds = extract_pk_bounds(ast, tables)
    assert len(bounds) == 1
    assert set(bounds[0].pk_columns) == {"id", "region"}
    assert (
        bounds[0].values == ((1, "us"),)
        or bounds[0].values == (("us", 1),)
        or len(bounds[0].values[0]) == 2
    )


def test_composite_pk_with_in_list_on_one_column_is_unbounded():
    tables = _orders_table(extra_pk="region")
    ast = _ast("SELECT * FROM orders WHERE id IN (1, 2) AND region = 'us'")
    bounds = extract_pk_bounds(ast, tables)
    assert bounds == []


def test_a_bound_parameter_point_lookup_resolves_its_bound():
    """REQ-589 amendment: pgwire keeps `$1` bound instead of splicing the literal, so the pk
    bound must come from the statement's params — or every point lookup lands the whole table."""
    ast = _ast("SELECT * FROM orders WHERE id = $1")
    bounds = extract_pk_bounds(ast, _orders_table(), [42])
    assert len(bounds) == 1
    assert bounds[0].values == ((42,),)


def test_a_bound_parameter_in_list_resolves_every_value():
    ast = _ast("SELECT * FROM orders WHERE id IN ($1, $2)")
    bounds = extract_pk_bounds(ast, _orders_table(), [7, 9])
    assert set(bounds[0].values) == {(7,), (9,)}


@pytest.mark.parametrize(
    "condition",
    [
        "o.id IN (1, abs(-2))",
        "o.id IN (abs(-2), 1)",
        "o.id IN (1, o.other)",
        "o.id IN (1, $3)",  # a parameter the statement was given no value for
        "o.id IN (SELECT 1)",
        "NOT o.id = 1",
        "NOT o.id IN (1, 2)",
        "o.id = NULL",
        "o.id = 'one'",
        "o.id IN (1, 'one')",
        "o.id = 1 OR o.id = abs(-2)",
        "o.id = 1 OR o.id IN (2, 3)",
    ],
)
def test_a_condition_that_is_not_wholly_read_is_no_bound(condition):
    ast = _ast(f"SELECT * FROM orders o WHERE {condition}")
    assert extract_pk_bounds(ast, _orders_table(), [7, 9]) == []


@pytest.mark.parametrize(
    ("condition", "keys"),
    [
        ("o.id IN (1, NULL)", {1}),  # NULL is equal to no key
        ("o.id IN ($1, $2)", {7}),
        ("o.id = 1 OR o.id = NULL", {1}),
        ("o.id = '1'", {1}),  # text beside an integer is the integer it spells
        ("o.id IN (1, '2')", {1, 2}),
    ],
)
def test_a_key_is_named_by_the_values_the_source_holds(condition, keys):
    ast = _ast(f"SELECT * FROM orders o WHERE {condition}")
    (bound,) = extract_pk_bounds(ast, _orders_table(), [7, None])
    assert {type(v) for (v,) in bound.values} == {int}
    assert {v for (v,) in bound.values} == keys


_KEY = "o.id = 7"


@pytest.mark.parametrize(
    ("sql", "bound"),
    [
        ("orders o JOIN c ON c.x = o.x AND {key}", True),
        ("c JOIN orders o ON c.x = o.x AND {key}", True),
        ("orders o LEFT JOIN c ON c.x = o.x AND {key}", False),
        ("c LEFT JOIN orders o ON c.x = o.x AND {key}", True),
        ("orders o RIGHT JOIN c ON c.x = o.x AND {key}", True),
        ("c RIGHT JOIN orders o ON c.x = o.x AND {key}", False),
        ("orders o FULL JOIN c ON c.x = o.x AND {key}", False),
        ("c FULL JOIN orders o ON c.x = o.x AND {key}", False),
        ("orders o ANTI JOIN c ON c.x = o.x AND {key}", False),
        ("orders o SEMI JOIN c ON c.x = o.x AND {key}", True),
        ("orders o LEFT JOIN c ON c.x = o.x JOIN d ON d.x = c.x AND {key}", True),
        ("c ASOF JOIN orders o ON c.x >= o.x AND {key}", False),
        ("c ASOF JOIN orders o ON c.x >= o.x WHERE {key}", False),
        ("(orders o JOIN c ON c.x = o.x AND {key})", False),
        ("orders o LEFT JOIN c ON c.x = o.x WHERE {key}", True),
        ("c FULL JOIN orders o ON c.x = o.x WHERE {key}", True),
        ("(orders o LEFT JOIN c ON c.x = o.x) WHERE {key}", True),
        # the name a relation is read by is its only one
        ("orders o JOIN c orders ON c.x = o.x WHERE orders.id = 7", False),
        # an unqualified column may be another relation's
        ("orders o JOIN c ON c.x = o.x WHERE id = 7", False),
        ("orders o, (VALUES (7)) v(id) WHERE id = 7", False),
        # a condition of another query is not this one's
        ("orders o WHERE EXISTS (SELECT 1 FROM c WHERE {key})", False),
        ("(SELECT * FROM orders o) s WHERE s.id = 7", False),
        # every reference is read by its key, or the table is not
        ("orders o JOIN orders p ON p.x = o.x WHERE {key}", False),
        ("orders o JOIN orders p ON p.id = 7 WHERE {key}", True),
    ],
)
def test_a_condition_binds_the_side_its_join_may_drop(sql, bound):
    ast = _ast("SELECT * FROM " + sql.format(key=_KEY))
    found = extract_pk_bounds(ast, _orders_table())
    assert [b.values for b in found] == ([((7,),)] if bound else [])


@pytest.mark.parametrize(
    ("term", "binds"),
    [
        ("o.x IS NULL", False),
        ("o.x IS NOT NULL", True),
        ("o.x = 1 OR o.y IS NULL", False),
        ("(o.x = 1 AND o.y IS NULL)", True),
        ("NOT (o.x IS NOT NULL OR o.y = 1)", True),
        ("NOT (o.x IS NOT NULL)", False),
        ("NOT o.x = 1", True),
        ("NOT o.x IS NULL", True),
        ("o.x NOT LIKE 'a%'", True),
    ],
)
def test_a_condition_true_of_a_row_that_matched_none_does_not_bind_it(term, binds):
    """``c LEFT JOIN o .. WHERE o.x IS NULL`` answers the rows of ``c`` that match none: with the
    rows of ``o`` that hold a value not fetched, every row of ``c`` would."""
    left = _ast(f"SELECT * FROM c LEFT JOIN orders o ON o.x = c.x WHERE {term}")
    assert bool(scope_predicates(left.args["joins"][0].this)[1:]) is binds
    inner = _ast(f"SELECT * FROM c JOIN orders o ON o.x = c.x WHERE {term}")
    assert len(scope_predicates(inner.args["joins"][0].this)) == 2


#: Each node a filter is made of, as a statement writes it.
_WRITTEN = {
    exp.EQ: "x = 1",
    exp.NEQ: "x <> 1",
    exp.GT: "x > 1",
    exp.GTE: "x >= 1",
    exp.LT: "1 < x",
    exp.LTE: "x <= -1",
    exp.And: "x = 1 AND y = 2",
    exp.Or: "x = 1 OR y = 2",
    exp.Not: "NOT x = 1",
    exp.Paren: "(x = 1)",
    exp.In: "x IN (1, 2)",
    exp.Between: "x BETWEEN 2 AND 1",
    exp.Like: "x LIKE 'a%'",
    exp.Is: "x IS NULL",
    exp.Column: "x = 1",
}


def _fetched(asked: exp.Expr) -> str | None:
    """The text of the filter fetched for ``asked``, unquoted as it was written."""
    table = _Table("s", "public", "orders", [_Col("id", is_primary_key=True), _Col("x"), _Col("y")])
    bound = extract_filter_bound(table, "orders", [asked], sole_table=True)
    return None if bound is None else bound.predicate.replace('"', "")


def test_every_node_a_filter_is_made_of_is_walked():
    assert set(_WRITTEN) == set(_BOUND_NODES)


@pytest.mark.parametrize("node", _WRITTEN, ids=lambda n: n.__name__)
def test_a_filter_is_fetched_as_it_was_asked_with_every_flag_of_its_nodes(node):
    """Each argument sqlglot gives a node is carried to the source, or no filter is taken: one
    dropped would fetch other rows (``IS NOT NULL`` without its ``negate`` is ``IS NULL``)."""
    assert _fetched(_ast(_WRITTEN[node])) == _WRITTEN[node]
    for flag in node.arg_types:
        asked = _ast(_WRITTEN[node])
        flagged = asked.find(node)
        if flagged.args.get(flag):
            continue  # an operand, written above
        flagged.set(flag, exp.to_identifier("z") if flag in ("table", "db", "catalog") else True)
        fetched = _fetched(asked)
        if flag in _BOUND_NODES[node] and node is not exp.Column:
            assert fetched == asked.sql(dialect="postgres") != _WRITTEN[node]
        else:
            assert fetched is None or node is exp.Column and flag in ("db", "catalog")


@pytest.mark.parametrize(
    "asked",
    [
        "x IS NOT NULL",
        "x NOT LIKE 'a%'",
        "x BETWEEN SYMMETRIC 2 AND 1",
        "NOT x BETWEEN SYMMETRIC 2 AND 1",
        "NOT (x IS NOT NULL OR y NOT LIKE 'a%')",
        "NOT x IN (1, NULL)",
    ],
)
def test_the_forms_postgresql_writes_a_flag_by_are_fetched_as_asked(asked):
    assert _fetched(_ast(asked)) == asked


@pytest.mark.parametrize(
    "asked",
    ["x LIKE 'a!%' ESCAPE '!'", "x ILIKE 'a%'", "x IS NOT TRUE", "x IN (SELECT 1)", "x = y"],
)
def test_a_form_the_filter_does_not_read_is_no_filter(asked):
    assert _fetched(_ast(asked)) is None


_UUID = "6f1c0c9e-8a3e-4a9e-9d5b-000000000001"


@pytest.mark.parametrize(
    ("data_type", "value", "key"),
    [
        ("integer", "42", 42),
        ("bigint", " -42 ", -42),
        ("integer", Decimal("42.0"), 42),
        ("integer", 42.5, None),
        ("integer", "forty", None),
        ("integer", True, None),
        ("decimal(10,2)", 0.1, Decimal("0.1")),
        ("numeric", "0.10", Decimal("0.1")),
        ("numeric", "NaN", None),
        ("double precision", Decimal("0.1"), 0.1),
        ("real", 0.1, None),  # held less exactly than it is written
        ("varchar(20)", "42", "42"),
        ("character varying", "a ", "a "),
        ("text", 42, None),
        ("char(5)", "a", None),
        ("character(5)", "a", None),
        ("boolean", True, True),
        ("boolean", 1, None),
        ("uuid", _UUID.upper(), uuid.UUID(_UUID)),
        ("uuid", uuid.UUID(_UUID), uuid.UUID(_UUID)),
        ("uuid", "42", None),
        ("date", "2024-01-02", date(2024, 1, 2)),
        ("date", date(2024, 1, 2), date(2024, 1, 2)),
        ("date", datetime(2024, 1, 2), date(2024, 1, 2)),
        ("date", datetime(2024, 1, 2, 3), None),
        ("date", "January 2, 2024", None),
        ("timestamp", "2024-01-02", datetime(2024, 1, 2)),
        ("timestamp", "2024-01-02 03:04:05.123456", datetime(2024, 1, 2, 3, 4, 5, 123456)),
        ("timestamp", "2024-01-02 03:04:05.1234567", None),
        ("timestamp", "2024-01-02 03:04:05+00", None),
        ("timestamptz", "2024-01-02 03:04:05+00", datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)),
        ("timestamptz", "2024-01-02 03:04:05", None),
        ("bytea", b"a", None),
        ("hugeint", "42", 42),
        ("int64", "42", 42),
        # Types that are no text, and are compared by their source's own rule.
        ("uniqueidentifier", "42", None),
        ("citext", "a", None),
        ("inet", "10.0.0.1", None),
        ("money", "42.005", None),
        (None, 42, None),
    ],
)
def test_a_key_is_the_value_its_column_s_type_holds(data_type, value, key):
    found = key_value(value, data_type)
    assert (type(found), found) == (type(key), key)
    ast = _ast("SELECT * FROM orders WHERE id = $1")
    columns = [_Col("id", is_primary_key=True, data_type=data_type)]
    bounds = extract_pk_bounds(ast, {"orders": _Table("s", "public", "orders", columns)}, [value])
    assert [b.values for b in bounds] == ([] if key is None else [((key,),)])


def test_a_decimal_key_is_read_as_it_is_written():
    columns = [_Col("id", is_primary_key=True, data_type="numeric")]
    ast = _ast("SELECT * FROM orders WHERE id = 12345678901234567890.123456789")
    (bound,) = extract_pk_bounds(ast, {"orders": _Table("s", "public", "orders", columns)})
    assert bound.values == ((Decimal("12345678901234567890.123456789"),),)
