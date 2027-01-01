# Copyright (c) 2026 Kenneth Stott
# Canary: 94c2d7b1-0e5f-4a36-8b71-d3f6a2c19e58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The session's zone written into what Trino and ClickHouse read of an instant (REQ-2171). ClickHouse
is held to PostgreSQL 17's table on chDB; tests/integration/test_engine_session_zone.py holds both
engines to it on their servers. DuckDB is told its zone and has no such forms."""

# Requirements: REQ-2171

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pyarrow as pa
import pytest

from tests.bound_statements import authored
from provisa.core.pg_error import PostgresError
from provisa.core.session_time_zone import StatementZone, bind_zone, reset_zone, trino_spelling
from provisa.executor.errors import FederationError
from provisa.executor.trino_flight import execute_trino_flight
from provisa.pgwire._pipeline import _kept_engine_form
from provisa.pgwire.session_zone import SessionZone
from provisa.transpiler.transpile import transpile, transpile_to_duckdb, transpile_to_trino
from tests.zaychik_double import ProxyConnection
from tests.unit.pgwire.session_zone_answers import ANSWERS, CASES, INSTANTS, sent, statement

_SESSIONS = {
    "SET TimeZone = 'America/New_York'": "America/New_York",
    "SET TimeZone = 'Asia/Kolkata'": "Asia/Kolkata",
    "SET TimeZone = 'UTC+5'": "UTC+5",
    "SET TIME ZONE -5": "-5",
    "SET TimeZone = 'UTC'": "UTC",
}
_NEW_YORK = "SET TimeZone = 'America/New_York'"
_RULED = StatementZone("EST5EDT4,M3.2.0,M11.1.0", posix="EST5EDT4,M3.2.0,M11.1.0")
_TIMESTAMP_ZONE = "timestamp(%) with time zone"


def _in_zone(zone: StatementZone | None, run: Any) -> Any:
    token = bind_zone(zone)
    try:
        return run()
    finally:
        reset_zone(token)


def _in_session(set_zone: str, run: Any) -> Any:
    return _in_zone(SessionZone(_SESSIONS[set_zone]).statement_zone(), run)


@pytest.fixture(scope="module")
def chdb_session() -> Iterator[Any]:
    from chdb import session

    # chdb's in-memory engine is one per process and lasts while any session on it is open, so
    # the table is dropped here: closing this session alone does not remove it.
    held = session.Session()
    try:
        held.query(
            "CREATE TABLE default.t (i Int32, c DateTime64(6, 'UTC'), plain DateTime64(3), "
            "s String) ENGINE = MergeTree ORDER BY i"
        )
        try:
            for i, instant in enumerate(INSTANTS):
                wall = instant.replace("+00", "")
                held.query(
                    f"INSERT INTO default.t SELECT {i}, toDateTime64('{wall}', 6, 'UTC'), "
                    f"toDateTime64('{wall}', 3, 'UTC'), 'text'"
                )
            yield held
        finally:
            held.query("DROP TABLE default.t")
    finally:
        held.close()


def _rows(held: Any, sql: str) -> list[Any]:
    named = re.sub(r" FROM t\b", " FROM default.t", sql)
    raw = held.query(named, "ArrowStream").bytes()
    return pa.ipc.open_stream(raw).read_all().column(0).to_pylist()


def _sent(value: Any, set_zone: str) -> str:
    return sent(_SESSIONS[set_zone], value)


@pytest.mark.parametrize("set_zone, name, want", [case for case in CASES if case[1] != "json"])
def test_clickhouse_answers_as_postgresql_17(chdb_session, set_zone, name, want):
    sql = _in_session(set_zone, lambda: transpile(statement(name), "clickhouse", generated=False))
    assert tuple(_sent(v, set_zone) for v in _rows(chdb_session, sql)) == want


def test_a_column_that_declares_no_zone_is_a_plain_timestamp_on_clickhouse(chdb_session):
    sql = _in_session(
        _NEW_YORK,
        lambda: transpile("SELECT plain::text FROM t ORDER BY i", "clickhouse", generated=False),
    )
    assert "-04" not in _rows(chdb_session, sql)[0]


@pytest.mark.parametrize("set_zone", [_NEW_YORK, "SET TimeZone = 'UTC'"])
def test_trino_start_of_a_microsecond_is_the_value_itself(set_zone):
    """Trino's date_trunc has no microsecond; PostgreSQL's start of a microsecond of a value held
    to the microsecond is that value, in every zone (REQ-2171)."""
    sql = _in_session(
        set_zone, lambda: transpile_to_trino(statement("microsecond"), generated=False)
    )
    assert "MICROSECOND" not in sql.upper()


@pytest.mark.parametrize("set_zone", [_NEW_YORK, "SET TimeZone = 'UTC'"])
@pytest.mark.parametrize("unit", ["second", "millisecond", "microsecond"])
@pytest.mark.parametrize("column", ["c", "plain", "plain::timestamp"])
def test_clickhouse_start_of_a_sub_minute_unit_writes_no_datetrunc(set_zone, unit, column):
    """ClickHouse 24.3's dateTrunc refuses a millisecond and a microsecond, in a branch not taken
    too; chDB's does not, so the form is held to writing none."""
    sql = _in_session(
        set_zone,
        lambda: transpile(
            f"SELECT date_trunc('{unit}', {column}) FROM t", "clickhouse", generated=False
        ),
    )
    assert "datetrunc" not in sql.lower()


