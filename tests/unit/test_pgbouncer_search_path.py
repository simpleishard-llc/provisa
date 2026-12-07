# Copyright (c) 2026 Kenneth Stott
# Canary: a4f9b2e1-7c3d-4f86-b0a2-9e5c8d3f1a74
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PgBouncer transaction-pooling: search_path set as a session-level statement in acquire()
is wiped by DISCARD ALL before the caller's first transaction begins.  Every transaction and
every standalone statement must reach the org schema even when the connection's session-level
search_path has been reset between acquire() and the work."""

# Requirements: REQ-828 (control-plane store behind PgBouncer in transaction mode)

from __future__ import annotations

import pytest
from sqlalchemy import event

from provisa.core.database import Database
from provisa.core.environments import org_schema

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

_ORG = "default"


def _db_without_url_search_path(control_plane) -> tuple[Database, str]:
    """Return a Database whose URL carries NO search_path option.

    control_plane.org() embeds the schema in the connection URL
    (``?options=-csearch_path=...``), which means every new connection is
    already scoped — masking the PgBouncer reset.  Here we use the plain URL
    so the only source of scope is Database.search_path, which _session_statement
    sets as a session-level statement.  DISCARD ALL (simulated below) wipes it."""
    schema = org_schema(_ORG)
    engine = control_plane.engine()  # plain URL, no -csearch_path option
    return Database(engine, name="pgbouncer-test", search_path=schema), schema


async def test_transaction_sees_org_schema_after_pgbouncer_session_reset(control_plane):
    """conn.transaction() must set search_path inside the transaction.

    Without the fix, search_path reset between acquire() and transaction() leaves
    the connection pointing at the role's default schema (public), and an unqualified
    UPDATE / SELECT on an org-schema table raises
      relation "pgbouncer_probe" does not exist."""
    db, schema = _db_without_url_search_path(control_plane)

    with control_plane.engine().begin() as raw:
        raw.exec_driver_sql(f'CREATE TABLE IF NOT EXISTS "{schema}".pgbouncer_probe (val integer)')
        raw.exec_driver_sql(f'DELETE FROM "{schema}".pgbouncer_probe')
        raw.exec_driver_sql(f'INSERT INTO "{schema}".pgbouncer_probe VALUES (42)')

    async with db.acquire() as conn:
        # Simulate PgBouncer's server_reset_query = DISCARD ALL:
        # The session-level SET search_path issued by acquire() is wiped here,
        # exactly as PgBouncer resets the server connection after releasing it.
        conn._sc.exec_driver_sql("RESET search_path")
        conn._sc.commit()

        # This transaction must still reach the org schema despite the reset above.
        async with conn.transaction():
            rows = await conn.fetch("SELECT val FROM pgbouncer_probe")

    assert [dict(r) for r in rows] == [{"val": 42}]


async def test_standalone_statement_sees_org_schema_after_pgbouncer_session_reset(control_plane):
    """A standalone fetchval outside transaction() must also reach the org schema
    even when the session search_path was reset (simulating PgBouncer DISCARD ALL)."""
    db, schema = _db_without_url_search_path(control_plane)

    with control_plane.engine().begin() as raw:
        raw.exec_driver_sql(f'CREATE TABLE IF NOT EXISTS "{schema}".pgbouncer_probe (val integer)')

    async with db.acquire() as conn:
        # Simulate PgBouncer's server_reset_query = DISCARD ALL
        conn._sc.exec_driver_sql("RESET search_path")
        conn._sc.commit()

        # Standalone statement (outside explicit transaction) must still see the org schema.
        result = await conn.fetchval("SELECT count(*) FROM pgbouncer_probe")

    assert isinstance(result, int)


def _statements(engine) -> list[str]:
    """Every statement SQLAlchemy sends on ``engine`` from here on (BEGIN is psycopg's own and is
    not among them)."""
    seen: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda *a: seen.append(a[2]))
    return seen


async def test_the_search_path_rides_in_each_transactions_own_begin(control_plane):
    """No round trip of its own: the org's search_path is set by the BEGIN psycopg sends to open
    the transaction, so no separate SET LOCAL statement is sent, for a standalone statement or an
    explicit transaction, and both still reach the org schema after a PgBouncer-style reset."""
    db, schema = _db_without_url_search_path(control_plane)
    with control_plane.engine().begin() as raw:
        raw.exec_driver_sql(f'CREATE TABLE IF NOT EXISTS "{schema}".pgbouncer_probe (val integer)')
        raw.exec_driver_sql(f'DELETE FROM "{schema}".pgbouncer_probe')
        raw.exec_driver_sql(f'INSERT INTO "{schema}".pgbouncer_probe VALUES (7)')
    sent = _statements(db.engine)

    async with db.acquire() as conn:
        conn._sc.exec_driver_sql("RESET search_path")  # PgBouncer's DISCARD ALL
        conn._sc.commit()
        standalone = await conn.fetchval("SELECT val FROM pgbouncer_probe")
        conn._sc.exec_driver_sql("RESET search_path")
        conn._sc.commit()
        async with conn.transaction():
            in_tx = await conn.fetchval("SELECT val FROM pgbouncer_probe")

    assert (standalone, in_tx) == (7, 7)
    assert not [s for s in sent if "SET LOCAL" in s]


async def test_the_scoped_begin_is_reapplied_after_psycopg_rebuilds_its_begin(control_plane):
    """psycopg clears its cached BEGIN whenever a transaction setting changes (here read_only);
    the next statement sets the scope again rather than opening a transaction without it."""
    db, schema = _db_without_url_search_path(control_plane)
    with control_plane.engine().begin() as raw:
        raw.exec_driver_sql(f'CREATE TABLE IF NOT EXISTS "{schema}".pgbouncer_probe (val integer)')

    async with db.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM pgbouncer_probe") is not None
        driver = conn._sc.connection.driver_connection
        driver.read_only = False  # psycopg resets its cached BEGIN here
        conn._sc.exec_driver_sql("RESET search_path")
        conn._sc.commit()
        assert isinstance(await conn.fetchval("SELECT count(*) FROM pgbouncer_probe"), int)


async def test_the_scoped_begin_does_not_outlive_the_checkout(control_plane):
    """psycopg's own BEGIN is never rewritten: after release a raw checkout of the same pooled
    connection opens its transactions on the role's default search_path."""
    schema = org_schema(_ORG)
    engine = control_plane.engine(pool_size=1, max_overflow=0)
    db = Database(engine, name="pgbouncer-test", search_path=schema)

    async with db.acquire() as conn:
        await conn.fetchval("SELECT 1")
        driver = conn._sc.connection.driver_connection
        assert driver._get_tx_start_command() == b"BEGIN"

    with engine.connect() as raw:
        assert raw.connection.driver_connection is driver
        assert raw.exec_driver_sql("SHOW search_path").scalar() == '"$user", public'


