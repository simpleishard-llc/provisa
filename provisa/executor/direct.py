# Copyright (c) 2026 Kenneth Stott
# Canary: 1a5f3e92-8c7d-4b1a-9e3f-2d4c5b6a7e8f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Execute transpiled SQL directly against source RDBMS via pluggable drivers.

Used when router decides single-source direct execution (REQ-027).
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from provisa.executor.pool import SourceHandles
from provisa.executor.result import QueryResult
from provisa.transpiler.bind_style import BoundStatement
from provisa.otel_compat import get_tracer as _get_tracer
from provisa.otel_compat import stage as _stage

if TYPE_CHECKING:
    from provisa.compiler.sql_types import CompilationContext

log = logging.getLogger(__name__)
_tracer = _get_tracer(__name__)

# Requirements: REQ-027, REQ-031, REQ-052, REQ-586


def _backoff_secs(attempt: int, cap: float = 30.0) -> float:
    return random.uniform(0, min(cap, 1.0 * (2**attempt)))


def _retry_budget() -> float:
    from provisa.core import settings_registry  # REQ-1913: an operator setting

    return settings_registry.value("limits.retry_budget_secs")


async def execute_direct(  # REQ-027, REQ-031
    pool: SourceHandles,
    source_id: str,
    statement: BoundStatement,
    span_attrs: dict[str, str] | None = None,
    *,
    reports_generated: bool = False,
) -> QueryResult:
    """Execute a statement directly against a source via its driver.

    Args:
        pool: the sources at the version the statement was compiled under (``SourcePool.of``); each
            attempt takes the source's driver there again (REQ-1914).
        source_id: Target source identifier.
        statement: the statement written for the source's driver (REQ-913: its dialect and bind
            style, at the one render).
        span_attrs: governed-plan OTel attributes, present when an acting principal issued the
            statement. The ops ``queries`` report reads spans named ``provisa.query.*``, so the
            DIRECT terminal names its span that way for exactly the statements the ENGINE terminal
            would — otherwise every single-source (pushed-down) user query is missing from the
            report while the identical federated query appears.
        reports_generated: the write is run so its connection reports the value it made the
            source generate (REQ-2167, ``DirectDriver.execute_reporting_generated``).

    Returns:
        QueryResult with rows and column names.
    """
    span_name = "provisa.query.direct" if span_attrs else "direct.execute"
    with _stage(_tracer, span_name, name="execute") as span:
        if span_attrs:
            for _k, _v in span_attrs.items():
                span.set_attribute(_k, _v)
        sql = statement.text
        span.set_attribute("db.source_id", source_id)
        span.set_attribute("db.system", pool.dialect_for(source_id))
        span.set_attribute("db.statement", sql[:1000])

        is_write = statement.writes  # REQ-913: read from the statement's tree
        retry_budget = 0.0 if is_write else _retry_budget()
        deadline = asyncio.get_event_loop().time() + retry_budget
        last_exc: Exception | None = None
        attempt = 0

        while True:
            if attempt > 0:
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    break
                delay = min(_backoff_secs(attempt), remaining)
                log.warning(
                    "[EXEC DIRECT] retry attempt=%d after %.1fs (%.1fs remaining) — %s",
                    attempt,
                    delay,
                    remaining,
                    last_exc,
                )
                await asyncio.sleep(delay)

            try:
                log.info("[EXEC DIRECT] source=%s | sql=%s", source_id, sql[:200])
                run = pool.execute_reporting_generated if reports_generated else pool.execute
                result = await run(source_id, statement)
                span.set_attribute("db.row_count", result.stats.row_count)
                log.info("[EXEC DIRECT] source=%s | rows=%d", source_id, result.stats.row_count)
                return result
            except ConnectionError as exc:
                remaining = deadline - asyncio.get_event_loop().time()
                if is_write or remaining <= 0:
                    span.set_attribute("error", True)
                    span.set_attribute("error.message", str(exc)[:500])
                    raise
                last_exc = exc
                attempt += 1

        span.set_attribute("error", True)
        span.set_attribute("error.message", str(last_exc)[:500])
        raise last_exc  # type: ignore[misc]


async def write_direct[T](  # REQ-039
    pool: SourceHandles,
    source_id: str,
    statements: Sequence[BoundStatement],
    then: Callable[[list[QueryResult]], T],
    span_attrs: dict[str, str] | None = None,
) -> T:
    """What ``then`` makes of the results of ``statements``, writes to one source, in one
    transaction where its driver opens one (:meth:`SourceHandles.write_together`). Under one span,
    named as :func:`execute_direct` names a statement's. Never tried again: a write is sent once."""
    span_name = "provisa.query.direct" if span_attrs else "direct.execute"
    with _stage(_tracer, span_name, name="execute") as span:
        for key, value in (span_attrs or {}).items():
            span.set_attribute(key, value)
        span.set_attribute("db.source_id", source_id)
        span.set_attribute("db.system", pool.dialect_for(source_id))
        span.set_attribute("db.statement", ";\n".join(s.text for s in statements)[:1000])
        log.info("[EXEC DIRECT] source=%s | writes=%d", source_id, len(statements))

        def ran(results: list[QueryResult]) -> T:
            span.set_attribute("db.row_count", sum(r.stats.row_count for r in results))
            return then(results)

        try:
            return await pool.write_together(source_id, statements, ran)
        except Exception as exc:
            span.set_attribute("error", True)
            span.set_attribute("error.message", str(exc)[:500])
            raise


async def load_direct(  # REQ-586
    pool: SourceHandles,
    source_id: str,
    schema: str,
    table: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[object]],  # object-ok: the rows' values
    *,
    served: CompilationContext | None = None,
) -> None:
    """Write ``rows`` into a source's table in bulk through its driver (:meth:`SourceHandles.load`,
    which says what ``served`` is). Never tried again: a write is sent once."""
    with _stage(_tracer, "direct.load", name="execute") as span:
        span.set_attribute("db.source_id", source_id)
        span.set_attribute("db.system", pool.dialect_for(source_id))
        span.set_attribute("db.row_count", len(rows))
        log.info(
            "[LOAD DIRECT] source=%s | table=%s.%s | rows=%d", source_id, schema, table, len(rows)
        )
        try:
            await pool.load(source_id, schema, table, columns, rows, served=served)
        except Exception as exc:
            span.set_attribute("error", True)
            span.set_attribute("error.message", str(exc)[:500])
            raise


async def open_direct_stream(  # REQ-1190
    pool: SourceHandles,
    source_id: str,
    statement: BoundStatement,
):
    """Open a bounded server-side cursor on a single reachable source — the DIRECT streaming terminal.

    A large single-source passthrough scan (``SELECT * FROM one_big_source``) drains in fetch batches
    instead of materializing the whole result in Provisa, so DIRECT is memory-bounded identically to
    ENGINE (REQ-1190, streaming-uniformity-gap Defect 1). Reads only — a write never streams. No retry
    loop: a connection error surfaces at open (before any row has been served), unlike ``execute_direct``
    which can safely replay a whole buffered read.
    """
    with _stage(_tracer, "direct.stream", name="execute") as span:
        sql = statement.text
        span.set_attribute("db.source_id", source_id)
        span.set_attribute("db.system", pool.dialect_for(source_id))
        span.set_attribute("db.statement", sql[:1000])
        log.info("[EXEC DIRECT STREAM] source=%s | sql=%s", source_id, sql[:200])
        return await pool.open_stream(source_id, statement)
