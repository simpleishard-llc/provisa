// The audit records a served request owes, handed to the queue before the first byte is sent
// (docs/arch/compiled-operations.md, section 6), and the bytes each org's answers are metered by.

use std::collections::HashMap;
use std::mem;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime};

use tokio::time::sleep;

use crate::core::org::{locked, Caller};
use crate::core::source::Short;

/// How soon a full audit queue is asked again.
const RECORD_AGAIN: Duration = Duration::from_millis(2);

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
    /// Gives the record back when the queue is full. `Err(None)`: nothing drains it.
    fn record(&self, record: Pending) -> Result<(), Option<Pending>>;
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

/// Hands a finished read's record to the audit queue, waiting for room until the request's time
/// is up. Python then reads again, and raises what it raises for a queue it cannot use.
pub async fn record(recorder: &dyn Recorder, mut pending: Pending, until: Instant) -> Result<(), Short> {
    loop {
        match recorder.record(pending) {
            Ok(()) => return Ok(()),
            Err(Some(back)) if Instant::now() < until => pending = back,
            Err(_) => return Err(Short::Python),
        }
        sleep(RECORD_AGAIN).await;
    }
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
