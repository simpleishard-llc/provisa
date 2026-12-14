# Copyright (c) 2026 Kenneth Stott
# Canary: 759ea0c4-66e8-4096-b2a7-bb75afa8c92b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: CockroachDB, YugabyteDB and Greenplum as the engine answer an interval, a money, a
JSON value and a date or time Python's calendar does not hold as PostgreSQL holds them, at the top
level (REQ-1867, REQ-2167, REQ-2171). Redshift: test_redshift_engine_psycopg2_reads.py; openGauss:
test_nested_values_on_pg_wire_databases.py."""

# Requirements: REQ-1867, REQ-2167, REQ-2171

from __future__ import annotations

import os
from typing import Any

import psycopg2
import pytest

from tests.integration import engine_psycopg2_reads as reads

pytestmark = [pytest.mark.integration]


def _differences(
    monkeypatch: pytest.MonkeyPatch, kind: str, url: str, otherwise: dict[str, Any]
) -> str:
    monkeypatch.setenv("PROVISA_ENGINE_URL", url)
    return "\n".join(reads.differences(kind, otherwise))


@pytest.mark.requires_cockroachdb
def test_cockroachdb(monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"cockroachdb://root@localhost:{os.environ['COCKROACHDB_PORT']}/defaultdb?sslmode=disable"
    # It has no money type.
    assert not _differences(monkeypatch, "cockroachdb", url, {"money": "refused 42704"})


@pytest.mark.requires_yugabytedb
def test_yugabytedb(monkeypatch: pytest.MonkeyPatch) -> None:
    at = f"yugabyte@localhost:{os.environ['YUGABYTEDB_PORT']}/yugabyte"
    assert not _differences(monkeypatch, "yugabytedb", f"postgresql+psycopg2://{at}", {})


@pytest.mark.requires_greenplum
def test_greenplum(monkeypatch: pytest.MonkeyPatch) -> None:
    port = int(os.environ["GREENPLUM_PORT"])
    login = {"host": "localhost", "dbname": "postgres", "user": "gpadmin"}
    reads.once_up(lambda: psycopg2.connect(port=port, **login)).close()
    at = f"gpadmin@localhost:{port}/postgres"
    assert not _differences(monkeypatch, "greenplum", f"postgresql+psycopg2://{at}", {})
