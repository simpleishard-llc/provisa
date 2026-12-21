# Copyright (c) 2026 Kenneth Stott
# Canary: 305f36cc-8789-4001-9855-6777cb3c68ea
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ClickHouse's query condition cache, off for the pg engine's reads through pg_clickhouse (REQ-986).

pg_clickhouse sends ClickHouse the settings of its ``pg_clickhouse.session_settings`` parameter with
every query, of every foreign server alike: it has no setting of its own per server. The server runs
a ClickHouse view's filter, which can hold a lambda, on that connection, and until 26.12 its cache
can take one lambda for another (``clickhouse_condition_cache``). So the parameter carries
``use_query_condition_cache 0`` once a server attached to the engine has the cache, and only while
no attached server would refuse the setting: one before 25.3 has no such setting and refuses its
name, and a user who may not change settings is refused any change. The parameter is given in each
engine connection's startup options, which is what ``RESET ALL`` restores.

Each server is asked through pg_clickhouse itself (``clickhouse_query``), so of the server and user
the engine reaches, with no settings of the session's sent.
"""

# Requirements: REQ-986

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import psycopg2.extensions
import sqlglot.expressions as exp

from provisa.federation.clickhouse_condition_cache import SETTING, held, to_send

GUC = "pg_clickhouse.session_settings"


class Stance(Enum):
    """What a ClickHouse server, and the user the engine reaches it as, makes of the setting."""

    LACKS = "has no such setting, and refuses its name"
    NEEDS = "has the cache, which the setting turns off"
    TAKES = "keeps the cache off already, and takes the setting as it stands"
    REFUSES = "has the cache on, and its user may not change it"


class ClickHouseServersDisagree(RuntimeError):
    """Two ClickHouse servers attached to one pg engine need the setting sent and refuse it.
    pg_clickhouse sends one set of settings to every server, so the engine cannot read both."""

    def __init__(self, needing: list[str], refusing: Mapping[str, Stance]) -> None:
        self.needing = needing
        self.refusing = dict(refusing)
        said = "; ".join(f"{server} {stance.value}" for server, stance in refusing.items())
        super().__init__(
            f"pg_clickhouse sends one set of settings to every ClickHouse server of the engine: "
            f"{', '.join(needing)} must be sent {SETTING} = 0, and {said}. Attach them to "
            "different engines, or upgrade the server to ClickHouse 25.3 or later"
        )


def stance(cur: Any, server: str) -> Stance:  # noqa: ANN401 -- a psycopg2 cursor
    """The stance of the ClickHouse server behind the foreign server ``server``, asked on ``cur``
    (autocommit) through pg_clickhouse with no session settings sent."""
    asked = held("value").select("readonly", exp.Anonymous(this="version")).sql("clickhouse")
    cur.execute("BEGIN")
    try:
        cur.execute("SET LOCAL pg_clickhouse.session_settings TO ''")
        # REQ-913: writer, a constant statement; the query asked of ClickHouse is a value, written
        # from its tree for ClickHouse.
        cur.execute(
            "SELECT ch.value, ch.readonly, ch.version FROM clickhouse_query(%s, %s) "
            "AS ch(value text, readonly integer, version text)",
            (server, asked),
        )
        rows = cur.fetchall()
    except BaseException:
        cur.execute("ROLLBACK")
        raise
    cur.execute("COMMIT")
    if not rows:
        return Stance.LACKS
    ((value, readonly, version),) = rows
    if to_send(value, readonly=bool(readonly), version=version):
        return Stance.NEEDS
    return Stance.TAKES if value == "0" else Stance.REFUSES


def session_value(stances: Mapping[str, Stance], default: str) -> str | None:
    """The ``pg_clickhouse.session_settings`` of an engine whose ClickHouse servers take
    ``stances``: pg_clickhouse's ``default`` with the cache off, or None while no server has it on."""
    needing = sorted(server for server, held in stances.items() if held is Stance.NEEDS)
    if not needing:
        return None
    refusing = {
        server: held
        for server, held in sorted(stances.items())
        if held in (Stance.LACKS, Stance.REFUSES)
    }
    if refusing:
        raise ClickHouseServersDisagree(needing, refusing)
    return f"{default}, {SETTING} 0" if default else f"{SETTING} 0"


def default_value(cur: Any) -> str:  # noqa: ANN401 -- a psycopg2 cursor
    """pg_clickhouse's own ``session_settings`` (its outer joins and IN read right under them),
    read where pg_clickhouse is loaded."""
    cur.execute("SELECT boot_val FROM pg_settings WHERE name = %s", (GUC,))
    ((value,),) = cur.fetchall()
    return value


def with_session_value(dsn: str, value: str) -> str:
    """``dsn`` with ``pg_clickhouse.session_settings`` at ``value`` in its startup options."""
    escaped = value.replace("\\", "\\\\").replace(" ", "\\ ")
    option = f"-c {GUC}={escaped}"
    if "://" in dsn:
        parts = urlsplit(dsn)
        query = parse_qsl(parts.query, keep_blank_values=True)
        held_options = [v for k, v in query if k == "options"]
        query = [(k, v) for k, v in query if k != "options"]
        query.append(("options", " ".join([*held_options, option])))
        return urlunsplit(parts._replace(query=urlencode(query)))
    held_options = psycopg2.extensions.parse_dsn(dsn).get("options")
    return psycopg2.extensions.make_dsn(
        dsn, options=option if held_options is None else f"{held_options} {option}"
    )
