// The libpq psycopg loaded in this process, by its own functions. psycopg_binary bundles one and
// psycopg2 may load another beside it: the file is named by the driver, taken from the images
// already loaded, and never loaded a second time (a result is read and cleared by the libpq that
// made it). The encoders' raw reader (rust/encoders/json/src/pgraw.rs) uses the same table.

use std::ffi::{c_char, c_int, c_void, CString};
use std::sync::OnceLock;

/// A `PGconn`, `PGresult` or `PGcancel`, opaque here as in libpq's header.
pub type Opaque = *mut c_void;

/// `ExecStatusType`: the values this crate tells apart.
pub mod status {
    use std::ffi::c_int;
    pub const EMPTY_QUERY: c_int = 0;
    pub const COMMAND_OK: c_int = 1;
    pub const TUPLES_OK: c_int = 2;
    pub const COPY_OUT: c_int = 3;
    pub const COPY_IN: c_int = 4;
    pub const COPY_BOTH: c_int = 8;
    pub const TUPLES_CHUNK: c_int = 12;
}

/// `PG_DIAG_SQLSTATE`.
pub const SQLSTATE: c_int = b'C' as c_int;

macro_rules! libpq {
    ($($field:ident = $symbol:literal : fn($($arg:ty),*) $(-> $ret:ty)?;)*) => {
        /// libpq's functions, each with the type its header gives it.
        pub struct Libpq {
            $(pub $field: unsafe extern "C" fn($($arg),*) $(-> $ret)?,)*
        }

        /// Takes every function from the image at `path`, which must already be loaded.
        fn take(path: &str) -> Result<Libpq, String> {
            let image = loaded(path)?;
            // SAFETY: each symbol is libpq's own, and its type is the one libpq-fe.h declares.
            Ok(Libpq { $($field: unsafe { std::mem::transmute::<*mut c_void, _>(symbol(image, $symbol)?) },)* })
        }

        /// A table no libpq is behind, for a test to set the functions it calls: each of the
        /// others aborts the test process.
        #[cfg(test)]
        pub(crate) fn unloaded() -> Libpq {
            unsafe extern "C" fn never() {
                std::process::abort()
            }
            // SAFETY: `never` takes no argument and returns nothing, and is only reached by a test
            // that calls a function it did not set, which aborts.
            Libpq { $($field: unsafe { std::mem::transmute::<unsafe extern "C" fn(), _>(never as unsafe extern "C" fn()) },)* }
        }
    };
}

libpq! {
    ntuples = "PQntuples": fn(*const c_void) -> c_int;
    nfields = "PQnfields": fn(*const c_void) -> c_int;
    ftype = "PQftype": fn(*const c_void, c_int) -> u32;
    fformat = "PQfformat": fn(*const c_void, c_int) -> c_int;
    getisnull = "PQgetisnull": fn(*const c_void, c_int, c_int) -> c_int;
    getvalue = "PQgetvalue": fn(*const c_void, c_int, c_int) -> *const c_char;
    getlength = "PQgetlength": fn(*const c_void, c_int, c_int) -> c_int;
    result_status = "PQresultStatus": fn(*const c_void) -> c_int;
    result_error_message = "PQresultErrorMessage": fn(*const c_void) -> *const c_char;
    result_error_field = "PQresultErrorField": fn(*const c_void, c_int) -> *const c_char;
    command_status = "PQcmdStatus": fn(*const c_void) -> *const c_char;
    clear = "PQclear": fn(Opaque);
    send_query = "PQsendQuery": fn(Opaque, *const c_char) -> c_int;
    send_query_params = "PQsendQueryParams":
        fn(Opaque, *const c_char, c_int, *const u32, *const *const c_char, *const c_int, *const c_int, c_int) -> c_int;
    send_prepare = "PQsendPrepare": fn(Opaque, *const c_char, *const c_char, c_int, *const u32) -> c_int;
    send_query_prepared = "PQsendQueryPrepared":
        fn(Opaque, *const c_char, c_int, *const *const c_char, *const c_int, *const c_int, c_int) -> c_int;
    set_chunked_rows_mode = "PQsetChunkedRowsMode": fn(Opaque, c_int) -> c_int;
    send_close_prepared = "PQsendClosePrepared": fn(Opaque, *const c_char) -> c_int;
    flush = "PQflush": fn(Opaque) -> c_int;
    consume_input = "PQconsumeInput": fn(Opaque) -> c_int;
    is_busy = "PQisBusy": fn(Opaque) -> c_int;
    get_result = "PQgetResult": fn(Opaque) -> Opaque;
    socket = "PQsocket": fn(*const c_void) -> c_int;
    error_message = "PQerrorMessage": fn(*const c_void) -> *const c_char;
    get_cancel = "PQgetCancel": fn(Opaque) -> Opaque;
    cancel = "PQcancel": fn(Opaque, *mut c_char, c_int) -> c_int;
    free_cancel = "PQfreeCancel": fn(Opaque);
}

