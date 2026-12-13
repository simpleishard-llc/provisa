# Copyright (c) 2026 Kenneth Stott
# Canary: a5ddeb6b-21c1-4a2c-be94-4cf26c62bf24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: an answer holds every row its PostgreSQL source does (REQ-2405). Zones and trips
equal in every selected column are read over POST /data/graphql and GET /data/rest by a real
server, and each answer's rows are counted against the source's own. On Trino, the same read's
rows are identified where a lateral join cannot number them."""

# Requirements: REQ-2405

from __future__ import annotations

import asyncio
from collections import Counter

import duckdb
import httpx
import pytest
import sqlglot.expressions as exp
from graphql import parse, validate

from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.transpiler.transpile import transpile_to_trino
from tests import city_rows
from tests.nested_forms import QUERIES, ROOTS, answer, city
from tests.unit.json_encoder.rows import serialize_rows

pytestmark = [pytest.mark.integration]

_ROLE = "org_admin"


def _config(port: int) -> dict:
    from tests.embedded_pg import DATABASE, PASSWORD, ROLE

    return {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "city", "description": "City"}],
        "roles": [],
        "sources": [
            {
                "id": "city-pg",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": port,
                "database": DATABASE,
                "username": ROLE,
                "password": PASSWORD,
            }
        ],
        "tables": [
            {
                "source_id": "city-pg",
                "domain_id": "city",
                "schema": "public",
                "table": name,
                "columns": [
                    {"name": c, "data_type": "integer", "visible_to": [_ROLE]} for c in columns
                ],
            }
            for name, columns in city_rows.TABLES.items()
        ],
        "relationships": [
            {
                "id": f"{source}-{field}",
                "source_table_id": source,
                "target_table_id": target,
                "source_column": source_column,
                "target_column": target_column,
                "cardinality": cardinality,
                "graphql_alias": field,
            }
            for (
                source,
                source_column,
                target,
                target_column,
                cardinality,
                field,
            ) in city_rows.RELATIONSHIPS
        ],
    }


@pytest.fixture(scope="module")
def source():
    """The city, its zones 1 and 2 a hundred times over: 300 zones of two distinct values."""
    import psycopg

    from tests.embedded_pg import start_local_postgres

    pg = start_local_postgres()
    with psycopg.connect(pg.dsn(), autocommit=True) as conn:
        for name, columns in city_rows.TABLES.items():
            conn.execute(
                f"CREATE TABLE {name} ({', '.join(f'{c} integer' for c in columns)})"  # pyright: ignore[reportArgumentType]
            )
            holes = ", ".join("%s" for _ in columns)
            with conn.cursor() as cur:
                cur.executemany(
                    f"INSERT INTO {name} VALUES ({holes})",  # pyright: ignore[reportArgumentType]
                    city_rows.ROWS[name],
                )
        conn.execute(
            "INSERT INTO zones SELECT 3 * n + z.id, z.kind, z.area"
            " FROM zones z CROSS JOIN generate_series(1, 99) AS n"
        )
        conn.execute(
            "INSERT INTO trips SELECT 100 * n + t.id, 3 * n + t.zone_id, t.fare, t.driver_id"
            " FROM trips t CROSS JOIN generate_series(1, 99) AS n"
        )
    try:
        yield pg
    finally:
        pg.stop()


@pytest.fixture(scope="module")
def server(source, tmp_path_factory):
    import yaml

    from tests.integration.isolated_server import IsolatedServer, drop_org_schema

    org = "every_row"
    path = tmp_path_factory.mktemp(org) / "config.yaml"
    path.write_text(yaml.safe_dump(_config(source.port)))
    srv = IsolatedServer(org, engine="duckdb", config=str(path))
    srv.start(timeout=300)
    try:
        yield srv
    finally:
        srv.stop_process()
        asyncio.run(drop_org_schema(org))


def _graphql(srv, query: str) -> dict:
    resp = httpx.post(
        f"{srv.base_url}/data/graphql",
        json={"query": query},
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 120,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body
    return body["data"]


def _source_rows(source, sql: str) -> list[tuple]:
    import psycopg

    with psycopg.connect(source.dsn()) as conn:
        return conn.execute(sql).fetchall()  # pyright: ignore[reportArgumentType]


def test_a_flat_read_answers_every_row_of_the_source(server, source):
    zones = _graphql(server, "{ zones { kind area } }")["zones"]
    held = _source_rows(source, "SELECT kind, area FROM zones")
    assert len(held) == 300
    assert Counter((z["kind"], z["area"]) for z in zones) == Counter(held)


def test_distinct_on_answers_the_source_s_distinct_values(server, source):
    zones = _graphql(server, "{ zones(distinct_on: [kind]) { kind } }")["zones"]
    held = _source_rows(source, "SELECT DISTINCT kind FROM zones")
    assert sorted(z["kind"] for z in zones) == sorted(kind for (kind,) in held)


@pytest.mark.parametrize("args", ["", "(order_by: {id: asc})", "(order_by: {id: asc}, limit: 10)"])
def test_a_nested_read_answers_every_row_of_both_tables(server, source, args):
    """zone_trips: zones of equal values, each with its trips of equal fares."""
    zones = _graphql(
        server,
        f"{{ zones(order_by: {{id: asc}}, limit: 300) {{ kind area trips{args} {{ fare }} }} }}",
    )["zones"]
    held = _source_rows(
        source,
        "SELECT z.kind, z.area, array_agg(t.fare ORDER BY t.fare) FILTER (WHERE t.id IS NOT NULL)"
        " FROM zones z LEFT JOIN trips t ON t.zone_id = z.id GROUP BY z.id, z.kind, z.area"
        " ORDER BY z.id",
    )
    # A null fare last, as array_agg's order has it.
    got = [
        (
            z["kind"],
            z["area"],
            sorted((t["fare"] for t in z["trips"]), key=lambda f: (f is None, f)),
        )
        for z in zones
    ]
    assert got == [(kind, area, fares or []) for kind, area, fares in held]
    ((trips,),) = _source_rows(source, "SELECT count(*) FROM trips")
    assert sum(len(z["trips"]) for z in zones) == trips == 400


def test_rest_answers_every_row_of_the_source(server, source):
    resp = httpx.get(
        f"{server.base_url}/data/rest/city/zones",
        params={"fields": "kind,area"},
        headers={"X-Provisa-Role": _ROLE},
        timeout=server.request_timeout + 120,
    )
    assert resp.status_code == 200, resp.text
    held = _source_rows(source, "SELECT kind, area FROM zones")
    assert Counter((z["kind"], z["area"]) for z in resp.json()["data"]) == Counter(held)


@pytest.mark.requires_trino
def test_trino_identifies_the_rows_of_relationships_side_by_side(trino_conn):
    """Trino cannot number the rows a lateral join reads; each has an identity all the same."""
    zones = _zones_on_trino(
        trino_conn,
        "{ zones(order_by: [{id: asc}]) { kind trips(order_by: [{id: asc}], limit: 5) { fare }"
        " signs(order_by: [{colour: asc}], limit: 5) { colour } } }",
    )
    assert [
        (z["kind"], Counter(t["fare"] for t in z["trips"]), [s["colour"] for s in z["signs"]])
        for z in zones
    ] == [
        (132, Counter({7: 2, None: 1}), [4, 4]),
        (132, Counter({7: 1}), [4]),
        (5, Counter(), []),
    ]


@pytest.mark.requires_trino
@pytest.mark.parametrize("limit", ["", ", limit: 5"])
def test_trino_answers_a_nested_list_in_its_order(trino_conn, limit):
    """Trino keeps no order a lateral join's rows arrive in (#406)."""
    zones = _zones_on_trino(
        trino_conn,
        "{ zones(order_by: [{id: desc}]) { id trips(order_by: [{fare: asc_nulls_first}, {id: desc}]"
        f"{limit}) {{ id }} }} }}",
    )
    assert [(z["id"], [t["id"] for t in z["trips"]]) for z in zones] == [
        (3, []),
        (2, [13]),
        (1, [12, 11, 10]),
    ]


