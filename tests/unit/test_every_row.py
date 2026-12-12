# Copyright (c) 2026 Kenneth Stott
# Canary: 261cf70d-51c7-40b4-8974-e910d9267dcd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A read answers every row (REQ-2405): rows equal in every selected column stay as many rows,
whether a root's or a relationship's, and only ``distinct_on`` drops any. Each query is compiled,
run on DuckDB and written by the encoder. No table here has a primary key."""

# Requirements: REQ-2405

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp
from graphql import parse, validate

from provisa.api.data.endpoint_helpers import _format_response
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.sql_selection import ROW_ID, without_row_ids
from provisa.executor.result import QueryResult
from tests import city_rows
from tests.unit.json_encoder.rows import serialize_rows


@pytest.fixture
def city():
    schema, ctx = city_rows.schema_and_context()
    con = duckdb.connect()
    con.execute("CREATE SCHEMA city")
    for name, cols in city_rows.TABLES.items():
        con.execute(f"CREATE TABLE city.{name} ({', '.join(f'{c} INTEGER' for c in cols)})")
        con.executemany(
            f"INSERT INTO city.{name} VALUES ({', '.join('?' for _ in cols)})", city_rows.ROWS[name]
        )
    return schema, ctx, con


def _read(city, query: str, *, landed: bool = False, **compiled):
    schema, ctx, con = city
    document = parse(query)
    assert not validate(schema, document)
    (root,) = compile_query(document, ctx, **compiled)
    tree = make_semantic_sql(root.statement_tree.copy(), ctx)
    if landed:
        tree = without_row_ids(tree)
    tree = sqlglot.parse_one(tree.sql(dialect="postgres"), read="postgres")
    for agg in list(tree.find_all(exp.JSONArrayAgg)):
        # DuckDB names PostgreSQL's json_agg json_group_array.
        agg.replace(exp.Anonymous(this="json_group_array", expressions=[agg.this]))
    return root, con.execute(tree.sql(dialect="duckdb"), root.params).fetchall()


def _answer(city, query: str) -> list[dict]:
    root, rows = _read(city, query)
    return serialize_rows(rows, root.columns, root.root_field, root.result_limit)["data"][
        root.root_field
    ]


def _values(objects, *names):
    return sorted((tuple(o[n] for n in names) for o in objects), key=repr)


def test_equal_rows_are_every_row(city):
    got = _answer(city, "{ zones { kind area } }")
    assert _values(got, "kind", "area") == [(132, 82), (132, 82), (5, 6)]


def test_two_parents_of_equal_values_stay_two(city):
    """The shape of the reported read: a relationship in an order, under a limit."""
    got = _answer(
        city, "{ zones(order_by: [{id: asc}]) { kind area trips(order_by: [{id: asc}]) { id } } }"
    )
    assert got == [
        {"kind": 132, "area": 82, "trips": [{"id": 10}, {"id": 11}, {"id": 12}]},
        {"kind": 132, "area": 82, "trips": [{"id": 13}]},
        {"kind": 5, "area": 6, "trips": []},
    ]


@pytest.mark.parametrize(
    "args", ["", "(order_by: [{id: asc}])", "(order_by: [{id: asc}], limit: 9)"]
)
def test_two_children_of_equal_values_stay_two(city, args):
    """Zone 1's third trip is null in every selected column and is still its trip."""
    got = _answer(city, f"{{ zones(order_by: [{{id: asc}}]) {{ id trips{args} {{ fare }} }} }}")
    assert [(z["id"], _values(z["trips"], "fare")) for z in got] == [
        (1, [(7,), (7,), (None,)]),
        (2, [(7,)]),
        (3, []),
    ]


def test_relationships_side_by_side_do_not_repeat_each_other(city):
    got = _answer(
        city,
        "{ zones(order_by: [{id: asc}]) { kind trips(order_by: [{id: asc}]) { fare }"
        " signs(order_by: [{colour: asc}]) { colour } } }",
    )
    assert [(_values(z["trips"], "fare"), _values(z["signs"], "colour")) for z in got] == [
        ([(7,), (7,), (None,)], [(4,), (4,)]),
        ([(7,)], [(4,)]),
        ([], []),
    ]


