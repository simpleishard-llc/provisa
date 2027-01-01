# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1f0f0c-2b2b-4c0e-9a0e-0f3f5d2d8c61
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Rust driver of the DuckDB engine's kept reads (REQ-2404, DUCKDB'S OWN CALL MAY BE MADE IN RUST
TOO): the ``provisa_driver`` extension (rust/duckdb_driver.rs), loaded into the engine's open
database, whose connections and kept statements it runs with no GIL held.

DuckDB lends an extension the database only while it loads it, so the pool is opened by the LOAD.
Its size is told in a macro of the database, made before the LOAD and dropped after it: an
environment variable would be written while other threads read the environment.

A lent connection (:class:`Lease`) stands where a read's private cursor does in
``duckdb_runtime``: it is interrupted at the request's deadline and closed with its stream."""

from __future__ import annotations

import ctypes
import logging
import struct
import threading
from collections import OrderedDict
from collections.abc import Generator, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import sqlglot.expressions as exp

from provisa.codehost.duckdb_sql import engine_error
from provisa.core import engine_memory
from provisa.federation.duckdb_extensions import DRIVER_EXTENSION, load_extension, repository_file

log = logging.getLogger(__name__)

_POOL_MACRO = "provisa_driver_pool"

# provisa_driver_run's outcomes (rust/duckdb_driver.rs).
_DONE, _NOT_PREPARED, _FAILED = 0, 1, 2


class _Value(ctypes.Structure):
    _fields_ = [
        ("kind", ctypes.c_int),
        ("number", ctypes.c_int64),
        ("text", ctypes.c_char_p),
        ("length", ctypes.c_uint64),
    ]


class _Lent(ctypes.Structure):
    _fields_ = [("at", ctypes.c_int64), ("number", ctypes.c_uint64)]


class _ArrowArrayStream(ctypes.Structure):
    _fields_ = [("pointers", ctypes.c_void_p * 5)]


#: One LOAD at a time, with the taking of the pool it opened: the library is one in the process,
#: whatever number of engines load it.
_loading = threading.Lock()

#: Why the driver did not load, said once in the process.
_said: set[str] = set()


