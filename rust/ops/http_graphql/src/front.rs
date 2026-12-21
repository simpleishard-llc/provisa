// What Python publishes for the adapter to serve with, and what the adapter holds for Python.

use std::borrow::Cow;
use std::collections::HashMap;
use std::future::Future;
use std::mem;
use std::net::SocketAddr;
use std::pin::Pin;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, RwLock};
use std::time::{Duration, Instant, SystemTime};

use ops_bind::{Template, Value};
use ops_pgexec::{After, Cancelled, Failure, RawResult, Session};
use ops_plans::{Digest, Digester, Epochs, Kept, KeptPlans, Key, Registry, Room, Stage};
use ops_redis::Store;
use ops_token::{Principals, Watch};
use tokio::sync::{mpsc, Notify};

use crate::http::{Ask, FAILURE_HEADER};
use crate::json::bindable;

/// The most names of hosts, and of documents with bound variables, held at a time. Past it they
/// are learned again.
const MAX_NAMES: usize = 4096;

/// A source's connection for one exchange. Dropped, it is given back fit for nothing.
pub struct Connection {
    pub session: Arc<Session>,
    give_back: Option<Box<dyn FnOnce(After) + Send>>,
}

impl Connection {
    pub fn new(session: Arc<Session>, give_back: Box<dyn FnOnce(After) + Send>) -> Self {
        Self { session, give_back: Some(give_back) }
    }

    pub fn give_back(mut self, after: After) {
        if let Some(give) = self.give_back.take() {
            give(after);
        }
    }
}

impl Drop for Connection {
    fn drop(&mut self) {
        if let Some(give) = self.give_back.take() {
            give(After::Discard);
        }
    }
}

/// Waits its turn for a connection; None when Python is to open one, or the pool is closed.
pub type Lending = Pin<Box<dyn Future<Output = Option<Connection>>>>;

/// One pool's connections, as its one lender lends them.
pub trait Connections: Send + Sync {
    fn lend(self: Arc<Self>) -> Lending;
    /// Whether it lends no more: its source was opened again, or closed.
    fn closed(&self) -> bool;
}

/// What a root field's rows said, once all are written.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Said {
    /// What the request's audit record counts: the rows written. An aggregate counts none.
    pub rows: u64,
    /// What the answer must warn of, each as its `extensions.warnings` holds it.
    pub warnings: Vec<Arc<str>>,
}

/// Why rows were not written.
#[derive(Debug, PartialEq, Eq)]
pub enum Unwritten {
    /// They hold something only Python reads: none of them is written.
    Python,
    /// Python refuses them too, in these words.
    Refused(String),
}

/// How a root field's rows become its place in the document.
pub trait Encoder: Send + Sync {
    /// The most rows taken from the source at a time.
    fn rows_at_a_time(&self) -> i32;
    /// An answer begun. `zone`: the results' session's (`Facts::zone`).
    fn open(&self, zone: Option<&str>) -> Box<dyn Writing>;
    /// What ends its place in the document when its rows failed, `written` when some of it is
    /// there: a list ends with the rows it has.
    fn cut_short(&self, written: bool) -> &'static [u8];
    /// Whether the field's answer is a list of rows, not one value.
    fn is_list(&self) -> bool;
}

/// One root field's answer, written as its rows arrive.
pub trait Writing: Send {
    /// Writes to `out` what `rows` complete. `python`: the GIL may be taken for a value only
    /// Python reads, which is otherwise `Unwritten::Python`, and the rows may be given again.
    fn push(&mut self, rows: &Arc<RawResult>, python: bool, out: &mut Vec<u8>) -> Result<(), Unwritten>;
    /// Writes the rest, once every row has been pushed.
    fn finish(&mut self, python: bool, out: &mut Vec<u8>) -> Result<Said, Unwritten>;
    /// Whether `rows` are better written off the event loop.
    fn is_long(&self, rows: &RawResult) -> bool;
    /// How many rows `rows` holds.
    fn count(&self, rows: &RawResult) -> u64;
}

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
}

