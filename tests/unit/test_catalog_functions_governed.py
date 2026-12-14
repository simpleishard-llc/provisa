# Copyright (c) 2026 Kenneth Stott
# Canary: 38f0f653-37bc-4ec2-8248-6df894a95495
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A client's call of PostgreSQL's catalog functions is answered through governance, though the
forms Provisa writes for them read relations under its own names (REQ-266, REQ-2190): what the
client wrote is judged, once, and what Provisa wrote from it is not."""

# Requirements: REQ-266, REQ-2190

from __future__ import annotations

import pytest

from provisa.compiler.sql_validator import GovernanceRefused
from provisa.pgwire import catalog
from provisa.pgwire.client_statement import ClientStatement
from tests.pgwire_pg_model import ROLE, TABLE
from tests.unit.test_catalog_scan_row_cap import served  # noqa: F401 -- the fixture

_OF_THE_TABLE = f"FROM pg_catalog.pg_class c WHERE c.relname = '{TABLE}'"
# The first column of each answer's one row.
_ANSWERED = [
    (f"SELECT has_table_privilege(c.oid, 'SELECT') {_OF_THE_TABLE}", True),
    (f"SELECT has_table_privilege('public.{TABLE}', 'SELECT')", True),
    (f"SELECT c.relname {_OF_THE_TABLE} AND pg_catalog.pg_table_is_visible(c.oid)", TABLE),
    (f"SELECT pg_catalog.obj_description(c.oid, 'pg_class') {_OF_THE_TABLE}", None),
    (f"SELECT pg_catalog.col_description(c.oid, 1) {_OF_THE_TABLE}", None),
    (
        "SELECT has_column_privilege(a.attrelid, a.attname, 'SELECT') FROM pg_catalog.pg_attribute a"
        f" JOIN pg_catalog.pg_class c ON c.oid = a.attrelid WHERE c.relname = '{TABLE}'"
        " AND a.attname = 'id'",
        True,
    ),
    (
        "SELECT pg_catalog.pg_get_constraintdef(r.oid, true) FROM pg_catalog.pg_constraint r"
        " WHERE r.conname = 'pg_class_oid_index'",
        "PRIMARY KEY (oid)",
    ),
    (
        "SELECT pg_catalog.pg_get_indexdef(i.indexrelid) FROM pg_catalog.pg_index i"
        " JOIN pg_catalog.pg_class c ON c.oid = i.indexrelid WHERE c.relname = 'pg_class_oid_index'",
        "CREATE UNIQUE INDEX pg_class_oid_index ON pg_catalog.pg_class USING btree (oid)",
    ),
]


def _answer(served, sql: str):  # noqa: F811
    state, run = served
    return catalog.answer(ClientStatement(sql), ROLE["id"], state, None, run=run).rows


@pytest.mark.parametrize(("sql", "value"), _ANSWERED)
def test_a_catalog_function_is_answered(served, sql, value):  # noqa: F811
    assert [row[0] for row in _answer(served, sql)] == [value]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT _provisa_source.relname FROM pg_catalog.pg_class _provisa_source",
        "SELECT c.relname AS _provisa_x FROM pg_catalog.pg_class c",
        "WITH _provisa_privileges AS (SELECT 1 AS a) SELECT c.relname FROM pg_class c, _provisa_privileges",
        "SELECT has_table_privilege(_PROVISA_v.oid, 'SELECT') FROM pg_class _PROVISA_v",
    ],
)
def test_a_clients_catalog_statement_of_a_reserved_name_is_refused(served, sql):  # noqa: F811
    with pytest.raises(GovernanceRefused) as refused:
        _answer(served, sql)
    assert {v.code for v in refused.value.violations} == {"V008"}


def test_a_client_is_refused_the_words_provisa_wrote_for_it(served):  # noqa: F811
    """Nothing kept of Provisa's statement answers a client's of the same words."""
    from provisa.pgwire._pipeline import plan_pgwire_sql
    from provisa.pgwire.catalog_route import addressed_statement

    state, run = served
    sql, value = _ANSWERED[0]
    request = catalog._catalog_request(ClientStatement(sql), ROLE["id"], state, None)
    words = addressed_statement(ClientStatement(sql), request)
    assert "_provisa_" in words
    for _ in range(2):
        assert [row[0] for row in _answer(served, sql)] == [value]
        with pytest.raises(GovernanceRefused) as refused:
            run(plan_pgwire_sql(words, ROLE["id"]))
        assert "V008" in {v.code for v in refused.value.violations}
