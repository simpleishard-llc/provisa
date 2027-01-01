# Copyright (c) 2026 Kenneth Stott
# Canary: 8052f20a-a7c3-4384-aba7-f91bdcf8921e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1965, REQ-2171: each element of a PostGIS ``geometry[]`` or ``geography[]`` column is served as
the scalar column of its type is, over GraphQL, SQL over HTTP and pgwire.

REQ-1867: a value reads the same wherever it is read. A PostGIS value is its WKT without its SRID
(``ST_AsText``), the SRID being the column's own: read live or from a replica, at the top level or
inside a relationship, as a scalar or as an array's element.

psycopg ships no number for either type, so it has no reader of their arrays and hands over
PostgreSQL's one text of the array (``{0101...:0101...}``, PostGIS's delimiter a colon). Each table
row holds an array beside scalar columns of the very same values, so every answer is held to what
the same request answers for the scalar.

The ``test`` instance: a PostGIS container this module starts on a leased port and removes, and an
isolated server on DuckDB for each way a table is read: live (``replicate: -1``) and from its
replica (``replicate: 0``)."""

# Requirements: REQ-1965, REQ-2171

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg
import pytest
import yaml
from psycopg.rows import dict_row

from provisa.core.ir_types import column_typing, subtype_of
from provisa.transpiler.native_json import source_projection

pytestmark = [pytest.mark.integration]

_ROLE = "org_admin"
_IMAGE = (  # postgis/postgis:16-3.5
    "postgis/postgis@sha256:7ef699637304feff96028edbc7a653e135f2db2236d322b5cb2bfca11fd920bc"
)
#: Each array column's type and that of the scalar columns ``<name>_a`` and ``<name>_b``, which
#: hold its first two elements.
_ARRAYS = {
    "geom": "geometry",
    "geog": "geography",
    "spot": "geometry(Point,4326)",
}
_A = "SRID=4326;POINT(1.5 2)"
_B = {
    "geom": "SRID=4326;POLYGON((0 0,1 0,1 1,0 0))",
    "geog": "SRID=4326;LINESTRING(0 0,1 1)",
    "spot": "SRID=4326;POINT(-3 4)",
}
#: How each table is read, by its ``replicate``.
_MODES = {"live": -1, "replica": 0}


def _wkt(ewkt: str) -> str:
    """The value as it is served: its WKT, the SRID left to the column."""
    return ewkt.split(";", 1)[1]


#: A text array beside them, read the same ways: what any array of text is answered as.
_TAGS = ["a", "b", None]


def _columns() -> dict[str, str]:
    out = {"id": "integer", "tags_all": "text[]"}
    for name, kind in _ARRAYS.items():
        out |= {f"{name}_a": kind, f"{name}_b": kind, f"{name}_all": f"{kind}[]"}
    return out


def _seed(conn: psycopg.Connection) -> None:
    """Row 1's arrays hold their scalars and a NULL; row 2's are empty, row 3's are NULL."""
    ddl = ", ".join(f"{name} {kind}" for name, kind in _columns().items())
    conn.execute(f"CREATE TABLE places ({ddl}, PRIMARY KEY (id))")  # pyright: ignore
    conn.execute("INSERT INTO places (id) VALUES (1), (2), (3)")
    conn.execute("UPDATE places SET tags_all = ARRAY['a', 'b', NULL] WHERE id = 1")
    conn.execute("UPDATE places SET tags_all = '{}' WHERE id = 2")
    for name, kind in _ARRAYS.items():
        conn.execute(  # pyright: ignore
            f"UPDATE places SET {name}_a = '{_A}', {name}_b = '{_B[name]}', "  # pyright: ignore
            f"{name}_all = ARRAY['{_A}', '{_B[name]}', NULL]::{kind}[] WHERE id = 1"
        )
        conn.execute(f"UPDATE places SET {name}_all = '{{}}' WHERE id = 2")  # pyright: ignore


