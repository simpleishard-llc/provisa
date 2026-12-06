# Copyright (c) 2026 Kenneth Stott
# Canary: d7149b66-97e5-4b3f-b489-b2904deae4cf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913 / REQ-1120: an airport mutation is built as a tree, its values literal nodes, and
written once as the client statement the governed pipeline reads."""

from __future__ import annotations

import datetime as dt
import types

import pyarrow as pa
import sqlglot

from provisa.api.airport.server import ProvisaAirportServer


def _reads_back(sql: str) -> None:
    """The statement is one PostgreSQL statement that reads back as written."""
    assert sqlglot.parse_one(sql, read="postgres").sql(dialect="postgres") == sql


def test_an_insert_writes_each_row_as_literal_nodes():
    data = pa.table({"id": [1, 2], "name": ["it's", None], "at": [dt.date(2026, 1, 2), None]})
    sql = ProvisaAirportServer._build_insert_sql("sales", "orders", data)
    assert sql == (
        'INSERT INTO "sales"."orders" ("id", "name", "at") VALUES '
        "(1, 'it''s', CAST('2026-01-02' AS DATE)), (2, NULL, NULL)"
    )
    _reads_back(sql)


def test_a_delete_by_a_single_key_is_one_in_list():
    sql = ProvisaAirportServer._build_delete_sql("sales", "orders", ["id"], [[1], [2]])
    assert sql == 'DELETE FROM "sales"."orders" WHERE "id" IN (1, 2) RETURNING "id"'
    _reads_back(sql)


def test_a_delete_by_a_composite_key_ors_each_rows_match():
    sql = ProvisaAirportServer._build_delete_sql(
        "sales", "orders", ["a", "b"], [[1, "x"], [2, "y"]]
    )
    assert sql == (
        'DELETE FROM "sales"."orders" WHERE ("a" = 1 AND "b" = \'x\') OR ("a" = 2 AND "b" = \'y\') '
        'RETURNING "a", "b"'
    )
    _reads_back(sql)


def test_an_update_sets_each_rows_values_keyed_by_its_primary_key(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(
        "provisa.api.airport.server.governed_mutation",
        lambda state, sql, role_id: sent.append(sql) or 1,
    )
    server = types.SimpleNamespace(_state=None)
    incoming = pa.table({"rowid": ["[1]"], "id": [1], "amount": [2.5], "note": ["a'b"]})
    total = ProvisaAirportServer._apply_updates(
        server,
        "analyst",
        "sales",
        "orders",
        ["id"],
        [[1]],
        incoming,  # type: ignore[arg-type]
    )
    assert total == 1
    assert sent == [
        'UPDATE "sales"."orders" SET "amount" = 2.5, "note" = \'a\'\'b\' WHERE "id" = 1 '
        'RETURNING "id"'
    ]
    _reads_back(sent[0])
