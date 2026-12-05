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

from typing import Any

from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.federation.native_backend import NativeEngineBackend


class ClickHouseBackend(NativeEngineBackend):
    """Every registered source mounts (via a ClickHouse integration/table engine) into ONE runtime;
    governed physical SQL runs against it. The runtime is a server (``clickhouse://``) or embedded
    chdb (``chdb://`` / default) per the configured engine URL."""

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
        self, state: Any, physical_sql: str, output_format: str, params: list | None
    ) -> dict:
        """REQ-1194: ClickHouse runs the statement and writes its result to the results bucket
        itself (``INSERT INTO FUNCTION s3(...) SELECT``). The statement's values are bound as
        ClickHouse's typed server-side parameters (``bind_parameters``), never as SQL text."""
        from provisa.executor import redirect
        from provisa.federation import result_sink
        from provisa.federation.clickhouse_runtime import bind_parameters

        result_sink.require_format(self.engine.name, output_format, self.result_formats)
        config = redirect.RedirectConfig.from_env()
        redirect.ensure_results_bucket_sync(config)
        target = result_sink.new_target(config)
        select_sql, named = bind_parameters(physical_sql, params)
        clickhouse = self._runtime_for(state).connection
        insert_sql, store = result_sink.clickhouse_insert(select_sql, target, config)
        clickhouse.command(insert_sql, {**named, **store})
        counted, _names = clickhouse.query(*result_sink.clickhouse_count(target, config))
        return {"s3_prefix": target.s3_prefix, "row_count": int(counted[0][0])}

    # -- engine-specific Arrow transports (REQ-986) ----------------------------
    # ClickHouse honors its declared ARROW / ARROW_STREAM capabilities: the runtime returns native
    # Arrow (query_arrow over HTTP, chdb ArrowStream) with no row materialization, mirroring
    # TrinoBackend.execute_arrow / execute_stream. The SQL is already ClickHouse-dialect (transpiled
    # by the backend seam, like execute_sync). The native-TCP backend has no Arrow format and raises.

    def execute_arrow(self, state: Any, sql: str, params: list | None = None) -> Any:
        return self._runtime_for(state).run_arrow(sql, params)

    def execute_stream(self, state: Any, sql: str, params: list | None = None) -> Any:
        return self._runtime_for(state).run_arrow_stream(sql, params)
