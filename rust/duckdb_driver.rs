// REQ-2404 (amended 2026-12-24, DUCKDB'S OWN CALL MAY BE MADE IN RUST TOO): the DuckDB engine's
// kept reads, run by Rust on the engine's own open database.
//
// A DuckDB C extension in one file with no crate: `rustc --crate-type cdylib` builds it, and
// packaging/duckdb-ext/driver_extension.py appends the metadata and the signature DuckDB's LOAD
// checks. Every DuckDB function it calls is taken from the table DuckDB hands an extension as it
// loads it (`access.get_api`), so they are the running library's own on every platform and no
// second DuckDB is ever linked or opened.
//
// The database is lent for the length of the LOAD alone, so the pool's connections are opened
// there, as many as the macro `provisa_driver_pool` says (provisa/federation/duckdb_driver.py
// makes it before the LOAD and drops it after). The functions exported below are called from there
// through ctypes, which holds no GIL while they run.
//
// A connection keeps the statements it has prepared. Its result is streamed: one chunk of DuckDB's
// is an Arrow array, made as the reader asks for it, so memory stays at one chunk (REQ-2404,
// THE KEPT PATH STREAMS).
//
// No Rust panic crosses into C: each exported function catches its own (`guarded`).

use std::collections::HashMap;
use std::ffi::{c_char, c_int, c_void, CStr, CString};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::ptr::null_mut;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};

type P = *mut c_void;

/// The version of DuckDB's C API the table is asked for: the first with every slot used here
/// stable. The extension's metadata names the same (driver_extension.API_VERSION).
const API_VERSION: &CStr = c"v1.5.6";

/// Statements a connection keeps prepared; past it the least recently run is let go.
const KEPT_STATEMENTS: usize = 64;

#[repr(C)]
pub struct Access {
    set_error: unsafe extern "C" fn(P, *const c_char),
    get_database: unsafe extern "C" fn(P) -> *mut P,
    get_api: unsafe extern "C" fn(P, *const c_char) -> *const P,
}

/// duckdb_result, which the C API passes by value.
#[repr(C)]
#[derive(Clone, Copy)]
struct DuckResult {
    counts: [u64; 3],
    pointers: [P; 3],
}

impl DuckResult {
    const EMPTY: DuckResult = DuckResult { counts: [0; 3], pointers: [null_mut(); 3] };
}

/// The Arrow C data interface's structures; the layouts are the interface's own.
#[repr(C)]
pub struct ArrowSchema {
    pointers: [P; 3],
    counts: [i64; 2],
    children: [P; 2],
    release: Option<unsafe extern "C" fn(*mut ArrowSchema)>,
    private_data: P,
}

#[repr(C)]
pub struct ArrowArray {
    counts: [i64; 5],
    pointers: [P; 3],
    release: Option<unsafe extern "C" fn(*mut ArrowArray)>,
    private_data: P,
}

#[repr(C)]
pub struct ArrowArrayStream {
    get_schema: Option<unsafe extern "C" fn(*mut ArrowArrayStream, *mut ArrowSchema) -> c_int>,
    get_next: Option<unsafe extern "C" fn(*mut ArrowArrayStream, *mut ArrowArray) -> c_int>,
    get_last_error: Option<unsafe extern "C" fn(*mut ArrowArrayStream) -> *const c_char>,
    release: Option<unsafe extern "C" fn(*mut ArrowArrayStream)>,
    private_data: P,
}

const EIO: c_int = 5;

macro_rules! api {
    ($($slot:literal $name:ident: fn($($arg:ty),*) $(-> $ret:ty)?;)*) => {
        #[derive(Clone, Copy)]
        struct Api { $($name: unsafe extern "C" fn($($arg),*) $(-> $ret)?,)* }

        impl Api {
            /// The functions used here, each by its place in `duckdb_ext_api_v1`
            /// (duckdb_extension.h), whose order the C API's stability promise fixes.
            unsafe fn of(table: *const P) -> Api {
                Api { $($name: std::mem::transmute::<P, unsafe extern "C" fn($($arg),*) $(-> $ret)?>(
                    *table.add($slot)
                ),)* }
            }
        }
    };
}