@pytest.mark.parametrize("set_zone", [_NEW_YORK, "SET TimeZone = 'UTC'"])
def test_clickhouse_start_of_a_millisecond_of_a_plain_timestamp_keeps_its_fraction(
    chdb_session, set_zone
):
    chdb_session.query(
        "INSERT INTO default.t SELECT 9, toDateTime64('2026-07-01 12:00:00.567', 6, 'UTC'), "
        "toDateTime64('2026-07-01 12:00:00.567', 3, 'UTC'), 'text'"
    )
    try:
        sql = _in_session(
            set_zone,
            lambda: transpile(
                "SELECT date_trunc('millisecond', plain) FROM t WHERE i = 9",
                "clickhouse",
                generated=False,
            ),
        )
        assert _rows(chdb_session, sql)[0].microsecond == 567_000
    finally:
        chdb_session.query("ALTER TABLE default.t DELETE WHERE i = 9 SETTINGS mutations_sync = 1")


def test_clickhouse_text_of_a_text_is_that_text(chdb_session):
    sql = _in_session(
        _NEW_YORK, lambda: transpile("SELECT s::text FROM t", "clickhouse", generated=False)
    )
    assert _rows(chdb_session, sql)[0] == "text"


#: Calls nested in casts and in reads of an instant, whose ClickHouse form reads its value many times.
_NESTED = {
    "left": "left(({})::text, 3)",
    "right_of_substring": "right((substring(({})::text from 2))::text, 4)",
    "coalesce": "coalesce(({})::text, 'x')",
    "nullif": "nullif(({})::text, 'x')",
    "varchar": "lpad(({})::varchar(9), 9)",
    "date": "coalesce(({})::date, DATE '2020-01-01')",
    "hour": "extract(hour from date_trunc('hour', {}))::text",
    "second": "date_trunc('second', {})",
}


@pytest.mark.parametrize("set_zone", [_NEW_YORK, "SET TimeZone = 'UTC'"])
@pytest.mark.parametrize("name", _NESTED)
def test_clickhouse_nested_reads_grow_in_line_with_their_depth(set_zone, name):
    """Each level adds what the second adds, to a depth of 6: a value the form reads many times
    is written once, so no level multiplies the text of those within it."""
    nested, sizes = "c", []
    for _depth in range(6):
        nested = _NESTED[name].format(nested)
        read = f"SELECT {nested} FROM t"
        sizes.append(
            len(_in_session(set_zone, lambda: transpile(read, "clickhouse", generated=False)))
        )
        # Within the loop: a form that multiplies takes minutes to write at a depth of 4.
        assert sizes[-1] < 4_000 * len(sizes), sizes
    steps = [after - before for before, after in zip(sizes, sizes[1:])]
    assert max(steps) <= steps[0] + 50, sizes


@pytest.mark.parametrize("set_zone", [_NEW_YORK, "SET TimeZone = 'UTC'"])
@pytest.mark.parametrize(
    "read, want",
    [
        ("substring((left((s)::text, 3))::text from 2)", "ex"),
        ("(left((left((s)::text, 3))::text, 2))::text", "te"),
        ("(coalesce(nullif((s)::text, 'text'), 'none'))::text", "none"),
        ("(nullif((s)::text, 'text'))::text", None),
        ("(length((left((s)::text, 3))::text))::text", "3"),
    ],
)
def test_clickhouse_nested_text_casts_answer_the_text(chdb_session, set_zone, read, want):
    sql = _in_session(
        set_zone, lambda: transpile(f"SELECT {read} FROM t", "clickhouse", generated=False)
    )
    assert set(_rows(chdb_session, sql)) == {want}