/// Takes the records of one plan, each already complete but for its `Pending`.
pub trait Recorder: Send + Sync {
    /// Gives the record back when the queue is full. `Err(None)`: nothing drains it.
    fn record(&self, record: Pending) -> Result<(), Option<Pending>>;
}

/// What a root field's statement is run by.
pub enum Run {
    /// A PostgreSQL connection the adapter drives itself, its rows written by `encoder`.
    Pg { connections: Arc<dyn Connections>, encoder: Arc<dyn Encoder> },
    /// The source's own Python driver and pool, which write the field's text (REQ-2404).
    Python { statements: Arc<dyn Statements>, list: bool },
}

impl Run {
    /// Whether it runs nothing more: its source was opened again, or closed.
    pub fn closed(&self) -> bool {
        match self {
            Self::Pg { connections, .. } => connections.closed(),
            Self::Python { statements, .. } => statements.closed(),
        }
    }

    /// Whether the field's answer is a list of rows, not one value (an aggregate's map, a
    /// `_by_pk` row).
    pub fn is_list(&self) -> bool {
        match self {
            Self::Pg { encoder, .. } => encoder.is_list(),
            Self::Python { list, .. } => *list,
        }
    }

    /// What ends the field's place in the document when its rows failed, `written` when some of
    /// it is there: a list ends with the rows it has.
    pub fn cut_short(&self, written: bool) -> &'static [u8] {
        match self {
            Self::Pg { encoder, .. } => encoder.cut_short(written),
            Self::Python { list: true, .. } if written => b"]",
            Self::Python { list: true, .. } => b"[]",
            Self::Python { list: false, .. } => b"null",
        }
    }
}

/// What a statement run by Python gives, in order.
#[derive(Debug)]
pub enum Part {
    /// More of the field's text, and how many rows the source has given so far.
    Text(Vec<u8>, u64),
    /// The end of the field's text. `read`: the rows the source gave; `rows`: those written;
    /// `warnings`: what the answer must warn of, each as its `extensions.warnings` holds it.
    Done { text: Vec<u8>, read: u64, rows: u64, warnings: Vec<Arc<str>> },
    /// Its time ran out, by the clock or the server stopping.
    Deadline,
    /// Python's encoder refuses the rows, in these words, as it refuses them on Python's own path.
    Refused(String),
    /// Python's driver or encoder raised: what it said, and the exception itself.
    Raised { said: String, error: Thrown },
}

/// The exception Python's driver or encoder raised, held for the request that raises it again: the
/// core names no Python binding, so it is opaque here.
pub type Thrown = Box<dyn std::any::Any + Send>;

/// A run that has been asked for.
pub struct Started {
    pub parts: mpsc::Receiver<Part>,
    pub run: Box<dyn Cancel>,
    /// By when a thread of Python's must have taken it: as long as the source's pool has a
    /// borrower wait for a connection, or the request's deadline if sooner (REQ-2404).
    pub taken_by: Instant,
}

/// Ends a run the request no longer waits for.
pub trait Cancel: Send {
    /// Its statement is cancelled through its driver, as Python cancels one whose client left.
    fn cancel(&self, why: Cancelled);
    /// When no thread of Python's has taken it, none ever will: it is told, as its last part, the
    /// exception the source's pool raises at a borrower that waited as long for a connection.
    /// False once taken, or when a thread of the line is free to take it now (its wait ended at a
    /// deadline that came first): Python's own wait for a connection bounds the rest. Python is
    /// not called here.
    fn untaken(&self) -> bool;
}

/// A source's statements run by its Python driver, on threads of Python's, through its own pool.
pub trait Statements: Send + Sync {
    /// Asks for the statement with `values`, to end by `until`. None when it runs no more.
    fn start(&self, values: Vec<Value>, until: Instant) -> Option<Started>;
    fn closed(&self) -> bool;
}

/// A failure handed to Python: a PostgreSQL statement's, or the exception Python's driver raised.
#[derive(Debug)]
pub enum Fault {
    Statement(Failure),
    /// The exception, given back to Python with the request that raises it.
    Raised(Thrown),
}

