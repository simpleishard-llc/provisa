# Copyright (c) 2026 Kenneth Stott
# Canary: 70b3dbcb-c850-44bd-9736-b1c09da72999
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pg engine's pg_clickhouse session settings turn ClickHouse's query condition cache off where
an attached server needs it, and only while no attached server would refuse the setting (REQ-986)."""

# Requirements: REQ-986

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import psycopg2.extensions
import pytest

from provisa.federation.clickhouse_condition_cache import ClickHouseConditionCacheForced
from provisa.federation.pg_clickhouse_session import (
    ClickHouseServersDisagree,
    Stance,
    session_value,
    stance,
)
from provisa.federation.pg_runtime import with_session_value

_DEFAULT = "join_use_nulls 1, group_by_use_nulls 1, final 1, transform_null_in 0"


class _Cursor:
    def __init__(self, rows: list[tuple], fails: bool = False) -> None:
        self._held = rows
        self._fails = fails
        self._rows: list[tuple] = []
        self.ran: list[tuple[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> None:
        self.ran.append((sql, params))
        if "clickhouse_query" in sql:
            if self._fails:
                raise RuntimeError("server unreachable")
            self._rows = self._held

    def fetchall(self) -> list[tuple]:
        rows, self._rows = self._rows, []
        return rows


def test_the_server_is_asked_through_pg_clickhouse_with_no_session_settings():
    cur = _Cursor([("1", 0, "26.8.46.6")])
    assert stance(cur, "ch_src") is Stance.NEEDS
    statements = [sql for sql, _ in cur.ran]
    assert statements[0] == "BEGIN"
    assert statements[1] == "SET LOCAL pg_clickhouse.session_settings TO ''"
    server, asked = cur.ran[2][1]
    assert server == "ch_src"
    assert asked == (
        "SELECT value, readonly, version() FROM system.settings "
        "WHERE name = 'use_query_condition_cache'"
    )
    assert statements[3] == "COMMIT"


def test_a_failed_question_ends_its_transaction():
    cur = _Cursor([], fails=True)
    with pytest.raises(RuntimeError, match="server unreachable"):
        stance(cur, "ch_src")
    assert cur.ran[-1][0] == "ROLLBACK"


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([], Stance.LACKS),
        ([("1", 0, "26.8.46.6")], Stance.NEEDS),
        ([("0", 0, "26.12.1.1")], Stance.NEEDS),
        ([("0", 1, "26.8.46.6")], Stance.TAKES),
        ([("1", 1, "26.12.1.1")], Stance.REFUSES),
    ],
)
def test_each_server_takes_a_stance(rows, expected):
    assert stance(_Cursor(rows), "ch_src") is expected


def test_a_user_who_may_not_turn_a_wrong_cache_off_is_refused_by_name():
    with pytest.raises(ClickHouseConditionCacheForced):
        stance(_Cursor([("1", 1, "26.8.46.6")]), "ch_src")


def test_no_server_that_needs_it_sends_nothing():
    stances = {"a": Stance.LACKS, "b": Stance.TAKES, "c": Stance.REFUSES}
    assert session_value(stances, _DEFAULT) is None


def test_a_server_that_needs_it_keeps_pg_clickhouse_defaults_and_adds_the_setting():
    stances = {"a": Stance.NEEDS, "b": Stance.TAKES}
    assert session_value(stances, _DEFAULT) == f"{_DEFAULT}, use_query_condition_cache 0"


@pytest.mark.parametrize("refusing", [Stance.LACKS, Stance.REFUSES])
def test_servers_that_disagree_are_refused_by_name(refusing):
    with pytest.raises(ClickHouseServersDisagree) as raised:
        session_value({"new": Stance.NEEDS, "old": refusing}, _DEFAULT)
    assert raised.value.needing == ["new"]
    assert raised.value.refusing == {"old": refusing}
    assert "new" in str(raised.value)
    assert "old" in str(raised.value)


def test_a_url_takes_the_setting_in_its_startup_options():
    dsn = with_session_value("postgresql://u:p@h:5432/db?sslmode=disable", "a 1, b 0")
    query = parse_qs(urlsplit(dsn).query)
    assert query["sslmode"] == ["disable"]
    assert query["options"] == ["-c pg_clickhouse.session_settings=a\\ 1,\\ b\\ 0"]


def test_a_url_keeps_the_startup_options_it_had():
    dsn = with_session_value("postgresql://h/db?options=-c%20work_mem%3D64MB", "a 1")
    assert parse_qs(urlsplit(dsn).query)["options"] == [
        "-c work_mem=64MB -c pg_clickhouse.session_settings=a\\ 1"
    ]


def test_a_conninfo_takes_the_setting_in_its_startup_options():
    dsn = with_session_value("host=h dbname=db options='-c work_mem=64MB'", "a 1")
    parsed = psycopg2.extensions.parse_dsn(dsn)
    assert parsed["host"] == "h"
    assert parsed["options"] == "-c work_mem=64MB -c pg_clickhouse.session_settings=a\\ 1"