@pytest.mark.parametrize("set_zone", [_NEW_YORK, "SET TimeZone = 'UTC'"])
@pytest.mark.parametrize(
    "computed, plainly",
    [
        ("(coalesce(c, c))::text", "c::text"),
        ("(coalesce((coalesce(c, c))::text, 'x'))::text", "c::text"),
        ("(coalesce(plain, plain))::text", "plain::text"),
        ("(coalesce(c, c))::date", "c::date"),
        ("extract(hour from coalesce(c, c))", "extract(hour from c)"),
        ("date_trunc('day', coalesce(c, c))", "date_trunc('day', c)"),
        ("date_trunc('second', coalesce(plain, plain))", "date_trunc('second', plain)"),
    ],
)
def test_clickhouse_reads_a_computed_instant_as_the_instant(
    chdb_session, set_zone, computed, plainly
):
    computed_rows, plain_rows = (
        _rows(
            chdb_session,
            _in_session(
                set_zone,
                lambda: transpile(  # noqa: B023 - called at once
                    f"SELECT {read} FROM t ORDER BY i", "clickhouse", generated=False
                ),
            ),
        )
        for read in (computed, plainly)
    )
    assert computed_rows == plain_rows


def test_clickhouse_groups_by_a_nested_text_cast(chdb_session):
    nested = "(left((s)::text, 3))::text"
    sql = _in_session(
        _NEW_YORK,
        lambda: transpile(
            f"SELECT {nested} FROM t GROUP BY {nested}", "clickhouse", generated=False
        ),
    )
    assert _rows(chdb_session, sql) == ["tex"]


@pytest.mark.parametrize("name", ["date", "hour", "trunc"])
def test_trino_writes_the_zone_into_each_read(name):
    sql = _in_session(_NEW_YORK, lambda: transpile_to_trino(statement(name), generated=False))
    assert "'America/New_York'" in sql
    assert _TIMESTAMP_ZONE in sql


@pytest.mark.parametrize("set_zone", [s for s in _SESSIONS if s != "SET TimeZone = 'UTC'"])
def test_trino_start_of_a_day_off_utc_names_its_unit(set_zone):
    """The session's start of a day on Trino names the unit the statement asked for: no template
    hole is left in the SQL Trino reads (REQ-913, REQ-2171)."""
    sql = _in_session(set_zone, lambda: transpile_to_trino(statement("trunc"), generated=False))
    assert "__" not in sql
    assert "date_trunc('day'" in sql.lower()


def test_trino_text_is_postgresqls_on_utc_too():
    assert _TIMESTAMP_ZONE in transpile_to_trino(statement("text"), generated=False)


@pytest.mark.parametrize(
    "name, dialect",
    [("date", "trino"), ("hour", "trino"), ("trunc", "trino"), ("hour", "clickhouse")],
)
def test_on_utc_what_already_answers_is_left_as_it_was(name, dialect):
    assert "toTimeZone" not in transpile(statement(name), dialect, generated=False)
    assert "typeof" not in transpile(statement(name), dialect, generated=False).lower()


@pytest.mark.parametrize(
    "name, typed",
    [
        ("date", pa.types.is_date),
        *(
            (unit, pa.types.is_timestamp)
            for unit in ("trunc", "second", "millisecond", "microsecond")
        ),
    ],
)
def test_on_utc_clickhouse_answers_a_date_and_an_instant_not_a_count(chdb_session, name, typed):
    """Its own Date and DateTime reach Arrow as counts of days and seconds, which pgwire would send
    as numbers: on UTC too, the date is a Date32 and the start of a unit a DateTime64."""
    sql = transpile(statement(name), "clickhouse", generated=False)
    raw = chdb_session.query(re.sub(r" FROM t\b", " FROM default.t", sql), "ArrowStream").bytes()
    assert typed(pa.ipc.open_stream(raw).schema.field(0).type)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'a'::text",
        "SELECT (a || b)::text FROM t",
        "SELECT a::int::text FROM t",
        "SELECT $1::text",
    ],
)
def test_what_the_statement_says_is_no_instant_is_not_asked_about(sql):
    assert (
        "typeof"
        not in _in_session(_NEW_YORK, lambda: transpile(sql, "trino", generated=False)).lower()
    )


