# Copyright (c) 2026 Kenneth Stott
# Canary: 4b8bc2a3-5f4f-4831-a6d4-73d3fcc84295
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Warm connection pool per registered RDBMS source (REQ-052).

Uses pluggable drivers from provisa.executor.drivers.registry.
Pools created at startup, destroyed on shutdown.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Protocol

from provisa.core import model_epochs
from provisa.core.connection_loop import CrossLoopLock
from provisa.core.secrets import note_entered
from provisa.core.source_type_descriptor import dialects
from provisa.core.sync_pool import SOURCE_POOL_MAX
from provisa.executor.drivers.base import DirectDriver, DirectResultStream, RegistryDriver
from provisa.executor.drivers.registry import create_driver
from provisa.executor.drivers.row_load import RowLoad
from provisa.executor.result import QueryResult
from provisa.security import redaction
from provisa.transpiler.bind_style import BindStyle, BoundStatement

if TYPE_CHECKING:
    import sqlglot.expressions as exp

    from provisa.compiler.sql_types import CompilationContext
    from provisa.transpiler.procedure_call import ProcedureCall
    from provisa.transpiler.transpile import Lowered

# Requirements: REQ-027, REQ-031, REQ-052, REQ-053, REQ-586, REQ-1914


class SourceVersions(Protocol):
    """The sources as the model a statement was compiled under was read with them
    (``org_runtime.SourcesRead``)."""

    def refuse_source(self, source: str, held_at: int | None = None) -> None:
        """Raise when ``source``'s connection has changed since, or is not made yet.
        ``held_at``: also when it has changed since that stamp, which what is handed out was made
        at."""

    def refuse_entry(self, source: str, version: int) -> None:
        """Raise as :meth:`refuse_source` does with ``version``, the version of ``source``'s
        connection a remote's registration (:class:`RemoteEntries`) was made from; and also when
        that is newer than the model."""


def _opened_with(driver: DirectDriver) -> tuple[str, int]:
    """What central redaction knows the credentials ``driver`` signs in with by (REQ-2087): the
    driver itself, so a pool that replaces a source's driver while the old one closes keeps the
    new one's claim."""
    return ("source driver", id(driver))


async def connected(
    source_id: str,
    source_type: str,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    min_size: int,
    max_size: int,
    use_pgbouncer: bool = False,
    pgbouncer_port: int = 6432,
    extra: dict[str, str] | None = None,
) -> DirectDriver:
    """A driver of ``source_type`` connected to ``source_id``'s database, for whoever holds it to
    close (:func:`close_connected`). The arguments are :meth:`SourcePool.add`'s."""
    driver = create_driver(source_type, use_pgbouncer=use_pgbouncer)
    driver.bind_source(source_id)  # REQ-2000
    driver.configure(extra or {})  # warehouse drivers read federation_hints; RDBMS drivers no-op
    connect_port = pgbouncer_port if use_pgbouncer else port
    from provisa.transpiler.router import CODE_SOURCES

    if driver.names_own_destination:
        host = ""  # REQ-2191: checked and pinned by the driver, at the URL it connects to
    # REQ-2100: a code source's driver dials nothing; its worker is started on first call.
    elif host and source_type not in CODE_SOURCES:
        # REQ-2006: checked at the connection itself, whatever the row said when saved --
        # the name may resolve elsewhere by now.
        from provisa.security.sandbox_egress import pin_host

        host = pin_host(host, connect_port, source_type)  # at the address checked
    # REQ-2087: what the pool signs in with stays matched by central redaction until the
    # pool closes, as does a token its driver obtains to connect.
    with redaction.held_for(_opened_with(driver)):
        note_entered({"username": user, "password": password, **(extra or {})}, stored=True)
        await driver.connect(host, connect_port, database, user, password, min_size, max_size)
    return driver


async def close_connected(driver: DirectDriver) -> None:
    """Close a driver :func:`connected` made."""
    try:
        await driver.close()
    finally:
        redaction.release(_opened_with(driver))


