# Copyright (c) 2026 Kenneth Stott
# Canary: b5a41cd1-066c-4bc9-a9a4-d2b228228b8f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An engine writes a statement's result straight to the results object store (REQ-1194).

Each engine that can reach an object store has its own statement for "run this query and put
the result there"; the rows never pass through Provisa. This module holds what is the same for
all of them -- where a result goes, and the statement each engine runs -- so a backend's
``ctas_redirect`` is: write the statement, run it with the statement's bound values, return
where the result is and how many rows it holds.

Each sink statement is a tree wrapper (REQ-913) around the governed query's tree: the backend
passes it to ``EngineBackend.bound_physical`` as ``wrap``, and the statement is written once, at
execute time, with the query's values bound in the engine driver's style -- as Trino's CTAS
redirect is (``bind_style.trino_ctas``). What SQLGlot writes in each engine's own spelling is
written by SQLGlot; the two pieces it cannot write are writer nodes of this module
(:class:`DuckDBCopy`, :class:`ServerParameter`).

The address is the one the presigner reads (``executor.redirect.presign_ctas_result``):
``s3a://<bucket>/results/<org>/<id>``, the result's objects under that prefix (REQ-1992: each
org's results under a prefix of its own).
"""

# Requirements: REQ-1194

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar
from urllib.parse import urlparse

import sqlglot.expressions as exp
import sqlglot.generator
from sqlglot.dialects.clickhouse import ClickHouse
from sqlglot.dialects.dialect import Dialect
from sqlglot.dialects.duckdb import DuckDB

from provisa.compiler.sql_literals import sql_literal
from provisa.transpiler import bind_style
from provisa.transpiler.bind_style import Statement


class ResultFormatNotWritten(ValueError):
    """The engine does not write this format to an object store itself."""

    def __init__(self, engine: str, output_format: str, written: frozenset[str]) -> None:
        self.engine, self.output_format = engine, output_format
        super().__init__(
            f"engine {engine!r} does not write {output_format!r} results to an object store "
            f"(it writes: {', '.join(sorted(written))})"
        )


def results_prefix() -> str:
    """The bound org's prefix in the results bucket (REQ-1992)."""
    from provisa.core.org_scope import current_org_segment

    return f"results/{current_org_segment()}"


@dataclass(frozen=True)
class ResultTarget:
    """Where one statement's result is written: its own prefix in the results bucket."""

    bucket: str
    result_id: str

    @property
    def key_prefix(self) -> str:
        return f"{results_prefix()}/{self.result_id}"

    @property
    def s3_prefix(self) -> str:
        """The address the presigner reads (the ``s3a`` spelling every engine returns)."""
        return f"s3a://{self.bucket}/{self.key_prefix}"

    @property
    def object_url(self) -> str:
        """The one object a single-file writer puts the result in."""
        return f"s3://{self.bucket}/{self.key_prefix}/data.parquet"

    @property
    def directory_url(self) -> str:
        """The prefix a writer that names its own files writes under."""
        return f"s3://{self.bucket}/{self.key_prefix}/"


def new_target(config: Any) -> ResultTarget:
    """A fresh prefix in the deployment's results bucket (``RedirectConfig``)."""
    return ResultTarget(bucket=config.bucket, result_id=uuid.uuid4().hex[:16])


def require_format(engine: str, output_format: str, written: frozenset[str]) -> None:
    if output_format.lower() not in written:
        raise ResultFormatNotWritten(engine, output_format, written)


def _quoted(text: str) -> str:
    """``text`` as a single-quoted SQL string literal (standard strings: DuckDB, Snowflake)."""
    return sql_literal(text, "duckdb")


# -- DuckDB ------------------------------------------------------------------------------------------

DUCKDB_SECRET = "provisa_results"


def duckdb_secret(config: Any) -> str:
    """The S3 secret DuckDB's httpfs writes the results bucket with, scoped to its results
    prefix so it is never used for a source's own bucket. An endpoint that is not AWS's (MinIO,
    R2) is addressed path-style at the host given."""
    parts = [
        "TYPE S3",
        f"KEY_ID {_quoted(config.access_key)}",
        f"SECRET {_quoted(config.secret_key)}",
        f"REGION {_quoted(config.region)}",
        f"SCOPE {_quoted(f's3://{config.bucket}/results/')}",
    ]
    if config.endpoint_url:
        endpoint = urlparse(config.endpoint_url)
        parts += [
            f"ENDPOINT {_quoted(endpoint.netloc)}",
            "URL_STYLE 'path'",
            f"USE_SSL {'true' if endpoint.scheme == 'https' else 'false'}",
        ]
    # REQ-913: writer, SQLGlot reads CREATE SECRET only as a command; each value is _quoted.
    return f"CREATE OR REPLACE SECRET {DUCKDB_SECRET} ({', '.join(parts)})"


