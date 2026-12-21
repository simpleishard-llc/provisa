# Copyright (c) 2026 Kenneth Stott
# Canary: 4e8a1c27-93f5-4b0d-8d6e-2a71f5c90b38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: the Oracle driver reads a result as Arrow through python-oracledb's data-frame
fetch against a live Oracle Free (REQ-2194), with the types the statement declares, LOBs included,
materialized (``execute``) and streamed (``open_stream``); a type python-oracledb has no Arrow
form for is cast in the database (ROWID and UROWID to their text, JSON to its text typed as JSON,
XMLTYPE to its text), and an object type, a BFILE and a nested cursor are refused by name.

The harness provisions the oracle container (requires_oracle marker, docker-compose.test.yml,
gvenzl/oracle-free:slim)."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from decimal import Decimal

import oracledb  # pyright: ignore[reportMissingImports]
import pyarrow as pa
import pytest

from provisa.core.ir_types import interval_value
from provisa.executor.drivers.oracle import OracleDriver
from provisa.executor.drivers.oracle_arrow import OracleArrowUnsupported
from provisa.executor.result import ArrowResult

pytestmark = [pytest.mark.integration, pytest.mark.requires_oracle, pytest.mark.asyncio]

_SERVICE = "FREEPDB1"
_TABLE = "provisa_arrow_types"
_DROP = (
    f"BEGIN EXECUTE IMMEDIATE 'DROP TABLE {_TABLE}'; EXCEPTION WHEN OTHERS THEN "
    "IF SQLCODE != -942 THEN RAISE; END IF; END;"
)
_COLUMNS = (
    "amount NUMBER(10,2), qty NUMBER(9), score NUMBER, ratio BINARY_DOUBLE, "
    "born DATE, seen TIMESTAMP(9), at_ltz TIMESTAMP WITH LOCAL TIME ZONE, "
    "at_tz TIMESTAMP(6) WITH TIME ZONE, note CLOB, nnote NCLOB, photo BLOB, label VARCHAR2(20), "
    "span_ym INTERVAL YEAR TO MONTH, span_ds INTERVAL DAY TO SECOND"
)
_ROW = (
    "12.50, 42, 1.5, 2.25, DATE '2026-01-02', "
    "TIMESTAMP '2026-01-02 03:04:05.123456789', "
    "TIMESTAMP '2026-03-01 12:00:00 +00:00', "
    "TIMESTAMP '2026-03-01 12:00:00 -05:00', "
    "TO_CLOB('a long text'), TO_NCLOB('texte'), HEXTORAW('89504E47'), 'x', "
    "INTERVAL '1-2' YEAR TO MONTH, INTERVAL '3 04:05:06' DAY TO SECOND"
)


def _dsn() -> str:
    return oracledb.makedsn("localhost", int(os.environ["ORACLE_PORT"]), service_name=_SERVICE)


@pytest.fixture
async def driver():
    seed = oracledb.connect(user="system", password="provisa", dsn=_dsn())
    seed.autocommit = True
    cur = seed.cursor()
    cur.execute(_DROP)
    cur.execute(f"CREATE TABLE {_TABLE} (id NUMBER(9) PRIMARY KEY, {_COLUMNS})")
    cur.execute(f"INSERT INTO {_TABLE} VALUES (1, {_ROW})")
    nulls = ", ".join("NULL" for _ in _COLUMNS.split(", "))
    cur.execute(f"INSERT INTO {_TABLE} VALUES (2, {nulls})")
    drv = OracleDriver()
    await drv.connect(
        "localhost", int(os.environ["ORACLE_PORT"]), _SERVICE, "system", "provisa", max_pool=2
    )
    try:
        yield drv
    finally:
        await drv.close()
        cur.execute(_DROP)
        seed.close()


def _ora(sql: str):
    """The test's own Oracle SQL, read once and written from its tree for the driver (REQ-913).
    Written from its tree every identifier is quoted, so the statements name the tables and
    columns in the case Oracle stored them (unquoted at CREATE: upper case); a pseudocolumn
    (ROWID) is written bare, as Oracle reads it only unquoted."""
    import sqlglot
    import sqlglot.expressions as exp
    from sqlglot.dialects.oracle import Oracle

    from provisa.transpiler.transpile import Lowered

    tree = sqlglot.parse_one(sql, read="oracle")
    for column in list(tree.find_all(exp.Column)):
        if not column.table and column.name.upper() in Oracle.PSEUDOCOLUMNS:
            column.replace(exp.Pseudocolumn(this=column.this.copy()))
    return Lowered(tree, "oracle").bound(OracleDriver.bind_style, ())


_SELECT = _ora(
    "SELECT AMOUNT, QTY, SCORE, RATIO, BORN, SEEN, AT_LTZ, AT_TZ, NOTE, NNOTE, PHOTO, LABEL, "
    f"SPAN_YM, SPAN_DS FROM {_TABLE.upper()} ORDER BY ID"
)

