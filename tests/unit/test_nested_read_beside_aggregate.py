# Copyright (c) 2026 Kenneth Stott
# Canary: 3e7d15c9-60fb-4a82-9d3e-b84f2c71a06d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An aggregate beside ``nodes`` whose rows hold relationship fields (#422, REQ-196, REQ-2404).

A role's row limit numbers the rows a list beside another aggregate holds (``list_cap``), in a
derived table that reads every column of the relationship's read, its join key among them. Each
query is compiled, governed for a role and sent as PostgreSQL, the PostgreSQL engine and DuckDB
each take it, and answers the rows counted here from the city's own."""

# Requirements: REQ-196, REQ-2404, REQ-005

import json
import uuid

import duckdb
import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp
from graphql import parse, validate

from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.stage2 import GovernanceContext, governed_tree
from provisa.executor import json_encoders as je
from provisa.executor.drivers import postgresql as pgd
from provisa.security.masking import MaskingRule, MaskType
from tests import city_rows
from tests.nested_forms import city

CITY = city(60)
_IDS = {name: i for i, name in enumerate(city_rows.TABLES, 1)}


def _role(name: str) -> GovernanceContext:
    """``open`` reads every row; ``narrowed`` is ruled (trips of a fare, drivers but the second)
    and reads each zone's kind and each driver's grade masked, as null. Both hold the default limit.
    ``sampled`` has no limit of a list, and one of the statement's rows."""
    gov = GovernanceContext()
    gov.table_map = {
        n: i for table, i in _IDS.items() for n in (table, f"city.{table}", f"public.{table}")
    }
    gov.all_columns = {
        _IDS[t]: [(c, "integer") for c in columns] for t, columns in city_rows.TABLES.items()
    }
    if name == "sampled":
        gov.sample_size = 5
    else:
        gov.limit_ceiling = 10_000
    if name == "narrowed":
        gov.rls_rules = {_IDS["trips"]: "fare >= 1", _IDS["drivers"]: "id <> 2"}
        mask = MaskingRule(mask_type=MaskType.constant, value=None)
        gov.masking_rules = {
            (_IDS["zones"], "kind"): (mask, "integer"),
            (_IDS["drivers"], "grade"): (mask, "integer"),
        }
    return gov


def _governed(query: str, role: str) -> tuple:
    schema, ctx = city_rows.schema_and_context()
    document = parse(query)
    refused = validate(schema, document)
    assert not refused, refused
    (root,) = compile_query(document, ctx)
    tree = make_semantic_sql(root.statement_tree.copy(), ctx)
    return root, governed_tree(tree, _role(role), params=root.params)


@pytest.fixture(scope="module")
def duck():
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA city")
        for name, columns in city_rows.TABLES.items():
            con.execute(f"CREATE TABLE city.{name} ({', '.join(f'{c} INTEGER' for c in columns)})")
            con.executemany(
                f"INSERT INTO city.{name} VALUES ({', '.join('?' for _ in columns)})", CITY[name]
            )
        yield lambda tree, params: con.execute(city_rows.on_duckdb(tree), params).fetchall()


@pytest.fixture(scope="module")
def _city_on_postgres(embedded_postgres):
    name = f"beside_aggregate_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        with psycopg.connect(embedded_postgres.dsn(), dbname=name, autocommit=True) as con:
            pgd._configure(con)  # its json as the text PostgreSQL wrote
            con.execute("CREATE SCHEMA city")
            for table, columns in city_rows.TABLES.items():
                held = ", ".join(f"{c} integer" for c in columns)
                con.execute(f"CREATE TABLE city.{table} ({held})")  # pyright: ignore[reportArgumentType]
                with con.cursor() as cur:
                    cur.executemany(
                        f"INSERT INTO city.{table} VALUES ({', '.join('%s' for _ in columns)})",  # pyright: ignore[reportArgumentType]
                        CITY[table],
                    )
            yield con
        admin.execute(f"DROP DATABASE {name}")  # pyright: ignore[reportArgumentType]


def _reader(con, written):
    def read(tree, params):
        cur = psycopg.RawCursor(con)
        cur.execute(written(tree), params)
        return cur.fetchall()

    return read


@pytest.fixture(scope="module")
def postgres(_city_on_postgres):
    return _reader(_city_on_postgres, city_rows.on_postgres)


@pytest.fixture(scope="module")
def unindexed(_city_on_postgres):
    return _reader(_city_on_postgres, city_rows.unindexed)


def _on_the_engine(tree: exp.Expr) -> str:
    """As the PostgreSQL engine is sent it: each row the compiler's JSON object."""
    return city_rows.on_postgres(tree, product="pg")


@pytest.fixture(scope="module")
def engine(_city_on_postgres):
    return _reader(_city_on_postgres, _on_the_engine)


def _answer(read, query: str, role: str) -> dict:
    root, tree = _governed(query, role)
    batches = je._encoders().RowBatches([read(tree, root.params)], None)
    assert root.agg_alias is not None
    return json.loads(je.graphql_aggregate(batches, root.columns, root.agg_alias, "postgres"))


