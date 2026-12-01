# Copyright (c) 2026 Kenneth Stott
# Canary: 0e7d5b3c-2a91-4f68-8c47-b5d9e1a63f72
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 MATCHING on the PostgreSQL engine: an entity's fuzzy candidates are scored by edit
distance, which Postgres computes with the fuzzystrmatch extension. The engine creates it when it
comes up and proves it runs; where it cannot, a fuzzy entity's refresh is refused by name, never
narrowed to exact matching. The extension ships in the embedded Postgres bundle."""

# Requirements: REQ-2281

from __future__ import annotations

from pathlib import Path

import psycopg2

from provisa.federation import pg_runtime
from provisa.federation.pg_backend import PgBackend


class _Cursor:
    def __init__(self, fail: bool) -> None:
        self.fail = fail
        self.executed: list[str] = []

    def execute(self, sql: str) -> None:
        self.executed.append(sql)
        if self.fail:
            raise psycopg2.Error('extension "fuzzystrmatch" is not available')

    def fetchone(self):
        return (2,)

    def close(self) -> None:
        pass


class _Con:
    def __init__(self, fail: bool = False) -> None:
        self.cur = _Cursor(fail)

    def cursor(self) -> _Cursor:
        return self.cur


def test_the_engine_creates_fuzzystrmatch_and_proves_it_runs():
    con = _Con()
    assert pg_runtime._install_fuzzy_match(con) is True
    assert con.cur.executed == [
        "CREATE EXTENSION IF NOT EXISTS fuzzystrmatch",
        "SELECT levenshtein('kitten', 'sitting')",
    ]


def test_an_engine_that_cannot_hold_it_says_so(caplog):
    caplog.set_level("INFO", logger=pg_runtime.__name__)
    assert pg_runtime._install_fuzzy_match(_Con(fail=True)) is False
    assert "fuzzystrmatch" in caplog.text


def test_the_backend_reports_what_its_runtime_proved():
    backend = PgBackend.__new__(PgBackend)
    assert backend.matches_fuzzy is False  # no runtime yet
    backend._runtime = type("R", (), {"matches_fuzzy": True})()
    assert backend.matches_fuzzy is True


def test_the_embedded_bundle_builds_and_ships_fuzzystrmatch():
    root = Path(__file__).resolve().parents[2]
    build = (root / "scripts/ci/build_pg_extensions.sh").read_text()
    assert "contrib/fuzzystrmatch" in build
    assert '"fuzzystrmatch|fuzzystrmatch|bundled|"' in build
    smoke = (root / "scripts/ci/smoke_pg_extensions.py").read_text()
    assert '"fuzzystrmatch"' in smoke