def _internal_commands(driver) -> list[bytes]:
    """Every internal command psycopg sends on ``driver`` from here on through its own
    ``_exec_command`` (its BEGIN, COMMIT, ROLLBACK)."""
    seen: list[bytes] = []
    own = driver._exec_command

    def recording(command, *args, **kwargs):
        seen.append(command if isinstance(command, bytes) else str(command).encode())
        return own(command, *args, **kwargs)

    driver._exec_command = recording
    return seen


async def test_psycopg_never_sends_a_two_command_begin(control_plane):
    """psycopg 3.3.5+ refuses an internal command that returns more than one result ("received 2
    results from command 'BEGIN; SET LOCAL search_path ...'"), which crash-looped a clean install
    resolving the newest psycopg 3.3. The scoped BEGIN is sent by Provisa itself; every command
    psycopg sends on its own is a single one, for a standalone statement, an explicit transaction,
    a savepoint, an executemany and a COPY."""
    import sqlalchemy as sa

    db, schema = _db_without_url_search_path(control_plane)
    _probe(control_plane, schema)
    probe = sa.Table("pgbouncer_probe", sa.MetaData(), sa.Column("val", sa.Integer))

    async with db.acquire() as conn:
        sent = _internal_commands(conn._sc.connection.driver_connection)
        _pgbouncer_reset(conn)
        await conn.fetchval("SELECT count(*) FROM pgbouncer_probe")
        await conn.executemany("INSERT INTO pgbouncer_probe VALUES ($1)", [(1,)])
        await conn.bulk_copy(probe, [{"val": 2}])
        async with conn.transaction():
            async with conn.transaction():
                await conn.execute("INSERT INTO pgbouncer_probe VALUES ($1)", 3)

    assert sent, "psycopg sent no internal command (no COMMIT): the recorder is not in its path"
    assert not [c for c in sent if b";" in c], sent
    assert _probe_values(control_plane, schema) == [1, 2, 3]


