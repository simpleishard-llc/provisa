# Copyright (c) 2026 Kenneth Stott
# Canary: c0bfa5b2-923c-48f3-9574-16b9fbcada6c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The error of a function Provisa refuses by name is told in its words, as Trino and a ClickHouse
server raise it: the calls of release 523's function conformance run that were told "feature not
supported (SQLSTATE 0A000)" (REQ-2087, REQ-2167, amended 2026-12-26). DuckDB, chDB and the control
plane run theirs in tests/unit/test_function_refusals_told.py."""

# Requirements: REQ-2087, REQ-2167

from __future__ import annotations

import os
from collections.abc import Callable

import pytest

from provisa.executor.errors import FederationError
from provisa.federation.clickhouse_runtime import _ServerBackend
from provisa.security.source_errors import source_errors
from tests.unit.pgwire.refused_by_name_calls import calls_on, statement, told_by_name

pytestmark = [pytest.mark.integration]


def _otherwise(engine: str, run: Callable[[str], object]) -> dict[str, str]:
    """What each call refused by name on ``engine`` is told instead of its refusal."""
    said: dict[str, str] = {}
    for sql in calls_on(engine):
        written = statement(sql, engine)
        try:
            with source_errors(written):
                said[sql] = f"answered {run(written.text)}"
        except Exception as error:  # noqa: BLE001 -- what a client is told is what is compared
            if not told_by_name(error, engine):
                said[sql] = f"{getattr(error, 'sqlstate', None)} {error}"
    return said


@pytest.mark.requires_trino
def test_refusals_by_name_are_told_in_their_words_on_trino(trino_conn):
    def run(sql: str) -> object:
        cursor = trino_conn.cursor()
        try:
            cursor.execute(sql)
            return cursor.fetchall()
        except Exception as error:
            raise FederationError.from_engine_error(error) from error

    assert _otherwise("trino", run) == {}


@pytest.mark.requires_clickhouse
def test_refusals_by_name_are_told_in_their_words_on_a_clickhouse_server():
    backend = _ServerBackend(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
    )
    try:
        assert _otherwise("clickhouse", backend.query) == {}
    finally:
        backend.close()
