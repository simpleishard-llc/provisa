# Copyright (c) 2026 Kenneth Stott
# Canary: 32a4fb3c-3412-461e-8bb4-3b66246f18fa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DatabricksBackend — the Databricks engine's terminal (REQ-987). Lifecycle lives in
NativeEngineBackend; this subclass supplies the DatabricksFederationRuntime bound to the engine URL,
and its dialect is the Databricks SQL dialect (transpile target)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from provisa.federation.native_backend import NativeEngineBackend, runtime_args
from provisa.transpiler.bind_style import DATABRICKS

if TYPE_CHECKING:
    import sqlglot.expressions as exp

    from provisa.federation.placed_rows import PlacedRows


class DatabricksBackend(NativeEngineBackend):
    """A self-only MPP warehouse: sources land into Databricks and governed SQL runs against it, with
    Arrow-native read transport (execute_arrow/execute_stream via NativeEngineBackend → runtime)."""

    #: REQ-913: the connector's native parameters, as the direct driver's (``DatabricksDriver``):
    #: ``?`` by position, a list written as a literal. Databricks refuses the dialect's own
    #: ``${N}`` as a syntax error.
    bind_style = DATABRICKS

    def _driver_errors(
        self,
    ) -> tuple[tuple[type[BaseException], ...], tuple[type[BaseException], ...]]:
        """REQ-778: the driver's own (``databricks_runtime.driver_errors``)."""
        from provisa.federation.databricks_runtime import driver_errors

        return driver_errors()

    @property
    def dialect(self) -> str:
        return "databricks"

    def _new_runtime(self) -> Any:
        from provisa.federation.databricks_runtime import DatabricksFederationRuntime
        from provisa.federation.engine import configured_engine_url

        url = configured_engine_url()
        if not url:
            raise RuntimeError("databricks engine requires a URL ($PROVISA_ENGINE_URL)")
        return DatabricksFederationRuntime(url=url)

    @contextmanager
    def _cache_connection(self, rt: Any) -> Iterator[Any]:
        """One of the runtime's pooled connections: the connector's is not shared between
        threads."""
        with rt.borrowed() as conn:
            yield conn

    result_formats = frozenset({"parquet"})

    def ctas_redirect(
        self,
        state: Any,
        physical: exp.Expr,
        output_format: str,
        values: Sequence[object],  # object-ok: the statement's bound values
    ) -> dict:
        """REQ-1194: Databricks runs the statement and writes its result to the results bucket
        itself (``INSERT OVERWRITE DIRECTORY 's3://...'``); the rows written are counted from the
        files it wrote."""
        from provisa.executor import redirect
        from provisa.federation import result_sink

        result_sink.require_format(self.engine.name, output_format, self.result_formats)
        config = redirect.RedirectConfig.from_env()
        redirect.ensure_results_bucket_sync(config)
        target = result_sink.new_target(config)
        runtime = self._runtime_for(state)
        insert = self.bound_physical(
            physical, values, wrap=lambda t: result_sink.databricks_insert(t, target)
        )
        _ = runtime.run_sync(*runtime_args(insert)).rows
        counted = runtime.run_sync(result_sink.databricks_count(target), None).rows
        return {"s3_prefix": target.s3_prefix, "row_count": int(counted[0][0])}

    def replica_indexer(self, state: Any, *, address: Any) -> Any:
        """REQ-2015: none. This engine's replicas live in its own warehouse (``replica_target``):
        a Delta table in Unity Catalog is laid out by its own clustering, and has no secondary index to build."""
        del state, address
        return None

    async def place_rows(
        self, state: Any, runtime: Any, placed: Sequence[PlacedRows], *, reason: str
    ) -> None:
        """One ``MERGE`` a table: the warehouse commits a statement as one."""
        del state
        await self._merge_rows(runtime, placed, reason=reason)

    def replica_target(self, state: Any, *, address: Any, args: Any, engine: Any) -> Any:
        """A replica in this engine's own Unity Catalog: Parquet batches streamed to a volume of
        the replicas schema, then the replica overwritten from them in one commit (REQ-1915)."""
        del engine
        from provisa.federation.replica_target_warehouse import DatabricksStoreTarget

        runtime = self._runtime_for(state)
        return DatabricksStoreTarget(
            runtime._open,
            catalog=runtime.ensure_materialize_attached(),
            schema=address.schema,
            table=address.table,
            columns=args.columns,
            pk_columns=list(args.pk_columns or ()),
        )
