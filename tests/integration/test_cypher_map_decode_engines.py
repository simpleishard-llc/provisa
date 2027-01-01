# Copyright (c) 2026 Kenneth Stott
# Canary: a986732f-de4b-4ac3-b5ad-a30a3cb965d6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a returned map is decoded once, alike on the pg engine, Trino and DuckDB (REQ-345).

The pg engine handed a map back as jsonb, each value already the value it is, and the answer
decoded each value again: a text 'x' in a map answered 500 and a text 'NaN' became a float. A map
passed on through WITH was never decoded on any engine. Maps and lists of maps are compared by
DISTINCT, UNION and a grouping on every engine."""

# Requirements: REQ-345

from __future__ import annotations

import httpx
import pytest
import pytest_asyncio

from tests.integration.test_cypher_range_engines import _ROLE, _pg_config

pytestmark = [pytest.mark.integration]


def _pg_server(org: str, tmp_path_factory):
    """The pg engine on a PostgreSQL of the test's own, beside a source PostgreSQL."""
    import psycopg
    import yaml

    from tests.embedded_pg import start_local_postgres
    from tests.integration.isolated_server import IsolatedServer

    source = start_local_postgres()
    store = start_local_postgres(fdws=True)
    with psycopg.connect(source.dsn(), autocommit=True) as conn:
        conn.execute("CREATE TABLE orders (id integer PRIMARY KEY, region text)")
        conn.execute("INSERT INTO orders VALUES (1, 'east'), (2, 'west')")
    path = tmp_path_factory.mktemp("cypher_map_pg") / "config.yaml"
    path.write_text(yaml.safe_dump(_pg_config(source)))
    srv = IsolatedServer(
        org,
        engine="pg",
        config=str(path),
        control_plane="own",
        env={"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()},
    )
    return srv, [source.stop, store.stop]


def _trino_server(org: str):
    from tests.integration.isolated_server import IsolatedServer

    srv = IsolatedServer(
        org,
        engine="trino",
        config="tests/fixtures/sample_config.yaml",
        control_plane="postgres",
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    return srv, []


def _duckdb_server(org: str):
    import tempfile
    from pathlib import Path

    from tests.integration.isolated_server import IsolatedServer

    store_dir = tempfile.TemporaryDirectory()
    srv = IsolatedServer(
        org,
        engine="duckdb",
        config="tests/fixtures/duckdb_sqlite_config.yaml",
        control_plane="own",
        materialize_store_url=f"duckdb:///{Path(store_dir.name) / 'materialize.duckdb'}",
    )
    return srv, [store_dir.cleanup]


@pytest_asyncio.fixture(
    scope="module",
    params=[
        pytest.param("pg", id="pg", marks=pytest.mark.local_platform),
        pytest.param("trino", id="trino", marks=pytest.mark.requires_trino),
        pytest.param("duckdb", id="duckdb"),
    ],
)
async def server(request, tmp_path_factory):
    from tests.integration.isolated_server import drop_org_schema

    org = f"cypher_map_decode_{request.param}"
    if request.param == "pg":
        srv, cleanups = _pg_server(org, tmp_path_factory)
    elif request.param == "trino":
        srv, cleanups = _trino_server(org)
    else:
        srv, cleanups = _duckdb_server(org)
    try:
        srv.start()
        yield srv
    finally:
        srv.stop_process()
        if request.param == "trino":
            await drop_org_schema(org)
        for cleanup in cleanups:
            cleanup()


def _post(srv, statement: str) -> httpx.Response:
    return httpx.post(
        f"{srv.base_url}/data/cypher",
        json={"query": statement},
        headers={"x-provisa-role": _ROLE},
        timeout=srv.request_timeout + 30,
    )


def _rows(srv, statement: str) -> list[tuple]:
    resp = _post(srv, statement)
    assert resp.status_code == 200, resp.text
    answer = resp.json()
    columns = answer["columns"]
    return [
        tuple(r[c] for c in columns) if isinstance(r, dict) else tuple(r) for r in answer["rows"]
    ]


def test_an_infinity_beside_a_text_in_a_map_is_no_server_error(server):
    resp = _post(server, "RETURN {a: 1.0 / 0, b: 'x'} AS m")
    assert resp.status_code != 500, resp.text
    assert "Malformed JSON" not in resp.text, resp.text


def test_a_text_that_reads_nan_is_a_text(server):
    assert _rows(server, "RETURN {a: 'NaN', b: 'Infinity', c: 'x', d: '1'} AS m") == [
        ({"a": "NaN", "b": "Infinity", "c": "x", "d": "1"},)
    ]


def test_a_map_answers_its_values_as_they_are(server):
    assert _rows(server, "RETURN {a: 1, b: 'x', c: true, d: {e: 2.5}, f: [1, 2]} AS m") == [
        ({"a": 1, "b": "x", "c": True, "d": {"e": 2.5}, "f": [1, 2]},)
    ]


def test_a_map_passed_on_through_with_answers_as_a_map(server):
    assert _rows(server, "WITH {a: 1, b: 'x'} AS m RETURN m") == [({"a": 1, "b": "x"},)]
    assert _rows(server, "WITH [{a: 1}, {a: 'x'}] AS l RETURN l") == [([{"a": 1}, {"a": "x"}],)]


def test_maps_are_kept_once_by_distinct_and_union(server):
    assert sorted(
        _rows(server, "UNWIND [1, 1, 2] AS x RETURN DISTINCT {a: x} AS m"), key=lambda r: r[0]["a"]
    ) == [({"a": 1},), ({"a": 2},)]
    assert _rows(server, "RETURN {a: 1} AS m UNION RETURN {a: 1} AS m") == [({"a": 1},)]


def test_maps_are_grouped(server):
    assert sorted(
        _rows(server, "UNWIND [1, 1, 2] AS x RETURN {a: x} AS m, count(*) AS c"),
        key=lambda r: r[0]["a"],
    ) == [({"a": 1}, 2), ({"a": 2}, 1)]


def test_lists_of_maps_are_kept_once_and_grouped(server):
    assert sorted(
        _rows(server, "UNWIND [1, 1, 2] AS x RETURN DISTINCT [{a: x}] AS l"),
        key=lambda r: r[0][0]["a"],
    ) == [([{"a": 1}],), ([{"a": 2}],)]
    assert _rows(server, "RETURN [{a: 1}] AS l UNION RETURN [{a: 1}] AS l") == [([{"a": 1}],)]
    assert sorted(
        _rows(server, "UNWIND [1, 1, 2] AS x RETURN [{a: x}] AS l, count(*) AS c"),
        key=lambda r: r[0][0]["a"],
    ) == [([{"a": 1}], 2), ([{"a": 2}], 1)]


def test_a_map_a_call_of_a_union_returns_answers_as_a_map(server):
    assert sorted(
        _rows(server, "CALL { RETURN {a: 1} AS m UNION ALL RETURN {a: 'x'} AS m } RETURN m"),
        key=repr,
    ) == [({"a": "x"},), ({"a": 1},)]


def test_maps_ordered_by_a_value_of_theirs(server):
    assert _rows(server, "UNWIND [2, 1, 1] AS x RETURN DISTINCT {a: x} AS m ORDER BY m.a") == [
        ({"a": 1},),
        ({"a": 2},),
    ]
    assert _rows(
        server, "UNWIND [2, 1, 1] AS x RETURN {a: x} AS m, count(*) AS c ORDER BY m.a"
    ) == [({"a": 1}, 2), ({"a": 2}, 1)]
