// Ending a statement in flight (REQ-1905): the request's deadline passes or its client leaves.
//
// A `Stop` belongs to one exchange. Whoever watches the request (Python's watchdog, the compiled
// listener) calls `cancel` from a thread of its own; the server's cancel request goes out on a
// socket and a thread of the module's shared pool (REQ-2445), so a server that does not answer
// holds up neither the watcher nor the statement's caller. The exchange then has `GRACE` to end.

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

    /// A key of no connection, for a test whose `pq` has its own `cancel` and `free_cancel`.
    #[cfg(test)]
    pub(crate) fn of_none(pq: &'static Libpq) -> Self {
        Self { pq, key: std::ptr::NonNull::<std::ffi::c_void>::dangling().as_ptr() }
    }

    /// Asks the server to stop what the session runs. Returns once the server has passed it on.
    pub(crate) fn send(&self) {
        let mut error = [0 as c_char; 256];
        // SAFETY: the key is live and the buffer's length is given. A request that could not be
        // sent leaves the statement running: its exchange ends at the grace, and the server is
        // asked again (abandoned.rs).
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
        // On the module's shared pool (REQ-2445): this crate starts no thread of its own.
        let sent = ops_runtime::submit(move || {
            key.send();
            stop.sent();
        });
        if sent.is_err() {
            // No thread to send it on: the exchange ends at the grace, as one the request missed.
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

#[cfg(test)]
mod tests {
    use super::*;
    use crate::libpq::unloaded;

    static SENT_ON: Mutex<Vec<Option<String>>> = Mutex::new(Vec::new());

    unsafe extern "C" fn cancel(_key: Opaque, _error: *mut c_char, _len: c_int) -> c_int {
        SENT_ON
            .lock()
            .unwrap()
            .push(std::thread::current().name().map(str::to_owned));
        1
    }

    unsafe extern "C" fn free_cancel(_key: Opaque) {}

    #[test]
    fn the_cancel_request_goes_out_on_the_modules_shared_pool() {
        let pq: &'static Libpq = Box::leak(Box::new(Libpq {
            cancel,
            free_cancel,
            ..unloaded()
        }));
        let key = CancelKey::of_none(pq);
        let stop = Stop::new();
        assert!(stop.begin(Some(Arc::new(key))));
        stop.cancel(Cancelled::Deadline);
        assert!(stop.over(), "the request was still on its way after the grace");
        let sent_on = SENT_ON.lock().unwrap().clone();
        assert_eq!(sent_on.len(), 1, "{sent_on:?}");
        assert!(
            sent_on[0].as_deref().is_some_and(|n| n.starts_with("provisa-pool")),
            "{sent_on:?}"
        );
    }
}