@pytest.mark.requires_trino
@pytest.mark.parametrize("roots", ROOTS)
@pytest.mark.parametrize("case", list(QUERIES))
def test_trino_s_nested_answer_is_the_flat_rows_answer(trino_conn, case, roots):
    """REQ-2404: each relationship one JSON value of its root, written as Trino spelled it. The flat
    rows are DuckDB's: Trino refuses their laterals' offset and distinct_on."""
    held = city(60)

    def trino(tree: exp.Expr, params: list) -> list:
        cur = trino_conn.cursor()
        cur.execute(_stated(tree, params, held))
        return [tuple(row) for row in cur.fetchall()]

    query = f"{{ zones({roots}) {{ id kind {QUERIES[case]} }} }}"
    nested = answer(trino, query, flat=False)
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA city")
        for name, columns in city_rows.TABLES.items():
            con.execute(f"CREATE TABLE city.{name} ({', '.join(f'{c} INTEGER' for c in columns)})")
            con.executemany(
                f"INSERT INTO city.{name} VALUES ({', '.join('?' for _ in columns)})", held[name]
            )

        def flat(tree: exp.Expr, params: list) -> list:
            return con.execute(city_rows.on_duckdb(tree), params).fetchall()

        assert nested == answer(flat, query, flat=True)
    assert len(nested) == (9 if "limit" in roots else 40)


def _zones_on_trino(trino_conn, query: str) -> list[dict]:
    """What ``query`` answers for ``zones`` from the statement Trino is sent."""
    schema, ctx = city_rows.schema_and_context()
    document = parse(query)
    assert not validate(schema, document)
    (root,) = compile_query(document, ctx)
    tree = make_semantic_sql(root.statement_tree.copy(), ctx)
    cur = trino_conn.cursor()
    cur.execute(_stated(tree, root.params, city_rows.ROWS))
    return serialize_rows(cur.fetchall(), root.columns, "zones")["data"]["zones"]


def _stated(tree: exp.Expr, params: list, rows: dict[str, list[tuple]]) -> str:
    """Trino's statement for ``tree`` over ``rows``, its values written in it."""
    for table in list(tree.find_all(exp.Table)):
        table.replace(_held_rows(table, rows[table.name]))
    for bound in list(tree.find_all(exp.Parameter)):
        bound.replace(exp.convert(params[int(bound.name) - 1]))
    return transpile_to_trino(tree, generated=True)


def _held_rows(table: exp.Table, rows: list[tuple]) -> exp.Subquery:
    """``rows`` as a derived table of ``table``'s name: the statement reads no catalog."""
    columns = city_rows.TABLES[table.name]
    read = exp.select(*columns).from_(exp.values(rows, alias="held", columns=columns))
    return read.subquery(table.alias_or_name)
