# Copyright (c) 2026 Kenneth Stott
# Canary: 625ca81d-bd7a-4c2d-bd62-4a5f71ebe9bb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""BigQuery direct source driver.

Makes BigQuery a first-class NAMED SOURCE reachable on ANY engine: Provisa reads it directly then
lands a replica. The connection is PER-SOURCE — the project and the service-account credentials come
from the source config (``database`` = project; ``federation_hints`` carries the SA key path or inline
JSON, and the location) — so two BigQuery sources from different projects/accounts coexist, no shared
env. Falls back to Application Default Credentials when the source carries no explicit key.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

from provisa.core import request_deadline
from provisa.core.sync_pool import SOURCE_POOL_MAX
from provisa.transpiler.bind_style import BIGQUERY, BoundStatement
from provisa.executor.drivers.arrow_result import arrow_table_rows, source_arrow_result
from provisa.executor.drivers.base import DirectDriver
from provisa.executor.drivers.row_load import RowLoad
from provisa.executor.result import QueryResult


def _untyped(value: Any) -> bool:
    """Whether ``value`` does not say its own BigQuery type: a null, or a list that holds no value
    (empty, or of nulls)."""
    return value is None or (
        isinstance(value, (list, tuple)) and all(element is None for element in value)
    )


def _null_list(name: str, array_type: Any) -> Any:
    """The query parameter of an array that is null, which the client has no form of: it sends an
    empty one."""
    from google.cloud import bigquery

    class NullList(bigquery.ArrayQueryParameter):
        def to_api_repr(self) -> dict:
            return {**super().to_api_repr(), "parameterValue": {}}

    return NullList(name, array_type, [])


def _typed_parameter(name: str, value: Any, declared: Any) -> Any:
    """The query parameter of an untyped ``value``, with the type BigQuery gave ``name`` in the
    statement (``declared``, None when it gave none). One it gave no type, or a list where the
    statement takes a single value, is refused by name."""
    from google.api_core.exceptions import BadRequest
    from google.cloud import bigquery

    if isinstance(declared, bigquery.ArrayQueryParameter):
        if value is None:
            return _null_list(name, declared.array_type)
        return bigquery.ArrayQueryParameter(name, declared.array_type, list(value))
    if value is None and isinstance(declared, bigquery.ScalarQueryParameter):
        return bigquery.ScalarQueryParameter(name, declared.type_, None)
    said = "a null" if value is None else "a list that names no type"
    taken = "gives it no type" if declared is None else "takes another kind of value there"
    raise BadRequest(f"parameter {name} is {said}, and the statement {taken}")


def _held_by(sql: str) -> set[str]:
    """The names of the query parameters ``sql`` holds: all but those of a comparison written as
    its answer (``bigquery_lists.without_values``)."""
    from sqlglot.dialects.bigquery import BigQuery
    from sqlglot.tokens import TokenType

    tokens = BigQuery().tokenize(sql)
    return {
        name.text
        for mark, name in zip(tokens, tokens[1:])
        if mark.token_type is TokenType.PARAMETER
    }


def _typed_by_value(params: dict[str, Any]) -> dict[str, Any]:
    """The query parameters, by name, of values that say their type, a list by the first of its elements
    that is not null (the client reads it from the first of all, and refuses a null there)."""
    from google.cloud import bigquery
    from google.cloud.bigquery.dbapi._helpers import to_query_parameters

    lists = {name: value for name, value in params.items() if isinstance(value, (list, tuple))}
    single = {name: value for name, value in params.items() if name not in lists}
    sent: dict[str, Any] = dict(zip(single, to_query_parameters(single, {}), strict=True))
    for name, value in lists.items():
        (said,) = to_query_parameters({name: [e for e in value if e is not None]}, {})
        assert isinstance(said, bigquery.ArrayQueryParameter)  # what the client makes of a list
        sent[name] = bigquery.ArrayQueryParameter(name, said.array_type, list(value))
    return sent


def _statement_types(client: Any, sql: str, names: list[str]) -> dict[str, Any]:
    """The type BigQuery reads each parameter of ``names`` as where ``sql`` uses it, by name:
    a dry run, which reads no data and is not billed, reports the type of every parameter
    when it is sent none (sent some, BigQuery refuses the statement for the others)."""
    from google.api_core.exceptions import BadRequest
    from google.cloud import bigquery

    config = bigquery.QueryJobConfig(dry_run=True)
    try:
        job = client.query(sql, job_config=config, **_within_budget())
    except BadRequest as exc:
        raise BadRequest(
            f"BigQuery read no type for parameter {', '.join(names)}, whose value names "
            f"none: {exc.message}"
        ) from exc
    return {p.name: p for p in job.undeclared_query_parameters}


