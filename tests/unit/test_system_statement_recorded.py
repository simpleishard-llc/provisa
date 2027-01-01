# Copyright (c) 2026 Kenneth Stott
# Canary: 21541b30-97f8-4bc5-bc2c-bc0a9385003c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2394: a statement of the system's own work is recorded on its span, and in the log, without
its values, on every engine and whatever the redaction setting; a principal's query as it is. And
what a failed entity refresh tells of a driver's error is its kind."""

# Requirements: REQ-2394

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from types import SimpleNamespace

import duckdb
import pyarrow as pa
import pytest
import sqlalchemy as sa

from provisa.entities.failures import failure_text, holds_driver_text
from provisa.entities.hub_keys import KeysNotSettled
from provisa.executor.errors import FederationError
from provisa.observability.system_statement import without_values
from provisa.transpiler.bind_style import BoundStatement

WRITTEN = "INSERT INTO kept VALUES ('one value', 'another'), (4711, 1.5)"
RECORDED = "INSERT INTO kept VALUES (?, ?), (?, ?)"


@pytest.fixture
def spans(monkeypatch):
    """The attributes of each span the two terminals open."""
    from provisa.executor import trino_flight
    from provisa.federation import native_backend

    told: list[dict] = []

    @contextmanager
    def stage(_tracer, _name, **_kw):
        told.append({})
        yield SimpleNamespace(set_attribute=told[-1].__setitem__)

    for module in (native_backend, trino_flight):
        monkeypatch.setattr(module, "_stage", stage)
    return told


@pytest.mark.parametrize("dialect", ["snowflake", "bigquery", "tsql", "mysql", "duckdb"])
def test_a_native_engines_own_work_is_recorded_without_its_values(monkeypatch, spans, dialect):
    from provisa.federation.sqlalchemy_backend import SqlAlchemyBackend

    async def run(*_a):
        return None

    async def attached(_state, _statement):
        return SimpleNamespace(run=run)

    backend = SqlAlchemyBackend.__new__(SqlAlchemyBackend)
    monkeypatch.setattr(SqlAlchemyBackend, "dialect", dialect)
    monkeypatch.setattr(backend, "_attached_runtime", attached, raising=False)
    monkeypatch.setattr(backend, "_runtime_call", lambda s: (s.text,), raising=False)
    statement = BoundStatement(WRITTEN, (), None)
    asyncio.run(backend.execute(None, statement))
    asyncio.run(backend.execute(None, statement, span_attrs={"provisa.role": "analyst"}))
    assert [s["db.statement"] for s in spans] == [RECORDED, WRITTEN]


def test_trinos_own_work_is_recorded_and_logged_without_its_values(monkeypatch, spans, caplog):
    from provisa.executor import trino_flight

    told = {"trino.type": "bigint", "trino.encoding": "arrow"}
    told["trino.type_signature"] = '{"rawType":"bigint","arguments":[]}'
    answer = pa.table([[1]], schema=pa.schema([pa.field("n", pa.int64(), metadata=told)]))
    monkeypatch.setattr(trino_flight, "_fetch_table", lambda *_a: answer)
    with caplog.at_level(logging.INFO, trino_flight.__name__):
        trino_flight.execute_trino_flight(None, BoundStatement(WRITTEN, (), None))
    assert spans[0]["db.statement"] == RECORDED
    assert RECORDED in caplog.text and "one value" not in caplog.text


@pytest.mark.parametrize(
    ("dialect", "text", "recorded"),
    [
        ("postgres", r"SELECT 'a\', 'b'", "SELECT ?, ?"),
        ("postgres", "SELECT $x$a 'b$x$, E'c''d' -- a 'note'", "SELECT ?, ?"),
        ("clickhouse", r"SELECT 'a\'b', 'c'", "SELECT ?, ?"),
        ("bigquery", """SELECT "a", r'b' FROM `t`.`n1`""", "SELECT ?, ? FROM `t`.`n1`"),
        ("duckdb", """SELECT "a b", 'it''s' FROM t1""", """SELECT "a b", ? FROM t1"""),
        # One the dialect's tokenizer cannot read is recorded by its verb.
        ("trino", "INSERT INTO t VALUES ('a", "INSERT"),
    ],
)
def test_each_dialects_values_are_read_as_it_writes_them(dialect, text, recorded):
    assert without_values(text, dialect) == recorded


def _refused_row() -> Exception:
    engine = sa.create_engine("sqlite://")
    with engine.connect() as conn:
        conn.execute(sa.text("CREATE TABLE t (v TEXT CHECK (v <> 'one value'))"))
        try:
            conn.execute(sa.text("INSERT INTO t VALUES (:v)"), {"v": "one value"})
        except sa.exc.IntegrityError as exc:
            return exc
    raise AssertionError("the row was taken")


def test_a_drivers_error_is_told_by_the_entity_and_its_kind():
    refused = _refused_row()
    assert "one value" in str(refused)
    assert failure_text("entity 'party'", refused) == "entity 'party': IntegrityError"
    assert holds_driver_text(refused)


def _refused_by_duckdb(sql: str) -> Exception:
    con = duckdb.connect()
    con.execute("CREATE TABLE held AS SELECT 'one value' AS v")
    with pytest.raises(duckdb.Error) as refused:
        con.execute(sql).fetchall()
    return refused.value


