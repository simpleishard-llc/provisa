# Copyright (c) 2026 Kenneth Stott
# Canary: 1b9aa493-129c-4569-a722-2a74743e28a4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ClickHouseBackend — the ClickHouse engine's in-process terminal. All lifecycle lives in
NativeEngineBackend; this subclass supplies the ClickHouseFederationRuntime."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.federation.clickhouse_runtime import (
    TYPED_PARAMETERS,
    ClickHouseFederationRuntime,
    attach_errors,
)
from provisa.federation.native_backend import NativeEngineBackend

if TYPE_CHECKING:
    from provisa.federation.placed_rows import PlacedRows


class ClickHouseBackend(NativeEngineBackend):
    """Every registered source mounts (via a ClickHouse integration/table engine) into ONE runtime;
    governed physical SQL runs against it. The runtime is a server (``clickhouse://``) or embedded
    chdb (``chdb://`` / default) per the configured engine URL."""

    bind_style = TYPED_PARAMETERS
    # One source whose attach fails leaves its own tables unread, never another's statement.
    _attach_errors = (*attach_errors(), *NativeEngineBackend._attach_errors)
    # REQ-913: the runtime is handed the statement, and writes chdb's zone into it from its tree.
    runtime_reads_tree = True

    @property
    def engine_kind(self) -> str:
        """The ClickHouse product this engine was selected as (REQ-2236, amended 2026-12-05):
        ``clickhouse`` (chDB) or ``clickhouse-server``. Both are built by one builder with one
        native store, so the store cannot tell them apart; the selection key can."""
        return self.engine.selected_key

    def _driver_errors(
        self,
    ) -> tuple[tuple[type[BaseException], ...], tuple[type[BaseException], ...]]:
        """REQ-778: the driver's own (``clickhouse_runtime.driver_errors``)."""
        from provisa.federation.clickhouse_runtime import driver_errors

        return driver_errors()

    def _new_runtime(self) -> Any:
        from provisa.federation.engine import configured_engine_url

        url = configured_engine_url()
        if url:
            return ClickHouseFederationRuntime.from_url(url)
        # No URL configured → embedded chdb (in-process, no server).
        return ClickHouseFederationRuntime.embedded()

    def lower_physical(self, pg: str | exp.Expr, *, generated: bool) -> exp.Expr:
        """The plain lowering; a table whose rows are replaced by a column's value is created
        partitioned by it (:meth:`place_rows`)."""
        from provisa.federation.placed_rows import partitioned_by

        return super().lower_physical(
            pg if isinstance(pg, str) else partitioned_by(pg), generated=generated
        )

    async def place_rows(
        self, state: Any, runtime: Any, placed: Sequence[PlacedRows], *, reason: str
    ) -> None:
        """ClickHouse has no transaction over two statements. The new rows are written into a
        table made as ``table`` is, whose partition of the key value then replaces ``table``'s in
        one statement (``REPLACE PARTITION``): one step a table. With no such rows the partition
        is dropped, as ClickHouse from 26.11 replaces none from a table that holds none."""
        from provisa.federation.clickhouse_store import (
            drop_partition_ddl,
            drop_table_ddl,
            replace_partition_ddl,
            system_rows,
            table_like_ddl,
        )
        from provisa.federation.replica_target import build_table_name

        del reason
        clickhouse = self._runtime_for(state)
        run, backend = clickhouse._land_guard.run, clickhouse._backend

        async def command(sql: str) -> None:
            await run(lambda: backend.command(sql))

        for rows in placed:
            database, name = rows.table.db, rows.table.name
            if rows.rows is None:
                await command(drop_partition_ddl((database, name), rows.value))
                continue
            # One aside table per key value: entities of one domain are refreshed side by side.
            aside = build_table_name(f"{name}|{rows.key}|{rows.value}")
            table, beside = (database, name), (database, aside)
            await command(drop_table_ddl(beside))
            await command(table_like_ddl(beside, table))
            node = exp.table_(aside, db=database, quoted=True)
            await command(runtime.render(runtime.engine_physical(rows.added_to(node))))
            ((written,),) = await run(
                lambda at=aside, db=database: system_rows(
                    backend, "tables", "total_rows", database=db, name=at
                )
            )
            await command(
                replace_partition_ddl(table, rows.value, beside)
                if written
                else drop_partition_ddl(table, rows.value)
            )
            await command(drop_table_ddl(beside))

    async def lays_out_placed_rows(self, state: Any, *, schema: str, table: str) -> bool:
        """Whether the table is partitioned: one made before its rows were replaced by partition
        is not, and ClickHouse changes no table's partitioning in place."""
        from provisa.federation.clickhouse_store import system_rows

        clickhouse = self._runtime_for(state)
        rows = await clickhouse._land_guard.run(
            lambda: system_rows(
                clickhouse._backend, "tables", "partition_key", database=schema, name=table
            )
        )
        return bool(rows) and bool(rows[0][0])

    def replica_target(self, state: Any, *, address: Any, args: Any, engine: Any) -> Any:
        """A replica in this engine's own ClickHouse store: Arrow batches into a build table,
        exchanged with the replica (REQ-1915)."""
        del engine
        from provisa.federation.replica_target import ClickHouseStoreTarget

        runtime = self._runtime_for(state)
        return ClickHouseStoreTarget(
            runtime._backend,
            runtime._land_guard.run,
            schema=address.schema,
            table=address.table,
            columns=args.columns,
            pk_columns=list(args.pk_columns or ()),
        )

    def replica_indexer(self, state: Any, *, address: Any) -> Any:
        """REQ-2015: none. A ClickHouse table's order is its sorting key, set when the replica
        lands (the declared key, ``create_ddl``); ClickHouse keeps no secondary B-tree index to
        build on a join column."""
        del state, address
        return None

    result_formats = frozenset({"parquet"})

    def ctas_redirect(
        self,
        state: Any,
        physical: exp.Expr,
        output_format: str,
        values: Sequence[object],  # object-ok: the statement's bound values
    ) -> dict:
        """REQ-1194: ClickHouse runs the statement and writes its result to the results bucket
        itself (``INSERT INTO FUNCTION s3(...) SELECT``). The statement's values are bound as
        ClickHouse's typed server-side parameters (:attr:`bind_style`), never as SQL text."""
        from provisa.executor import redirect
        from provisa.federation import result_sink

        result_sink.require_format(self.engine.name, output_format, self.result_formats)
        config = redirect.RedirectConfig.from_env()
        redirect.ensure_results_bucket_sync(config)
        target = result_sink.new_target(config)
        insert = self.bound_physical(physical, values, wrap=result_sink.clickhouse_insert)
        clickhouse = self._runtime_for(state).connection
        # A statement written with no values names no parameter of its own.
        named = insert.parameters if insert.values else {}
        if not isinstance(named, dict):
            raise TypeError(f"a ClickHouse statement's values are by name, not {type(named)}")
        clickhouse.command(insert.text, {**named, **result_sink.clickhouse_store(target, config)})
        counted, _names = clickhouse.query(*result_sink.clickhouse_count(target, config))
        return {"s3_prefix": target.s3_prefix, "row_count": int(counted[0][0])}
