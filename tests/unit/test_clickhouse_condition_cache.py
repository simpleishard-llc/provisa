# Copyright (c) 2026 Kenneth Stott
# Canary: 1f16bcb7-2e24-4d2c-981f-00d9272e72ee
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ClickHouse's query condition cache takes one lambda in a filter for another (until 26.12), so a
filter asked after one that matched nothing lost its rows. Every connection Provisa makes turns the
cache off where the server has it (REQ-913, REQ-986)."""

# Requirements: REQ-913, REQ-986

from __future__ import annotations

import asyncio
from contextlib import closing

import clickhouse_connect
import pytest
from clickhouse_connect.driver.models import SettingDef

from provisa.executor.drivers.clickhouse import ClickHouseDriver
from provisa.federation.clickhouse_condition_cache import (
    SETTING,
    ClickHouseConditionCacheForced,
)
from provisa.federation.clickhouse_runtime import (
    TYPED_PARAMETERS,
    ClickHouseFederationRuntime,
    _NativeBackend,
    _ServerBackend,
)
from tests.bound_statements import bound
from tests.quantified import clickhouse_ddl

#: gcd and lcm of a computed value are each written with a lambda that holds it, the lambdas of
#: the same columns and constants and their bodies apart. Over ``quantified_t`` (id, n), which holds
#: (1, 1), (2, null), (3, 3) and (4, 5), the greatest divisor is never above 5.
ASKED = "SELECT id FROM quantified_t WHERE {}(n + id, id) > 5 ORDER BY id"


def test_the_engine_tells_one_lambda_in_a_filter_from_another():
    asked = {
        function: bound(ASKED.format(function), style=TYPED_PARAMETERS, dialect="clickhouse")
        for function in ("gcd", "lcm")
    }
    assert all("arrayMap(" in statement.args(TYPED_PARAMETERS)[0] for statement in asked.values())
    with closing(ClickHouseFederationRuntime.embedded()) as runtime:
        for statement in clickhouse_ddl():
            runtime._backend.command(statement)
        assert runtime.run_sync(asked["gcd"]).rows == []
        assert runtime.run_sync(asked["lcm"]).rows == [(3,), (4,)]


class _Client:
    """clickhouse-connect's client of a server that says ``held`` of the setting."""

    def __init__(self, version: str, held: SettingDef | None) -> None:
        self.server_version = version
        self.server_settings = {} if held is None else {SETTING: held}
        self.sent: dict[str, str] = {}
        self.closed = False

    def set_client_setting(self, name: str, value: str) -> None:
        self.sent[name] = value

    def close(self) -> None:
        self.closed = True


def _source(monkeypatch, version: str, held: SettingDef | None) -> _Client:
    client = _Client(version, held)
    monkeypatch.setattr(clickhouse_connect, "get_client", lambda **_k: client)
    asyncio.run(ClickHouseDriver().connect("h", 8123, "default", "u", "p", max_pool=1))
    return client


def test_a_source_turns_the_cache_off(monkeypatch):
    client = _source(monkeypatch, "26.8.46.6", SettingDef(SETTING, "1", 0))
    assert client.sent == {SETTING: "0"}


def test_the_engines_http_client_turns_the_cache_off(monkeypatch):
    client = _Client("26.10.12.13", SettingDef(SETTING, "1", 0))
    monkeypatch.setattr(clickhouse_connect, "get_client", lambda **_k: client)
    _ServerBackend(host="h", port=8123, username="u", password="p")
    assert client.sent == {SETTING: "0"}


def test_a_server_without_the_setting_is_sent_nothing(monkeypatch):
    client = _Client("24.3.18.7", None)
    monkeypatch.setattr(clickhouse_connect, "get_client", lambda **_k: client)
    _ServerBackend(host="h", port=8123, username="u", password="p")
    assert client.sent == {}


def test_the_native_client_sends_it_with_every_statement():
    backend = _NativeBackend(host="127.0.0.1", port=9000, username="u", password="p")
    assert backend._client.settings == {SETTING: 0, "join_use_nulls": "1"}
    assert backend._client.connection.settings_is_important is False


def test_a_user_who_may_not_turn_it_off_is_refused_by_name(monkeypatch):
    client = _Client("26.8.46.6", SettingDef(SETTING, "1", 1))
    monkeypatch.setattr(clickhouse_connect, "get_client", lambda **_k: client)
    with pytest.raises(ClickHouseConditionCacheForced, match=r"26\.8\.46\.6.*" + SETTING):
        asyncio.run(ClickHouseDriver().connect("h", 8123, "default", "u", "p", max_pool=1))
    assert client.closed


@pytest.mark.parametrize(
    ("version", "value"), [("26.8.46.6", "0"), ("26.12.1.2519", "1"), ("27.1.1.1", "1")]
)
def test_such_a_user_connects_where_the_cache_is_off_or_right(monkeypatch, version, value):
    assert _source(monkeypatch, version, SettingDef(SETTING, value, 1)).sent == {}