@pytest.fixture(scope="module")
def postgis():
    from provisa.core.port_lease import lease_ports

    (port,) = lease_ports(1)
    name = f"provisa-itest-postgis-{os.getpid()}"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--memory", "512m", "--shm-size", "264m", "--name", name]
        + ["-e", "POSTGRES_USER=provisa", "-e", "POSTGRES_PASSWORD=provisa"]
        + ["-e", "POSTGRES_DB=shapes", "-p", f"127.0.0.1:{port}:{port}", _IMAGE]
        + ["-c", f"port={port}"],
        check=True,
        capture_output=True,
    )
    dsn = f"postgresql://provisa:provisa@127.0.0.1:{port}/shapes"
    try:
        # The image restarts the server once after initdb, whose own server listens on no TCP port.
        deadline = time.monotonic() + 120
        while True:
            try:
                conn = psycopg.connect(dsn, autocommit=True, connect_timeout=2)
                break
            except psycopg.OperationalError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)
        with conn:
            _seed(conn)
        yield port
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def _config(port: int, replicate: int) -> dict:
    return {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "shapes", "description": "PostGIS arrays"}],
        "roles": [],
        "sources": [
            {
                "id": "shapes_pg",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": port,
                "database": "shapes",
                "username": "provisa",
                "password": "provisa",
                "replicate": replicate,
                # A replica's refresh clock (REQ-1907): the rows here never change.
                "cache_ttl": 3600,
            }
        ],
        "tables": [
            {
                "source_id": "shapes_pg",
                "domain_id": "shapes",
                "schema": "public",
                "table": "places",
                "columns": [
                    {
                        "name": name,
                        "data_type": kind,
                        "is_primary_key": name == "id",
                        "visible_to": [_ROLE],
                    }
                    for name, kind in _columns().items()
                ],
            }
        ],
        "relationships": [
            {
                "id": "places-same",
                "source_table_id": "places",
                "target_table_id": "places",
                "source_column": "id",
                "target_column": "id",
                "cardinality": "one-to-many",
                "graphql_alias": "same",
            }
        ],
    }


@pytest.fixture(scope="module", params=list(_MODES))
def server(request, postgis, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    mode = request.param
    work = tmp_path_factory.mktemp(f"postgis_arrays_{mode}")
    path = work / "config.yaml"
    path.write_text(yaml.safe_dump(_config(postgis, _MODES[mode])))
    srv = IsolatedServer(
        f"postgis_arrays_{mode}",
        engine="duckdb",
        config=str(path),
        control_plane="own",
        enable_pgwire=True,
        materialize_store_url=f"duckdb:///{work / 'store.duckdb'}",
    )
    try:
        srv.start(timeout=240)
        _wait_until_answered(srv)
        yield srv
    finally:
        srv.stop_process()


def _wait_until_answered(server) -> None:
    """Until a replica's first build lands, a read waits on it or is answered that it is building."""
    deadline = time.monotonic() + 180
    while True:
        resp = httpx.post(
            f"{server.base_url}/data/sql",
            json={"sql": "SELECT id FROM places ORDER BY id"},
            headers={"X-Provisa-Role": _ROLE},
            timeout=server.request_timeout + 30,
        )
        if resp.status_code == 200:
            return
        assert resp.status_code in (503, 504), resp.text
        assert time.monotonic() < deadline, f"{resp.text}\n{server.dump_stderr_debug()[-6000:]}"
        time.sleep(1)


def _post(server, path: str, body: dict) -> dict:
    resp = httpx.post(
        f"{server.base_url}{path}",
        json=body,
        headers={"X-Provisa-Role": _ROLE},
        timeout=server.request_timeout + 30,
    )
    assert resp.status_code == 200, resp.text
    answer = resp.json()
    assert not answer.get("errors"), answer
    return answer["data"]


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part.title() for part in rest)


def _over_graphql(server, names: list[str]) -> list[tuple]:
    fields = [_camel(n) for n in names]
    rows = _post(
        server,
        "/data/graphql",
        {"query": "{ places(order_by: [{id: asc}]) { " + " ".join(fields) + " } }"},
    )["places"]
    return [tuple(row[f] for f in fields) for row in rows]


def _over_graphql_nested(server, names: list[str]) -> list[tuple]:
    fields = [_camel(n) for n in names]
    query = "{ places(order_by: [{id: asc}]) { id same { " + " ".join(fields) + " } } }"
    rows = [row["same"][0] for row in _post(server, "/data/graphql", {"query": query})["places"]]
    return [tuple(row[f] for f in fields) for row in rows]


def _over_http_sql(server, names: list[str]) -> list[tuple]:
    rows = _post(
        server, "/data/sql", {"sql": f"SELECT {', '.join(names)} FROM places ORDER BY id"}
    )["sql"]
    return [tuple(row[n] for n in names) for row in rows]


def _over_pgwire(server, names: list[str]) -> list[tuple]:
    dsn = f"host=127.0.0.1 port={server.pgwire_port} dbname=provisa user={_ROLE} password=provisa"
    with psycopg.connect(dsn, autocommit=True) as conn:
        read = f"SELECT {', '.join(names)} FROM places ORDER BY id"
        return conn.execute(read).fetchall()  # pyright: ignore


