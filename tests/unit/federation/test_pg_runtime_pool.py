# Copyright (c) 2026 Kenneth Stott
# Canary: 8b1f2b5a-6d7e-4c3a-9a2e-2f6d1c9b7a4e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``PgFederationRuntime.run_sync`` borrows/returns pooled connections instead of opening a fresh
``psycopg2.connect`` per call (REQ-1895). ``run`` (the async variant) does the same, instead of
sharing ``self._con`` with ``attach_source`` (REQ-1906). Exercises the pool against a fake
psycopg2 connection — no live Postgres needed — so this runs in the unit tier, not integration."""

from __future__ import annotations

import asyncio
from typing import Any

import psycopg2
import pytest

from provisa.federation.pg_runtime import PgFederationRuntime, _POOL_MAXCONN, _POOL_MINCONN
from tests.bound_statements import pg


class _FakeCursor:
    def __init__(self, con: "_FakeConnection", name: str | None = None) -> None:
        self.con = con
        self.name = name
        self.description: list[Any] | None = None
        self.itersize = 1
        self._rows: list[Any] = []
        self.closed = False

    def execute(self, sql: str, params: Any = None) -> None:
        self.con.executed.append(sql)
        if self.con.raise_on_execute:
            raise self.con.raise_on_execute
        if sql == "SHOW TimeZone":  # psycopg2: the session's TimeZone, one text row
            self.description = [("TimeZone", 25)]
            self._rows = [("UTC",)]
            return
        self.description = [("id", 23)]  # psycopg2: (name, type_code OID, ...) — int4
        self._rows = [(1,), (2,)]

    def fetchone(self) -> Any:  # psycopg2: the next row, None when there is none
        return self._rows.pop(0) if self._rows else None

    def fetchmany(self, n: int) -> list[Any]:
        rows, self._rows = self._rows, []
        return rows

    def fetchall(self) -> list[Any]:
        rows, self._rows = self._rows, []
        return rows

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> "_FakeCursor":  # psycopg2: a cursor is a context manager
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


class _FakeConnection:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.autocommit = False
        self.closed = False
        self.executed: list[str] = []
        self.raise_on_execute: Exception | None = None
        self.committed = False
        self.info = type("Info", (), {"transaction_status": 0})()

    def cursor(self, name: str | None = None) -> _FakeCursor:
        return _FakeCursor(self, name)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        pass

    def cancel(self) -> None:  # psycopg2 connection.cancel(), used by the request deadline
        self.cancelled = True

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_psycopg2(monkeypatch):
    made: list[_FakeConnection] = []

    def _connect(dsn: str, *_, **__) -> _FakeConnection:
        con = _FakeConnection(dsn)
        made.append(con)
        return con

    import provisa.federation.pg_runtime as pg_runtime_mod

    monkeypatch.setattr(pg_runtime_mod.psycopg2, "connect", _connect)
    # A fake cursor is no psycopg2 cursor, which is all register_type accepts.
    monkeypatch.setattr(pg_runtime_mod, "read_as_postgresql_writes", lambda _cur: None)
    monkeypatch.setattr(pg_runtime_mod.psycopg2.pool.AbstractConnectionPool, "_connect", None)
    # psycopg2.pool.AbstractConnectionPool._connect calls the real psycopg2.connect internally
    # (module-level, not through our patched attribute lookup on psycopg2), so patch it directly
    # at the pool implementation instead of relying on the psycopg2.connect monkeypatch above.

    def _pool_connect(self, key=None):
        conn = _connect(*self._args, **self._kwargs)
        if key is not None:
            self._used[key] = conn
            self._rused[id(conn)] = key
        else:
            self._pool.append(conn)
        return conn

    monkeypatch.setattr(
        pg_runtime_mod.psycopg2.pool.AbstractConnectionPool, "_connect", _pool_connect
    )
    return made


def _runtime(fake_psycopg2) -> PgFederationRuntime:
    return PgFederationRuntime(engine_dsn="postgresql://fake/db")


def test_pool_bounds_use_module_constants() -> None:
    assert _POOL_MINCONN == 1
    assert _POOL_MAXCONN == 10


def test_run_sync_reuses_pooled_connection_across_calls(fake_psycopg2) -> None:
    rt = _runtime(fake_psycopg2)
    # __init__ opens: 1 direct self._con + _POOL_MINCONN pooled connections.
    made_after_init = len(fake_psycopg2)

    res1 = rt.run_sync(pg("SELECT id FROM t"))
    _ = res1.rows  # drain to trigger on_close -> putconn
    res2 = rt.run_sync(pg("SELECT id FROM t"))
    _ = res2.rows

    # No NEW connections were opened for either run_sync call: the pool's already-created
    # connection was borrowed and returned both times.
    assert len(fake_psycopg2) == made_after_init


def test_run_sync_never_calls_psycopg2_connect_directly(fake_psycopg2, monkeypatch) -> None:
    import provisa.federation.pg_runtime as pg_runtime_mod

    rt = _runtime(fake_psycopg2)

    calls: list[str] = []
    real_connect = pg_runtime_mod.psycopg2.connect

    def _tracking_connect(dsn: str, *a, **kw):
        calls.append(dsn)
        return real_connect(dsn, *a, **kw)

    monkeypatch.setattr(pg_runtime_mod.psycopg2, "connect", _tracking_connect)

    res = rt.run_sync(pg("SELECT id FROM t"))
    _ = res.rows

    assert calls == []  # run_sync borrowed from the pool, never called psycopg2.connect itself


def test_run_sync_discards_connection_on_setup_failure(fake_psycopg2) -> None:
    rt = _runtime(fake_psycopg2)
    made_after_init = len(fake_psycopg2)

    # Force the borrowed connection's cursor.execute to raise.
    borrowed = rt._read_pool.getconn()
    rt._read_pool.putconn(borrowed)
    borrowed.raise_on_execute = RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        rt.run_sync(pg("SELECT id FROM t"))

    # The broken connection was discarded (closed), not returned for reuse.
    assert borrowed.closed

    # Pool replenishes with a fresh connection on the next successful borrow.
    res = rt.run_sync(pg("SELECT id FROM t"))
    _ = res.rows
    assert len(fake_psycopg2) == made_after_init + 1


def test_close_closes_read_pool(fake_psycopg2) -> None:
    rt = _runtime(fake_psycopg2)
    pooled = list(rt._read_pool._pool)  # type: ignore[attr-defined]
    assert pooled  # min=1 warm connection exists

    rt.close()

    assert all(c.closed for c in pooled)


def test_run_borrows_from_pool_not_self_con(fake_psycopg2) -> None:
    # REQ-1906: run() must never touch self._con -- attach_source's DDL/ANALYZE connection --
    # since a run() call that outlives its caller's timeout keeps executing on whatever
    # connection it borrowed, and self._con is shared with attach_source.
    rt = _runtime(fake_psycopg2)
    self_con: _FakeConnection = rt._con  # type: ignore[assignment]
    at_init = list(self_con.executed)  # the engine's own setup (the fake functions, REQ-1494)

    res = asyncio.run(rt.run(pg("SELECT id FROM t")))

    assert res.rows == [(1,), (2,)]
    assert self_con.executed == at_init  # nothing ran on the shared attach connection


def test_run_reuses_pooled_connection_across_calls(fake_psycopg2) -> None:
    rt = _runtime(fake_psycopg2)
    made_after_init = len(fake_psycopg2)

    asyncio.run(rt.run(pg("SELECT id FROM t")))
    asyncio.run(rt.run(pg("SELECT id FROM t")))

    # No NEW connections were opened for either run() call: the pool's already-created
    # connection was borrowed and returned both times.
    assert len(fake_psycopg2) == made_after_init


def test_exhausted_pool_makes_the_next_caller_wait_not_fail(fake_psycopg2) -> None:
    # REQ-1882 (amended 2026-09-29): the (maxconn+1)th concurrent borrower waits for a free
    # connection instead of raising psycopg2's "connection pool exhausted".
    import threading

    rt = _runtime(fake_psycopg2)
    held = [rt._read_pool.getconn() for _ in range(_POOL_MAXCONN)]

    got: list[Any] = []
    started = threading.Event()

    def _borrow() -> None:
        started.set()
        got.append(rt._read_pool.getconn())

    t = threading.Thread(target=_borrow)
    t.start()
    started.wait(2)
    t.join(0.3)
    assert t.is_alive() and got == []  # still waiting, not failed

    rt._read_pool.putconn(held.pop())
    t.join(2)
    assert not t.is_alive() and len(got) == 1  # got the freed connection

    for c in held + got:
        rt._read_pool.putconn(c)


def test_exhausted_pool_wait_is_bounded(fake_psycopg2, monkeypatch) -> None:
    import psycopg2.pool

    import provisa.federation.pg_runtime as pg_runtime_mod

    monkeypatch.setattr(pg_runtime_mod, "_POOL_WAIT_S", 0.2)
    rt = _runtime(fake_psycopg2)
    held = [rt._read_pool.getconn() for _ in range(_POOL_MAXCONN)]

    with pytest.raises(psycopg2.pool.PoolError, match="no engine connection freed"):
        rt._read_pool.getconn()

    for c in held:
        rt._read_pool.putconn(c)
    rt._read_pool.putconn(rt._read_pool.getconn())  # slot accounting intact after the timeout


def test_run_discards_connection_on_failure(fake_psycopg2) -> None:
    rt = _runtime(fake_psycopg2)
    made_after_init = len(fake_psycopg2)

    borrowed = rt._read_pool.getconn()
    rt._read_pool.putconn(borrowed)
    borrowed.raise_on_execute = RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(rt.run(pg("SELECT id FROM t")))

    assert borrowed.closed  # the broken connection was discarded, not returned for reuse

    res = asyncio.run(rt.run(pg("SELECT id FROM t")))
    assert res.rows == [(1,), (2,)]
    assert len(fake_psycopg2) == made_after_init + 1


def test_bound_values_are_written_for_psycopg2_from_the_tree() -> None:
    """REQ-913: a statement with values is written again from its lowered tree in psycopg2's
    pyformat style: each ``$N`` a named ``%(pN)s`` however often it appears, a literal ``%``
    (a LIKE pattern, the modulo operator) doubled by the generator."""
    from provisa.federation.pg_runtime import _psycopg2_args

    statement = pg("SELECT * FROM t WHERE a LIKE 'x%' AND b = $1 AND c = $1 AND d % 2 = 0", [7])
    sql, params = _psycopg2_args(statement)
    assert sql == (
        "SELECT * FROM t WHERE a LIKE 'x%%' AND b = %(p1)s AND c = %(p1)s AND d %% 2 = 0"
    )
    assert params == {"p1": 7}
    # psycopg2 formats it back to the statement's own literal.
    assert (
        sql % {"p1": "7"} == "SELECT * FROM t WHERE a LIKE 'x%' AND b = 7 AND c = 7 AND d % 2 = 0"
    )


def test_a_statement_with_no_values_runs_as_written() -> None:
    from provisa.federation.pg_runtime import _psycopg2_args

    assert _psycopg2_args(pg("SELECT 'x%'")) == ("SELECT 'x%'",)


def test_describe_reads_the_statement_behind_a_false_filter(fake_psycopg2) -> None:
    """REQ-589, REQ-913: describe wraps the statement's tree, its values bound as any read's."""
    rt = _runtime(fake_psycopg2)
    stream = rt.describe_sync(pg("SELECT id FROM t WHERE a = $1", [3]))
    _ = stream.rows
    assert any(
        "SELECT * FROM (SELECT id FROM t WHERE a = %(p1)s) AS _provisa_describe WHERE FALSE"
        in c.executed
        for c in fake_psycopg2
    )


def test_a_driver_composed_statement_is_refused_by_name(fake_psycopg2) -> None:
    """A statement with no lowered tree has nothing to write psycopg2's binding from."""
    from provisa.transpiler.bind_style import DIALECT, BoundStatement

    rt = _runtime(fake_psycopg2)
    composed = BoundStatement("SELECT $1", (1,), DIALECT)
    with pytest.raises(TypeError, match="lowered tree"):
        rt.run_sync(composed)


