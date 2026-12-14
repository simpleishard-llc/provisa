# Copyright (c) 2026 Kenneth Stott
# Canary: 03e3c08f-e206-445c-833d-fadfb4d8b4cc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""BigQueryFederationRuntime — BigQuery as a first-class federation engine (Arrow-native).

A partial federator warehouse: object/lake sources on cloud storage ATTACH as zero-copy external
tables (SCAN); every other readable source LANDs into a per-source BigQuery dataset. Governed SQL runs
against BigQuery in the BigQuery dialect; reads are Arrow-native via the BigQuery Storage Read API
(``to_arrow`` / ``to_arrow_iterable``), so no Python rows are materialized for the Flight transport.

Physical naming: BigQuery is ``project.dataset.table`` (a fixed project + per-source dataset), so the
governed pipeline pins each source's catalog to the project (state.source_catalogs) and its dataset is
the schema — the runtime lands/attaches at exactly that name. Auth is Application Default Credentials
(``GOOGLE_APPLICATION_CREDENTIALS`` service-account key). The client is imported lazily so this module
loads where google-cloud-bigquery is absent.
"""

# Requirements: REQ-1658

from __future__ import annotations

import json
import contextlib
from typing import Any
from urllib.parse import parse_qs, urlparse

from provisa.core import request_deadline
from provisa.executor.result import QueryResult
from provisa.executor.result import ResultStream
from provisa.federation.bigquery_store import schema_field
from provisa.federation.runtime_support import run_async_materialized, stream_rows_from_arrow


def _job_cancel(job: Any):
    """Request-deadline cancel for a BigQuery job (REQ-1882); ``QueryJob.cancel`` returns a bool."""

    def _cancel() -> None:
        job.cancel()

    return _cancel


def _untyped(value: Any) -> bool:
    """Whether ``value`` does not say its own BigQuery type: a null, or a list of none (empty, or
    one whose first item, the one the client reads the type from, is a null)."""
    return value is None or (isinstance(value, (list, tuple)) and (not value or value[0] is None))


def _typed_parameter(name: str, value: Any, declared: Any) -> Any:
    """The query parameter of an untyped ``value``, with the type BigQuery gave ``name`` in the
    statement (``declared``, None when it gave none). One it gave no type, or the type of a list
    for a null or of a single value for a list, is refused by name."""
    from google.api_core.exceptions import BadRequest
    from google.cloud import bigquery

    said = "a null" if value is None else "a list that names no type"
    if value is None and isinstance(declared, bigquery.ScalarQueryParameter):
        return bigquery.ScalarQueryParameter(name, declared.type_, None)
    if value is not None and isinstance(declared, bigquery.ArrayQueryParameter):
        return bigquery.ArrayQueryParameter(name, declared.array_type, list(value))
    taken = "gives it no type" if declared is None else "takes another kind of value there"
    raise BadRequest(f"parameter {name} is {said}, and the statement {taken}")


class BigQueryFederationRuntime:  # REQ — BigQuery federation engine
    def __init__(self, *, url: str | None = None) -> None:
        # bigquery://<project>?location=US  — project/location fall back to the standard GCP env.
        import os

        u = urlparse(url or "")
        q = parse_qs(u.query)
        self._project = u.hostname or os.environ.get("GOOGLE_CLOUD_PROJECT")
        if not self._project:
            raise ValueError(
                "bigquery engine requires a project (bigquery://<project> or $GOOGLE_CLOUD_PROJECT)"
            )
        self._location = q.get("location", [os.environ.get("BIGQUERY_LOCATION", "US")])[0]
        self._engine: Any = None
        from google.cloud import bigquery

        # ADC via GOOGLE_APPLICATION_CREDENTIALS (service-account key) — no secret in the URL.
        self._client = bigquery.Client(project=self._project, location=self._location)

    @property
    def dialect(self) -> str:
        return "bigquery"

    @property
    def project(self) -> str:
        return self._project  # type: ignore[return-value]

    def _engine_for(self) -> Any:
        if self._engine is None:
            from provisa.federation.engine import build_bigquery_engine

            self._engine = build_bigquery_engine()
        return self._engine

    def _phys_parts(self, source: Any) -> tuple[str, str, str]:
        """(project, dataset, table) — the governed physical name of a table the engine reads in
        place. The compiler pins the catalog to the project (via state.source_catalogs) and the
        dataset is the source's schema, so an externally-linked table sits where the governed
        query reads it. A replica lives in the replicas dataset instead (REQ-1912)."""
        return self._project, source.schema_name, source.table_name  # type: ignore[return-value]

    # -- source exposure -------------------------------------------------------

    def attach_source(self, source: Any) -> None:
        """Object/lake sources on cloud storage attach as a ZERO-COPY external table (an ``ATTACH_R``
        SCAN); every other source is replicated, so attach is a no-op for it."""
        from provisa.federation.connector_base import LIVE_IN_PLACE

        entry = self._engine_for().resolve(source)
        if (
            entry.mechanism not in LIVE_IN_PLACE
        ):  # attach only what the engine reads in place (REQ-951)
            return None
        from provisa.federation.bigquery_connectors import external_table_ddl

        project, dataset, table = self._phys_parts(source)
        from provisa.federation.replica_guard import refuse_live_in_write_surface

        refuse_live_in_write_surface(dataset, table)  # REQ-1912
        self._ensure_dataset(dataset)
        self._client.query(external_table_ddl(project, dataset, table, entry.details)).result()
        return None

    def detach_source(self, source: Any) -> None:
        """Remove the live external table of ``source``'s table, when the engine read it in place.
        Called when the table's reads move to its replica (REQ-1912)."""
        from provisa.federation.connector_base import LIVE_IN_PLACE

        if self._engine_for().resolve(source).mechanism not in LIVE_IN_PLACE:
            return
        import sqlglot.expressions as exp

        project, dataset, table = self._phys_parts(source)
        name = exp.table_(table, db=dataset, catalog=project, quoted=True).sql("bigquery")
        # REQ-913: writer, SQLGlot has no DROP EXTERNAL TABLE node; the name is a quoted node.
        self._client.query("DROP EXTERNAL TABLE IF EXISTS " + name).result()

    # -- materialization store -------------------------------------------------

    def ensure_materialize_attached(self) -> str:
        return self._project  # type: ignore[return-value]

    def mv_store_schema(self, org_id: str) -> str:
        """MVs materialize into an org-scoped cache dataset in the project — a dedicated dataset
        (distinct from the per-source landing datasets), created on demand at refresh.

        REQ-1623: scoped to the environment being served, so one environment's refresh does not
        overwrite the rows another environment reads."""
        from provisa.core.environments import active_org_schema

        return active_org_schema(org_id, "_mv_cache")

    @property
    def connection(self):
        return self._client

    @property
    def connection_lock(self) -> contextlib.AbstractContextManager[Any]:
        """The lock the API-result cache terminal (``NativeEngineBackend.isolated_sync``) holds on
        ``connection`` for its block: none, since run() holds no lock on ``connection`` either."""
        return contextlib.nullcontext()

    def _ensure_dataset(self, dataset: str) -> None:
        from google.cloud import bigquery

        self._client.create_dataset(bigquery.Dataset(f"{self._project}.{dataset}"), exists_ok=True)

    async def landed_table_exists(self, *, schema: str, table: str) -> bool:
        """Whether the table ``schema.table`` of the project exists, from the region's own
        listing (``region-<location>.INFORMATION_SCHEMA.TABLES``): it answers for a dataset that
        does not exist yet as for a table, with no row, where a dataset's own listing would fail.
        Absent is False; a listing that cannot be read raises."""
        import asyncio

        import sqlglot.expressions as exp
        from google.cloud import bigquery

        # The region's listing as SQLGlot's BigQuery dialect reads it: the INFORMATION_SCHEMA
        # view is one quoted name under the region's dataset.
        listing = exp.Table(
            this=exp.to_identifier("INFORMATION_SCHEMA.TABLES", quoted=True),
            db=exp.to_identifier(f"region-{self._location.lower()}", quoted=True),
            catalog=exp.to_identifier(self._project, quoted=True),
        )
        named = exp.and_(
            exp.column("table_schema").eq(exp.Parameter(this=exp.Var(this="schema"))),
            exp.column("table_name").eq(exp.Parameter(this=exp.Var(this="table"))),
        )
        sql = exp.select(exp.Literal.number(1)).from_(listing).where(named).sql("bigquery")
        cfg = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("schema", "STRING", schema),
                bigquery.ScalarQueryParameter("table", "STRING", table),
            ]
        )

        def _run() -> bool:
            return any(True for _ in self._client.query(sql, job_config=cfg).result())

        return await asyncio.to_thread(_run)

    async def land_table(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        rows: list[dict],
        change_signal: str = "ttl",
        watermark_column: str | None = None,
        pk_columns: list[str] | None = None,
        match_floor: float = 0.0,
        shape: str | None = None,
    ) -> str:
        """Land ``rows`` into the table ``schema.table`` of the project (REQ-987, REQ-1730): a
        columnar BigQuery LOAD job (WRITE_TRUNCATE for replace, WRITE_APPEND for a poll+watermark
        delta) — never per-row INSERT. The table's shape is converged first.

        REPLACE/APPEND only: CDC is not a shape the LOAD job has, and is refused rather than
        mishandled."""
        import asyncio

        from provisa.core.change_signal import APPEND, CDC, select_landing_shape

        del match_floor
        landing_shape = shape or select_landing_shape(change_signal, watermark_column)
        if landing_shape == CDC:
            raise NotImplementedError(
                "BigQuery native landing has no CDC shape; use replace or append"
            )
        await self.reconcile_replica(
            schema=schema, table=table, columns=columns, pk_columns=pk_columns
        )
        await asyncio.to_thread(self._load, schema, table, columns, rows, landing_shape == APPEND)
        return f"{schema}.{table}"

    async def reconcile_replica(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str] | None = None,
    ) -> str:
        """Eager reconcile (boot / registration, REQ-1658): converge the table ``schema.table``
        of the project to ``columns`` + ``pk_columns`` (DDL only, no data), so the store is
        complete at startup and survives restart. For a replica, ``schema`` is the replicas
        dataset (REQ-1912). Returns the reconcile outcome."""
        import asyncio

        from provisa.federation.bigquery_store import reconcile_bigquery_native

        parts = (self.project, schema, table)
        return await asyncio.to_thread(
            reconcile_bigquery_native,
            self._client,
            parts=parts,
            columns=columns,
            pk_columns=pk_columns,
        )

    async def publish_replica_view(
        self, *, view_schema: str, view_table: str, schema: str, table: str, replace: bool
    ) -> None:
        """Publish the view ``view_schema.view_table`` over the replica ``schema.table``, both in
        the project: the object the Dataplex export names as the member's asset (REQ-2118).
        ``view_schema`` is the org's export dataset (REQ-1912); Provisa's own reads address the
        replica. ``replace``: the replica was recreated."""
        import asyncio

        from provisa.federation.bigquery_store import expose_view

        await asyncio.to_thread(
            expose_view,
            self._client,
            view=(self.project, view_schema, view_table),
            replica=(self.project, schema, table),
            replace=replace,
        )

    async def reconcile_landed_metadata(self, plan: Any) -> int:
        """Apply the replicated model's keys, descriptions and tags (REQ-1658): ``NOT ENFORCED``
        PRIMARY/FOREIGN KEY constraints, table and column descriptions, and ``provisa_governance_*``
        labels on each replica, at the address the plan carries for it."""
        import asyncio

        from provisa.federation.bigquery_store import reconcile_metadata_native
        from provisa.federation.landed_keys import plan_targets

        targets = plan_targets(plan)
        return await asyncio.to_thread(
            reconcile_metadata_native,
            self._client,
            targets=targets,
            edges=plan.edges,
            known_tags=plan.known_tags,
        )

    def _load(self, dataset: str, table: str, columns, rows: list[dict], append: bool) -> None:
        from google.cloud import bigquery

        schema = [schema_field(n, t) for n, t in columns]
        cfg = bigquery.LoadJobConfig(
            schema=schema,
            write_disposition=(
                bigquery.WriteDisposition.WRITE_APPEND
                if append
                else bigquery.WriteDisposition.WRITE_TRUNCATE
            ),
            source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
        )
        ref = f"{self._project}.{dataset}.{table}"
        if not rows:
            # The table already exists (reconcile_replica); a replace with no rows empties it.
            if not append:
                self._client.query(
                    f"TRUNCATE TABLE `{self._project}`.`{dataset}`.`{table}`"
                ).result()
            return
        colnames = [n for n, _ in columns]
        data = "\n".join(json.dumps({c: r.get(c) for c in colnames}, default=str) for r in rows)
        self._client.load_table_from_file(
            __import__("io").BytesIO(data.encode()), ref, job_config=cfg
        ).result()

    # -- execution -------------------------------------------------------------

    def run_sync(self, sql: str, params: dict[str, Any] | None = None) -> ResultStream:
        """Execute BigQuery-dialect SQL (transpiled by the backend seam) and STREAM it.

        Built on the lazy ``to_arrow_iterable`` terminal (``run_arrow_stream``) so the pgwire ENGINE
        route stays memory-bounded — no full ``QueryResult`` materialization (REQ-1217, Defect 3)."""
        schema, batches = self.run_arrow_stream(sql, params)
        return stream_rows_from_arrow(schema, batches)

    async def run(self, sql: str, params: dict[str, Any] | None = None) -> QueryResult:
        return await run_async_materialized(self.run_sync, sql, params)

    # -- Arrow transport -------------------------------------------------------

    def _query_job(self, sql: str, params: dict[str, Any] | None) -> Any:
        """The query job of ``sql``, ``params`` (``BIGQUERY``'s ``{"pN": value}``) sent beside it
        as named query parameters, each typed by its value as the client's DB-API types it. A
        value that does not say its type is sent with the statement's own for it
        (:meth:`_statement_types`); one of a kind the client has no type for is refused, the
        parameter named, as BigQuery refuses a statement."""
        if params is None:
            return self._client.query(sql)
        from google.api_core.exceptions import BadRequest
        from google.cloud import bigquery
        from google.cloud.bigquery.dbapi import ProgrammingError
        from google.cloud.bigquery.dbapi._helpers import to_query_parameters

        untyped = {name: value for name, value in params.items() if _untyped(value)}
        typed = {name: value for name, value in params.items() if name not in untyped}
        try:
            sent = to_query_parameters(typed, {})
        except ProgrammingError as exc:
            raise BadRequest(str(exc)) from exc
        if untyped:
            types = self._statement_types(sql, list(untyped))
            sent += [_typed_parameter(n, v, types.get(n)) for n, v in untyped.items()]
        config = bigquery.QueryJobConfig(query_parameters=sent)
        return self._client.query(sql, job_config=config)

    def _statement_types(self, sql: str, names: list[str]) -> dict[str, Any]:
        """The type BigQuery reads each parameter of ``names`` as where ``sql`` uses it, by name:
        a dry run, which reads no data and is not billed, reports the type of every parameter
        when it is sent none (sent some, BigQuery refuses the statement for the others)."""
        from google.api_core.exceptions import BadRequest
        from google.cloud import bigquery

        config = bigquery.QueryJobConfig(dry_run=True)
        try:
            job = self._client.query(sql, job_config=config)
        except BadRequest as exc:
            raise BadRequest(
                f"BigQuery read no type for parameter {', '.join(names)}, whose value names "
                f"none: {exc.message}"
            ) from exc
        return {p.name: p for p in job.undeclared_query_parameters}

    def run_arrow(self, sql: str, params: dict[str, Any] | None = None) -> Any:
        """Execute BigQuery-dialect SQL and return a ``pyarrow.Table`` — BigQuery delivers Arrow
        natively via the Storage Read API (``to_arrow``), so no Python rows are materialized."""
        job = self._query_job(sql, params)
        with request_deadline.cancel_on_deadline(_job_cancel(job)):
            return job.to_arrow()

    def run_arrow_stream(self, sql: str, params: dict[str, Any] | None = None) -> tuple[Any, Any]:
        """Execute BigQuery-dialect SQL and return ``(schema, batch_generator)`` for lazy record-batch
        streaming through the Flight server's GeneratorStream (REQ-1216, REQ-1217).

        Genuinely lazy: ``RowIterator.to_arrow_iterable`` pulls record batches from the Storage Read API
        on demand, so the full result never materializes — peak memory is bounded by one batch. A
        zero-row result yields an empty-schema stream (column names from the query schema, no rows)."""
        import pyarrow as pa

        job = self._query_job(sql, params)
        with request_deadline.cancel_on_deadline(_job_cancel(job)):
            it = job.result()
            batch_iter = iter(it.to_arrow_iterable())
            first = next(batch_iter, None)
        if first is None:  # zero-row result yields no batches
            names = [f.name for f in it.schema]
            return pa.table({name: [] for name in names}).schema, iter(())
        schema = first.schema

        def _batches():
            yield first
            while True:
                with request_deadline.cancel_on_deadline(_job_cancel(job)):
                    batch = next(batch_iter, None)
                if batch is None:
                    return
                yield batch

        return schema, _batches()

    def close(self) -> None:
        self._client.close()
