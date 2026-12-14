# Copyright (c) 2026 Kenneth Stott
# Canary: 6cdaa8ac-7a27-4112-99c7-43c9c5860305
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Snowflake direct source driver (REQ-988).

Makes Snowflake a first-class NAMED SOURCE reachable on ANY engine: Provisa reads it directly then
lands a replica. Same snowflake-connector-python connection the Snowflake federation engine uses.
``account``/``warehouse``/``role`` (which host/port/user/password can't carry) come from
``Source.federation_hints`` via ``configure``. The driver imports lazily, so this module loads even
where snowflake-connector-python is not installed (REQ-988).
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from typing import Any

from provisa.core import request_deadline
from provisa.transpiler.bind_style import PYFORMAT, BoundStatement
from provisa.executor.drivers.arrow_result import source_arrow_result
from provisa.executor.drivers.base import DirectDriver
from provisa.executor.drivers.row_load import BatchLimits, RowLoad
from provisa.executor.result import QueryResult


def connector_error() -> type[Exception]:  # REQ-2230
    """The base class of every error the connector raises for a statement it ran."""
    from snowflake.connector.errors import Error

    return Error


def execute_within_deadline(cur: Any, *statement: object) -> None:  # noqa: ANN401
    """``cur.execute`` of ``statement`` (its text, then its values) bounded by the request deadline (REQ-1882).

    The Snowflake query id (``sfqid``) is only assigned once ``execute`` returns, so a watchdog has
    no id to pass to ``SYSTEM$CANCEL_QUERY`` while the call is in flight. The connector's own
    ``timeout=`` arms its server-side cancel timer (``_TrackedQueryCancellationTimer`` →
    ``connection._cancel_query``, keyed by the request id) — that is the cancel used here."""
    left = request_deadline.remaining()
    if left is None:
        cur.execute(*statement)
        return
    if left <= 0:
        dl = request_deadline.current()
        assert dl is not None
        raise dl.expired_error()
    cur.execute(*statement, timeout=max(1, math.ceil(left)))


def _json_format_result(cur: Any) -> QueryResult:  # noqa: ANN401 — a Snowflake cursor
    """A result Snowflake sends in its JSON format, not Arrow (REQ-2194): a DDL's status row, a
    SHOW or DESCRIBE listing. The connector has no Arrow interface for it (``fetch_arrow_all``
    raises ``NotSupportedError``), so its rows are the result. The connector records the format on
    the cursor and exposes nothing public for it (``SnowflakeFederationRuntime`` reads the same)."""
    names = [d[0] for d in cur.description]
    return QueryResult(rows=[tuple(r) for r in cur.fetchall()], column_names=names)


class SnowflakeDriver(DirectDriver):  # REQ-988
    #: REQ-913: the connector's default paramstyle, pyformat: ``%(pN)s`` by name, formatted by
    #: the client, so a literal ``%`` is doubled.
    bind_style = PYFORMAT
    #: REQ-586: a statement is at most 1 MB of text.
    load_limits = BatchLimits(characters=400_000)

    def __init__(self) -> None:
        self._conn: Any = None
        self._open: Callable[[], Any] | None = None
        self._extra: dict[str, str] = {}

    def configure(self, extra: dict[str, str]) -> None:
        """``account`` is required; ``warehouse``/``role`` optional (from federation_hints)."""
        self._extra = dict(extra)

    async def connect(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        host: str,  # pyright: ignore[reportUnusedParameter]  # account comes via federation_hints
        port: int,  # pyright: ignore[reportUnusedParameter]
        database: str,
        user: str,
        password: str,
        min_pool: int = 1,  # pyright: ignore[reportUnusedParameter]
        max_pool: int = 5,  # pyright: ignore[reportUnusedParameter]
    ) -> None:
        account = self._extra.get("account") or host
        if not account:
            raise ValueError("snowflake source requires 'account' in federation_hints")
        import snowflake.connector as sf

        def _open() -> Any:
            return sf.connect(
                account=account,
                user=user,
                password=password,
                database=database or None,
                schema=self._extra.get("schema"),
                warehouse=self._extra.get("warehouse"),
                role=self._extra.get("role"),
                # REQ-2194: a NUMBER with a scale arrives in the Arrow table as decimal128, the
                # exact value its row gave as a Decimal, never as float64.
                arrow_number_to_decimal=True,
            )

        self._open = _open
        self._conn = await asyncio.to_thread(_open)

    async def execute(self, statement: BoundStatement) -> QueryResult:
        args = statement.args(self.bind_style)

        def _run() -> QueryResult:
            cur = self._conn.cursor()
            try:
                cur.execute(*args)
                if not cur.description:
                    return QueryResult(rows=[], column_names=[])
                if cur._query_result_format != "arrow":  # pyright: ignore[reportPrivateUsage]
                    return _json_format_result(cur)
                return source_arrow_result(cur.fetch_arrow_all(force_return_table=True))
            finally:
                cur.close()

        return await asyncio.to_thread(_run)

    async def load(self, load: RowLoad) -> None:  # REQ-586
        """The rows in INSERTs of many, in one transaction on a connection of the load's own: the
        driver's one connection is shared, and other requests' statements on it would join the
        transaction. Each INSERT is held to what is left of the request's deadline, which does not
        interrupt the rollback or the connection's close."""
        opener = self._open
        if opener is None:
            raise RuntimeError("SnowflakeDriver is not connected")

        def _run() -> None:
            shield = request_deadline.shielded()
            conn = opener()
            try:
                conn.autocommit(False)
                with conn.cursor() as cur:
                    for statement in load.statements(self.load_limits):
                        execute_within_deadline(cur, *statement.args(self.bind_style))
                conn.commit()
            except BaseException:
                with shield.lock:
                    shield.settle()
                    conn.rollback()
                raise
            finally:
                with shield.lock:
                    shield.settle()
                    conn.close()

        await asyncio.to_thread(_run)

    @property
    def supports_streaming(self) -> bool:  # REQ-1190
        return True

    async def open_stream(self, statement: BoundStatement) -> Any:  # REQ-1190
        """The result a batch at a time: the connector's cursor fetches result chunks as
        ``fetchmany`` asks; ``abort_query`` stops a statement still running."""
        from provisa.executor.drivers.cursor_stream import CursorStream

        conn = self._conn
        if conn is None:
            raise RuntimeError("SnowflakeDriver is not connected")
        return CursorStream(
            open_cursor=conn.cursor,
            execute=lambda cur: cur.execute(*statement.args(self.bind_style)),
            cancel=lambda cur: cur.abort_query(cur.sfqid) if cur.sfqid else None,
        )

    async def close(self) -> None:
        if self._conn is not None:
            await asyncio.to_thread(self._conn.close)
            self._conn = None

    @property
    def is_connected(self) -> bool:
        return self._conn is not None
