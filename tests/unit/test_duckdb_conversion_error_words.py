# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8b51c7-0d24-4f96-a1b3-7c58e2d904af
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a client is told of a value DuckDB could not convert: one sentence, naming no type. The
message quotes the value whole, so a statement can write a type's name into it and end the message
there; the type is not read from it. An error under Provisa's mark with an SQLSTATE Provisa never
raises is told as the internal error's condition."""

# Requirements: REQ-2087

from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from unittest.mock import AsyncMock, patch

import duckdb
import pytest
import sqlglot

from provisa.compiler.rls import RLSContext, RuleMap, read_rule
from provisa.core.pg_error import END, MARK
from provisa.executor.drivers.duckdb_arrow import answered_batches
from provisa.executor.pool import SourcePool
from provisa.security.source_errors import SourceBatches, told
from provisa.transpiler.bind_style import BoundStatement
from tests.embedded_pg import PASSWORD, ROLE
from tests.unit import test_mutation_answers_by_role as served_table
from tests.unit.test_sql_endpoint_governance import sql_client  # noqa: F401  # a fixture

_READS = BoundStatement(
    "SELECT a FROM t", (), None, lowered=sqlglot.parse_one("SELECT a FROM t"), of_a_role=True
)

#: DuckDB's sentence for a value it could not convert.
_CONVERTED = "Conversion Error: a value could not be converted"
#: The internal error's condition.
_INTERNAL = "internal error (SQLSTATE XX000)"


def _conversion(written: str) -> str:
    """DuckDB's message for a cast to an integer of the value ``written``."""
    return f"Conversion Error: Could not convert string '{written}' to INT32"


# --------------------------------------------------------------------------- #
# The words                                                                    #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("cut", ["\nDETAIL: ", "\nLINE 1: ", "\nHINT: "])
@pytest.mark.parametrize(
    "written",
    ["convert 'x' to {t}", "cast 'x' as {t}", "Could not convert string 'x' to {t}"],
)
def test_a_type_written_into_the_value_is_not_told(written, cut):
    said = set()
    for type_ in ("UUID", "DATE", "UBIGINT8 PRECISION", "TINYINT64 WITH TIME ZONE"):
        raised = duckdb.ConversionException(_conversion(written.format(t=type_) + cut))
        said.add((getattr(told(raised, _READS), "sqlstate", None), str(told(raised, _READS))))
    assert said == {(None, _CONVERTED)}


@pytest.mark.parametrize(
    "written",
    [
        "json.non_finite_number",
        "IO Error: Could not set lock on file ",
        "the connection is closed",
        'Failed to execute query "x": ERROR:  division by zero',
    ],
)
def test_no_other_words_are_read_from_the_value(written):
    for message in (_conversion(written), f"Conversion Error: {written}"):
        assert str(told(duckdb.ConversionException(message), _READS)) == _CONVERTED


def test_duckdbs_own_type_is_not_told_either():
    """The type DuckDB names is the cast's, which a statement can choose by a row's value."""
    for type_ in ("INT32", "DATE", "UUID"):
        raised = duckdb.ConversionException(
            f"Conversion Error: Could not convert string 'q' to {type_}"
        )
        assert str(told(raised, _READS)) == _CONVERTED


def test_a_later_batch_tells_the_same():
    def reader():
        raise OSError(_conversion("convert 'x' to UUID\nDETAIL: "))
        yield

    with pytest.raises(duckdb.ConversionException) as raised:
        next(SourceBatches(answered_batches(reader()), _READS))
    assert str(raised.value) == _CONVERTED


