// What Python publishes for the adapter to serve with, and what the adapter holds for Python.

use std::any::Any;
use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::mem;
use std::net::SocketAddr;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, PoisonError, RwLock};
use std::time::{Duration, SystemTime};

use ops_bind::Template;
use ops_pgexec::Cancelled;
use ops_plans::{Digest, Digester, Stage};
use ops_redis::Store;
use ops_token::{Principals, Watch};
use tokio::sync::Notify;

use crate::core::org::locked;
use crate::core::{Fault, Meter, Named, Passes, Recorder, Replica, Run, Servable, Stop, Teller};
use crate::http::{Ask, Headers, Surface, FAILURE_HEADER};
use crate::json::bindable;
use crate::rate::Rates;
use crate::sessions::Sessions;
use crate::stats::FieldStats;

/// The most names of hosts, and failures held for Python, at a time. Past it they are learned
/// again.
const MAX_NAMES: usize = 4096;
/// The most Bolt RUNs whose span and metrics are still to be taken: about 20 MB, and the RUNs of
/// several seconds at the most a server was seen to answer. Past them a RUN is Python's, which
/// writes its own.
const MOST_RUNS: usize = 262_144;

/// One root field of a kept read.
pub struct Field {
    /// Its place in the document: `"name":`.
    pub open: Box<[u8]>,
    pub template: Template,
    pub run: Run,
    /// The row limit that bounds it, when the statement's own LIMIT does not: a read that fills
    /// it has Python look for the row after.
    pub cut_at: Option<u64>,
    /// The replicas its statement reads, judged for each request.
    pub replicas: Vec<Replica>,
    /// None when its record would be read by nobody.
    pub recorder: Option<Arc<dyn Recorder>>,
    /// Its part of the query stats; None when its role may not be shown them (REQ-2155), and for a
    /// SQL request's statement.
    pub stats: Option<FieldStats>,
}

/// A served request as its span and its metrics have it.
#[derive(Debug)]
pub struct Seen {
    pub client: SocketAddr,
    /// The server's address the client reached.
    pub dialled: SocketAddr,
    pub host: Option<Box<str>>,
    pub agent: Option<Box<str>>,
    /// A `GET`'s query string, as this request sent it.
    pub string: Option<Box<str>>,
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
    /// Whether its role may be shown the query stats.
    pub stats: bool,
}

/// A SQL or a Cypher request's answer the response cache keeps, encoded as Python last wrote it
/// (provisa/cache/encoded.py).
pub struct Encoded {
    pub store: Arc<Store>,
    /// Its entry in the store, without which none of the rest is an answer.
    pub entry: Box<str>,
    /// What says when it was kept.
    pub meta: Box<str>,
    /// The hash of its encoded forms, and the name this one has there.
    pub beside: Box<str>,
    pub field: Box<str>,
    /// What of the document stands before each of its parts, and after the last.
    pub around: Vec<Box<[u8]>>,
}

/// A kept SQL or Cypher read: its one statement, and what of its answer is the same each time.
pub struct Statement {
    /// Its `open` is all of the document before the rows.
    pub read: Field,
    /// What follows the rows, but for the document's last brace.
    pub tail: Box<[u8]>,
    /// Whether the document says its warnings too, as SQL's does; Cypher's are its head's alone.
    pub says_warnings: bool,
    /// The role's own value of each session variable the statement reads, for a caller whose
    /// session holds none of that name.
    pub constants: Vec<(Box<str>, Box<str>)>,
    /// The document's end: its last brace, or nothing where its rows' encoder writes it all.
    pub close: Box<[u8]>,
}

/// What answers a kept read.
pub enum Reads {
    /// Its statements, run.
    Fields(Vec<Field>),
    /// A SQL or a Cypher request's one statement, run.
    Statement(Box<Statement>),
    /// The response cache; Python when it keeps no answer now.
    Cached(Cached),
    /// As `Cached`, of a SQL or a Cypher request.
    Encoded(Encoded),
    /// A Bolt RUN's one statement, whose rows are records.
    Bolt(Box<crate::bolt::Read>),
}

