# Copyright (c) 2026 Kenneth Stott
# Canary: c1b8e2d4-6f3a-4e07-8d55-2a9b7c4f1e30
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The functions of PostgreSQL Provisa answers by calls of its own, asked over pgwire of a launched
server whose source declares an enum: answered, and the calls themselves refused to a caller who
writes them, after the statement that holds them is kept governed (REQ-870, REQ-1877, REQ-2171)."""

# Requirements: REQ-870, REQ-1877, REQ-2167, REQ-2171

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest

from provisa.core.pg_enum import SourceEnum
from provisa.pgwire.client_statement import ClientStatement
from provisa.transpiler import pg_forms_enum
from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_http_graphql_adapter import (
    _TRIPS_TABLE,
    _launched,
    postgres,  # noqa: F401 -- a fixture
)

_LABELS = ("sad", "ok", "happy")
_OK, _SAD = "'ok'::public.mood", "'sad'::public.mood"


@pytest.fixture(scope="module")
def server(postgres) -> Iterator[WorkerBoot]:  # noqa: F811
    labels = ", ".join(f"'{label}'" for label in _LABELS)
    setup = f"{_TRIPS_TABLE}; CREATE TYPE public.mood AS ENUM ({labels})"
    with _launched(postgres, "provisa_written_calls", setup=setup) as boot:
        yield boot


@pytest.fixture
def client(server) -> Iterator[psycopg.Connection]:
    with psycopg.connect(
        host="127.0.0.1",
        port=server.ports["pgwire"],
        user="masked",
        password="provisa",
        dbname="provisa",
        autocommit=True,
    ) as conn:
        yield conn


_ANSWERED = {
    f"SELECT enum_first({_OK})::text AS v": "sad",
    f"SELECT enum_last({_OK})::text AS v": "happy",
    f"SELECT enum_larger({_OK}, {_SAD})::text AS v": "ok",
    f"SELECT enum_smaller({_OK}, {_SAD})::text AS v": "sad",
    f"SELECT max({_OK})::text AS v": "ok",
    f"SELECT min({_OK})::text AS v": "ok",
    f"SELECT enum_out({_OK})::text AS v": "ok",
    "SELECT ('12:00'::time, '14:00'::time) OVERLAPS ('13:00'::time, '15:00'::time) AS v": True,
    "SELECT pg_catalog.\"overlaps\"('2024-01-01'::timestamp, '1 day'::interval, "
    "'2024-01-03'::timestamp, '1 day'::interval) AS v": False,
    "SELECT overlaps('12:00'::time, '14:00'::time, '15:00'::time, '1 hour'::interval) AS v": False,
    "SELECT pg_catalog.setseed(0.5) AS v": "",
}


@pytest.mark.parametrize("prepare", [False, True])
@pytest.mark.parametrize("sql", list(_ANSWERED))
def test_a_function_answered_by_provisas_calls_is_served(client, sql, prepare):
    for _ in range(2):  # governed, then kept governed
        assert client.execute(sql.encode(), prepare=prepare).fetchall() == [(_ANSWERED[sql],)]


@pytest.mark.parametrize("prepare", [False, True])
def test_a_range_of_labels_is_served(client, prepare):
    for sql, count in ((f"enum_range({_OK})", 3), (f"enum_range({_OK}, NULL)", 2)):
        row = client.execute(f"SELECT {sql} AS v".encode(), prepare=prepare).fetchone()
        assert row is not None
        held = row[0].strip("{}").split(",") if isinstance(row[0], str) else row[0]
        assert held == list(_LABELS[-count:])


@pytest.mark.parametrize("prepare", [False, True])
def test_those_calls_are_refused_to_a_caller(client, postgres, server, prepare):  # noqa: F811
    with psycopg.connect(postgres.dsn(server.database)) as conn:
        oids = conn.execute(
            "SELECT oid::int, typarray::int FROM pg_type WHERE typname = 'mood'"
        ).fetchone()
    assert oids is not None
    mood = SourceEnum("public", "mood", oids[0], oids[1], _LABELS)
    for sql in (f"SELECT enum_first({_OK}) AS v", f"SELECT enum_larger({_OK}, {_SAD}) AS v"):
        client.execute(sql.encode(), prepare=prepare)
        arrived = ClientStatement(sql)
        tree = pg_forms_enum.with_source_enums(sql, arrived.required(), {("public", "mood"): mood})
        typed = arrived.written(tree).text
        assert "PG_TYPED_VALUE" in typed
        with pytest.raises(psycopg.Error, match="V009"):
            client.execute(typed.encode(), prepare=prepare)
        client.execute(sql.encode(), prepare=prepare)