# -- REQ-1905: a pool slot is never lost to the deadline's raise ----------------------------------


class _KeyboardStop(BaseException):
    """Stands for a raise that is not an ordinary error — what the deadline's watchdog delivers
    into a request's thread at an arbitrary point."""


def _all_slots_free(rt: PgFederationRuntime) -> bool:
    """Whether the read pool can hand out every one of its connections."""
    taken = [rt._read_pool.getconn() for _ in range(_POOL_MAXCONN)]
    for con in taken:
        rt._read_pool.putconn(con)
    return len(taken) == _POOL_MAXCONN


def test_a_raise_that_is_not_an_exception_during_a_read_still_gives_the_slot_back(
    fake_psycopg2,
) -> None:
    rt = _runtime(fake_psycopg2)
    for call in (lambda sql: rt.run_sync(pg(sql)), lambda sql: asyncio.run(rt.run(pg(sql)))):
        borrowed = rt._read_pool.getconn()
        rt._read_pool.putconn(borrowed)
        borrowed.raise_on_execute = _KeyboardStop()  # type: ignore[assignment]
        with pytest.raises(_KeyboardStop):
            call("SELECT id FROM t")
        assert borrowed.closed  # cut mid-statement: discarded, never reused
    assert _all_slots_free(rt)


def test_a_stream_closed_after_a_failed_commit_discards_its_connection(fake_psycopg2) -> None:
    rt = _runtime(fake_psycopg2)
    stream = rt.run_sync(pg("SELECT id FROM t"))
    con = next(c for c in fake_psycopg2 if "SELECT id FROM t" in c.executed)

    def _fail() -> None:
        raise RuntimeError("commit failed")

    con.commit = _fail  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="commit failed"):
        _ = stream.rows  # draining the stream closes it
    assert con.closed and _all_slots_free(rt)