/// One root field of a kept read.
pub struct Field {
    /// Its place in the document: `"name":`.
    pub open: Box<[u8]>,
    pub template: Template,
    pub run: Run,
    /// The row limit that bounds it, when the statement's own LIMIT does not: a read that fills
    /// it has Python look for the row after.
    pub cut_at: Option<u64>,
    /// None when its record would be read by nobody.
    pub recorder: Option<Arc<dyn Recorder>>,
}

/// A served request as its span and its metrics have it.
#[derive(Debug)]
pub struct Seen {
    pub client: SocketAddr,
    /// The server's address the client reached.
    pub dialled: SocketAddr,
    pub host: Option<Box<str>>,
    pub agent: Option<Box<str>>,
    pub at: SystemTime,
    pub took: Duration,
    /// How long each root field's read took.
    pub reads: Vec<Duration>,
    /// The rows the request's audit record counts.
    pub rows: u64,
    /// None for an answer its statements gave.
    pub cached: Option<CachedTimes>,
}

/// How long an answer of the response cache took, without the time it was being sent.
#[derive(Debug, Clone, Copy)]
pub struct CachedTimes {
    /// Finding it in the store, whole.
    pub read: Duration,
    /// Writing its document, its lists read from the store as they are written.
    pub written: Duration,
}

/// Takes what the server's span and the metrics of each of a plan's requests are written from.
pub trait Tracer: Send + Sync {
    /// Whether there is room for one more. Without it a request is Python's, so each is counted.
    fn ready(&self) -> bool;
    fn answered(&self, seen: Seen);
}

/// An answer the response cache keeps, whole, as Python kept it (provisa/cache/parts.py).
pub struct Cached {
    pub store: Arc<Store>,
    /// What its entry is found by in the store, and what says when it was kept.
    pub entry: Box<str>,
    pub meta: Box<str>,
    /// Each root field's place in the document, `"name":`, as this request names it.
    pub names: Vec<Box<[u8]>>,
    /// Each root field's records; None when they would be read by nobody.
    pub recorders: Vec<Option<Arc<dyn Recorder>>>,
}

/// What answers a kept read.
pub enum Reads {
    /// Its statements, run.
    Fields(Vec<Field>),
    /// The response cache; Python when it keeps no answer now.
    Cached(Cached),
}

pub struct Served {
    pub reads: Reads,
    pub recorder: Option<Arc<dyn Recorder>>,
    /// None when nothing is traced or counted.
    pub tracer: Option<Arc<dyn Tracer>>,
}

/// How the reads of one document are kept.
#[derive(Clone)]
enum Document {
    /// Among the plans, which bind these of its variables.
    Run(Arc<[Box<str>]>),
    /// Among the cached.
    Cached,
}

/// What one org's reads are served from: its kept plans, and how each document's are kept.
pub struct Org {
    pub id: Arc<str>,
    pub plans: Registry<Epochs, Kept<Served>>,
    /// The reads answered by the response cache. Each value of a variable is another answer and so
    /// another of these: apart, they take no room from the plans.
    pub cached: Registry<Epochs, Kept<Served>>,
    documents: Mutex<HashMap<Digest, Document>>,
}

fn locked<T>(held: &Mutex<T>) -> MutexGuard<'_, T> {
    held.lock().unwrap_or_else(PoisonError::into_inner)
}

impl Org {
    pub fn new(id: Arc<str>, room: Room) -> Self {
        Self { id, plans: Registry::new(room), cached: Registry::new(room), documents: Mutex::default() }
    }

    /// `ask`'s plan for `role`, when one is kept.
    pub fn find(&self, ask: &Ask<'_>, role: &str) -> Option<Arc<Kept<Served>>> {
        let query = document(ask);
        let how = locked(&self.documents).get(&query)?.clone();
        let (among, bound) = match &how {
            Document::Run(bound) => (&self.plans, &**bound),
            Document::Cached => (&self.cached, &[][..]),
        };
        among.find(&key(query, shape(ask, bound)?, role), SystemTime::now()).ok()
    }

