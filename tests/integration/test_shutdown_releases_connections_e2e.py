# Copyright (c) 2026 Kenneth Stott
# Canary: 8b3e1f72-4c9d-4a56-b0e7-2d6f9c1a5e84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A server that shuts down leaves no PostgreSQL backend connected (REQ-1316, REQ-258).

Every connection the app opens during its life is closed by its shutdown, including when the
config was re-applied while it ran (the settings and setup routers re-run ``_load_and_build``).
Three holders used to outlive it: the native engine's runtime (its DuckDB-attached sources keep a
postgres-extension pool) was never closed; a build pass still running, or one a finishing build
chained into, rebuilt that runtime after the engine closed; and each re-apply built new
control-plane engines, leaving every handle over the old ones with a pool nothing closed. A
process holding connections after its shutdown starves the server's ``max_connections`` for
whatever runs next (it failed the multi-worker suites that followed it).

A pool's idle connections stay until its reaper closes them, a minute after their last use, so
the server's list of backends shows a holder left open only when it was used just before the
shutdown (one did, once, in a full integration run). The test also asks the process itself: no
native engine still holds a runtime, no DuckDB runtime is open, and no DuckDB database the app
opened still holds a postgres attach; each one found is named by its holder.

Lands on the TEST instance's PostgreSQL only; the app is the in-process one the session config
describes."""

# Requirements: REQ-1316, REQ-258

from __future__ import annotations

import gc
import os
import threading
import time
import traceback
import weakref

import pytest
import sqlalchemy as sa

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio(loop_scope="session")]


def _server() -> sa.Engine:
    url = "postgresql+psycopg://provisa:provisa@{h}:{p}/postgres".format(
        h=os.environ.get("PG_HOST", "localhost"), p=os.environ.get("PG_PORT", "5432")
    )
    return sa.create_engine(url, poolclass=sa.pool.NullPool)


#: How long a closed connection's backend is given to exit. A client's close returns once it has
#: sent its terminate; the server ends that backend after, and pg_stat_activity lists it until its
#: process has exited. A connection still held by the app stays listed however long this is.
_BACKEND_EXIT_S = 5.0


def _opened_since(server: sa.Engine, started) -> list:
    """The client backends connected now that were opened at or after ``started``."""
    with server.connect() as conn:
        return conn.execute(
            sa.text(
                # Who holds each one (login, client address, application) names the holder.
                "SELECT pid, datname, left(query, 60), usename, client_addr::text, "
                "application_name, backend_start::text FROM pg_stat_activity "
                "WHERE backend_type = 'client backend' AND pid <> pg_backend_pid() "
                "AND backend_start >= :started"
            ),
            {"started": started},
        ).fetchall()


def _left_after_exit(server: sa.Engine, started) -> list:
    """The backends opened at or after ``started`` still connected once the ones whose client
    closed them have had :data:`_BACKEND_EXIT_S` to exit."""
    deadline = time.monotonic() + _BACKEND_EXIT_S
    left = _opened_since(server, started)
    while left and time.monotonic() < deadline:
        time.sleep(0.05)
        left = _opened_since(server, started)
    return left


def _holder(obj) -> str:
    """What holds ``obj``: the type of each object referring to it."""
    return ", ".join(sorted({type(r).__name__ for r in gc.get_referrers(obj)}))


def _postgres_attaches(con) -> list | None:
    """The postgres databases ``con`` holds attached, or None when it is closed."""
    import duckdb

    try:
        return con.execute(
            "SELECT database_name FROM duckdb_databases() WHERE type = 'postgres'"
        ).fetchall()
    except duckdb.ConnectionException:
        return None


def _how(obj, dropped: set[int]) -> str:
    """Whether ``obj`` was dropped without its close (unreachable, kept only by DEBUG_SAVEALL) or
    is still held, and by what."""
    return "dropped without a close" if id(obj) in dropped else f"held by {_holder(obj)}"


def _app_frames() -> str:
    """The frames of the current stack in Provisa's own code, with the thread running it."""
    frames = [
        f
        for f in traceback.extract_stack()[:-2]
        if "/provisa/" in f.filename and "/.venv/" not in f.filename
    ]
    return f"thread {threading.current_thread().name}:\n" + "".join(traceback.format_list(frames))