def test_a_borrowed_raw_connection_goes_back_when_its_handle_cannot_be_built(
    fake_psycopg2,
) -> None:
    rt = _runtime(fake_psycopg2)
    borrowed = rt._read_pool.getconn()
    rt._read_pool.putconn(borrowed)  # this fake has no socket: building the handle fails
    with pytest.raises(AttributeError):
        rt.borrow_raw()
    assert borrowed.closed and _all_slots_free(rt)


def test_the_arrow_pool_keeps_its_count_when_a_connect_fails(monkeypatch) -> None:
    from adbc_driver_postgresql import dbapi as adbc_pg

    from provisa.federation.pg_runtime import _AdbcConnectionPool

    made: list[object] = []

    def _connect(*_: Any, **__: Any) -> object:
        if not made:
            made.append(None)
            raise RuntimeError("server unreachable")
        con = type("C", (), {"close": lambda self: None})()
        made.append(con)
        return con

    monkeypatch.setattr(adbc_pg, "connect", _connect)
    pool = _AdbcConnectionPool("postgresql://fake/db", minconn=0, maxconn=1)
    with pytest.raises(RuntimeError, match="server unreachable"):
        pool.getconn()
    con = pool.getconn()  # the failed connect did not use up the pool's one connection
    pool.discard(con)
    assert pool._created == 0


