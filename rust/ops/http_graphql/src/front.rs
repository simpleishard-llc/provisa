// What Python publishes for the adapter to serve with, and what the adapter holds for Python.

use std::collections::HashMap;
use std::future::Future;
use std::mem;
use std::net::SocketAddr;
use std::pin::Pin;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, RwLock};
use std::time::{Duration, SystemTime};

use ops_bind::Template;
use ops_pgexec::{After, Failure, RawResult, Session};
use ops_plans::{Digest, Digester, Epochs, Kept, KeptPlans, Key, Registry, Room, Stage};
use ops_token::Principals;
use tokio::sync::Notify;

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

/// A root field's answer, as its place in the document holds it.
#[derive(Debug, PartialEq, Eq)]
pub struct Encoded {
    pub body: Vec<u8>,
    /// What the request's audit record counts; None for an aggregate, which counts none.
    pub rows: Option<u64>,
    /// What the statement's own audit record counts: the rows the source gave.
    pub read: u64,
}

/// The rows are not written here: Python answers the request.
#[derive(Debug, PartialEq, Eq)]
pub struct NotHere;

pub trait Encoder: Send + Sync {
    /// `zone`: the result's session's (`Facts::zone`).
    fn encode(&self, result: RawResult, zone: Option<&str>) -> Result<Encoded, NotHere>;
    /// Whether `result` is better encoded off the event loop.
    fn is_long(&self, result: &RawResult) -> bool;
}

/// One record a request owes.
#[derive(Debug)]
pub struct Pending {
    pub user_id: Arc<str>,
    pub duration: Duration,
    pub at: SystemTime,
    pub rows: u64,
}

/// Takes the records of one plan, each already complete but for its `Pending`.
pub trait Recorder: Send + Sync {
    /// Gives the record back when the queue is full. `Err(None)`: nothing drains it.
    fn record(&self, record: Pending) -> Result<(), Option<Pending>>;
}

/// One root field of a kept read.
pub struct Field {
    /// Its place in the document: `"name":`.
    pub open: Box<[u8]>,
    pub template: Template,
    pub connections: Arc<dyn Connections>,
    pub encoder: Arc<dyn Encoder>,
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
}

/// Takes what the server's span and the metrics of each of a plan's requests are written from.
pub trait Tracer: Send + Sync {
    /// Whether there is room for one more. Without it a request is Python's, so each is counted.
    fn ready(&self) -> bool;
    fn answered(&self, seen: Seen);
}

pub struct Served {
    pub fields: Vec<Field>,
    pub recorder: Option<Arc<dyn Recorder>>,
    /// None when nothing is traced or counted.
    pub tracer: Option<Arc<dyn Tracer>>,
}

/// What one org's reads are served from: its kept plans, and which of a document's variables
/// they bind.
pub struct Org {
    pub id: Arc<str>,
    pub plans: Registry<Epochs, Kept<Served>>,
    bound: Mutex<HashMap<Digest, Arc<[Box<str>]>>>,
}

fn locked<T>(held: &Mutex<T>) -> MutexGuard<'_, T> {
    held.lock().unwrap_or_else(PoisonError::into_inner)
}

impl Org {
    pub fn new(id: Arc<str>, room: Room) -> Self {
        Self { id, plans: Registry::new(room), bound: Mutex::default() }
    }

    /// What `ask`'s plan for `role` is found by; None when nothing is kept of its document.
    pub fn key(&self, ask: &Ask<'_>, role: &str) -> Option<Key> {
        let query = document(ask);
        let bound = locked(&self.bound).get(&query)?.clone();
        shape(ask, &bound).map(|shape| key(query, shape, role))
    }

    /// Whether `ask` has a plan here that can be served.
    pub fn holds(&self, ask: &Ask<'_>, role: &str) -> bool {
        self.key(ask, role)
            .and_then(|key| self.plans.find(&key, SystemTime::now()).ok())
            .is_some_and(|plan| !plan.served.fields.iter().any(|field| field.connections.closed()))
    }

    /// Keeps `plan` for `ask`, whose variables `bound` the plan binds. False when it is not kept.
    pub fn keep(&self, ask: &Ask<'_>, role: &str, bound: Vec<Box<str>>, plan: Kept<Served>) -> bool {
        let query = document(ask);
        let Some(shape) = shape(ask, &bound) else { return false };
        if !self.plans.keep(key(query, shape, role), plan) {
            return false;
        }
        let mut held = locked(&self.bound);
        if held.len() >= MAX_NAMES {
            held.clear();
        }
        held.insert(query, bound.into());
        true
    }
}

fn key(query: Digest, shape: Digest, role: &str) -> Key {
    let none = [0; 32];
    Key { stage: Stage::GraphQl, query, shape, role: role.into(), entitlement: none, domains: none }
}

fn document(ask: &Ask<'_>) -> Digest {
    let mut digester = Digester::default();
    digester.part(b'q', ask.body.query.as_bytes());
    if let Some(operation) = &ask.body.operation {
        digester.part(b'o', operation.as_bytes());
    }
    digester.finish()
}

/// Each variable by its value as it was sent, or by its kind when the plan binds it.
fn shape(ask: &Ask<'_>, bound: &[Box<str>]) -> Option<Digest> {
    let mut digester = Digester::default();
    for (name, text) in &ask.body.variables {
        digester.part(b'n', name.as_bytes());
        if bound.iter().any(|b| **b == **name) {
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
    /// The control plane's own, for the read of the access stamps.
    pub connections: Arc<dyn Connections>,
    /// The authentication configuration's generation.
    pub rules: u64,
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
    /// An answer's headers after its Date.
    pub headers: Box<[u8]>,
    /// Those for a page of another origin, before and after the origin itself.
    pub origin_headers: (Box<[u8]>, Box<[u8]>),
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
    failures: Mutex<HashMap<u64, (usize, Failure)>>,
    failed: AtomicU64,
    served: AtomicU64,
    log: Mutex<Vec<LogLine>>,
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
    pub(crate) fn fail(&self, field: usize, failure: Failure) -> String {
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
    pub fn take_failure(&self, named: &str) -> Option<(usize, Failure)> {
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

    /// The body bytes sent to each org's clients since the last call.
    pub fn take_egress(&self) -> HashMap<Arc<str>, u64> {
        mem::take(&mut *locked(&self.egress))
    }
}
