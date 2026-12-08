# Copyright (c) 2026 Kenneth Stott
# Canary: 8c41e2f7-3d9a-4b15-a6e0-52f7b9d1c384
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Trino DECIMAL literal keeps the precision and scale Trino gives it (REQ-913: a statement
authored in Trino's SQL is read once and written again from its tree)."""

import pytest
import sqlglot

import provisa  # noqa: F401  (the semantic dialect is installed on import)


@pytest.mark.parametrize(
    ("literal", "written"),
    [
        ("DECIMAL '1.50'", "CAST('1.50' AS DECIMAL(3, 2))"),
        (
            "DECIMAL '-12345678901234567890.123456789'",
            "CAST('-12345678901234567890.123456789' AS DECIMAL(29, 9))",
        ),
        ("DECIMAL '2.5'", "CAST('2.5' AS DECIMAL(2, 1))"),
        ("DECIMAL '0.01'", "CAST('0.01' AS DECIMAL(2, 2))"),
        ("DECIMAL '007'", "CAST('007' AS DECIMAL(1, 0))"),
        ("DECIMAL '0'", "CAST('0' AS DECIMAL(1, 0))"),
        ("DECIMAL '+.5'", "CAST('+.5' AS DECIMAL(1, 1))"),
        ("DECIMAL '12.'", "CAST('12.' AS DECIMAL(2, 0))"),
    ],
)
def test_a_decimal_literal_keeps_its_precision_and_scale(literal: str, written: str) -> None:
    tree = sqlglot.parse_one(f"SELECT {literal}", read="trino")
    assert tree.sql("trino") == f"SELECT {written}"
    # Written again, it reads back as the same type.
    assert sqlglot.parse_one(tree.sql("trino"), read="trino").sql("trino") == f"SELECT {written}"


def test_a_nested_decimal_literal_keeps_its_type() -> None:
    sql = (
        "SELECT CAST(ROW(1, ROW('x', DECIMAL '2.5')) "
        "AS ROW(i integer, r ROW(s varchar, d decimal(3,1))))"
    )
    assert "CAST('2.5' AS DECIMAL(2, 1))" in sqlglot.parse_one(sql, read="trino").sql("trino")


def test_a_cast_to_bare_decimal_is_unchanged() -> None:
    """CAST(... AS DECIMAL) is Trino's decimal(38,0); only the literal form takes its digits."""
    assert (
        sqlglot.parse_one("SELECT CAST('1.50' AS DECIMAL)", read="trino").sql("trino")
        == "SELECT CAST('1.50' AS DECIMAL)"
    )


def test_a_decimal_literal_reaches_postgres_with_its_type() -> None:
    assert (
        sqlglot.transpile("SELECT DECIMAL '1.50'", read="trino", write="postgres")[0]
        == "SELECT CAST('1.50' AS DECIMAL(3, 2))"
    )


def test_a_literal_that_is_no_decimal_is_refused() -> None:
    with pytest.raises(sqlglot.errors.ParseError, match="is not a valid decimal literal"):
        sqlglot.parse_one("SELECT DECIMAL '1.5x'", read="trino")