@pytest.mark.parametrize("state", ["ZZ999", "41112", "HV000"])
@pytest.mark.parametrize(
    "raised_as",
    [
        lambda text: duckdb.ConversionException(_conversion(text)),
        lambda text: duckdb.OutOfRangeException(f"Out of Range Error: {text}"),
        lambda text: duckdb.InvalidInputException(f"Invalid Input Error: {text}"),
    ],
    ids=["conversion", "range", "input"],
)
def test_a_mark_with_an_sqlstate_provisa_does_not_raise_is_the_internal_error(state, raised_as):
    """Where Provisa wrote the mark: in the statement a cast's refusal is raised by."""
    sql = f"SELECT CAST('{MARK} {state}: ' || note || '{END}' AS INTEGER) FROM t"
    writes = BoundStatement(sql, (), None, lowered=sqlglot.parse_one(sql), of_a_role=True)
    said = set()
    for type_ in ("UUID", "DATE"):
        marked = f"{MARK} {state}: convert 'x' to {type_}\nDETAIL: {END}"
        err = told(raised_as(marked), writes)
        said.add((getattr(err, "sqlstate", None), str(err)))
    assert said == {("XX000", _INTERNAL)}


@pytest.mark.parametrize(
    ("raised_as", "told_as"),
    [
        (lambda text: duckdb.ConversionException(_conversion(text)), _CONVERTED),
        (
            lambda text: duckdb.OutOfRangeException(f"Out of Range Error: {text}"),
            "Out of Range Error: value out of range",
        ),
    ],
    ids=["conversion", "range"],
)
def test_a_mark_the_statement_does_not_write_is_a_values(raised_as, told_as):
    said = set()
    for state in ("ZZ999", "22P02"):
        marked = f"{MARK} {state}: convert 'x' to UUID\nDETAIL: {END}"
        err = told(raised_as(marked), _READS)
        said.add((getattr(err, "sqlstate", None), str(err)))
    assert said == {(None, told_as)}


def test_a_later_batch_with_such_a_mark_is_the_internal_error():
    def reader():
        raise OSError(f"Invalid Input Error: {MARK} ZZ999: convert 'x' to UUID{END}")
        yield

    with pytest.raises(Exception) as raised:
        next(SourceBatches(answered_batches(reader()), _READS))
    assert getattr(raised.value, "sqlstate", None) == "XX000"
    assert "ZZ999" not in f"{raised.value}{raised.value!r}"


# --------------------------------------------------------------------------- #
# Over each protocol                                                          #
# --------------------------------------------------------------------------- #

_TYPES = {"id": "integer", "name": "varchar", "note": "varchar", "region": "varchar"}
_RULED = "ruled"
#: The row rule: the south rows are hidden. It reads the table again, so DuckDB cannot apply it
#: before the statement's own condition in an UPDATE.
_RULE = "id + 0 IN (SELECT k.id FROM public.people AS k WHERE k.region <> 'south')"
#: Two values the hidden row holds in turn: what is told of each must be the same.
_HELD = ("zq4111", "aq4111")


def _picked(note: str) -> str:
    """A type picked by the hidden value ``note``."""
    return f"CASE WHEN {note} LIKE 'z%' THEN 'uuid' ELSE 'date' END"


def _sql(text: str, start: str = "UPDATE public.people SET note = note") -> str:
    return f"{start} WHERE CASE WHEN note IS NOT NULL THEN CAST({text} AS int) END IS NOT NULL"


_NAMED = f"'convert ''x'' to ' || {_picked('note')} || chr(10) || 'DETAIL: '"
_FORGED = f"'{MARK} ZZ999: convert ''x'' to ' || {_picked('note')} || chr(10) || 'DETAIL: {END}'"
#: The statements, each over the held row alone (the other rows' notes are NULL). An UPDATE meets
#: the hidden row; a SELECT on DuckDB is filtered by the rule first, so it is asked of a row the
#: role is served, where the words are the same (Flight answers no UPDATE).
_TYPE_NAMED, _MARKED = _sql(_NAMED), _sql(_FORGED)
_READ = "SELECT id FROM public.people"
_TYPE_NAMED_READ, _MARKED_READ = _sql(_NAMED, _READ), _sql(_FORGED, _READ)
#: Each branch's text is the row's, so that DuckDB cannot fold it as the statement is planned.
_CYPHER_TYPE_NAMED = (
    "MATCH (p:People) WHERE CASE WHEN p.note IS NULL THEN NULL WHEN p.note STARTS WITH 'z' "
    "THEN date(replace(\"convert 'x' to uuid\\nDETAIL: \", p.note, '')) "
    "ELSE date(replace(\"convert 'x' to date\\nDETAIL: \", p.note, '')) END IS NOT NULL "
)


