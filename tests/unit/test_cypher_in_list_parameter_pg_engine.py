# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a1c6e-9b2d-4e57-a0c4-7d61e5b2f948
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Cypher's ``x IN $list`` and ``NOT x IN $list`` on the PostgreSQL federation engine, over HTTP and
Bolt, with Neo4j's null rules (REQ-2168). PostgreSQL reads no ``x IN $1``: the translator writes
``x = ANY($1)`` (provisa/gql/expr_visitor.py ``_lower_in``), which this launch sends to a
PostgreSQL source directly and to the PostgreSQL engine.

One launch on the PostgreSQL engine (control plane, sources and engine on one embedded server with
the product's FDW set): the trips on one PostgreSQL source and their rides on another, in a database
of their own, so a match of both is the engine's."""

# Requirements: REQ-2168, REQ-913

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from tests import source_login
from tests.integration.worker_boot_harness import WorkerBoot, _config
from tests.unit.test_cypher_in_list_parameter import (
    _HELD,
    _LISTS,
    _as_json,
    _bolt,
    _CODES,
    _found,
    _route,
    _sent,
)
from tests.unit.test_http_graphql_adapter import _TRIPS_TABLE, _launched

_RIDES_TABLE = """
CREATE TABLE public.rides (id integer PRIMARY KEY, zone text);
INSERT INTO public.rides VALUES (1, 'a'), (2, 'b'), (3, 'c')
"""
_DATABASE = "provisa_cypher_lists_pg_engine"
#: The rides' own database: a read of two sources of one database is that database's.
_RIDES_DATABASE = "provisa_cypher_lists_pg_engine_rides"
#: A list the client gives as null: ``x IN null`` is null, and so is ``NOT x IN null``.
_NULL_LISTS: list[tuple[str, list[Any] | None]] = [("id", None), ("zone", None), ("day", None)]


def _expected(column: str, listed: list[Any] | None, wanted: bool) -> list[int]:
    if listed is None:
        return []
    return [id_ for id_, value in _HELD[column].items() if _found(value, listed) is wanted]


def _http(boot: WorkerBoot, query: str, listed: list[Any] | None) -> list[int] | tuple[int, Any]:
    """The ids answered; a refusal is its status and document."""
    given = {"query": query, "params": {"v": None if listed is None else _as_json(listed)}}
    status, document = _sent(boot, "/data/cypher", given)
    return [row["id"] for row in document["rows"]] if status == 200 else (status, document)


@pytest.fixture(scope="module")
def postgres(embedded_postgres_fdw):
    """The FDW-capable server, with the login the sources sign in as."""
    with psycopg.connect(embedded_postgres_fdw.dsn(), autocommit=True) as conn:
        for statement in source_login.create_statements("provisa"):
            conn.execute(statement)
        yield embedded_postgres_fdw
        conn.execute(f"DROP OWNED BY {source_login.USER}".encode())
        conn.execute(f"DROP ROLE {source_login.USER}".encode())


@pytest.fixture(scope="module")
def rides_database(postgres):
    with psycopg.connect(postgres.dsn(), autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{_RIDES_DATABASE}"'.encode())
    try:
        with psycopg.connect(postgres.dsn(_RIDES_DATABASE), autocommit=True) as conn:
            conn.execute(_RIDES_TABLE.encode())
            for statement in source_login.database_statements(_RIDES_DATABASE, "public"):
                conn.execute(statement.encode())
        yield _RIDES_DATABASE
    finally:
        with psycopg.connect(postgres.dsn(), autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{_RIDES_DATABASE}" WITH (FORCE)'.encode())


@pytest.fixture(scope="module")
def server(postgres, rides_database):
    sales = _config("127.0.0.1", postgres.port, _DATABASE)["sources"][0]
    rides = {
        "source_id": "rides-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": "rides",
        "columns": [
            {
                "name": "id",
                "data_type": "integer",
                "visible_to": ["org_admin"],
                "is_primary_key": True,
            },
            {"name": "zone", "data_type": "varchar", "visible_to": ["org_admin"]},
        ],
    }
    with _launched(
        postgres,
        _DATABASE,
        env={
            "PROVISA_ENGINE": "pg",
            "PROVISA_ENGINE_URL": postgres.dsn(_DATABASE),
            "PROVISA_MATERIALIZE_URL": postgres.dsn(_DATABASE),
        },
        setup=";".join([_TRIPS_TABLE, _CODES]),
        columns=({"name": "code", "data_type": "uuid"},),
        tables=(rides,),
        federation_engine="pg",
        sources=[
            sales,
            {**sales, "id": "fares-pg", "gql_naming_convention": "hasura-default"},
            {**sales, "id": "rides-pg", "database": rides_database},
        ],
        relationships=[
            {
                "id": "trip-ride",
                "source_table_id": "trips",
                "target_table_id": "rides",
                "source_column": "id",
                "target_column": "id",
                "cardinality": "many-to-one",
                "graphql_alias": "ride",
            }
        ],
    ) as boot:
        yield boot


_ROUTES = [
    pytest.param("(t:Trips)", ("DIRECT", "postgres"), id="postgresql"),
    # Of two sources: the PostgreSQL engine's.
    pytest.param("(t:Trips)-[]->(r:Rides)", ("ENGINE", "postgres"), id="engine"),
]


@pytest.mark.parametrize(("matched", "route"), _ROUTES)
@pytest.mark.parametrize("negated", [False, True], ids=["in", "not in"])
def test_a_list_the_client_gives_is_answered_on_the_postgresql_engine(
    server, matched, route, negated
):
    wrong = []
    for column, listed in [*_LISTS, *_NULL_LISTS]:
        test = f"t.{column} IN $v"
        query = (
            f"MATCH {matched} WHERE {f'NOT {test}' if negated else test} "
            "RETURN t.id AS id ORDER BY id"
        )
        expected = _expected(column, listed, not negated)
        answered = _http(server, query, listed)
        over_bolt = _bolt(server, query, listed)  # pyright: ignore[reportArgumentType]  # None is a null list
        if not answered == over_bolt == expected:
            wrong.append((column, listed, expected, answered, over_bolt))
    assert not wrong
    read = f"MATCH {matched} WHERE t.id IN $v RETURN t.id AS id"
    assert _route(server, read, [1]) == route