/// The role's requests a second (REQ-369): the bucket it is counted in, and its limit.
pub struct Rate {
    pub bucket: Box<str>,
    pub limit: u32,
}

/// The window a role's requests a second are counted over.
pub const RATE_WINDOW_S: f64 = 1.0;

pub struct Served {
    pub reads: Reads,
    /// None when the role has no limit on its requests a second.
    pub rate: Option<Rate>,
    pub recorder: Option<Arc<dyn Recorder>>,
    /// None when nothing is traced or counted.
    pub tracer: Option<Arc<dyn Tracer>>,
    /// Of a Cypher read, whose caller's graph session may hold rows of its own: what says the
    /// session is empty, and the org schema it is kept in.
    pub sessions: Option<(Arc<Sessions>, Box<str>)>,
}

impl Served {
    /// Whether a request of it that asks for the query stats is answered with them here; one that
    /// is not is Python's, which refuses it when its role may not be shown them.
    pub fn shows_stats(&self) -> bool {
        match &self.reads {
            Reads::Fields(fields) => fields.iter().all(|field| field.stats.is_some()),
            Reads::Cached(cached) => cached.stats,
            Reads::Statement(_) | Reads::Encoded(_) | Reads::Bolt(_) => false,
        }
    }
}

impl Servable for Served {
    fn cached(&self) -> bool {
        matches!(self.reads, Reads::Cached(_) | Reads::Encoded(_))
    }

    fn closed(&self) -> bool {
        let closed =
            |field: &Field| field.run.closed() || field.replicas.iter().any(|replica| replica.facts.retired());
        match &self.reads {
            Reads::Fields(fields) => fields.iter().any(closed),
            Reads::Statement(statement) => closed(&statement.read),
            Reads::Bolt(read) => read.closed(),
            Reads::Cached(_) | Reads::Encoded(_) => false,
        }
    }
}

/// One org's kept reads, every front's.
pub type Org = crate::core::Org<Served>;

impl Named for Ask<'_> {
    fn stage(&self) -> Stage {
        match self.surface {
            Surface::GraphQl => Stage::GraphQl,
            Surface::Sql => Stage::Sql,
            Surface::Cypher => Stage::Cypher,
            Surface::Sparql => Stage::Sparql,
            Surface::Rest => Stage::Rest,
            Surface::JsonApi => Stage::JsonApi,
            Surface::OData => Stage::OData,
        }
    }

    /// The document without the values written in it (written.rs): texts that differ only in them
    /// are one document, whose plan binds each, or holds it in its shape.
    fn document(&self) -> Digest {
        let mut digester = Digester::default();
        let (query, mut from) = (self.body.query.as_bytes(), 0);
        for at in &self.body.written {
            digester.part(b'q', &query[from..at.start]);
            digester.open(b'v', 0);
            from = at.end;
        }
        digester.part(b'q', &query[from..]);
        if let Some(operation) = &self.body.operation {
            digester.part(b'o', operation.as_bytes());
        }
        if let Some((paged, given)) = self.body.sql {
            digester.part(b'p', &[paged.into(), given.into()]);
        }
        if let Some(asked) = &self.body.sparql {
            digester.part(b'r', &asked.parts());
        }
        digester.finish()
    }

    /// Each variable, and each value written in the text, by its value as it was sent, or by its
    /// kind when the plan binds it.
    fn shape(&self, bound: &[Box<str>]) -> Option<Digest> {
        let mut digester = Digester::default();
        let variables = self.body.variables.iter().map(|(name, text)| (Cow::Borrowed(&**name), *text));
        for (name, text) in variables.chain(self.body.values_written()) {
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
}

/// How a secured deployment's callers are known.
pub struct Secured {
    pub principals: Arc<Principals>,
    /// The access stamps as this worker's watcher last read them.
    pub watch: Arc<Watch>,
    /// The authentication configuration's generation.
    pub rules: u64,
}

/// A stretch of an answer's headers as they are sent, or the place of a value of its own.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Piece {
    Text(Box<[u8]>),
    /// The document's length, in bytes.
    Length,
    /// How old the response cache's answer is, in seconds.
    Age,
    /// What the answer says of itself (`X-Provisa-Warnings`).
    Warned,
    /// The page of another origin it goes to.
    Origin,
}

