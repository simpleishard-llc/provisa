# Copyright (c) 2026 Kenneth Stott
# Canary: c03dde83-494c-4fba-9c0c-0edc86f653eb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A date or a timestamp written in a statement's text is bound only where its source compares
the bound value as it compares the text (REQ-1877, amended 2026-12-14).

A ClickHouse ``DateTime('<zone>')`` reads a literal in its own zone and a bound ``DateTime64`` in
the session's; SQL Server compares a bound ``datetime2`` with a ``datetime`` at another precision;
Oracle reads a literal by its NLS format. Registration records none of these native types (each
registers as ``timestamp``), so the source's kind decides."""

from __future__ import annotations

import pytest

from provisa.compiler.result_shape import registered_type
from provisa.core.ir_types import column_typing
from provisa.pgwire import statement_shape
from tests.statement_forms import ASKED_MOMENTS, MOMENT_FORMS, on_its_own_text
from tests.unit.test_governed_plan_stages import pipeline  # noqa: F401
from tests.unit.test_statement_shape import _built, _columns, _sql


def _registered(native: str, platform: str):
    """The type a column of ``native`` on a ``platform`` source registers as, as registration
    records it."""
    typing = column_typing(native, platform)
    return registered_type(typing.data_type, typing.native_type)


@pytest.mark.parametrize(
    ("platform", "native"),
    [
        ("sqlserver", "datetime"),
        ("sqlserver", "datetime2"),
        ("sqlserver", "smalldatetime"),
        ("sqlserver", "date"),
        ("oracle", "TIMESTAMP(6)"),
        ("oracle", "TIMESTAMP"),
        ("oracle", "DATE"),
        ("clickhouse", "DateTime('UTC')"),
        ("clickhouse", "DateTime64(3, 'Asia/Kolkata')"),
        ("clickhouse", "DateTime"),
        ("mysql", "datetime"),
        ("postgresql", "timestamp with time zone"),
    ],
)
def test_a_moment_its_source_reads_otherwise_when_bound_is_not_lifted(platform, native):
    assert statement_shape._operand_of(_registered(native, platform), platform) is None


@pytest.mark.parametrize(
    ("platform", "native", "kind"),
    [
        ("postgresql", "date", "date"),
        ("postgresql", "timestamp", "timestamp"),
        ("postgresql", "timestamp(3)", "timestamp"),
        ("duckdb", "DATE", "date"),
        ("duckdb", "TIMESTAMP", "timestamp"),
        ("clickhouse", "Date", "date"),
        ("clickhouse", "Date32", "date"),
    ],
)
def test_a_moment_its_source_reads_alike_when_bound_is_lifted(platform, native, kind):
    operand = statement_shape._operand_of(_registered(native, platform), platform)
    assert operand == statement_shape.Operand(kind)


def test_a_moment_of_a_source_of_no_known_kind_is_not_lifted():
    assert statement_shape._operand_of(registered_type("date", None), None) is None
    assert statement_shape._operand_of(registered_type("timestamp", None), None) is None


def test_a_source_kind_decides_moments_alone():
    """Every other operand is as it was on every source."""
    for platform in ("sqlserver", "oracle", "clickhouse", None):
        assert statement_shape._operand_of(registered_type("integer", None), platform) == (
            statement_shape.Operand("integer", -(2**31), 2**31 - 1)
        )
        assert statement_shape._operand_of(registered_type("text", None), platform) == (
            statement_shape.Operand("text")
        )


def _on(p, platform: str):
    _columns(p=p)
    p.state.source_types["pg"] = platform
    return p


