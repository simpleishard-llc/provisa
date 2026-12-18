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

from collections.abc import Sequence
from typing import TYPE_CHECKING

from provisa.core import model_epochs
from provisa.core.connection_loop import CrossLoopLock
from provisa.core.secrets import note_entered
from provisa.core.source_type_descriptor import dialects
from provisa.core.sync_pool import SOURCE_POOL_MAX
from provisa.executor.drivers.base import DirectDriver
from provisa.executor.drivers.registry import create_driver
from provisa.executor.drivers.row_load import RowLoad
from provisa.executor.result import QueryResult
from provisa.security import redaction
from provisa.transpiler.bind_style import BindStyle, BoundStatement

if TYPE_CHECKING:
    import sqlglot.expressions as exp

    from provisa.transpiler.transpile import Lowered

# Requirements: REQ-027, REQ-031, REQ-052, REQ-053, REQ-586


def _opened_with(driver: DirectDriver) -> tuple[str, int]:
    """What central redaction knows the credentials ``driver`` signs in with by (REQ-2087): the
    driver itself, so a pool that replaces a source's driver while the old one closes keeps the
    new one's claim."""
    return ("source driver", id(driver))


class SourcePool:  # REQ-052, REQ-053
    """Manages DirectDriver instances keyed by source_id."""

    def __init__(self) -> None:
        self._drivers: dict[str, DirectDriver] = {}
        self._dialects: dict[str, str] = {}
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
    ) -> None:
        """Create a driver connection for a source.

        For PostgreSQL with use_pgbouncer=True, connects through PgBouncer
        on pgbouncer_port instead of direct PG port. ``extra`` carries source-specific connection
        hints (``Source.federation_hints``) the warehouse drivers need beyond host/port/user/pass —
        Databricks ``http_path``, Snowflake ``account``/``warehouse``, ClickHouse ``scheme`` (REQ-986/987/988).
        """
        if source_id in self._drivers:
            return
        async with self._add_lock:
            # Re-check under the lock: a peer may have added it while we awaited entry.
            if source_id in self._drivers:
                return
            driver = create_driver(source_type, use_pgbouncer=use_pgbouncer)
            driver.bind_source(source_id)  # REQ-2000
            driver.configure(
                extra or {}
            )  # warehouse drivers read federation_hints; RDBMS drivers no-op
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
                await driver.connect(
                    host, connect_port, database, user, password, min_size, max_size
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
            self._drivers[source_id] = driver
            model_epochs.moved()  # REQ-2404
            self._dialects[source_id] = dialect

    async def _close(self, driver: DirectDriver) -> None:
        try:
            await driver.close()
        finally:
            redaction.release(_opened_with(driver))

    async def add_driver(self, source_id: str, driver: DirectDriver, dialect: str) -> None:
        """Hold ``driver``, already connected, as ``source_id``'s — for a source whose driver is
        not the one its type names (REQ-1946: a source written through its own pgwire server).
        A driver already held for the source is kept, and ``driver`` is closed."""
        async with self._add_lock:
            if source_id in self._drivers:
                await driver.close()
                return
            self._drivers[source_id] = driver
            model_epochs.moved()  # REQ-2404
            self._dialects[source_id] = dialect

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

    def get(self, source_id: str) -> DirectDriver:  # REQ-550
        """Get driver for a source. Raises KeyError if not registered."""
        return self._drivers[source_id]

    def has(self, source_id: str) -> bool:  # REQ-550
        return source_id in self._drivers

    async def execute(  # REQ-027, REQ-031
        self, source_id: str, statement: BoundStatement
    ) -> QueryResult:
        """Execute ``statement`` (written for the source's driver) against it."""
        from provisa.federation.file_locks import FileLocked, UnprotectedWrite

        driver = self._drivers[source_id]
        try:
            return await driver.execute(statement)
        except (FileLocked, UnprotectedWrite) as refused:
            raise refused.of(source_id) from None  # REQ-1997: the refusal names the source

    async def load(
        self,
        source_id: str,
        schema: str,
        table: str,
        columns: Sequence[str],
        rows: Sequence[Sequence[object]],  # object-ok: the rows' values
    ) -> None:  # REQ-586
        """Write ``rows`` into a table of the source in bulk (:meth:`DirectDriver.load`): all of
        them, or none where the source can roll back."""
        from provisa.federation.file_locks import FileLocked, UnprotectedWrite

        load = RowLoad(
            schema,
            table,
            columns,
            rows,
            lower=lambda insert: self.lowered(source_id, insert),
            style=self.bind_style(source_id),
        )
        try:
            await self._drivers[source_id].load(load)
        except (FileLocked, UnprotectedWrite) as refused:
            raise refused.of(source_id) from None  # REQ-1997: the refusal names the source

    async def execute_reporting_generated(
        self, source_id: str, statement: BoundStatement
    ) -> QueryResult:  # REQ-2167
        """A write on a source's driver, its connection reporting the value it generated."""
        return await self._drivers[source_id].execute_reporting_generated(statement)

    def supports_stream(self, source_id: str) -> bool:  # REQ-1190
        """Whether this source's driver can open a bounded server-side cursor (streaming DIRECT read)."""
        return self._drivers[source_id].supports_streaming

    async def open_stream(self, source_id: str, statement: BoundStatement):  # REQ-1190
        """Open a lazily-drained DIRECT read on a source's driver (a :class:`DirectResultStream`)."""
        return await self._drivers[source_id].open_stream(statement)

    async def execute_ddl(self, source_id: str, statement: BoundStatement) -> None:  # REQ-031
        """Run ``statement``, a DDL statement written for the source's driver (:meth:`bound`)."""
        await self._drivers[source_id].execute_ddl(statement)

    async def remove(self, source_id: str) -> None:  # REQ-550
        """Close and remove a driver for a source."""
        driver = self._drivers.pop(source_id, None)
        model_epochs.moved()  # REQ-2404
        self._vector.pop(source_id, None)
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