class SourcePool:  # REQ-052, REQ-053
    """Manages DirectDriver instances keyed by source_id.

    A statement reaches a driver only through :meth:`of` or :meth:`now` (REQ-1914): the pool
    itself says what it holds, and runs nothing. A driver is moved to a changed connection after
    every model read before the change is refused it (``OrgRuntime.raise_source_versions``), and
    one made before the change is refused to every model."""

    def __init__(self) -> None:
        self._drivers: dict[str, DirectDriver] = {}
        self._dialects: dict[str, str] = {}
        # REQ-1914: the ``model`` stamp each driver's source row was read after.
        self._made_at: dict[str, int] = {}
        # REQ-422: each source's native vector capability, detected when its driver connects.
        self._vector: dict[str, str | None] = {}
        # add() is a check-then-connect-then-set across an await; concurrent first-adds for one
        # source would each open a driver and leak all but the last. Serialise adds so "one driver
        # per source_id" holds (startup-only, so the coarse single lock costs nothing). Cross-loop:
        # an org runtime built on a connection thread's loop adds through this same pool
        # (REQ-1882, amended 2026-09-29).
        self._add_lock = CrossLoopLock()

    async def add(  # REQ-052, REQ-053
        self,
        source_id: str,
        source_type: str,
        host: str,
        port: int,
        database: str,
        user: str,
        password: str,
        min_size: int = 1,
        max_size: int = SOURCE_POOL_MAX,
        use_pgbouncer: bool = False,
        pgbouncer_port: int = 6432,
        extra: dict[str, str] | None = None,
        *,
        made_at: int,
    ) -> None:
        """Create a driver connection for a source.

        For PostgreSQL with use_pgbouncer=True, connects through PgBouncer
        on pgbouncer_port instead of direct PG port. ``extra`` carries source-specific connection
        hints (``Source.federation_hints``) the warehouse drivers need beyond host/port/user/pass —
        Databricks ``http_path``, Snowflake ``account``/``warehouse``, ClickHouse ``scheme`` (REQ-986/987/988).
        ``made_at``: a ``model`` stamp taken before what the driver is made from was read, or as it
        was stored (REQ-1914): no statement is handed it once the source has changed since.
        """
        if source_id in self._drivers:
            return
        async with self._add_lock:
            # Re-check under the lock: a peer may have added it while we awaited entry.
            if source_id in self._drivers:
                return
            driver = await connected(
                source_id,
                source_type,
                host,
                port,
                database,
                user,
                password,
                min_size,
                max_size,
                use_pgbouncer,
                pgbouncer_port,
                extra,
            )
            from provisa.vector.capability import detect_vector_capability

            if driver.dialect is not None:
                # REQ-2191: a dialect the source chose says nothing of what its database has, and
                # such a source is checked only when its admin asks (Detect), never on connect.
                dialect = driver.dialect
                self._vector[source_id] = None
            else:
                dialect = dialects().get(source_type, source_type)
                self._vector[source_id] = await detect_vector_capability(dialect, driver)
            self._made_at[source_id] = made_at  # before the driver: SourceHandles.get
            self._dialects[source_id] = dialect
            self._drivers[source_id] = driver
            model_epochs.moved()  # REQ-2404

    async def _close(self, driver: DirectDriver) -> None:
        await close_connected(driver)

    async def add_driver(
        self, source_id: str, driver: DirectDriver, dialect: str, *, made_at: int
    ) -> None:
        """Hold ``driver``, already connected, as ``source_id``'s — for a source whose driver is
        not the one its type names (REQ-1946: a source written through its own pgwire server).
        A driver already held for the source is kept, and ``driver`` is closed. ``made_at`` as
        :meth:`add` takes it."""
        async with self._add_lock:
            if source_id in self._drivers:
                await driver.close()
                return
            self._made_at[source_id] = made_at  # before the driver: SourceHandles.get
            self._dialects[source_id] = dialect
            self._drivers[source_id] = driver
            model_epochs.moved()  # REQ-2404

    def vector_capability(self, source_id: str) -> str | None:  # REQ-422
        """The source's native vector capability (``"pgvector"``, ``"snowflake"``), or None."""
        return self._vector.get(source_id)

    def dialect_for(self, source_id: str) -> str | None:  # REQ-550
        """Return the sqlglot dialect string for a source, or None if unknown."""
        return self._dialects.get(source_id)

    def bind_style(self, source_id: str) -> BindStyle:  # REQ-913
        """How the source's driver takes a statement's values: what its statement is written
        for at the one render (``transpile.Lowered.bound``)."""
        return self._drivers[source_id].bind_style

    def lowered(self, source_id: str, pg_sql: str | exp.Expr) -> Lowered:  # REQ-913
        """A statement authored in PostgreSQL SQL (its values ``$1`` ... ``$N``; a tree is this
        call's) lowered once for the source's dialect, to be written for its driver with each
        set of values (:meth:`Lowered.bound`), written for the product a statement sent straight
        to the source reaches (REQ-2236: a ClickHouse source is a server)."""
        from provisa.federation.typed_transpile import direct_engine_kind
        from provisa.transpiler.transpile import lowered_statement

        dialect = self._dialects[source_id]
        return lowered_statement(
            pg_sql, dialect, generated=False, engine_kind=direct_engine_kind(dialect)
        )

    def bound(
        self,
        source_id: str,
        pg_sql: str | exp.Expr,
        values: Sequence[object],  # object-ok: the statement's bound values
    ) -> BoundStatement:  # REQ-913
        """A statement authored in PostgreSQL SQL lowered to the source's dialect and written for
        its driver with ``values``."""
        return self.lowered(source_id, pg_sql).bound(self.bind_style(source_id), values)

    def has(self, source_id: str) -> bool:  # REQ-550
        return source_id in self._drivers

    def supports_stream(self, source_id: str) -> bool:  # REQ-1190
        """Whether this source's driver can open a bounded server-side cursor (streaming DIRECT read)."""
        return self._drivers[source_id].supports_streaming

    def stored(self, source_id: str, at: int) -> None:  # REQ-1914
        """What the source's driver was made from is stored, by the ``model`` stamp ``at``: for a
        source connected before it was saved."""
        if source_id in self._drivers:
            self._made_at[source_id] = at

    def behind(self, versions: Mapping[str, int]) -> set[str]:  # REQ-1914
        """The sources whose driver is of a connection older than ``versions`` has."""
        return {sid for sid in self._drivers if versions.get(sid, 0) > self._made_at[sid]}

    def of(self, versions: SourceVersions | None) -> SourceHandles:  # REQ-1914
        """The sources for statements compiled under the model ``versions`` are of: a plan's
        (``_Plan.sources_read``), or those of the model the work is governed by
        (``org_runtime.sources_of``). None for work under no model of a state that keeps no
        versions."""
        return SourceHandles(self, versions)

    def now(self, reason: str) -> SourceHandles:  # REQ-1914
        """The sources as they stand, for work of the system or of an admin on a source itself:
        compiled under no model, its statements answer no governed read. ``reason`` says which
        work, where it is written."""
        assert reason, "work that reads a source as it stands says what it is"
        return SourceHandles(self, None)

    async def remove(self, *source_ids: str) -> None:  # REQ-550
        """Remove the driver of each source, then close them: none is served once this begins,
        whether or not another of them closes."""
        drivers = [self._drivers.pop(sid, None) for sid in source_ids]
        model_epochs.moved()  # REQ-2404
        for sid in source_ids:
            self._vector.pop(sid, None)
        for driver in drivers:
            if driver is not None:
                await self._close(driver)

    async def close_all(self) -> None:
        """Close all drivers."""
        for driver in self._drivers.values():
            await self._close(driver)
        self._drivers.clear()
        model_epochs.moved()  # REQ-2404

    async def close(self, source_id: str) -> None:
        """Close and remove a single driver."""
        driver = self._drivers.pop(source_id, None)
        model_epochs.moved()  # REQ-2404
        if driver:
            await self._close(driver)

    @property
    def source_ids(self) -> list[str]:  # REQ-550
        return list(self._drivers.keys())