async def test_a_transaction_that_runs_nothing_opens_none(control_plane):
    """The scoped BEGIN goes out with a block's first statement: an empty block leaves the
    connection idle, not inside a transaction SQLAlchemy never saw begin."""
    from psycopg import pq

    db, _schema = _db_without_url_search_path(control_plane)

    async with db.acquire() as conn:
        async with conn.transaction():
            pass
        status = conn._sc.connection.driver_connection.pgconn.transaction_status

    assert status == pq.TransactionStatus.IDLE


async def test_a_savepoint_first_in_a_transaction_reaches_the_org_schema(control_plane):
    """A nested block as the outer block's first step opens the transaction with the scoped
    BEGIN, so the statements inside the savepoint run in the org schema."""
    db, schema = _db_without_url_search_path(control_plane)
    _probe(control_plane, schema)

    async with db.acquire() as conn:
        _pgbouncer_reset(conn)
        async with conn.transaction():
            async with conn.transaction():
                await conn.execute("INSERT INTO pgbouncer_probe VALUES ($1)", 12)

    assert _probe_values(control_plane, schema) == [12]


def _probe(control_plane, schema: str) -> None:
    with control_plane.engine().begin() as raw:
        raw.exec_driver_sql(f'CREATE TABLE IF NOT EXISTS "{schema}".pgbouncer_probe (val integer)')
        raw.exec_driver_sql(f'DELETE FROM "{schema}".pgbouncer_probe')


def _pgbouncer_reset(conn) -> None:
    """PgBouncer's server_reset_query (DISCARD ALL) between the checkout and the work."""
    conn._sc.exec_driver_sql("RESET search_path")
    conn._sc.commit()


def _probe_values(control_plane, schema: str) -> list[int]:
    with control_plane.engine().connect() as raw:
        rows = raw.exec_driver_sql(f'SELECT val FROM "{schema}".pgbouncer_probe ORDER BY val')
        return [r[0] for r in rows]


async def test_executemany_opens_its_transaction_in_the_org_schema(control_plane):
    """psycopg runs executemany in pipeline mode, which sends the BEGIN on the extended protocol:
    a scoped ``BEGIN; SET LOCAL ...`` there is refused ("cannot insert multiple commands into a
    prepared statement"). The batch still opens its transaction in the org schema, standalone
    and as a raw statement."""
    db, schema = _db_without_url_search_path(control_plane)
    _probe(control_plane, schema)

    async with db.acquire() as conn:
        _pgbouncer_reset(conn)
        await conn.executemany("INSERT INTO pgbouncer_probe VALUES ($1)", [(1,), (2,)])

    assert _probe_values(control_plane, schema) == [1, 2]


async def test_core_executemany_opens_its_transaction_in_the_org_schema(control_plane):
    """The Core path (execute_core_many: one compiled statement, many parameter sets) is the
    same psycopg executemany."""
    import sqlalchemy as sa

    db, schema = _db_without_url_search_path(control_plane)
    _probe(control_plane, schema)
    probe = sa.table("pgbouncer_probe", sa.column("val", sa.Integer))

    async with db.acquire() as conn:
        _pgbouncer_reset(conn)
        await conn.execute_core_many(probe.insert(), [{"val": 3}, {"val": 4}])

    assert _probe_values(control_plane, schema) == [3, 4]


