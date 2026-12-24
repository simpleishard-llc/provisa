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
* ``profile``: py-spy with native frames on the DuckDB server under the same load, all samples and
  then those holding the GIL. Each sample is given to a step (``STEPS``) by its innermost frame that
  names one. A step's cost is its share of the samples times the CPU the matrix measured for the
  worker's Python threads; what DuckDB's own threads used is read from /proc.
* ``driver``: inside the DuckDB server, on the engine's own open database, the statements the server
  itself last ran for each read: the product's call through the Python driver, that call made
  leaner in Python, and a Rust driver bound to the DuckDB library already loaded (``DRIVER``).
* ``lifetime``: what the Rust driver's connections may and may not do beside the Python driver's.

On Linux, from the repository's root, with py-spy on the PATH or in ~/.local/bin and sudo for it::

    .venv/bin/python -m tests.perf.duckdb_engine_reads --out DIR [--rounds 2] [--parts matrix,...]

Every figure is printed as JSON lines and as tables, and kept in DIR/results.json.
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
        4 => write!(out, "{}", *(data as *const i32).add(row)),
        5 | 12 | 31 => write!(out, "{}", *(data as *const i64).add(row)),
        11 => write!(out, "{:016x}", *(data as *const u64).add(row)),
        16 | 19 => write!(out, "{}", *(data as *const i128).add(row)),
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