/// An answer's headers after its Date: to its own origin's client, and to a page of another.
#[derive(Clone)]
pub struct Written {
    pub own: Arc<[Piece]>,
    pub to_origin: Arc<[Piece]>,
}

/// How one front's requests are answered.
#[derive(Clone)]
pub struct Answers {
    pub timeout: Duration,
    pub headers: Written,
    /// Those of an answer the response cache gave, which says how old it is.
    pub hit: Written,
    /// Those of an answer that says something of itself.
    pub warned: Written,
}

/// Everything a request is served with, published whole.
pub struct Front {
    /// None: every caller is the anonymous one, acting in `home` in the roles it names.
    pub secured: Option<Secured>,
    pub home: Arc<str>,
    /// Each org served here, with the model stamp its runtime was loaded at.
    pub orgs: HashMap<Arc<str>, (Arc<Org>, u64)>,
    pub anonymous: Arc<str>,
    /// Each surface's: GraphQL's, SQL's, Cypher's, SPARQL's one for each form of its answer, in the
    /// order of `sparql::Format`, REST's, JSON:API's and OData's.
    pub answers: [Answers; 10],
    /// Whether an answer has a Date.
    pub dated: bool,
    /// The rows Python reads of a statement before it answers: one that fails within them fails
    /// the request, so nothing of an answer is sent before they are past.
    pub batch_rows: u64,
    pub access_log: bool,
    /// Where this worker counts each role's requests, Python's own path's too.
    pub rates: Arc<Rates>,
}

impl Front {
    /// How `ask` is answered. A SPARQL read is kept only of a request whose SELECT and ASK are
    /// answered in one form, or of a SELECT (provisa/api/http_sparql.py): the SELECT's is its own.
    pub fn answers(&self, ask: &Ask<'_>) -> &Answers {
        match ask.surface {
            Surface::GraphQl => &self.answers[0],
            Surface::Sql => &self.answers[1],
            Surface::Cypher => &self.answers[2],
            Surface::Sparql => &self.answers[3 + ask.body.sparql.map_or(0, |asked| asked.select.index())],
            Surface::Rest => &self.answers[7],
            Surface::JsonApi => &self.answers[8],
            Surface::OData => &self.answers[9],
        }
    }
}

/// A served request, for the server's access log.
#[derive(Debug, PartialEq, Eq)]
pub struct LogLine {
    pub client: SocketAddr,
    pub method: &'static str,
    /// As it was sent, its query string with it.
    pub target: Box<str>,
    pub status: u16,
}

/// A Bolt RUN answered while its connection's socket was lent, as its span and its metrics have it.
pub struct RunSeen {
    /// What Python says of each answer of its read.
    pub facts: Arc<dyn Any + Send + Sync>,
    pub org: Arc<str>,
    pub at: SystemTime,
    pub took: Duration,
    /// None when its first rows were not all of them.
    pub rows: Option<u64>,
}

/// An answer that ends when the server stops, for as long as this is held.
pub struct Live {
    adapter: Arc<Adapter>,
    number: u64,
}