# --- What the city's rows say -------------------------------------------------------------------


def _trips(role: str) -> list[dict]:
    trips = [dict(zip(city_rows.TABLES["trips"], t)) for t in CITY["trips"]]
    return [t for t in trips if role != "narrowed" or (t["fare"] or 0) >= 1]


def _driver(role: str, trip: dict) -> dict | None:
    for number, grade in CITY["drivers"]:
        if number == trip["driver_id"] and (role != "narrowed" or number != 2):
            return {"id": number, "grade": None if role == "narrowed" else grade}
    return None


def _stops(trip: dict) -> list[dict]:
    held = [p for t, p in CITY["stops"] if t == trip["id"]]
    return [{"place": p} for p in sorted(held, reverse=True)]


def _zones(role: str) -> list[dict]:
    return [
        {"id": i, "kind": None if role == "narrowed" else kind, "area": area}
        for i, kind, area in CITY["zones"]
    ]


def _zone_trips(role: str, zone: int) -> list[dict]:
    held = [t for t in _trips(role) if t["zone_id"] == zone]
    return sorted(held, key=lambda t: t["id"])


def _signs(zone: int) -> list[dict]:
    return [{"colour": c} for c in sorted(c for z, c in CITY["signs"] if z == zone)]


def _nodes(answer: dict) -> list[dict]:
    """``nodes`` by id: the field gives its rows in no order."""
    return sorted(answer["nodes"], key=lambda n: n["id"])


ENGINES = ["postgres", "unindexed", "engine", "duck"]
ROLES = ["open", "narrowed"]
_LIST = "trips(order_by: [{id: asc}]) { id }"


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("engine_name", ENGINES)
@pytest.mark.parametrize(
    "asked, said",
    [
        ("count", lambda ids, areas: {"count": len(ids)}),
        ("sum { area }", lambda ids, areas: {"sum": {"area": sum(areas)}}),
        ("min { id }", lambda ids, areas: {"min": {"id": min(ids)}}),
        ("max { id }", lambda ids, areas: {"max": {"id": max(ids)}}),
        (
            "count sum { id } max { area }",
            lambda ids, areas: {
                "count": len(ids),
                "sum": {"id": sum(ids)},
                "max": {"area": max(areas)},
            },
        ),
    ],
)
@pytest.mark.parametrize("where", ["", "(where: {area: {gt: 0}})"])
def test_an_aggregate_beside_nodes_of_a_list(request, engine_name, role, asked, said, where):
    read = request.getfixturevalue(engine_name)
    got = _answer(
        read,
        f"{{ zonesAggregate{where} {{ aggregate {{ {asked} }} nodes {{ id {_LIST} }} }} }}",
        role,
    )
    zones = [z for z in _zones(role) if not where or z["area"] > 0]
    assert got["aggregate"] == said([z["id"] for z in zones], [z["area"] for z in zones])
    assert _nodes(got) == sorted(
        (
            {"id": z["id"], "trips": [{"id": t["id"]} for t in _zone_trips(role, z["id"])]}
            for z in zones
        ),
        key=lambda n: n["id"],
    )


