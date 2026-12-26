// REQ-2404: the PostgreSQL execute's interface (docs/arch/compiled-operations.md, "Execute").
//
// psycopg opens, configures, ages and closes every connection, as today; this component runs
// statements on a connection lent to it, through the libpq psycopg itself loaded, and gives back
// the raw result the encoders read. One exchange is a state machine over the connection's socket,
// so a blocking caller (a request thread, the GIL released) and an event loop run the same code.

use std::ffi::{c_int, c_void, CStr};
use std::fmt;
use std::ptr::NonNull;
use std::sync::Arc;
use std::time::Instant;

mod abandoned;
pub mod exchange;
pub mod lender;
pub mod libpq;
pub mod session;
pub mod socket;
pub mod stop;

#[cfg(feature = "python")]
pub mod python;

pub use exchange::{Exchange, Values};
pub use session::Session;
pub use stop::Stop;

/// A `PGconn` psycopg owns. Whoever holds the `Lent` connection has sole use of it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Conn(pub NonNull<c_void>);
// SAFETY: libpq lets any one thread at a time use a connection, and a `Session` lets one run at a
// time use its own (`Session::begin`); the address alone may be read anywhere.
unsafe impl Send for Conn {}
unsafe impl Sync for Conn {}

/// A connection lent to one request. `owner` is the connection: its `Session`, which runs
/// statements, beside psycopg's object, which is kept alive and never read off Python's path.
#[derive(Debug)]
pub struct Lent<O> {
    pub owner: O,
    /// When psycopg's pool closes it instead of keeping it (its `max_lifetime`).
    pub expires: Instant,
}

/// What a connection was opened as: everything a raw result's reader depends on.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Facts {
    /// The name of the pool it is of, which says where its source is.
    pub pool: Box<str>,
    /// `client_encoding` UTF8, `DateStyle` ISO and `IntervalStyle` postgres: the encoders read a
    /// raw result of no other connection.
    pub raw_readable: bool,
    /// The TimeZone a timestamptz it answers is read in (`psycopg.Connection.info.timezone`);
    /// None reads one in UTC.
    pub zone: Option<Box<str>>,
    /// False behind PgBouncer in transaction mode, where a prepared name does not outlive its
    /// transaction: each statement is then sent whole.
    pub prepares: bool,
}

/// The form a statement's result is given in, one for all its columns: libpq's `resultFormat`
/// (docs/arch/pgwire-adapter-design.md, section 5, "Formats").
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Format {
    /// Each type's text, as the HTTP fronts read it.
    #[default]
    Text,
    /// Each type's binary form, as a pgwire client may ask for it.
    Binary,
}

impl Format {
    /// libpq's code for it.
    pub fn code(self) -> c_int {
        match self {
            Self::Text => 0,
            Self::Binary => 1,
        }
    }
}

/// A kept plan's statement as it is sent. Each value has the format `Values` gives it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Statement {
    /// `$n` placeholders.
    pub text: Arc<CStr>,
    /// Each parameter's type oid, 0 where the server infers it. An integer's follows its size, so
    /// they are the request's.
    pub types: Arc<[u32]>,
    /// The session zone the request reads in, set for its transaction only; None runs the
    /// statement on its own, with no transaction around it.
    pub zone: Option<Arc<str>>,
    /// The form its result is given in.
    pub result: Format,
}

/// What the socket must be ready for before the next `step`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Wait {
    Read,
    Write,
    ReadOrWrite,
}

/// One turn of an exchange.
#[derive(Debug)]
pub enum Step {
    Wait(Wait),
    /// The next rows of a statement read in chunks (`Exchange::in_chunks`).
    Rows(RawResult),
    Done(RawResult),
    Failed(Failure),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Cancelled {
    Deadline,
    ClientGone,
}

/// What becomes of the connection once its exchange ends.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum After {
    /// The server has answered, a refusal included, and nothing is on its way to the connection:
    /// lent again.
    Keep,
    /// Cut off, lost, or with a cancel request that may still reach it: psycopg closes it and its
    /// pool opens another.
    Discard,
}

/// Why a statement gave no result.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Failure {
    /// The server refused it. Python raises psycopg's own error for the SQLSTATE from these.
    Server(ServerError),
    Deadline,
    ClientGone,
    /// The connection broke; libpq's message.
    Lost(Box<str>),
    /// No connection within `min(10 s, the request's remaining time)`.
    NoConnection,
}

/// The fields of the server's error psycopg's `Diagnostic` reads.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ServerError {
    pub sqlstate: Box<str>,
    /// libpq's whole message, as psycopg gives the exception its text.
    pub message: Box<str>,
    /// Each other diagnostic field sent, by its libpq field code (`PG_DIAG_*`).
    pub fields: Vec<(u8, Box<str>)>,
}

impl fmt::Display for Failure {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Server(e) => write!(f, "{}: {}", e.sqlstate, e.message),
            Self::Deadline => f.write_str("the request's deadline passed"),
            Self::ClientGone => f.write_str("the client went away"),
            Self::Lost(m) => write!(f, "the connection was lost: {m}"),
            Self::NoConnection => f.write_str("no connection was free in time"),
        }
    }
}

/// A `PGresult` this component owns, cleared when dropped. The encoders read it in place.
pub struct RawResult {
    ptr: NonNull<c_void>,
    /// `PQclear` of the libpq that made it.
    clear: unsafe extern "C" fn(*mut c_void),
}
// SAFETY: a PGresult is not changed after it is made, and its accessors only read.
unsafe impl Send for RawResult {}
unsafe impl Sync for RawResult {}

impl RawResult {
    /// # Safety
    /// `ptr` is a `PGresult` nothing else clears, made by the libpq whose `PQclear` is `clear`.
    pub unsafe fn new(ptr: NonNull<c_void>, clear: unsafe extern "C" fn(*mut c_void)) -> Self {
        Self { ptr, clear }
    }

    /// For the encoders' readers (rust/encoders/json/src/pgraw.rs), while this is alive.
    pub fn as_ptr(&self) -> *const c_void {
        self.ptr.as_ptr()
    }

    /// How many rows it holds; `pq` is the libpq that made it.
    pub fn rows(&self, pq: &libpq::Libpq) -> usize {
        // SAFETY: a live PGresult.
        unsafe { (pq.ntuples)(self.as_ptr()) as usize }
    }
}

impl Drop for RawResult {
    fn drop(&mut self) {
        // SAFETY: `new`'s contract: this is the result's one owner.
        unsafe { (self.clear)(self.ptr.as_ptr()) }
    }
}

impl fmt::Debug for RawResult {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "RawResult({:p})", self.ptr)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    static CLEARED: AtomicUsize = AtomicUsize::new(0);

    unsafe extern "C" fn clear(_: *mut c_void) {
        CLEARED.fetch_add(1, Ordering::SeqCst);
    }

    #[test]
    fn a_result_is_cleared_once_by_its_own_libpq() {
        let mut result = 0u8;
        // SAFETY: `clear` reads nothing through the pointer.
        let raw = unsafe { RawResult::new(NonNull::from(&mut result).cast(), clear) };
        assert!(!raw.as_ptr().is_null());
        assert_eq!(CLEARED.load(Ordering::SeqCst), 0);
        drop(raw);
        assert_eq!(CLEARED.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn a_connection_and_a_result_cross_threads() {
        fn sent<T: Send>() {}
        sent::<Conn>();
        sent::<RawResult>();
        sent::<Failure>();
    }
}
