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
    /// How old the rows are, in seconds, when the response cache answered the statement.
    pub cache_age: Option<u64>,
    /// With it, what each statement of that answer was read from: a list, as the JSON its entry keeps.
    pub cache_reads: Option<Box<str>>,
    /// The replicas the rows were read from.
    pub replicas: Vec<ops_audit::Replica>,
}

/// Takes the records of one plan, each already complete but for its `Pending`.
pub trait Recorder: Send + Sync {
    /// Never waits: a full queue drops the record and counts it (REQ-2410, Best effort; at
    /// Guaranteed no read is this adapter's). False: nothing drains the queue.
    fn record(&self, record: Pending) -> bool;
}

/// What a read begun at `begun` and finished now is recorded with.
pub fn pending<S>(caller: &Caller<S>, begun: Instant, status: u16, rows: Option<u64>) -> Pending {
    Pending {
        user_id: caller.user_id.clone(),
        duration: begun.elapsed(),
        at: SystemTime::now(),
        status,
        rows,
        cache_age: None,
        cache_reads: None,
        replicas: Vec::new(),
    }
}

/// Hands a finished read's record to the audit queue. When nothing drains it, Python reads again,
/// and raises what it raises for a queue it cannot use.
pub fn record(recorder: &dyn Recorder, pending: Pending) -> Result<(), Short> {
    recorder.record(pending).then_some(()).ok_or(Short::Python(Why::Unrecorded))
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