_EXPECTED_TYPES = {
    "amount": pa.decimal128(10, 2),
    "qty": pa.decimal128(9, 0),
    "score": pa.float64(),
    "ratio": pa.float64(),
    "born": pa.timestamp("s"),
    "seen": pa.timestamp("ns"),
    "at_ltz": pa.timestamp("us", tz="UTC"),
    "at_tz": pa.timestamp("us", tz="UTC"),
    "note": pa.large_string(),
    "nnote": pa.large_string(),
    "photo": pa.large_binary(),
    "label": pa.large_string(),
    "span_ym": pa.month_day_nano_interval(),
    "span_ds": pa.month_day_nano_interval(),
}

_EXPECTED_ROWS = [
    (
        Decimal("12.50"),
        Decimal(42),
        1.5,
        2.25,
        datetime(2026, 1, 2),
        datetime(2026, 1, 2, 3, 4, 5, 123456),
        datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc),
        datetime(2026, 3, 1, 17, 0, tzinfo=timezone.utc),
        "a long text",
        "texte",
        b"\x89PNG",
        "x",
        interval_value(14, 0, 0),
        interval_value(0, 3, (4 * 3600 + 5 * 60 + 6) * 1_000_000),
    ),
    (None,) * 14,
]


async def test_a_result_is_read_as_arrow_with_its_declared_types(driver):
    result = await driver.execute(_SELECT)
    assert isinstance(result, ArrowResult)
    assert {f.name: f.type for f in result.table.schema} == _EXPECTED_TYPES
    assert result.rows == _EXPECTED_ROWS


async def test_a_stream_reads_the_same_rows_from_arrow_batches(driver):
    stream = await driver.open_stream(_SELECT)
    rows: list[tuple] = []
    try:
        while batch := await stream.fetch(1):
            rows.extend(batch)
    finally:
        await stream.close()
    assert stream.column_names == list(_EXPECTED_TYPES)
    assert rows == _EXPECTED_ROWS


# No column of it is cast in the database, so the statement fetched is, to the letter, the one
# that was described.
_LOB_SELECT = _ora(f"SELECT ID, NOTE, NNOTE, PHOTO, LABEL, BORN FROM {_TABLE.upper()} ORDER BY ID")
_LOB_ROWS = [
    (Decimal(1), "a long text", "texte", b"\x89PNG", "x", datetime(2026, 1, 2)),
    (Decimal(2), None, None, None, None, None),
]


async def test_lobs_are_read_by_the_statement_as_it_was_described(driver):
    for _ in range(3):  # a first read, and one that finds the statement cached
        assert (await driver.execute(_LOB_SELECT)).rows == _LOB_ROWS
        stream = await driver.open_stream(_LOB_SELECT)
        try:
            assert list(await stream.fetch(10)) == _LOB_ROWS
        finally:
            await stream.close()


async def test_a_column_null_by_describe_is_read(driver):
    result = await driver.execute(_ora("SELECT NULL AS nothing, 1 AS one FROM DUAL"))
    assert result.column_names == ["nothing", "one"]
    assert result.rows == [(None, 1.0)]


_CAST_TABLE = "provisa_arrow_casts"
_POINT = "provisa_arrow_point"


def _drop(kind: str, name: str, missing: int) -> str:
    return (
        f"BEGIN EXECUTE IMMEDIATE 'DROP {kind} {name}'; EXCEPTION WHEN OTHERS THEN "
        f"IF SQLCODE != {missing} THEN RAISE; END IF; END;"
    )


@pytest.fixture
async def cast_driver(driver):
    seed = oracledb.connect(user="system", password="provisa", dsn=_dsn())
    seed.autocommit = True
    cur = seed.cursor()
    cur.execute(_drop("TABLE", _CAST_TABLE, -942))
    cur.execute(_drop("TYPE", _POINT, -4043))
    cur.execute(f"CREATE TYPE {_POINT} AS OBJECT (x NUMBER, y NUMBER)")
    cur.execute(
        f"CREATE TABLE {_CAST_TABLE} (id NUMBER(9) PRIMARY KEY, urid UROWID, doc JSON, "
        f"page XMLTYPE, at {_POINT}) TABLESPACE USERS"
    )
    cur.execute(
        f"INSERT INTO {_CAST_TABLE} VALUES (1, NULL, JSON('{{\"a\":[1,2]}}'), "
        f"XMLTYPE('<p>x</p>'), {_POINT}(1, 2))"
    )
    cur.execute(f"UPDATE {_CAST_TABLE} SET urid = ROWID")
    cur.execute(f"INSERT INTO {_CAST_TABLE} VALUES (2, NULL, NULL, NULL, NULL)")
    cur.execute(f"SELECT ROWIDTOCHAR(ROWID) FROM {_CAST_TABLE} WHERE id = 1")
    (rowid,) = cur.fetchone()
    try:
        yield driver, rowid
    finally:
        cur.execute(_drop("TABLE", _CAST_TABLE, -942))
        cur.execute(_drop("TYPE", _POINT, -4043))
        seed.close()


_CAST_SELECT = _ora(f"SELECT ROWID AS rid, URID, DOC, PAGE FROM {_CAST_TABLE.upper()} ORDER BY ID")


