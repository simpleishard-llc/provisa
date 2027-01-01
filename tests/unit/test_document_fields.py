# Copyright (c) 2026 Kenneth Stott
# Canary: 48edc1e4-4217-4994-8e40-52440dc40ab0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.


"""A name read of a JSON column where PostgreSQL may run the statement: its JSON has no fields, so
``(meta).name`` is the call ``name(meta)``. A composite has fields, and so has JSON on an engine
that reads its members as fields."""

# Requirements: REQ-870

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.compiler.sql_validator import GovernanceRefused
from tests.unit.test_governed_sql_engine_internals import _ENGINE, _Routed, _govern_state, _state

pytestmark = pytest.mark.asyncio

_READS = [
    "SELECT (o.meta).k FROM sales.orders o",
    "SELECT (meta).k FROM sales.orders",
    "SELECT o.meta.k FROM sales.orders o",
    "SELECT meta.k FROM sales.orders",
    "SELECT (q.m).k FROM (SELECT meta AS m FROM sales.orders) q",
    "SELECT q.m.k FROM (SELECT meta AS m FROM sales.orders) q",
]


def _column(name: str, data_type: str, native: str | None = None) -> dict:
    return {
        "column_name": name,
        "data_type": data_type,
        "embedding": False,
        "native_type": native,
        "native_platform": "postgresql" if native else None,
        "visible_to": ["analyst"],
    }


def _with_meta(column: dict, source: str, dialect: str) -> SimpleNamespace:
    state = _state(["*"])
    state.tables[0]["columns"].append(column)
    state.source_types = {"pg": source}
    state.federation_engine = SimpleNamespace(**{**vars(_ENGINE), "dialect": dialect})
    return state


@pytest.mark.parametrize("sql", _READS)
@pytest.mark.parametrize(
    ("source", "dialect"),
    [("postgresql", "duckdb"), ("postgresql", "postgres"), ("mongodb", "postgres")],
)
@pytest.mark.parametrize("data_type", ["json", ""])
async def test_json_has_no_fields_where_postgresql_runs_it(
    monkeypatch, sql, source, dialect, data_type
):
    state = _with_meta(_column("meta", data_type), source, dialect)
    with pytest.raises(GovernanceRefused, match="V009"):
        await _govern_state(monkeypatch, sql, state)


@pytest.mark.parametrize("sql", _READS)
@pytest.mark.parametrize(
    ("column", "source", "dialect"),
    [
        (_column("meta", "json"), "mongodb", "duckdb"),
        (_column("meta", "json", "address"), "postgresql", "duckdb"),
        (_column("meta", "json", "address"), "postgresql", "postgres"),
    ],
)
async def test_a_column_that_has_fields_is_read_by_them(monkeypatch, sql, column, source, dialect):
    with pytest.raises(_Routed):
        await _govern_state(monkeypatch, sql, _with_meta(column, source, dialect))


@pytest.mark.parametrize("sql", _READS)
@pytest.mark.parametrize("data_type", ["json", "integer"])
async def test_a_field_of_a_column_not_served_is_refused_as_the_column(monkeypatch, sql, data_type):
    column = {**_column("meta", data_type), "visible_to": ["owner"]}
    with pytest.raises(PermissionError, match="V003"):
        await _govern_state(monkeypatch, sql, _with_meta(column, "postgresql", "duckdb"))


async def test_a_mistyped_column_is_told_as_one(monkeypatch):
    with pytest.raises(GovernanceRefused, match="'q' has no column 'idd'"):
        await _govern_state(
            monkeypatch, "SELECT q.idd FROM (SELECT id FROM sales.orders) q", _state(["*"])
        )