@pytest.mark.parametrize(
    ("sql", "missing"),
    [
        ("SELECT 'one value' FROM dim_customer", 'table "dim_customer" does not exist'),
        ("SELECT 'one value' FROM away.dim", 'table "away.dim" does not exist'),
        ("SELECT unmade('one value')", 'scalar function "unmade" does not exist'),
    ],
)
def test_an_engines_refusal_of_what_is_not_there_names_it_and_no_value(sql, missing):
    """What the data vault demo's template failed of was told as ``CatalogException`` alone: no one
    could read which table had not been built."""
    refused = _refused_by_duckdb(sql)
    assert "one value" in str(refused)
    assert failure_text("entity 'party'", refused) == f"entity 'party': CatalogException: {missing}"
    try:
        raise RuntimeError(f"not built ({refused})") from refused
    except RuntimeError as own:
        assert failure_text("entity 'party'", own) == (
            f"entity 'party': RuntimeError: CatalogException: {missing}"
        )


@pytest.mark.parametrize(
    ("sql", "kind"),
    [
        # A name that is not one of a table's characters is not told.
        ("""SELECT 1 FROM "one value" """, "CatalogException"),
        ("SELECT CAST(v AS INTEGER) FROM held", "ConversionException"),
        # A statement's own raise, in the engine's words, over what a row holds.
        (
            "SELECT error('Catalog Error: Table with name ' || v[:3] || ' does not exist!') FROM held",
            "InvalidInputException",
        ),
    ],
)
def test_an_engines_other_errors_are_told_by_their_kind_alone(sql, kind):
    assert failure_text("entity 'party'", _refused_by_duckdb(sql)) == f"entity 'party': {kind}"


class _UndefinedTable(Exception):
    """PostgreSQL's refusal as psycopg carries it: its fields, and a text that repeats the line."""

    sqlstate = "42P01"

    def __init__(self, **fields: str) -> None:
        said = 'relation "dim" does not exist'
        super().__init__(f"{said}\nLINE 1: SELECT 'one value' FROM dim")
        self.diag = SimpleNamespace(sqlstate="42P01", message_primary=said, **fields)


#: As a driver's package raises it.
_UndefinedTable.__module__ = "psycopg.errors"


def test_every_engines_refusal_of_a_missing_table_names_it():
    trino = FederationError(
        "USER_ERROR", "TABLE_NOT_FOUND", "line 1:15: Table 's.v.dim' does not exist"
    )
    assert failure_text("entity 'party'", trino) == (
        "entity 'party': FederationError: table \"s.v.dim\" does not exist"
    )
    postgres = _UndefinedTable(statement_position="25")
    assert failure_text("entity 'party'", postgres) == (
        "entity 'party': _UndefinedTable (SQLSTATE 42P01): relation \"dim\" does not exist"
    )
    # Of a name a routine read from a value, and not of the statement it was sent.
    of_a_value = _UndefinedTable(context="PL/pgSQL function f() line 1", internal_position="8")
    assert failure_text("entity 'party'", of_a_value) == (
        "entity 'party': _UndefinedTable (SQLSTATE 42P01)"
    )


def test_a_refusal_with_no_driver_behind_it_keeps_its_words():
    plain = RuntimeError("the source is unreachable")
    assert failure_text("entity 'party'", plain) == "the source is unreachable"
    assert not holds_driver_text(plain)


def _whole(text: str) -> str:
    return text


def _one_line(text: str) -> str:
    return next(x for x in text.splitlines() if "one value" in x)


def _cut_short(text: str) -> str:
    return text[: text.index("one value") + 7]


def _reworded(text: str) -> str:
    return " ".join(text.split()).rstrip(".)").upper()


@pytest.mark.parametrize("raised", ["from it", "while handling it", "from None"])
@pytest.mark.parametrize("repeats", [_whole, _one_line, _cut_short, _reworded, repr])
def test_an_error_a_drivers_is_behind_is_told_by_the_kinds_alone(repeats, raised):
    """REQ-2394: an error of Provisa's own may repeat a driver's text whole, cut short or
    reworded, and may be raised with no ``from`` or from nothing: none of its text is told."""
    refused = _refused_row()
    said = repeats(str(refused))
    assert "one val" in said.lower()
    try:
        try:
            raise refused
        except sa.exc.IntegrityError as exc:
            if raised == "from it":
                raise RuntimeError(f"table party cannot be read ({said})") from exc
            if raised == "from None":
                raise RuntimeError(f"table party cannot be read ({said})") from None
            raise RuntimeError(f"table party cannot be read ({said})")  # noqa: B904
    except RuntimeError as own:
        assert holds_driver_text(own)
        assert failure_text("entity 'party'", own) == "entity 'party': RuntimeError: IntegrityError"


def test_an_error_that_repeats_no_driver_says_so_by_its_class():
    refused = _refused_row()
    try:
        raise KeysNotSettled("party", "IntegrityError") from None
    except KeysNotSettled as own:
        own.__context__ = refused
        assert not holds_driver_text(own)
        assert failure_text("entity 'party'", own) == str(own)
        # A traceback that shows the driver's error holds its text.
        own.__suppress_context__ = False
        assert holds_driver_text(own)