api! {
    3 connect: fn(P, *mut P) -> c_int;
    4 interrupt: fn(P);
    6 disconnect: fn(*mut P);
    13 query: fn(P, *const c_char, *mut DuckResult) -> c_int;
    14 destroy_result: fn(*mut DuckResult);
    15 column_name: fn(*mut DuckResult, u64) -> *const c_char;
    18 column_logical_type: fn(*mut DuckResult, u64) -> P;
    19 column_count: fn(*mut DuckResult) -> u64;
    21 result_error: fn(*mut DuckResult) -> *const c_char;
    46 prepare: fn(P, *const c_char, *mut P) -> c_int;
    47 destroy_prepare: fn(*mut P);
    48 prepare_error: fn(P) -> *const c_char;
    53 clear_bindings: fn(P) -> c_int;
    55 bind_value: fn(P, u64, P) -> c_int;
    92 destroy_value: fn(*mut P);
    94 create_varchar_length: fn(*const c_char, u64) -> P;
    95 create_bool: fn(bool) -> P;
    100 create_int32: fn(i32) -> P;
    103 create_int64: fn(i64) -> P;
    107 create_double: fn(f64) -> P;
    150 create_null_value: fn() -> P;
    184 destroy_logical_type: fn(*mut P);
    187 destroy_data_chunk: fn(*mut P);
    306 fetch_chunk: fn(DuckResult) -> P;
    387 execute_prepared_streaming: fn(P, *mut DuckResult) -> c_int;
    411 to_arrow_schema: fn(P, *mut P, *mut *const c_char, u64, *mut ArrowSchema) -> P;
    412 data_chunk_to_arrow: fn(P, P, *mut ArrowArray) -> P;
    469 destroy_error_data: fn(*mut P);
    471 error_data_message: fn(P) -> *const c_char;
    472 error_data_has_error: fn(P) -> bool;
    505 destroy_arrow_options: fn(*mut P);
    510 result_get_arrow_options: fn(*mut DuckResult) -> P;
}

/// What a call answers: `run`'s own outcomes, and any other function's success or panic.
const DONE: c_int = 0;
const NOT_PREPARED: c_int = 1;
const FAILED: c_int = 2;
const PANICKED: c_int = 3;

fn guarded<T>(panicked: T, run: impl FnOnce() -> T) -> T {
    catch_unwind(AssertUnwindSafe(run)).unwrap_or(panicked)
}

/// A lock whose holder panicked is taken all the same: what it guards is only handles, each whole.
fn locked<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

unsafe fn text(at: *const c_char) -> String {
    if at.is_null() { String::new() } else { CStr::from_ptr(at).to_string_lossy().into_owned() }
}

/// A value as Python hands it over: `number` holds an integer's bits, a double's or a truth's.
#[repr(C)]
pub struct Value {
    kind: c_int,
    number: i64,
    text: *const c_char,
    length: u64,
}

struct Kept {
    prepared: P,
    last_run: u64,
}

/// The result being read, with what turns its chunks into Arrow.
struct Running {
    result: DuckResult,
    options: P,
    /// The first chunk, fetched by the run: null once handed on.
    first: P,
    ended: bool,
}

impl Running {
    /// The next chunk, null at the end of the rows; or the error met on the way to it (an
    /// interrupt's too), which DuckDB tells as an end as well.
    unsafe fn chunk(&mut self, api: &Api) -> Result<P, String> {
        if self.ended || !self.first.is_null() {
            return Ok(std::mem::replace(&mut self.first, null_mut()));
        }
        let chunk = (api.fetch_chunk)(self.result);
        if chunk.is_null() {
            let why = (api.result_error)(&mut self.result);
            if !why.is_null() {
                return Err(text(why));
            }
            self.ended = true;
        }
        Ok(chunk)
    }
}