@pytest.fixture
def in_org(bind_org):
    """The org bound where the test runs: an async fixture's own context is not the test's."""
    bind_org("org-a")


@pytest.fixture
async def shop(tmp_path, in_org):
    """``serve(held)``: the table on DuckDB holding ``held`` in a row the ruled role is not
    served."""
    import provisa.api.app as app_mod
    from provisa.pgwire import governed_plan

    pools: list[SourcePool] = []
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
        patched.setattr(served_table, "_TYPES", _TYPES)
        patched.setattr(served_table, "_ROLES", {_RULED: ({"name"}, {})})
        patched.setattr(app_mod, "ensure_serving_runtime", AsyncMock())

        async def serve(held: str, region: str) -> Any:
            while pools:  # one database open at a time: the last one's file is written anew
                await pools.pop().close_all()
            path = str(tmp_path / f"{held}.duckdb")
            if os.path.exists(path):
                os.remove(path)
            with duckdb.connect(path) as conn:
                conn.execute("CREATE SCHEMA IF NOT EXISTS public")
                conn.execute(
                    "CREATE TABLE public.people (id integer PRIMARY KEY, name varchar, "
                    "note varchar, region varchar)"
                )
                conn.execute(
                    "INSERT INTO public.people VALUES (1, 'a', NULL, 'north'), "
                    f"(2, 'b', NULL, 'north'), (3, 'c', '{held}', '{region}')"
                )
            pool = SourcePool()
            pools.append(pool)
            await pool.add("shop", "duckdb", "", 0, path, ROLE, PASSWORD, made_at=0)
            served = served_table._Served("duckdb", pool, "public", None, None)
            state = served.state
            state.rls_contexts[_RULED] = RLSContext(
                rules=RuleMap({served_table._TABLE_ID: read_rule(_RULE)})
            )
            state.auth_config, state.auth_middleware_active, state.multitenancy = None, False, False
            state.schemas, state.org_id, state.flight_global_cap = served.schemas, "org-a", 0
            state.settings_overrides = {"derived_roles": []}
            state.config.default_org_id = "org-a"
            patched.setattr(app_mod, "state", state, raising=False)
            return state

        try:
            yield serve
        finally:
            for pool in pools:
                await pool.close_all()


async def _told_of_each(shop: Any, ask: Any, statement: str, region: str = "south") -> set[str]:
    """What the ruled role is told of ``statement`` with each value in the row of ``region``
    (hidden, by default); each must be a refusal, and none may hold the value."""
    said = set()
    for held in _HELD:
        state = await shop(held, region)
        refused, text = await ask(state, statement)
        assert refused, text
        assert held not in text
        said.add(text.replace(held, ""))
    return said


def _no_type(text: str) -> None:
    assert "could not be converted" in text, text
    assert "converted to" not in text, text
    assert not any(word in text.lower() for word in ("uuid", "date")), text


async def _http(client: Any, state: Any, sql: str) -> tuple[bool, str]:
    got = await client.post(
        "/data/sql", json={"sql": sql, "role": _RULED}, headers={"x-provisa-role": _RULED}
    )
    return got.status_code != 200, got.text