class SourceHandles:  # REQ-1914
    """The sources of a :class:`SourcePool` for statements of one version
    (:meth:`SourcePool.of`). Each statement takes its source's driver here, as it is sent: one
    sent again takes it again, and is refused a source that has moved since. The driver is taken
    and its version compared with nothing awaited in between."""

    __slots__ = ("_pool", "_versions")

    def __init__(self, pool: SourcePool, versions: SourceVersions | None) -> None:
        self._pool = pool
        self._versions = versions

    def get(self, source_id: str) -> DirectDriver:  # REQ-550
        """The source's driver, for one statement. KeyError when the pool holds none."""
        pool = self._pool
        # Its stamp first: were another thread to put one there meanwhile, the new driver would be
        # judged by the older stamp, never an old driver by the new one.
        made_at = pool._made_at[source_id]  # noqa: SLF001 - the pool's own other half
        driver = pool._drivers[source_id]  # noqa: SLF001
        if self._versions is not None:
            self._versions.refuse_source(source_id, made_at)
        if isinstance(driver, RegistryDriver):
            return driver.reading_as(self._versions)
        return driver

    async def execute(  # REQ-027, REQ-031
        self, source_id: str, statement: BoundStatement
    ) -> QueryResult:
        """Execute ``statement`` (written for the source's driver) against it."""
        from provisa.federation.file_locks import FileLocked, UnprotectedWrite

        driver = self.get(source_id)
        try:
            return await driver.execute(statement)
        except (FileLocked, UnprotectedWrite) as refused:
            raise refused.of(source_id) from None  # REQ-1997: the refusal names the source

    async def write_together[T](
        self,
        source_id: str,
        statements: Sequence[BoundStatement],
        then: Callable[[list[QueryResult]], T],
    ) -> T:  # REQ-039
        """Writes on a source's driver and ``then`` on their results, in one transaction where
        the driver opens one (:meth:`DirectDriver.write_together`)."""
        from provisa.federation.file_locks import FileLocked, UnprotectedWrite

        driver = self.get(source_id)
        try:
            return await driver.write_together(statements, then)
        except (FileLocked, UnprotectedWrite) as refused:
            raise refused.of(source_id) from None  # REQ-1997: the refusal names the source

    async def load(
        self,
        source_id: str,
        schema: str,
        table: str,
        columns: Sequence[str],
        rows: Sequence[Sequence[object]],  # object-ok: the rows' values
        *,
        served: CompilationContext | None = None,
    ) -> None:  # REQ-586
        """Write ``rows`` into a table of the source in bulk (:meth:`DirectDriver.load`): all of
        them, or none where the source can roll back. ``served``: what the role whose load it is
        is served, whose names a failure is told in (REQ-2152)."""
        from provisa.federation.file_locks import FileLocked, UnprotectedWrite

        load = RowLoad(
            schema,
            table,
            columns,
            rows,
            lower=lambda insert: self.lowered(source_id, insert),
            style=self.bind_style(source_id),
            served=served,
        )
        driver = self.get(source_id)
        try:
            await driver.load(load)
        except (FileLocked, UnprotectedWrite) as refused:
            raise refused.of(source_id) from None  # REQ-1997: the refusal names the source

    async def execute_reporting_generated(
        self, source_id: str, statement: BoundStatement
    ) -> QueryResult:  # REQ-2167
        """A write on a source's driver, its connection reporting the value it generated."""
        return await self.get(source_id).execute_reporting_generated(statement)

    async def call_procedure(self, source_id: str, call: ProcedureCall) -> QueryResult:  # REQ-205
        """Call a stored procedure of the source (:meth:`DirectDriver.call_procedure`)."""
        return await self.get(source_id).call_procedure(call)

    async def open_stream(  # REQ-1190
        self, source_id: str, statement: BoundStatement
    ) -> DirectResultStream:
        """Open a lazily-drained DIRECT read on a source's driver (a :class:`DirectResultStream`)."""
        return await self.get(source_id).open_stream(statement)

    async def execute_ddl(self, source_id: str, statement: BoundStatement) -> None:  # REQ-031
        """Run ``statement``, a DDL statement written for the source's driver (:meth:`bound`)."""
        await self.get(source_id).execute_ddl(statement)

    # What the pool says of a source, for code that is handed this alone.

    def has(self, source_id: str) -> bool:
        return self._pool.has(source_id)

    def dialect_for(self, source_id: str) -> str | None:
        return self._pool.dialect_for(source_id)

    def bind_style(self, source_id: str) -> BindStyle:
        return self._pool.bind_style(source_id)

    def supports_stream(self, source_id: str) -> bool:
        return self._pool.supports_stream(source_id)

    def lowered(self, source_id: str, pg_sql: str | exp.Expr) -> Lowered:
        return self._pool.lowered(source_id, pg_sql)

    def bound(
        self,
        source_id: str,
        pg_sql: str | exp.Expr,
        values: Sequence[object],  # object-ok: the statement's bound values
    ) -> BoundStatement:
        return self._pool.bound(source_id, pg_sql, values)