_STAMP = "SELECT o.id FROM sales.orders AS o WHERE o.stamp >= '2024-01-0{} 10:00:00'"
_PLACED = "SELECT o.id FROM sales.orders AS o WHERE o.placed >= '2024-01-0{}'"


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("platform", ["sqlserver", "oracle", "clickhouse"])
async def test_a_timestamp_of_such_a_source_stays_in_the_text(pipeline, ask, platform):  # noqa: F811
    p = _on(pipeline, platform)
    for value in (1, 2, 3):
        plan = await ask(p, _STAMP.format(value))
        assert not plan.exec_params, plan.sql
    assert p.calls["govern"] == 3


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("platform", ["sqlserver", "oracle"])
async def test_a_date_of_such_a_source_stays_in_the_text(pipeline, ask, platform):  # noqa: F811
    p = _on(pipeline, platform)
    for value in (1, 2, 3):
        plan = await ask(p, _PLACED.format(value))
        assert not plan.exec_params, plan.sql
    assert p.calls["govern"] == 3


@pytest.mark.parametrize("ask", [_sql, _built])
async def test_a_clickhouse_date_is_lifted(pipeline, ask):  # noqa: F811
    p = _on(pipeline, "clickhouse")
    plans = [await ask(p, _PLACED.format(value)) for value in (1, 2, 3)]
    assert p.calls["govern"] == 2
    assert plans[2].exec_params, plans[2].sql


# -- on ClickHouse (chdb), in a session zone other than the column's -----------------------------

_ZONE = "Asia/Kolkata"
#: ``stamp`` holds its zone, as a ClickHouse table registered with ``DateTime('UTC')`` does.
_TABLE = (
    "CREATE TABLE sales.orders (id Int32, placed Date, stamp DateTime('UTC'))"
    " ENGINE = MergeTree ORDER BY id"
)
_ROWS = (
    "INSERT INTO sales.orders VALUES (1, '2024-01-01', '2024-01-01 10:00:00'),"
    " (2, '2024-01-02', '2024-01-01 10:00:00'), (3, '2024-01-03', '2024-01-02 00:00:00')"
)
_CLICKHOUSE_FORMS = sorted(
    form
    for form, sql in MOMENT_FORMS.items()
    if ("o.stamp" in sql or "o.placed" in sql)
    and not any(other in sql for other in ("o.instant", "o.ref", "o.region"))
)


@pytest.fixture(scope="module")
def clickhouse():
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime

    runtime = ClickHouseFederationRuntime.embedded()
    for statement in (
        "CREATE DATABASE IF NOT EXISTS sales",
        "DROP TABLE IF EXISTS sales.orders",
        _TABLE,
        _ROWS,
    ):
        runtime.run_sync(_bound(statement, [])).rows
    yield runtime
    runtime.close()


def _bound(sql: str, values: list):
    """``sql`` (PostgreSQL, its values ``$1`` ...) as the ClickHouse engine sends it, in the
    session zone ``_ZONE``."""
    import sqlglot

    from provisa.federation.clickhouse_runtime import _with_setting
    from provisa.federation.engine import build_clickhouse_engine

    if sql.startswith(("CREATE", "DROP", "INSERT")):
        tree = sqlglot.parse_one(sql, read="clickhouse")
    else:
        tree = _with_setting(sqlglot.parse_one(sql, read="postgres"), "session_timezone", _ZONE)
    return build_clickhouse_engine().backend.bound_physical(tree, values)


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("form", _CLICKHOUSE_FORMS)
async def test_every_moment_form_answers_on_clickhouse_as_its_text_does(
    pipeline,  # noqa: F811
    clickhouse,
    ask,
    form,
):
    """In a session zone that is not the column's: rows, or the refusal, of each value's own
    text."""
    p = _on(pipeline, "clickhouse")

    async def answered(plan):
        try:
            made = await plan
            ran = clickhouse.run_sync(_bound(made.sql, list(made.exec_params or [])))
            return sorted(map(str, ran.rows))
        except Exception as refused:  # noqa: BLE001 -- compared: a refusal is the text's own too
            return type(refused).__name__

    for values in ASKED_MOMENTS:
        sql = MOMENT_FORMS[form].format(*values)
        own = await answered(on_its_own_text(p, ask, sql))
        assert await answered(ask(p, sql)) == own, (values, sql)