/// What only the thread running a statement on the connection touches, or the one ending it.
struct Work {
    connection: P,
    statements: HashMap<Vec<u8>, Kept>,
    runs: u64,
    /// The pool's `forgets` when `statements` were last let go.
    forgot: u64,
    running: Option<Running>,
}

/// The loan of a connection, held apart from its `Work`, which a run in progress holds.
struct Loan {
    /// Counts the loans: an interrupt or a read of an earlier loan finds another number and does
    /// nothing, so a cancel that comes late never ends the next request's statement.
    number: u64,
    lent: bool,
    /// The connection, null once closed.
    connection: P,
}

struct Slot {
    loan: Mutex<Loan>,
    work: Mutex<Work>,
}

// The handles are DuckDB's, used by one thread at a time under the locks above; an interrupt is
// the one call DuckDB takes from another thread.
unsafe impl Send for Slot {}
unsafe impl Sync for Slot {}

pub struct Pool {
    api: Api,
    slots: Vec<Slot>,
    free: Mutex<Free>,
    forgets: AtomicU64,
}

struct Free {
    slots: Vec<usize>,
    closed: bool,
}

/// The pool the last LOAD opened, until it is taken.
static OPENED: Mutex<Option<Arc<Pool>>> = Mutex::new(None);

impl Work {
    unsafe fn let_go(&mut self, api: &Api) {
        for (_, mut kept) in self.statements.drain() {
            (api.destroy_prepare)(&mut kept.prepared);
        }
    }

    unsafe fn end_result(&mut self, api: &Api) {
        if let Some(mut running) = self.running.take() {
            (api.destroy_data_chunk)(&mut running.first);
            (api.destroy_arrow_options)(&mut running.options);
            (api.destroy_result)(&mut running.result);
        }
    }

    /// The statement of `sql`, prepared once. An error is DuckDB's refusal to prepare it.
    unsafe fn prepared(&mut self, api: &Api, sql: &CStr) -> Result<P, String> {
        self.runs += 1;
        if let Some(kept) = self.statements.get_mut(sql.to_bytes()) {
            kept.last_run = self.runs;
            return Ok(kept.prepared);
        }
        let mut prepared = null_mut();
        if (api.prepare)(self.connection, sql.as_ptr(), &mut prepared) != 0 {
            let why = text((api.prepare_error)(prepared));
            (api.destroy_prepare)(&mut prepared);
            return Err(why);
        }
        if self.statements.len() >= KEPT_STATEMENTS {
            let oldest = self.statements.iter().min_by_key(|(_, kept)| kept.last_run);
            if let Some(oldest) = oldest.map(|(sql, _)| sql.clone()) {
                if let Some(mut kept) = self.statements.remove(&oldest) {
                    (api.destroy_prepare)(&mut kept.prepared);
                }
            }
        }
        self.statements.insert(sql.to_bytes().to_vec(), Kept { prepared, last_run: self.runs });
        Ok(prepared)
    }
}

unsafe fn made(api: &Api, value: &Value) -> Option<P> {
    Some(match value.kind {
        0 => (api.create_null_value)(),
        1 => (api.create_bool)(value.number != 0),
        2 => (api.create_int32)(value.number as i32),
        3 => (api.create_int64)(value.number),
        4 => (api.create_double)(f64::from_bits(value.number as u64)),
        5 => (api.create_varchar_length)(value.text, value.length),
        _ => return None,
    })
}

/// The error of a failed Arrow conversion, taken from DuckDB's handle; None where it succeeded.
unsafe fn refused(api: &Api, mut data: P) -> Option<String> {
    if data.is_null() {
        return None;
    }
    let why = (api.error_data_has_error)(data).then(|| text((api.error_data_message)(data)));
    (api.destroy_error_data)(&mut data);
    why
}