class DuckDBCopy(exp.Expression):
    """DuckDB's ``COPY (statement) TO '<file>' (<options>)``: ``this`` the statement
    (:class:`bind_style.Statement`), ``file`` the string it is written to, ``options`` the COPY
    options (``exp.CopyParameter``). SQLGlot writes DuckDB's options only as ``WITH (...)``."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "file": True, "options": True}


def _duckdb_copy_sql(self: Any, node: DuckDBCopy) -> str:  # noqa: ANN401 -- the generator
    options = self.expressions(node, key="options", flat=True)
    # REQ-913: writer -- DuckDB's COPY ... TO with its options in parentheses, which SQLGlot writes
    # only as WITH (...), written once at emission around its statement's own render.
    return f"COPY ({self.sql(node, 'this')}) TO {self.sql(node, 'file')} ({options})"


def _copy_options(*options: tuple[str, str | None]) -> tuple[exp.CopyParameter, ...]:
    """COPY options, each ``NAME`` or ``NAME value``."""
    return tuple(
        exp.CopyParameter(this=exp.var(name), expression=exp.var(value) if value else None)
        for name, value in options
    )


def duckdb_copy(select: exp.Expr, target: ResultTarget) -> DuckDBCopy:
    """``COPY (query) TO``, a tree wrapper around the governed query's tree: DuckDB runs the
    query and writes one Parquet object. The statement keeps the query's parameters, so it is
    executed with the query's bound values; its one result row is the number of rows written."""
    return DuckDBCopy(
        this=Statement(this=select),
        file=exp.Literal.string(target.object_url),
        options=list(_copy_options(("FORMAT", "PARQUET"))),
    )


#: The file formats DuckDB writes a result in on this host (REQ-1195), and the COPY options for
#: each: ``ndjson`` one JSON object a line, ``json`` one JSON array.
DUCKDB_FILE_FORMATS: dict[str, tuple[tuple[str, str | None], ...]] = {
    "parquet": (("FORMAT", "PARQUET"),),
    "csv": (("FORMAT", "CSV"), ("HEADER", None)),
    "ndjson": (("FORMAT", "JSON"),),
    "json": (("FORMAT", "JSON"), ("ARRAY", "true")),
}


def duckdb_copy_file(select: exp.Expr, path: str, output_format: str) -> DuckDBCopy:
    """``COPY (query) TO '<path>'``, a tree wrapper around the governed query's tree: DuckDB runs
    the query and writes the result to one file on this host, in the org's folder (REQ-1195). Its
    one result row is the number of rows written."""
    return DuckDBCopy(
        this=Statement(this=select),
        file=exp.Literal.string(path),
        options=list(_copy_options(*DUCKDB_FILE_FORMATS[output_format])),
    )


# -- ClickHouse --------------------------------------------------------------------------------------