def _role_that_may_create_nothing(monkeypatch, found: object) -> None:
    """A role with no CREATE on the schema; ``found`` is what to_regprocedure answers it."""
    execute = _FakeCursor.execute

    def refusing(self: _FakeCursor, sql: str, params: Any = None) -> None:
        if sql.startswith("CREATE"):
            raise psycopg2.errors.InsufficientPrivilege("permission denied for schema public\n")
        execute(self, sql, params)
        if "to_regprocedure" in sql:
            self._rows = [(found,)]

    monkeypatch.setattr(_FakeCursor, "execute", refusing)


def test_a_role_that_may_not_create_provisa_raise_still_starts_and_says_why(
    fake_psycopg2, monkeypatch, caplog
) -> None:
    _role_that_may_create_nothing(monkeypatch, None)
    with caplog.at_level("WARNING", logger="provisa.federation.pg_runtime"):
        runtime = PgFederationRuntime(engine_dsn="postgresql://x")
    assert "provisa_raise does not exist: permission denied for schema public" in caplog.text
    assert runtime.computes_fakes is False


def test_provisa_raise_another_role_put_there_needs_no_warning(
    fake_psycopg2, monkeypatch, caplog
) -> None:
    _role_that_may_create_nothing(monkeypatch, "provisa_raise(text,text)")
    with caplog.at_level("WARNING", logger="provisa.federation.pg_runtime"):
        PgFederationRuntime(engine_dsn="postgresql://x")
    assert "provisa_raise" not in caplog.text


def test_the_install_reads_on_after_engines_race_to_replace_it(fake_psycopg2, monkeypatch) -> None:
    """Two engines starting together: PostgreSQL's ``tuple concurrently updated`` for the loser."""
    execute = _FakeCursor.execute

    def racing(self: _FakeCursor, sql: str, params: Any = None) -> None:
        if "provisa_raise(sqlstate" in sql:
            raise psycopg2.errors.InternalError_("tuple concurrently updated\n")
        execute(self, sql, params)

    monkeypatch.setattr(_FakeCursor, "execute", racing)
    PgFederationRuntime(engine_dsn="postgresql://x")
    assert any("to_regprocedure" in sql for sql in fake_psycopg2[0].executed)


