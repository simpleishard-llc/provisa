# Copyright (c) 2026 Kenneth Stott
# Canary: 9c3db5d4-c645-439b-bb16-a8b2a0b98a7e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2070 (amended 2026-12-03): Arrow Flight, the desktop Python client's default transport,
answers a SPARQL SELECT as /data/query does -- the same table (sparql_router.select_table), read
in the caller's graph session under its role, streamed as Arrow with one column per projected
variable, numbers and booleans typed and an unbound variable null. ASK and CONSTRUCT are refused
by name."""

# Requirements: REQ-2070

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager

import pyarrow as pa
import pyarrow.flight as flight
import pytest

from provisa.api.flight import stream_slots
from provisa.api.flight.server import ProvisaFlightServer, _sparql_table
from provisa.api.rest import sparql_router
from provisa.core import settings_registry
from tests.unit.test_sparql_data_query import _VARIABLES, _served

_QUERY = "SELECT ?name ?n ?site ?born WHERE { ?p ex:name ?name }"
_FORMS = {"ASK": "ASK { ?s ?p ?o }", "CONSTRUCT": "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }"}


class _State:
    auth_config = None
    auth_middleware_active = False
    admin_db = None  # no control plane: no other worker shares one
    org_id = "default"
    roles = {"analyst": {}}
    rate_limiter = None
    flight_global_cap = 2
    security_high = False
    settings_overrides: dict = {"derived_roles": []}  # the org declares no derived role


@pytest.fixture(autouse=True)
def _fresh_slots(monkeypatch):
    monkeypatch.setattr(stream_slots, "_slots", None)
    monkeypatch.setattr(settings_registry, "_config", {})


def _server() -> ProvisaFlightServer:
    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    server._state = _State()  # type: ignore[assignment]
    return server


def _served_over_flight(monkeypatch, form: str = "SELECT"):
    """The route's stubs (test_sparql_data_query._served), with an app state that names no org
    model: a refusal's text is answered with nothing rewritten (engine_error_names)."""
    request = _served(monkeypatch, form)
    sys.modules["provisa.api.app"].state.org_registry = {}  # type: ignore[attr-defined]
    return request


def _sessions(monkeypatch) -> list[tuple[str, list[str], bool]]:
    """Record the graph sessions the reads are made in."""
    opened: list[tuple[str, list[str], bool]] = []

    @asynccontextmanager
    async def _session(_state, user_id, claims, *, writes):
        opened.append((user_id, claims, writes))
        yield None

    monkeypatch.setattr("provisa.api.graph_session.session_for", _session)
    return opened


def _fetched(server: ProvisaFlightServer, query: str) -> pa.Table:
    """The Arrow table a ticket's do_get streams: the one its license stream is handed."""
    streamed: list[pa.Table] = []

    def _stream(table, role_id, warnings=()):
        assert role_id == "analyst"
        streamed.append(table)
        return table

    server._license_stream = _stream  # type: ignore[method-assign]
    ticket = flight.Ticket(json.dumps({"query": query, "role": "analyst"}).encode())
    server.do_get(None, ticket)
    (table,) = streamed
    return table


def test_a_select_streams_the_table_data_query_answers(monkeypatch):
    request = _served_over_flight(monkeypatch)
    expected = asyncio.run(sparql_router.sparql_table(_QUERY, request))  # type: ignore[arg-type]
    assert isinstance(expected, dict)
    opened = _sessions(monkeypatch)

    table = _fetched(_server(), _QUERY)

    assert table.schema == pa.schema(
        [
            ("name", pa.string()),
            ("n", pa.int64()),
            ("site", pa.string()),
            ("born", pa.string()),
        ]
    )
    assert table.column_names == expected["columns"] == _VARIABLES
    assert [list(r.values()) for r in table.to_pylist()] == expected["rows"]
    # Read in the caller's graph session: unsecured, the anonymous principal's, as on Bolt.
    assert opened == [("anonymous", [], False)]


@pytest.mark.parametrize("form", ["ASK", "CONSTRUCT"])
def test_a_form_that_answers_no_rows_is_refused_by_name(monkeypatch, form):
    _served_over_flight(monkeypatch, form)
    _sessions(monkeypatch)
    with pytest.raises(flight.FlightServerError) as refused:
        _fetched(_server(), _FORMS[form])
    assert f"A SPARQL {form} answers no rows" in str(refused.value)


def test_a_sparql_select_is_not_read_as_sql(monkeypatch):
    """`SELECT ?x WHERE` opens as a SQL statement does: it is dispatched to SPARQL first."""
    server = _server()
    ran: list[str] = []
    monkeypatch.setattr(server, "_do_get_sparql", lambda request: ran.append("sparql"))
    monkeypatch.setattr(server, "_do_get_sql_governed", lambda request: ran.append("sql"))
    server._execute_query({"query": _QUERY, "role": "analyst"})
    server._execute_query({"query": "SELECT 1", "role": "analyst"})
    assert ran == ["sparql", "sql"]


def test_columns_are_typed_by_what_their_solutions_bind():
    table = _sparql_table(
        ["flag", "n", "x", "mixed", "unbound"],
        [
            [True, 1, 1.5, 3, None],
            [None, 2, 2, "a", None],
            [False, None, None, True, None],
        ],
    )
    assert table.schema == pa.schema(
        [
            ("flag", pa.bool_()),
            ("n", pa.int64()),
            ("x", pa.float64()),
            ("mixed", pa.string()),
            ("unbound", pa.null()),
        ]
    )
    assert table.to_pydict() == {
        "flag": [True, None, False],
        "n": [1, 2, None],
        "x": [1.5, 2.0, None],
        "mixed": ["3", "a", "true"],
        "unbound": [None, None, None],
    }


def test_a_minted_call_reads_no_sparql(monkeypatch):
    _served(monkeypatch)
    server = _server()
    with pytest.raises(flight.FlightUnauthorizedError, match="minted session"):
        server._do_get_sparql({"query": _QUERY, "role": "analyst"})