def _library(path: str) -> ctypes.CDLL:
    """The extension DuckDB has loaded from ``path``, its signature checked: opening it again gives
    the same library."""
    lib = ctypes.CDLL(path)
    pool, lent = ctypes.c_void_p, ctypes.POINTER(_Lent)
    lib.provisa_driver_take.restype = pool
    lib.provisa_driver_lend.argtypes = [pool, lent]
    lib.provisa_driver_lend.restype = ctypes.c_bool
    lib.provisa_driver_run.argtypes = [
        pool,
        ctypes.c_int64,
        ctypes.c_uint64,
        ctypes.c_char_p,
        ctypes.POINTER(_Value),
        ctypes.c_uint64,
        ctypes.POINTER(_ArrowArrayStream),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    lib.provisa_driver_run.restype = ctypes.c_int
    lib.provisa_driver_free.argtypes = [ctypes.c_void_p]
    lib.provisa_driver_free.restype = None
    for name in ("interrupt", "give_back"):
        ending = getattr(lib, f"provisa_driver_{name}")
        ending.argtypes = [pool, ctypes.c_int64, ctypes.c_uint64]
        ending.restype = None
    lib.provisa_driver_forget.argtypes = [pool]
    lib.provisa_driver_forget.restype = None
    lib.provisa_driver_close.argtypes = [pool]
    lib.provisa_driver_close.restype = ctypes.c_uint64
    return lib


def _bound(values: Sequence[object]) -> Any | None:  # object-ok: a statement's bound values
    """``values`` as the driver binds them, each of the type DuckDB's Python driver gives it; None
    where one is of a type only that driver binds."""
    held = (_Value * len(values))()
    for slot, value in zip(held, values):
        kind = type(value)
        if value is None:
            slot.kind = 0
        elif kind is bool:
            slot.kind, slot.number = 1, value
        elif isinstance(value, int) and kind is int and -(2**63) <= value < 2**63:
            # The narrower type first, as the Python driver chooses.
            slot.kind, slot.number = (2 if -(2**31) <= value < 2**31 else 3), value
        elif kind is float:
            slot.kind = 4
            slot.number = struct.unpack("<q", struct.pack("<d", value))[0]
        elif isinstance(value, str) and kind is str:
            text = value.encode()
            slot.kind, slot.text, slot.length = 5, text, len(text)
        else:
            return None
    return held


class Lease:
    """A connection of the driver's lent to one read, with a cursor's ``interrupt`` and ``close``.
    One dropped unclosed (a request ended as it was handed over, REQ-1905) is given back with it."""

    def __init__(self, driver: RustDriver) -> None:
        self._driver = driver
        self._lent = _Lent(0, 0)
        driver._lib.provisa_driver_lend(driver._pool, ctypes.byref(self._lent))

    @property
    def lent(self) -> bool:
        """Whether there was a connection to lend."""
        return self._lent.number != 0

    def run(self, sql: str, values: Any) -> Any | None:  # noqa: ANN401 -- pyarrow's reader
        """``sql``'s result as a ``pyarrow.RecordBatchReader``, each batch read as it is asked for.
        None where DuckDB does not prepare the statement, nothing having run. A statement that
        fails raises what DuckDB's Python driver raises for it."""
        import pyarrow as pa

        driver, stream = self._driver, _ArrowArrayStream()
        why = ctypes.c_void_p(None)
        outcome = driver._lib.provisa_driver_run(
            driver._pool, self._lent.at, self._lent.number, sql.encode(), values, len(values),
            ctypes.byref(stream), ctypes.byref(why),
        )  # fmt: skip
        if outcome == _DONE:
            return pa.RecordBatchReader._import_from_c(ctypes.addressof(stream))
        if why.value is None:
            raise RuntimeError("provisa_driver failed inside the driver itself")
        try:
            told = ctypes.string_at(why.value).decode()
        finally:
            driver._lib.provisa_driver_free(why)
        if outcome == _NOT_PREPARED:
            return None
        raise engine_error(OSError(told))

    def interrupt(self) -> None:
        """Ends the statement running, from any thread; nothing once the lease is closed."""
        self._driver._lib.provisa_driver_interrupt(
            self._driver._pool, self._lent.at, self._lent.number
        )

    def close(self) -> None:
        if self.lent:
            self._driver._lib.provisa_driver_give_back(
                self._driver._pool, self._lent.at, self._lent.number
            )

    __del__ = close


#: Statements a driver holds the last result of; past it the oldest is let go.
_ANSWERED = 1024

#: Rows past which a statement is the Python driver's: DuckDB's C API hands Arrow columns over 2,048
#: rows at a time and that driver's reader 65,536, so each row costs less there. Measured through the
#: engine's kept reads (2026-12-28, 4 columns, 1 to 16 threads): Rust answers 1.2 to 1.5 times the calls a
#: second at up to 2,000 rows, as many at 20,000, and 0.6 to 0.9 times at 300,000.
_LONG = 16_384


@dataclass
class Answered:
    """A statement's result as it was last answered: its Arrow schema, its columns' declared types
    as the Python driver tells them, and the rows its last run answered. Runs of one statement
    share it, so each counts its own rows and tells them as it ends."""

    schema: Any
    types: list[str]
    rows: int = 0

    def counted(self, batches: Iterator[Any]) -> Generator[Any]:
        """``batches`` of one run, whose rows are known when it ends."""
        rows = 0
        try:
            for batch in batches:
                rows += batch.num_rows
                yield batch
        finally:
            self.rows = rows


class RustDriver:
    """The driver of one engine's database."""

    def __init__(self, lib: Any, pool: int) -> None:
        self._lib = lib
        self._pool = pool
        self._held: OrderedDict[str, Answered] = OrderedDict()
        self._held_lock = threading.Lock()

    @classmethod
    def load(cls, cur: Any, connections: int) -> RustDriver | None:  # noqa: ANN401 -- a cursor
        """The driver loaded through ``cur`` into its database with a pool of ``connections``. None
        where the extension does not load: the Python driver makes the call, as REQ-2404 says
        ("until then the call is the Python driver's"), and the log says why, once."""
        macro = exp.to_table(_POOL_MACRO)
        told = exp.Create(
            this=exp.UserDefinedFunction(this=macro.copy(), wrapped=True),
            kind="MACRO",
            replace=True,
            expression=exp.Literal.number(connections),
        )
        with _loading:
            cur.execute(told.sql("duckdb"))
            try:
                load_extension(cur, DRIVER_EXTENSION)
                lib = _library(str(repository_file(cur, DRIVER_EXTENSION)))
                pool = lib.provisa_driver_take()
            except engine_memory.ExtensionNotStaged as refused:
                why = str(refused)
                if why not in _said:
                    _said.add(why)
                    log.warning("DuckDB's Python driver runs the engine's kept reads: %s", why)
                return None
            finally:
                cur.execute(exp.Drop(tables=[macro], kind="MACRO").sql("duckdb"))
        if pool is None:
            raise RuntimeError(
                "this LOAD of provisa_driver opened no pool: the database had it already"
            )
        return cls(lib, pool)

    def lease(self) -> Lease:
        return Lease(self)

    bound = staticmethod(_bound)

    def answered(self, sql: str) -> Answered | None:
        """The last result of ``sql``, where the next one is the Rust driver's to read: none is held
        of a statement the Python driver has not run yet, and a long one is that driver's again."""
        with self._held_lock:
            last = self._held.get(sql)
        return None if last is None or last.rows > _LONG else last

    def described(self, sql: str, schema: Any, types: list[str]) -> Answered:  # noqa: ANN401
        """Hold ``sql``'s result as the Python driver describes it. An enum's values are in its
        declared type and not in its Arrow type, so a schema alone does not show them changed: such
        a statement is never held."""
        last = Answered(schema, types)
        if any("ENUM" in kind for kind in types):
            return last
        with self._held_lock:
            before = self._held.get(sql)
            if before is not None:
                last.rows = before.rows  # a long one is still long until this run has ended
            self._held[sql] = last
            self._held.move_to_end(sql)
            while len(self._held) > _ANSWERED:
                self._held.popitem(last=False)
        return last

    def forget_statements(self) -> None:
        """Let go of the kept statements: DuckDB prepares one again itself where a table or a file
        it reads has changed, and not where a function or a setting has."""
        self._lib.provisa_driver_forget(self._pool)

    def close(self) -> int:
        """Close the connections, and answer how many are still lent: each closes as it is given
        back. The engine's database is open until then (REQ-1316)."""
        return self._lib.provisa_driver_close(self._pool)

    __del__ = close  # an engine dropped unclosed lets its database go, as its connection does


__all__ = ["Answered", "Lease", "RustDriver"]
