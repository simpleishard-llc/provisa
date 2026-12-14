# Copyright (c) 2026 Kenneth Stott
# Canary: 6e691793-805d-404e-9359-df3ec656237b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ClickHouse's query condition cache, off on every connection Provisa makes (REQ-913, REQ-986).

The cache keeps which granules a filter matched nothing in, and skips them when the filter is asked
again. Until 26.12 (ClickHouse issue 139553, pull request 122966) it took two lambdas that read the
same columns for one filter, so ``arrayExists(e -> n < e + 100, [id])`` after
``arrayExists(e -> n > e + 100, [id])`` was answered without its rows. The filters Provisa writes
for ClickHouse hold such lambdas. The setting is of 25.3; an earlier server has no such cache and
refuses the name over HTTP, so what is sent is worked out from the server's own ``system.settings``.

Leaf module: sqlglot only.
"""

# Requirements: REQ-913, REQ-986

from __future__ import annotations

from typing import Any

import sqlglot.expressions as exp

SETTING = "use_query_condition_cache"
#: The first release whose cache tells one lambda from another.
_FIXED_IN = (26, 12)


class ClickHouseConditionCacheForced(RuntimeError):
    """The server's query condition cache gives wrong rows, and the user connected as may not turn
    it off (a ``readonly = 1`` user, or a constraint of its profile)."""

    def __init__(self, version: str) -> None:
        self.version = version
        super().__init__(
            f"ClickHouse server {version} can leave out rows a filter matches while its setting "
            f"{SETTING} is on, and this user may not turn it off: set {SETTING} = 0 in the user's "
            "settings profile, give the user readonly = 2, or upgrade to ClickHouse 26.12 or later"
        )


def to_send(value: str | None, *, readonly: bool, version: str) -> dict[str, str]:
    """The settings that turn the cache off on a server of ``version`` whose ``system.settings``
    has it at ``value`` (None: no such setting), ``readonly`` when the user may not change it."""
    if value is None:
        return {}
    if not readonly:
        return {SETTING: "0"}
    major, minor = version.split(".")[:2]
    if value != "0" and (int(major), int(minor)) < _FIXED_IN:
        raise ClickHouseConditionCacheForced(version)
    return {}


def turn_off(client: Any) -> None:  # noqa: ANN401 -- a clickhouse-connect client
    """Turn the cache off for everything ``client`` sends. clickhouse-connect reads
    ``system.settings`` as the client opens (``server_settings``)."""
    setting = client.server_settings.get(SETTING)
    if setting is None:
        return
    sent = to_send(setting.value, readonly=bool(setting.readonly), version=client.server_version)
    for name, off in sent.items():
        client.set_client_setting(name, off)


def held(column: str) -> exp.Select:
    """The query for ``column`` (``value`` or ``readonly``) of the setting in the server's
    ``system.settings``: no row where the server has no such setting."""
    return (
        exp.select(column)
        .from_(exp.table_("settings", db="system"))
        .where(exp.column("name").eq(exp.Literal.string(SETTING)))
    )
