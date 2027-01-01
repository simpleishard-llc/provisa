# Copyright (c) 2026 Kenneth Stott
# Canary: 9b2d4e61-0c3a-4f7e-8d15-6a0e2f9c3b47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-1159, REQ-1679: more ways of asking for a pgwire read again. A caller is never
given another caller's rows, nor its own old rows after a command's rows changed, over pgwire."""

# Requirements: REQ-2404, REQ-1159, REQ-1679

from __future__ import annotations

from contextlib import ExitStack
from typing import Any

import pytest

from tests.unit.test_http_graphql_adapter import _state, postgres  # noqa: F401
from tests.unit.test_pgwire_kept_plan_callers import (
    _BESIDE_LISTED,
    _EACH,
    _connections,
    _ids,
    _listed,
    listed,  # noqa: F401
    secured,  # noqa: F401
    secured_pair,  # noqa: F401
)

#: Spellings of a statement that composes ``listed()`` other than ``_BESIDE_LISTED``.
_SPELLINGS = {
    "in a CTE": (
        "WITH l AS (SELECT id FROM listed()) "
        "SELECT p.id FROM sales.parcels p WHERE p.id IN (SELECT id FROM l) ORDER BY p.id"
    ),
    "joined": ("SELECT p.id FROM sales.parcels p JOIN listed() l ON l.id = p.id ORDER BY p.id"),
}

#: A plain read of the table whose row rule is the caller's own.
_KINDS = "SELECT k.id FROM sales.kinds k ORDER BY k.id"


def _raw_ids(pgconn: Any, name: bytes, params: list[bytes] | None = None) -> list[int]:
    """The ids of one Execute of the named statement, over the extended protocol."""
    res = pgconn.exec_prepared(name, params or [])
    assert res.status == 2, (res.status, res.error_message)  # TUPLES_OK
    return [int(res.get_value(row, 0)) for row in range(res.ntuples)]


@pytest.mark.parametrize("workers", ["secured", "secured_pair"])
def test_a_statement_described_then_executed_again_after_rows_changed(request, workers, listed):  # noqa: F811
    """Parse, Describe(Statement) once, then Bind/Execute it again after the rows changed: the
    path a held statement is routed from without being governed again (asyncpg, JDBC)."""
    boot = request.getfixturevalue(workers)
    with _connections(boot, "alice", 1) as (conn,):
        pgconn = conn.pgconn
        try:
            _listed(listed, [1])
            res = pgconn.prepare(b"held", _BESIDE_LISTED.encode())
            assert res.status == 1, res.error_message  # COMMAND_OK
            res = pgconn.describe_prepared(b"held")
            assert res.status == 1, res.error_message
            assert _raw_ids(pgconn, b"held") == [1]
            assert _raw_ids(pgconn, b"held") == [1]
            _listed(listed, [1, 3])
            assert _raw_ids(pgconn, b"held") == [1, 3]
        finally:
            _listed(listed, [1])


@pytest.mark.parametrize("spelling", _SPELLINGS)
@pytest.mark.parametrize("prepare", [None, True], ids=["", "prepared"])
@pytest.mark.parametrize("workers", ["secured", "secured_pair"])
def test_another_spelling_after_rows_changed_is_answered_anew(
    request,
    workers,
    listed,  # noqa: F811
    prepare,
    spelling,
):
    boot = request.getfixturevalue(workers)
    sql = _SPELLINGS[spelling]
    with _connections(boot, "alice", _EACH) as conns:
        try:
            _listed(listed, [1])
            for _ in range(2):
                for conn in conns:
                    assert _ids(conn, sql, prepare) == [1]
            _listed(listed, [1, 3])
            for conn in conns:
                assert _ids(conn, sql, prepare) == [1, 3]
        finally:
            _listed(listed, [1])


@pytest.mark.parametrize("prepare", [None, True], ids=["", "prepared"])
@pytest.mark.parametrize("workers", ["secured", "secured_pair"])
def test_a_bound_value_beside_a_command_after_rows_changed(request, workers, listed, prepare):  # noqa: F811
    boot = request.getfixturevalue(workers)
    sql = (
        "SELECT p.id FROM sales.parcels p WHERE p.id IN (SELECT l.id FROM listed() l) "
        "AND p.id > %s ORDER BY p.id"
    )
    with _connections(boot, "alice", _EACH) as conns:
        try:
            _listed(listed, [1])
            for _ in range(2):
                for conn in conns:
                    assert [r[0] for r in conn.execute(sql, (0,), prepare=prepare)] == [1]
            _listed(listed, [1, 3])
            for conn in conns:
                assert [r[0] for r in conn.execute(sql, (0,), prepare=prepare)] == [1, 3]
        finally:
            _listed(listed, [1])


@pytest.mark.parametrize("prepare", [None, True], ids=["", "prepared"])
@pytest.mark.parametrize("workers", ["secured", "secured_pair"])
def test_a_kept_plain_read_under_a_callers_row_rule_is_never_anothers(request, workers, prepare):
    """A plain read IS kept: its row rule names the caller, and each is given only its own."""
    boot = request.getfixturevalue(workers)
    owners = {"alice": [1, 3], "bob": [2]}
    before = _state(boot)["pgwire_served"]
    with ExitStack() as held:
        conns = {who: held.enter_context(_connections(boot, who, _EACH)) for who in owners}
        for _ in range(3):
            for who, ids in owners.items():
                for conn in conns[who]:
                    assert (who, _ids(conn, _KINDS, prepare)) == (who, ids)
    if workers == "secured":
        assert _state(boot)["pgwire_served"] > before, "no read was served from its kept plan"