def _within_budget() -> dict[str, Any]:
    """The client's own limits on sending a statement, held to what is left of the request's
    budget: by default it sends again for ten minutes while BigQuery is unavailable."""
    left = request_deadline.remaining()
    if left is None:
        return {}
    from google.cloud.bigquery.retry import DEFAULT_RETRY

    return {"retry": DEFAULT_RETRY.with_timeout(left), "timeout": left}


def running_job(client: Any, sql: str, params: dict[str, Any] | None) -> Any:
    """The query job of ``sql`` (:func:`query_job`) for the enclosed wait on its result, cancelled
    by the request's deadline (``job.cancel()``, REQ-1905)."""
    return request_deadline.submitted(
        lambda: query_job(client, sql, params), lambda job: job.cancel()
    )


def query_job(
    client: Any, sql: str, params: dict[str, Any] | None, *, session: str | None = None
) -> Any:
    """The query job of ``sql`` on ``client``, the source's or the engine's (REQ-913), ``params``
    (``BIGQUERY``'s ``{"pN": value}``) sent beside it as named query parameters, each typed by its
    value as the client's DB-API types it. A value that does not say its type is sent with the
    statement's own for it (:func:`_statement_types`); one of a kind the client has no type for is
    refused, the parameter named, as BigQuery refuses a statement. ``session`` is the BigQuery
    session to run it in, when it is one of a transaction's statements."""
    if params is None and session is None:
        return client.query(sql, **_within_budget())
    from google.api_core.exceptions import BadRequest
    from google.cloud import bigquery

    within = [] if session is None else [bigquery.ConnectionProperty("session_id", session)]
    if params is None:
        return client.query(
            sql,
            job_config=bigquery.QueryJobConfig(connection_properties=within),
            **_within_budget(),
        )
    from google.cloud.bigquery.dbapi import ProgrammingError

    untyped = {name: value for name, value in params.items() if _untyped(value)}
    typed = {name: value for name, value in params.items() if name not in untyped}
    try:
        sent = _typed_by_value(typed)
    except ProgrammingError as exc:
        raise BadRequest(str(exc)) from exc
    if untyped:
        held = _held_by(sql)
        untyped = {name: value for name, value in untyped.items() if name in held}
    if untyped:
        types = _statement_types(client, sql, list(untyped))
        sent |= {n: _typed_parameter(n, v, types.get(n)) for n, v in untyped.items()}
    ordered = [sent[name] for name in params if name in sent]
    config = bigquery.QueryJobConfig(query_parameters=ordered)
    if within:
        config.connection_properties = within
    return client.query(sql, job_config=config, **_within_budget())


def _named_values(statement: BoundStatement) -> dict[str, Any] | None:
    """The statement's values by name, None for a statement with none."""
    _text, *values = statement.args(BIGQUERY)
    if not values:
        return None
    (named,) = values
    assert isinstance(named, dict)  # BIGQUERY binds by name (BoundStatement.parameters)
    return named