def _held_open(opened: list, origins: dict[int, str]) -> list[str]:
    """Everything that can keep a PostgreSQL backend after the shutdown, each with its holder: a
    native engine still holding a runtime, a DuckDB runtime not closed, a PostgreSQL connection
    the app opened that is not closed, and a DuckDB database the app opened that is still open
    with a postgres attach (named by where it was opened). A pool's idle connections are closed
    by its reaper a minute after their last use, so the server's own list shows such a holder
    only when it was used just before the shutdown; these show it always. A holder dropped
    without its close (unreachable, freed only by the collector) is kept by DEBUG_SAVEALL and
    named too: the collector freeing it is not its close."""
    import psycopg

    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
    from provisa.federation.native_backend import NativeEngineBackend

    gc.set_debug(gc.DEBUG_SAVEALL)
    try:
        gc.collect()
        dropped = {id(o) for o in gc.garbage}
        held = []
        for obj in gc.get_objects():
            if isinstance(obj, NativeEngineBackend) and obj._runtime is not None:
                held.append(f"{type(obj).__name__} still holds its runtime ({_how(obj, dropped)})")
            elif isinstance(obj, DuckDBFederationRuntime) and not obj._closed:
                held.append(
                    f"a DuckDB runtime not closed ({_how(obj, dropped)}), built at:\n"
                    f"{vars(obj).get('_test_origin')}"
                )
            elif isinstance(obj, psycopg.Connection) and not obj.closed:
                pid = obj.info.backend_pid
                if pid in origins:
                    held.append(
                        f"PostgreSQL connection {pid} not closed ({_how(obj, dropped)}), opened at:\n"
                        f"{origins[pid]}"
                    )
        # Inside the collection kept: a DuckDB database kept alive only by a dropped holder is
        # still open here, and freed by the collect below.
        for ref, where in opened:
            con = ref()
            if con is None:
                continue
            attaches = _postgres_attaches(con)
            if attaches:
                held.append(f"a DuckDB database still attached to {attaches}, opened at:\n{where}")
    finally:
        gc.set_debug(0)
        gc.garbage.clear()
        gc.collect()
    return held


def _socket_holders() -> list[str]:
    """Every process on this host with a connection to the server open, by pid: this process, one
    of its children, or another. The server sees every one of them at the same address (the
    container network's gateway), so only the host names which process holds a backend."""
    import psutil

    port = int(os.environ.get("PG_PORT", "5432"))
    me = psutil.Process()
    children = {c.pid for c in me.children(recursive=True)}
    counts: dict[int | None, int] = {}
    for c in psutil.net_connections("inet"):
        if c.status == psutil.CONN_ESTABLISHED and c.raddr and c.raddr.port == port:
            counts[c.pid] = counts.get(c.pid, 0) + 1
    out = []
    for pid, n in sorted(counts.items(), key=lambda kv: str(kv[0])):
        if pid == me.pid:
            who = "this process"
        elif pid in children:
            who = f"child {' '.join(psutil.Process(pid).cmdline())[:300]}"
        elif pid is None:
            who = "a process this user cannot read"
        else:
            who = f"other {' '.join(psutil.Process(pid).cmdline())[:300]}"
        out.append(f"pid {pid} ({who}): {n} connection(s)")
    return out


async def test_a_lifespan_with_a_reapplied_config_leaves_no_backend_open(monkeypatch):
    os.environ.setdefault("PG_PASSWORD", "provisa")
    from provisa.core import engine_memory

    # Every DuckDB database the app opens, by where it was opened, so one left open is named.
    opened: list = []
    connect = engine_memory.connect

    def _recorded(*args, **kwargs):
        con = connect(*args, **kwargs)
        opened.append((weakref.ref(con), "".join(traceback.format_stack(limit=12)[:-1])))
        return con

    monkeypatch.setattr(engine_memory, "connect", _recorded)

    # Every DuckDB runtime the app builds, by where it was built.
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    init = DuckDBFederationRuntime.__init__

    def _built(self, *args, **kwargs):
        init(self, *args, **kwargs)
        self._test_origin = _app_frames()

    monkeypatch.setattr(DuckDBFederationRuntime, "__init__", _built)

    # Every PostgreSQL connection the app's SQLAlchemy pools open, by its backend pid.
    import psycopg

    origins: dict[int, str] = {}

    def _connected(dbapi_connection, _record):
        if isinstance(dbapi_connection, psycopg.Connection):
            origins[dbapi_connection.info.backend_pid] = _app_frames()

    sa.event.listen(sa.engine.Engine, "connect", _connected)
    # A long-lived process (a full lane, an hour of tests before this one) collects its oldest
    # generation rarely: a holder dropped without its close is then not freed by the collector
    # before the backends are read. Full collections are held off here so a fresh process reads
    # them as that one does.
    thresholds = gc.get_threshold()
    gc.set_threshold(thresholds[0], thresholds[1], 10**9)
    try:
        await _lifespan_and_reapply(_server(), opened, origins)
    finally:
        gc.set_threshold(*thresholds)
        sa.event.remove(sa.engine.Engine, "connect", _connected)


async def _lifespan_and_reapply(server: sa.Engine, opened: list, origins: dict[int, str]) -> None:
    """Run the app's lifespan with a re-applied config inside it, then assert nothing it opened
    is still connected or held."""
    from provisa.api.app import _load_and_build, create_app
    from provisa.core import model_change

    with server.connect() as conn:
        started = conn.execute(sa.text("SELECT now()")).scalar()
    app = create_app()
    async with app.router.lifespan_context(app):
        assert _opened_since(server, started), "the app opened no connection to observe"
        # A re-applied config, as the settings router runs it: inside the request's model-change
        # scope (ModelChangeMiddleware), since loading the config writes the model.
        async with model_change.scope("PUT /admin/config", actor=lambda: "test"):
            await _load_and_build()
    left = _left_after_exit(server, started)
    server.dispose()
    sockets = _socket_holders() if left else []
    held = _held_open(opened, origins)
    named = {pid: origins[pid] for pid, *_ in left if pid in origins}
    assert left == [] and held == [], (
        f"backends still connected after shutdown: {left}; opened at: {named}; "
        f"connections to the server by process: {sockets}; held open: {held}"
    )