impl Drop for Live {
    fn drop(&mut self) {
        locked(&self.adapter.live).remove(&self.number);
    }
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
    /// The requests that were Python's, by why.
    pub(crate) passes: Passes,
    log: Mutex<Vec<LogLine>>,
    /// The root fields whose rows failed part way, and why, for Python's log.
    cut: Mutex<Vec<(String, String)>>,
    /// Says what is told of a statement that failed part way.
    pub(crate) teller: Arc<dyn Teller>,
    egress: Meter,
    /// Each org's sources a kept read's statement was sent to since Python last took them: each
    /// counts as answered (REQ-2404, amended 2026-12-23), as a read Python compiles does.
    answered: Mutex<HashSet<(Arc<str>, Arc<str>)>>,
    pub(crate) stopping: Notify,
    /// The number of the model in force (`provisa/core/model_epochs.py`); 0 while no connection's
    /// socket is lent.
    number: AtomicU64,
    /// The RUNs answered while their connections' sockets were lent.
    lent: AtomicU64,
    /// Those whose answers are open, and the number the last was given.
    live: Mutex<HashMap<u64, Stop>>,
    lived: AtomicU64,
    runs: Mutex<Vec<RunSeen>>,
}

impl Adapter {
    pub fn new(secret: &str, teller: Arc<dyn Teller>) -> Self {
        Self {
            front: RwLock::new(None),
            hosts: Mutex::default(),
            secret: secret.into(),
            failures: Mutex::default(),
            failed: AtomicU64::new(0),
            served: AtomicU64::new(0),
            passes: Passes::default(),
            log: Mutex::default(),
            cut: Mutex::default(),
            teller,
            egress: Meter::default(),
            answered: Mutex::default(),
            stopping: Notify::new(),
            number: AtomicU64::new(0),
            lent: AtomicU64::new(0),
            live: Mutex::default(),
            lived: AtomicU64::new(0),
            runs: Mutex::default(),
        }
    }

    /// The model in force is the one numbered `number`; 0: a lent socket is given back at its next
    /// message. Once this returns, no message that comes is answered under another.
    pub fn under(&self, number: u64) {
        self.number.store(number, Ordering::SeqCst);
    }

    pub(crate) fn number(&self) -> u64 {
        self.number.load(Ordering::SeqCst)
    }

    /// `stop` is told when the server stops, for as long as what is returned is held.
    pub(crate) fn live(adapter: &Arc<Self>, stop: &Stop) -> Live {
        let number = adapter.lived.fetch_add(1, Ordering::Relaxed);
        locked(&adapter.live).insert(number, stop.clone());
        Live { adapter: adapter.clone(), number }
    }

    /// So many bytes are sent to a client of `org`.
    pub(crate) fn meter(&self, org: &Arc<str>, bytes: usize) {
        self.egress.add(org, bytes as u64);
    }

    pub(crate) fn count_lent(&self) {
        self.lent.fetch_add(1, Ordering::Relaxed);
    }

    /// The RUNs answered while their connections' sockets were lent, since the start.
    pub fn lent(&self) -> u64 {
        self.lent.load(Ordering::Relaxed)
    }

    /// Whether there is room for one more (`saw_run`). Without it a RUN is Python's, so each is
    /// counted.
    pub(crate) fn sees_runs(&self) -> bool {
        locked(&self.runs).len() < MOST_RUNS
    }

    pub(crate) fn saw_run(&self, seen: RunSeen) {
        locked(&self.runs).push(seen);
    }

    /// The RUNs answered since the last call whose span or metrics are to be written.
    pub fn take_runs(&self) -> Vec<RunSeen> {
        mem::take(&mut *locked(&self.runs))
    }

