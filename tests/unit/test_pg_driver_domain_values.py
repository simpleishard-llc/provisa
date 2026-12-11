# Copyright (c) 2026 Kenneth Stott
# Canary: 8f074521-5ca0-4768-a03c-e0436050b4e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A domain answers as its base type's value on the direct PostgreSQL read (REQ-2171). The type
fidelity bench (REQ-2396, run d8380b924f) found every value of a domain over timestamptz refused
(HTTP 500, psycopg: "timestamp too large (after year 10K): 'infinity'") once the column held
``infinity``: PostgreSQL describes a domain column by its base type, so the read is the base
type's, and the base type's loader refused the infinity for the whole column. Each bench domain is
read here from a real PostgreSQL, whole, through the driver, and written as PostgreSQL writes it."""

# Requirements: REQ-2171

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from typing import Any

import psycopg
import pytest

from provisa._encoders import json as encoders
from provisa.compiler.type_map import DateTime
from provisa.core.ir_types import infinity_of
from provisa.executor import json_encoders as je
from provisa.executor.drivers.postgresql import PostgreSQLDriver
from provisa.transpiler.bind_style import PYFORMAT
from tests.bound_statements import bound
from tests.embedded_pg import DATABASE, PASSWORD, ROLE
from tests.unit.json_encoder.cases import C

_SCHEMA = "domain_values"

# The bench's ty_domain family (demo/named/perf/bench/pg_types.py _DOMAINS), with a domain over
# each other date and time type beside it.
_SETUP = (
    f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE",
    f"CREATE SCHEMA {_SCHEMA}",
    f"CREATE DOMAIN {_SCHEMA}.bench_posint AS int CHECK (VALUE > 0)",
    f"CREATE DOMAIN {_SCHEMA}.bench_code AS text CHECK (VALUE ~ '^[A-Z]+$')",
    f"CREATE DOMAIN {_SCHEMA}.bench_price AS numeric(12,2)",
    f"CREATE DOMAIN {_SCHEMA}.bench_instant AS timestamptz",
    f"CREATE DOMAIN {_SCHEMA}.bench_doc AS jsonb",
    f"CREATE DOMAIN {_SCHEMA}.d_date AS date",
    f"CREATE DOMAIN {_SCHEMA}.d_timestamp AS timestamp",
    f"CREATE DOMAIN {_SCHEMA}.d_time AS time",
)

# (column, its domain, the bench label, the literal) in the bench's row order.
_VALUES = (
    ("c_posint", "bench_posint", "max", "2147483647"),
    ("c_posint", "bench_posint", "one", "1"),
    ("c_code", "bench_code", "letters", "'ABC'"),
    ("c_price", "bench_price", "cents", "'12.30'"),
    ("c_price", "bench_price", "big", "'9999999999.99'"),
    ("c_instant", "bench_instant", "microseconds", "'2020-01-01 22:04:05.123456-05'"),
    ("c_instant", "bench_instant", "infinity", "'infinity'"),
    ("c_instant", "bench_instant", "neg_infinity", "'-infinity'"),
    ("c_doc", "bench_doc", "object", """'{"b":1,"a":null}'"""),
    ("c_date", "d_date", "infinity", "'infinity'"),
    ("c_timestamp", "d_timestamp", "neg_infinity", "'-infinity'"),
    ("c_time", "d_time", "end_of_day", "'24:00:00'"),
)

_COLUMNS = tuple(dict.fromkeys((column, domain) for column, domain, _, _ in _VALUES))


@pytest.fixture(scope="module")
def domain_table(embedded_postgres):
    """A table of one row per bench value: the value in its own domain column, NULL in the others,
    and a row of NULLs (the bench's null label)."""
    columns = ", ".join(f"{column} {_SCHEMA}.{domain}" for column, domain in _COLUMNS)
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        for statement in _SETUP:
            conn.execute(statement)  # type: ignore[arg-type]
        conn.execute(f"CREATE TABLE {_SCHEMA}.ty_domain (label text, {columns})")  # type: ignore[arg-type]
        for column, _, label, literal in _VALUES:
            conn.execute(
                f"INSERT INTO {_SCHEMA}.ty_domain (label, {column}) "  # type: ignore[arg-type]
                f"VALUES ('{column}.{label}', {literal})"
            )
        conn.execute(f"INSERT INTO {_SCHEMA}.ty_domain (label) VALUES ('null')")  # type: ignore[arg-type]
    yield embedded_postgres
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA {_SCHEMA} CASCADE")  # type: ignore[arg-type]


async def _read(pg: Any) -> dict[str, dict[str, Any]]:  # noqa: ANN401 — the embedded server
    """Every row of the table through the direct driver, keyed by label: the whole column read at
    once, as the bench's GraphQL query reads it."""
    names = [column for column, _ in _COLUMNS]
    driver = PostgreSQLDriver()
    await driver.connect("127.0.0.1", pg.port, DATABASE, ROLE, PASSWORD)
    try:
        statement = bound(
            f"SELECT label, {', '.join(names)} FROM {_SCHEMA}.ty_domain", [], style=PYFORMAT
        )
        result = await driver.execute(statement)
    finally:
        await driver.close()
    return {row[0]: dict(zip(names, row[1:])) for row in result.rows}


def _written(value: Any, kind: str) -> Any:  # noqa: ANN401 — the JSON value
    """``value`` as the REST encoder writes a row result's cell of type ``kind``."""
    body, _ = je.rest(encoders.RowBatches([[(value,)]], [kind]), [C("v")])
    return json.loads(body)["data"][0]["v"]


async def test_every_domain_value_is_read_whole(domain_table) -> None:
    rows = await _read(domain_table)
    assert set(rows) == {f"{c}.{label}" for c, _, label, _ in _VALUES} | {"null"}
    assert all(value is None for value in rows["null"].values())


@pytest.mark.parametrize(
    "label,column,expected",
    [
        ("c_posint.max", "c_posint", 2147483647),
        ("c_posint.one", "c_posint", 1),
        ("c_code.letters", "c_code", "ABC"),
        ("c_price.cents", "c_price", Decimal("12.30")),
        ("c_price.big", "c_price", Decimal("9999999999.99")),
        (
            "c_instant.microseconds",
            "c_instant",
            dt.datetime(2020, 1, 2, 3, 4, 5, 123456, tzinfo=dt.timezone.utc),
        ),
        ("c_doc.object", "c_doc", '{"a": null, "b": 1}'),
        ("c_time.end_of_day", "c_time", "24:00:00"),
    ],
)
async def test_a_domain_value_is_its_base_types_value(
    domain_table, label: str, column: str, expected: Any
) -> None:
    rows = await _read(domain_table)
    assert rows[label][column] == expected


@pytest.mark.parametrize(
    "label,column,kind,text",
    [
        ("c_instant.infinity", "c_instant", "timestamptz", "infinity"),
        ("c_instant.neg_infinity", "c_instant", "timestamptz", "-infinity"),
        ("c_date.infinity", "c_date", "date", "infinity"),
        ("c_timestamp.neg_infinity", "c_timestamp", "timestamp", "-infinity"),
    ],
)
async def test_a_domains_infinity_is_written_as_postgresql_writes_it(
    domain_table, label: str, column: str, kind: str, text: str
) -> None:
    value = (await _read(domain_table))[label][column]
    assert infinity_of(value) == (-1 if text.startswith("-") else 1)
    assert _written(value, kind) == text
    if kind != "date":
        assert DateTime.serialize(value) == text
