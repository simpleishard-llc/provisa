# Copyright (c) 2026 Kenneth Stott
# Canary: 1f0a6f0e-6c0b-4a57-9d3b-7c5f0f9a2b41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a repeated read on the DuckDB engine costs, step by step, and what the same read costs on
the PostgreSQL engine and on a direct PostgreSQL source (REQ-2404, amended 2026-12-24: A READ ON ANY
ENGINE IS KEPT, DUCKDB FIRST; DUCKDB'S OWN CALL MAY BE MADE IN RUST TOO).

A measurement, not a test: pytest does not collect it, and no product code is changed by it. It
starts three servers of one worker on one embedded PostgreSQL (the DuckDB engine and the PostgreSQL
engine, each reading stored copies of two sources, and a direct read of one source), and sends each
the same reads over HTTP:

* ``matrix``: requests a second, latency, and the worker's and PostgreSQL's CPU a request, with no
  profiler. A server whose compiled adapter answers the read is also asked for Python's own answer
  (a request with a ``baggage`` header is always Python's). Before a cell is timed, its answer's
  rows are counted and what answered it is read from the server: the engine's statements, the
  adapter's count.
* ``profile``: py-spy on the DuckDB server under the same load: the threads on a CPU, the one
  holding the GIL, and every thread. Each sample on a request thread is given to a step
  (``STEPS``) by its innermost frame that names one. A step's CPU is its share of the ``cpu``
  samples times the CPU the matrix measured for the request threads (``thread_ms``), which has what
  DuckDB's own threads used beside it: ``table`` works it out. The frames are Python's.
* ``native`` (not run unless named): py-spy's native stacks, at a rate the server bears, for what a
  DuckDB call is doing. The interpreter's own symbols are stripped, so they do not join Python's.
* ``driver``: inside the DuckDB server, on the engine's own open database, the statements the server
  itself last ran for each read: the product's call through the Python driver, that call made
  leaner in Python, and a Rust driver bound to the DuckDB library already loaded (``DRIVER``).
* ``lifetime``: what the Rust driver's connections may and may not do beside the Python driver's.

On Linux, from the repository's root, with py-spy on the PATH or in ~/.local/bin and sudo for it::

    .venv/bin/python -m tests.perf.duckdb_engine_reads --out DIR [--rounds 2] [--parts matrix,...]

Every figure is printed as one JSON line, and all are kept in DIR/results.json, with py-spy's stacks
beside it.
"""

# Requirements: REQ-2404

from __future__ import annotations

import argparse
import asyncio
import collections
import contextlib
import ctypes
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
MODULE = "tests.perf.duckdb_engine_reads"
ROWS = (1, 100, 10_000)
CLIENTS = (1, 16)
ROLE = "org_admin"
#: Rows of each table: more than any read asks for, two stops a trip.
TRIPS, ZONES = 20_000, 265
#: The parts of the host (logical CPUs, both threads of a core): each server's, PostgreSQL's, the
#: load generator's.
SERVER_CPUS, PG_CPUS, LOAD_CPUS = {0, 1, 2, 3, 8, 9, 10, 11}, {4, 5, 12, 13}, {6, 7, 14, 15}
#: The Rust driver's connections: opened as the extension is loaded, the only time it is given the
#: database.
POOL = 17


# --------------------------------------------------------------------------------------------
# The Rust driver: a DuckDB C extension with no crate, on the library the Python driver loaded
# --------------------------------------------------------------------------------------------

DRIVER = r"""
use std::ffi::{c_char, c_void, CStr, CString};
use std::sync::{Barrier, Mutex};
use std::time::{Duration, Instant};

type P = *mut c_void;

#[repr(C)]
struct Access {
    set_error: unsafe extern "C" fn(P, *const c_char),
    get_database: unsafe extern "C" fn(P) -> *mut P,
    get_api: unsafe extern "C" fn(P, *const c_char) -> *const c_void,
}

/// duckdb_result, by value as the C API passes it.
#[repr(C)]
#[derive(Clone, Copy)]
struct DuckResult {
    held: [u64; 3],
    pointers: [P; 3],
}

extern "C" {
    fn dlopen(name: *const c_char, flags: i32) -> P;
    fn dlsym(library: P, name: *const c_char) -> P;
}
const RTLD_NOW: i32 = 2;
#[cfg(target_os = "linux")]
const RTLD_NOLOAD: i32 = 4;
#[cfg(target_os = "macos")]
const RTLD_NOLOAD: i32 = 16;

macro_rules! api {
    ($($name:ident: fn($($arg:ty),*) $(-> $ret:ty)?;)*) => {
        #[derive(Clone, Copy)]
        struct Api { $($name: unsafe extern "C" fn($($arg),*) $(-> $ret)?,)* }
        impl Api {
            /// The functions of the library at `path`, which is loaded already: never a second one.
            unsafe fn bound(path: *const c_char) -> Option<Api> {
                let library = dlopen(path, RTLD_NOW | RTLD_NOLOAD);
                if library.is_null() { return None; }
                Some(Api { $($name: {
                    let name = CString::new(concat!("duckdb_", stringify!($name))).unwrap();
                    let found = dlsym(library, name.as_ptr());
                    if found.is_null() { return None; }
                    std::mem::transmute::<P, unsafe extern "C" fn($($arg),*) $(-> $ret)?>(found)
                },)* })
            }
        }
    };
}
api! {
    connect: fn(P, *mut P) -> i32;
    disconnect: fn(*mut P);
    query: fn(P, *const c_char, *mut DuckResult) -> i32;
    prepare: fn(P, *const c_char, *mut P) -> i32;
    prepare_error: fn(P) -> *const c_char;
    destroy_prepare: fn(*mut P);
    bind_int64: fn(P, u64, i64) -> i32;
    execute_prepared: fn(P, *mut DuckResult) -> i32;
    result_error: fn(*mut DuckResult) -> *const c_char;
    destroy_result: fn(*mut DuckResult);
    column_count: fn(*mut DuckResult) -> u64;
    column_type: fn(*mut DuckResult, u64) -> i32;
    column_logical_type: fn(*mut DuckResult, u64) -> P;
    decimal_internal_type: fn(P) -> i32;
    destroy_logical_type: fn(*mut P);
    fetch_chunk: fn(DuckResult) -> P;
    destroy_data_chunk: fn(*mut P);
    data_chunk_get_size: fn(P) -> u64;
    data_chunk_get_vector: fn(P, u64) -> P;
    vector_get_data: fn(P) -> *mut c_void;
    vector_get_validity: fn(P) -> *mut u64;
}

struct Held { api: Api, free: Vec<usize> }
static HELD: Mutex<Option<Held>> = Mutex::new(None);
static LIBRARY: Mutex<Option<CString>> = Mutex::new(None);
static POOL: Mutex<usize> = Mutex::new(0);

/// The loaded DuckDB's path and how many connections to open, said before the LOAD.
#[no_mangle]
pub unsafe extern "C" fn driver_expects(library: *const c_char, pool: usize) {
    *LIBRARY.lock().unwrap() = Some(CStr::from_ptr(library).to_owned());
    *POOL.lock().unwrap() = pool;
}

/// Run by LOAD: the one time DuckDB hands over the open database, borrowed for this call.
#[no_mangle]
pub unsafe extern "C" fn provisa_driver_init_c_api(info: P, access: *mut Access) -> bool {
    let refused = |why: &str| {
        let why = CString::new(why).unwrap();
        ((*access).set_error)(info, why.as_ptr());
        false
    };
    let Some(library) = LIBRARY.lock().unwrap().clone() else { return refused("no library named") };
    let Some(api) = Api::bound(library.as_ptr()) else { return refused("DuckDB is not loaded") };
    let database = ((*access).get_database)(info);
    if database.is_null() { return refused("no database"); }
    let mut free = Vec::new();
    for _ in 0..*POOL.lock().unwrap() {
        let mut connection: P = std::ptr::null_mut();
        if (api.connect)(*database, &mut connection) != 0 { return refused("no connection"); }
        free.push(connection as usize);
    }
    *HELD.lock().unwrap() = Some(Held { api, free });
    true
}

#[no_mangle]
pub unsafe extern "C" fn driver_disconnect() {
    if let Some(held) = HELD.lock().unwrap().take() {
        for connection in held.free {
            let mut connection = connection as P;
            (held.api.disconnect)(&mut connection);
        }
    }
}

unsafe fn text(at: *const c_char) -> String {
    if at.is_null() { "no error text".into() } else { CStr::from_ptr(at).to_string_lossy().into_owned() }
}

/// One value as text, the same for one value whoever reads it: a number's digits (a decimal's
/// unscaled, a double's bits, a moment's microseconds) or the text itself.
unsafe fn cell(out: &mut String, kind: i32, data: *const u8, row: usize) -> Result<(), String> {
    use std::fmt::Write;
    let _ = match kind {
        1 => write!(out, "{}", *data.add(row)),
        3 => write!(out, "{}", *(data as *const i16).add(row)),
        4 => write!(out, "{}", *(data as *const i32).add(row)),
        5 | 12 | 31 => write!(out, "{}", *(data as *const i64).add(row)),
        11 => write!(out, "{:016x}", *(data as *const u64).add(row)),
        16 => write!(out, "{}", *(data as *const i128).add(row)),
        17 => {
            let at = data.add(16 * row);
            let length = *(at as *const u32) as usize;
            let from = if length <= 12 { at.add(4) } else { *(at.add(8) as *const *const u8) };
            out.push_str(&String::from_utf8_lossy(std::slice::from_raw_parts(from, length)));
            Ok(())
        }
        other => return Err(format!("a column of DuckDB type {other} is not read here")),
    };
    Ok(())
}

unsafe fn read(api: &Api, prepared: P, value: Option<i64>, mut out: Option<&mut Vec<String>>) -> Result<u64, String> {
    if let Some(value) = value { (api.bind_int64)(prepared, 1, value); }
    let mut result = DuckResult { held: [0; 3], pointers: [std::ptr::null_mut(); 3] };
    if (api.execute_prepared)(prepared, &mut result) != 0 {
        let why = text((api.result_error)(&mut result));
        (api.destroy_result)(&mut result);
        return Err(why);
    }
    let columns = (api.column_count)(&mut result);
    if let Some(out) = out.as_deref_mut() { out.resize(columns as usize, String::new()); }
    let (mut rows, mut failed) = (0, None);
    loop {
        let mut chunk = (api.fetch_chunk)(result);
        if chunk.is_null() { break; }
        let size = (api.data_chunk_get_size)(chunk);
        for column in 0..columns {
            let vector = (api.data_chunk_get_vector)(chunk, column);
            let (data, valid) = ((api.vector_get_data)(vector) as *const u8, (api.vector_get_validity)(vector));
            std::hint::black_box((data, valid));
            let Some(out) = out.as_deref_mut().map(|all| &mut all[column as usize]) else { continue };
            let mut kind = (api.column_type)(&mut result, column);
            if kind == 19 {
                let mut decimal = (api.column_logical_type)(&mut result, column);
                kind = (api.decimal_internal_type)(decimal);
                (api.destroy_logical_type)(&mut decimal);
            }
            for row in 0..size as usize {
                out.push('|');
                if !valid.is_null() && *valid.add(row / 64) >> (row % 64) & 1 == 0 { out.push('~'); }
                else if let Err(why) = cell(out, kind, data, row) { failed = Some(why); }
            }
        }
        rows += size;
        (api.destroy_data_chunk)(&mut chunk);
    }
    (api.destroy_result)(&mut result);
    match failed { Some(why) => Err(why), None => Ok(rows) }
}

unsafe fn prepared(api: &Api, connection: P, sql: &CStr) -> Result<P, String> {
    let mut statement: P = std::ptr::null_mut();
    if (api.prepare)(connection, sql.as_ptr(), &mut statement) != 0 {
        let why = text((api.prepare_error)(statement));
        (api.destroy_prepare)(&mut statement);
        return Err(why);
    }
    Ok(statement)
}

unsafe fn said(why: String, out: *mut c_char, room: usize) -> i64 {
    let bytes = why.as_bytes();
    let length = bytes.len().min(room - 1);
    std::ptr::copy_nonoverlapping(bytes.as_ptr(), out as *mut u8, length);
    *out.add(length) = 0;
    -1
}

/// `sql` once, its cells in `out` as text; the rows, or -1 and why in `out`.
#[no_mangle]
pub unsafe extern "C" fn driver_answer(sql: *const c_char, binds: bool, value: i64, out: *mut c_char, room: usize) -> i64 {
    let held = HELD.lock().unwrap();
    let Some(held) = held.as_ref() else { return said("not loaded".into(), out, room) };
    let mut columns = Vec::new();
    let answer = prepared(&held.api, held.free[0] as P, CStr::from_ptr(sql)).and_then(|mut statement| {
        let rows = read(&held.api, statement, binds.then_some(value), Some(&mut columns));
        (held.api.destroy_prepare)(&mut statement);
        rows
    });
    let written: String = columns.iter().map(|column| format!("{column}\n")).collect();
    match answer {
        Ok(_) if written.len() >= room => said("the answer is longer than the room given".into(), out, room),
        Ok(rows) => { said(written, out, room); rows as i64 }
        Err(why) => said(why, out, room),
    }
}

/// `sql` again and again for `millis` on `threads` connections, a thread each, prepared once
/// (`keep`) or each time. Each call's nanoseconds in `took` (up to `room`); the calls, or -1.
#[no_mangle]
pub unsafe extern "C" fn driver_run(
    sql: *const c_char, binds: bool, value: i64, threads: usize, keep: bool, millis: u64,
    took: *mut u64, room: usize, why: *mut c_char, why_room: usize,
) -> i64 {
    let held = HELD.lock().unwrap();
    let Some(held) = held.as_ref() else { return said("not loaded".into(), why, why_room) };
    if held.free.len() < threads { return said("more threads than connections".into(), why, why_room); }
    let (api, sql) = (held.api, CStr::from_ptr(sql).to_owned());
    let start = Barrier::new(threads);
    let runs: Vec<Result<Vec<u64>, String>> = std::thread::scope(|scope| {
        let runs: Vec<_> = held.free[..threads].iter().map(|&connection| {
            let (sql, start) = (&sql, &start);
            scope.spawn(move || {
                let connection = connection as P;
                let mut kept = if keep { prepared(&api, connection, sql) } else { Ok(std::ptr::null_mut()) };
                start.wait();
                let statement = kept.clone()?;
                let until = Instant::now() + Duration::from_millis(millis);
                let mut all = Vec::new();
                while Instant::now() < until {
                    let began = Instant::now();
                    if keep { read(&api, statement, binds.then_some(value), None)?; } else {
                        let mut once = prepared(&api, connection, sql)?;
                        let rows = read(&api, once, binds.then_some(value), None);
                        (api.destroy_prepare)(&mut once);
                        rows?;
                    }
                    all.push(began.elapsed().as_nanos() as u64);
                }
                if let Ok(statement) = &mut kept { if keep { (api.destroy_prepare)(statement); } }
                Ok(all)
            })
        }).collect();
        runs.into_iter().map(|run| run.join().expect("a driver thread")).collect()
    });
    let mut count = 0;
    for run in runs {
        match run {
            Err(text) => return said(text, why, why_room),
            Ok(all) => for nanos in all {
                if count < room { *took.add(count) = nanos; }
                count += 1;
            },
        }
    }
    count as i64
}

/// `sql` prepared once and read before and after `change`, which the driver's second connection
/// runs: both answers in `out`, or -1 and why.
#[no_mangle]
pub unsafe extern "C" fn driver_kept(sql: *const c_char, change: *const c_char, out: *mut c_char, room: usize) -> i64 {
    let held = HELD.lock().unwrap();
    let Some(held) = held.as_ref() else { return said("not loaded".into(), out, room) };
    let api = &held.api;
    let mut statement = match prepared(api, held.free[0] as P, CStr::from_ptr(sql)) {
        Ok(statement) => statement,
        Err(why) => return said(why, out, room),
    };
    let (mut first, mut second) = (Vec::new(), Vec::new());
    let answer = read(api, statement, None, Some(&mut first)).and_then(|_| {
        let mut result = DuckResult { held: [0; 3], pointers: [std::ptr::null_mut(); 3] };
        let state = (api.query)(held.free[1] as P, change, &mut result);
        let refused = (state != 0).then(|| text((api.result_error)(&mut result)));
        (api.destroy_result)(&mut result);
        match refused { Some(why) => Err(why), None => read(api, statement, None, Some(&mut second)) }
    });
    (api.destroy_prepare)(&mut statement);
    match answer {
        Ok(rows) => { said(format!("{} then {}", first.concat(), second.concat()), out, room); rows as i64 }
        Err(why) => said(why, out, room),
    }
}
"""


def build_driver(directory: Path) -> Path:
    """``DRIVER`` compiled as a DuckDB C extension: the shared library and, after it, the 512 bytes
    LOAD reads (eight fields of 32 bytes, the first one last, then the signature, empty here: the
    harness's databases allow an unsigned extension, the product's do not)."""
    import duckdb

    source = directory / "provisa_driver.rs"
    source.write_text(DRIVER)
    library = directory / "provisa_driver.duckdb_extension"
    subprocess.run(
        ["rustc", "--edition", "2021", "-O", "--crate-type", "cdylib", "-A", "warnings"]
        + ["-o", str(library), str(source)],
        check=True,
    )
    with duckdb.connect() as con:
        (platform,) = con.execute("PRAGMA platform").fetchall()[0]
    fields = [b"4", str(platform).encode(), b"v1.2.0", b"v0.0.1", b"C_STRUCT", b"", b"", b""]
    footer = b"".join(field.ljust(32, b"\0") for field in reversed(fields)) + bytes(256)
    with open(library, "ab") as out:
        out.write(footer)
    return library


class Driver:
    """The Rust driver, loaded into ``con``'s open database."""

    def __init__(self, library: Path, con: Any, pool: int = POOL) -> None:
        import _duckdb

        # The file LOAD opens: one library in the process, so what is said here is what LOAD runs.
        self._lib = ctypes.CDLL(str(library))
        self._lib.driver_expects.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        self._lib.driver_expects(os.fsencode(_duckdb.__file__), pool)
        for name in ("driver_answer", "driver_run", "driver_kept"):
            getattr(self._lib, name).restype = ctypes.c_int64
        con.execute(f"LOAD '{library}'")

    def answer(self, sql: str, value: int | None) -> tuple[int, str]:
        room = 64 << 20
        out = ctypes.create_string_buffer(room)
        rows = self._lib.driver_answer(
            sql.encode(),
            ctypes.c_bool(value is not None),
            ctypes.c_int64(value or 0),
            out,
            ctypes.c_size_t(room),
        )
        if rows < 0:
            raise RuntimeError(out.value.decode())
        return rows, out.value.decode()

    def kept(self, sql: str, change: str) -> str:
        """What one prepared ``sql`` answers before and after ``change``."""
        out = ctypes.create_string_buffer(4096)
        if self._lib.driver_kept(sql.encode(), change.encode(), out, ctypes.c_size_t(4096)) < 0:
            raise RuntimeError(out.value.decode())
        return out.value.decode()

    def run(self, sql: str, value: int | None, threads: int, keep: bool, s: float) -> list[float]:
        """Each call's milliseconds."""
        room = 4_000_000
        took, why = (ctypes.c_uint64 * room)(), ctypes.create_string_buffer(4096)
        count = self._lib.driver_run(
            sql.encode(),
            ctypes.c_bool(value is not None),
            ctypes.c_int64(value or 0),
            ctypes.c_size_t(threads),
            ctypes.c_bool(keep),
            ctypes.c_uint64(round(s * 1000)),
            took,
            ctypes.c_size_t(room),
            why,
            ctypes.c_size_t(4096),
        )
        if count < 0:
            raise RuntimeError(why.value.decode())
        return [n / 1e6 for n in took[: min(count, room)]]

    def disconnect(self) -> None:
        self._lib.driver_disconnect()


# --------------------------------------------------------------------------------------------
# Inside the server: the application, and what its DuckDB runtime ran
# --------------------------------------------------------------------------------------------

#: The statements the DuckDB runtime ran (text, values), the latest last, and how many there were.
_ran: collections.deque[tuple[str, list[Any] | None]] = collections.deque(maxlen=8)
_count = [0]
_runtime: list[Any] = []
#: Why the reads the adapter did not keep are Python's, the latest last.
_refused: collections.deque[str] = collections.deque(maxlen=3)


def _application() -> Any:
    """``tests.settled_main`` with this module's routes. The DuckDB runtime's statements are noted
    as they are made ready, and its database may load the unsigned driver."""
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route, Router

    from provisa.api import kept_reads
    from provisa.core import engine_memory
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    connect, prepared = engine_memory.connect, DuckDBFederationRuntime._prepared
    refusal = kept_reads.Pythons.__init__

    def told(self: Any, *why: Any) -> None:
        _refused.append(" ".join(map(str, why)))
        refusal(self, *why)

    kept_reads.Pythons.__init__ = told  # type: ignore[method-assign]

    def allowing(*args: Any, extra: Any = None, **how: Any) -> Any:
        return connect(*args, extra={**(extra or {}), "allow_unsigned_extensions": True}, **how)

    def noted(self: Any, *args: Any, **how: Any) -> Any:
        made = prepared(self, *args, **how)
        _ran.append(made[:2])
        _count[0] += 1
        _runtime[:] = [self]
        return made

    engine_memory.connect = allowing
    DuckDBFederationRuntime._prepared = noted  # type: ignore[method-assign]
    from tests import settled_main

    async def seen(_request: Request) -> JSONResponse:
        from provisa.api import http_graphql

        return JSONResponse(
            {
                "pid": os.getpid(),
                "engine": _count[0],
                "adapter": http_graphql.served(),
                "refused": list(_refused),
                "threads": {t.native_id: t.name for t in threading.enumerate()},
            }
        )

    async def driver(request: Request) -> JSONResponse:
        return JSONResponse(await asyncio.to_thread(_ablation, await request.json()))

    own = Router([Route("/test/seen", seen), Route("/test/driver", driver, methods=["POST"])])
    inner = settled_main.app

    class Served:
        app = inner.app  # where http_listener finds the application it stands in front of

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            mine = scope["type"] == "http" and scope["path"] in ("/test/seen", "/test/driver")
            await (own if mine else inner)(scope, receive, send)

    return Served()


def __getattr__(name: str) -> Any:
    if name != "app":
        raise AttributeError(name)
    globals()["app"] = made = _application()
    return made


def _cells(table: Any) -> str:
    """``table`` as ``Driver.answer`` writes the same rows, one column after another."""
    import struct

    import pyarrow as pa

    def said(value: Any, kind: pa.DataType) -> str:
        if value is None:
            return "~"
        if isinstance(value, bool):  # DuckDB's lossless Arrow says one as arrow.bool8
            return str(int(value))
        if pa.types.is_floating(kind):
            return f"{struct.unpack('<Q', struct.pack('<d', value))[0]:016x}"
        if pa.types.is_decimal(kind):
            return str(int(value.scaleb(kind.scale)))
        return str(value)

    out = []
    for column in table.columns:
        kind = column.type
        if pa.types.is_timestamp(kind):
            column = column.cast(pa.int64())
        out.append("".join(f"|{said(v, kind)}" for v in column.to_pylist()) + "\n")
    return "".join(out)


_driver: list[Driver] = []


def _ablation(asked: dict[str, Any]) -> dict[str, Any]:
    """The statement the server last ran, run again on the engine's own database by each way of
    calling DuckDB, one after another."""
    from concurrent.futures import ThreadPoolExecutor

    from provisa.executor.drivers.duckdb_arrow import LOSSLESS_ARROW, engine_rows

    con, (sql, values) = _runtime[0]._con, _ran[-1]
    assert values is None or (len(values) == 1 and isinstance(values[0], int)), values
    value = values[0] if values else None
    if not _driver:
        _driver.append(Driver(Path(asked["library"]), con))
    rust = _driver[0]

    def product(rows: bool = False) -> Any:
        """``DuckDBFederationRuntime.run``'s calls, in its order."""
        cur = con.cursor()
        try:
            cur.execute(LOSSLESS_ARROW)
            rel = cur.sql(sql, params=values)
            if rel.description:
                [str(d[1]) for d in rel.description]
            table = rel.to_arrow_table()
            return engine_rows(table) if rows else table
        finally:
            cur.close()

    def described_once() -> Any:
        cur = con.cursor()
        try:
            cur.execute(LOSSLESS_ARROW)
            rel = cur.sql(sql, params=values)
            [str(d[1]) for d in rel.description]
            return rel.to_arrow_table()
        finally:
            cur.close()

    local = threading.local()

    def kept() -> Any:
        """A thread's own cursor, set up once, and no description read."""
        cur = getattr(local, "cur", None)
        if cur is None:
            cur = local.cur = con.cursor()
            cur.execute(LOSSLESS_ARROW)
        return cur.sql(sql, params=values).to_arrow_table()

    def kept_statement() -> Any:
        """The Python driver's own kept statement: SQL's PREPARE once on a thread's cursor, then
        EXECUTE, the value in its text."""
        cur = getattr(local, "prepared", None)
        if cur is None:
            cur = local.prepared = con.cursor()
            cur.execute(LOSSLESS_ARROW)
            cur.execute(f"PREPARE kept_read AS {sql}")
        given = "" if value is None else f"({value})"
        return cur.execute(f"EXECUTE kept_read{given}").to_arrow_table()

    answer = product()
    if not kept_statement().equals(answer):
        raise RuntimeError(f"the Python driver's kept statement answers otherwise: {sql}")
    rows, cells = rust.answer(sql, value)
    same = _cells(answer)
    if rows != answer.num_rows or cells != same:
        raise RuntimeError(f"the two drivers' answers differ: {sql}\n{cells[:900]}\n{same[:900]}")

    def python(call: Callable[[], Any], threads: int, s: float) -> list[float]:
        start = threading.Barrier(threads)

        def one(_: int) -> list[float]:
            call()
            start.wait()
            until, took = time.perf_counter() + s, []
            while (began := time.perf_counter()) < until:
                call()
                took.append((time.perf_counter() - began) * 1000)
            return took

        with ThreadPoolExecutor(threads) as pool:
            return [ms for all_ in pool.map(one, range(threads)) for ms in all_]

    ways: dict[str, Callable[[int, float], list[float]]] = {
        "product, with rows": lambda n, s: python(lambda: product(True), n, s),
        "product, Arrow": lambda n, s: python(product, n, s),
        "description read once": lambda n, s: python(described_once, n, s),
        "kept cursor, no description": lambda n, s: python(kept, n, s),
        "kept statement (PREPARE)": lambda n, s: python(kept_statement, n, s),
        "rust, prepared each time": lambda n, s: rust.run(sql, value, n, False, s),
        "rust, prepared once": lambda n, s: rust.run(sql, value, n, True, s),
    }
    said = []
    for threads in asked["threads"]:
        for name, run in ways.items():
            began, cpu = time.perf_counter(), time.process_time()
            took = run(threads, asked["seconds"])
            cpu, wall = time.process_time() - cpu, time.perf_counter() - began
            said.append(
                {
                    "way": name,
                    "threads": threads,
                    "calls": len(took),
                    "p50_ms": statistics.median(took),
                    "cpu_ms": cpu * 1000 / len(took),
                    "a_second": len(took) / wall,
                }
            )
    return {"sql": sql, "values": values, "answered": rows, "ways": said}


# --------------------------------------------------------------------------------------------
# The servers
# --------------------------------------------------------------------------------------------

_SETUP = f"""
CREATE TABLE public.trips (id integer PRIMARY KEY, meter bigint, picked_up timestamptz,
    fare numeric(10, 2), distance double precision, shared boolean, note text, zone_id integer);
INSERT INTO public.trips SELECT i, 9000000000 + i, timestamptz '2024-01-01 00:00Z' + i * interval '1 minute',
    (i % 9000) / 100.0, i * 0.37, i % 3 = 0, 'trip number ' || i, 1 + i % {ZONES}
    FROM generate_series(1, {TRIPS}) i;
CREATE TABLE public.stops (id integer PRIMARY KEY, trip_id integer, place text);
INSERT INTO public.stops SELECT i, 1 + (i - 1) / 2, 'stop ' || i FROM generate_series(1, {2 * TRIPS}) i;
CREATE INDEX ON public.stops (trip_id);
CREATE TABLE public.zones (id integer PRIMARY KEY, name text);
INSERT INTO public.zones SELECT i, 'zone ' || i FROM generate_series(1, {ZONES}) i;
ANALYZE;
"""
_COLUMNS = {
    "trips": {
        "id": "integer",
        "meter": "bigint",
        "picked_up": "timestamp with time zone",
        "fare": "decimal(10,2)",
        "distance": "double",
        "shared": "boolean",
        "note": "varchar",
        "zone_id": "integer",
    },
    "stops": {"id": "integer", "trip_id": "integer", "place": "varchar"},
    "zones": {"id": "integer", "name": "varchar"},
}
#: The servers: the engine each runs on, and whether it reads stored copies of its tables.
SERVERS = {"duckdb": ("duckdb", True), "pg-engine": ("pg", True), "direct": ("duckdb", False)}

_ALL = "id meter picked_up fare distance shared note zone_id"
_SQL = ", ".join(_ALL.split())
#: Each read by shape and protocol; ``$n`` is its rows.
READS: dict[str, dict[str, str]] = {
    "table": {
        "graphql": f"query($n: Int!) {{ trips(order_by: {{id: asc}}, limit: $n) {{ {_ALL} }} }}",
        "sql": f"SELECT {_SQL} FROM sales.trips WHERE id <= $1 ORDER BY id",
    },
    "join": {
        "graphql": "query($n: Int!) { trips(order_by: {id: asc}, limit: $n) "
        "{ id fare note zone { name } } }",
        "sql": "SELECT t.id, t.fare, t.note, z.name FROM sales.trips t "
        "JOIN sales.zones z ON t.zone_id = z.id WHERE t.id <= $1 ORDER BY t.id",
    },
    "nested": {
        "graphql": "query($n: Int!) { trips(order_by: {id: asc}, limit: $n) "
        "{ id fare stops(order_by: {id: asc}) { id place } } }",
    },
    "aggregate": {
        "graphql": "query($n: Int!) { trips_aggregate(where: {id: {_lte: $n}}) "
        "{ aggregate { count sum { fare } } } }",
        "sql": "SELECT count(*) AS n, sum(fare) AS total FROM sales.trips WHERE id <= $1",
    },
}


def _table(source: str, name: str, copied: bool) -> dict[str, Any]:
    return {
        "source_id": source,
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        **({"replicate": 0, "cache_ttl": 86_400} if copied else {}),
        "columns": [
            {"name": c, "data_type": t, "visible_to": [ROLE], "is_primary_key": c == "id"}
            for c, t in _COLUMNS[name].items()
        ],
    }


def _relationship(at: str, source: str, target: str, on: tuple[str, str], many: str) -> dict:
    return {
        "id": f"{source}-{at}",
        "source_table_id": source,
        "target_table_id": target,
        "source_column": on[0],
        "target_column": on[1],
        "cardinality": many,
        "graphql_alias": at,
    }


@contextlib.contextmanager
def on_cpus(cpus: set[int]) -> Iterator[None]:
    """What is started in the block runs on ``cpus`` (Linux)."""
    if sys.platform != "linux":
        yield
        return
    before = os.sched_getaffinity(0)
    os.sched_setaffinity(0, cpus)
    try:
        yield
    finally:
        os.sched_setaffinity(0, before)


@contextlib.contextmanager
def launched(postgres: Any, name: str) -> Iterator[Any]:
    import psycopg

    from tests import source_login
    from tests.embedded_pg import PASSWORD
    from tests.embedded_pg import ROLE as PG_ROLE
    from tests.integration.worker_boot_harness import WorkerBoot, _config, kept_reads_settled

    engine, copied = SERVERS[name]
    database = f"engine_reads_{name.replace('-', '_')}"
    config = _config("127.0.0.1", postgres.port, database)
    sales = config["sources"][0]
    fares = {**sales, "id": "fares-pg", "gql_naming_convention": "hasura-default"}
    # A second source for the join on an engine; a direct read has one source.
    places = "places-pg" if copied else "fares-pg"
    boot = WorkerBoot(
        1,
        pg_host="127.0.0.1",
        pg_port=postgres.port,
        pg_user=PG_ROLE,
        pg_password=PASSWORD,
        app=f"{MODULE}:app",
        database=database,
        engine=engine,
        extra_config={
            "federation_engine": engine,
            "sources": [sales, fares, *([{**fares, "id": places}] if copied else [])],
            "tables": [
                config["tables"][0],
                _table("fares-pg", "trips", copied),
                _table("fares-pg", "stops", copied),
                _table(places, "zones", copied),
            ],
            "relationships": [
                _relationship("zone", "trips", "zones", ("zone_id", "id"), "many-to-one"),
                _relationship("stops", "trips", "stops", ("id", "trip_id"), "one-to-many"),
            ],
        },
        env={
            "PROVISA_REDIRECT_ENABLED": "false",
            "PROVISA_DEFAULT_ROW_LIMIT": "100000",
            "PROVISA_SOURCE_INDEXES_MINUTES": "1440",
            **(
                {
                    "PROVISA_ENGINE_URL": postgres.dsn(database),
                    "PROVISA_MATERIALIZE_URL": postgres.dsn(database),
                }
                if engine == "pg"
                else {}
            ),
        },
    )
    boot.create_database()
    with psycopg.connect(postgres.dsn(database), autocommit=True) as conn:
        conn.execute(_SETUP.encode())
        for statement in source_login.grant_statements("public"):
            conn.execute(statement.encode())
    try:
        with on_cpus(SERVER_CPUS):
            boot.start()
        boot.wait_all_ready(timeout=300)
        kept_reads_settled(boot)
        yield boot
    except BaseException:
        print(boot.log_text()[-8000:], file=sys.stderr)
        raise
    finally:
        boot.cleanup()
        boot.drop_database()


# --------------------------------------------------------------------------------------------
# One read
# --------------------------------------------------------------------------------------------


def _post(boot: Any, path: str, body: Any, headers: dict[str, str]) -> tuple[int, dict, Any]:
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", boot.ports["http"], timeout=300)
    try:
        said = {"Content-Type": "application/json", **headers}
        conn.request("POST" if body is not None else "GET", path, json.dumps(body), said)
        answer = conn.getresponse()
        return answer.status, dict(answer.getheaders()), json.loads(answer.read())
    finally:
        conn.close()


def seen(boot: Any) -> dict[str, Any]:
    return _post(boot, "/test/seen", None, {})[2]


def asked(shape: str, protocol: str, rows: int, python: bool) -> tuple[str, dict, dict]:
    """The request's path, body and headers."""
    text = READS[shape][protocol]
    headers = {"X-Provisa-Role": ROLE, **({"baggage": "a=b"} if python else {})}
    if protocol == "sql":
        return "/data/sql", {"sql": text, "params": [rows]}, headers
    return "/data/graphql", {"query": text, "variables": {"n": rows}}, headers


def answer(boot: Any, request: tuple[str, dict, dict]) -> dict[str, Any]:
    status, _headers, body = _post(boot, *request)
    if status != 200 or "errors" in body:
        raise RuntimeError(f"{request}: {status} {json.dumps(body)[:2000]}")
    return body


def host_cpu() -> float:
    """The CPU seconds the whole machine has spent."""
    import psutil

    times = psutil.cpu_times()
    return sum(times) - times.idle - getattr(times, "iowait", 0.0)


def quiet(boot: Any) -> None:
    """Wait for the server to have nothing left of an earlier cell (the adapter's records are
    written after it has answered, by Python), and up to a minute for the machine's other work to
    leave ten of its sixteen CPUs. What the machine did in each cell is in its row (``busy``)."""
    calm = time.monotonic() + 60
    while time.monotonic() < calm:
        before = host_cpu()
        time.sleep(0.5)
        if host_cpu() - before < 3.0:
            break
    spent = process_cpu(boot.worker_pids()[0])
    deadline = time.monotonic() + 120
    while True:
        before = spent()
        time.sleep(0.5)
        if spent() - before < 0.03:
            return
        if time.monotonic() > deadline:
            raise RuntimeError(f"the server is never idle: {boot.log_text()[-2000:]}")


def checked(
    boot: Any, server: str, shape: str, protocol: str, rows: int, python: bool
) -> tuple[Any, str]:
    """Ask until the adapter answers the read, when it may, and hold the answer's rows to what was
    asked: the answer's data, and what answered it. A read the adapter still leaves to Python after
    20 seconds is Python's, and why is said."""
    request = asked(shape, protocol, rows, python)
    deadline = time.monotonic() + 20
    while True:
        before = seen(boot)
        bodies = [answer(boot, request) for _ in range(5)]
        after = seen(boot)
        did = {k: after[k] - before[k] for k in ("engine", "adapter")}
        # The PostgreSQL engine and a direct read run nothing through the DuckDB runtime.
        if did == {"engine": 5 if server == "duckdb" else 0, "adapter": 0}:
            by = "python"
            if python or server == "duckdb" or time.monotonic() > deadline:
                break
        elif did == {"engine": 0, "adapter": 5} and not python:
            by = "adapter"
            break
        elif time.monotonic() > deadline:
            raise RuntimeError(f"{server} {request}: {did}: {after}")
        time.sleep(0.5)
    if by == "python" and not python and server != "duckdb":
        print(f"{server} {shape}/{protocol}/{rows}: left to Python: {after['refused']}", flush=True)
    data = bodies[-1]["data"]
    held = data if isinstance(data, list) else next(iter(data.values()))
    held = 1 if isinstance(held, dict) else len(held)
    if held != (1 if shape == "aggregate" else rows):
        raise RuntimeError(f"{server} {request}: {held} rows")
    if "warnings" in bodies[-1].get("extensions", {}):
        raise RuntimeError(f"{server} {request}: {bodies[-1]['extensions']}")
    return data, by


def phases(boot: Any, request: tuple[str, dict, dict]) -> dict[str, float] | None:
    """The medians of the server's own phase timings (REQ-2441), of 30 requests."""
    said = [answer(boot, request).get("extensions", {}).get("timings") for _ in range(30)]
    if None in said:
        return None
    return {k: statistics.median(t[k] for t in said) for k in said[0]}


# --------------------------------------------------------------------------------------------
# Load
# --------------------------------------------------------------------------------------------


def build_loadgen(directory: Path) -> tuple[Any, Path]:
    """The benchmark's load generator, which holds an answer's length to the first one's: here the
    length before the answer's ``extensions``, whose timings change in width."""
    bench = REPO / "demo/named/perf/bench"
    sys.path.insert(0, str(bench))
    import loadgen

    source = (bench / "loadgen.rs").read_text()
    for was, now in (
        ("body.len() != expect)", "sized(body) != expect)"),
        ("expect.store(body.len(),", "expect.store(sized(&body),"),
    ):
        if source.count(was) != 1:
            raise RuntimeError(f"loadgen.rs no longer holds {was!r} once")
        source = source.replace(was, now)
    source += """
fn sized(body: &[u8]) -> usize {
    let mark = b",\\"extensions\\":";
    let from = body.len().saturating_sub(SCAN);
    body[from..].windows(mark.len()).rposition(|w| w == mark).map_or(body.len(), |at| from + at)
}
"""
    (directory / "loadgen.rs").write_text(source)
    binary = directory / "loadgen"
    subprocess.run(
        ["rustc", "--edition", "2021", "-O", "-o", str(binary), str(directory / "loadgen.rs")],
        check=True,
    )
    return loadgen, binary


def process_cpu(pid: int) -> Callable[[], float]:
    import psutil

    process = psutil.Process(pid)

    def spent() -> float:
        times = process.cpu_times()
        return times.user + times.system

    return spent


def family_cpu(pid: int) -> Callable[[], float]:
    """The CPU of ``pid`` and its children, the ones that ended included."""
    import psutil

    process = psutil.Process(pid)

    def spent() -> float:
        total = process.cpu_times()
        said = total.user + total.system
        said += getattr(total, "children_user", 0.0) + getattr(total, "children_system", 0.0)
        for child in process.children(recursive=True):
            with contextlib.suppress(psutil.NoSuchProcess):
                times = child.cpu_times()
                said += times.user + times.system
        return said

    return spent


def thread_cpu(pid: int) -> dict[int, tuple[str, float]]:
    """Each thread's name and CPU seconds (Linux)."""
    tick, said = os.sysconf("SC_CLK_TCK"), {}
    for at in Path(f"/proc/{pid}/task").iterdir():
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):
            name, _, rest = (at / "stat").read_text().partition("(")[2].rpartition(")")
            fields = rest.split()
            said[int(at.name)] = (name, (int(fields[11]) + int(fields[12])) / tick)
    return said


class Load:
    def __init__(self, directory: Path, postgres: Any) -> None:
        self._loadgen, self._binary = build_loadgen(directory)
        self.pg = int((postgres.data / "postmaster.pid").read_text().split()[0])

    def step(
        self,
        boot: Any,
        request: tuple[str, dict, dict],
        clients: int,
        window_s: float,
        during: Callable[[], Any] | None = None,
    ) -> dict[str, Any]:
        path, body, headers = request
        worker = boot.worker_pids()[0]
        threads: list[dict[int, tuple[str, float]]] = []

        def server() -> float:
            if sys.platform == "linux":
                threads.append(thread_cpu(worker))
            return process_cpu(worker)()

        with on_cpus(LOAD_CPUS):
            row = self._loadgen.step(
                self._binary,
                f"http://127.0.0.1:{boot.ports['http']}{path}",
                body,
                headers,
                clients,
                0,
                0.5,
                window_s,
                {"server": server, "pg": family_cpu(self.pg), "host": host_cpu},
                during,
            )
        if row["errors"] or row["timeouts"]:
            raise RuntimeError(f"{request} at {clients}: {row}")
        # The CPUs the whole machine kept busy meanwhile, this measurement's own included.
        row["busy"] = row["cpu_ms_per_request"].pop("host") * row["rps"] / 1000
        if threads:
            python = {int(t): n for t, n in seen(boot)["threads"].items()}
            before, after = threads
            parts: dict[str, float] = collections.Counter()
            for tid, (name, cpu) in after.items():
                named = re.sub(r"[-_]?\d+$", "", python[tid]) if tid in python else ""
                kind = named or f"native: {name}"
                parts[kind] += cpu - before.get(tid, (name, 0.0))[1]
            row["thread_ms"] = {k: v * 1000 / row["requests"] for k, v in parts.items() if v > 0}
            # A thread that ended in the window (a request thread whose answer was sent in chunks,
            # with others waiting: RequestThreadPool) is only in the process's own total.
            whole = row["cpu_ms_per_request"]["server"]
            row["thread_ms"]["ended"] = whole - sum(row["thread_ms"].values())
        return row


# --------------------------------------------------------------------------------------------
# The parts
# --------------------------------------------------------------------------------------------


def cells(only: list[str]) -> Iterator[tuple[str, str, int]]:
    for shape, protocols in READS.items():
        for protocol in protocols:
            for rows in ROWS:
                if not only or f"{shape}/{protocol}/{rows}" in only:
                    yield shape, protocol, rows


def say(kind: str, row: dict[str, Any], results: list[dict[str, Any]]) -> None:
    results.append({"part": kind, **row})
    print(json.dumps(results[-1]), flush=True)


def matrix(boots: dict[str, Any], load: Load, args: Any, results: list[dict[str, Any]]) -> None:
    ways = [(s, p) for s in boots for p in ((True,) if s == "duckdb" else (False, True))]
    for number in range(args.rounds):
        for shape, protocol, rows in cells(args.only):
            data = {}
            for server, python in ways if number % 2 == 0 else ways[::-1]:
                boot = boots[server]
                data[server, python], by = checked(boot, server, shape, protocol, rows, python)
                if by == "python" and not python:
                    continue  # the baggage cell measures it
                request = asked(shape, protocol, rows, python)
                cell = {
                    "round": number,
                    "server": server,
                    "by": by,
                    "shape": shape,
                    "protocol": protocol,
                    "rows": rows,
                }
                if number == 0:
                    quiet(boot)
                    cell["phases"] = phases(boot, request)
                for clients in CLIENTS:
                    quiet(boot)
                    row = load.step(boot, request, clients, args.window)
                    keep = ("connections", "rps", "p50_ms", "p99_ms", "requests", "busy")
                    held = {k: row[k] for k in keep}
                    cpu = {f"{k}_cpu_ms": v for k, v in row["cpu_ms_per_request"].items()}
                    say(
                        "matrix",
                        {**cell, **held, **cpu, "thread_ms": row.get("thread_ms")},
                        results,
                    )
            # A finding about the engines, not a fault of the measurement: said, with the run going on.
            first = data["duckdb", True]
            for (server, python), other in data.items():
                if other != first:
                    cell = {"shape": shape, "protocol": protocol, "rows": rows, "server": server}
                    texts = json.dumps(first)[:300], json.dumps(other)[:300]
                    say("differs", {**cell, "duckdb": texts[0], "other": texts[1]}, results)


#: What a native stack inside DuckDB is doing, by its innermost frame that names it.
NATIVE: list[tuple[str, str]] = [
    ("optimise", r"Optimizer|Rule::|Optimize|StatisticsPropagator|JoinOrder"),
    ("bind", r"Binder|Bind|Catalog"),
    ("parse", r"Parser|Parse|Tokeniz|Transform|PEG|Matcher"),
    ("plan", r"PhysicalPlan|Planner|LogicalOperator|ColumnBinding|CreatePlan"),
    ("Arrow", r"Arrow"),
    ("execute", r"Pipeline|Physical|Executor|Expression|Scan|Vector|Sort|Aggregate|DataChunk"),
    ("transaction", r"Transaction|Commit"),
]


def native(boot: Any, load: Load, args: Any, results: list[dict[str, Any]]) -> None:
    """py-spy's native stacks at a rate the server bears (each sample pauses its every thread):
    what the stacks that are in DuckDB were doing, on a thread of Python's or of DuckDB's."""
    pid = boot.worker_pids()[0]
    for shape, protocol, rows in cells(args.only):
        checked(boot, "duckdb", shape, protocol, rows, True)
        request = asked(shape, protocol, rows, True)
        for kind, flags in (("cpu", []), ("gil", ["--gil"])):
            out = args.out / f"{shape}-{protocol}-{rows}-1-native-{kind}.raw"
            row = recorded(boot, load, request, 1, pid, [*flags, "--native"], 20, 60, out)
            doing: collections.Counter[str] = collections.Counter()
            leaves: collections.Counter[str] = collections.Counter()
            everything = 0
            for line in out.read_text().splitlines():
                stack, _, count = line.rpartition(" ")
                everything += int(count)
                frames = [f for f in stack.split(";") if "duckdb::" in f]
                if not frames or "ExecuteForever" in frames[-1]:
                    continue
                found = (n for f in reversed(frames) for n, at in NATIVE if re.search(at, f))
                doing[next(found, "other")] += int(count)
                leaves[re.sub(r"\(.*", "", frames[-1])[:90]] += int(count)
            cell = {"shape": shape, "protocol": protocol, "rows": rows, "kind": kind}
            told = {"doing": dict(doing.most_common()), "leaves": leaves.most_common(12)}
            say("native", {**cell, "rps": row["rps"], "samples": everything, **told}, results)


def py_spy() -> str:
    found = shutil.which("py-spy") or str(Path.home() / ".local/bin/py-spy")
    if not Path(found).exists():
        raise RuntimeError("py-spy is not installed")
    return found


#: What py-spy records: the threads on a CPU, the one holding the GIL, every thread.
KINDS = {"cpu": [], "gil": ["--gil"], "time": ["--idle"]}
RATE, SECONDS = 200, 6


def recorded(
    boot: Any,
    load: Load,
    request: tuple[str, dict, dict],
    clients: int,
    pid: int,
    flags: list[str],
    rate: int,
    seconds: int,
    out: Path,
) -> dict[str, Any]:
    """The request under load with py-spy recording ``pid`` to ``out`` meanwhile: the load's row."""
    command = ["sudo", "-n", py_spy(), "record", "--pid", str(pid), *flags]
    command += ["--rate", str(rate), "--duration", str(seconds), "--threads"]
    command += ["--format", "raw", "--output", str(out)]
    spy: list[subprocess.Popen] = []

    def begin() -> None:
        time.sleep(1.0)
        spy.append(subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT))

    quiet(boot)
    starts = threading.Thread(target=begin)
    starts.start()
    row = load.step(boot, request, clients, seconds + 2.5)
    starts.join()
    said = spy[0].communicate(timeout=120)[0].decode()
    if spy[0].returncode != 0:
        raise RuntimeError(f"py-spy: {said[-2000:]}")
    return row