class RemoteEntries(Mapping[str, dict]):  # REQ-1914
    """The registrations of one kind of remote source (GraphQL, OpenAPI or gRPC) by source id: the
    address each is called at, the credential it is called with, and what it offers. Each is held
    with the version of its source's connection (``core.source_version``) it was made from.

    Read as a mapping, it says what each remote offers, for work that calls none. A statement or
    call that dials a remote takes its registration through :meth:`of` or :meth:`now`, as a pool's
    driver is taken (:meth:`SourcePool.of`): refused once the source has moved past the version it
    was made from, and when it was made from a connection newer than the statement's model."""

    __slots__ = ("_held",)

    def __init__(self) -> None:
        # (version, entry) as one value: a reader takes both in one read, so an entry is never
        # judged by another entry's version (REQ-1895).
        self._held: dict[str, tuple[int, dict]] = {}

    def __getitem__(self, source_id: str) -> dict:
        return self._held[source_id][1]

    def __iter__(self) -> Iterator[str]:
        return iter(self._held)

    def __len__(self) -> int:
        return len(self._held)

    def hold(self, source_id: str, entry: dict, *, version: int) -> None:
        """Hold ``entry`` as ``source_id``'s registration, made from its connection at
        ``version``, in place of any held before."""
        self._held[source_id] = (version, entry)
        model_epochs.moved()  # REQ-2404

    def drop(self, source_id: str) -> None:
        """Hold no registration of ``source_id`` from now."""
        self._held.pop(source_id, None)
        model_epochs.moved()  # REQ-2404

    def version(self, source_id: str) -> int:
        """The version of ``source_id``'s connection its registration was made from."""
        return self._held[source_id][0]

    def held(self, source_id: str) -> tuple[int, dict]:
        """``source_id``'s registration with the version it was made from, read as one value."""
        return self._held[source_id]

    def behind(self, versions: Mapping[str, int]) -> set[str]:
        """The sources whose registration is of a connection older than ``versions`` has."""
        return {sid for sid, (v, _) in list(self._held.items()) if versions.get(sid, 0) > v}

    def of(self, versions: SourceVersions | None) -> RemoteHandles:
        """The registrations for statements compiled under the model ``versions`` are of, as
        :meth:`SourcePool.of` hands out drivers."""
        return RemoteHandles(self, versions)

    def now(self, reason: str) -> RemoteHandles:
        """The registrations as they stand, for work of the system or of an admin on a source
        itself, as :meth:`SourcePool.now`. ``reason`` says which work, where it is written."""
        assert reason, "work that calls a remote as it stands says what it is"
        return RemoteHandles(self, None)


class RemoteHandles:  # REQ-1914
    """The registrations of a :class:`RemoteEntries` for statements of one version
    (:meth:`RemoteEntries.of`). Each call takes its source's registration here, as it is made."""

    __slots__ = ("_held", "_versions")

    def __init__(self, held: RemoteEntries, versions: SourceVersions | None) -> None:
        self._held = held
        self._versions = versions

    def get(self, source_id: str) -> dict:
        """The source's registration, for one call. KeyError when none is held."""
        version, entry = self._held.held(source_id)
        if self._versions is not None:
            self._versions.refuse_entry(source_id, version)
        return entry

    def __contains__(self, source_id: object) -> bool:  # object-ok: Mapping.__contains__ signature
        return source_id in self._held