    /// Whether `ask` has a plan here that can be served.
    pub fn holds(&self, ask: &Ask<'_>, role: &str) -> bool {
        self.find(ask, role).is_some_and(|plan| match &plan.served.reads {
            Reads::Fields(fields) => !fields.iter().any(|field| field.run.closed()),
            Reads::Cached(_) => true,
        })
    }

    /// Keeps `plan` for `ask`, whose variables `bound` the plan binds: none for a cached answer.
    /// False when it is not kept.
    pub fn keep(&self, ask: &Ask<'_>, role: &str, bound: Vec<Box<str>>, plan: Kept<Served>) -> bool {
        let query = document(ask);
        let (among, how) = match &plan.served.reads {
            Reads::Fields(_) => (&self.plans, Document::Run(bound.into())),
            Reads::Cached(_) => (&self.cached, Document::Cached),
        };
        let names = if let Document::Run(names) = &how { &**names } else { &[] };
        let Some(shape) = shape(ask, names) else { return false };
        if !among.keep(key(query, shape, role), plan) {
            return false;
        }
        let mut held = locked(&self.documents);
        if held.len() >= MAX_NAMES {
            held.clear();
        }
        held.insert(query, how);
        true
    }

    /// The versions in force from now on; a plan of any other is gone.
    pub fn publish(&self, epochs: &Epochs) {
        self.plans.publish(epochs.clone());
        self.cached.publish(epochs.clone());
    }