impl Pool {
    /// Runs `sql` on the lent connection: the outcome, and DuckDB's error.
    unsafe fn run(&self, slot: &Slot, sql: &CStr, values: &[Value]) -> (c_int, String) {
        let mut work = locked(&slot.work);
        let kept = work.statements.contains_key(sql.to_bytes());
        let answered = work.run(&self.api, sql, values);
        if !kept || answered.0 != FAILED || answered.1.starts_with(INTERRUPTED) {
            return answered;
        }
        // What the statement read when it was prepared may be gone since (a source's table dropped
        // or altered): it is prepared anew, as the Python driver prepares each run, and what that
        // answers is the answer. No row of the failed run was handed on.
        if let Some(mut stale) = work.statements.remove(sql.to_bytes()) {
            (self.api.destroy_prepare)(&mut stale.prepared);
        }
        work.run(&self.api, sql, values)
    }
}

/// How DuckDB's error of an interrupted statement begins.
const INTERRUPTED: &str = "INTERRUPT Error";

impl Work {
    /// Runs `sql`: the outcome, and DuckDB's error.
    unsafe fn run(&mut self, api: &Api, sql: &CStr, values: &[Value]) -> (c_int, String) {
        self.end_result(api);
        let statement = match self.prepared(api, sql) {
            Ok(statement) => statement,
            Err(why) => return (NOT_PREPARED, why),
        };
        (api.clear_bindings)(statement);
        for (at, value) in values.iter().enumerate() {
            let Some(mut held) = made(api, value) else {
                return (NOT_PREPARED, format!("a value of kind {}", value.kind));
            };
            let bound = (api.bind_value)(statement, at as u64 + 1, held);
            (api.destroy_value)(&mut held);
            if bound != 0 {
                return (NOT_PREPARED, text((api.prepare_error)(statement)));
            }
        }
        let mut result = DuckResult::EMPTY;
        if (api.execute_prepared_streaming)(statement, &mut result) != 0 {
            let failure = (FAILED, text((api.result_error)(&mut result)));
            (api.destroy_result)(&mut result);
            return failure;
        }
        let options = (api.result_get_arrow_options)(&mut result);
        let running = self.running.insert(Running { result, options, first: null_mut(), ended: false });
        // The statement has begun, and does its work as its rows are asked for: the first are asked
        // for here, as the Python driver's reader does, so what goes wrong before any row is this
        // call's to tell and the request's deadline ends it here.
        match running.chunk(api) {
            Ok(first) => {
                running.first = first;
                (DONE, String::new())
            }
            Err(why) => {
                self.end_result(api);
                (FAILED, why)
            }
        }
    }
}

/// A result's Arrow stream: the loan it was made under, and its last error.
struct Reading {
    pool: Arc<Pool>,
    slot: usize,
    loan: u64,
    error: CString,
}

impl Reading {
    /// Runs `read` on the loan's result, or answers why there is none.
    unsafe fn with(&mut self, read: impl FnOnce(&Api, &mut Running) -> Result<(), String>) -> c_int {
        let slot = &self.pool.slots[self.slot];
        let mut work = locked(&slot.work);
        let ours = {
            let loan = locked(&slot.loan);
            loan.lent && loan.number == self.loan
        };
        let answer = match work.running.as_mut().filter(|_| ours) {
            Some(running) => read(&self.pool.api, running),
            None => Err("the result was closed".into()),
        };
        match answer {
            Ok(()) => 0,
            Err(why) => {
                self.error = CString::new(why.replace('\0', " ")).unwrap_or_default();
                EIO
            }
        }
    }
}

unsafe extern "C" fn stream_schema(stream: *mut ArrowArrayStream, out: *mut ArrowSchema) -> c_int {
    guarded(EIO, || {
        (*out).release = None;
        let reading = &mut *((*stream).private_data as *mut Reading);
        reading.with(|api, running| {
            let count = (api.column_count)(&mut running.result);
            let mut types: Vec<P> =
                (0..count).map(|at| (api.column_logical_type)(&mut running.result, at)).collect();
            let mut names: Vec<*const c_char> =
                (0..count).map(|at| (api.column_name)(&mut running.result, at)).collect();
            let told = (api.to_arrow_schema)(running.options, types.as_mut_ptr(), names.as_mut_ptr(), count, out);
            for kind in &mut types {
                (api.destroy_logical_type)(kind);
            }
            refused(api, told).map_or(Ok(()), Err)
        })
    })
}

