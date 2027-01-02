// The audit records a served request owes, handed to the queue before the first byte is sent
// (docs/arch/compiled-operations.md, section 6), and the bytes each org's answers are metered by.

use std::collections::HashMap;
use std::mem;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime};

use crate::core::org::{locked, Caller};
use crate::core::source::Short;
use crate::core::why::Why;

/// One record a request owes.
#[derive(Debug)]
pub struct Pending {
    pub user_id: Arc<str>,
    pub duration: Duration,
    pub at: SystemTime,
    pub status: u16,
    /// None for a statement that failed, and for one the response cache answered.
    pub rows: Option<u64>,
    /// The document's bytes its client was sent (REQ-1174). None for a statement that is part of
    /// a request with a record of its own: that record has them.
    pub bytes: Option<u64>,
    /// How old the rows are, in seconds, when the response cache answered the statement.
    pub cache_age: Option<u64>,
    /// With it, what each statement of that answer was read from: a list, as the JSON its entry keeps.
    pub cache_reads: Option<Box<str>>,
    /// The replicas the rows were read from.
    pub replicas: Vec<ops_audit::Replica>,
    /// Of a request's own record, the text it was sent, when the read it was answered from was
    /// kept for another text (ops_audit::Event::query_text). None for a statement's record, which
    /// holds the statement the plan keeps.
    pub query_text: Option<Box<str>>,
}

/// Takes the records of one plan, each already complete but for its `Pending`.
pub trait Recorder: Send + Sync {
    /// Never waits: a full queue drops the record and counts it (REQ-2410, Best effort; at
    /// Guaranteed no read is this adapter's). False: nothing drains the queue.
    fn record(&self, record: Pending) -> bool;

    /// Room for one record of a request whose answer may be sent in part before its records are
    /// handed over: once rows are sent, their record is owed whatever becomes of the queue. None
    /// when nothing drains the queue now.
    fn hold(&self) -> Option<Box<dyn Hold>>;
}

/// A record's room in its queue (`Recorder::hold`). Dropped unused, nothing is owed.
pub trait Hold: Send {
    fn record(self: Box<Self>, record: Pending);
}

/// The record of an answer on its way: how many of its bytes its client was sent is known once
/// they are (REQ-1174). Dropped with its answer, sent whole or not, it is handed over with those.
pub struct Owing {
    pub bytes: u64,
    record: Option<(Box<dyn Hold>, Pending)>,
}

impl Owing {
    pub fn new(record: Option<(Box<dyn Hold>, Pending)>, bytes: u64) -> Self {
        Self { bytes, record }
    }
}

impl Drop for Owing {
    fn drop(&mut self) {
        if let Some((room, pending)) = self.record.take() {
            room.record(Pending { bytes: Some(self.bytes), ..pending });
        }
    }
}

/// What a read begun at `begun` and finished now is recorded with.
pub fn pending<S>(caller: &Caller<S>, begun: Instant, status: u16, rows: Option<u64>) -> Pending {
    Pending {
        user_id: caller.user_id.clone(),
        duration: begun.elapsed(),
        at: SystemTime::now(),
        status,
        rows,
        bytes: None,
        cache_age: None,
        cache_reads: None,
        replicas: Vec::new(),
        query_text: None,
    }
}

/// Hands a finished read's record to the audit queue. When nothing drains it, Python reads again,
/// and raises what it raises for a queue it cannot use.
pub fn record(recorder: &dyn Recorder, pending: Pending) -> Result<(), Short> {
    recorder.record(pending).then_some(()).ok_or(Short::Python(Why::Unrecorded))
}

/// `pending` with room in its queue until its answer has been sent. When nothing drains that,
/// Python reads again, as for `record`.
pub fn kept_for(recorder: Option<&dyn Recorder>, pending: Pending) -> Result<Option<(Box<dyn Hold>, Pending)>, Short> {
    let Some(recorder) = recorder else { return Ok(None) };
    Ok(Some((recorder.hold().ok_or(Short::Python(Why::Unrecorded))?, pending)))
}

/// The bytes of the answers sent to each org's clients, which Python's meter drains.
#[derive(Default)]
pub struct Meter(Mutex<HashMap<Arc<str>, u64>>);

impl Meter {
    pub fn add(&self, org: &Arc<str>, bytes: u64) {
        *locked(&self.0).entry(org.clone()).or_default() += bytes;
    }

    /// The bytes sent to each org's clients since the last call.
    pub fn take(&self) -> HashMap<Arc<str>, u64> {
        mem::take(&mut *locked(&self.0))
    }
}