    /// How many reads are kept.
    pub fn len(&self) -> usize {
        self.plans.len() + self.cached.len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

fn key(query: Digest, shape: Digest, role: &str) -> Key {
    let none = [0; 32];
    Key { stage: Stage::GraphQl, query, shape, role: role.into(), entitlement: none, domains: none }
}

/// The document without the values written in it (written.rs): texts that differ only in them are
/// one document, whose plan binds each, or holds it in its shape.
fn document(ask: &Ask<'_>) -> Digest {
    let mut digester = Digester::default();
    let (query, mut from) = (ask.body.query.as_bytes(), 0);
    for at in &ask.body.written {
        digester.part(b'q', &query[from..at.start]);
        digester.open(b'v', 0);
        from = at.end;
    }
    digester.part(b'q', &query[from..]);
    if let Some(operation) = &ask.body.operation {
        digester.part(b'o', operation.as_bytes());
    }
    digester.finish()
}

/// Each variable, and each value written in the text, by its value as it was sent, or by its kind
/// when the plan binds it.
fn shape(ask: &Ask<'_>, bound: &[Box<str>]) -> Option<Digest> {
    let mut digester = Digester::default();
    let variables = ask.body.variables.iter().map(|(name, text)| (Cow::Borrowed(&**name), *text));
    for (name, text) in variables.chain(ask.body.values_written()) {
        digester.part(b'n', name.as_bytes());
        if bound.iter().any(|b| **b == *name) {
            bindable(text)?;
            digester.open(if text.starts_with('"') { b's' } else { b'i' }, 0);
        } else {
            digester.part(b'=', text.as_bytes());
        }
    }
    Some(digester.finish())
}

/// How a secured deployment's callers are known.
pub struct Secured {
    pub principals: Arc<Principals>,
    /// The access stamps as this worker's watcher last read them.
    pub watch: Arc<Watch>,
    /// The authentication configuration's generation.
    pub rules: u64,
}

/// The headers, after its Date, of an answer that says how old it is.
pub struct HitHeaders {
    /// Before its age and after it.
    pub own: [Box<[u8]>; 2],
    /// For a page of another origin: before its age, between the two, and after the origin.
    pub to_origin: [Box<[u8]>; 3],
}

/// Everything a request is served with, published whole.
pub struct Front {
    /// None: every caller is the anonymous one, acting in `home` in the roles it names.
    pub secured: Option<Secured>,
    pub home: Arc<str>,
    /// Each org served here, with the model stamp its runtime was loaded at.
    pub orgs: HashMap<Arc<str>, (Arc<Org>, u64)>,
    pub anonymous: Arc<str>,
    pub timeout: Duration,
    /// Whether an answer has a Date.
    pub dated: bool,
    /// The rows Python reads of a statement before it answers: one that fails within them fails
    /// the request, so nothing of an answer is sent before they are past.
    pub batch_rows: u64,
    /// An answer's headers after its Date.
    pub headers: Box<[u8]>,
    /// Those for a page of another origin, before and after the origin itself.
    pub origin_headers: (Box<[u8]>, Box<[u8]>),
    /// Those of an answer the response cache gave.
    pub hit_headers: HitHeaders,
    pub access_log: bool,
}

/// A served request, for the server's access log.
#[derive(Debug, PartialEq, Eq)]
pub struct LogLine {
    pub client: SocketAddr,
    pub status: u16,
}

/// One worker's adapter: what Python last published, and what is owed to it.
pub struct Adapter {
    front: RwLock<Option<Arc<Front>>>,
    /// The org each `Host` named, as Python read it.
    hosts: Mutex<HashMap<Box<str>, Option<Arc<str>>>>,
    /// Proves that a failure's name is this adapter's.
    secret: Box<str>,
    failures: Mutex<HashMap<u64, (usize, Fault)>>,
    failed: AtomicU64,
    served: AtomicU64,
    log: Mutex<Vec<LogLine>>,
    /// The root fields whose rows failed part way, and why, for Python's log.
    cut: Mutex<Vec<(String, String)>>,
    egress: Mutex<HashMap<Arc<str>, u64>>,
    pub(crate) stopping: Notify,
}

impl Adapter {
    pub fn new(secret: &str) -> Self {
        Self {
            front: RwLock::new(None),
            hosts: Mutex::default(),
            secret: secret.into(),
            failures: Mutex::default(),
            failed: AtomicU64::new(0),
            served: AtomicU64::new(0),
            log: Mutex::default(),
            cut: Mutex::default(),
            egress: Mutex::default(),
            stopping: Notify::new(),
        }
    }

    /// Ends the statements in flight, as at their deadline: the server is stopping.
    pub fn expire(&self) {
        self.stopping.notify_waiters();
    }

    /// What the next request is served with; None: every request is Python's.
    pub fn publish(&self, front: Option<Front>) {
        let front = front.map(Arc::new);
        // Dropped after the lock is free: it may be the last holder of much.
        let _old = mem::replace(&mut *self.front.write().unwrap_or_else(PoisonError::into_inner), front);
    }

    pub fn front(&self) -> Option<Arc<Front>> {
        self.front.read().unwrap_or_else(PoisonError::into_inner).clone()
    }

    /// Remembers the org `host` names by itself.
    pub fn host(&self, host: &str, org: Option<&str>) {
        let mut hosts = locked(&self.hosts);
        if hosts.len() >= MAX_NAMES {
            hosts.clear();
        }
        hosts.insert(host.into(), org.map(Into::into));
    }

    /// The org `ask` names, by its host or else by name; None when Python has not read its host.
    pub(crate) fn named_org(&self, ask: &Ask<'_>) -> Option<Option<Arc<str>>> {
        let of_host = locked(&self.hosts).get(ask.host.unwrap_or_default())?.clone();
        Some(of_host.or_else(|| ask.org.map(Into::into)))
    }

    /// Holds the `failure` of the root field numbered `field` for Python to raise. The header that
    /// names it.
    pub(crate) fn fail(&self, field: usize, failure: Fault) -> String {
        let number = self.failed.fetch_add(1, Ordering::Relaxed);
        let mut failures = locked(&self.failures);
        // One Python never asked for: its request was refused before it read anything.
        if failures.len() >= MAX_NAMES {
            failures.clear();
        }
        failures.insert(number, (field, failure));
        format!("{FAILURE_HEADER}: {}{number}\r\n", self.secret)
    }

    /// The failure `named` is the name of, once, and the number of the root field that failed.
    pub fn take_failure(&self, named: &str) -> Option<(usize, Fault)> {
        let number = named.strip_prefix(&*self.secret)?.parse().ok()?;
        locked(&self.failures).remove(&number)
    }

    pub(crate) fn count(&self, org: &Arc<str>, bytes: u64, line: Option<LogLine>) {
        self.served.fetch_add(1, Ordering::Relaxed);
        *locked(&self.egress).entry(org.clone()).or_default() += bytes;
        if let Some(line) = line {
            locked(&self.log).push(line);
        }
    }

    /// The requests answered here since the start.
    pub fn served(&self) -> u64 {
        self.served.load(Ordering::Relaxed)
    }

    /// The requests answered since the last call, for the access log.
    pub fn take_log(&self) -> Vec<LogLine> {
        mem::take(&mut *locked(&self.log))
    }

    pub(crate) fn cut_short(&self, name: String, why: String) {
        locked(&self.cut).push((name, why));
    }

    /// The root fields that failed part way since the last call, each with why.
    pub fn take_cut(&self) -> Vec<(String, String)> {
        mem::take(&mut *locked(&self.cut))
    }

    /// The body bytes sent to each org's clients since the last call.
    pub fn take_egress(&self) -> HashMap<Arc<str>, u64> {
        mem::take(&mut *locked(&self.egress))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::json;
    use ops_plans::{Destination, ModelVersion};

    fn epochs() -> Epochs {
        let model = ModelVersion { boot: "b".into(), schema: 1 };
        Epochs { model, governance: 1, replicas: 1, hot: 1, views: 1, sources: 1, engine: 1 }
    }

    fn org() -> Org {
        let org = Org::new("o".into(), Room { entries: 16, bytes: 1 << 20 });
        org.publish(&epochs());
        org
    }

    fn plan() -> Kept<Served> {
        Kept {
            epochs: Arc::new(epochs()),
            valid_until: None,
            destination: Destination { source_id: "s".into(), pool: "s".into() },
            role_limit_ms: None,
            served: Served { reads: Reads::Fields(Vec::new()), recorder: None, tracer: None },
            bytes: 0,
        }
    }

    fn body(query: &str) -> String {
        format!(r#"{{"query":{}}}"#, json::quoted(query))
    }

    fn with<T>(query: &str, then: impl FnOnce(&Ask<'_>) -> T) -> T {
        let sent = body(query);
        then(&Ask::of(&[], json::body(sent.as_bytes()).unwrap()).unwrap())
    }

    const BY_ID: &str = "{ a(where: {id: {_eq: VALUE}, zone: {_neq: \"z\"}}) { id } }";

    fn by_id(value: &str) -> String {
        BY_ID.replace("VALUE", value)
    }

    #[test]
    fn texts_that_differ_only_in_a_bound_value_share_one_plan() {
        let org = org();
        assert!(with(&by_id("5"), |ask| org.keep(ask, "r", vec!["0".into()], plan())));
        let kept = with(&by_id("5"), |ask| org.find(ask, "r")).expect("kept");
        for other in ["7", "-3", "2147483647"] {
            let found = with(&by_id(other), |ask| org.find(ask, "r")).expect(other);
            assert!(Arc::ptr_eq(&kept, &found), "{other}");
        }
        // The value it does not bind is its key's; another kind, or another text, another plan.
        for other in [
            by_id("\"5\""),
            by_id("5.5"),
            by_id("2147483648"),
            by_id("5").replace("\"z\"", "\"y\""),
            by_id("5").replace("id }", "zone }"),
        ] {
            assert!(with(&other, |ask| org.find(ask, "r")).is_none(), "{other}");
        }
    }

    #[test]
    fn a_value_the_plan_reads_stays_in_its_key() {
        let org = org();
        assert!(with(&by_id("5"), |ask| org.keep(ask, "r", vec![], plan())));
        assert!(with(&by_id("5"), |ask| org.find(ask, "r")).is_some());
        assert!(with(&by_id("7"), |ask| org.find(ask, "r")).is_none());
    }

    #[test]
    fn each_text_reads_its_own_values() {
        with(&by_id("7"), |ask| {
            assert_eq!(ask.body.variable("0"), Some("7"));
            assert_eq!(ask.body.variable("1"), Some("\"z\""));
            assert_eq!(ask.body.variable("2"), None);
        });
        let sent = r#"{"query":"{ a }","variables":{"0":1}}"#;
        assert!(json::body(sent.as_bytes()).is_none(), "a variable named as a written value is");
    }
}