static LIBPQ: OnceLock<Libpq> = OnceLock::new();

/// Take psycopg's libpq, the file at `path` psycopg loaded. Once per process: a later call finds
/// it taken.
pub fn prepare(path: &str) -> Result<&'static Libpq, String> {
    if let Some(pq) = LIBPQ.get() {
        return Ok(pq);
    }
    let pq = take(path)?;
    Ok(LIBPQ.get_or_init(|| pq))
}

/// The libpq `prepare` took.
pub fn libpq() -> Result<&'static Libpq, String> {
    LIBPQ
        .get()
        .ok_or_else(|| "psycopg's libpq is not taken yet (provisa._encoders.json.prepare_pg)".into())
}

/// A handle on the image at `path`, which must already be loaded (never a second copy of it).
#[cfg(unix)]
fn loaded(path: &str) -> Result<*mut c_void, String> {
    let c = CString::new(path).map_err(|_| "a path with a NUL".to_string())?;
    // SAFETY: RTLD_NOLOAD only looks the image up; it loads nothing.
    let image = unsafe { libc::dlopen(c.as_ptr(), libc::RTLD_NOW | libc::RTLD_NOLOAD) };
    found(image, path)
}

#[cfg(unix)]
fn symbol(image: *mut c_void, name: &str) -> Result<*mut c_void, String> {
    let c = CString::new(name).expect("a symbol name");
    // SAFETY: dlsym on a handle dlopen returned.
    let p = unsafe { libc::dlsym(image, c.as_ptr()) };
    if p.is_null() {
        return Err(format!("libpq has no {name}"));
    }
    Ok(p)
}

#[cfg(windows)]
extern "system" {
    fn GetModuleHandleA(name: *const c_char) -> *mut c_void;
    fn GetProcAddress(module: *mut c_void, name: *const c_char) -> *mut c_void;
}

#[cfg(windows)]
fn loaded(path: &str) -> Result<*mut c_void, String> {
    let c = CString::new(path).map_err(|_| "a path with a NUL".to_string())?;
    // SAFETY: GetModuleHandle only finds a module already loaded; it loads nothing.
    let image = unsafe { GetModuleHandleA(c.as_ptr()) };
    found(image, path)
}

#[cfg(windows)]
fn symbol(image: *mut c_void, name: &str) -> Result<*mut c_void, String> {
    let c = CString::new(name).expect("a symbol name");
    // SAFETY: GetProcAddress on a loaded module.
    let p = unsafe { GetProcAddress(image, c.as_ptr()) };
    if p.is_null() {
        return Err(format!("libpq has no {name}"));
    }
    Ok(p)
}

fn found(image: *mut c_void, path: &str) -> Result<*mut c_void, String> {
    if image.is_null() {
        return Err(format!("{path} is not loaded: import psycopg first"));
    }
    Ok(image)
}