class _FakeAdbcCursor:
    def __init__(self, con: "_FakeAdbcConnection") -> None:
        self.con = con

    def execute(self, sql: str, params: Any = None) -> None:
        del sql, params
        # ADBC dbapi: a statement outside autocommit opens a transaction
        if not self.con.autocommit:
            self.con.in_transaction = True

    def executescript(self, operation: str) -> None:
        self.execute(operation)

    def fetch_arrow_table(self) -> Any:
        import pyarrow as pa

        return pa.table({"id": [1]})

    def fetch_record_batch(self) -> Any:
        import pyarrow as pa

        return pa.RecordBatchReader.from_batches(
            pa.schema([("id", pa.int64())]), [pa.record_batch({"id": [1]})]
        )

    def adbc_cancel(self) -> None:
        pass

    def close(self) -> None:
        pass


class _FakeAdbcConnection:
    def __init__(self, autocommit: bool) -> None:
        self.autocommit = autocommit
        self.in_transaction = False

    def cursor(self) -> _FakeAdbcCursor:
        return _FakeAdbcCursor(self)

    def commit(self) -> None:
        self.in_transaction = False

    def rollback(self) -> None:
        self.in_transaction = False

    def close(self) -> None:
        pass


def test_an_arrow_read_gives_back_no_connection_inside_a_transaction(
    fake_psycopg2, monkeypatch
) -> None:
    """A pooled engine connection left idle in its read's transaction keeps that read's lock on the
    tables it read: a session's DROP SCHEMA in the same database then waits on it, for as long as
    the connection sits in the pool (DELETE /data/cypher/session hung on the pg engine)."""
    from adbc_driver_postgresql import dbapi as adbc_pg

    made: list[_FakeAdbcConnection] = []

    def _connect(dsn: str, *_: Any, autocommit: bool = False, **__: Any) -> _FakeAdbcConnection:
        del dsn
        made.append(_FakeAdbcConnection(autocommit))
        return made[-1]

    monkeypatch.setattr(adbc_pg, "connect", _connect)
    rt = _runtime(fake_psycopg2)
    monkeypatch.setattr(rt, "refresh_live_relations", lambda sql: None)
    assert rt.run_arrow(pg("SELECT id FROM t")).num_rows == 1
    schema, batches = rt.run_arrow_stream(pg("SELECT id FROM t"))
    assert sum(b.num_rows for b in batches) == 1 and schema.names == ["id"]
    assert made and not any(con.in_transaction for con in made)


def test_a_renewed_read_pool_opens_every_connection_with_the_new_dsn(fake_psycopg2) -> None:
    """REQ-986: pg_clickhouse's session settings are in the startup options, so a pool given new
    options closes the connections it holds: idle ones at once, a checked-out one when given back."""
    rt = _runtime(fake_psycopg2)
    pool = rt._read_pool
    idle = pool.getconn()
    out = pool.getconn()
    pool.putconn(idle)
    pool.renew("postgresql://fake/db?options=-c%20x.y%3D1")
    assert idle.closed
    assert not out.closed
    pool.putconn(out)
    assert out.closed
    fresh = pool.getconn()
    assert fresh.dsn == "postgresql://fake/db?options=-c%20x.y%3D1"
    pool.putconn(fresh)
    assert not fresh.closed
    assert _all_slots_free(rt)


def test_a_renewed_arrow_pool_opens_every_connection_with_the_new_dsn(monkeypatch) -> None:
    from adbc_driver_postgresql import dbapi as adbc_pg

    from provisa.federation.pg_runtime import _AdbcConnectionPool

    class _Con:
        def __init__(self, dsn: str) -> None:
            self.dsn = dsn
            self.closed = False

        def cursor(self) -> Any:
            return type(
                "Cur", (), {"executescript": lambda s, sql: None, "close": lambda s: None}
            )()

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(adbc_pg, "connect", lambda dsn, **_: _Con(dsn))
    pool = _AdbcConnectionPool("postgresql://fake/db", minconn=0, maxconn=2)
    idle = pool.getconn()
    out = pool.getconn()
    pool.putconn(idle)
    pool.renew("postgresql://fake/db?options=x")
    assert idle.closed
    assert not out.closed
    pool.putconn(out)
    assert out.closed
    fresh = pool.getconn()
    assert fresh.dsn == "postgresql://fake/db?options=x"
    pool.putconn(fresh)
    assert not fresh.closed
    assert pool._created == 1
