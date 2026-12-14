# Copyright (c) 2026 Kenneth Stott
# Canary: 3b9f1c64-7d20-4e8a-a5c3-e1974d06fb28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The nested reads on each database that speaks PostgreSQL's protocol without being PostgreSQL
(REQ-2404): the statement a GraphQL read compiles to, as the route to that database writes it, is
run there, and a value inside its JSON, which is written to the answer unparsed, reads as the same
column does at the top level (REQ-1867, REQ-2171).

Each is read as a source, through the pool's own driver, with the statement its route sends it, and
with the one it is sent as the federation engine (NativeEngineBackend.lower_physical). openGauss is
no source type: it is read as the engine alone, through that engine's own runtime, and its answers
are held to PostgreSQL's. PostgreSQL itself: tests/unit/test_nested_values_read_as_top_level.py,
whose rows these are."""

# Requirements: REQ-2404, REQ-1867, REQ-2171

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from typing import Any

import psycopg
import psycopg2
import pytest
from psycopg import sql as pgsql

from provisa.executor import json_encoders as je
from provisa.executor.pool import SourcePool
from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime
from provisa.federation.typed_transpile import direct_engine_kind
from provisa.transpiler.transpile import lowered_statement
from tests.nested_values import COLUMNS, PLACES, TOP, answer, differences, model, statement
from tests.helpers import stand_in_plan

pytestmark = [pytest.mark.integration]

_TYPES = {
    "amount": "numeric(38,10)",
    "price": "numeric(10,2)",
    "free": "numeric",
    "cash": "money",
    "r": "real",
    "f": "double precision",
    "d": "date",
    "ts": "timestamp",
    "tz": "timestamptz",
    "t": "time",
    "ttz": "timetz",
    "iv": "interval",
    "bin": "bytea",
    "ok": "boolean",
    "n": "bigint",
    "u": "uuid",
    "txt": "text",
    "js": "jsonb",
}
#: Each column's value in rows 1 to 6; row 7 holds none.
_VALUES = {
    "amount": [
        "12.5",
        "1234567890123456789012345678.0123456789",
        "0",
        "0.0000000010",
        "-1",
        "1e27",
    ],
    "price": ["12.50", "-99999999.90", "0", "0.01", "1.00", "1.10"],
    "free": ["12.50", "1234567890123456.789", "0", "0.10", "100", "1e20"],
    "cash": ["1.10", "-0.05", "0", "100", "5", "1234567.89"],
    "r": ["0.1", "16777216", "NaN", "Infinity", "-Infinity", "1e20"],
    "f": ["0.1", "1e-05", "NaN", "Infinity", "-Infinity", "1e300"],
    "d": ["2024-01-02", "1969-12-31", "infinity", "-infinity", "9999-12-31", "0044-03-15 BC"],
    "ts": [
        "2024-01-02 03:04:05",
        "1969-12-31 23:59:59.999999",
        "infinity",
        "-infinity",
        "0044-03-15 01:02:03.5 BC",
        "2000-02-29 00:00:00.1",
    ],
    "tz": [
        "2024-01-02 03:04:05+02",
        "2024-07-01 12:00:00.120+00",
        "infinity",
        "-infinity",
        "0044-03-15 01:02:03+00 BC",
        "2000-02-29 00:00:00.000001+00",
    ],
    "t": ["03:04:05", "23:59:59.12", "00:00:00", "12:00:00.000001", "01:00:00", "10:20:30"],
    "ttz": [
        "03:04:05+02",
        "03:04:05.5-03:30",
        "00:00:00+00",
        "12:00:00-00:00",
        "01:00:00+14",
        "10:20:30+00",
    ],
    "iv": [
        "1 year 2 mons 3 days 04:05:06.5",
        "-3 days -04:05:06",
        "1 mon -1 days",
        "00:00:00.000001",
        "00:00:00",
        "-1 years -1 mons 00:00:10",
    ],
    "bin": ["\\x00ff6162", "\\x", "\\x5c", "\\xff", "\\x0a", "\\x00"],
    "ok": ["true", "false", "true", "true", "false", "true"],
    "n": ["9007199254740993", "-1", "0", "1", "1", "1"],
    "u": ["a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"] * 6,
    "txt": ["[1]", "", 'a"b\\c', "é", "x", "{}"],
    "js": ['{"a": "2024-01-02 03:04:05"}', "[1.10]", "null", "{}", "1", '"x"'],
}


def _seed(run) -> tuple[list[str], list[str]]:
    """``public.vals`` made through ``run``: the columns the database has a type for, and what it
    would not hold."""
    run("DROP TABLE IF EXISTS public.vals")
    run("CREATE TABLE public.vals (id integer PRIMARY KEY, parent_id integer)")
    for i in range(1, 8):
        run(f"INSERT INTO public.vals VALUES ({i}, {i})")
    held, refused = [], []
    for name, type_ in _TYPES.items():
        try:
            run(f"ALTER TABLE public.vals ADD COLUMN {name} {type_}")
        except psycopg.Error:
            refused.append(name)
            continue
        held.append(name)
        for i, value in enumerate(_VALUES[name], 1):
            literal = "'" + value.replace("'", "''") + "'"
            try:
                run(f"UPDATE public.vals SET {name} = {literal} WHERE id = {i}")
            except psycopg.Error:
                refused.append(f"{name} {value}")
    return held, refused


def _once_up(connect: Callable[[], Any]) -> Any:  # noqa: ANN401 -- a driver's connection
    """A connection, retried while the database initialises after its container starts: Greenplum
    and openGauss answer their health check, then restart."""
    deadline = time.monotonic() + 300
    while True:
        try:
            return connect()
        except (psycopg.OperationalError, psycopg2.OperationalError):
            if time.monotonic() > deadline:
                raise
            time.sleep(3)


def _on_source(source_type: str, *, port: int, database: str, user: str, password: str):
    """What the source would not hold, and each value that reads otherwise nested."""
    at = {"host": "localhost", "port": port, "user": user, "password": password}
    with _once_up(lambda: psycopg.connect(dbname=database, autocommit=True, **at)) as admin:
        held, refused = _seed(lambda statement: admin.execute(pgsql.SQL(statement)))
    loop = asyncio.new_event_loop()
    pool = SourcePool()
    loop.run_until_complete(
        pool.add(source_id="src", source_type=source_type, database=database, **at)
    )

    def run(_root, sql, *, as_engine=False):
        # As the DIRECT route writes a compiled statement (pgwire._pipeline.direct_physical).
        statement = lowered_statement(
            sql,
            "postgres",
            generated=True,
            engine_kind=direct_engine_kind("postgres", source_type),
            json_build_object=not as_engine,
        ).bound(pool.bind_style("src"), ())

        async def read():
            stream = await pool.open_stream("src", statement)
            try:
                batches = []
                while batch := await stream.fetch_raw(1000):
                    batches.append(batch)
                return batches, stream.column_types
            finally:
                await stream.close()

        batches, types = loop.run_until_complete(read())
        return je.result_batches(_Rows(batches, types))

    try:
        assert pool.dialect_for("src") == "postgres"
        product = direct_engine_kind("postgres", source_type)
        plan = stand_in_plan(dialect="postgres", product=product, cache_hit=None)
        by = je.written_by(plan)
        assert by is not None
        said = []
        # Exact decimals off, which is the default, and on (REQ-2171, JSON FORM SETTINGS).
        for exact in (False, True):
            as_source = differences(held, run, exact_decimals=exact, written_by=by)
            as_engine = differences(
                held,
                lambda root, sql: run(root, sql, as_engine=True),
                ("to-one", "ordered list"),
                exact_decimals=exact,
                written_by=by,
            )
            said += [f"exact decimals {exact}: {d}" for d in as_source]
            said += [f"exact decimals {exact}, as the engine: {d}" for d in as_engine]
        return refused, said
    finally:
        loop.run_until_complete(pool.close_all())
        loop.close()


class _Rows:
    def __init__(self, batches, column_types):
        self._batches = batches
        self.column_types = column_types

    def batches(self):
        return iter(self._batches)


@pytest.mark.requires_cockroachdb
def test_on_cockroachdb():
    refused, said = _on_source(
        "cockroachdb",
        port=int(os.environ["COCKROACHDB_PORT"]),
        database="defaultdb",
        user="root",
        password="",
    )
    assert not said, "\n".join(said)
    assert refused == ["cash"]


@pytest.mark.requires_yugabytedb
def test_on_yugabytedb():
    refused, said = _on_source(
        "yugabytedb",
        port=int(os.environ["YUGABYTEDB_PORT"]),
        database="yugabyte",
        user="yugabyte",
        password="yugabyte",
    )
    assert not said, "\n".join(said)
    assert refused == []


#: A read per parent row, as nested_reads states one on PostgreSQL: each parent has one child.
_PER_PARENT = """SELECT t0.id, x.v FROM public.vals t0 LEFT JOIN LATERAL (
    SELECT json_agg(r.id)::text AS v FROM (
        SELECT t1.id FROM public.vals t1 WHERE t1.parent_id = t0.id ORDER BY t1.id) r
) x ON true ORDER BY t0.id"""


@pytest.mark.requires_greenplum
def test_on_greenplum():
    refused, said = _on_source(
        "greenplum",
        port=int(os.environ["GREENPLUM_PORT"]),
        database="postgres",
        user="gpadmin",
        password="",
    )
    # Why a read stays grouped there (nested_reads.GROUPED_ONLY).
    with psycopg.connect(
        host="localhost", port=int(os.environ["GREENPLUM_PORT"]), dbname="postgres", user="gpadmin"
    ) as con:
        lateral = con.execute(_PER_PARENT).fetchall()
        plan = "\n".join(r[0] for r in con.execute("EXPLAIN " + _PER_PARENT).fetchall())
    print(lateral, plan, sep="\n")
    assert lateral != [(i, f"[{i}]") for i in range(1, 8)], "the lateral answers every row now"
    assert not said, "\n".join(said)
    assert refused == []


def _filled(cur, columns: dict[str, str | None]) -> None:
    """``public.vals``' rows, each column of ``columns`` added first where a type is named."""
    for i in range(1, 8):
        cur.execute("INSERT INTO public.vals (id, parent_id) VALUES (%s, %s)", (i, i))
    for name, type_ in columns.items():
        if type_ is not None:
            cur.execute(f"ALTER TABLE public.vals ADD COLUMN {name} {type_}")
        for i, value in enumerate(_VALUES[name], 1):
            cur.execute(f"UPDATE public.vals SET {name} = %s WHERE id = %s", (value, i))