class BigQueryDriver(DirectDriver):
    #: REQ-913: BigQuery's named query parameters, ``@pN``, sent typed beside the statement.
    bind_style = BIGQUERY

    def __init__(self) -> None:
        self._client: Any = None
        self._extra: dict[str, str] = {}

    def configure(self, extra: dict[str, str]) -> None:
        """Per-source auth: ``credentials_path`` (SA key file) or ``credentials_json`` (inline), and an
        optional ``location``. Absent → Application Default Credentials."""
        self._extra = dict(extra)

    async def connect(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        host: str,
        port: int,  # pyright: ignore[reportUnusedParameter]
        database: str,
        user: str,  # pyright: ignore[reportUnusedParameter]
        password: str,  # pyright: ignore[reportUnusedParameter]
        min_pool: int = 1,  # pyright: ignore[reportUnusedParameter]
        max_pool: int = SOURCE_POOL_MAX,  # pyright: ignore[reportUnusedParameter]
    ) -> None:
        project = database or host
        if not project:
            raise ValueError("bigquery source requires a project (source database)")

        def _open() -> Any:
            from google.cloud import bigquery

            credentials = None
            if self._extra.get("credentials_path"):
                from google.oauth2 import service_account

                credentials = service_account.Credentials.from_service_account_file(
                    self._extra["credentials_path"]
                )
            elif self._extra.get("credentials_json"):
                import json

                from google.oauth2 import service_account

                credentials = service_account.Credentials.from_service_account_info(
                    json.loads(self._extra["credentials_json"])
                )
            return bigquery.Client(
                project=project, credentials=credentials, location=self._extra.get("location", "US")
            )

        self._client = await asyncio.to_thread(_open)

    async def execute(self, statement: BoundStatement) -> QueryResult:
        params = _named_values(statement)

        def _run() -> QueryResult:
            # REQ-2194: the job's result through the client's Arrow interface (the Storage Read
            # API where the result spans more than its first page), never its rows.
            with running_job(self._client, statement.text, params) as job:
                return source_arrow_result(job.to_arrow())

        return await asyncio.to_thread(_run)

    async def load(self, load: RowLoad) -> None:  # REQ-586
        """The rows in INSERTs of many, in one transaction, which BigQuery keeps in a session of
        the load's own. Ending the session rolls back what was not committed. The job running when
        the request's deadline passes is cancelled; the session's end is not interrupted."""
        from provisa.core import request_deadline

        def _finish(job: Any) -> None:  # noqa: ANN401 -- a QueryJob
            with request_deadline.cancel_on_deadline(job.cancel):
                job.result()

        def _run() -> None:
            from google.cloud import bigquery

            shield = request_deadline.shielded()
            begun = self._client.query(
                "BEGIN TRANSACTION", job_config=bigquery.QueryJobConfig(create_session=True)
            )
            _finish(begun)
            session = begun.session_info.session_id
            try:
                for statement in load.statements(self.load_limits):
                    values = _named_values(statement)
                    _finish(query_job(self._client, statement.text, values, session=session))
                _finish(query_job(self._client, "COMMIT TRANSACTION", None, session=session))
            finally:
                with shield.lock:
                    shield.settle()
                    # Sent outside the request's budget (not query_job): the session ends
                    # after the deadline too.
                    self._client.query(
                        "CALL BQ.ABORT_SESSION()",
                        job_config=bigquery.QueryJobConfig(
                            connection_properties=[
                                bigquery.ConnectionProperty("session_id", session)
                            ]
                        ),
                    ).result()

        await asyncio.to_thread(_run)

    @property
    def supports_streaming(self) -> bool:  # REQ-1190
        return True

    async def open_stream(self, statement: BoundStatement) -> Any:  # REQ-1190, REQ-2194
        """The result a batch at a time, as the record batches the job's row iterator yields
        (``to_arrow_iterable``), one page at a time; ``job.cancel()`` stops a job still running."""
        params = _named_values(statement)
        from provisa.executor.drivers.cursor_stream import ArrowCursorStream

        client = self._client
        if client is None:
            raise RuntimeError("BigQueryDriver is not connected")
        return ArrowCursorStream(
            open_cursor=lambda: _JobCursor(client),
            execute=lambda cur: cur.execute(statement.text, params),
            cancel=lambda cur: cur.cancel(),
            to_rows=arrow_table_rows,
        )

    async def close(self) -> None:
        if self._client is not None:
            await asyncio.to_thread(self._client.close)
            self._client = None

    @property
    def is_connected(self) -> bool:
        return self._client is not None


class _JobCursor:
    """A BigQuery query job read as an Arrow cursor (REQ-1190, REQ-2194): ``description`` names
    the result's fields, ``schema`` is their Arrow schema, and ``fetch_batch`` takes the next
    record batch from the job's row iterator (``to_arrow_iterable``), which fetches one page at a
    time."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self._job: Any = None
        self._batches: Iterator[Any] | None = None
        self.description: list[tuple[str]] | None = None
        self.schema: Any = None

    def execute(self, sql: str, params: dict[str, Any] | None) -> None:
        from google.cloud.bigquery._pandas_helpers import bq_to_arrow_field

        with running_job(self._client, sql, params) as job:
            self._job = job
            result = job.result()
        if not result.schema:
            return
        # The client's own BigQuery-to-Arrow typing, the one its pages are built with: a field
        # it has no Arrow type for (an INTERVAL) is refused by name, not typed by its values.
        fields = [(field, bq_to_arrow_field(field)) for field in result.schema]
        untyped = [f"{field.name} {field.field_type}" for field, arrow in fields if arrow is None]
        if untyped:
            raise ValueError(f"BigQuery result columns with no Arrow type: {', '.join(untyped)}")
        import pyarrow as pa

        self.schema = pa.schema([arrow for _, arrow in fields])
        self.description = [(field.name,) for field in result.schema]
        self._batches = iter(result.to_arrow_iterable())

    def fetch_batch(self) -> Any:  # noqa: ANN401 — a pyarrow RecordBatch, or None once exhausted
        if self._batches is None:
            return None
        batch = next(self._batches, None)
        if batch is None:
            self._batches = None
        return batch

    def cancel(self) -> None:
        if self._job is not None:
            self._job.cancel()

    def close(self) -> None:
        self._batches = None
