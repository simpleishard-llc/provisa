# Copyright (c) 2026 Kenneth Stott
# Canary: 9fa82432-ea47-4f24-90c8-a4cd84b6386e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""CTAS-based redirect: Trino writes results directly to S3 (REQ-045).

For formats Trino natively supports (Parquet, ORC), the query is wrapped in
CREATE TABLE AS SELECT so Trino workers write directly to MinIO/S3, avoiding
any serialization in Provisa.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Sequence

import trino
from sqlglot import exp

from provisa.executor.statement_cancel import trino_cancellable

# Requirements: REQ-029, REQ-044, REQ-138, REQ-141

log = logging.getLogger(__name__)

# Object-store / format helpers live in the neutral redirect module; re-export for impl callers.
from provisa.executor.redirect import (  # noqa: E402,F401  # re-export for impl back-compat
    ENGINE_NATIVE_FORMATS,
    is_engine_native_format,
    presign_ctas_result,
    schedule_s3_cleanup,
)

RESULTS_CATALOG = "results"
RESULTS_SCHEMA = "provisa_results"
RESULTS_BUCKET = "provisa-results"


def _result_table(table_name: str) -> exp.Table:
    """A result table's name in the results schema, each part an identifier node."""
    return exp.Table(
        this=exp.to_identifier(table_name, quoted=True),
        db=exp.to_identifier(RESULTS_SCHEMA),
        catalog=exp.to_identifier(RESULTS_CATALOG),
    )


def _iceberg_format(fmt: str) -> str:
    """Map output format name to Iceberg storage format."""
    return fmt.upper()  # PARQUET, ORC


_results_schema_ensured = False
_results_schema_lock = threading.Lock()


def ensure_results_schema(conn: trino.dbapi.Connection) -> None:
    """Create the results schema if it doesn't exist — once per process, by the first CTAS
    redirect (REQ-171), after the bucket its location names has been ensured.

    ``IF NOT EXISTS`` already makes an existing schema a success, so any error here is a real one
    (the catalog is missing, the location is unusable) and is raised to the redirect that needed
    the schema. It used to be logged at DEBUG at boot and the first CTAS failed later instead.
    """
    global _results_schema_ensured
    if _results_schema_ensured:
        return
    sql = exp.Create(
        this=exp.Table(
            db=exp.to_identifier(RESULTS_SCHEMA), catalog=exp.to_identifier(RESULTS_CATALOG)
        ),
        kind="SCHEMA",
        exists=True,
        properties=exp.Properties(
            expressions=[exp.LocationProperty(this=exp.Literal.string(f"s3a://{RESULTS_BUCKET}/"))]
        ),
    ).sql(dialect="trino")
    with _results_schema_lock:
        if _results_schema_ensured:
            return
        cur = conn.cursor()
        cur.execute(sql)
        cur.fetchall()  # the statement's outcome arrives with its result, not with execute()
        log.info("Ensured results schema %s.%s exists", RESULTS_CATALOG, RESULTS_SCHEMA)
        _results_schema_ensured = True


def execute_ctas_redirect(  # REQ-029, REQ-044, REQ-138, REQ-913
    conn: trino.dbapi.Connection,
    select: exp.Expr,
    output_format: str = "parquet",
    values: Sequence[object] = (),  # object-ok: the statement's bound values
) -> dict:
    """Execute a query via CTAS, writing results directly to S3.

    Uses the Iceberg connector to write Parquet/ORC files to MinIO/S3.

    Args:
        conn: Trino connection.
        select: The query's physical Trino tree (``EngineRuntime.physical_tree``), not changed.
        output_format: Target format (parquet, orc).
        values: The statement's bound values, ``$1`` first. The CTAS is written around the tree
            (``bind_style.trino_ctas``) at the one render, its parameters ``?`` in the order the
            Trino client binds them, a repeated one repeating its value.

    Returns:
        {"table_name": "...", "s3_prefix": "...", "row_count": N}
    """
    from provisa.transpiler.bind_style import QMARK, trino_ctas
    from provisa.transpiler.transpile import Lowered

    result_id = uuid.uuid4().hex[:16]
    table_name = f"r_{result_id}"
    from provisa.federation.result_sink import results_prefix

    s3_prefix = f"s3a://{RESULTS_BUCKET}/{results_prefix()}/{result_id}"
    iceberg_fmt = _iceberg_format(output_format)
    table = _result_table(table_name)
    statement = Lowered(select, "trino").bound(
        QMARK, values, wrap=lambda tree: trino_ctas(tree, table, iceberg_fmt, s3_prefix)
    )

    log.info("[CTAS REDIRECT] table=%s format=%s", table_name, iceberg_fmt)
    log.debug("[CTAS REDIRECT] sql=%s", statement.text[:300])

    cur = conn.cursor()
    with trino_cancellable(cur):  # REQ-1905: a request that ends early stops its write
        cur.execute(*statement.args(QMARK))
        # CTAS returns the row count
        rows = cur.fetchall()
    row_count = rows[0][0] if rows and rows[0] else 0

    log.info("[CTAS REDIRECT] wrote %d rows to %s", row_count, s3_prefix)

    return {
        "table_name": table_name,
        "s3_prefix": s3_prefix,
        "row_count": row_count,
    }


def cleanup_result_table(conn: trino.dbapi.Connection, table_name: str) -> None:  # REQ-141
    """Drop a result table (metadata only — external table data stays on S3)."""
    sql = exp.Drop(tables=[_result_table(table_name)], kind="TABLE", exists=True).sql(
        dialect="trino"
    )
    cur = conn.cursor()
    cur.execute(sql)
    log.info("[CTAS CLEANUP] dropped table %s", table_name)