class ServerParameter(exp.Expression):
    """A ClickHouse server-side query parameter named by its author, written ``{name:Type}``:
    ``this`` the name, ``kind`` the ClickHouse type. SQLGlot reads ``{name:Type}`` as a
    placeholder, which the one render binds by number; this one is bound by its name."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "kind": True}


def _server_parameter_sql(self: Any, node: ServerParameter) -> str:  # noqa: ANN401
    del self
    # REQ-913: writer -- a ClickHouse server-side parameter named by its author, which the one
    # render would bind by number as a placeholder, written once at emission by its name.
    return f"{{{node.name}:{node.text('kind')}}}"


#: The ``s3`` table function's address and keys, sent as server-side parameters: ClickHouse keeps
#: a statement's text in its query log, and the text holds none of them.
_CH_S3_PARAMETERS = ("provisa_results_url", "provisa_results_key", "provisa_results_secret")


def _ch_s3() -> exp.Anonymous:
    """``s3({provisa_results_url:String}, {provisa_results_key:String},
    {provisa_results_secret:String}, 'Parquet')``."""
    named: list[exp.Expr] = [
        ServerParameter(this=name, kind="String") for name in _CH_S3_PARAMETERS
    ]
    return exp.Anonymous(this="s3", expressions=[*named, exp.Literal.string("Parquet")])


#: The rows a written object holds, read back from its own footer through the same ``s3``.
_CH_S3_COUNT = (
    "SELECT count() FROM s3({provisa_results_url:String}, {provisa_results_key:String}, "
    "{provisa_results_secret:String}, 'Parquet')"
)


def clickhouse_store(target: ResultTarget, config: Any) -> dict[str, str]:
    """The server-side parameters :func:`clickhouse_insert` and :func:`clickhouse_count` address
    the written object and carry the keys with."""
    if config.endpoint_url:
        base = config.endpoint_url.rstrip("/")
    else:
        base = f"https://s3.{config.region}.amazonaws.com"
    return {
        "provisa_results_url": f"{base}/{target.bucket}/{target.key_prefix}/data.parquet",
        "provisa_results_key": config.access_key,
        "provisa_results_secret": config.secret_key,
    }


def clickhouse_insert(select: exp.Expr) -> exp.Insert:
    """``INSERT INTO FUNCTION s3(...)``, a tree wrapper around the governed query's tree:
    ClickHouse runs the query and writes one Parquet object. The object's address and the keys
    are the server-side parameters :func:`clickhouse_store` names, so the text holds none of
    them."""
    return exp.Insert(this=_ch_s3(), is_function=True, expression=Statement(this=select))


def clickhouse_count(target: ResultTarget, config: Any) -> tuple[str, dict[str, str]]:
    """The rows the written object holds, read back from its own footer."""
    return _CH_S3_COUNT, clickhouse_store(target, config)


# -- Snowflake ---------------------------------------------------------------------------------------


class ResultStoreNotGranted(ValueError):
    """The engine reaches the results store only through a grant the deployment has not named."""


def snowflake_copy(select: exp.Expr, target: ResultTarget, config: Any) -> exp.Copy:
    """``COPY INTO <location> FROM (query)``, a tree wrapper around the governed query's tree:
    Snowflake unloads the query's result as Parquet under the prefix, with the column names kept
    (``HEADER``). Its result row carries ``rows_unloaded``. Snowflake reaches the bucket through
    the storage integration the deployment names (``redirect.snowflake_storage_integration``), so
    no credential is in the statement, which Snowflake keeps in its query history. It writes to
    AWS S3; it cannot reach a private S3-compatible endpoint."""
    integration = config.snowflake_storage_integration
    if not integration:
        raise ResultStoreNotGranted(
            "Snowflake writes results to the object store only through a storage integration; "
            "none is named (redirect.snowflake_storage_integration)"
        )
    file_format = exp.CopyParameter(
        this=exp.var("FILE_FORMAT"), expressions=list(_snowflake_options(("TYPE", "PARQUET")))
    )
    return exp.Copy(
        this=exp.Literal.string(target.directory_url),
        kind=True,
        files=[exp.Subquery(this=Statement(this=select))],
        credentials=exp.Credentials(storage=exp.to_identifier(integration, quoted=True)),
        params=[file_format, exp.CopyParameter(this=exp.var("HEADER"), expression=exp.true())],
    )


def _snowflake_options(*options: tuple[str, str]) -> tuple[exp.CopyParameter, ...]:
    """Snowflake's ``NAME = value`` copy options."""
    return tuple(
        exp.CopyParameter(this=exp.var(name), expression=exp.var(value)) for name, value in options
    )


# -- Databricks --------------------------------------------------------------------------------------


def databricks_insert(select: exp.Expr, target: ResultTarget) -> exp.Insert:
    """``INSERT OVERWRITE DIRECTORY``, a tree wrapper around the governed query's tree:
    Databricks writes the query's result as Parquet files under the prefix. The workspace reaches
    the bucket by its own grant (an external location or an instance profile); no credential is
    passed in the statement."""
    return exp.Insert(
        this=exp.Directory(this=exp.Literal.string(target.directory_url)),
        overwrite=True,
        stored=exp.FileFormatProperty(this=exp.var("PARQUET")),
        expression=Statement(this=select),
    )


def databricks_count(target: ResultTarget) -> str:
    """The rows the written files hold, read back from the directory."""
    import sqlglot.expressions as exp

    # Databricks reads a directory of Parquet files as the table parquet.`<directory>`.
    files = exp.Table(
        this=exp.to_identifier(target.directory_url, quoted=True), db=exp.to_identifier("parquet")
    )
    return exp.select(exp.Count(this=exp.Star())).from_(files).sql("databricks")


# -- the writer nodes' registration ------------------------------------------------------------


def _register(dialect: type[Dialect], node: type[exp.Expr], writer: Callable[..., str]) -> None:
    """``node`` written by ``writer`` in ``dialect``. A generator's dispatch is built once per
    generator class (SQLGlot's ``_DISPATCH_CACHE``, the one render's ``_generator_class``), so
    each built before this module was imported is dropped and built again with the writer."""
    generator = dialect.generator_class
    generator.TRANSFORMS[node] = writer
    sqlglot.generator._DISPATCH_CACHE.pop(generator, None)  # pyright: ignore[reportPrivateUsage]
    bind_style._generator_class.cache_clear()  # pyright: ignore[reportPrivateUsage]


_register(DuckDB, DuckDBCopy, _duckdb_copy_sql)
_register(ClickHouse, ServerParameter, _server_parameter_sql)