def profile(boot: Any, load: Load, args: Any, results: list[dict[str, Any]]) -> None:
    """Each cell's stacks, one file a kind in the output directory, and their samples by step
    (``steps``), with the requests a second answered while they were taken: a step's samples over
    the ticks, over that rate, is its time in a request."""
    pid = boot.worker_pids()[0]
    for shape, protocol, rows in cells(args.only):
        checked(boot, "duckdb", shape, protocol, rows, True)
        request = asked(shape, protocol, rows, True)
        for clients in CLIENTS:
            for kind, flags in KINDS.items():
                out = args.out / f"{shape}-{protocol}-{rows}-{clients}-{kind}.raw"
                # Pausing the server's hundred threads for each sample is ten times its own work:
                # read as they run, a few stacks come back cut short (``cut short`` in the steps).
                how = [*flags, "--nonblocking"]
                row = recorded(boot, load, request, clients, pid, how, RATE, SECONDS, out)
                cell = {"shape": shape, "protocol": protocol, "rows": rows, "connections": clients}
                taken = {"kind": kind, "rps": row["rps"], "ticks": RATE * SECONDS}
                say("profile", {**cell, **taken, **steps(out.read_text())}, results)


#: Each step of a request on its own thread, and what names it: a pattern of the frames, tried from
#: the innermost out (``function (file)``). The first frame that names a step is the sample's.
STEPS: list[tuple[str, str]] = [
    (
        "rows to Python",
        r"\((provisa/executor/drivers/duckdb_arrow|provisa/core/ir_(arrow|types))\.py",
    ),
    ("encoding", r"\(provisa/(executor/json_encoders|api/json_response|cache/parts)\.py"),
    ("encoding", r"StreamedDocument|_StreamedField\.rows\.<locals>\.push|_json_answer"),
    ("encoding", r"_answer_values|_typed_rows|\((provisa/.*/)?(numeric_type|serialize)\.py"),
    ("records", r"\(provisa/(audit|observability|api/otel|otel_compat|core/trace)|audit"),
    ("records", r"\((opentelemetry|provisa/core/(egress|source_indexes|request_facts))"),
    ("offered to the adapter", r"\(provisa/api/(http_graphql|http_sql|http_cypher|kept_reads)\.py"),
    ("DuckDB: bind", r"^(sql|_connection_sql|DuckDBPyRelation\.description) \(duckdb/"),
    ("DuckDB: run", r"^DuckDBPyRelation\.(to_arrow_\w+|_submit) \(duckdb/"),
    ("DuckDB: run", r"_OpenStream\.batches|answered_batches"),
    ("freshness", r"\(provisa/(federation/(query_residency|materialize_broker|store_\w+))"),
    (
        "freshness",
        r"_copy_store_table|landed_direct|land_direct|_have_resident|AskedAtHead|direct_tables",
    ),
    ("statement written", r"\(provisa/transpiler/|_prepared|_stored_reads|_store_reads"),
    ("statement written", r"_source_type_catalogs"),
    ("connection and cursor", r"_CatalogGate|file_locks|_cursor|_OpenStream|_stream_ended"),
    ("connection and cursor", r"runtime_support|cancel_on_deadline|request_deadline"),
    # What these two call straight into C: the settings a new cursor is given (LOSSLESS_ARROW).
    ("cursor's settings (SET)", r"DuckDBFederationRuntime\.(run|run_sync)\b"),
    ("routing", r"_route_|route_governed|_routed|\(provisa/transpiler/router"),
    ("rights and kept plan", r"_govern|govern_|\(provisa/(compiler|security|auth|cache)/"),
    ("rights and kept plan", r"RateLimit|_OrgRouting|HighSecurity|_prepare_|_compile"),
    ("the rest of the pipeline", r"\(provisa/(pgwire|federation|executor|api/data)/"),
    ("rights and kept plan", r"_plan\.py|mask"),
    # The request's event loop itself: a chunked answer goes to the accepting loop message by message.
    ("request thread's event loop", r"^ConnectionLoop\._run_body"),
    ("receive and answer", r"\((fastapi|starlette|uvicorn|anyio|pydantic|asyncio|provisa)/"),
]
#: A sample with one of these anywhere is the step's, whatever is under it.
WHOLE: list[tuple[str, str]] = [
    ("CREATE SCHEMA IF NOT EXISTS", r"_on_instance"),
    ("cursor closed", r"_close_cursor|close_cursor|_OpenStream\.end\b"),
]