def test_a_relationship_below_a_relationship_keeps_every_row_of_both(city):
    got = _answer(
        city,
        "{ zones(order_by: [{id: asc}]) { kind trips(order_by: [{id: asc}]) { fare"
        " stops(order_by: [{place: asc}]) { place } } } }",
    )
    assert [[(t["fare"], len(t["stops"])) for t in z["trips"]] for z in got] == [
        [(7, 2), (7, 1), (None, 0)],
        [(7, 0)],
        [],
    ]


def test_a_relationship_is_a_list_where_no_column_of_it_is_selected(city):
    got = _answer(
        city,
        "{ zones(order_by: [{id: asc}]) { trips(order_by: [{id: asc}]) {"
        " stops(order_by: [{place: asc}]) { place } } } }",
    )
    assert [[len(t["stops"]) for t in z["trips"]] for z in got] == [[2, 1, 0], [0], []]


def test_a_to_one_beside_a_list_keeps_equal_roots(city):
    got = _answer(
        city,
        "{ trips(order_by: [{id: asc}]) { fare driver { grade } stops(order_by: [{place: asc}])"
        " { place } } }",
    )
    assert [(t["fare"], t["driver"], len(t["stops"])) for t in got] == [
        (7, {"grade": 9}, 2),
        (7, {"grade": 9}, 1),
        (None, None, 0),
        (7, {"grade": 9}, 0),
    ]


def test_a_limit_counts_the_rows_answered(city):
    got = _answer(
        city,
        "{ zones(order_by: [{id: asc}], limit: 2) { kind trips(order_by: [{id: asc}], limit: 2)"
        " { fare } } }",
    )
    assert got == [
        {"kind": 132, "trips": [{"fare": 7}, {"fare": 7}]},
        {"kind": 132, "trips": [{"fare": 7}]},
    ]


def test_distinct_on_is_distinct(city):
    got = _answer(city, "{ zones(distinct_on: [kind]) { kind area } }")
    assert _values(got, "kind", "area") == [(132, 82), (5, 6)]


def test_distinct_on_keeps_each_chosen_row_s_relationship_whole(city):
    got = _answer(
        city,
        "{ zones(distinct_on: [kind], order_by: [{kind: asc}, {id: asc}]) { kind"
        " trips(order_by: [{id: asc}]) { fare } } }",
    )
    assert got == [
        {"kind": 5, "trips": []},
        {"kind": 132, "trips": [{"fare": 7}, {"fare": 7}, {"fare": None}]},
    ]


def test_distinct_on_a_relationship_is_distinct(city):
    got = _answer(
        city, "{ zones(order_by: [{id: asc}]) { id trips(distinct_on: [fare]) { fare } } }"
    )
    assert [_values(z["trips"], "fare") for z in got] == [[(7,), (None,)], [(7,)], []]


_NESTED = "{ zones(order_by: [{id: asc}]) { kind trips(order_by: [{id: asc}]) { fare } } }"


def test_no_row_identity_reaches_an_answer_of_rows(city):
    """A file holds the statement's rows, so it holds no row identity; a client that asks for the
    rows themselves gets a statement that carries none."""
    root, rows = _read(city, _NESTED)
    assert [c.row_id for c in root.columns] == [None, None, "row", "number"]
    csv = _format_response(
        QueryResult(rows=rows, column_names=[c.field_name for c in root.columns]),
        root.columns,
        root.root_field,
        "csv",
    )
    assert bytes(csv.body).decode().split() == [
        "kind,trips.fare", "132,7", "132,7", "132,", "132,7", "5,",
    ]  # fmt: skip
    plain, plain_rows = _read(city, _NESTED, row_ids=False)
    assert ROW_ID not in plain.sql
    assert [c.row_id for c in plain.columns] == [None, None]
    _, landed = _read(city, _NESTED, landed=True)
    assert sorted(landed, key=repr) == sorted(plain_rows, key=repr)
    assert sorted(landed, key=repr) == sorted((r[:2] for r in rows), key=repr)
