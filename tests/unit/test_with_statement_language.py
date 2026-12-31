# Copyright (c) 2026 Kenneth Stott
# Canary: bbba8e01-a6ea-4bd5-aca6-ce9cc897b95e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement that opens with WITH is SQL when it defines a common table expression
(``WITH name AS (``) and Cypher otherwise (``WITH n ...``), on a Flight ticket, a Flight SQL
statement and /data/query alike."""

# Requirements: REQ-274, REQ-345, REQ-2175

from __future__ import annotations

import json
import types

import adbc_driver_flightsql
import adbc_driver_manager
import pyarrow as pa
import pyarrow.flight as flight
import pytest

from provisa.api.admin._dev_shared import detect_target
from provisa.api.flight.server import ProvisaFlightServer

SQL = {
    "plain": "WITH a AS (SELECT id FROM sales.orders) SELECT id FROM a",
    "lower_case": "with a as(select 1 as id) select id from a",
    "recursive": "WITH RECURSIVE n(id) AS (SELECT 1 UNION ALL SELECT id + 1 FROM n WHERE id < 4) "
    "SELECT id FROM n",
    "named_recursive": "WITH recursive AS (SELECT 1 AS id) SELECT id FROM recursive",
    "several": "WITH a AS (SELECT 1 AS id), b AS (SELECT id FROM a) SELECT id FROM b",
    "column_list": 'WITH a (id, "b)") AS (SELECT 1, 2) SELECT id FROM a',
    "quoted_name": 'WITH "a ""b AS" AS (SELECT 1 AS id) SELECT id FROM "a ""b AS"',
    "accented_name": "WITH été AS (SELECT 1 AS id) SELECT id FROM été",
    "materialized": "WITH a AS MATERIALIZED (SELECT 1 AS id) SELECT id FROM a",
    "not_materialized": "WITH a AS NOT MATERIALIZED (SELECT 1 AS id) SELECT id FROM a",
    "cast_in_parentheses": "WITH a AS (SELECT (id::text) AS id FROM sales.orders) SELECT id FROM a",
    "line_comment_before": "-- @provisa cache=true\n-- two\nWITH a AS (SELECT 1 AS id) SELECT id FROM a",
    "block_comment_before": "/* one * two */ /* three */\nWITH a AS (SELECT 1 AS id) SELECT id FROM a",
    "comments_within": "WITH -- the name\n a /* b */ AS /* c */ (SELECT 1 AS id) SELECT id FROM a",
}
CYPHER = {
    "literal": "WITH 1 AS x RETURN x",
    "name": "WITH $n AS n MATCH (o:Orders) WHERE o.id = n RETURN o.id",
    "lower_case": "with 'east' as r match (o:Orders) where o.region = r return o.id",
    "star": "WITH * MATCH (o:Orders) RETURN o.id",
    "distinct": "WITH DISTINCT 1 AS x RETURN x",
    "parenthesized": "WITH (1 + 2) AS x, (3) AS y RETURN x, y",
    "function": "WITH date('2026-01-01') AS d RETURN d",
    "recursive_as_a_name": "WITH 1 AS recursive WITH recursive AS x RETURN x",
    "then_a_parenthesis": "WITH 1 AS a MATCH (o:Orders) RETURN o.id AS id",
    "line_comment_before": "// a note\nWITH 1 AS x RETURN x",
    "block_comment_before": "/* a note */ WITH 1 AS x RETURN x",
}
STATEMENTS = [pytest.param("sql", text, id=f"sql-{name}") for name, text in SQL.items()] + [
    pytest.param("cypher", text, id=f"cypher-{name}") for name, text in CYPHER.items()
]


class _State:
    auth_config = None
    auth_middleware_active = False
    admin_db = None  # no control plane: no other worker shares one
    multitenancy = False
    org_id = "default"
    settings_overrides: dict = {"derived_roles": []}


@pytest.fixture(scope="module")
def served():
    """A ProvisaFlightServer on a loopback port that answers a statement with the language whose
    path read it, in place of its rows."""

    def _reads_as(language: str):
        def _read(self, request):  # noqa: ARG001  # the server's own signature
            return flight.RecordBatchStream(pa.table({"read_as": [language]}))

        return _read

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            ProvisaFlightServer,
            "_do_get_on_loop",
            lambda self, request, ticket: self._execute_query(request),  # noqa: ARG005
        )
        patch.setattr(ProvisaFlightServer, "_do_get_sql_governed", _reads_as("sql"))
        for language in ("cypher", "graphql", "sparql"):
            patch.setattr(ProvisaFlightServer, f"_do_get_{language}", _reads_as(language))
        server = ProvisaFlightServer(_State(), location="grpc://127.0.0.1:0")
        try:
            yield types.SimpleNamespace(uri=f"grpc://127.0.0.1:{server.port}")
        finally:
            server.shutdown()


@pytest.mark.parametrize(("language", "text"), STATEMENTS)
def test_a_flight_ticket_is_read_in_its_statements_language(served, language, text):
    client = flight.connect(served.uri)
    try:
        ticket = flight.Ticket(json.dumps({"query": text, "role": "seller"}).encode())
        rows = client.do_get(ticket).read_all()
    finally:
        client.close()
    assert rows.to_pylist() == [{"read_as": language}]


@pytest.mark.parametrize(("language", "text"), STATEMENTS)
def test_a_flight_sql_statement_is_read_in_its_language(served, language, text):
    with (
        adbc_driver_flightsql.connect(served.uri) as db,
        adbc_driver_manager.AdbcConnection(db) as conn,
        adbc_driver_manager.AdbcStatement(conn) as stmt,
    ):
        stmt.set_sql_query(text)
        stream, _ = stmt.execute_query()
        rows = pa.RecordBatchReader._import_from_c(stream.address).read_all()
    assert rows.to_pylist() == [{"read_as": language}]


@pytest.mark.parametrize(("language", "text"), STATEMENTS)
def test_data_query_reads_it_in_the_same_language(language, text):
    assert detect_target(text) == language
