# Copyright (c) 2026 Kenneth Stott
# Canary: 5fed965f-7a98-4b4e-9f8a-e8214ab07cdf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How a statement running on a database driver is stopped from another thread (REQ-1905, REQ-2282).

A request that ends early -- at its deadline, or because its client left -- stops its statement
through the cancel its driver registered (``core.request_deadline``). :func:`dbapi_cancel` is that
cancel for a DB-API connection, by its driver; a driver with a client of its own (BigQuery,
Athena, Snowflake) registers its own where it runs a statement. :data:`NO_CANCEL` names every
driver that has none, and what ends its statement instead.
"""

# Requirements: REQ-1882, REQ-1905, REQ-2282

from __future__ import annotations

import contextlib
import logging
import weakref
from collections.abc import Callable, Iterator
from typing import Any

from provisa.core import request_deadline
from provisa.core.sync_pool import watch_sqlalchemy_pools

log = logging.getLogger(__name__)

# A connection a cancel was sent for is closed, not lent again, by every SQLAlchemy pool this
# module's cancels run on, as by BlockingPool (request_deadline.spoiled).
watch_sqlalchemy_pools()

#: The drivers with no way to stop a running statement: the source or engine, as the product names
#: it, and what ends its statement. docs/engines.md carries this table and
#: tests/unit/test_statement_cancel.py holds the two together.
NO_CANCEL: dict[str, str] = {
    "IBM Db2 engine": "Its Python driver has no cancel. The statement runs until Db2 finishes it.",
    "MonetDB engine": (
        "Its Python driver has no cancel. The statement runs until MonetDB finishes it."
    ),
    "Qdrant source": (
        "Its API has no cancel. Each call of a read or a write carries a time limit of 5 "
        "seconds, or what is left of the request if that is less. Qdrant stops a read at that "
        "limit. A write it has not applied by then fails the statement, and Qdrant still "
        "applies it."
    ),
}


#: The drivers cancelled by ``KILL QUERY`` on a second connection (MySQL has no in-band cancel).
KILL_QUERY_DRIVERS = ("pymysql", "MySQLdb", "singlestoredb")

#: SingleStore connection ids and the aggregators that hold them, by connection: each is asked of
#: the server once.
_singlestore_threads: weakref.WeakKeyDictionary[Any, tuple[int, int]] = weakref.WeakKeyDictionary()

#: How many second connections a SingleStore kill opens to reach the statement's aggregator. A
#: workspace spreads new connections over its aggregators (four on the warehouse lane's, about one
#: in four reaching each): 32 tries miss one aggregator about once in ten thousand kills.
SINGLESTORE_SIDE_ATTEMPTS = 32


def _server_thread(dbapi_conn: Any) -> tuple[int, int | None]:
    """The id ``KILL QUERY`` names the statement on ``dbapi_conn`` by, and for SingleStore the
    aggregator that holds it, read while the connection is idle. MySQL's handshake carries the id,
    as the driver's ``thread_id()``, and one server holds every thread. A SingleStore workspace
    serves one address from several aggregators, and each one's ``KILL`` knows only its own threads
    (warehouse runs 49464642310 and 49561420268: ``KILL QUERY`` answered 1094 "Unknown thread id"
    from another aggregator), so SingleStore's are its ``CONNECTION_ID()`` and
    ``@@aggregator_id``."""
    if driver_of(dbapi_conn) != "singlestoredb":
        return dbapi_conn.thread_id(), None
    if dbapi_conn not in _singlestore_threads:
        cur = dbapi_conn.cursor()
        try:
            cur.execute("SELECT CONNECTION_ID(), @@aggregator_id")
            ((thread_id, aggregator),) = cur.fetchall()
        finally:
            cur.close()
        _singlestore_threads[dbapi_conn] = (int(thread_id), int(aggregator))
    return _singlestore_threads[dbapi_conn]


def _on_aggregator(aggregator: int, open_side_conn: Callable[[], Any]) -> Any:
    """A second SingleStore connection served by ``aggregator``. Each one opened that another
    aggregator serves is closed unused."""
    for _ in range(SINGLESTORE_SIDE_ATTEMPTS):
        side = open_side_conn()
        try:
            cur = side.cursor()
            cur.execute("SELECT @@aggregator_id")
            ((serving,),) = cur.fetchall()
            cur.close()
        except BaseException:
            side.close()
            raise
        if int(serving) == aggregator:
            return side
        side.close()
    raise RuntimeError(
        f"none of {SINGLESTORE_SIDE_ATTEMPTS} connections reached SingleStore aggregator "
        f"{aggregator}, the only one whose KILL QUERY knows the statement"
    )


def _kill_query(dbapi_conn: Any, open_side_conn: Callable[[], Any]) -> Callable[[], None]:
    """The MySQL protocol's cancel: the statement's own connection is busy, so ``KILL QUERY`` for
    its server thread goes over a short-lived second connection with the same credentials, on
    SingleStore one its aggregator serves. The thread is read here, so this is made before the
    statement starts."""
    thread_id, aggregator = _server_thread(dbapi_conn)

    def kill() -> None:
        side = (
            open_side_conn() if aggregator is None else _on_aggregator(aggregator, open_side_conn)
        )
        try:
            cur = side.cursor()
            cur.execute(f"KILL QUERY {int(thread_id)}")
            cur.close()
        finally:
            side.close()

    return kill


def _firebird_cancel(dbapi_conn: Any) -> Callable[[], None]:
    """Firebird's ``fb_cancel_operation`` on the connection's attachment, which the driver's own
    connection does not expose."""
    from firebird.driver.types import CancelType

    return lambda: dbapi_conn._att.cancel_operation(CancelType.RAISE)


def driver_of(dbapi_conn: Any) -> str:
    """The package the DB-API connection ``dbapi_conn`` comes from."""
    return type(dbapi_conn).__module__.split(".")[0]


def dbapi_cancel(
    dbapi_conn: Any, cur: Any | None, open_side_conn: Callable[[], Any]
) -> Callable[[], None] | None:
    """What stops the statement running on ``dbapi_conn`` from another thread, or None when its
    driver has no cancel (:data:`NO_CANCEL`).

    psycopg2/psycopg (also redshift, greenplum, yugabytedb, cockroachdb, openGauss), oracledb,
    hdbcli and vertica_python cancel through the connection; sqlite3 through its ``interrupt()``;
    pyodbc and trino through the cursor, created before execute; PyMySQL, mysqlclient and
    singlestoredb through ``KILL QUERY`` on a second connection; the Exasol websocket DBAPI
    through its pyexasol connection's ``abort_query()`` (thread-safe by design,
    pyexasol/connection.py); firebird-driver through its attachment."""
    driver = driver_of(dbapi_conn)
    if driver in ("psycopg2", "psycopg", "oracledb", "hdbcli", "vertica_python"):
        return dbapi_conn.cancel
    if driver in ("pyodbc", "trino"):
        if cur is None:
            raise RuntimeError(f"{driver} cancel needs the cursor: create it before execute")
        return cur.cancel
    if driver == "sqlite3":
        return dbapi_conn.interrupt
    if driver in KILL_QUERY_DRIVERS:
        return _kill_query(dbapi_conn, open_side_conn)
    if driver == "exasol":
        return dbapi_conn.connection.abort_query
    if driver == "firebird":
        return _firebird_cancel(dbapi_conn)
    return None


def _side_connection(engine: Any) -> Any:
    """A DB-API connection opened as ``engine``'s own are and outside its pool: a full pool must
    not hold up the cancel of a statement on one of its connections."""
    side = engine.pool.recreate().connect()
    side.detach()
    return side


def sqlalchemy_cancel(conn: Any) -> Callable[[], None]:
    """What stops the statement the SQLAlchemy connection ``conn`` is running, whichever database
    its URL names. The DB-API cursor, which some drivers cancel through, exists only once
    SQLAlchemy has made it, so it is noted as each statement starts. A driver of a JDBC source's
    own choosing that :func:`dbapi_cancel` does not know is cancelled through its cursor's or
    connection's ``cancel`` where it has one."""
    from sqlalchemy import event

    dbapi_conn = conn.connection.dbapi_connection
    running: list[Any] = []
    # KILL QUERY names a server thread, read while the connection is still idle.
    kill = (
        _kill_query(dbapi_conn, lambda: _side_connection(conn.engine))
        if driver_of(dbapi_conn) in KILL_QUERY_DRIVERS
        else None
    )

    def started(_conn: Any, cursor: Any, *_: Any) -> None:
        running[:] = [cursor]
        request_deadline.check()  # a deadline that passed before there was a cursor to cancel

    event.listen(conn, "before_cursor_execute", started)

    def cancel() -> None:
        if not running:
            return  # no statement has started on the connection
        [cursor] = running
        if kill is not None:
            kill()
            return
        stop = dbapi_cancel(dbapi_conn, cursor, lambda: _side_connection(conn.engine))
        if stop is None:
            stop = getattr(cursor, "cancel", None) or getattr(dbapi_conn, "cancel", None)
        if callable(stop):
            stop()

    return cancel


@contextlib.contextmanager
def trino_cancellable(cur: Any) -> Iterator[None]:
    """The enclosed call runs a statement on the Trino DB-API cursor ``cur``, cancelled by the
    request's deadline. Trino answers a statement with the address it is cancelled at; one ended
    before that answer came is cancelled here, once it has."""
    shield = request_deadline.shielded()
    try:
        with request_deadline.cancel_on_deadline(lambda: cur.cancel()):
            yield
    except BaseException:
        dl = request_deadline.current()
        if dl is not None and dl.fired:
            with shield.lock:
                shield.settle()
                try:
                    cur.cancel()
                except Exception:  # the request reports why it ended, not that its cancel failed
                    log.exception("cancelling a Trino statement of an ended request failed")
        raise