    /// Ends the statements in flight, as at their deadline: the server is stopping.
    pub fn expire(&self) {
        self.stopping.notify_waiters();
        for stop in locked(&self.live).values() {
            stop.cancel(Cancelled::Deadline);
        }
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

    /// The org `headers` name, by the host or else by name; None when Python has not read its host.
    pub(crate) fn named_org(&self, headers: &Headers<'_>) -> Option<Option<Arc<str>>> {
        let of_host = locked(&self.hosts).get(headers.host.unwrap_or_default())?.clone();
        Some(of_host.or_else(|| headers.org.map(Into::into)))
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
        self.egress.add(org, bytes);
        if let Some(line) = line {
            locked(&self.log).push(line);
        }
    }

    /// A RUN is answered here, whose bytes its own front meters.
    pub(crate) fn count_run(&self) {
        self.served.fetch_add(1, Ordering::Relaxed);
    }

    /// The requests answered here since the start.
    pub fn served(&self) -> u64 {
        self.served.load(Ordering::Relaxed)
    }

    /// The requests that were Python's since the last call, by why.
    pub fn take_passes(&self) -> Vec<(&'static str, u64)> {
        self.passes.take()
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
        self.egress.take()
    }

    /// `org`'s source `source_id` was sent a kept read's statement. The engine's own reads name no
    /// source: Python's own path counts none of them either.
    pub(crate) fn asked(&self, org: &Arc<str>, source_id: &Arc<str>) {
        if source_id.is_empty() {
            return;
        }
        locked(&self.answered).insert((org.clone(), source_id.clone()));
    }

    /// Each org's sources sent a kept read's statement since the last call, as (org, source).
    pub fn take_answered(&self) -> Vec<(Arc<str>, Arc<str>)> {
        mem::take(&mut *locked(&self.answered)).into_iter().collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::json;
    use ops_plans::{Destination, Epochs, Kept, ModelVersion, Room};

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
            tables: [].into(),
            role_limit_ms: None,
            served: Served { reads: Reads::Fields(Vec::new()), rate: None, recorder: None, tracer: None, sessions: None },
            bytes: 0,
        }
    }

