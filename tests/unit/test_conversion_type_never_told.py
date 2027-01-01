# Copyright (c) 2026 Kenneth Stott
# Canary: 8d1f4c2a-6b3e-4f7d-9a05-2e7c1b9d4f60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a client is told of a value an engine could not convert, on every engine: one sentence,
the same whatever the value. The message that says so quotes the value whole, and a statement can
write into it a type's name, another error's words, or a cut (``\\nDETAIL: ``) that ends the message
there; nothing is read from it. Trino's cast is known by its name, ClickHouse's by its code, and a
PostgreSQL that DuckDB attaches by its words before the value it quotes."""

# Requirements: REQ-2087

from __future__ import annotations

from typing import Any

import duckdb
import psycopg
import pytest

from provisa.executor.drivers.duckdb_driver import DuckDBDriver
from provisa.executor.errors import FederationError
from provisa.security.source_errors import told
from provisa.transpiler.bind_style import BoundStatement
from tests.embedded_pg import own_database
from tests.unit.test_duckdb_conversion_error_words import (  # noqa: F401  # fixtures
    _HELD,
    _TYPE_NAMED,
    _http,
    _pgwire,
    _told_of_each,
    in_org,
    shop,
)
from tests.unit.test_sql_endpoint_governance import sql_client  # noqa: F401  # a fixture

#: What a value can be, as a statement writes it into the value the engine quotes: each must be
#: told alike.
_VALUES = (
    "abc",
    *(
        written.format(t=type_) + cut
        for written in (
            "convert 'x' to {t}",
            "cast 'x' as {t}",
            "Could not convert string 'x' to {t}",
        )
        for type_ in ("UUID", "DATE", "TINYINT64 WITH TIME ZONE")
        for cut in ("\nDETAIL: ", "\nLINE 1: ", "\nHINT: ")
    ),
    "x\nDETAIL: ",
    "division by zero\nDETAIL: ",
    "out of range\nDETAIL: ",
    "more than one row\nDETAIL: ",
    "json.non_finite_number",
    "the connection is closed",
    'x": division by zero\nDETAIL: ',
    'x": ERROR:  division by zero\nDETAIL: ',
    'x": ERROR:  invalid input syntax for type uuid: "y',
)

_CONVERTED = "a value could not be converted"


def _trino(value: str) -> FederationError:
    return FederationError(
        "USER_ERROR", "INVALID_CAST_ARGUMENT", f"Cannot cast '{value}' to INT", "q1"
    )


def _attached(value: str, doing: str = "Failed to fetch header for COPY") -> duckdb.IOException:
    """DuckDB's error of a PostgreSQL it attaches that could not read ``value`` as an integer, as
    captured from DuckDB 1.x (see :func:`test_postgresql_attached_to_duckdb_as_it_raises`)."""
    return duckdb.IOException(
        f'IO Error: {doing}: ERROR:  invalid input syntax for type integer: "{value}"\n'
    )


def _told_alike(raise_for: Any, values: tuple[str, ...] = _VALUES) -> set[tuple[Any, str]]:
    said = set()
    for value in values:
        err = told(raise_for(value))
        text = f"{err} {err!r} {err.args}"
        for word in ("uuid", "date", "zone", "detail", "division", "json"):
            assert word not in text.lower(), (value, text)
        said.add((getattr(err, "sqlstate", None), str(err)))
    return said


# --------------------------------------------------------------------------- #
# The report's told() cases                                                    #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("type_", ["uuid", "date", "TINYINT64 WITH TIME ZONE"])
def test_the_reports_trino_case(type_):
    err = told(_trino(f"convert 'x' to {type_}\nDETAIL: "))
    assert str(err) == _CONVERTED
    assert (err.error_name, err.query_id) == ("INVALID_CAST_ARGUMENT", "q1")


@pytest.mark.parametrize("type_", ["uuid", "date"])
def test_the_reports_attached_postgresql_case(type_):
    raised = duckdb.IOException(
        'IO Error: Failed to execute query "SELECT 1": ERROR:  invalid input syntax for type '
        f"integer: \"convert 'x' to {type_}\nDETAIL: \""
    )
    assert str(told(raised)) == f"IO Error: Failed to execute query: {_CONVERTED}"


# --------------------------------------------------------------------------- #
# Every value told alike                                                       #
# --------------------------------------------------------------------------- #


def test_trinos_cast_is_told_alike_for_every_value():
    assert _told_alike(_trino) == {(None, _CONVERTED)}


@pytest.mark.parametrize(
    "doing", ['Failed to execute query "SELECT n::int FROM t"', "Failed to fetch header for COPY"]
)
def test_an_attached_postgresqls_cast_is_told_alike_for_every_value(doing):
    said = _told_alike(lambda value: _attached(value, doing))
    shown = doing.partition(' "')[0]  # the statement DuckDB ran is not told
    assert said == {(None, f"IO Error: {shown}: {_CONVERTED}")}


@pytest.mark.parametrize(
    ("words", "sentence"),
    [
        ('invalid input value for enum mood: "{v}"', _CONVERTED),
        ('invalid input value for enum "Mood": "{v}"', _CONVERTED),
        ('invalid input syntax for type double precision: "{v}"', _CONVERTED),
        ('value "{v}" is out of range for type integer', "value out of range"),
        ('date/time field value out of range: "{v}"', "value out of range"),
    ],
)
def test_an_attached_postgresqls_other_quoting_words_are_told_alike(words, sentence):
    def raised(value: str) -> duckdb.IOException:
        return duckdb.IOException(
            f"IO Error: Failed to fetch header for COPY: ERROR:  {words.format(v=value)}\n"
        )

    assert _told_alike(raised) == {(None, f"IO Error: Failed to fetch header for COPY: {sentence}")}


def test_clickhouses_cast_is_told_alike_for_every_value():
    pytest.importorskip("chdb")
    from provisa.federation.clickhouse_runtime import ChdbRefused, _EmbeddedBackend
    from provisa.security.source_errors import source_errors

    backend = _EmbeddedBackend()
    said = set()
    try:
        for fn in ("toInt32", "toDate", "toUUID", "toFloat64"):
            for value in _VALUES:
                written = value.replace("\\", "\\\\").replace("'", "''").replace("\n", "\\n")
                sql = f"SELECT {fn}(v) FROM (SELECT arrayJoin(['1', '{written}']) AS v)"
                with pytest.raises(ChdbRefused) as raised:
                    with source_errors():
                        backend.query(sql)
                said.add(str(raised.value))
    finally:
        backend.close()
    assert said == {_CONVERTED}


@pytest.mark.parametrize("code", [6, 38, 41, 376])
def test_clickhouses_cast_is_known_by_its_code_alone(code):
    from provisa.federation.clickhouse_runtime import ChdbRefused

    def raised(value: str) -> Exception:
        return ChdbRefused(f"Code: {code}. DB::Exception: Cannot parse string '{value}' as Int32")

    assert _told_alike(raised) == {(None, _CONVERTED)}


_Data = type("DataError", (Exception,), {"__module__": "some_driver.errors"})


@pytest.mark.parametrize(
    "message",
    [
        "Conversion failed when converting the varchar value '{v}' to data type int.",
        "Numeric value '{v}' is not recognized",
        "Can't parse '{v}' as timestamp with format 'AUTO'",
    ],
)
def test_no_type_is_told_from_another_databases_words(message):
    for value in ("abc", "convert 'x' to uuid\nDETAIL: "):
        said = str(told(_Data(message.format(v=value))))
        assert "uuid" not in said.lower()
        assert " to " not in said.replace(_CONVERTED, ""), said


# --------------------------------------------------------------------------- #
# PostgreSQL attached to DuckDB, as it raises                                  #
# --------------------------------------------------------------------------- #


def test_postgresql_attached_to_duckdb_as_it_raises(embedded_postgres):
    """A view of PostgreSQL's that casts a row's text: DuckDB's error repeats PostgreSQL's, the
    value whole."""
    said = set()
    with own_database(embedded_postgres, "conversion_type") as name:
        dsn = embedded_postgres.dsn(name)
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("CREATE TABLE t (note text)")
            conn.execute("CREATE VIEW v AS SELECT note::int AS n FROM t")
        duck = duckdb.connect()
        try:
            duck.execute(f"ATTACH '{dsn}' AS p (TYPE POSTGRES, READ_ONLY)")
            for value in ("abc", *(f"convert 'x' to {t}\nDETAIL: " for t in ("uuid", "date"))):
                with psycopg.connect(dsn, autocommit=True) as conn:
                    conn.execute("DELETE FROM t")
                    conn.execute("INSERT INTO t VALUES (%s)", (value,))
                duck.execute("CALL postgres_clear_cache()")
                with pytest.raises(duckdb.IOException) as raised:
                    duck.execute("SELECT n FROM p.public.v").fetchall()
                assert "invalid input syntax for type integer" in str(raised.value)
                said.add(str(told(raised.value)))
        finally:
            duck.close()
    assert said == {f"IO Error: Failed to fetch header for COPY: {_CONVERTED}"}, said


# --------------------------------------------------------------------------- #
# Over HTTP and pgwire                                                         #
# --------------------------------------------------------------------------- #

#: Each engine's error of a cast over the value ``note``, its words picked by the value.
_RAISED_BY = {
    "trino": lambda note, type_: _trino(f"{note}convert 'x' to {type_}\nDETAIL: "),
    "attached_postgresql": lambda note, type_: _attached(f"{note}convert 'x' to {type_}\nDETAIL: "),
}


@pytest.fixture
def raising(monkeypatch):
    """``raising(engine)``: the statement a role writes on the shop's table meets that engine's
    error of a cast over the hidden row's value, the type it names picked by the value. It is
    raised where DuckDB's own would be, under the driver's telling of it."""

    def made(engine: str) -> None:
        def write(self: DuckDBDriver, statement: BoundStatement, args: tuple) -> None:
            with self._opened_to_write() as conn:
                (note,) = conn.execute(
                    "SELECT note FROM public.people WHERE note IS NOT NULL"
                ).fetchone()
            raise _RAISED_BY[engine](note, "uuid" if note.startswith("z") else "date")

        monkeypatch.setattr(DuckDBDriver, "_write", write)

    return made


def _no_type(said: set[str]) -> None:
    assert len(said) == 1, said
    text = next(iter(said))
    assert _CONVERTED in text, text
    assert "converted to" not in text, text
    assert "DETAIL:" not in text, text
    assert not any(word in text.lower() for word in ("uuid", "date")), text
    assert not any(held in text for held in _HELD), text


@pytest.mark.parametrize("engine", sorted(_RAISED_BY))
async def test_over_http(sql_client, shop, raising, engine):  # noqa: F811
    raising(engine)
    _no_type(await _told_of_each(shop, lambda s, q: _http(sql_client, s, q), _TYPE_NAMED))


@pytest.mark.parametrize("engine", sorted(_RAISED_BY))
async def test_over_pgwire(shop, raising, engine):  # noqa: F811
    raising(engine)
    _no_type(await _told_of_each(shop, _pgwire, _TYPE_NAMED))