async def test_executemany_inside_a_transaction_and_a_savepoint_reaches_the_org_schema(
    control_plane,
):
    """An executemany that opens the explicit transaction, then one inside a savepoint."""
    db, schema = _db_without_url_search_path(control_plane)
    _probe(control_plane, schema)

    async with db.acquire() as conn:
        _pgbouncer_reset(conn)
        async with conn.transaction():
            await conn.executemany("INSERT INTO pgbouncer_probe VALUES ($1)", [(5,)])
            async with conn.transaction():
                await conn.executemany("INSERT INTO pgbouncer_probe VALUES ($1)", [(6,)])

    assert _probe_values(control_plane, schema) == [5, 6]


async def test_copy_opens_its_transaction_in_the_org_schema(control_plane):
    """bulk_copy's COPY into an unqualified table runs in the org schema."""
    import sqlalchemy as sa

    db, schema = _db_without_url_search_path(control_plane)
    _probe(control_plane, schema)
    probe = sa.Table("pgbouncer_probe", sa.MetaData(), sa.Column("val", sa.Integer))

    async with db.acquire() as conn:
        _pgbouncer_reset(conn)
        assert await conn.bulk_copy(probe, [{"val": 8}, {"val": 9}]) == 2

    assert _probe_values(control_plane, schema) == [8, 9]


async def test_an_autocommit_read_reaches_the_org_schema(control_plane):
    """read_alone sends no BEGIN (autocommit): its scope is the session SET, not the BEGIN."""
    import sqlalchemy as sa

    db, schema = _db_without_url_search_path(control_plane)
    _probe(control_plane, schema)
    probe = sa.table("pgbouncer_probe", sa.column("val", sa.Integer))
    with control_plane.engine().begin() as raw:
        raw.exec_driver_sql(f'INSERT INTO "{schema}".pgbouncer_probe VALUES (11)')

    async with db.acquire() as conn:
        _pgbouncer_reset(conn)
        rows = (await conn.read_alone(sa.select(probe.c.val))).all()

    assert [r[0] for r in rows] == [11]


async def test_a_standalone_upsert_inserts_in_the_org_schema(control_plane):
    """upsert's INSERT runs in a savepoint of its own after the UPDATE or existence check has
    committed: the savepoint opens a new transaction, which still reaches the org schema. The
    Linux install's first start failed here: seeding provisa-admin raised relation "sources"
    does not exist (psycopg 3.3.9)."""
    import sqlalchemy as sa

    db, schema = _db_without_url_search_path(control_plane)
    _probe(control_plane, schema)
    probe = sa.Table("pgbouncer_probe", sa.MetaData(), sa.Column("val", sa.Integer))

    async with db.acquire() as conn:
        _pgbouncer_reset(conn)
        await conn.upsert(probe, {"val": 13}, index_elements=["val"], update_columns=[])

    assert _probe_values(control_plane, schema) == [13]


@pytest.mark.parametrize("reflect", ["reflect_columns", "reflect_columns_many", "has_table"])
async def test_a_reflection_leaves_no_transaction_outside_the_org_schema(control_plane, reflect):
    """A catalog reflection (the Inspector) outside transaction() opens no transaction a later
    statement inherits on the role's default search_path. The Linux install's first start failed
    here: the meta seed reflected its views, then the first statement of its transaction() raised
    relation "registered_tables" does not exist (psycopg 3.3.9)."""
    db, schema = _db_without_url_search_path(control_plane)
    _probe(control_plane, schema)
    with control_plane.engine().begin() as raw:
        raw.exec_driver_sql(f'INSERT INTO "{schema}".pgbouncer_probe VALUES (14)')

    async with db.acquire() as conn:
        _pgbouncer_reset(conn)
        if reflect == "reflect_columns_many":
            await conn.reflect_columns_many(["pgbouncer_probe"], schema=schema)
        else:
            await getattr(conn, reflect)("pgbouncer_probe", schema=schema)
        async with conn.transaction():
            rows = await conn.fetch("SELECT val FROM pgbouncer_probe")

    assert [r[0] for r in rows] == [14]