def steps(raw: str) -> dict[str, Any]:
    """The samples on request threads by step; the other threads' by the thread's name."""
    said: collections.Counter[str] = collections.Counter()
    threads: collections.Counter[str] = collections.Counter()
    other: collections.Counter[str] = collections.Counter()
    for line in raw.splitlines():
        stack, _, count = line.rpartition(" ")
        frames = stack.split(";")
        thread = re.sub(r"thread \(\d+\): |[-_]?\d+$", "", frames[0])
        threads[thread] += int(count)
        inner = [f for f in frames[1:] if not re.search(r"\((threading|queue)\.py", f)]
        # Waiting for its next request, a request thread is in none.
        if thread != "provisa-request" or all("_RequestThread._main" in f for f in inner):
            continue
        step = next((n for n, named in WHOLE if re.search(named, stack)), None)
        for frame in reversed(frames[1:]):
            if step is not None:
                break
            step = next((name for name, named in STEPS if re.search(named, frame)), None)
        said[step or "cut short"] += int(count)
        if step is None:
            other[" < ".join(frames[-3:][::-1])[:200]] += int(count)
    return {
        "samples": dict(said.most_common()),
        "threads": dict(threads.most_common()),
        "other": other.most_common(5),
    }


def table(args: Any, results: list[dict[str, Any]]) -> None:
    """What each step costs a request on the DuckDB engine: the request threads' CPU, as the
    matrix measured it with no profiler (the least of a cell's rounds), shared out as the ``cpu``
    samples are; the time a request holds its thread, shared out as the ``time`` samples are; and
    how many samples hold the GIL to one on a CPU. The two are not sampled equally well: a step
    that is all Python has about two."""
    best: dict[tuple, dict[str, Any]] = {}
    given = [json.loads(line) for at in args.given for line in at.read_text().splitlines()]
    for row in [*given, *results]:
        if row["part"] == "matrix" and row["server"] == "duckdb":
            key = row["shape"], row["protocol"], row["rows"], row["connections"]
            if key not in best or row["server_cpu_ms"] < best[key]["server_cpu_ms"]:
                best[key] = row
    for (shape, protocol, rows, clients), row in best.items():
        stacks = {k: args.out / f"{shape}-{protocol}-{rows}-{clients}-{k}.raw" for k in KINDS}
        if not all(at.exists() for at in stacks.values()):
            continue
        samples = {k: steps(at.read_text())["samples"] for k, at in stacks.items()}
        whole = {k: sum(taken.values()) for k, taken in samples.items()}
        spent = row["thread_ms"]
        cpu_ms = spent.get("provisa-request", 0.0) + spent["ended"]
        # One connection's request has its thread to itself; of sixteen, four are on one.
        held_ms = row["p50_ms"] if clients == 1 else 4 * 1000 / row["rps"]
        cost = {
            step: {
                "cpu_ms": round(taken / whole["cpu"] * cpu_ms, 2),
                "held_ms": round(samples["time"].get(step, 0) / whole["time"] * held_ms, 2),
                "gil_to_cpu": round(samples["gil"].get(step, 0) / taken, 2),
            }
            for step, taken in samples["cpu"].items()
        }
        cell = {"shape": shape, "protocol": protocol, "rows": rows, "connections": clients}
        whole_ms = {"p50_ms": row["p50_ms"], "server_cpu_ms": row["server_cpu_ms"]}
        off = {k: round(v, 2) for k, v in spent.items() if v >= 0.05 and k != "provisa-request"}
        say(
            "table",
            {**cell, **whole_ms, "request_cpu_ms": cpu_ms, "steps": cost, "off": off},
            results,
        )


