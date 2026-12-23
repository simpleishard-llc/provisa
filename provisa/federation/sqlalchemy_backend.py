# Copyright (c) 2026 Kenneth Stott
# Canary: 0cd5ec3d-5940-45c1-93cd-a25e66918997
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SqlAlchemyBackend — the self-only SQLAlchemy engine's terminal. Lifecycle lives in
NativeEngineBackend; this subclass supplies the SqlAlchemyFederationRuntime bound to the engine URL."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from provisa.federation.native_backend import NativeEngineBackend
from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime, driver_bind_style
from provisa.transpiler.bind_style import BindStyle

if TYPE_CHECKING:
    from provisa.federation.placed_rows import PlacedRows


class SqlAlchemyBackend(NativeEngineBackend):
    """A self-only warehouse: every source lands into the store defined by the SQLAlchemy URL, and
    governed SQL runs against it."""

    def _driver_errors(
        self,
    ) -> tuple[tuple[type[BaseException], ...], tuple[type[BaseException], ...]]:
        """REQ-778: SQLAlchemy wraps each driver's error in its own of the same PEP 249 name."""
        import sqlalchemy.exc as sa

        from provisa.federation.dbapi_errors import dbapi_errors

        return dbapi_errors(sa)

    @property
    def bind_style(self) -> BindStyle:  # pyright: ignore[reportIncompatibleVariableOverride]
        """REQ-913: the markers the driver of the engine's URL reads (``driver_bind_style``)."""
        return driver_bind_style(self._url())

    @staticmethod
    def _url() -> str:
        from provisa.federation.engine import configured_engine_url

        url = configured_engine_url()
        if not url:
            raise RuntimeError("sqlalchemy engine requires a URL ($PROVISA_ENGINE_URL)")
        return url

    def _new_runtime(self) -> Any:
        url = self._url()
        return SqlAlchemyFederationRuntime(url=url, catalog_qualified=self.engine.catalog_qualified)

    def session_rows(self, state: Any) -> Any:
        """REQ-2176: a session's tables are in this engine's own store, written there in place on
        its own connection."""
        from provisa.federation.session_rows import SqlAlchemySessionRows

        return SqlAlchemySessionRows(
            self._runtime_for(state)._sa.url.render_as_string(hide_password=False)
        )

    async def place_rows(
        self, state: Any, runtime: Any, placed: Sequence[PlacedRows], *, reason: str
    ) -> None:
        """One transaction of this engine's own store, its statements written as the engine's
        are. A store with no transaction over two statements is refused by name, as it is for a
        replica (``SA_NO_ATOMIC_REPLACE``)."""
        del reason
        from provisa.federation.placed_rows import commit_together
        from provisa.federation.replica_target import SA_NO_ATOMIC_REPLACE

        sa = self._runtime_for(state)._sa
        if sa.dialect.name in SA_NO_ATOMIC_REPLACE:
            raise NotImplementedError(
                f"a {sa.dialect.name!r} store has no way to replace a table's rows in one step"
            )
        written = [
            runtime.render(runtime.engine_physical(statement))
            for rows in placed
            for statement in rows.statements()
        ]
        await asyncio.to_thread(commit_together, sa, written)

    def replica_indexer(self, state: Any, *, address: Any) -> Any:
        """REQ-2015: a replica in this engine's own store is indexed by that store's DDL -- a
        PostgreSQL store as every PostgreSQL store is."""
        from provisa.federation.replica_target import PostgresIndexer, SqlAlchemyIndexer

        sa = self._runtime_for(state)._sa
        if sa.dialect.name == "postgresql":
            return PostgresIndexer(
                sa.url.render_as_string(hide_password=False),
                schema=address.schema,
                table=address.table,
            )
        return SqlAlchemyIndexer(sa, schema=address.schema, table=address.table)

    def replica_target(self, state: Any, *, address: Any, args: Any, engine: Any) -> Any:
        """A replica in this engine's own store, written on the store driver's own connection
        by its bulk call and replaced atomically by the dialect's method (REQ-1915)."""
        del engine
        from provisa.federation.replica_target import sqlalchemy_store_target

        return sqlalchemy_store_target(
            self._runtime_for(state)._sa,
            schema=address.schema,
            table=address.table,
            columns=args.columns,
            pk_columns=list(args.pk_columns or ()),
        )