async def _pgwire(state: Any, sql: str) -> tuple[bool, str]:
    import psycopg

    from tests.unit.pgwire.test_wire_protocol import _free_port, _make_server

    port = _free_port()
    server = _make_server(port)

    def read() -> tuple[bool, str]:
        given = {"host": "127.0.0.1", "port": port, "user": _RULED, "password": "x"}
        with psycopg.connect(**given, dbname="provisa", autocommit=True) as conn:
            try:
                conn.execute(sql.encode())
            except psycopg.Error as refused:
                return True, f"{refused.sqlstate} {refused}"
            return False, "answered"

    try:
        return await asyncio.to_thread(read)
    finally:
        server.shutdown()


async def _flight(state: Any, sql: str, by: str) -> tuple[bool, str]:
    import adbc_driver_flightsql.dbapi as flight_sql
    import adbc_driver_manager
    import pyarrow as pa
    import pyarrow.flight as fl

    from provisa.api.flight.server import ProvisaFlightServer

    server = ProvisaFlightServer(state, location="grpc://127.0.0.1:0")
    uri = f"grpc://127.0.0.1:{server.port}"

    def read() -> tuple[bool, str]:
        try:
            if by == "ticket":
                with fl.connect(uri) as client:
                    asked = fl.Ticket(json.dumps({"query": sql, "role": _RULED}).encode())
                    client.do_get(asked).read_all()
            else:
                header = {"adbc.flight.sql.rpc.call_header.x-provisa-role": _RULED}
                with flight_sql.connect(uri, db_kwargs=header) as conn, conn.cursor() as cursor:
                    cursor.execute(sql)
        except (pa.ArrowException, adbc_driver_manager.Error) as refused:
            # What gRPC adds holds the call's port and time.
            return True, str(refused).partition(" gRPC client debug context")[0]
        return False, "answered"

    try:
        return await asyncio.to_thread(read)
    finally:
        await asyncio.to_thread(server.shutdown)


async def _bolt(state: Any, cypher: str) -> tuple[bool, str]:
    from tests.unit.test_bolt_show_databases import _make_session
    from tests.unit.test_bolt_tx_results_by_qid import _said

    session, writer = _make_session([_RULED])
    with patch.object(session, "_resolve_db", return_value=(_RULED, False)):
        await session.handle_run([cypher, {}, {}])
        pulled = session.handle_pull([{"n": -1}])
        if asyncio.iscoroutine(pulled):
            await pulled
    failures = [fields for tag, fields in await _said(writer) if tag == 0x7F]
    return bool(failures), str(failures)


async def test_over_http(sql_client, shop):  # noqa: F811
    said = await _told_of_each(shop, lambda s, q: _http(sql_client, s, q), _TYPE_NAMED)
    assert len(said) == 1, said
    _no_type(next(iter(said)))
    said = await _told_of_each(shop, lambda s, q: _http(sql_client, s, q), _MARKED)
    assert len(said) == 1 and "XX000" in next(iter(said)), said


async def test_over_pgwire(shop):
    said = await _told_of_each(shop, _pgwire, _TYPE_NAMED)
    assert len(said) == 1, said
    _no_type(next(iter(said)))
    said = await _told_of_each(shop, _pgwire, _MARKED)
    assert said == {f"XX000 {_INTERNAL}"}, said


@pytest.mark.parametrize("by", ["ticket", "flight_sql"])
async def test_over_flight(shop, by):
    ask = lambda s, q: _flight(s, q, by)  # noqa: E731
    said = await _told_of_each(shop, ask, _TYPE_NAMED_READ, "north")
    assert len(said) == 1, said
    _no_type(next(iter(said)))
    said = await _told_of_each(shop, ask, _MARKED_READ, "north")
    assert len(said) == 1 and "XX000" in next(iter(said)), said


@pytest.mark.parametrize(
    ("then", "region"), [("SET p.note = p.note", "south"), ("RETURN p.id", "north")]
)
async def test_over_bolt(shop, then, region):
    said = await _told_of_each(shop, _bolt, _CYPHER_TYPE_NAMED + then, region)
    assert len(said) == 1, said
    _no_type(next(iter(said)))
