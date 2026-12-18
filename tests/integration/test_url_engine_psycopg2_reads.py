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

import psycopg2
import pytest

from tests.integration import engine_psycopg2_reads as reads

pytestmark = [pytest.mark.integration]


def _check(
    monkeypatch: pytest.MonkeyPatch, kind: str, url: str, otherwise: reads.Otherwise
) -> None:
    monkeypatch.setenv("PROVISA_ENGINE_URL", url)
    said = reads.differences(kind, otherwise)
    assert not said, "\n".join(said)


#: CockroachDB v24.1 has no money type, and holds an infinite timestamp as the last one it has.
#: A cursor's constant array of intervals it names a text[]; a column's it names an interval[].
_COCKROACHDB: reads.Otherwise = {
    "money": "refused 0A000",
    "infinite timestamp": "294276-12-31 23:59:59.999999",
    "infinite timestamptz": "294276-12-31 23:59:59.999999+00",
    ("interval array", "run_sync"): ["3 mons", None],
}


@pytest.mark.requires_cockroachdb
def test_cockroachdb(monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"cockroachdb://root@localhost:{os.environ['COCKROACHDB_PORT']}/defaultdb?sslmode=disable"
    _check(monkeypatch, "cockroachdb", url, _COCKROACHDB)


@pytest.mark.requires_yugabytedb
def test_yugabytedb(monkeypatch: pytest.MonkeyPatch) -> None:
    at = f"yugabyte@localhost:{os.environ['YUGABYTEDB_PORT']}/yugabyte"
    _check(monkeypatch, "yugabytedb", f"postgresql+psycopg2://{at}", {})


@pytest.mark.requires_greenplum
def test_greenplum(monkeypatch: pytest.MonkeyPatch) -> None:
    port = int(os.environ["GREENPLUM_PORT"])
    login = {"host": "localhost", "dbname": "postgres", "user": "gpadmin"}
    reads.once_up(lambda: psycopg2.connect(port=port, **login)).close()
    at = f"gpadmin@localhost:{port}/postgres"
    _check(monkeypatch, "greenplum", f"postgresql+psycopg2://{at}", {})