async def test_rowid_urowid_json_and_xmltype_are_cast_in_the_database_and_read(cast_driver):
    drv, rowid = cast_driver
    result = await drv.execute(_CAST_SELECT)
    assert isinstance(result, ArrowResult)
    assert result.column_names == ["rid", "urid", "doc", "page"]
    schema = result.table.schema
    assert pa.types.is_string(schema.field("rid").type) or pa.types.is_large_string(
        schema.field("rid").type
    )
    assert isinstance(schema.field("doc").type, pa.JsonType)  # typed as JSON
    assert result.rows[0][0] == rowid
    assert result.rows[0][1] == rowid
    assert result.rows[0][2] == '{"a":[1,2]}'
    assert result.rows[0][3].strip() == "<p>x</p>"
    assert result.rows[1][1:] == (None, None, None)


async def test_a_streamed_cast_column_reads_the_same_rows(cast_driver):
    drv, _ = cast_driver
    expected = (await drv.execute(_CAST_SELECT)).rows
    stream = await drv.open_stream(_CAST_SELECT)
    rows: list[tuple] = []
    try:
        while batch := await stream.fetch(1):
            rows.extend(batch)
    finally:
        await stream.close()
    assert rows == expected


async def test_an_object_type_column_is_refused_by_name(cast_driver):
    drv, _ = cast_driver
    with pytest.raises(OracleArrowUnsupported) as refused:
        await drv.execute(_ora(f"SELECT ID, AT FROM {_CAST_TABLE.upper()}"))
    assert refused.value.column == "at"
    assert refused.value.type_name == "DB_TYPE_OBJECT"
    # The pool still serves the next statement.
    assert (await drv.execute(_ora(f"SELECT COUNT(*) AS n FROM {_CAST_TABLE.upper()}"))).rows == [
        (2.0,)
    ]


async def test_a_bfile_is_refused_by_name(driver):
    with pytest.raises(OracleArrowUnsupported) as refused:
        await driver.execute(_ora("SELECT BFILENAME('DATA_PUMP_DIR', 'none') AS f FROM DUAL"))
    assert refused.value.column == "f"
    assert refused.value.type_name == "DB_TYPE_BFILE"


_PARSES = (
    "SELECT n.name, s.value FROM v$mystat s JOIN v$statname n ON n.statistic# = s.statistic# "
    "WHERE n.name IN ('parse count (total)', 'parse count (hard)')"
)
_TIMED_SELECT = f"SELECT ID, AMOUNT, LABEL, BORN FROM {_TABLE.upper()} ORDER BY ID"
_TIMED_READS = 200


async def test_what_parsing_a_described_statement_again_costs_a_query(driver, capsys):
    """arrow_statement prepares a described statement again uncached, so its fetch parses it once
    more (the LOB misreading it avoids: test_lobs_are_read_by_the_statement_as_it_was_described).
    Measured on a statement with no LOB, which reads the same either way: the time a read takes
    and the parses the session counts, with and without that prepare. A passing run states the
    figures in its log."""
    import statistics
    import time

    del driver  # its fixture seeds the table
    conn = oracledb.connect(user="system", password="provisa", dsn=_dsn())
    stats = conn.cursor()

    def parses() -> dict[str, int]:
        stats.execute(_PARSES)
        return {name: int(value) for name, value in stats.fetchall()}

    def read(again: bool) -> pa.Table:
        with conn.cursor() as cur:
            cur.parse(_TIMED_SELECT)
            assert cur.description
            if again:
                cur.prepare(_TIMED_SELECT, cache_statement=False)
        return pa.table(conn.fetch_df_all(_TIMED_SELECT, fetch_decimals=True))

    try:
        assert read(True).equals(read(False))  # the same rows either way
        parses()
        idle = [parses() for _ in range(2)]  # what reading the counts itself counts
        noise = {k: idle[1][k] - idle[0][k] for k in idle[0]}
        times: dict[bool, list[float]] = {True: [], False: []}
        counted: dict[bool, dict[str, int]] = {}
        for again in (False, True):
            before = parses()
            for _ in range(_TIMED_READS):
                started = time.perf_counter()
                read(again)
                times[again].append((time.perf_counter() - started) * 1000)
            after = parses()
            counted[again] = {k: after[k] - before[k] - noise[k] for k in after}
        for again in (True, False):  # once more each, in the other order, for the times alone
            for _ in range(_TIMED_READS):
                started = time.perf_counter()
                read(again)
                times[again].append((time.perf_counter() - started) * 1000)
    finally:
        stats.close()
        conn.close()
    median = {again: statistics.median(times[again]) for again in times}
    with capsys.disabled():  # the run's record, in the log whether the test passes or not
        print(
            f"\n[oracle re-parse] {_TIMED_READS} reads each: cached median "
            f"{median[False]:.3f} ms, parses {counted[False]}; prepared again median "
            f"{median[True]:.3f} ms, parses {counted[True]}; cost per query "
            f"{median[True] - median[False]:.3f} ms, "
            f"{(counted[True]['parse count (total)'] - counted[False]['parse count (total)']) / _TIMED_READS:.2f} "
            "parses"
        )
    # Both counted every read: the measurement is of what it claims.
    assert counted[True]["parse count (total)"] >= _TIMED_READS
