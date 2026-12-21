# Copyright (c) 2026 Kenneth Stott
# Canary: 84ffe4c9-0e87-468d-8faa-7ea28e695c28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Watermark-polling subscription provider for ingest backing tables (Phase AS, REQ-336)."""

from __future__ import annotations

import asyncio

# Requirements: REQ-335, REQ-336
import logging
from typing import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.engine import Engine

from provisa.ingest.ddl import commit_order
from provisa.subscriptions.base import ChangeEvent, NotificationProvider

log = logging.getLogger(__name__)

_BATCH_LIMIT = 100
#: The name a polled row's number is read under; a leading _ keeps it out of the event.
_MARK = "_ingest_mark"
_DEFAULT_POLL_INTERVAL = 5.0


class IngestPollingProvider(NotificationProvider):  # REQ-336
    """Polls an ingest backing table for the rows numbered past the last one given.

    Provisa owns the write path for ingest tables, and it numbers their rows in the order their
    posts commit (:func:`provisa.ingest.ddl.commit_order`): a row numbered at or below the last
    one given never commits later, so every committed event is given, and none twice, without
    database-level LISTEN/NOTIFY support.
    """

    def __init__(
        self,
        engine: Engine,
        poll_interval: float = _DEFAULT_POLL_INTERVAL,
    ) -> None:
        self._engine = engine
        self._poll_interval = poll_interval
        self._mark_column, _ = commit_order(engine.dialect.name)

    async def watch(  # REQ-565
        self, table: str, filter_expr: str | None = None
    ) -> AsyncGenerator[ChangeEvent, None]:
        mark = await self._last(table)

        while True:
            await asyncio.sleep(self._poll_interval)
            try:
                rows = await self._poll(table, mark)
            except Exception:
                # Surface poll errors instead of silently looping forever on a broken watcher.
                log.error("Ingest poll error on table=%s", table, exc_info=True)
                raise

            for row in rows:
                mark = row[_MARK]
                row_data = {k: v for k, v in row.items() if not k.startswith("_")}
                yield ChangeEvent(operation="INSERT", table=table, row=row_data)

    # Async only to keep the awaitable call-site contract; runs synchronously on the calling thread.
    async def _last(self, table: str) -> int:
        """The number of the table's last committed row: a subscription gives the rows after it."""
        from provisa.core.database import bounded_connection, deadline_execute

        stmt = text(f"SELECT max({self._mark_column}) FROM {table}")  # noqa: S608
        with bounded_connection(self._engine) as conn:
            last = deadline_execute(conn, stmt).scalar()
        # An empty table has no last row; its rows are numbered from 1.
        return 0 if last is None else int(last)

    # Async only to keep the awaitable call-site contract; runs synchronously on the calling thread.
    async def _poll(self, table: str, since: int) -> list[dict]:
        """The first _BATCH_LIMIT rows numbered past ``since``, in order, each with its number."""
        from provisa.core.database import bounded_connection, deadline_execute

        column = self._mark_column
        stmt = text(
            f"SELECT {column} AS {_MARK}, * FROM {table} "  # noqa: S608
            f"WHERE {column} > :since ORDER BY {column} LIMIT :lim"
        )
        with bounded_connection(self._engine) as conn:
            result = deadline_execute(conn, stmt, {"since": since, "lim": _BATCH_LIMIT})
            return [dict(r._mapping) for r in result]

    async def close(self) -> None:
        # Engine lifetime is managed by ingest/engine.py; do not dispose here.
        pass