def _top(run, exact: bool) -> dict[tuple[str, int], str]:
    """Each value the engine answers at the top level, as JSON holds it, by its column and row."""
    root, sql = statement(model(list(_TYPES), exact), TOP.format(fields=" ".join(["id", *_TYPES])))
    return {(c, r["id"]): repr(r[c]) for r in answer(root, run(root, sql)) for c in _TYPES}


@pytest.mark.requires_opengauss
def test_on_opengauss():
    """Read as the engine: the table is the replica its runtime makes, with columns of its own
    money, timetz and interval types, which a statement or a view answers."""
    own = {"cash": "money", "ttz": "timetz", "iv": "interval"}
    at = {"host": "localhost", "port": int(os.environ["OPENGAUSS_PORT"])}
    login = {"dbname": "postgres", "user": "gaussdb", "password": "Provisa_2026!"}
    _once_up(lambda: psycopg2.connect(**at, **login)).close()
    postgres = SqlAlchemyFederationRuntime(
        url=f"postgresql+psycopg2://provisa:provisa@localhost:{os.environ['PG_PORT']}/provisa"
    )
    opengauss = SqlAlchemyFederationRuntime(
        url=f"opengauss://gaussdb:Provisa_2026%21@localhost:{at['port']}/postgres"
    )
    ids = [("id", "integer"), ("parent_id", "integer")]
    kept = {c: None if c not in own else own[c] for c in _TYPES}
    try:
        for runtime in (postgres, opengauss):
            with runtime.connection.cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS public.vals")
            runtime.connection.commit()
            asyncio.run(
                runtime.reconcile_replica(
                    schema="public",
                    table="vals",
                    columns=ids + [(c, COLUMNS[c][0]) for c in _TYPES if c not in own],
                    pk_columns=["id"],
                )
            )
            with runtime.connection.cursor() as cur:
                _filled(cur, kept)
            runtime.connection.commit()

        def on(runtime, product):
            def run(_root, sql):
                written = lowered_statement(sql, "postgres", generated=True, engine_kind=product)
                return je.result_batches(runtime.run_sync(written.text()))

            return run

        run = on(opengauss, "opengauss")
        said = []
        for exact in (False, True):
            want, got = _top(on(postgres, "sqlalchemy"), exact), _top(run, exact)
            said += [f"{v}: {got[v]}, PostgreSQL {want[v]}" for v in want if got[v] != want[v]]
            said += differences(
                list(_TYPES), run, tuple(PLACES), exact_decimals=exact, written_by="opengauss"
            )
    finally:
        postgres.close()
        opengauss.close()
    # A database of openGauss's A compatibility, the default, stores an empty text as NULL.
    assert said == ["('txt', 2): None, PostgreSQL ''"] * 2, "\n".join(said)