def ablation(boot: Any, library: Path, args: Any, results: list[dict[str, Any]]) -> None:
    for shape, protocol, rows in cells(args.only):
        checked(boot, "duckdb", shape, protocol, rows, True)
        asks = {"library": str(library), "threads": list(CLIENTS), "seconds": args.window}
        status, _, said = _post(boot, "/test/driver", asks, {})
        if status != 200:
            raise RuntimeError(f"driver: {status} {said}\n{boot.log_text()[-4000:]}")
        cell = {"shape": shape, "protocol": protocol, "rows": rows}
        say("driver", {**cell, **said}, results)


def lifetime(library: Path, results: list[dict[str, Any]]) -> None:
    """What the driver's connections see and hold, on a database of its own in this process."""
    import duckdb

    def tried(call: Callable[[], Any]) -> str:
        try:
            return f"works: {call()!r}"
        except Exception as error:  # what it says is the finding
            return f"{type(error).__name__}: {str(error)[:300]}"

    unsigned = tried(lambda: Driver(library, duckdb.connect()))
    with tempfile.TemporaryDirectory() as held:
        at = f"{held}/own.duckdb"
        con = duckdb.connect(at, config={"allow_unsigned_extensions": True})
        rust = Driver(library, con, pool=2)
        con.execute("CREATE TABLE made_after AS SELECT 7::BIGINT AS n")
        facts = {
            "an unsigned extension on the product's settings": unsigned,
            "a table made after the LOAD": tried(
                lambda: rust.answer("SELECT n FROM made_after", None)
            ),
            "a catalog attached after the LOAD": tried(
                lambda: (
                    con.execute("ATTACH ':memory:' AS late"),
                    con.execute("CREATE TABLE late.t AS SELECT 8::BIGINT AS n"),
                    rust.answer("SELECT n FROM late.t", None),
                )[-1]
            ),
            "SET SESSION on the Python connection (search_path)": tried(
                lambda: (
                    con.execute("SET SESSION search_path = 'main'"),
                    rust.answer("SELECT current_setting('search_path')::VARCHAR", None),
                )[-1]
            ),
            "a kept prepared read of a table replaced since": tried(
                lambda: rust.kept(
                    "SELECT n FROM made_after",
                    "CREATE OR REPLACE TABLE made_after AS SELECT 9::BIGINT AS n",
                )
            ),
            "the same, its column's type changed": tried(
                lambda: rust.kept(
                    "SELECT n FROM made_after",
                    "CREATE OR REPLACE TABLE made_after AS SELECT 'nine' AS n",
                )
            ),
            "SET GLOBAL TimeZone": tried(
                lambda: (
                    con.execute("SET GLOBAL TimeZone = 'Asia/Tokyo'"),
                    rust.answer("SELECT current_setting('TimeZone')::VARCHAR", None),
                )[-1]
            ),
            "a second LOAD": tried(lambda: con.execute(f"LOAD '{library}'") and "no error"),
        }
        con.close()
        facts["the driver after the Python connection closed"] = tried(
            lambda: rust.answer("SELECT n FROM made_after", None)
        )
        # DuckDB waits, busy, for the closed instance to go, which the driver's connections keep.
        again = threading.Thread(target=lambda: duckdb.connect(at).close(), daemon=True)
        again.start()
        again.join(5)
        facts["the file opened again while the driver holds it"] = (
            "waits for the driver, busy" if again.is_alive() else "opens"
        )
        rust.disconnect()
        again.join(5)
        facts["the same open once the driver let go"] = (
            "still waits" if again.is_alive() else "opens"
        )
    for what, found in facts.items():
        say("lifetime", {"what": what, "found": found}, results)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--window", type=float, default=2.0, help="seconds a step is timed")
    parser.add_argument("--parts", default="matrix,profile,table,driver,lifetime")
    parser.add_argument("--only", nargs="*", default=[], help="shape/protocol/rows")
    parser.add_argument("--given", nargs="*", type=Path, default=[], help="earlier JSON lines")
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    parts = args.parts.split(",")

    import tests.conftest  # noqa: F401  # the test instance's own environment
    from tests import source_login
    from tests.embedded_pg import start_local_postgres

    results: list[dict[str, Any]] = []
    try:
        library = build_driver(args.out) if {"driver", "lifetime"} & set(parts) else None
        if "lifetime" in parts:
            lifetime(library, results)
        if {"matrix", "profile", "native", "driver"} & set(parts):
            with on_cpus(PG_CPUS):
                postgres = start_local_postgres(fdws=True)
            try:
                import psycopg

                with psycopg.connect(postgres.dsn(), autocommit=True) as conn:
                    for statement in source_login.create_statements("provisa"):
                        conn.execute(statement.encode())
                load = Load(args.out, postgres)
                names = list(SERVERS) if "matrix" in parts else ["duckdb"]
                with contextlib.ExitStack() as up:
                    boots = {n: up.enter_context(launched(postgres, n)) for n in names}
                    if "matrix" in parts:
                        matrix(boots, load, args, results)
                    if "profile" in parts:
                        profile(boots["duckdb"], load, args, results)
                    if "native" in parts:
                        native(boots["duckdb"], load, args, results)
                    if "driver" in parts:
                        ablation(boots["duckdb"], library, args, results)
            finally:
                postgres.stop()
        if "table" in parts:
            table(args, results)
    finally:
        (args.out / "results.json").write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
