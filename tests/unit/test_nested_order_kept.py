# Copyright (c) 2026 Kenneth Stott
# Canary: 60974dde-8266-4f0b-a092-c44b14e19859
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
level's own terms, a list's before those of the lists nested in it, and it is the one sort of the
joined rows. The answers are read on PostgreSQL at its smallest work_mem and on DuckDB, and compared
with the same rows ordered here."""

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


def _terms(ordered: exp.Expr, dialect: str = "postgres") -> list[str]:
    terms = [o.sql(dialect).replace('"', "") for o in ordered.args["order"].expressions]
    return [t.removesuffix(" ASC") for t in terms]


_SORTED = "(order_by: [{fare: desc}])"


def _list_order(tree: exp.Expr, read: str) -> list[str]:
    """The terms the rows of ``read`` (``t1_read``) are numbered by; its list is in the order of
    the numbers."""
    (join,) = [j for j in tree.find_all(exp.Join) if j.this.alias == read]
    grouped = join.this.this
    listed = grouped.expressions[-1].unalias()
    assert isinstance(listed, exp.JSONArrayAgg)
    assert [o.sql("postgres") for o in listed.this.expressions] == ['"_rows"."_row" ASC']
    (number,) = [e for e in grouped.args["from_"].this.this.expressions if e.alias == "_row"]
    return _terms(number.this)


def test_a_list_is_put_in_its_order_by_its_own_read():
    """REQ-2404: each list is one value of its root, ordered in its read; the statement's rows are
    the roots, so the statement sorts nothing for the list."""
    root, tree = _root(f"{{ zones {{ kind trips{_SORTED} {{ id }} }} }}")
    assert _list_order(tree, "t1_read") == ["t1.fare DESC"]
    assert "order" not in tree.args
    assert ROW_ID not in root.sql


def test_the_roots_are_in_the_order_asked_for():
    root, tree = _root(
        f"{{ zones(order_by: [{{kind: desc}}], limit: 2) {{ id trips{_SORTED} {{ id }} }} }}"
    )
    assert _terms(tree) == ["t0.kind DESC"]
    assert _list_order(tree, "t1_read") == ["t1.fare DESC"]
    assert root.params == [2]


def test_every_ordered_level_is_in_its_own_order():
    _, tree = _root(
        "{ zones { kind trips(order_by: [{id: asc}]) { id stops(order_by: [{place: asc}])"
        " { place } } signs(order_by: [{colour: asc}]) { colour } } }"
    )
    assert _list_order(tree, "t1_read") == ["t1.id"]
    assert _list_order(tree, "t2_read") == ["t2.place"]
    assert _list_order(tree, "t3_read") == ["t3.colour"]


@pytest.mark.parametrize("chosen", ["limit: 5", "offset: 5", "distinct_on: [fare]"])
def test_a_list_s_order_is_the_one_its_rows_are_chosen_by(chosen):
    _, tree = _root(f"{{ zones {{ kind trips(order_by: [{{fare: desc}}], {chosen}) {{ id }} }} }}")
    assert _list_order(tree, "t1_read") == ["t1.fare DESC"]


def test_a_list_with_no_order_by_is_not_sorted():
    _, tree = _root("{ zones { kind trips(offset: 1) { id } } }")
    assert not list(tree.find_all(exp.Order))
    _, tree = _root("{ zones { kind trips { id stops(order_by: [{place: asc}]) { place } } } }")
    assert _list_order(tree, "t2_read") == ["t2.place"]
    assert len([a for a in tree.find_all(exp.JSONArrayAgg) if isinstance(a.this, exp.Order)]) == 1


@pytest.mark.parametrize("args", ["", "(distinct_on: [kind])"])
def test_a_statement_of_rows_is_ordered_too(args):
    """Where the rows are the answer they carry no identity, and are in the order asked for."""
    _, tree = _root(f"{{ zones{args} {{ kind trips{_SORTED} {{ id }} }} }}", flat=True)
    assert _terms(tree) == ["t0.kind", "t1.fare DESC"]
    assert tree.named_selects == ["kind", "trips__id"]


def test_a_landed_result_keeps_the_order():
    _, tree = _root(f"{{ zones(order_by: [{{id: asc}}]) {{ kind trips{_SORTED} {{ id }} }} }}")
    landed = without_row_ids(tree)
    assert _terms(landed) == _terms(tree) == ["t0.id"]
    assert _list_order(landed, "t1_read") == ["t1.fare DESC"]
    assert landed.named_selects == ["kind", "trips"]


def test_trino_orders_by_the_same_terms():
    """Trino's lists are numbered by the terms, and joined with no lateral, which it would refuse
    a window in."""
    _, tree = _root(
        "{ zones { kind trips(order_by: [{fare: desc_nulls_last}, {id: asc}], limit: 5)"
        " { id } signs(order_by: [{colour: asc}]) { colour } } }"
    )
    read = sqlglot.parse_one(transpile_to_trino(tree, generated=True), read="trino")
    numbered = [w for w in read.find_all(exp.Window) if isinstance(w.this, exp.RowNumber)]
    assert sorted(
        [t.removesuffix(" NULLS LAST") for t in _terms(w, "trino")] for w in numbered
    ) == [
        ["t1.fare DESC", "t1.id"],
        ["t2.colour"],
    ]
    assert not list(read.find_all(exp.Lateral))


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


@pytest.fixture(scope="module")
def postgres_city(embedded_postgres):
    """A connection to a PostgreSQL database holding the large city."""
    pg = embedded_postgres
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
            yield con
        admin.execute(f"DROP DATABASE {database}")  # pyright: ignore[reportArgumentType]


@pytest.fixture(params=["postgresql", "duckdb"])
def large_city(request):
    """Reads a statement on the engine holding the large city."""
    if request.param == "duckdb":
        duck = request.getfixturevalue("duckdb_city")
        return lambda tree, params: duck.execute(city_rows.on_duckdb(tree), params).fetchall()
    con = request.getfixturevalue("postgres_city")

    def read(tree, params):
        cur = psycopg.RawCursor(con)
        cur.execute(city_rows.on_postgres(tree), params)
        return cur.fetchall()

    return read


@pytest.fixture(scope="module")
def duckdb_city():
    with duckdb.connect() as duck:
        duck.execute("CREATE SCHEMA city")
        for name, columns in city_rows.TABLES.items():
            held = ", ".join(f"unnest(?::INTEGER[]) AS {c}" for c in columns)
            duck.execute(
                f"CREATE TABLE city.{name} AS SELECT {held}",
                [list(values) for values in zip(*_CITY[name])],
            )
        yield duck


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


# --- The work PostgreSQL does -----------------------------------------------------------------


def _plan(con, query: str) -> list[dict]:
    """The nodes of the plan PostgreSQL ran for ``query``, each with the rows it made in all."""
    root, tree = _root(query)
    cur = psycopg.RawCursor(con)
    cur.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {city_rows.on_postgres(tree)}", root.params)
    ((((plan,)),),) = cur.fetchall()
    waiting, nodes = [plan["Plan"]], []
    while waiting:
        node = waiting.pop(0)
        nodes.append({**node, "made": node["Actual Rows"] * node["Actual Loops"]})
        waiting += node.get("Plans", [])
    return nodes


def _sorts(nodes: list[dict]) -> list[dict]:
    return [n for n in nodes if "Sort" in n["Node Type"]]


@pytest.mark.parametrize("limit", ["", ", limit: 100000"])
def test_rows_an_index_gives_in_their_order_are_not_sorted(postgres_city, limit):
    with postgres_city.transaction(force_rollback=True):
        postgres_city.execute("CREATE INDEX ON city.trips (zone_id, id)")
        postgres_city.execute("CREATE INDEX ON city.zones (id)")
        postgres_city.execute("SET LOCAL enable_bitmapscan = off")
        nodes = _plan(
            postgres_city,
            f"{{ zones(where: {{id: {{eq: 2}}}}) {{ id trips(order_by: [{{id: asc}}]{limit})"
            " { id fare } } }",
        )
    assert max(n["made"] for n in nodes) == len(_ids(2))
    assert _sorts(nodes) == []


@pytest.mark.parametrize("limit, kept", [("", 30), (", limit: 100", 30), (", limit: 3", 3)])
def test_many_parents_rows_are_read_a_parent_at_a_time(postgres_city, limit, kept):
    """An index on the parent's key and the order gives each parent its rows in order, and no more
    of them than the list keeps: nothing but the roots is sorted."""
    with postgres_city.transaction(force_rollback=True):
        postgres_city.execute("TRUNCATE city.zones, city.trips")
        postgres_city.execute(
            "INSERT INTO city.zones SELECT i, i % 5, i FROM generate_series(1, 1000) i"
        )
        postgres_city.execute(
            "INSERT INTO city.trips SELECT i, i % 1000 + 1, i % 500, 1"
            f" FROM generate_series(1, {_TRIPS}) i ORDER BY i % 977"
        )
        postgres_city.execute("CREATE INDEX ON city.trips (zone_id, id)")
        postgres_city.execute("ANALYZE city.zones, city.trips")
        postgres_city.execute("SET LOCAL enable_bitmapscan = off")
        nodes = _plan(
            postgres_city,
            f"{{ zones(order_by: [{{id: asc}}], limit: 1000) {{ id trips(order_by: [{{id: asc}}]"
            f"{limit}) {{ id fare }} }} }}",
        )
    assert max(n["made"] for n in nodes) == 1000 * kept
    assert all(n["made"] <= 1000 for n in _sorts(nodes)), nodes


@pytest.mark.parametrize("args", ["", "(order_by: [{id: asc}])", "(limit: 20000)"])
def test_lists_side_by_side_never_multiply_one_another(postgres_city, args):
    """REQ-2404: two lists of a root cost their rows' sum, never their product."""
    nodes = _plan(
        postgres_city,
        f"{{ {_ZONES} {{ kind trips{args} {{ id }} signs(order_by: [{{colour: asc}}])"
        " { colour } } }",
    )
    scanned = len(_CITY["zones"]) * (len(_CITY["trips"]) + len(_CITY["signs"]))
    assert sum(n["made"] for n in nodes if "Scan" not in n["Node Type"]) <= 4 * scanned
    for node in nodes:
        assert node["made"] <= len(_CITY["trips"]), node


def test_a_to_one_reads_its_one_row_of_each_parent(postgres_city):
    """The row a to-one answers is read by its key, not numbered among every row of its table."""
    with postgres_city.transaction(force_rollback=True):
        postgres_city.execute("CREATE INDEX ON city.zones (id)")
        postgres_city.execute("SET LOCAL enable_seqscan = off")
        nodes = _plan(postgres_city, "{ trips(limit: 500) { id zone { kind } } }")
    assert max(n["made"] for n in nodes) <= 500
    assert "WindowAgg" not in {n["Node Type"] for n in nodes}