def test_an_epoch_is_the_same_in_every_zone():
    sql = _in_session(
        _NEW_YORK,
        lambda: transpile("SELECT extract(epoch from c) FROM t", "trino", generated=False),
    )
    assert "America/New_York" not in sql


def test_a_zone_cast_to_varchar_of_a_length_keeps_the_length():
    sql = _in_session(
        _NEW_YORK, lambda: transpile("SELECT c::varchar(5) FROM t", "trino", generated=False)
    )
    assert sql.count("VARCHAR(5)") == 2


@pytest.mark.parametrize("dialect, engine", [("trino", "Trino"), ("clickhouse", "ClickHouse")])
def test_a_zone_the_engine_cannot_spell_is_refused_by_name(dialect, engine):
    with pytest.raises(PostgresError, match=f"{engine} cannot run this statement") as refused:
        _in_zone(_RULED, lambda: transpile(statement("hour"), dialect, generated=False))
    assert refused.value.sqlstate == "0A000"


def test_a_zone_no_engine_form_needs_is_not_refused():
    assert _in_zone(_RULED, lambda: transpile("SELECT 1 AS v FROM t", "trino", generated=False))


def test_duckdb_is_told_its_zone_and_has_no_form_of_it():
    plain = transpile_to_duckdb(statement("hour"), generated=False)
    assert (
        _in_session(_NEW_YORK, lambda: transpile_to_duckdb(statement("hour"), generated=False))
        == plain
    )


def test_an_engine_form_is_derived_again_in_another_zone():
    forms = iter(["in new york", "in kolkata"])
    memo: dict[str, Any] = {}
    state = MagicMock()

    async def derive() -> str:
        return next(forms)

    def kept() -> Any:
        return _kept_engine_form(memo, "SELECT 1", state, derive)

    import asyncio

    assert _in_session(_NEW_YORK, lambda: asyncio.run(kept())) == "in new york"
    assert _in_session(_NEW_YORK, lambda: asyncio.run(kept())) == "in new york"
    in_kolkata = _in_session("SET TimeZone = 'Asia/Kolkata'", lambda: asyncio.run(kept()))
    assert in_kolkata == "in kolkata"


_STATED_JSON = "SELECT to_json(CAST(c AS timestamptz)) AS v FROM t ORDER BY i"


@pytest.mark.parametrize("set_zone", list(_SESSIONS))
def test_trino_writes_to_json_of_a_stated_instant_in_the_session_zone(set_zone):
    sql = _in_session(set_zone, lambda: transpile_to_trino(_STATED_JSON, generated=False))
    assert "CAST(c AS JSON)" not in sql
    assert "JSON_PARSE(CONCAT('\"'" in sql
    zone = SessionZone(_SESSIONS[set_zone]).statement_zone()
    assert f"'{trino_spelling(zone) if zone is not None else 'UTC'}'" in sql


@pytest.mark.parametrize("call", ["to_json", "to_jsonb"])
@pytest.mark.parametrize("value", ["CAST(c AS timestamptz)", "now()", "(c::timestamptz)"])
def test_trino_writes_each_to_json_of_a_stated_instant(call, value):
    sql = _in_session(
        _NEW_YORK, lambda: transpile_to_trino(f"SELECT {call}({value}) FROM t", generated=False)
    )
    assert "JSON_PARSE(" in sql
    assert "'America/New_York'" in sql


@pytest.mark.parametrize(
    "value", ["ARRAY[CAST(c AS timestamptz)]", "ROW(1, c::timestamptz)", "ARRAY[ARRAY[now()]]"]
)
def test_trino_refuses_to_json_of_a_stated_instant_in_an_array_or_a_row_by_name(value):
    with pytest.raises(PostgresError, match="to_json of a timestamptz in an array") as refused:
        transpile_to_trino(f"SELECT to_json({value}) FROM t", generated=False)
    assert refused.value.sqlstate == "0A000"


def test_trino_leaves_to_json_of_a_value_not_said_to_be_an_instant_to_its_own_cast():
    assert "CAST(c AS JSON)" in _in_session(
        _NEW_YORK, lambda: transpile_to_trino("SELECT to_json(c) FROM t", generated=False)
    )


def test_trino_json_text_of_an_instant_is_postgresqls():
    """The form's text, its JSON string marks aside, read as PostgreSQL's to_json writes it."""
    sql = _in_session(_NEW_YORK, lambda: transpile_to_trino(_STATED_JSON, generated=False))
    assert "'T')" in sql  # the date and the time joined by a T
    assert "'+00:00'" in sql  # UTC's offset, which format_datetime writes Z


