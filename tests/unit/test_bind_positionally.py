# Copyright (c) 2026 Kenneth Stott
# Canary: 4e8b2c7d-6a1f-4d93-b0e5-9c3f7a2d1e68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Positional drivers get their values in placeholder-OCCURRENCE order (REQ-589): a client's SQL
may repeat or reorder $N, which binding the list as-is got wrong. REQ-913: the order is the order
the one render writes the parameter nodes in (``bind_style.bound_text``), never a text rewrite."""

# Requirements: REQ-589, REQ-913

import pytest

from provisa.compiler.params import ParametersDoNotFit
from provisa.transpiler import bind_style
from provisa.transpiler.bind_style import BindStyle
from tests.bound_statements import bound


def _bound(sql: str, values: list, style: BindStyle = bind_style.QMARK) -> tuple[str, list]:
    statement = bound(f"SELECT 1 FROM t WHERE {sql}", values, style=style)
    return statement.text.removeprefix("SELECT 1 FROM t WHERE "), list(statement.values)


def test_in_order_placeholders_keep_their_order():
    assert _bound("a = $1 AND b = $2", [1, 2]) == ("a = ? AND b = ?", [1, 2])


def test_out_of_order_placeholders_bind_the_right_values():
    assert _bound("a = $2 AND b = $1", [1, 2]) == ("a = ? AND b = ?", [2, 1])


def test_a_repeated_placeholder_binds_its_value_each_time():
    assert _bound("a = $1 OR b = $1", ["x"], bind_style.FORMAT) == (
        "a = %s OR b = %s",
        ["x", "x"],
    )


def test_ten_is_not_read_as_one():
    params = list(range(1, 11))
    assert _bound("a = $10 AND b = $1", params) == ("a = ? AND b = ?", [10, 1])


def test_occurrence_numbered_placeholders_for_oracle():
    assert _bound("a = $1 OR b = $1", [5], bind_style.NUMERIC) == ("a = :1 OR b = :2", [5, 5])


def test_a_placeholder_without_a_value_is_refused():
    with pytest.raises(ParametersDoNotFit, match=r"\$2 has no value"):
        _bound("a = $2", [1])


def test_no_params_leaves_the_sql_alone():
    assert _bound("a = 'x%'", [], bind_style.FORMAT) == ("a = 'x%'", [])


def test_a_placeholder_inside_a_literal_is_text():
    assert _bound("a = '$1' AND b = $1", [3]) == ("a = '$1' AND b = ?", [3])


def test_values_with_no_placeholder_to_bind_them_are_refused():
    """A statement with no parameter binds none of the values given: SQL Server ran it with none
    and answered "07002 COUNT field incorrect" (generic-rdbms sqlserver)."""
    with pytest.raises(ParametersDoNotFit, match="no placeholder"):
        _bound("a = 'dbo'", ["dbo"])


async def test_sql_server_listings_bind_their_schema():
    """Every SQL Server listing statement is written for SQLServerDriver's ``?`` binding
    (REQ-913: ``catalog_read``), one value per placeholder."""
    from types import SimpleNamespace

    from provisa.api.admin import introspect
    from provisa.transpiler.catalog_read import catalog_read
    from tests.bound_statements import Binds

    sent: list = []

    class _Pool(Binds):
        def __init__(self) -> None:
            super().__init__("sqlserver")

        def has(self, _sid):
            return True

        async def execute(self, _sid, statement):
            sent.append(statement)
            return SimpleNamespace(rows=[])

    pool = _Pool()
    await introspect._native_tables_rdbms("ss", "sqlserver", "dbo", pool)
    await introspect.native_columns("ss", "sqlserver", "dbo", "widgets", pool)
    pieces = introspect._SCHEMA_COLUMNS_SQL["sqlserver"]
    await pool.execute("ss", catalog_read(pool, "ss", pieces, ["dbo"]))

    assert [statement.values for statement in sent] == [("dbo",), ("dbo", "widgets"), ("dbo",)]
    assert [statement.text.count("?") for statement in sent] == [1, 2, 1]