unsafe fn read(api: &Api, prepared: P, value: Option<i64>, mut out: Option<&mut String>) -> Result<u64, String> {
    if let Some(value) = value { (api.bind_int64)(prepared, 1, value); }
    let mut result = DuckResult { held: [0; 3], pointers: [std::ptr::null_mut(); 3] };
    if (api.execute_prepared)(prepared, &mut result) != 0 {
        let why = text((api.result_error)(&mut result));
        (api.destroy_result)(&mut result);
        return Err(why);
    }
    let columns = (api.column_count)(&mut result);
    let (mut rows, mut failed) = (0, None);
    loop {
        let mut chunk = (api.fetch_chunk)(result);
        if chunk.is_null() { break; }
        let size = (api.data_chunk_get_size)(chunk);
        for column in 0..columns {
            let vector = (api.data_chunk_get_vector)(chunk, column);
            let (data, valid) = ((api.vector_get_data)(vector) as *const u8, (api.vector_get_validity)(vector));
            std::hint::black_box((data, valid));
            let Some(out) = out.as_deref_mut() else { continue };
            let kind = (api.column_type)(&mut result, column);
            for row in 0..size as usize {
                out.push('|');
                if !valid.is_null() && *valid.add(row / 64) >> (row % 64) & 1 == 0 { out.push('~'); }
                else if let Err(why) = cell(out, kind, data, row) { failed = Some(why); }
            }
            out.push('\n');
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
    let mut written = String::new();
    let answer = prepared(&held.api, held.free[0] as P, CStr::from_ptr(sql)).and_then(|mut statement| {
        let rows = read(&held.api, statement, binds.then_some(value), Some(&mut written));
        (held.api.destroy_prepare)(&mut statement);
        rows
    });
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

/// One statement with no answer read, on the driver's first connection: 0, or -1 and why.
#[no_mangle]
pub unsafe extern "C" fn driver_query(sql: *const c_char, why: *mut c_char, room: usize) -> i64 {
    let held = HELD.lock().unwrap();
    let Some(held) = held.as_ref() else { return said("not loaded".into(), why, room) };
    let mut result = DuckResult { held: [0; 3], pointers: [std::ptr::null_mut(); 3] };
    let state = (held.api.query)(held.free[0] as P, sql, &mut result);
    let error = if state != 0 { Some(text((held.api.result_error)(&mut result))) } else { None };
    (held.api.destroy_result)(&mut result);
    match error { Some(text) => said(text, why, room), None => 0 }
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
        for name in ("driver_answer", "driver_run", "driver_query"):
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

    def query(self, sql: str) -> None:
        why = ctypes.create_string_buffer(4096)
        if self._lib.driver_query(sql.encode(), why, ctypes.c_size_t(4096)) != 0:
            raise RuntimeError(why.value.decode())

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


def _application() -> Any:
    """``tests.settled_main`` with this module's routes. The DuckDB runtime's statements are noted
    as they are made ready, and its database may load the unsigned driver."""
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route, Router

    from provisa.core import engine_memory
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    connect, prepared = engine_memory.connect, DuckDBFederationRuntime._prepared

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
                "last": list(_ran)[-1:],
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
        if pa.types.is_boolean(kind):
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
        """A thread's own cursor, set up once; the plain statement."""
        cur = getattr(local, "cur", None)
        if cur is None:
            cur = local.cur = con.cursor()
            cur.execute(LOSSLESS_ARROW)
        return cur.execute(sql, values).to_arrow_table()

    answer = product()
    rows, cells = rust.answer(sql, value)
    assert rows == answer.num_rows and cells == _cells(answer), "the two drivers' answers differ"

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
        "kept cursor, execute": lambda n, s: python(kept, n, s),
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
    return {"sql": sql, "values": values, "rows": rows, "ways": said}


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


def checked(boot: Any, server: str, shape: str, protocol: str, rows: int, python: bool) -> Any:
    """Ask until what should answer the read does, and hold its rows and values to it: the
    answer's data."""
    request = asked(shape, protocol, rows, python)
    by = "engine" if server == "duckdb" else ("neither" if python else "adapter")
    deadline = time.monotonic() + 60
    while True:
        before = seen(boot)
        bodies = [answer(boot, request) for _ in range(5)]
        after = seen(boot)
        did = {k: after[k] - before[k] for k in ("engine", "adapter")}
        if by == "neither" and did == {"engine": 0, "adapter": 0}:
            break
        if by == "adapter" and did == {"engine": 0, "adapter": 5}:
            break
        if by == "engine" and did["adapter"] == 0 and did["engine"] == 5:
            break
        if time.monotonic() > deadline:
            log = "\n".join(boot.log_text().splitlines()[-20:])
            raise RuntimeError(f"{server} {request}: {did}, not by {by}: {after}\n{log}")
        time.sleep(0.5)
    data = bodies[-1]["data"]
    held = next(iter(data.values()))
    held = 1 if isinstance(held, dict) else len(held)
    if held != (1 if shape == "aggregate" else rows):
        raise RuntimeError(f"{server} {request}: {held} rows")
    if "warnings" in bodies[-1].get("extensions", {}):
        raise RuntimeError(f"{server} {request}: {bodies[-1]['extensions']}")
    return data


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
                {"server": server, "pg": family_cpu(self.pg)},
                during,
            )
        if row["errors"] or row["timeouts"]:
            raise RuntimeError(f"{request} at {clients}: {row}")
        row["load"] = os.getloadavg()[0]
        if threads:
            python = {int(t) for t in seen(boot)["threads"]}
            before, after = threads
            parts: dict[str, float] = collections.Counter()
            for tid, (name, cpu) in after.items():
                kind = "Python's" if tid in python else f"native: {name}"
                parts[kind] += cpu - before.get(tid, (name, 0.0))[1]
            row["thread_ms"] = {k: v * 1000 / row["requests"] for k, v in parts.items() if v > 0}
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
                data[server, python] = checked(boot, server, shape, protocol, rows, python)
                request = asked(shape, protocol, rows, python)
                cell = {
                    "round": number,
                    "server": server,
                    "by": "python" if python else "adapter",
                    "shape": shape,
                    "protocol": protocol,
                    "rows": rows,
                }
                if number == 0:
                    cell["phases"] = phases(boot, request)
                for clients in CLIENTS:
                    row = load.step(boot, request, clients, args.window)
                    keep = ("connections", "rps", "p50_ms", "p99_ms", "requests", "load")
                    held = {k: row[k] for k in keep}
                    cpu = {f"{k}_cpu_ms": v for k, v in row["cpu_ms_per_request"].items()}
                    say(
                        "matrix",
                        {**cell, **held, **cpu, "thread_ms": row.get("thread_ms")},
                        results,
                    )
            if any(d != next(iter(data.values())) for d in data.values()):
                raise RuntimeError(f"{shape}/{protocol}/{rows}: the servers' answers differ")


def py_spy() -> str:
    found = shutil.which("py-spy") or str(Path.home() / ".local/bin/py-spy")
    if not Path(found).exists():
        raise RuntimeError("py-spy is not installed")
    return found


def profile(boot: Any, load: Load, args: Any, results: list[dict[str, Any]]) -> None:
    """Raw stacks kept in the output directory, one file a cell; sorted into steps by ``steps``."""
    pid = boot.worker_pids()[0]
    for shape, protocol, rows in cells(args.only):
        checked(boot, "duckdb", shape, protocol, rows, True)
        request = asked(shape, protocol, rows, True)
        for clients in CLIENTS:
            for kind, flags in (("cpu", ["--native"]), ("gil", ["--gil"])):
                out = args.out / f"{shape}-{protocol}-{rows}-{clients}-{kind}.raw"
                seconds = max(4, round(args.window * 2))
                command = ["sudo", "-n", py_spy(), "record", "--pid", str(pid), *flags]
                command += ["--rate", "250", "--duration", str(seconds), "--nonblocking"]
                command += ["--threads", "--format", "raw", "--output", str(out)]
                spy: list[subprocess.Popen] = []

                def begin() -> None:
                    time.sleep(1.0)
                    spy.append(
                        subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                    )

                threading.Thread(target=begin).start()
                load.step(boot, request, clients, seconds + 5)
                _, why = spy[0].communicate(timeout=60)
                if spy[0].returncode != 0:
                    raise RuntimeError(f"py-spy: {why.decode()[-2000:]}")
                cell = {"shape": shape, "protocol": protocol, "rows": rows, "connections": clients}
                say("profile", {**cell, "kind": kind, **steps(out.read_text())}, results)


#: Each step and what names it in a sample's innermost frames. The first match from the innermost
#: frame out is the sample's step.
STEPS: list[tuple[str, str]] = []


def steps(raw: str) -> dict[str, Any]:
    said: collections.Counter[str] = collections.Counter()
    other: collections.Counter[str] = collections.Counter()
    for line in raw.splitlines():
        stack, _, count = line.rpartition(" ")
        frames = stack.split(";")
        for frame in reversed(frames):
            step = next((name for name, named in STEPS if re.search(named, frame)), None)
            if step is not None:
                said[step] += int(count)
                break
        else:
            said["other"] += int(count)
            other[" < ".join(frames[-3:][::-1])[:200]] += int(count)
    total = sum(said.values())
    return {
        "samples": total,
        "share": {k: round(v / total, 4) for k, v in said.most_common()} if total else {},
        "other": other.most_common(5),
    }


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
    parser.add_argument("--parts", default="matrix,profile,driver,lifetime")
    parser.add_argument("--only", nargs="*", default=[], help="shape/protocol/rows")
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    parts = args.parts.split(",")

    import tests.conftest  # noqa: F401  # the test instance's own environment
    from tests import source_login
    from tests.embedded_pg import start_local_postgres

    results: list[dict[str, Any]] = []
    try:
        library = build_driver(args.out)
        if "lifetime" in parts:
            lifetime(library, results)
        if {"matrix", "profile", "driver"} & set(parts):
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
                    if "driver" in parts:
                        ablation(boots["duckdb"], library, args, results)
            finally:
                postgres.stop()
    finally:
        (args.out / "results.json").write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