#: A field of a zone, and what it reads of a role's rows.
FIELDS = {
    "every row, in no order": ("trips { id }", None),
    "a filter": (
        "trips(where: {fare: {gt: 2}}, order_by: [{id: asc}]) { id }",
        lambda trips: [t for t in trips if (t["fare"] or 0) > 2],
    ),
    "an order and a limit": (
        "trips(order_by: [{id: desc}], limit: 2) { id }",
        lambda trips: trips[::-1][:2],
    ),
    "a page": (
        "trips(order_by: [{id: asc}], limit: 1, offset: 1) { id }",
        lambda trips: trips[1:2],
    ),
    "a limit of none": ("trips(order_by: [{id: asc}], limit: 0) { id }", lambda trips: []),
}


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("engine_name", ENGINES)
@pytest.mark.parametrize("case", list(FIELDS))
def test_a_count_beside_a_list_of_each_argument(request, engine_name, role, case):
    field, kept = FIELDS[case]
    got = _answer(
        request.getfixturevalue(engine_name),
        f"{{ zonesAggregate {{ aggregate {{ count }} nodes {{ id kind {field} }} }} }}",
        role,
    )
    assert got["aggregate"] == {"count": 40}
    zones = {z["id"]: z["kind"] for z in _zones(role)}
    assert {n["id"]: n["kind"] for n in got["nodes"]} == zones
    for node in got["nodes"]:
        held = _zone_trips(role, node["id"])
        if kept is None:
            assert sorted(t["id"] for t in node["trips"]) == [t["id"] for t in held]
        else:
            assert [t["id"] for t in node["trips"]] == [t["id"] for t in kept(held)]


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("engine_name", ENGINES)
def test_a_count_beside_two_lists_and_a_list_in_a_list(request, engine_name, role):
    got = _answer(
        request.getfixturevalue(engine_name),
        "{ zonesAggregate { aggregate { count } nodes { id signs(order_by: [{colour: asc}])"
        " { colour } trips(order_by: [{id: asc}]) { id driver { id grade }"
        " stops(order_by: [{place: desc}]) { place } } } } }",
        role,
    )
    assert got["aggregate"] == {"count": 40}
    assert _nodes(got) == [
        {
            "id": zone,
            "signs": _signs(zone),
            "trips": [
                {"id": t["id"], "driver": _driver(role, t), "stops": _stops(t)}
                for t in _zone_trips(role, zone)
            ],
        }
        for zone in range(1, 41)
    ]


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("engine_name", ENGINES)
def test_a_count_beside_an_object(request, engine_name, role):
    got = _answer(
        request.getfixturevalue(engine_name),
        "{ tripsAggregate { aggregate { count } nodes { id driver { id grade } } } }",
        role,
    )
    trips = sorted(_trips(role), key=lambda t: t["id"])
    assert got["aggregate"] == {"count": len(trips)}
    assert _nodes(got) == [{"id": t["id"], "driver": _driver(role, t)} for t in trips]


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("engine_name", ENGINES)
def test_each_group_s_aggregates_beside_its_nodes_of_a_list(request, engine_name, role):
    query = (
        "{ zonesGroupBy(by: [area], where: {id: {gt: 4}}, order_by: {groupKey: {area: desc}}) { groupKey"
        f" aggregate {{ count sum {{ id }} max {{ id }} }} nodes {{ id {_LIST} }} }} }}"
    )
    root, tree = _governed(query, role)
    rows = request.getfixturevalue(engine_name)(tree, root.params)
    zones = [z for z in _zones(role) if z["id"] > 4]
    assert [r[0] for r in rows] == [2, 1, 0]
    for area, count, total, most, nodes in rows:
        ids = sorted(z["id"] for z in zones if z["area"] == area)
        assert (count, total, most) == (len(ids), sum(ids), max(ids))
        held = json.loads(nodes) if isinstance(nodes, (str, bytes)) else nodes
        assert sorted(held, key=lambda n: n["id"]) == [
            {"id": i, "trips": [{"id": t["id"]} for t in _zone_trips(role, i)]} for i in ids
        ]


@pytest.mark.parametrize("engine_name", ENGINES)
def test_a_limit_of_the_answer_s_rows_counts_every_row(request, engine_name):
    """A role whose rows are sampled: the statement's limit is of its one row, not of those it
    counts."""
    got = _answer(
        request.getfixturevalue(engine_name),
        f"{{ zonesAggregate {{ aggregate {{ count }} nodes {{ id {_LIST} }} }} }}",
        "sampled",
    )
    assert got["aggregate"] == {"count": 40}
    assert len(got["nodes"]) == 40


@pytest.mark.parametrize("engine_name", ENGINES)
def test_a_distinct_count_beside_nodes_of_a_list(request, engine_name):
    """REQ-1319: the count of a column's distinct values is a metric's, which names the column
    bare as it was registered."""
    schema, ctx = city_rows.schema_and_context()
    document = parse(f"{{ zonesAggregate {{ aggregate {{ count }} nodes {{ id {_LIST} }} }} }}")
    assert not validate(schema, document)
    (root,) = compile_query(document, ctx)
    tree = make_semantic_sql(root.statement_tree.copy(), ctx)
    distinct = sqlglot.parse_one("SELECT COUNT(DISTINCT area)", read="postgres").expressions[0]
    tree.set("expressions", [distinct, *tree.expressions[1:]])
    tree = governed_tree(tree, _role("open"), params=root.params)
    ((count, _nodes_read),) = request.getfixturevalue(engine_name)(tree, root.params)
    assert count == 3


def test_each_list_is_still_read_a_parent_at_a_time():
    """REQ-2404: the read beside an aggregate is the one it is without."""
    _, tree = _governed(
        f"{{ zonesAggregate {{ aggregate {{ count }} nodes {{ id {_LIST} }} }} }}", "open"
    )
    sent = sqlglot.parse_one(city_rows.on_postgres(tree), read="postgres")
    assert len(list(sent.find_all(exp.Lateral))) == 1
    assert not list(sent.find_all(exp.Group))


@pytest.mark.parametrize("engine_name", ENGINES)
@pytest.mark.parametrize(
    "where",
    [
        "{kind: {eq: 132}}",
        "{kind: {gt: 0}}",
        "{kind: {in: [1, 2, 132]}}",
        "{kind: {is_null: false}}",
    ],
)
def test_a_filter_on_a_column_masked_as_null_matches_no_row(request, engine_name, where):
    """A constant mask reads as NULL of its column's declared type: a filter on the masked column
    compares as the column's type and matches no row (issue: an untyped NULL compared as text)."""
    got = _answer(
        request.getfixturevalue(engine_name),
        f"{{ zonesAggregate(where: {where}) {{ aggregate {{ count }} nodes {{ id kind }} }} }}",
        "narrowed",
    )
    assert got["aggregate"] == {"count": 0}
    assert got["nodes"] == []