unsafe extern "C" fn stream_next(stream: *mut ArrowArrayStream, out: *mut ArrowArray) -> c_int {
    guarded(EIO, || {
        (*out).release = None; // the interface's end of the stream, unless an array follows
        let reading = &mut *((*stream).private_data as *mut Reading);
        reading.with(|api, running| {
            let mut chunk = running.chunk(api)?;
            if chunk.is_null() {
                return Ok(());
            }
            let told = (api.data_chunk_to_arrow)(running.options, chunk, out);
            (api.destroy_data_chunk)(&mut chunk);
            refused(api, told).map_or(Ok(()), Err)
        })
    })
}

unsafe extern "C" fn stream_error(stream: *mut ArrowArrayStream) -> *const c_char {
    (*((*stream).private_data as *const Reading)).error.as_ptr()
}

unsafe extern "C" fn stream_release(stream: *mut ArrowArrayStream) {
    guarded((), || {
        // The result itself ends with the loan (`provisa_driver_give_back`).
        drop(Box::from_raw((*stream).private_data as *mut Reading));
        (*stream).private_data = null_mut();
        (*stream).release = None;
    })
}

// -- what LOAD calls -------------------------------------------------------------------------------

/// How many connections the LOAD is asked for: 0 where nobody made the macro (an install's own check
/// that the extension loads).
const POOL_SIZE: &CStr = c"SELECT coalesce(max(macro_definition::INTEGER), 0)::INTEGER FROM duckdb_functions() WHERE function_name = 'provisa_driver_pool'";

unsafe fn pool_size(api: &Api, connection: P) -> Result<i64, String> {
    let mut result = DuckResult::EMPTY;
    let state = (api.query)(connection, POOL_SIZE.as_ptr(), &mut result);
    let size = if state != 0 {
        Err(text((api.result_error)(&mut result)))
    } else {
        let mut options = (api.result_get_arrow_options)(&mut result);
        let mut chunk = (api.fetch_chunk)(result);
        let mut array = ArrowArray { counts: [0; 5], pointers: [null_mut(); 3], release: None, private_data: null_mut() };
        let told = refused(api, (api.data_chunk_to_arrow)(options, chunk, &mut array));
        let size = match (told, array.release) {
            (None, Some(release)) => {
                // One column of one 32-bit integer: the array's first child, its second buffer.
                let child = &**(array.pointers[1] as *const *const ArrowArray);
                let size = **(child.pointers[0] as *const *const i32).add(1);
                release(&mut array);
                Ok(size as i64)
            }
            (why, _) => Err(why.unwrap_or_default()),
        };
        (api.destroy_data_chunk)(&mut chunk);
        (api.destroy_arrow_options)(&mut options);
        size
    };
    (api.destroy_result)(&mut result);
    size
}

unsafe fn opened(api: Api, database: P) -> Result<Pool, String> {
    let connect = || {
        let mut connection = null_mut();
        if (api.connect)(database, &mut connection) != 0 {
            return Err("DuckDB opened no connection for provisa_driver".to_string());
        }
        Ok(connection)
    };
    let mut asking = connect()?;
    let size = pool_size(&api, asking);
    (api.disconnect)(&mut asking);
    let mut connections = Vec::new();
    let open = || -> Result<(), String> {
        for _ in 0..size? {
            connections.push(connect()?);
        }
        Ok(())
    };
    if let Err(why) = open() {
        for connection in &mut connections {
            (api.disconnect)(connection);
        }
        return Err(why);
    }
    let slots: Vec<Slot> = connections
        .into_iter()
        .map(|connection| Slot {
            loan: Mutex::new(Loan { number: 0, lent: false, connection }),
            work: Mutex::new(Work { connection, statements: HashMap::new(), runs: 0, forgot: 0, running: None }),
        })
        .collect();
    let free = Mutex::new(Free { slots: (0..slots.len()).collect(), closed: false });
    Ok(Pool { api, slots, free, forgets: AtomicU64::new(0) })
}

