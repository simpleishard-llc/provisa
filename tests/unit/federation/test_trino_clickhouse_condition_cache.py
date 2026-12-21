# Copyright (c) 2026 Kenneth Stott
# Canary: a2ae7b53-4939-462e-b514-3b48607c7860
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A ClickHouse source's Trino catalog turns the query condition cache off where the server has it
(REQ-986): asked through the catalog, and made again with ``custom_settings`` in its URL."""

# Requirements: REQ-986

from __future__ import annotations

import pytest

from provisa.core.models import Source, SourceType
from provisa.federation.clickhouse_condition_cache import ClickHouseConditionCacheForced
from provisa.federation.trino_connectors import TRINO_CONNECTORS


class _Cursor:
    def __init__(self, conn: _Conn) -> None:
        self._conn = conn
        self._rows: list[tuple] = []

    def execute(self, sql: str) -> None:
        self._conn.ran.append(sql)
        self._rows = self._conn.settings if "system.query" in sql else []

    def fetchall(self) -> list[tuple]:
        return self._rows


class _Conn:
    def __init__(self, settings: list[tuple]) -> None:
        self.settings = settings
        self.ran: list[str] = []

    def cursor(self) -> _Cursor:
        return _Cursor(self)


_SOURCE = Source(
    id="ch-1",
    type=SourceType.clickhouse,
    host="clickhouse",
    port=8123,
    database="default",
    username="u",
    password="p",
)


def _made(settings: list[tuple]) -> list[str]:
    conn = _Conn(settings)
    TRINO_CONNECTORS["clickhouse"].post_create(conn, _SOURCE, "ch_1")
    return conn.ran


def test_the_server_is_asked_through_the_catalog():
    (probe,) = _made([])
    assert probe.startswith('SELECT * FROM TABLE("ch_1".system.query(query => ')
    assert "use_query_condition_cache" in probe
    assert "version()" in probe


def test_a_server_with_the_setting_gets_the_catalog_again_with_it_off():
    probe, drop, create = _made([("1", 0, "26.8.46.6")])
    assert drop == "DROP CATALOG IF EXISTS ch_1"
    assert create.startswith("CREATE CATALOG ch_1 USING clickhouse WITH (")
    assert (
        '"connection-url" = \'jdbc:clickhouse://clickhouse:8123/default?compress=false'
        "&custom_settings=use_query_condition_cache=0'"
    ) in create
    assert "\"clickhouse.map-string-as-varchar\" = 'true'" in create


def test_a_server_without_the_setting_keeps_its_catalog():
    assert len(_made([])) == 1


def test_a_user_who_may_not_change_it_where_it_is_off_keeps_its_catalog():
    assert len(_made([("0", 1, "26.8.46.6")])) == 1


def test_a_user_who_may_not_turn_it_off_is_refused_by_name_and_left_no_catalog():
    conn = _Conn([("1", 1, "26.8.46.6")])
    with pytest.raises(ClickHouseConditionCacheForced):
        TRINO_CONNECTORS["clickhouse"].post_create(conn, _SOURCE, "ch_1")
    assert conn.ran[1:] == ["DROP CATALOG IF EXISTS ch_1"]
