# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A nested list reads in the order its own order_by asks for, at every level and size (#406).

The rows a lateral join orders arrive at the statement in no order it promises, and its final sort
keeps none of them once it spills past work_mem. So the statement's ORDER BY ends with each ordered
level's row number, a list before those nested in it. The answers are read on PostgreSQL at its
smallest work_mem and on DuckDB, and compared with the same rows ordered here."""

# Requirements: REQ-202, REQ-2405

import random
import uuid

import duckdb
import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp
from graphql import parse, validate

from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.sql_selection import ROW_ID, without_row_ids
from provisa.transpiler.row_numbers import ROW_ORDER
from provisa.transpiler.transpile import transpile_to_trino
from tests import city_rows
from tests.unit.json_encoder.rows import serialize_rows

# --- The statement ---------------------------------------------------------------------------


def _root(query: str, **compiled):
    schema, ctx = city_rows.schema_and_context()
    document = parse(query)
    assert not validate(schema, document)
    (root,) = compile_query(document, ctx, **compiled)
    return root, make_semantic_sql(root.statement_tree.copy(), ctx)


def _final_order(tree: exp.Expr) -> list[str]:
    return [f"{o.this.table}.{o.this.name}" for o in tree.args["order"].expressions]


_SORTED = "(order_by: [{fare: desc}])"


def test_the_final_order_names_an_ordered_level_after_the_root():
    root, tree = _root(f"{{ zones {{ kind trips{_SORTED} {{ id }} }} }}")
    assert _final_order(tree) == ["t0.kind", f"t0.{ROW_ID}_t0", f"t1.{ROW_ORDER}_t1"]
    assert root.sql.count(f'ROW_NUMBER() OVER (ORDER BY "fare" DESC) AS "{ROW_ORDER}_t1"') == 1


def test_the_final_order_names_every_ordered_level_outermost_first():
    _, tree = _root(
        "{ zones { kind trips(order_by: [{id: asc}]) { id stops(order_by: [{place: asc}])"
        " { place } } signs(order_by: [{colour: asc}]) { colour } } }"
    )
    assert _final_order(tree)[2:] == [f"t{i}.{ROW_ORDER}_t{i}" for i in (1, 2, 3)]


def test_a_level_with_no_order_by_is_not_named():
    _, tree = _root("{ zones { kind trips(offset: 1) { id } } }")
    assert _final_order(tree) == ["t0.kind", f"t0.{ROW_ID}_t0"]
    _, tree = _root("{ zones { kind trips { id stops(order_by: [{place: asc}]) { place } } } }")
    assert _final_order(tree)[2:] == [f"t2.{ROW_ORDER}_t2"]


@pytest.mark.parametrize("compiled", [{"flat": True}, {"row_ids": False}])
@pytest.mark.parametrize("args", ["", "(distinct_on: [kind])"])
def test_a_statement_of_rows_is_ordered_too(compiled, args):
    """Where the rows are the answer they carry no identity, and are in the order asked for."""
    _, tree = _root(f"{{ zones{args} {{ kind trips{_SORTED} {{ id }} }} }}", **compiled)
    assert _final_order(tree) == ["t0.kind", f"t1.{ROW_ORDER}_t1"]
    assert tree.named_selects == ["kind", "trips__id"]


def test_a_landed_result_keeps_the_order():
    _, tree = _root(f"{{ zones {{ kind trips{_SORTED} {{ id }} }} }}")
    landed = without_row_ids(tree)
    assert ROW_ID not in landed.sql()
    assert _final_order(landed) == ["t0.kind", f"t1.{ROW_ORDER}_t1"]
    assert landed.named_selects == ["kind", "trips__id"]


def test_a_list_read_as_json_takes_no_order():
    """A field with an order_by, and each above one, is joined row by row: no JSON aggregate is
    asked for an order it would lose."""
    _, tree = _root(
        f"{{ zones {{ kind signs {{ colour }} trips{_SORTED} {{ id stops {{ place }} }} }} }}"
    )
    aggregates = list(tree.find_all(exp.JSONArrayAgg))
    assert len(aggregates) == 2
    read = [a.find_ancestor(exp.Select).find(exp.Table).name for a in aggregates]
    assert sorted(read) == ["signs", "stops"]
    assert _final_order(tree)[2:] == [f"t{t}.{ROW_ORDER}_t{t}" for t in (2,)]


def test_trino_orders_by_the_terms_the_number_stands_for():
    """Trino takes no window in a lateral join."""
    _, tree = _root(
        "{ zones { kind trips(order_by: [{fare: desc_nulls_last}, {id: asc}], limit: 5)"
        " { id } signs(order_by: [{colour: asc}]) { colour } } }"
    )
    read = sqlglot.parse_one(transpile_to_trino(tree, generated=True), read="trino")
    terms = [o.sql("trino").replace('"', "") for o in read.args["order"].expressions][2:]
    assert terms == ["t1.fare DESC NULLS LAST", "t1.id", "t2.colour"]
    assert not any(w.find_ancestor(exp.Lateral) for w in read.find_all(exp.Window))


# --- The answers -----------------------------------------------------------------------------

_TRIPS = 30_000


def _large_city() -> dict[str, list[tuple]]:
    """Zones 1 and 2 equal but for their id, with trips held in no order: most of zone 1, their
    fares with ties and nulls."""
    rng = random.Random(406)
    ids = list(range(1, _TRIPS + 1))
    rng.shuffle(ids)
    trips = [
        (i, 1 if i % 10 else 2, None if i % 7 == 0 else rng.randrange(500), i % 2 + 1) for i in ids
    ]
    stops = [(i, p) for i in range(1, _TRIPS + 1, 3) for p in (5, 1, 4, 2, 3)]
    rng.shuffle(stops)
    signs = [(z, c) for z in (1, 2) for c in range(300)]
    rng.shuffle(signs)
    return {
        "zones": [(2, 132, 82), (3, 5, 6), (1, 132, 82)],
        "trips": trips,
        "signs": signs,
        "drivers": [(1, 9), (2, 8)],
        "stops": stops,
    }


_CITY = _large_city()


@pytest.fixture(scope="module", params=["postgresql", "duckdb"])
def large_city(request):
    """Reads a statement on the engine holding the large city."""
    if request.param == "duckdb":
        with duckdb.connect() as duck:
            duck.execute("CREATE SCHEMA city")
            for name, columns in city_rows.TABLES.items():
                held = ", ".join(f"unnest(?::INTEGER[]) AS {c}" for c in columns)
                duck.execute(
                    f"CREATE TABLE city.{name} AS SELECT {held}",
                    [list(values) for values in zip(*_CITY[name])],
                )
            yield lambda tree, params: duck.execute(tree.sql("duckdb"), params).fetchall()
        return
    pg = request.getfixturevalue("embedded_postgres")
    database = f"nested_order_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(pg.dsn(), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {database}")  # pyright: ignore[reportArgumentType]
        with psycopg.connect(pg.dsn(), dbname=database, autocommit=True) as con:
            con.execute("CREATE SCHEMA city")
            for name, columns in city_rows.TABLES.items():
                held = ", ".join(f"{c} integer" for c in columns)
                con.execute(f"CREATE TABLE city.{name} ({held})")  # pyright: ignore[reportArgumentType]
                with con.cursor() as cur, cur.copy(f"COPY city.{name} FROM STDIN") as copy:  # pyright: ignore[reportArgumentType]
                    for row in _CITY[name]:
                        copy.write_row(row)
            con.execute("CREATE INDEX ON city.stops (trip_id)")
            con.execute("ANALYZE")
            con.execute("SET work_mem = '64kB'")

            def read(tree, params):
                cur = psycopg.RawCursor(con)
                cur.execute(tree.sql("postgres"), params)
                return cur.fetchall()

            yield read
        admin.execute(f"DROP DATABASE {database}")  # pyright: ignore[reportArgumentType]


def _answer(read, query: str) -> list[dict]:
    root, tree = _root(query)
    tree = sqlglot.parse_one(tree.sql(dialect="postgres"), read="postgres")
    rows = read(tree, root.params)
    return serialize_rows(rows, root.columns, root.root_field, root.result_limit)["data"][
        root.root_field
    ]


def _trips(zone: int) -> list[tuple]:
    return [t for t in _CITY["trips"] if t[1] == zone]


def _ids(zone: int) -> list[int]:
    return sorted(t[0] for t in _trips(zone))


_ZONES = "zones(order_by: [{id: asc}])"


def test_a_large_list_reads_in_its_order(large_city):
    got = _answer(large_city, f"{{ {_ZONES} {{ kind trips(order_by: [{{id: asc}}]) {{ id }} }} }}")
    assert [[t["id"] for t in z["trips"]] for z in got] == [_ids(1), _ids(2), []]


def test_a_large_list_s_limit_and_offset_keep_its_order(large_city):
    got = _answer(
        large_city,
        f"{{ {_ZONES} {{ kind trips(order_by: [{{id: desc}}], limit: 20000, offset: 100)"
        " { id } } }",
    )
    assert [[t["id"] for t in z["trips"]] for z in got] == [
        _ids(1)[::-1][100:20100],
        _ids(2)[::-1][100:20100],
        [],
    ]


@pytest.mark.parametrize(
    "direction, nulls_first, descending",
    [
        ("asc", False, False),
        ("desc", True, True),
        ("asc_nulls_first", True, False),
        ("desc_nulls_last", False, True),
    ],
)
def test_a_large_list_s_nulls_are_where_it_places_them(
    large_city, direction, nulls_first, descending
):
    got = _answer(
        large_city,
        f"{{ {_ZONES} {{ trips(order_by: [{{fare: {direction}}}, {{id: asc}}]) {{ id fare }} }} }}",
    )

    def key(trip):
        fare = trip[2]
        if fare is None:
            return (not nulls_first, 0, trip[0])
        return (nulls_first, -fare if descending else fare, trip[0])

    assert [[t["id"] for t in z["trips"]] for z in got] == [
        [t[0] for t in sorted(_trips(zone), key=key)] for zone in (1, 2, 3)
    ]


def test_tied_rows_are_all_read_in_order(large_city):
    (zone, *_) = _answer(
        large_city, f"{{ {_ZONES} {{ trips(order_by: [{{fare: asc}}]) {{ id fare }} }} }}"
    )
    fares = [t["fare"] for t in zone["trips"]]
    assert fares == sorted(fares, key=lambda f: (f is None, f))
    assert sorted(t["id"] for t in zone["trips"]) == _ids(1)


def test_distinct_rows_read_in_their_order(large_city):
    got = _answer(
        large_city,
        f"{{ {_ZONES} {{ trips(distinct_on: [fare], order_by: [{{fare: desc}}, {{id: asc}}])"
        " { id fare } } }",
    )
    for zone, answered in zip((1, 2), got):
        first: dict = {}
        for trip in sorted(_trips(zone)):
            first.setdefault(trip[2], trip[0])
        assert [(t["fare"], t["id"]) for t in answered["trips"]] == sorted(
            first.items(), key=lambda kept: (kept[0] is not None, -(kept[0] or 0))
        )


def test_lists_side_by_side_each_keep_their_order(large_city):
    got = _answer(
        large_city,
        f"{{ {_ZONES} {{ trips(order_by: [{{id: desc}}], limit: 100) {{ id }}"
        " signs(order_by: [{colour: desc}]) { colour } } }",
    )
    for zone, answered in zip((1, 2), got):
        assert [t["id"] for t in answered["trips"]] == _ids(zone)[::-1][:100]
        assert [s["colour"] for s in answered["signs"]] == list(range(299, -1, -1))


def test_a_list_three_levels_deep_is_in_order_at_each(large_city):
    got = _answer(
        large_city,
        f"{{ {_ZONES} {{ trips(order_by: [{{fare: desc}}, {{id: desc}}], limit: 6000) {{ id"
        " stops(order_by: [{place: desc}]) { place } } } }",
    )

    def key(trip):
        return (trip[2] is not None, -(trip[2] or 0), -trip[0])

    for zone, answered in zip((1, 2), got):
        want = [t[0] for t in sorted(_trips(zone), key=key)[:6000]]
        assert [t["id"] for t in answered["trips"]] == want
        assert all(
            [s["place"] for s in t["stops"]] == ([5, 4, 3, 2, 1] if t["id"] % 3 == 1 else [])
            for t in answered["trips"]
        )


def test_an_ordered_list_below_an_unordered_one_is_in_order(large_city):
    got = _answer(
        large_city,
        f"{{ {_ZONES} {{ trips {{ id stops(order_by: [{{place: asc}}]) {{ place }} }} }} }}",
    )
    assert sorted(t["id"] for t in got[0]["trips"]) == _ids(1)
    assert all(
        [s["place"] for s in t["stops"]] == ([1, 2, 3, 4, 5] if t["id"] % 3 == 1 else [])
        for t in got[0]["trips"]
    )


def test_a_list_below_a_to_one_is_in_order(large_city):
    got = _answer(
        large_city,
        "{ trips(order_by: [{id: asc}], limit: 3) { id zone { kind signs(order_by:"
        " [{colour: desc}]) { colour } } } }",
    )
    assert [t["id"] for t in got] == [1, 2, 3]
    for trip in got:
        assert [s["colour"] for s in trip["zone"]["signs"]] == list(range(299, -1, -1))