_READS: dict[str, Callable[[Any, list[str]], list[tuple]]] = {
    "graphql": _over_graphql,
    "graphql nested": _over_graphql_nested,
    "sql over http": _over_http_sql,
    "pgwire": _over_pgwire,
}


@pytest.mark.parametrize("surface", list(_READS))
def test_a_text_array_is_a_list(server, surface: str) -> None:
    arrays = [row[0] for row in _READS[surface](server, ["tags_all"])]
    assert arrays == [_TAGS, [], None]


@pytest.mark.parametrize("column", list(_ARRAYS))
@pytest.mark.parametrize("surface", list(_READS))
def test_a_scalar_is_served_as_its_wkt(server, surface: str, column: str) -> None:
    # The same text live and from a replica, at the top level and nested (REQ-1867).
    (first, second), *_ = _READS[surface](server, [f"{column}_a", f"{column}_b"])
    assert (first, second) == (_wkt(_A), _wkt(_B[column]))


@pytest.mark.parametrize("column", list(_ARRAYS))
@pytest.mark.parametrize("surface", list(_READS))
def test_each_element_is_served_as_the_scalar_is(server, surface: str, column: str) -> None:
    # A nested value reads as the same column does at the top level (REQ-1867).
    scalars = _over_graphql if surface == "graphql nested" else _READS[surface]
    (first, second), *_ = scalars(server, [f"{column}_a", f"{column}_b"])
    assert isinstance(first, str) and isinstance(second, str) and first != second
    arrays = [row[0] for row in _READS[surface](server, [f"{column}_all"])]
    assert arrays == [[first, second, None], [], None]
    assert (first, second) == (_wkt(_A), _wkt(_B[column]))


#: Where a statement hands a geometry on before it filters by it; ``{column}`` is its name.
_HANDED_ON = {
    "subquery": "SELECT p.id, p.{column} FROM (SELECT id, {column} FROM places) p",
    "cte": "WITH p AS (SELECT id, {column} FROM places) SELECT p.id, p.{column} FROM p",
}


@pytest.mark.parametrize("server", ["live"], indirect=True, scope="module")
@pytest.mark.parametrize("column", ["geom_a", "spot_a"])
@pytest.mark.parametrize("form", list(_HANDED_ON))
@pytest.mark.parametrize("surface", ["sql over http", "pgwire"])
def test_a_spatial_filter_reads_the_geometry_handed_on(
    server, surface: str, form: str, column: str
) -> None:
    """PostgreSQL compares the geometry with its SRID: its WKT has none, and is refused beside
    SRID 4326 (REQ-2171). The result column is still served as its WKT (REQ-1867)."""

    def near(x: float, y: float) -> list[tuple]:
        point = f"ST_SetSRID(ST_MakePoint({x}, {y}), 4326)"
        read = f"{_HANDED_ON[form].format(column=column)} WHERE ST_Intersects(p.{column}, {point})"
        if surface == "sql over http":
            rows = _post(server, "/data/sql", {"sql": read})["sql"]
            return [(row["id"], row[column]) for row in rows]
        dsn = (
            f"host=127.0.0.1 port={server.pgwire_port} dbname=provisa user={_ROLE} password=provisa"
        )
        with psycopg.connect(dsn, autocommit=True) as conn:
            return conn.execute(read).fetchall()  # pyright: ignore

    assert near(1.5, 2) == [(1, _wkt(_A))]
    assert near(9, 9) == []


@pytest.mark.parametrize("column", list(_ARRAYS))
def test_each_element_lands_as_the_scalar_does(postgis, column: str) -> None:
    """The select list a replica is landed with, run on the source."""
    kinds = _columns()
    typings = {n: column_typing(kinds[n], "postgresql") for n in kinds if n.startswith(column)}
    landed = [
        SimpleNamespace(
            name=name,
            native_filter_type=None,
            native_type=typing.native_type,
            array_depth=typing.array_depth,
            element_type=typing.element_type,
            subtype=subtype_of(typing.data_type, "postgresql"),
        )
        for name, typing in typings.items()
    ]
    read = ", ".join(n.sql(dialect="postgres") for n in source_projection(landed, "postgres"))
    dsn = f"postgresql://provisa:provisa@127.0.0.1:{postgis}/shapes"
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        rows = conn.execute(f"SELECT {read} FROM places ORDER BY id").fetchall()  # pyright: ignore
    first, second = rows[0][f"{column}_a"], rows[0][f"{column}_b"]
    assert (first, second) == (_wkt(_A), _wkt(_B[column]))
    assert [row[f"{column}_all"] for row in rows] == [[first, second, None], [], None]