/// The entry point DuckDB's LOAD calls, by the extension's name.
///
/// # Safety
/// `info` and `access` are DuckDB's, for the length of the call.
#[no_mangle]
pub unsafe extern "C" fn provisa_driver_init_c_api(info: P, access: *mut Access) -> bool {
    guarded(false, || {
        let table = ((*access).get_api)(info, API_VERSION.as_ptr());
        if table.is_null() {
            return false; // DuckDB has recorded why: it does not offer this version
        }
        let database = ((*access).get_database)(info);
        if database.is_null() {
            return false; // recorded as well
        }
        match opened(Api::of(table), *database) {
            Ok(pool) => {
                *locked(&OPENED) = Some(Arc::new(pool));
                true
            }
            Err(why) => {
                let why = CString::new(why.replace('\0', " ")).unwrap_or_default();
                ((*access).set_error)(info, why.as_ptr());
                false
            }
        }
    })
}

// -- what duckdb_driver.py calls -------------------------------------------------------------------

/// The pool the last LOAD opened, once; null where none was. The caller holds one lock over the
/// LOAD and this, so the pool is its own database's. It is never freed: a cancel may come for a
/// closed engine's read, and a closed pool holds a few hundred bytes a connection.
#[no_mangle]
pub extern "C" fn provisa_driver_take() -> *const Pool {
    guarded(std::ptr::null(), || locked(&OPENED).take().map_or(std::ptr::null(), Arc::into_raw))
}


/// A loan as Python holds it: the connection's place in the pool and the loan's number, 0 for none.
#[repr(C)]
pub struct Lent {
    at: i64,
    number: u64,
}

/// Lends a connection, written to `lent`; false where every one is lent or the pool is closed.
///
/// # Safety
/// `pool` came from `provisa_driver_take`; `lent` is the caller's.
#[no_mangle]
pub unsafe extern "C" fn provisa_driver_lend(pool: *const Pool, lent: *mut Lent) -> bool {
    guarded(false, || {
        let pool = &*pool;
        let Some(at) = locked(&pool.free).slots.pop() else { return false };
        let mut loan = locked(&pool.slots[at].loan);
        loan.number += 1;
        loan.lent = true;
        *lent = Lent { at: at as i64, number: loan.number };
        true
    })
}

/// Runs `sql` with `values` on the lent connection `at`: DONE with the result's stream in `out`;
/// NOT_PREPARED where DuckDB would not prepare or bind it, having run nothing; FAILED where it
/// failed before its first rows. The error's text is in `why`, for `provisa_driver_free`.
///
/// # Safety
/// `pool` and `at` are those of a loan not yet given back; `sql` is NUL-terminated, `values` holds
/// `count`, and the rest are the caller's to write to.
#[no_mangle]
pub unsafe extern "C" fn provisa_driver_run(
    pool: *const Pool, at: i64, number: u64, sql: *const c_char, values: *const Value, count: u64,
    out: *mut ArrowArrayStream, why: *mut *mut c_char,
) -> c_int {
    guarded(PANICKED, || {
        let held = &*pool;
        let values = if count == 0 { &[] } else { std::slice::from_raw_parts(values, count as usize) };
        let (outcome, told) = held.run(&held.slots[at as usize], CStr::from_ptr(sql), values);
        if outcome == DONE {
            Arc::increment_strong_count(pool);
            let reading = Reading { pool: Arc::from_raw(pool), slot: at as usize, loan: number, error: CString::default() };
            *out = ArrowArrayStream {
                get_schema: Some(stream_schema),
                get_next: Some(stream_next),
                get_last_error: Some(stream_error),
                release: Some(stream_release),
                private_data: Box::into_raw(Box::new(reading)) as P,
            };
        } else {
            *why = CString::new(told.replace('\0', " ")).unwrap_or_default().into_raw();
        }
        outcome
    })
}