    fn body(query: &str) -> String {
        format!(r#"{{"query":{}}}"#, json::quoted(query))
    }

    fn with<T>(query: &str, then: impl FnOnce(&Ask<'_>) -> T) -> T {
        let sent = body(query);
        then(&Ask::of("/data/graphql", &[], sent.as_bytes()).unwrap())
    }

    fn asked<T>(sent: &str, then: impl FnOnce(&Ask<'_>) -> T) -> T {
        then(&Ask::of("/data/sql", &[("content-type", "application/json")], sent.as_bytes()).unwrap())
    }

    #[test]
    fn a_statement_s_bound_values_share_one_plan() {
        let org = org();
        let sent = |id: &str, zone: &str| format!(r#"{{"sql":"s","params":[{id},{zone}]}}"#);
        assert!(asked(&sent("5", "\"z\""), |ask| org.keep(ask, "r", vec!["$1".into()], plan())));
        assert!(asked(&sent("7", "\"z\""), |ask| org.find(ask, "r")).is_some());
        for other in [
            sent("\"7\"", "\"z\""),
            sent("7.5", "\"z\""),
            sent("7", "\"y\""),
            r#"{"sql":"s","params":[5,"z"],"paged":true}"#.into(),
            r#"{"sql":"s","params":[5]}"#.into(),
            r#"{"sql":"s"}"#.into(),
            r#"{"sql":"t","params":[5,"z"]}"#.into(),
        ] {
            assert!(asked(&other, |ask| org.find(ask, "r")).is_none(), "{other}");
        }
        assert!(asked(&sent("5", "\"z\""), |ask| org.find(ask, "q")).is_none());
        // The same words of another front are another document.
        assert!(asked(r#"{"sql":"{ a }"}"#, |ask| org.keep(ask, "r", vec![], plan())));
        assert!(with("{ a }", |ask| org.find(ask, "r")).is_none());
    }

    const BY_ID: &str = "{ a(where: {id: {_eq: VALUE}, zone: {_neq: \"z\"}}) { id } }";

    fn by_id(value: &str) -> String {
        BY_ID.replace("VALUE", value)
    }

    /// Replica facts that say nothing, until nobody re-reads them.
    struct Unread(AtomicU64);

    impl crate::core::Judges for Unread {
        fn answers(
            &self,
            _key: &[String],
            _ask: ops_freshness::Read<'_>,
        ) -> (ops_freshness::Verdict, Option<ops_freshness::Copied>) {
            (ops_freshness::Verdict::Python, None)
        }

        fn retired(&self) -> bool {
            self.0.load(Ordering::Relaxed) > 0
        }
    }

    /// Runs nothing.
    struct Idle;

    impl crate::core::Statements for Idle {
        fn ready(self: Arc<Self>, _bound: ops_bind::Bound) -> Option<crate::core::Ready> {
            None
        }

        fn closed(&self) -> bool {
            false
        }
    }

    #[test]
    fn a_read_whose_replica_facts_are_retired_is_python_s_to_keep_again() {
        let (org, facts) = (org(), Arc::new(Unread(AtomicU64::new(0))));
        let written = ops_bind::Written::new(&["SELECT 1"], &[], ops_bind::Style::Dollar, 0, None, None).unwrap();
        let replica = Replica {
            facts: facts.clone(),
            key: Arc::new(vec!["s".into(), "public".into(), "t".into()]),
            rule: ops_freshness::Rule::Standing,
            protected: false,
            store: "here".into(),
            warning: Arc::new([]),
        };
        let field = Field {
            open: (*b"\"a\":").into(),
            template: Template::new(Arc::new(written), Arc::new([])).unwrap(),
            run: Run { statements: Arc::new(Idle), encoder: Arc::new(crate::core::Texts { list: true }) },
            cut_at: None,
            replicas: vec![replica],
            recorder: None,
            stats: None,
        };
        let mut kept = plan();
        kept.served.reads = Reads::Fields(vec![field]);
        assert!(with("{ a { id } }", |ask| org.keep(ask, "r", vec![], kept)));
        assert!(with("{ a { id } }", |ask| org.holds(ask, "r")));
        facts.0.store(1, Ordering::Relaxed);
        assert!(!with("{ a { id } }", |ask| org.holds(ask, "r")));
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
    fn a_table_s_reads_that_differ_only_in_a_bound_filter_value_share_one_plan() {
        let org = org();
        let sent = |value: &str, limit: u8| {
            format!(r#"/data/rest/s/o?filter=[{{"field":"id","comparator":"gt","value":{value}}}]&limit={limit}"#)
        };
        let find = |target: &str| org.find(&Ask::of(target, &[], b"").unwrap(), "r").is_some();
        assert!(org.keep(&Ask::of(&sent("5", 1), &[], b"").unwrap(), "r", vec!["0".into()], plan()));
        assert!(find(&sent("7", 1)));
        for other in [sent("\"7\"", 1), sent("7.5", 1), sent("7", 2), sent("7", 1).replace("gt", "lt"), "/data/rest/s/o".into()] {
            assert!(!find(&other), "{other}");
        }
    }

    #[test]
    fn a_value_the_plan_reads_stays_in_its_key() {
        let org = org();
        assert!(with(&by_id("5"), |ask| org.keep(ask, "r", vec![], plan())));
        assert!(with(&by_id("5"), |ask| org.find(ask, "r")).is_some());
        assert!(with(&by_id("7"), |ask| org.find(ask, "r")).is_none());
    }

    /// Of an adapter whose statements do not fail.
    struct Silent;

    impl Teller for Silent {
        fn told(&self, _failure: crate::core::Untold) -> Option<String> {
            None
        }
    }

    #[test]
    fn each_source_a_statement_was_sent_to_is_taken_once() {
        let adapter = Adapter::new("s", Arc::new(Silent));
        let (org, other): (Arc<str>, Arc<str>) = ("o".into(), "p".into());
        for (at, source) in [(&org, "a"), (&org, "a"), (&org, "b"), (&other, "a"), (&org, "")] {
            adapter.asked(at, &source.into());
        }
        let mut taken = adapter.take_answered();
        taken.sort();
        let expected: Vec<(Arc<str>, Arc<str>)> =
            vec![(org.clone(), "a".into()), (org.clone(), "b".into()), (other.clone(), "a".into())];
        assert_eq!(taken, expected);
        assert!(adapter.take_answered().is_empty());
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
