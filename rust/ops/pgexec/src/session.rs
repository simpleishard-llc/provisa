// What is known of one connection for as long as it is open: what it was opened as, the statements
// it holds prepared, and the key that cancels what it runs.

use std::collections::HashMap;
use std::ffi::{CStr, CString};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock, PoisonError};
use std::time::Duration;

use crate::libpq::Libpq;
use crate::stop::CancelKey;
use crate::{socket, Conn, Facts, Wait};

struct Entry {
    text: CString,
    types: Box<[u32]>,
    name: CString,
    used: u64,
}

/// The statements a connection holds prepared, the most recently run `max` of them.
pub struct Prepared {
    max: usize,
    entries: HashMap<u64, Entry>,
    clock: u64,
}

/// How a statement is sent.
#[derive(Debug, PartialEq, Eq)]
pub enum Sending {
    /// By the name it is prepared under.
    Held(CString),
    /// Prepared first, under this name.
    New(CString),
    /// Whole: another statement of this connection holds its name.
    Whole,
}

/// A statement's name is a function of its text and parameter types, with a prefix psycopg's own
/// names (`_pg3_`) never have. Two texts could share one, so the text decides, never the name.
fn digest(text: &CStr, types: &[u32]) -> u64 {
    let mut h = DefaultHasher::new();
    text.to_bytes().hash(&mut h);
    types.hash(&mut h);
    h.finish()
}

impl Prepared {
    pub fn new(max: usize) -> Self {
        Self { max, entries: HashMap::new(), clock: 0 }
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    pub fn sending(&mut self, text: &CStr, types: &[u32]) -> Sending {
        let key = digest(text, types);
        self.clock += 1;
        match self.entries.get_mut(&key) {
            Some(e) if e.text.as_c_str() == text && *e.types == *types => {
                e.used = self.clock;
                Sending::Held(e.name.clone())
            }
            Some(_) => Sending::Whole,
            None => Sending::New(CString::new(format!("provisa_{key:016x}")).expect("a name has no NUL")),
        }
    }

    /// The server has prepared it. Gives the name of the statement it takes the place of, the one
    /// run longest ago, for the server to drop.
    pub fn add(&mut self, text: CString, types: Box<[u32]>, name: CString) -> Option<CString> {
        let key = digest(&text, &types);
        self.clock += 1;
        self.entries.insert(key, Entry { text, types, name, used: self.clock });
        if self.entries.len() <= self.max {
            return None;
        }
        let oldest = *self.entries.iter().min_by_key(|(_, e)| e.used).expect("not empty").0;
        self.entries.remove(&oldest).map(|e| e.name)
    }

    /// The server has dropped them all.
    pub fn clear(&mut self) {
        self.entries.clear();
    }
}

/// One open connection.
pub struct Session {
    pub(crate) pq: &'static Libpq,
    pub conn: Conn,
    pub facts: Arc<Facts>,
    prepared: Mutex<Prepared>,
    key: OnceLock<Option<Arc<CancelKey>>>,
    discard: AtomicBool,
    busy: AtomicBool,
    /// What undoes all a statement may leave on the connection, for one lent to one reader after
    /// another. None: it is lent as it was left.
    wipe: Option<CString>,
    /// The wipe was sent and its results are still to be taken, before anything else is sent.
    wiping: AtomicBool,
}

impl Session {
    /// `conn` was made by `pq` and is open; it is closed only after this session's last exchange.
    pub fn new(pq: &'static Libpq, conn: Conn, facts: Arc<Facts>, max: usize, wipe: Option<CString>) -> Self {
        Self {
            pq,
            conn,
            facts,
            prepared: Mutex::new(Prepared::new(max)),
            key: OnceLock::new(),
            discard: AtomicBool::new(false),
            busy: AtomicBool::new(false),
            wipe,
            wiping: AtomicBool::new(false),
        }
    }

    pub(crate) fn prepared(&self) -> MutexGuard<'_, Prepared> {
        self.prepared.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub(crate) fn key(&self) -> Option<Arc<CancelKey>> {
        self.key
            .get_or_init(|| CancelKey::of(self.pq, self.conn).map(Arc::new))
            .clone()
    }