/// # Safety
/// `why` came from `provisa_driver_run`, once.
#[no_mangle]
pub unsafe extern "C" fn provisa_driver_free(why: *mut c_char) {
    guarded((), || drop(CString::from_raw(why)))
}

/// Interrupts what the loan `number` of the connection `at` is running, from any thread; nothing
/// once the loan was given back.
///
/// # Safety
/// `pool` came from `provisa_driver_take`, and `at` from a loan of it.
#[no_mangle]
pub unsafe extern "C" fn provisa_driver_interrupt(pool: *const Pool, at: i64, number: u64) {
    guarded((), || {
        let pool = &*pool;
        let loan = locked(&pool.slots[at as usize].loan);
        if loan.lent && loan.number == number && !loan.connection.is_null() {
            (pool.api.interrupt)(loan.connection);
        }
    })
}

/// Ends the loan `number` of the connection `at`, with its result; nothing the second time.
///
/// # Safety
/// As `provisa_driver_interrupt`.
#[no_mangle]
pub unsafe extern "C" fn provisa_driver_give_back(pool: *const Pool, at: i64, number: u64) {
    guarded((), || {
        let pool = &*pool;
        let slot = &pool.slots[at as usize];
        {
            let mut loan = locked(&slot.loan);
            if !loan.lent || loan.number != number {
                return;
            }
            loan.lent = false; // no interrupt reaches it from here on
        }
        let mut work = locked(&slot.work);
        work.end_result(&pool.api);
        let mut free = locked(&pool.free);
        if free.closed {
            pool.close(slot, &mut work);
            return;
        }
        // Read under `free`'s lock, which `provisa_driver_forget` holds as it counts.
        let forgets = pool.forgets.load(Ordering::Relaxed);
        if work.forgot != forgets {
            work.let_go(&pool.api);
            work.forgot = forgets;
        }
        free.slots.push(at as usize);
    })
}

impl Pool {
    unsafe fn close(&self, slot: &Slot, work: &mut Work) {
        work.let_go(&self.api);
        let mut loan = locked(&slot.loan);
        if !loan.connection.is_null() {
            (self.api.disconnect)(&mut loan.connection);
            loan.connection = null_mut();
            work.connection = null_mut();
        }
    }
}

/// Lets go of every kept statement: an idle connection's now, a lent one's as it is given back.
/// A database is detached only after this, so that no statement kept holds on to it.
///
/// # Safety
/// `pool` came from `provisa_driver_take`.
#[no_mangle]
pub unsafe extern "C" fn provisa_driver_forget(pool: *const Pool) {
    guarded((), || {
        let pool = &*pool;
        let free = locked(&pool.free);
        let forgets = pool.forgets.fetch_add(1, Ordering::Relaxed) + 1;
        for &at in &free.slots {
            let mut work = locked(&pool.slots[at].work);
            work.let_go(&pool.api);
            work.forgot = forgets;
        }
    })
}

/// Closes the pool: an idle connection now, a lent one as it is given back, and none is lent
/// again. How many are still lent.
///
/// # Safety
/// `pool` came from `provisa_driver_take`.
#[no_mangle]
pub unsafe extern "C" fn provisa_driver_close(pool: *const Pool) -> u64 {
    guarded(0, || {
        let pool = &*pool;
        let mut free = locked(&pool.free);
        free.closed = true;
        for at in std::mem::take(&mut free.slots) {
            let slot = &pool.slots[at];
            pool.close(slot, &mut locked(&slot.work));
        }
        pool.slots.iter().filter(|slot| !locked(&slot.loan).connection.is_null()).count() as u64
    })
}
