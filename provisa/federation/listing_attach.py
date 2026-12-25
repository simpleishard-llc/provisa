# Copyright (c) 2026 Kenneth Stott
# Canary: ae689813-9e58-43af-89c4-6d86311b4f43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The engine instance a source's tables are listed through (REQ-2320).

A table no engine of the org holds is listed through an instance of its own: opened, the source
attached, the table described, and closed. Opening one costs far more than describing a table (58 ms
against 3 ms, and five times that of processor time), so work that lists many tables of one source
does it inside :func:`one_attach` and opens one for all of them.

It lasts no longer than that work: an attached catalog may keep the columns it first saw, and a
source attached stays connected."""

# Requirements: REQ-2320

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractContextManager, asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime


class _Held:
    """The instance of one :func:`one_attach`, opened by the first table listed through it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # a listing whose waiter was cancelled ends before the close
        self._runtime: DuckDBFederationRuntime | None = None
        self._ended = False

    @contextmanager
    def lent(self) -> Iterator[DuckDBFederationRuntime]:
        import duckdb

        with self._lock:
            if self._ended:
                # Work that outlives the block it was started in opens its own.
                with _opened() as runtime:
                    yield runtime
                return
            if self._runtime is None:
                self._runtime = _open()
            try:
                yield self._runtime
            except (duckdb.FatalException, duckdb.InternalException):
                # DuckDB answers nothing more on an instance after one of these.
                broken, self._runtime = self._runtime, None
                broken.close()
                raise

    def end(self) -> None:
        with self._lock:
            self._ended = True
            held, self._runtime = self._runtime, None
            if held is not None:
                held.close()


_held: ContextVar[_Held | None] = ContextVar("listing_attach", default=None)


def _open() -> DuckDBFederationRuntime:
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    return DuckDBFederationRuntime()


@contextmanager
def _opened() -> Iterator[DuckDBFederationRuntime]:
    runtime = _open()
    try:
        yield runtime
    finally:
        runtime.close()


def listing_runtime() -> AbstractContextManager[DuckDBFederationRuntime]:
    """The instance to list a table through: the one of the :func:`one_attach` this runs in, else
    one opened for this table and closed after it."""
    held = _held.get()
    return _opened() if held is None else held.lent()


@asynccontextmanager
async def one_attach() -> AsyncIterator[None]:
    """List every table asked for in the block, one after another, through one instance."""
    held = _Held()
    token = _held.set(held)
    try:
        yield
    finally:
        _held.reset(token)
        await asyncio.to_thread(held.end)
