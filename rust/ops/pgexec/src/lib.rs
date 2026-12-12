// REQ-2404: the PostgreSQL execute's interface (docs/arch/compiled-operations.md, "Execute").
//
// psycopg opens, configures, ages and closes every connection, as today; this component runs
// statements on a connection lent to it, through the libpq psycopg itself loaded, and gives back
// the raw result the encoders read. One exchange is a state machine over the connection's socket,
// so a blocking caller (a request thread, the GIL released) and an event loop run the same code.

use std::ffi::c_void;
use std::fmt;
use std::ptr::NonNull;
use std::sync::Arc;
use std::time::Instant;

#[cfg(feature = "python")]
pub mod python;

/// A `PGconn` psycopg owns. Whoever holds the `Lent` connection has sole use of it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Conn(pub NonNull<c_void>);
// SAFETY: libpq lets any one thread at a time use a connection; `Lent` is the one holder.
unsafe impl Send for Conn {}

/// A connection lent to one request. `owner` keeps psycopg's object alive and is dropped, never
/// read, off the hot path.
#[derive(Debug)]
pub struct Lent<O> {
    pub conn: Conn,
    pub owner: O,
    /// What was read of the connection when it was opened.
    pub facts: Arc<Facts>,
    /// The prepared statements this connection holds, least recently run first.
    pub prepared: Vec<StatementName>,
}

/// What a connection was opened as: everything a raw result's reader depends on.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Facts {
    pub source_id: Box<str>,
    /// `client_encoding` UTF8, `DateStyle` ISO and `IntervalStyle` postgres: the encoders read a
    /// raw result of no other connection.
    pub raw_readable: bool,
    /// False behind PgBouncer in transaction mode, where a prepared name does not outlive its
    /// transaction: each statement is then sent whole.
    pub prepares: bool,
}

/// A prepared statement's name: a function of its text and parameter types, so the same on every
/// connection, with a prefix psycopg's own names (`_pg3_`) never have.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct StatementName(pub Arc<str>);

/// A kept plan's statement as it is sent. Text format both ways.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Statement {
    pub name: StatementName,
    /// `$n` placeholders.
    pub text: Arc<str>,
    /// Each parameter's type oid, 0 where the server infers it.
    pub types: Arc<[u32]>,
    /// The session zone the request reads in, set for its transaction only; None runs the
    /// statement on its own, with no transaction around it.
    pub zone: Option<Arc<str>>,
}

/// A parameter's text as the server reads it; None for NULL.
pub type Param = Option<Vec<u8>>;

/// When the request must have its answer, and whether its client still waits. Python's watchdog
/// (provisa/core/request_deadline.py) and the compiled listener both implement it.
pub trait Deadline: Send + Sync {
    fn at(&self) -> Option<Instant>;
    /// The client went away, or the process is stopping.
    fn ended_early(&self) -> bool;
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
    Done(RawResult),
    Failed(Failure),
}

/// One statement in flight on one connection. Dropping it unfinished leaves the connection
/// `After::Discard`.
pub trait Exchange: Send {
    /// The socket to wait on.
    fn socket(&self) -> i64;
    /// Does what can be done without blocking.
    fn step(&mut self) -> Step;
    /// Asks the server to stop the statement (`PQcancel`'s request, on a socket of its own): the
    /// exchange then ends `Failed(Failure::Deadline)` or `Failed(Failure::ClientGone)`, or `Done`
    /// when the answer was already on its way.
    fn cancel(&mut self, why: Cancelled);
    /// What the connection is fit for now.
    fn after(&self) -> After;
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Cancelled {
    Deadline,
    ClientGone,
}

/// What becomes of the connection once its exchange ends: exactly what the driver does today.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum After {
    /// Idle and in no transaction: lent again.
    Keep,
    /// Interrupted, lost, or in a state not known: psycopg closes it and the pool opens another.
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

/// The connections of one source's pool this component may lend, and the one place they are lent:
/// the Python driver borrows here too, so the pool's size bounds both. `O` keeps psycopg's
/// connection object alive.
pub trait Lender<O>: Send + Sync {
    /// An idle connection at once, or None: the caller waits its turn (`wait`) or asks psycopg's
    /// pool for a new one.
    fn lend(&self) -> Option<Lent<O>>;
    /// Returns after its exchange. A `Discard`ed one goes back to psycopg's pool, which closes it.
    fn give_back(&self, lent: Lent<O>, after: After);
}

/// The one implementation of running a statement.
pub trait PgExec: Send + Sync {
    /// Sends the statement (prepared first on a connection that has not seen it) and returns
    /// without waiting for the answer.
    fn begin(&self, conn: Conn, prepare: bool, statement: &Statement, params: &[Param]) -> Box<dyn Exchange>;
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
