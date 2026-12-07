# Copyright (c) 2026 Kenneth Stott
# Canary: 4330047c-3e3a-42f5-ae3d-7448632c7e2e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Oracle's zoned timestamps, read and written as Oracle has them (REQ-2242, REQ-2050): TIMESTAMP
WITH LOCAL TIME ZONE is written as Oracle spells it, and a TIMESTAMP literal carrying a zone keeps
it. Provisa's Oracle dialect is a subclass under sqlglot's name; sqlglot's own classes are
unchanged."""

# Requirements: REQ-2242, REQ-2050

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.dialects.oracle import Oracle as StockOracle
from sqlglot.generators.oracle import OracleGenerator
from sqlglot.parsers.oracle import OracleParser

import provisa.transpiler  # noqa: F401  (Provisa's dialects are registered on import)
from provisa.transpiler.oracle_dialect import Oracle

pytestmark = pytest.mark.unit


def _oracle(sql: str) -> str:
    return sqlglot.transpile(sql, read="oracle", write="oracle")[0]


def test_the_name_oracle_is_provisas_subclass():
    assert type(Dialect.get_or_raise("oracle")) is Oracle
    assert issubclass(Oracle, StockOracle) and Oracle is not StockOracle


@pytest.mark.parametrize(
    ("sql", "written"),
    [
        ("CAST(x AS TIMESTAMP WITH LOCAL TIME ZONE)", "CAST(x AS TIMESTAMP WITH LOCAL TIME ZONE)"),
        (
            "CAST(x AS TIMESTAMP(3) WITH LOCAL TIME ZONE)",
            "CAST(x AS TIMESTAMP(3) WITH LOCAL TIME ZONE)",
        ),
        ("CAST(x AS TIMESTAMP WITH TIME ZONE)", "CAST(x AS TIMESTAMP WITH TIME ZONE)"),
        ("CAST(x AS TIMESTAMP(6) WITH TIME ZONE)", "CAST(x AS TIMESTAMP(6) WITH TIME ZONE)"),
        ("CAST(x AS TIMESTAMP)", "CAST(x AS TIMESTAMP)"),
    ],
)
def test_zoned_types_are_written_as_oracle_spells_them(sql: str, written: str):
    assert _oracle(f"SELECT {sql} FROM dual") == f"SELECT {written} FROM dual"


def test_a_local_time_zone_type_from_another_dialect_is_written_as_oracle_spells_it():
    cast = exp.cast(exp.column("x"), exp.DataType.build("TIMESTAMPLTZ"))
    assert cast.sql(dialect="oracle") == "CAST(x AS TIMESTAMP WITH LOCAL TIME ZONE)"


@pytest.mark.parametrize(
    ("literal", "written"),
    [
        (
            "TIMESTAMP '2024-01-02 03:04:05 +02:00'",
            "TO_TIMESTAMP_TZ('2024-01-02 03:04:05 +02:00', 'YYYY-MM-DD HH24:MI:SS TZH:TZM')",
        ),
        (
            "TIMESTAMP '2024-01-02 03:04:05-07:30'",
            "TO_TIMESTAMP_TZ('2024-01-02 03:04:05-07:30', 'YYYY-MM-DD HH24:MI:SSTZH:TZM')",
        ),
        (
            "TIMESTAMP '2024-01-02 03:04:05.123 +02:00'",
            "TO_TIMESTAMP_TZ('2024-01-02 03:04:05.123 +02:00', "
            "'YYYY-MM-DD HH24:MI:SS.FF6 TZH:TZM')",
        ),
        (
            "TIMESTAMP '2024-01-02 03:04:05 Europe/Paris'",
            "TO_TIMESTAMP_TZ('2024-01-02 03:04:05 Europe/Paris', 'YYYY-MM-DD HH24:MI:SS TZR')",
        ),
        # No zone: as sqlglot reads it.
        (
            "TIMESTAMP '2024-01-02 03:04:05'",
            "TO_TIMESTAMP('2024-01-02 03:04:05', 'YYYY-MM-DD HH24:MI:SS.FF6')",
        ),
    ],
)
def test_a_timestamp_literal_keeps_its_zone(literal: str, written: str):
    assert _oracle(f"SELECT {literal} FROM dual") == f"SELECT {written} FROM dual"


def test_the_zoned_literal_cast_to_local_time_zone():
    sql = (
        "SELECT TIMESTAMP '2024-01-02 03:04:05 +02:00', "
        "CAST(TIMESTAMP '2024-01-02 03:04:05 +02:00' AS TIMESTAMP WITH LOCAL TIME ZONE) FROM dual"
    )
    zoned = "TO_TIMESTAMP_TZ('2024-01-02 03:04:05 +02:00', 'YYYY-MM-DD HH24:MI:SS TZH:TZM')"
    assert _oracle(sql) == (
        f"SELECT {zoned}, CAST({zoned} AS TIMESTAMP WITH LOCAL TIME ZONE) FROM dual"
    )


def test_written_text_reads_back_to_itself():
    sql = (
        "SELECT TIMESTAMP '2024-01-02 03:04:05 +02:00', "
        "CAST(x AS TIMESTAMP(3) WITH LOCAL TIME ZONE) FROM dual"
    )
    once = _oracle(sql)
    assert _oracle(once) == once


def test_the_zoned_literal_is_a_zoned_conversion_for_other_targets():
    tree = sqlglot.parse_one("SELECT TIMESTAMP '2024-01-02 03:04:05 +02:00'", read="oracle")
    conversion = tree.find(exp.StrToTime)
    assert conversion is not None
    assert conversion.args["format"].name == "%Y-%m-%d %H:%M:%S %z"


def test_sqlglots_own_oracle_classes_are_unchanged():
    assert exp.DType.TIMESTAMPLTZ not in OracleGenerator.TYPE_MAPPING
    assert OracleGenerator.datatype_sql is not Oracle.Generator.datatype_sql
    assert (
        OracleGenerator.TRANSFORMS[exp.StrToTime] is not Oracle.Generator.TRANSFORMS[exp.StrToTime]
    )
    assert (
        OracleParser.TYPE_LITERAL_PARSERS[exp.DType.TIMESTAMP]
        is not Oracle.Parser.TYPE_LITERAL_PARSERS[exp.DType.TIMESTAMP]
    )
    assert "TZH:TZM" not in StockOracle.TIME_MAPPING
    assert StockOracle.Parser is OracleParser and StockOracle.Generator is OracleGenerator
