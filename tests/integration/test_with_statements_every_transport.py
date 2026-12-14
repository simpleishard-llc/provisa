# Copyright (c) 2026 Kenneth Stott
# Canary: d3ff69c8-db3c-4f89-91da-c4472c934deb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement that opens with WITH is answered in its own language on every transport.

A SQL common table expression (plain, recursive, several, with comments before it) reads the same
governed rows over Flight and Flight SQL as over HTTP, pgwire and MCP; a Cypher statement that
opens with WITH is still answered on the surfaces that take Cypher beside SQL: Flight, Flight SQL
and /data/query. ``clerk`` reads the east orders, the email masked."""

# Requirements: REQ-274, REQ-345, REQ-2175, REQ-039, REQ-041

from __future__ import annotations

import json
import urllib.request

import pytest

from tests.integration.test_statement_comments_every_transport import (
    _ALL,
    _EAST,
    _ROUTES,
    _TRANSPORTS,
    _flight,
    _read,
    server,  # noqa: F401  # the one server both files read
)

pytestmark = [pytest.mark.integration]

_PLAIN = "WITH w AS (SELECT * FROM sales.orders AS t) SELECT id, email FROM w"
_SQL = {
    "plain": _PLAIN,
    "recursive": "WITH RECURSIVE n(id) AS (SELECT 1 UNION ALL SELECT id + 1 FROM n WHERE id < 4) "
    "SELECT o.id, o.email FROM sales.orders AS o WHERE o.id IN (SELECT id FROM n)",
    "several": "WITH a AS (SELECT t.id, t.email FROM sales.orders AS t), "
    "b AS (SELECT id, email FROM a) SELECT id, email FROM b",
    "line_comment_before": f"-- the orders\n{_PLAIN}",
    "block_comment_before": f"/* the orders */ {_PLAIN}",
}


@pytest.mark.parametrize("route", list(_ROUTES))
@pytest.mark.parametrize("statement", list(_SQL))
@pytest.mark.parametrize("transport", list(_TRANSPORTS))
def test_a_common_table_expression_reads_the_governed_rows(
    server,  # noqa: F811
    transport,
    statement,
    route,
):
    said = _ROUTES[route] + _SQL[statement]
    assert _read(server, transport, "clerk", said) == _EAST
    assert _read(server, transport, "org_admin", said) == _ALL


def _flight_sql_statement(boot, role: str, text: str) -> list[dict]:
    """``text`` as a Flight SQL statement query: run as it is, not prepared."""
    import adbc_driver_flightsql
    import adbc_driver_manager
    import pyarrow as pa

    uri = f"grpc://127.0.0.1:{boot.ports['flight']}"
    role_header = {"adbc.flight.sql.rpc.call_header.x-provisa-role": role}
    with (
        adbc_driver_flightsql.connect(uri, db_kwargs=role_header) as db,
        adbc_driver_manager.AdbcConnection(db) as conn,
        adbc_driver_manager.AdbcStatement(conn) as stmt,
    ):
        stmt.set_sql_query(text)
        stream, _ = stmt.execute_query()
        return pa.RecordBatchReader._import_from_c(stream.address).read_all().to_pylist()


def _data_query(boot, role: str, text: str) -> list[dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/query",
        data=json.dumps({"query": text}).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read())["rows"]


_TAKE_CYPHER = {
    "flight": _flight,
    "flight_sql": _flight_sql_statement,
    "data_query": _data_query,
}
_MATCH = "MATCH (o:Orders) WHERE o.id < top RETURN o.id AS id, o.email AS email"
_CYPHER = {
    "plain": f"WITH 3 AS top {_MATCH}",
    "line_comment_before": f"// the orders\nWITH 3 AS top {_MATCH}",
}


@pytest.mark.parametrize("statement", list(_CYPHER))
@pytest.mark.parametrize("surface", list(_TAKE_CYPHER))
def test_a_cypher_statement_that_opens_with_with_is_answered(
    server,  # noqa: F811
    surface,
    statement,
):
    def read(role: str) -> list[tuple]:
        rows = _TAKE_CYPHER[surface](server, role, _CYPHER[statement])
        return sorted((int(r["id"]), r["email"]) for r in rows)

    assert read("clerk") == [(1, "***")]
    assert read("org_admin") == [(1, "a@x.io"), (2, "b@x.io")]
