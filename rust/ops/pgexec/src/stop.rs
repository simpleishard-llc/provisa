// Ending a statement in flight (REQ-1905): the request's deadline passes or its client leaves.
//
// A `Stop` belongs to one exchange. Whoever watches the request (Python's watchdog, the compiled
// listener) calls `cancel` from a thread of its own; the server's cancel request goes out on a
// socket and a thread of its own, so a server that does not answer holds up neither the watcher
// nor the statement's caller. The exchange then has `GRACE` to end.

use std::ffi::{c_char, c_int};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use crate::libpq::{Libpq, Opaque};
use crate::{Cancelled, Conn};

/// What an exchange has to end in once it is cancelled: the watchdog's grace
/// (`request_deadline._CANCEL_GRACE_S`).
pub const GRACE: Duration = Duration::from_millis(250);
/// How long an abandoned statement may still end by itself.
pub const LAST_ROWS: Duration = Duration::from_millis(10);

/// A connection's `PGcancel`: the server's address and the key of the connection's session.
pub struct CancelKey {
    pq: &'static Libpq,
    key: Opaque,
}
// SAFETY: a PGcancel is not changed after it is made, and PQcancel may run in any thread.
unsafe impl Send for CancelKey {}
unsafe impl Sync for CancelKey {}

impl CancelKey {
    /// None when libpq has none to give (the connection is closed).
    pub fn of(pq: &'static Libpq, conn: Conn) -> Option<Self> {
        // SAFETY: a live connection its caller has sole use of.
        let key = unsafe { (pq.get_cancel)(conn.0.as_ptr()) };
        (!key.is_null()).then_some(Self { pq, key })
    }

    /// Asks the server to stop what the session runs. Returns once the server has passed it on.
    fn send(&self) {
        let mut error = [0 as c_char; 256];
        // SAFETY: the key is live and the buffer's length is given. A request that could not be
        // sent leaves the statement running, and its exchange ends at the grace.
        unsafe { (self.pq.cancel)(self.key, error.as_mut_ptr(), error.len() as c_int) };
    }
}

impl Drop for CancelKey {
    fn drop(&mut self) {
        // SAFETY: this is the key's one owner.
        unsafe { (self.pq.free_cancel)(self.key) }
    }
}

#[derive(Default)]
struct State {
    /// The statement in flight's connection; None before it begins and once it is over.
    key: Option<Arc<CancelKey>>,
    asked: Option<(Cancelled, Instant)>,
    /// A cancel request is on its way to the server.
    sending: bool,
}

/// The one way to end an exchange from outside it.
#[derive(Clone, Default)]
pub struct Stop(Arc<(Mutex<State>, Condvar)>);

impl Stop {
    pub fn new() -> Self {
        Self::default()
    }

    fn state(&self) -> MutexGuard<'_, State> {
        // Nothing panics while it holds the lock, and every state it can be left in is whole.
        self.0 .0.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Ends the statement in flight. Returns at once. Asked again, or after the statement is over,
    /// it does nothing.
    pub fn cancel(&self, why: Cancelled) {
        let mut state = self.state();
        if state.asked.is_some() {
            return;
        }
        state.asked = Some((why, Instant::now()));
        let Some(key) = state.key.clone() else { return };
        state.sending = true;
        drop(state);
        let stop = self.clone();
        let sent = std::thread::Builder::new().name("provisa-pg-cancel".into()).spawn(move || {
            key.send();
            stop.sent();
        });
        if sent.is_err() {
            // No thread to send it on: the exchange ends at the grace.
            self.sent();
        }
    }

    fn sent(&self) {
        self.state().sending = false;
        self.0 .1.notify_all();
    }

    /// Whether the exchange was told to end, and when.
    pub fn asked(&self) -> Option<(Cancelled, Instant)> {
        self.state().asked
    }

    /// An exchange begins on the connection `key` is of. False when it was told to end already:
    /// nothing is sent then.
    pub(crate) fn begin(&self, key: Option<Arc<CancelKey>>) -> bool {
        let mut state = self.state();
        state.key = key;
        state.asked.is_none()
    }

    /// The exchange is over: a later `cancel` reaches no statement. Waits at most `GRACE` for a
    /// request on its way, which would otherwise stop the connection's next statement; false when
    /// it is still under way.
    pub(crate) fn over(&self) -> bool {
        let mut state = self.state();
        state.key = None;
        let until = Instant::now() + GRACE;
        while state.sending {
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return false;
            }
            state = self
                .0
                 .1
                .wait_timeout(state, left)
                .unwrap_or_else(PoisonError::into_inner)
                .0;
        }
        true
    }
}
