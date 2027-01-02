// REQ-2404: the audit queue's interface (docs/arch/compiled-operations.md, "Audit queue").
//
// The queue holds records between the request that made them and provisa/audit/writer.py's thread,
// which still resolves, encrypts, meters and writes them. Enqueueing takes no GIL: what a record
// shares with every request of its plan is one `Arc` made when the plan was kept, and the rest is
// plain data.

use std::fmt;
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime};

mod bounded;
#[cfg(feature = "python")]
pub mod python;

pub use bounded::{Bounded, Held};

/// The queue's fixed bounds: writer.py's constants, which Python hands over when it starts it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Limits {
    pub capacity: usize,
    pub batch: usize,
    /// How long a batch waits to fill after its first record.
    pub batch_wait: Duration,
    /// How long a full queue holds a caller that has no deadline.
    pub no_deadline_wait: Duration,
}

/// A replica a statement was answered from.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Replica {
    /// Its table: `(source, schema, table)`.
    pub key: Arc<Vec<String>>,
    /// When the build it was read from completed, in microseconds since 1970.
    pub built_us: i64,
    /// It was past its freshness, and its refresh failed (REQ-860).
    pub past: bool,
}

/// What one request adds to its plan's constant part.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Event {
    pub user_id: Arc<str>,
    pub status: u16,
    pub duration_ms: u64,
    pub logged_at: SystemTime,
    /// 32 hex digits; None when the request is not traced.
    pub trace_id: Option<Box<str>>,
    /// None for a refused statement, which returned none.
    pub rows: Option<u64>,
    /// The bytes of its answer sent to the caller (REQ-1174); None: it has no answer of its own.
    pub bytes: Option<u64>,
    /// The region whose data answered; None: the constant part's.
    pub region: Option<Arc<str>>,
    /// How old the rows are, in seconds, when the response cache answered the statement.
    pub cache_age: Option<u64>,
    /// With it, what each statement of that answer was read from: a list, as the JSON its entry keeps.
    pub cache_reads: Option<Box<str>>,
    /// The replicas it was answered from, in place of the constant part's; empty: it reads none.
    pub replicas: Vec<Replica>,
    /// The text the request was sent, in place of the constant part's; None: the constant part's
    /// is the request's own. A GraphQL read kept for one text answers each text that differs from
    /// it only in a value written in it, and its record holds the text it was sent.
    pub query_text: Option<Box<str>>,
}

/// One record. `C` is what the writer's side defines: the Python objects a record names (the
/// org's record handle, its encryption service, the resolved tables), never read here.
#[derive(Debug)]
pub enum Record<C> {
    /// A record Python built whole (an `AuditRecord`): every caller not on a kept plan.
    Whole(C),
    /// A kept plan's constant part and the request's own.
    Parts(Arc<C>, Event),
}

/// Whether the writer's thread is woken for a record.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Haste {
    Wake,
    /// Nothing reads what comes of it soon: it leaves with the next batch, and the writer, which
    /// looks at the queue by itself, sleeps on unless it makes a whole one.
    None,
}

/// Why a record was not accepted. `Display` is the text the writer raises today.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Refused {
    /// `AuditQueueFull`.
    Full { capacity: usize, waited: Duration },
    /// `RuntimeError`: before startup, after shutdown, or once the writer's thread has ended. A
    /// caller held by a full queue when it closes is refused with it: nothing would drain its record.
    NotRunning,
}

impl fmt::Display for Refused {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Full { capacity, waited } => write!(
                f,
                "audit queue full ({capacity} records) for {:.1}s: the audit writer is not keeping up or its store is \
                 unreachable; the statement's audit record was not accepted",
                waited.as_secs_f64()
            ),
            Self::NotRunning => f.write_str(
                "audit writer is not running: it is started at application startup (start_audit_writer) and a record \
                 cannot be accepted before that, after shutdown, or once its thread has ended",
            ),
        }
    }
}

/// Records of one plan and one caller a full queue dropped (REQ-2410, Best effort): how many, and
/// between when.
#[derive(Debug)]
pub struct Dropped<C> {
    pub constant: Arc<C>,
    pub user_id: Arc<str>,
    /// Whether the statements were served: below 400.
    pub served: bool,
    pub count: u64,
    pub first: SystemTime,
    pub last: SystemTime,
}

/// How many records were accepted and how many the writer has settled (written, or given up as it
/// does today). The two are equal when nothing is owed.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Progress {
    pub accepted: u64,
    pub settled: u64,
}

impl Progress {
    pub fn pending(self) -> u64 {
        self.accepted - self.settled
    }
}

/// The one implementation of the queue: any number of callers, one writer thread. First in, first
/// out across all of them.
pub trait Queue<C: Send + Sync>: Send + Sync {
    /// Accepts the record at once when there is room. A full queue is waited on until `deadline`
    /// (None: `Limits::no_deadline_wait`), then refuses. An accepted record is drained exactly
    /// once; a refused one is the caller's failure, never dropped in silence.
    fn enqueue(&self, record: Record<C>, haste: Haste, deadline: Option<Instant>) -> Result<(), Refused>;

    /// Accepts it now or gives it back: for an event loop, which must not block.
    fn try_enqueue(&self, record: Record<C>, haste: Haste) -> Result<(), Box<(Record<C>, Refused)>>;

    /// Accepts it now, or drops and counts it when the queue is full: for a record whose request
    /// never waits (REQ-2410, Best effort). Refused only when nothing drains the queue.
    fn accept_or_drop(&self, constant: &Arc<C>, event: Event, haste: Haste) -> Result<(), Refused>;

    /// The writer's: what `accept_or_drop` dropped since the last call.
    fn take_dropped(&self) -> Vec<Dropped<C>>;

    /// How many records `accept_or_drop` dropped that `take_dropped` has not taken yet: what the
    /// log lacks is said at once, not at the writer's next pass (REQ-2410).
    fn dropped(&self) -> u64;

    /// The writer's: up to `most` records in order, and no more than `Limits::batch`, waiting `idle`
    /// for the first and then `Limits::batch_wait` for the rest. Empty when none came. A closed
    /// queue is not waited on. Called with the GIL released.
    fn drain(&self, most: usize, idle: Duration) -> Vec<Record<C>>;

    /// The writer's: `n` drained records are dealt with.
    fn settle(&self, n: u64);

    fn progress(&self) -> Progress;

    /// Waits until every record accepted before the call is settled; false at `until`.
    fn flush(&self, until: Instant) -> bool;

    /// Accepts no more. What is queued is still drained.
    fn close(&self);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_full_queue_reads_as_the_writers() {
        let refused = Refused::Full {
            capacity: 10_000,
            waited: Duration::from_millis(1_500),
        };
        assert_eq!(
            refused.to_string(),
            "audit queue full (10000 records) for 1.5s: the audit writer is not keeping up or its store is \
             unreachable; the statement's audit record was not accepted"
        );
    }

    #[test]
    fn what_is_pending_is_what_is_not_settled() {
        assert_eq!(
            Progress {
                accepted: 5,
                settled: 3
            }
            .pending(),
            2
        );
    }
}
