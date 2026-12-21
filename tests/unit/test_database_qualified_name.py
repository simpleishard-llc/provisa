# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 129a6bd3-e5dc-4919-b5a0-eecb0d87d650
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1235, REQ-1366: a table named with the database the client is connected to in front of its
schema (``"provisa"."sales"."orders"``, as PostgreSQL takes ``current_database().schema.table``)
is the table its ``schema.table`` names -- the database qualifier names the one database served,
not a source catalog -- so governance reads it, in a session holding a temporary table of the same
name too (the ADBC suite's test_temporary). A qualifier naming any other database still names no
registered table. Before, a qualified name read by its catalog-physical key alone
(REQ-1366, A QUALIFIED NAME NEVER FALLS BACK) refused the database-qualified one (V006)."""

# Requirements: REQ-1235, REQ-1366, REQ-615

from __future__ import annotations

import pytest

from provisa.compiler import temp_tables
from provisa.compiler.sql_validator import GovernanceRefused
from tests.unit.test_governed_sql_engine_internals import _govern, _Routed


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT o.id FROM "provisa"."sales"."orders" AS o',
        "SELECT id FROM provisa.sales.orders",
    ],
)
async def test_the_served_database_in_front_of_a_schema_names_the_model_table(monkeypatch, sql):
    with pytest.raises(_Routed):
        await _govern(monkeypatch, sql, ["*"])


async def test_so_it_does_in_a_session_holding_a_temporary_table_of_that_name(monkeypatch):
    session = temp_tables.TempSession()
    session.tables["orders"] = temp_tables.TempTable("orders", [("id", "bigint")])
    token = temp_tables.bind(session)
    try:
        with pytest.raises(_Routed):
            await _govern(monkeypatch, 'SELECT id FROM "provisa"."sales"."orders"', ["*"])
    finally:
        temp_tables.unbind(token)


async def test_another_database_in_front_names_no_registered_table(monkeypatch):
    with pytest.raises(GovernanceRefused, match="V006"):
        await _govern(monkeypatch, "SELECT id FROM elsewhere.sales.orders", ["*"])