    /// A run begins, the connection's only one until `end`. False when another has not ended.
    pub fn begin(&self) -> bool {
        !self.busy.swap(true, Ordering::AcqRel)
    }

    pub(crate) fn end(&self) {
        self.busy.store(false, Ordering::Release);
    }

    /// The connection's borrower is done with it, and has begun no run it has not ended: the wipe is
    /// sent, and nothing waits for it. The next run takes its results first (`Run::advance`), so
    /// what the borrower left ends at once, and no reader is sent a round trip for it.
    pub fn wipe(&self) {
        let Some(wipe) = &self.wipe else { return };
        if self.discarded() || self.wiping.swap(true, Ordering::AcqRel) {
            return;
        }
        let conn = self.conn.0.as_ptr();
        // SAFETY: the session's connection, which its borrower alone uses; the text is
        // NUL-terminated. What `flush` leaves unsent the next run sends.
        if unsafe { (self.pq.send_query)(conn, wipe.as_ptr()) == 0 || (self.pq.flush)(conn) < 0 } {
            self.discard();
        }
    }

    pub(crate) fn wiping(&self) -> bool {
        self.wiping.load(Ordering::Acquire)
    }

    /// Whether a run begun now need not wait for the server's answer to the wipe: none was sent, or
    /// the answer is at the socket. It is not read here, so the run that takes it is told of a
    /// refusal; and one that has come in part is waited for there, before anything is sent.
    pub fn wiped(&self) -> bool {
        // SAFETY: the session's connection is open.
        let socket = || i64::from(unsafe { (self.pq.socket)(self.conn.0.as_ptr()) });
        !self.wiping() || socket::wait(socket(), Wait::Read, Duration::ZERO).is_ok_and(|ready| ready.read)
    }

    /// Whether a wipe's results are still to be taken; the caller takes them.
    pub(crate) fn take_wiping(&self) -> bool {
        self.wiping.swap(false, Ordering::AcqRel)
    }

    /// Whether the connection must be closed rather than lent again.
    pub fn discarded(&self) -> bool {
        self.discard.load(Ordering::Acquire)
    }

    pub(crate) fn discard(&self) {
        self.discard.store(true, Ordering::Release);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn c(text: &str) -> CString {
        CString::new(text).unwrap()
    }

    fn held(p: &mut Prepared, text: &str, types: &[u32]) -> Option<CString> {
        let Sending::New(name) = p.sending(&c(text), types) else { panic!("{text} is prepared") };
        p.add(c(text), types.into(), name)
    }

    #[test]
    fn a_statement_is_prepared_once_for_its_text_and_types() {
        let mut p = Prepared::new(100);
        let Sending::New(name) = p.sending(&c("SELECT $1"), &[23]) else { panic!() };
        assert!(name.to_bytes().starts_with(b"provisa_"));
        assert_eq!(p.add(c("SELECT $1"), [23].into(), name.clone()), None);
        assert_eq!(p.sending(&c("SELECT $1"), &[23]), Sending::Held(name.clone()));
        let Sending::New(other) = p.sending(&c("SELECT $1"), &[20]) else { panic!() };
        assert_ne!(name, other);
    }

    #[test]
    fn the_statement_run_longest_ago_gives_up_its_place() {
        let mut p = Prepared::new(2);
        assert_eq!(held(&mut p, "a", &[]), None);
        assert_eq!(held(&mut p, "b", &[]), None);
        let Sending::Held(_) = p.sending(&c("a"), &[]) else { panic!() };
        let gone = held(&mut p, "c", &[]).unwrap();
        assert_eq!(p.sending(&c("b"), &[]), Sending::New(gone));
        assert!(matches!(p.sending(&c("a"), &[]), Sending::Held(_)));
        assert_eq!(p.len(), 2);
    }

    #[test]
    fn a_name_another_text_holds_is_not_used() {
        let mut p = Prepared::new(2);
        let (text, types) = (c("SELECT 1"), []);
        let key = digest(&text, &types);
        p.entries.insert(key, Entry { text: c("SELECT 2"), types: [].into(), name: c("provisa_x"), used: 0 });
        assert_eq!(p.sending(&text, &types), Sending::Whole);
    }
}