def test_to_json_of_an_instant_on_trino_is_refused_by_name():
    def refuse(sql: str, session: dict | None) -> None:
        raise FederationError(
            "USER_ERROR",
            "TYPE_MISMATCH",
            "line 1:8: Cannot cast timestamp(1) with time zone to json",
        )

    with pytest.raises(PostgresError, match="to_json of a timestamptz") as refused:
        execute_trino_flight(
            ProxyConnection(on_execute=refuse), authored("SELECT CAST(c AS JSON) FROM t", "trino")
        )
    assert refused.value.sqlstate == "0A000"


def test_the_table_covers_every_session_here():
    assert set(ANSWERS) == set(_SESSIONS)


_OFFSET_LITERAL = "SELECT CAST('2024-01-01 07:00:00.5+05' AS timestamptz) AS v"


@pytest.mark.parametrize("dialect", ["trino", "presto", "athena"])
@pytest.mark.parametrize("set_zone", list(_SESSIONS))
def test_a_literal_with_an_offset_is_its_instant_in_every_session(set_zone, dialect):
    """REQ-2050 writes it as its UTC wall time; the session's zone is the client's, so the text
    names UTC, which Trino reads as that instant whatever the session's zone."""
    sql = _in_session(set_zone, lambda: transpile(_OFFSET_LITERAL, dialect, generated=False))
    assert "'2024-01-01 02:00:00.500000 UTC'" in sql


@pytest.mark.parametrize("set_zone", list(_SESSIONS))
def test_a_literal_with_no_offset_is_read_in_the_session_zone(set_zone):
    sql = _in_session(
        set_zone,
        lambda: transpile(
            "SELECT CAST('2024-01-01 07:00:00' AS timestamptz)", "trino", generated=False
        ),
    )
    assert "'2024-01-01 07:00:00'" in sql


def test_a_literal_with_an_offset_on_mysql_and_clickhouse_is_their_utc_wall_time():
    """Their connections' sessions are UTC (executor/drivers/mysql.py) and their literals take no
    zone."""
    for dialect in ("mysql", "clickhouse"):
        sql = transpile(_OFFSET_LITERAL, dialect, generated=False)
        assert "'2024-01-01 02:00:00.500000'" in sql


@pytest.mark.parametrize(
    "sql, name",
    [
        ("SELECT json_agg(c::timestamptz) FROM t", "json_agg"),
        ("SELECT json_agg(CAST(c AS timestamptz) ORDER BY i) FROM t", "json_agg"),
        ("SELECT json_agg(now())", "json_agg"),
        ("SELECT json_build_object('k', c::timestamptz) FROM t", "json_build_object"),
        ("SELECT jsonb_build_object('k', (c::timestamptz)) FROM t", "jsonb_build_object"),
        ("SELECT json_build_object('k', now())", "json_build_object"),
    ],
)
def test_trino_refuses_json_of_a_stated_instant_by_name(sql, name):
    """Trino's own forms of them cast the instant to JSON, which it refuses while it types the
    statement."""
    with pytest.raises(PostgresError, match=f"^{name} of a timestamptz") as refused:
        _in_session(_NEW_YORK, lambda: transpile_to_trino(sql, generated=False))
    assert refused.value.sqlstate == "0A000"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT json_agg(c) FROM t",
        "SELECT json_build_object('k', c, 'n', c::text) FROM t",
        "SELECT json_build_object('k', CAST(c AS timestamp)) FROM t",
    ],
)
def test_trino_leaves_json_of_a_value_not_said_to_be_an_instant(sql):
    assert _in_session(_NEW_YORK, lambda: transpile_to_trino(sql, generated=False))


@pytest.mark.parametrize("dialect", ["trino", "presto", "athena"])
def test_a_range_function_reads_an_instant_that_names_utc(dialect):
    """REQ-2050, REQ-2171: a timestamptz literal names UTC on Trino, Presto and Athena; the range
    functions read it as PostgreSQL's timestamptz_in does, the instant in that zone."""
    sql = transpile(
        "SELECT pg_catalog.\"tstzrange_subdiff\"('2000-02-29 00:00:00-05'::timestamp with time zone,"
        " '2000-02-29 00:00:00-04'::timestamp with time zone) AS v",
        dialect,
        generated=False,
    )
    assert "2000-02-29 05:00:00" in sql and "2000-02-29 04:00:00" in sql
