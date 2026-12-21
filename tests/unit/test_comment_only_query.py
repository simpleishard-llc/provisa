# Copyright (c) 2026 Kenneth Stott
# Canary: 3b7e5c1a-94d2-4f60-8a1e-6c0d2f9b7e43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement holding nothing but comments is PostgreSQL's empty query, on both protocols
(REQ-2167, REQ-2204): Grafana's health ping ``-- ping`` gets EmptyQueryResponse."""

# Requirements: REQ-2167, REQ-2204

from __future__ import annotations

import io
import struct
from types import SimpleNamespace

import pytest

from provisa.compiler.sql_rewrite import holds_no_statement, split_sql_statements
from provisa.pgwire.server import ProvisaHandler, ServerResponse

EMPTY = struct.pack("!ci", ServerResponse.EMPTY_QUERY_RESPONSE, 4)


@pytest.mark.parametrize(
    "sql", ["-- ping", "/* x */", "  -- a\n-- b\n", "/* a */ -- b", "-- a;\n;", "", " ; ; "]
)
def test_a_batch_of_only_comments_holds_no_statement(sql: str) -> None:
    assert split_sql_statements(sql) == []
    assert holds_no_statement(sql)


def test_a_statement_after_a_comment_still_runs() -> None:
    assert split_sql_statements("-- ping\nSELECT 1") == ["-- ping\nSELECT 1"]
    assert split_sql_statements("-- a\n; /* b */ ; SELECT 2; -- t") == ["SELECT 2"]
    assert not holds_no_statement("/* a */ SELECT 1")


def test_a_comment_holding_a_semicolon_is_not_a_statement() -> None:
    assert split_sql_statements("-- a; b") == []


def test_simple_query_of_a_comment_is_the_empty_query_response() -> None:
    handler = object.__new__(ProvisaHandler)
    handler.wfile = io.BytesIO()
    handler._open_request = lambda: None
    handler.send_ready_for_query = lambda ctx: handler.wfile.write(b"Z")
    ctx = SimpleNamespace(session=SimpleNamespace(standing=None), has_error=False)
    handler.handle_query(ctx, b"-- ping\x00")
    assert handler.wfile.getvalue() == EMPTY + b"Z"


def test_execute_of_a_comment_is_the_empty_query_response() -> None:
    handler = object.__new__(ProvisaHandler)
    handler.wfile = io.BytesIO()
    handler._open_request = lambda: None
    ctx = SimpleNamespace(
        portals={"": ("s", (), ())},
        stmts={"s": ("-- ping", ())},
        # A ProvisaSession always holds the portals of the cycle in flight and those ended (REQ-2404).
        session=SimpleNamespace(standing=None, cycle_portals=set(), ended_portals=set()),
        has_error=False,
        result_cache={},
    )
    handler.handle_execute(ctx, b"\x00" + struct.pack("!i", 0))
    assert handler.wfile.getvalue() == EMPTY


NO_DATA = struct.pack("!ci", ServerResponse.NO_DATA, 4)


def _extended_ctx(sql: str) -> SimpleNamespace:
    """A connection holding ``sql`` as the unnamed statement bound to the unnamed portal. A
    ``describe_portal`` or ``describe_statement`` would run it: they are not to be asked."""

    def _ran(_name: str) -> None:
        raise AssertionError("a statement holding only comments was run")

    ctx = SimpleNamespace(
        portals={"": ("", (), ())},
        stmts={"": (sql, [])},
        session=SimpleNamespace(
            standing=None, cycle_portals=set(), ended_portals=set(), org_id=None
        ),
        has_error=False,
        result_cache={},
        describe_portal=_ran,
        describe_statement=_ran,
    )
    ctx.mark_error = lambda: setattr(ctx, "has_error", True)
    return ctx


def _handler() -> ProvisaHandler:
    handler = object.__new__(ProvisaHandler)
    handler.wfile = io.BytesIO()
    handler._open_request = lambda: None
    return handler


@pytest.mark.parametrize("sql", ["-- ping", "/* x */", "-- a;\n;"])
def test_describe_portal_of_a_comment_is_no_data(sql: str) -> None:
    handler = _handler()
    handler.handle_describe(_extended_ctx(sql), b"P\x00")
    assert handler.wfile.getvalue() == NO_DATA


def test_describe_statement_of_a_comment_has_no_parameters_and_no_data() -> None:
    handler = _handler()
    handler.handle_describe(_extended_ctx("-- ping"), b"S\x00")
    no_parameters = struct.pack("!cih", ServerResponse.PARAMETER_DESCRIPTION, 6, 0)
    assert handler.wfile.getvalue() == no_parameters + NO_DATA


def test_extended_cycle_of_a_comment_is_postgresql_empty_query() -> None:
    """libpq's PQexecParams (Grafana's ``-- ping``, the BI tools' replay): Describe(Portal) then
    Execute answer NoData then EmptyQueryResponse, as PostgreSQL does, with no ErrorResponse."""
    handler = _handler()
    ctx = _extended_ctx("-- ping")
    handler.handle_describe(ctx, b"P\x00")
    handler.handle_execute(ctx, b"\x00" + struct.pack("!i", 0))
    assert handler.wfile.getvalue() == NO_DATA + EMPTY
    assert not ctx.has_error
