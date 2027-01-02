// provisa._encoders.http_graphql: what Python publishes to the adapter and takes from it
// (provisa/api/http_graphql.py). Nothing here is called while a request is answered but the trait
// implementations, which never take the GIL: a `Py` of a frozen class is read without it.

use pyo3::prelude::*;

#[cfg(unix)]
pub use here::PyAdapter;

/// Where this worker counts each role's requests a second (REQ-369, REQ-2404): Python's middleware
/// and the adapter in one count. Saved to the shared store by Python in the background.
#[pyclass(name = "Rates", module = "provisa._encoders.http_graphql", frozen)]
pub struct PyRates(pub std::sync::Arc<crate::rate::Rates>);

#[pymethods]
impl PyRates {
    #[new]
    fn new() -> Self {
        Self(std::sync::Arc::default())
    }

    /// Admits one request of `key` when fewer than `limit` were within `window_s`: whether it was,
    /// and when it was not the seconds until there is room.
    fn allow(&self, key: &str, limit: u32, window_s: f64) -> PyResult<(bool, f64)> {
        Ok(match self.0.allow(key, limit, window_s, clock()?) {
            Ok(_) => (true, 0.0),
            Err(wait) => (false, wait),
        })
    }

    /// The time it was taken at, and each bucket asked of lately: its key, its window, the
    /// requests admitted here that the shared store has not confirmed, and those it is to let go,
    /// each as its time and its number.
    #[allow(clippy::type_complexity)]
    fn take(&self) -> PyResult<(f64, Vec<(String, f64, Vec<(f64, u64)>, Vec<(f64, u64)>)>)> {
        let at = clock()?;
        let pairs = |stamps: Vec<crate::rate::Stamp>| stamps.into_iter().map(|s| (s.at, s.id)).collect();
        let taken = self.0.take(at).into_iter();
        Ok((at, taken.map(|u| (u.key, u.window, pairs(u.stamps), pairs(u.withdrawn))).collect()))
    }

    /// The shared store was given the requests numbered `saved`, let go those numbered `removed`,
    /// and then held `total` requests of `key` within its window, the oldest at `oldest`.
    #[pyo3(signature = (key, saved, removed, total, oldest))]
    fn settle(&self, key: &str, saved: Vec<u64>, removed: Vec<u64>, total: usize, oldest: Option<f64>) -> PyResult<()> {
        self.0.settle(key, &saved, &removed, total, oldest, clock()?);
        Ok(())
    }
}

/// The time requests are counted at; a system clock before 1970 is raised by name.
fn clock() -> PyResult<f64> {
    crate::rate::now().map_err(|error| pyo3::exceptions::PyRuntimeError::new_err(error.to_string()))
}

/// Windows has no listener for an adapter to answer on.
#[cfg(not(unix))]
#[pyclass(name = "Adapter", module = "provisa._encoders.http_graphql", frozen)]
pub struct PyAdapter;

/// The graph sessions that hold nothing (sessions.rs), as this worker's copies of them say
/// (provisa/api/graph_session_cache.py).
#[pyclass(name = "Sessions", module = "provisa._encoders.http_graphql", frozen)]
pub struct PySessions(pub std::sync::Arc<crate::sessions::Sessions>);

#[pymethods]
impl PySessions {
    #[new]
    fn new() -> Self {
        Self(std::sync::Arc::default())
    }

    /// The session of `user_id` in `schema` holds nothing, and its last-use mark is fresh until
    /// `until`, in seconds since 1970.
    fn empty(&self, schema: &str, user_id: &str, until: f64) {
        self.0.empty(schema, user_id, until);
    }

    /// Nothing is known of that session any more.
    fn forget(&self, schema: &str, user_id: &str) {
        self.0.forget(schema, user_id);
    }

    /// Nor of any.
    fn clear(&self) {
        self.0.clear();
    }
}

#[cfg(unix)]
mod bolt;

#[cfg(unix)]
mod here {
    use std::collections::{HashMap, VecDeque};
    use std::future::poll_fn;
    use std::mem;
    use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
    use std::sync::{Arc, Condvar, Mutex, PoisonError};
    use std::time::{Duration, Instant, UNIX_EPOCH};

    use json_encoder::graph::{Holds, Numbers};
    use json_encoder::kept::{KeptField, KeptWriter, Kind, Plain};
    use json_encoder::rdf::Terms;
    use json_encoder::sparql::{Form, Format, Results};
    use ops_audit::python::{haste, PyQueue};
    use ops_audit::{Bounded, Event, Haste, Queue};
    use ops_bind::python::{given_back, PyTemplate};
    use ops_bind::{Bound as BoundStatement, Value};
    use ops_freshness::python::{PyRule, PyTable};
    use ops_freshness::{Copied, Read as FactsRead, Verdict};
    use ops_pgexec::lender::{Grant, Place, Refused};
    use ops_pgexec::python::{Owner, PyLender};
    use ops_pgexec::{After, Cancelled, Failure, Lent};
    use ops_plans::python::PyEpochs;
    use ops_plans::{Destination, Kept, Room};
    use ops_redis::python::PyStore;
    use ops_sqliteexec::python::PyFile;
    use ops_sqliteexec::{Cell, File};
    use ops_token::python::{PyPrincipals, PyWatch};
    use pyo3::exceptions::PyValueError;
    use pyo3::prelude::*;
    use pyo3::types::{PyBytes, PyList};
    use tokio::sync::mpsc;

    use super::{PyRates, PySessions};
    use crate::core::Stopped;
    use crate::{
        json, Adapter, Answers, Ask, Cached, Cancel, Connection, Connections, Encoded, Encoder, Fault, Field, FieldStats, FileStatements,
        Front, Hold, Judges, Org, Part, Pending, PgStatements, Piece, Rate, Reads, Ready, Recorder, Replica, Rows, Run, Said, Secured, Seen,
        Served, Started, Statement, Statements, StatsPiece, Teller, Texts, Thrown, Tracer, Untold, Unwritten, Why, Writing,
    };

    /// What a kept plan costs beside its texts: its slots, its encoder's plan, its records.
    pub(super) const PLAN_BYTES: usize = 8 * 1024;
    /// What a kept read the response cache answers costs beside its text: its records.
    const CACHED_BYTES: usize = 2 * 1024;
    /// Cells of a SQLite file past so many, or of so many bytes of text, are written off the event
    /// loop, as PostgreSQL's are (`json_encoder::kept`).
    const LONG_CELLS: usize = 20_000;
    const LONG_BYTES: usize = 128 * 1024;
    /// The most served requests whose spans and metrics are still to be written. Past it requests
    /// are Python's until some are.
    const MOST_TRACES: usize = 65_536;

    /// The connections that must go back through psycopg's pool, and the thread that takes them.
    #[derive(Default)]
    pub(super) struct Returned {
        held: Mutex<Vec<Py<PyAny>>>,
        any: Condvar,
    }

    impl Returned {
        fn put(&self, held: Py<PyAny>) {
            self.held.lock().unwrap_or_else(PoisonError::into_inner).push(held);
            self.any.notify_one();
        }

        fn take(&self, timeout: Duration) -> Vec<Py<PyAny>> {
            let held = self.held.lock().unwrap_or_else(PoisonError::into_inner);
            let waited = self.any.wait_timeout_while(held, timeout, |held| held.is_empty());
            mem::take(&mut *waited.unwrap_or_else(PoisonError::into_inner).0)
        }
    }

    /// A pool's connections through its one lender, which the Python driver borrows from too.
    struct Lends {
        lender: Py<PyLender>,
        returned: Arc<Returned>,
        cancels: Arc<Cancels>,
    }

    impl Lends {
        fn give_back(&self, lent: Lent<Owner>, after: After) {
            let after = if lent.owner.session.get().0.discarded() { After::Discard } else { after };
            if let Some(lent) = self.lender.get().0.give_back(lent, after) {
                self.returned.put(lent.owner.held);
            }
        }

        fn undo(&self, grant: Grant<Owner>) {
            match grant {
                Grant::Lent(lent) => self.give_back(lent, After::Keep),
                Grant::Open => self.lender.get().0.returned(),
            }
        }
    }

    /// A place in the lender's line, left when the request ends first.
    struct Waiting<'a> {
        lends: &'a Lends,
        place: Place<Owner>,
    }

    impl Drop for Waiting<'_> {
        fn drop(&mut self) {
            if let Some(grant) = self.lends.lender.get().0.leave(&self.place) {
                self.lends.undo(grant);
            }
        }
    }

    impl Connections for Lends {
        fn closed(&self) -> bool {
            self.lender.get().0.closed()
        }

        fn lend(self: Arc<Self>) -> crate::core::Lending {
            Box::pin(async move {
                let lender = &self.lender.get().0;
                let failure = Arc::new(Mutex::new(None));
                let refused = |why| match why {
                    // Kept by the time the place is told (`PyOpening::failed`).
                    Refused::Unopened => match locked(&failure).take() {
                        Some((said, error)) => Stopped::Raised(said, error),
                        None => unreachable!("a read told of no failure"),
                    },
                    Refused::NoConnection | Refused::Closed => Stopped::Python(Why::Closed),
                };
                let mut turn = lender.line_up().map_err(refused)?;
                loop {
                    let grant = match turn {
                        Ok(grant) => grant,
                        Err(place) => {
                            let waiting = Waiting { lends: &self, place };
                            poll_fn(|cx| lender.poll(&waiting.place, cx)).await.map_err(refused)?
                        }
                    };
                    match grant {
                        Grant::Lent(lent) => {
                            let session = lent.owner.session.get().0.clone();
                            let lends = self.clone();
                            return Ok(Connection::new(session, Box::new(move |after| lends.give_back(lent, after))));
                        }
                        // Only psycopg opens one, and Python calls it: a thread of its own does,
                        // while the read waits for that one or for any given back sooner.
                        open @ Grant::Open => {
                            let place = match lender.line_up_for_opened() {
                                Ok(place) => place,
                                Err(why) => {
                                    self.undo(open);
                                    return Err(refused(why));
                                }
                            };
                            let (lends, place_told, failure) = (self.clone(), place.clone(), failure.clone());
                            self.cancels.open(PyOpening { lends, place: place_told, failure });
                            turn = Err(place);
                        }
                    }
                }
            })
        }
    }

    fn locked<T>(of: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
        of.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// A connection a read waits for in its lender's line, that psycopg's pool is to open.
    #[pyclass(frozen, name = "Opening")]
    pub struct PyOpening {
        lends: Arc<Lends>,
        place: Place<Owner>,
        failure: Arc<Mutex<Option<(String, Thrown)>>>,
    }

    #[pymethods]
    impl PyOpening {
        /// Who is to lend it, once it is given one (`give_back`).
        #[getter]
        fn lender(&self, py: Python<'_>) -> Py<PyLender> {
            self.lends.lender.clone_ref(py)
        }

        /// None was opened: the read raises `error`, as Python's own does. False when it waits no
        /// more, and nobody is told.
        fn failed(&self, said: String, error: Py<PyAny>) -> bool {
            *locked(&self.failure) = Some((said, Box::new(error)));
            self.lends.lender.get().0.unopened(&self.place)
        }
    }

    /// What Python's cancelling thread does for the adapter: end the deadlines of Python's runs
    /// whose clients left (`take_cancelled`), and tell each run no thread took in time what the
    /// source's pool says to a borrower that waited as long (`take_untaken`), with the seconds it
    /// waited; and have the connections a read waits for opened (`take_openings`). None is done on
    /// the listener's thread, which never takes the GIL.
    #[derive(Default)]
    pub(super) struct Cancels {
        held: Mutex<Ended>,
        any: Condvar,
    }

    #[derive(Default)]
    struct Ended {
        deadlines: Vec<Py<PyAny>>,
        untaken: Vec<(Job, f64)>,
        openings: Vec<PyOpening>,
    }

    impl Cancels {
        fn held(&self) -> std::sync::MutexGuard<'_, Ended> {
            self.held.lock().unwrap_or_else(PoisonError::into_inner)
        }

        fn put(&self, deadline: Py<PyAny>) {
            self.held().deadlines.push(deadline);
            self.any.notify_one();
        }

        fn tell(&self, job: Job, wait_s: f64) {
            self.held().untaken.push((job, wait_s));
            self.any.notify_one();
        }

        fn open(&self, opening: PyOpening) {
            self.held().openings.push(opening);
            self.any.notify_one();
        }

        /// The deadlines to end, waiting at most `timeout` for one, a run to tell or a connection
        /// to open.
        fn take(&self, timeout: Duration) -> Vec<Py<PyAny>> {
            let held = self.held();
            let waited = self.any.wait_timeout_while(held, timeout, |held| {
                held.deadlines.is_empty() && held.untaken.is_empty() && held.openings.is_empty()
            });
            mem::take(&mut waited.unwrap_or_else(PoisonError::into_inner).0.deadlines)
        }

        fn take_untaken(&self) -> Vec<(Job, f64)> {
            mem::take(&mut self.held().untaken)
        }

        fn take_openings(&self) -> Vec<PyOpening> {
            mem::take(&mut self.held().openings)
        }
    }

    /// Whether a run's client has left, whether a thread of Python's has taken it, and the
    /// deadline Python runs it under once it has begun.
    struct Begun {
        left: bool,
        taken: bool,
        deadline: Option<Py<PyAny>>,
    }

    /// One run of a statement, from the request that asks for it to the thread of Python's that
    /// runs it.
    struct Job {
        /// What runs the field's statement and writes its text: http_graphql._DriverRead.
        reader: Arc<Py<PyAny>>,
        values: Vec<Value>,
        until: Instant,
        /// When its wait to be taken ends: its source's pool has it wait for a connection only
        /// until then once taken, its wait having begun in the line.
        taken_by: Instant,
        /// The whole of that wait: what the pool says a borrower that waited it all waited.
        wait_s: f64,
        parts: mpsc::Sender<Part>,
        begun: Arc<Mutex<Begun>>,
    }

    /// The request's hold on its run.
    struct Asked {
        begun: Arc<Mutex<Begun>>,
        /// The line it waits in.
        line: Arc<Runs>,
        /// How long it waits to be taken: what its source's pool says to a borrower that waited
        /// as long names it.
        wait_s: f64,
    }

    impl Asked {
        /// The request waits for the run no more: it is not begun, and once begun it is ended.
        fn leave(&self) {
            let mut begun = self.begun.lock().unwrap_or_else(PoisonError::into_inner);
            begun.left = true;
            if let Some(deadline) = begun.deadline.take() {
                self.line.cancels.put(deadline);
            }
        }
    }

    impl Cancel for Asked {
        fn cancel(&self, why: Cancelled) {
            // A deadline, or the server stopping, ends Python's run by itself: its deadline is the
            // request's, and the server's stop ends every deadline.
            if why == Cancelled::ClientGone {
                self.leave();
            }
        }

        fn untaken(&self) -> bool {
            let told = {
                let mut jobs = self.line.held();
                let mut begun = self.begun.lock().unwrap_or_else(PoisonError::into_inner);
                if begun.taken {
                    return false;
                }
                // A thread of the line is free for it, and takes it now: its wait ended only
                // because the request's deadline came before any thread could, the request having
                // begun with its deadline passed or nearly passed. No connection was waited for:
                // Python runs it under that deadline and says how it ended, as its own path does
                // with a connection free (`Deadline._registered`: the request's timeout).
                let free = self.line.free.load(Ordering::Relaxed);
                let at = jobs.iter().position(|job| Arc::ptr_eq(&job.begun, &self.begun));
                if at.is_some_and(|at| at < free) {
                    return false;
                }
                begun.left = true;
                // Not in the line: the line was closed, and the run's parts end without a word.
                at.and_then(|at| jobs.remove(at))
            };
            match told {
                Some(job) => {
                    self.line.cancels.tell(job, self.wait_s);
                    true
                }
                None => false,
            }
        }
    }

    impl Drop for Asked {
        /// However the request stopped waiting (its client lost while it was sent, the request
        /// handed to Python, the request dropped), a run still going is ended through its driver.
        /// A run that gave its last part has no deadline left to end.
        fn drop(&mut self) {
            self.leave();
        }
    }

    /// The runs waiting for one of the threads of Python's that run a source's statements.
    struct Runs {
        jobs: Mutex<VecDeque<Job>>,
        any: Condvar,
        closed: AtomicBool,
        cancels: Arc<Cancels>,
        /// How long the source's pool has a borrower wait for a connection.
        wait: Duration,
        /// How many of its threads wait for a run: changed only while `jobs` is held.
        free: AtomicUsize,
    }

    impl Runs {
        fn held(&self) -> std::sync::MutexGuard<'_, VecDeque<Job>> {
            self.jobs.lock().unwrap_or_else(PoisonError::into_inner)
        }

        fn closed(&self) -> bool {
            self.closed.load(Ordering::Acquire)
        }
    }

    /// One root field's statement, run from its source's line.
    struct Lined {
        line: Arc<Runs>,
        reader: Arc<Py<PyAny>>,
    }

    impl Statements for Lined {
        fn ready(self: Arc<Self>, bound: BoundStatement) -> Option<Ready> {
            Some(Box::new(move |asking| Some(self.start(bound.values, asking.until)?.reading())))
        }

        fn closed(&self) -> bool {
            self.line.closed()
        }
    }

    impl Lined {
        fn start(&self, values: Vec<Value>, until: Instant) -> Option<Started> {
            let (parts, given) = mpsc::channel(1);
            let begun = Arc::new(Mutex::new(Begun { left: false, taken: false, deadline: None }));
            let line = &self.line;
            let now = Instant::now();
            let taken_by = until.min(now + line.wait);
            let wait_s = taken_by.saturating_duration_since(now).as_secs_f64();
            {
                let mut jobs = line.held();
                // Looked at under the lock `close` empties the line with.
                if line.closed() {
                    return None;
                }
                let job = Job { reader: self.reader.clone(), values, until, taken_by, wait_s, parts, begun: begun.clone() };
                jobs.push_back(job);
            }
            line.any.notify_one();
            let asked = Asked { begun, line: line.clone(), wait_s };
            Some(Started { parts: given, run: Box::new(asked), taken_by })
        }
    }

    /// A source's statements as its Python driver runs them: the line Python's threads take each
    /// run from (REQ-2404).
    #[pyclass(name = "Line", module = "provisa._encoders.http_graphql", frozen)]
    pub struct PyLine(Arc<Runs>);

    #[pymethods]
    impl PyLine {
        /// `wait_s`: how long the source's pool has a borrower wait for a connection, which is as
        /// long as a run waits here to be taken.
        #[new]
        fn new(adapter: &PyAdapter, wait_s: f64) -> PyResult<Self> {
            Ok(Self(Arc::new(Runs {
                jobs: Mutex::default(),
                any: Condvar::new(),
                closed: AtomicBool::new(false),
                cancels: adapter.3.clone(),
                wait: seconds("wait_s", wait_s)?,
                free: AtomicUsize::new(0),
            })))
        }

        /// The next run, waiting at most `timeout_s` for one; None when there is none, or the line
        /// is closed. A run whose request has stopped waiting, or no longer waits for it to be
        /// taken, is not given.
        fn take(&self, py: Python<'_>, timeout_s: f64) -> PyResult<Option<PyJob>> {
            let timeout = seconds("timeout_s", timeout_s)?;
            let waiting = self.0.clone();
            let job = py.allow_threads(move || {
                let held = waiting.held();
                waiting.free.fetch_add(1, Ordering::Relaxed);
                let (mut held, _) = waiting
                    .any
                    .wait_timeout_while(held, timeout, |jobs| jobs.is_empty() && !waiting.closed())
                    .unwrap_or_else(PoisonError::into_inner);
                waiting.free.fetch_sub(1, Ordering::Relaxed);
                while let Some(job) = held.pop_front() {
                    if job.parts.is_closed() {
                        continue;
                    }
                    let mut begun = job.begun.lock().unwrap_or_else(PoisonError::into_inner);
                    if begun.left {
                        continue;
                    }
                    begun.taken = true;
                    drop(begun);
                    return Some(job);
                }
                None
            });
            Ok(job.map(|job| PyJob(Mutex::new(Some(job)))))
        }

        /// Runs nothing more: each run still waiting is Python's, as its request is.
        fn close(&self) {
            let dropped = {
                let mut jobs = self.0.held();
                self.0.closed.store(true, Ordering::Release);
                mem::take(&mut *jobs)
            };
            drop(dropped);
            self.0.any.notify_all();
        }

        #[getter]
        fn closed(&self) -> bool {
            self.0.closed()
        }
    }

    /// One run, in the hands of the thread of Python's running it.
    #[pyclass(name = "Job", module = "provisa._encoders.http_graphql", frozen)]
    pub struct PyJob(Mutex<Option<Job>>);

    impl PyJob {
        fn held(&self) -> std::sync::MutexGuard<'_, Option<Job>> {
            self.0.lock().unwrap_or_else(PoisonError::into_inner)
        }

        /// Hands the request `part`, waiting while it has not taken the one before: whether it
        /// still waits for the run. The last part ends the job.
        fn give(&self, py: Python<'_>, part: Part, last: bool) -> bool {
            let parts = {
                let mut held = self.held();
                let Some(job) = held.as_ref() else { return false };
                let parts = job.parts.clone();
                if last {
                    // Its run is over: nothing is left for the request to end.
                    job.begun.lock().unwrap_or_else(PoisonError::into_inner).deadline = None;
                    *held = None;
                }
                parts
            };
            py.allow_threads(move || parts.blocking_send(part).is_ok())
        }
    }

    #[pymethods]
    impl PyJob {
        /// What runs the statement and writes the field's text.
        #[getter]
        fn reader(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
            let held = self.held();
            let job = held.as_ref().ok_or_else(|| PyValueError::new_err("the run has ended"))?;
            Ok(job.reader.clone_ref(py))
        }

        /// The statement's values, `$1` first, as the Python values the plan's own were.
        fn values<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
            let held = self.held();
            let job = held.as_ref().ok_or_else(|| PyValueError::new_err("the run has ended"))?;
            let values = job.values.iter().map(|v| given_back(py, v)).collect::<PyResult<Vec<_>>>()?;
            PyList::new(py, values)
        }

        /// The seconds left before the request's deadline.
        #[getter]
        fn remaining_s(&self) -> f64 {
            self.held().as_ref().map_or(0.0, |job| job.until.saturating_duration_since(Instant::now()).as_secs_f64())
        }

        /// The seconds left of its source's pool wait for a connection, which began as it was
        /// put in the line (REQ-2404).
        #[getter]
        fn pool_wait_left_s(&self) -> PyResult<f64> {
            let held = self.held();
            let job = held.as_ref().ok_or_else(|| PyValueError::new_err("the run has ended"))?;
            Ok(job.taken_by.saturating_duration_since(Instant::now()).as_secs_f64())
        }

        /// The whole of that wait: what the pool names to a borrower no connection was returned to.
        #[getter]
        fn pool_wait_s(&self) -> PyResult<f64> {
            let held = self.held();
            let job = held.as_ref().ok_or_else(|| PyValueError::new_err("the run has ended"))?;
            Ok(job.wait_s)
        }

        /// The run begins under `deadline`, which is ended if the client leaves: false when it
        /// has already, and nothing is to be run.
        fn begin(&self, deadline: Py<PyAny>) -> bool {
            let held = self.held();
            let Some(job) = held.as_ref() else { return false };
            let mut begun = job.begun.lock().unwrap_or_else(PoisonError::into_inner);
            if begun.left || job.parts.is_closed() {
                return false;
            }
            begun.deadline = Some(deadline);
            true
        }

        /// More of the field's text; `read`, the rows the source has given so far. False when the
        /// request no longer waits for it.
        fn send(&self, py: Python<'_>, text: &[u8], read: u64) -> bool {
            self.give(py, Part::Text(text.to_vec(), read), false)
        }

        /// The end of the field's text.
        #[pyo3(signature = (text, read, rows, warnings, joined))]
        fn done(
            &self,
            py: Python<'_>,
            text: &[u8],
            read: u64,
            rows: u64,
            warnings: Vec<String>,
            joined: HashMap<String, u64>,
        ) -> bool {
            let warnings = warnings.into_iter().map(Into::into).collect();
            let joined = joined.into_iter().collect();
            self.give(py, Part::Done { text: text.to_vec(), read, rows, warnings, joined }, true)
        }

        /// The request's time ran out.
        fn expired(&self, py: Python<'_>) -> bool {
            self.give(py, Part::Deadline, true)
        }

        /// The encoder refuses the rows, in these words: as Python's own path refuses them.
        fn refused(&self, py: Python<'_>, said: String) -> bool {
            self.give(py, Part::Refused(said), true)
        }

        /// The driver or the encoder raised `error`, which said `said`: the request that waits for
        /// the run raises it; one that does not drops it with the part.
        fn raised(&self, py: Python<'_>, said: String, error: Py<PyAny>) -> bool {
            self.give(py, Part::Raised { said, error: Box::new(error) }, true)
        }
    }

    /// A root field's encoder, and the warning of each to-one path that can match several rows.
    struct Written {
        field: Arc<KeptField>,
        to_one: Arc<HashMap<String, Arc<str>>>,
    }

    struct Writer {
        rows: KeptWriter,
        /// The cells of a SQLite file it was given, and the bytes of their text.
        given: (usize, usize),
        to_one: Arc<HashMap<String, Arc<str>>>,
    }

    impl From<json_encoder::kept::Unwritten> for Unwritten {
        fn from(why: json_encoder::kept::Unwritten) -> Self {
            match why {
                json_encoder::kept::Unwritten::Python => Self::Python,
                json_encoder::kept::Unwritten::Refused(said) => Self::Refused(said),
            }
        }
    }

    impl Writer {
        /// The rest of the answer, and what its rows said.
        fn said(&mut self, out: &mut Vec<u8>) -> Result<Said, Unwritten> {
            let said = self.rows.finish(out)?;
            let warnings = said
                .truncated
                .iter()
                .map(|path| self.to_one.get(path).cloned().ok_or_else(|| Unwritten::Refused(format!("{path} has no warning"))))
                .collect::<Result<_, _>>()?;
            Ok(Said { rows: said.rows.unwrap_or(0), warnings, joined: said.joined })
        }
    }

    /// How many cells `columns` hold, and the bytes of their text.
    fn weight(columns: &[Vec<Cell>]) -> (usize, usize) {
        let bytes = |cell: &Cell| match cell {
            Cell::Text(text) => text.len(),
            Cell::Blob(bytes) => bytes.len(),
            Cell::Null | Cell::Int(_) | Cell::Float(_) => 0,
        };
        (columns.iter().map(Vec::len).sum(), columns.iter().flatten().map(bytes).sum())
    }

    fn is_heavy((cells, bytes): (usize, usize)) -> bool {
        cells > LONG_CELLS || bytes > LONG_BYTES
    }

    impl Encoder for Written {
        fn rows_at_a_time(&self) -> i32 {
            self.field.rows_at_a_time()
        }

        fn open(&self, zone: Option<&str>) -> Box<dyn Writing> {
            Box::new(Writer { rows: self.field.clone().open(zone), given: (0, 0), to_one: self.to_one.clone() })
        }

        fn is_list(&self) -> bool {
            self.field.is_list()
        }
    }

    impl Writing for Writer {
        fn push(&mut self, rows: Rows, out: &mut Vec<u8>) -> Result<(), Unwritten> {
            let columns = match rows {
                Rows::Pg(rows) => return Ok(self.rows.push(&rows, out)?),
                Rows::Cells(columns) => columns,
            };
            let (cells, bytes) = weight(&columns);
            self.given = (self.given.0 + cells, self.given.1 + bytes);
            // REQ-2444: each written as the value Python's sqlite3 gives for it.
            let value = |cell| match cell {
                Cell::Null => Plain::None,
                Cell::Int(n) => Plain::Int(n.into()),
                Cell::Float(x) => Plain::Float(x),
                Cell::Text(text) => Plain::Str(text.into()),
                Cell::Blob(bytes) => Plain::Bytes(bytes.into()),
            };
            let columns = columns.into_iter().map(|cells| cells.into_iter().map(value).collect()).collect();
            Ok(self.rows.push_values(columns, out)?)
        }

        fn finish(&mut self, out: &mut Vec<u8>) -> Result<Said, Unwritten> {
            self.said(out)
        }

        fn is_long(&self, rows: &Rows) -> bool {
            match rows {
                Rows::Pg(rows) => self.rows.is_long(rows),
                Rows::Cells(columns) => is_heavy(weight(columns)),
            }
        }

        fn ends_long(&self) -> bool {
            self.rows.ends_long() || is_heavy(self.given)
        }
    }

    /// The `AuditRecord` of a kept plan's own first request, which each later one completes.
    struct Records {
        queue: Arc<Bounded<Py<PyAny>>>,
        constant: Arc<Py<PyAny>>,
        haste: Haste,
    }

    pub(super) fn recorder(py: Python<'_>, queue: &PyQueue, constant: Option<Py<PyAny>>) -> PyResult<Option<Arc<dyn Recorder>>> {
        let Some(constant) = constant else { return Ok(None) };
        let haste = haste(constant.bind(py).getattr("appends_row")?.extract()?);
        Ok(Some(Arc::new(Records { queue: queue.0.clone(), constant: Arc::new(constant), haste })))
    }

    fn event(record: Pending) -> Event {
        Event {
            user_id: record.user_id,
            status: record.status,
            duration_ms: record.duration.as_millis() as u64,
            logged_at: record.at,
            trace_id: None,
            rows: record.rows,
            region: None,
            cache_age: record.cache_age,
            cache_reads: record.cache_reads,
            replicas: record.replicas,
            query_text: record.query_text,
        }
    }

    impl Recorder for Records {
        fn record(&self, record: Pending) -> bool {
            self.queue.accept_or_drop(&self.constant, event(record), self.haste).is_ok()
        }

        fn hold(&self) -> Option<Box<dyn Hold>> {
            let held = self.queue.hold()?;
            Some(Box::new(Owed { held, constant: self.constant.clone(), haste: self.haste }))
        }
    }

    /// A record's room in the queue, and the constant part it completes.
    struct Owed {
        held: ops_audit::Held<Py<PyAny>>,
        constant: Arc<Py<PyAny>>,
        haste: Haste,
    }

    impl Hold for Owed {
        fn record(self: Box<Self>, record: Pending) {
            let Owed { held, constant, haste } = *self;
            held.record(constant, event(record), haste);
        }
    }

    /// The served requests Python is to write a span or metrics of, each with its plan's template.
    #[derive(Default)]
    struct Traces(Mutex<Vec<(Arc<Py<PyAny>>, Seen)>>);

    impl Traces {
        fn held(&self) -> std::sync::MutexGuard<'_, Vec<(Arc<Py<PyAny>>, Seen)>> {
            self.0.lock().unwrap_or_else(PoisonError::into_inner)
        }
    }

    struct Traced {
        traces: Arc<Traces>,
        template: Arc<Py<PyAny>>,
    }

    fn tracer(adapter: &PyAdapter, template: Option<Py<PyAny>>) -> Option<Arc<dyn Tracer>> {
        template.map(|template| {
            Arc::new(Traced { traces: adapter.2.clone(), template: Arc::new(template) }) as Arc<dyn Tracer>
        })
    }

    impl Tracer for Traced {
        fn ready(&self) -> bool {
            self.traces.held().len() < MOST_TRACES
        }

        fn answered(&self, seen: Seen) {
            self.traces.held().push((self.template.clone(), seen));
        }
    }

    pub(super) fn seconds(name: &str, value: f64) -> PyResult<Duration> {
        Duration::try_from_secs_f64(value).map_err(|e| PyValueError::new_err(format!("{name}: {e}")))
    }

    /// What gives a kept statement's rows, whatever front asks: Python chooses it once, for every
    /// front (kept_reads.run_of).
    enum Gives {
        /// PostgreSQL connections the adapter drives itself.
        Lent(Py<PyLender>),
        /// REQ-2444: a SQLite source's file.
        File(Arc<File>),
    }

    #[pyclass(name = "Run", module = "provisa._encoders.http_graphql", frozen)]
    pub struct PyRun(Gives);

    #[pymethods]
    impl PyRun {
        /// On a connection `lender` lends: a source's, or the engine's.
        #[staticmethod]
        fn lent(lender: Py<PyLender>) -> Self {
            Self(Gives::Lent(lender))
        }

        /// From a SQLite `file`, its statement written with `$1`, `$2` ... for its values.
        #[staticmethod]
        fn of_file(file: &PyFile) -> Self {
            Self(Gives::File(file.0.clone()))
        }
    }

    impl PyRun {
        /// A front's own statements run by it, whose rows are read from libpq.
        pub(super) fn statements(&self, py: Python<'_>, adapter: &PyAdapter) -> PyResult<Arc<dyn Statements>> {
            self.from_libpq()?;
            let Gives::Lent(lender) = &self.0 else { unreachable!("from_libpq") };
            Ok(lent_by(py, lender, adapter))
        }

        /// A field's statements run by it, its rows written by `encoder`.
        fn writes(&self, py: Python<'_>, encoder: Written) -> Runner {
            let encoder = Arc::new(encoder);
            match &self.0 {
                Gives::Lent(lender) => Runner::Lent(lender.clone_ref(py), encoder),
                Gives::File(file) => Runner::Whole(Arc::new(FileStatements::new(file.clone())), encoder),
            }
        }

        /// How the encoder reads its columns: `read`, of libpq's; a file's cells say what they are.
        fn columns(&self, read: Option<Vec<(u32, Kind)>>) -> PyResult<Vec<(u32, Kind)>> {
            match (&self.0, read) {
                (Gives::Lent(_), Some(read)) => Ok(read),
                (Gives::Lent(_), None) => Err(PyValueError::new_err("how its columns are read from libpq is not said")),
                (Gives::File(_), _) => Ok(Vec::new()),
            }
        }

        /// A graph's and a SPARQL answer's cells are read from libpq alone.
        fn from_libpq(&self) -> PyResult<()> {
            match &self.0 {
                Gives::Lent(_) => Ok(()),
                Gives::File(_) => Err(PyValueError::new_err("the encoder reads such an answer from libpq alone")),
            }
        }
    }

    /// The statements run on the connections `lender` lends, which `adapter` gives back.
    fn lent_by(py: Python<'_>, lender: &Py<PyLender>, adapter: &PyAdapter) -> Arc<dyn Statements> {
        let (lender, returned, cancels) = (lender.clone_ref(py), adapter.1.clone(), adapter.3.clone());
        Arc::new(PgStatements::new(Arc::new(Lends { lender, returned, cancels })))
    }

    /// What runs a root field's statement, and what writes its rows.
    enum Runner {
        /// Run through the adapter that keeps it, which gives the connections back.
        Lent(Py<PyLender>, Arc<dyn Encoder>),
        Whole(Arc<dyn Statements>, Arc<dyn Encoder>),
    }

    /// The replica facts of the org environment a read was kept in.
    struct Facts(Py<PyTable>);

    impl Judges for Facts {
        fn answers(&self, key: &[String], ask: FactsRead<'_>) -> (Verdict, Option<Copied>) {
            self.0.get().0.answers(key, ask)
        }

        fn retired(&self) -> bool {
            self.0.get().0.is_retired()
        }
    }

    /// A replica a root field reads: the facts that judge it, its key, its reader's rule, whether
    /// it is load-protected, the store read, and its warning around the time it is current as of.
    pub(super) type ReplicaParts = (Py<PyTable>, Vec<String>, Py<PyRule>, bool, String, Vec<String>);

    pub(super) fn replicas(parts: Vec<ReplicaParts>) -> Vec<Replica> {
        let parts = parts.into_iter();
        parts
            .map(|(facts, key, rule, protected, store, warning)| Replica {
                facts: Arc::new(Facts(facts)),
                key: Arc::new(key),
                rule: rule.get().0,
                protected,
                store: store.into(),
                warning: warning.into_iter().map(Into::into).collect(),
            })
            .collect()
    }

    /// A stretch of a root field's query stats, or the name of the value that stands there; the
    /// relationships whose rows it counts.
    type StatsParts = Vec<(String, String, Vec<String>)>;

    fn stats_pieces(parts: StatsParts) -> PyResult<Box<[StatsPiece]>> {
        let piece = |(kind, text, names): (String, String, Vec<String>)| {
            Ok(match &*kind {
                "text" => StatsPiece::Text(text.into()),
                "elapsed" => StatsPiece::Elapsed,
                "elapsed whole" => StatsPiece::ElapsedWhole,
                "rows" => StatsPiece::Rows,
                "joined" => StatsPiece::Joined(names.into_iter().map(Into::into).collect()),
                _ => return Err(PyValueError::new_err(format!("query stats have no {kind:?}"))),
            })
        };
        parts.into_iter().map(piece).collect()
    }

    fn field_stats(stats: Option<(StatsParts, StatsParts)>) -> PyResult<Option<FieldStats>> {
        stats
            .map(|(sources, diagram)| Ok(FieldStats { sources: stats_pieces(sources)?, diagram: stats_pieces(diagram)? }))
            .transpose()
    }

    /// One root field of a kept read.
    #[pyclass(name = "Field", module = "provisa._encoders.http_graphql", frozen)]
    pub struct PyField {
        open: Vec<u8>,
        template: Py<PyTemplate>,
        runs: Runner,
        cut_at: Option<u64>,
        replicas: Vec<Replica>,
        record: Option<Py<PyAny>>,
        stats: Option<FieldStats>,
    }

    #[pymethods]
    impl PyField {
        #[new]
        #[pyo3(signature = (open, template, run, columns, read, *, kind, limit, alias, to_one, cut_at, replicas, record, stats))]
        #[allow(clippy::too_many_arguments)]
        fn new(
            py: Python<'_>,
            open: Vec<u8>,
            template: Py<PyTemplate>,
            run: &PyRun,
            columns: &Bound<'_, PyAny>,
            read: Option<Vec<(u32, Kind)>>,
            kind: &str,
            limit: Option<usize>,
            alias: Option<String>,
            to_one: HashMap<String, String>,
            cut_at: Option<u64>,
            replicas: Vec<ReplicaParts>,
            record: Option<Py<PyAny>>,
            stats: Option<(StatsParts, StatsParts)>,
        ) -> PyResult<Self> {
            let field = Arc::new(KeptField::new(columns, kind, limit, alias, run.columns(read)?)?);
            let to_one = Arc::new(to_one.into_iter().map(|(path, warning)| (path, warning.into())).collect());
            let runs = run.writes(py, Written { field, to_one });
            let (replicas, stats) = (self::replicas(replicas), field_stats(stats)?);
            Ok(Self { open, template, runs, cut_at, replicas, record, stats })
        }

        /// The rows of a SQL statement, each column by its name, whether its values are written as
        /// integers, and whether as the JSON their text holds, as the data route's response writes them
        /// (`KeptField::of_statement`).
        #[staticmethod]
        #[pyo3(signature = (open, template, run, columns, read, *, exact, cut_at, replicas, record))]
        #[allow(clippy::too_many_arguments)]
        fn of_statement(
            py: Python<'_>,
            open: Vec<u8>,
            template: Py<PyTemplate>,
            run: &PyRun,
            columns: Vec<(String, bool, bool)>,
            read: Vec<(u32, Kind)>,
            exact: bool,
            cut_at: Option<u64>,
            replicas: Vec<ReplicaParts>,
            record: Option<Py<PyAny>>,
        ) -> Self {
            let field = Arc::new(KeptField::of_statement(columns, exact, read));
            let runs = run.writes(py, Written { field, to_one: Arc::default() });
            let replicas = self::replicas(replicas);
            Self { open, template, runs, cut_at, replicas, record, stats: None }
        }

        /// The rows of a Cypher statement, each column by its name and what it holds
        /// (`json_encoder::graph::Holds`); None when one is of a type only Python writes.
        #[staticmethod]
        #[pyo3(signature = (open, template, run, columns, read, *, exact, numbers, cut_at, list_limit, replicas, record))]
        #[allow(clippy::too_many_arguments)]
        fn of_cypher(
            py: Python<'_>,
            open: Vec<u8>,
            template: Py<PyTemplate>,
            run: &PyRun,
            columns: Vec<(String, String)>,
            read: Vec<(u32, Kind)>,
            exact: bool,
            numbers: &PyNumbers,
            cut_at: Option<u64>,
            list_limit: Option<usize>,
            replicas: Vec<ReplicaParts>,
            record: Option<Py<PyAny>>,
        ) -> PyResult<Option<Self>> {
            run.from_libpq()?;
            let held = |(name, holds): (String, String)| match Holds::named(&holds) {
                Some(holds) => Ok((name, holds)),
                None => Err(PyValueError::new_err(format!("a column holds no {holds:?}"))),
            };
            let columns = columns.into_iter().map(held).collect::<PyResult<Vec<_>>>()?;
            let Some(field) = KeptField::of_graph(columns, exact, read, numbers.0.clone(), list_limit) else { return Ok(None) };
            let runs = run.writes(py, Written { field: Arc::new(field), to_one: Arc::default() });
            let replicas = self::replicas(replicas);
            Ok(Some(Self { open, template, runs, cut_at, replicas, record, stats: None }))
        }

        /// The answer of a SPARQL `form` (`"SELECT"` or `"ASK"`) written as `format` (rdflib's name
        /// of it): `variables`, each from the column of its name, with `base` the start of a
        /// subject's IRI (`json_encoder::sparql`). None when a column of a term is of a type JSON
        /// does not come in.
        #[staticmethod]
        #[pyo3(signature = (template, run, form, format, base, variables, columns, read, *, cut_at, replicas, record))]
        #[allow(clippy::too_many_arguments)]
        fn of_sparql(
            py: Python<'_>,
            template: Py<PyTemplate>,
            run: &PyRun,
            form: &str,
            format: &str,
            base: String,
            variables: Vec<String>,
            columns: Vec<String>,
            read: Vec<(u32, Kind)>,
            cut_at: Option<u64>,
            replicas: Vec<ReplicaParts>,
            record: Option<Py<PyAny>>,
        ) -> PyResult<Option<Self>> {
            run.from_libpq()?;
            let form = Form::named(form).ok_or_else(|| PyValueError::new_err(format!("no SPARQL form {form:?}")))?;
            let format = Format::named(format).ok_or_else(|| PyValueError::new_err(format!("no format {format:?}")))?;
            let Some(results) = Results::new(form, format, Terms::new(base, None), variables, &columns) else { return Ok(None) };
            let Some(field) = KeptField::of_sparql(results, read) else { return Ok(None) };
            let runs = run.writes(py, Written { field: Arc::new(field), to_one: Arc::default() });
            let replicas = self::replicas(replicas);
            Ok(Some(Self { open: Vec::new(), template, runs, cut_at, replicas, record, stats: None }))
        }

        /// The answer of a REST read of a table, all but its last brace: its rows, or an aggregate
        /// under the column named `alias` (`KeptField::of_rest`). `columns` and `to_one` as the
        /// constructor's.
        #[staticmethod]
        #[pyo3(signature = (template, run, columns, read, *, alias, to_one, cut_at, list_limit, replicas, record))]
        #[allow(clippy::too_many_arguments)]
        fn of_rest(
            py: Python<'_>,
            template: Py<PyTemplate>,
            run: &PyRun,
            columns: &Bound<'_, PyAny>,
            read: Vec<(u32, Kind)>,
            alias: Option<String>,
            to_one: HashMap<String, String>,
            cut_at: Option<u64>,
            list_limit: Option<usize>,
            replicas: Vec<ReplicaParts>,
            record: Option<Py<PyAny>>,
        ) -> PyResult<Self> {
            let field = Arc::new(KeptField::of_rest(columns, alias, read)?.with_lists_of(list_limit));
            let to_one = Arc::new(to_one.into_iter().map(|(path, warning)| (path, warning.into())).collect());
            let replicas = self::replicas(replicas);
            let (open, runs) = (b"{\"data\":".to_vec(), run.writes(py, Written { field, to_one }));
            Ok(Self { open, template, runs, cut_at, replicas, record, stats: None })
        }

        /// The whole answer of a JSON:API or OData read (`json_encoder::Document`). `to_one` as the
        /// constructor's.
        #[staticmethod]
        #[pyo3(signature = (template, run, document, read, *, to_one, cut_at, list_limit, record))]
        #[allow(clippy::too_many_arguments)]
        fn of_document(
            py: Python<'_>,
            template: Py<PyTemplate>,
            run: &PyRun,
            document: &json_encoder::Document,
            read: Vec<(u32, Kind)>,
            to_one: HashMap<String, String>,
            cut_at: Option<u64>,
            list_limit: Option<usize>,
            record: Option<Py<PyAny>>,
        ) -> Self {
            let field = Arc::new(KeptField::of_document(document, read).with_lists_of(list_limit));
            let to_one = Arc::new(to_one.into_iter().map(|(path, warning)| (path, warning.into())).collect());
            let runs = run.writes(py, Written { field, to_one });
            Self { open: Vec::new(), template, runs, cut_at, replicas: self::replicas(Vec::new()), record, stats: None }
        }

        /// A root field whose statement the source's Python driver runs, taken from `line`
        /// (REQ-2404). `list`: its answer is a list of rows.
        #[staticmethod]
        #[pyo3(signature = (open, template, line, reader, *, list, cut_at, replicas, record, stats))]
        #[allow(clippy::too_many_arguments)]
        fn by_python(
            open: Vec<u8>,
            template: Py<PyTemplate>,
            line: &PyLine,
            reader: Py<PyAny>,
            list: bool,
            cut_at: Option<u64>,
            replicas: Vec<ReplicaParts>,
            record: Option<Py<PyAny>>,
            stats: Option<(StatsParts, StatsParts)>,
        ) -> PyResult<Self> {
            let lined = Lined { line: line.0.clone(), reader: Arc::new(reader) };
            let runs = Runner::Whole(Arc::new(lined), Arc::new(Texts { list }));
            let stats = field_stats(stats)?;
            Ok(Self { open, template, runs, cut_at, replicas: self::replicas(replicas), record, stats })
        }
    }

    /// The numbers one org's nodes and relationships are registered by (REQ-394), as Python has
    /// read them.
    #[pyclass(name = "Numbers", module = "provisa._encoders.http_graphql", frozen)]
    pub struct PyNumbers(pub(super) Arc<Numbers>);

    #[pymethods]
    impl PyNumbers {
        #[new]
        fn new() -> Self {
            Self(Arc::default())
        }

        /// Holds each of `nodes`' and `edges`' numbers, by its identity.
        fn learn(&self, nodes: HashMap<String, i64>, edges: HashMap<String, i64>) {
            self.0.learn(nodes, edges);
        }
    }

    /// The graph sessions that are empty, and the org schema a read's are kept in.
    pub(super) type SessionParts = (Py<PySessions>, String);

    pub(super) fn sessions(parts: Option<SessionParts>) -> Option<(Arc<crate::sessions::Sessions>, Box<str>)> {
        parts.map(|(sessions, schema)| (sessions.get().0.clone(), schema.into()))
    }

    /// The role's requests a second: the bucket it is counted in, and its limit.
    fn rated(rate: Option<(String, u32)>) -> Option<Rate> {
        rate.map(|(bucket, limit)| Rate { bucket: bucket.into(), limit })
    }

    /// One org's kept reads.
    #[pyclass(name = "Org", module = "provisa._encoders.http_graphql", frozen)]
    pub struct PyOrg(pub(super) Arc<Org>);

    #[pymethods]
    impl PyOrg {
        #[new]
        fn new(org_id: &str, entries: usize, bytes: usize) -> Self {
            Self(Arc::new(Org::new(org_id.into(), Room { entries, bytes })))
        }

        /// The versions in force from now on; a plan of any other is gone.
        fn publish(&self, epochs: &PyEpochs) {
            self.0.publish(&epochs.0);
        }

        /// What decided the reads run on `source_ids` has changed: they are served no more.
        fn end_sources(&self, source_ids: Vec<String>) {
            self.0.end_sources(&source_ids);
        }

        /// The rows held hot of `table_ids` for every read have changed: the reads of them are
        /// served no more (REQ-2404).
        fn end_tables(&self, table_ids: Vec<i64>) {
            self.0.end_tables(&table_ids);
        }

        /// Whether the request of `headers` and `body` has a plan here that can be served.
        #[pyo3(signature = (scheme, path, headers, body, role))]
        fn holds(&self, scheme: &str, path: &str, headers: Vec<(String, String)>, body: &[u8], role: Option<&str>) -> bool {
            let headers: Vec<_> = headers.iter().map(|(name, value)| (name.as_str(), value.as_str())).collect();
            Ask::of(path, &headers, body)
                .map(|ask| ask.over(scheme))
                .is_some_and(|ask| self.0.holds(&ask, role.or(ask.headers.roles).unwrap_or_default()))
        }

        /// `valid_until`: seconds since the epoch at which the plan is not served any more (a
        /// stored view's window opens, REQ-2066); None: never.
        #[pyo3(signature = (adapter, scheme, path, headers, body, role, bound, fields, *, statement=None, session=None, epochs, tables, source_id, pool, valid_until, role_limit_ms, rate, record, queue, trace))]
        #[allow(clippy::too_many_arguments)]
        fn keep(
            &self,
            py: Python<'_>,
            adapter: &PyAdapter,
            scheme: &str,
            path: &str,
            headers: Vec<(String, String)>,
            body: &[u8],
            role: Option<&str>,
            bound: Vec<String>,
            fields: Vec<Py<PyField>>,
            statement: Option<StatementParts>,
            session: Option<SessionParts>,
            epochs: &PyEpochs,
            tables: Vec<i64>,
            source_id: &str,
            pool: &str,
            valid_until: Option<f64>,
            role_limit_ms: Option<u64>,
            rate: Option<(String, u32)>,
            record: Option<Py<PyAny>>,
            queue: &PyQueue,
            trace: Option<Py<PyAny>>,
        ) -> PyResult<bool> {
            let headers: Vec<_> = headers.iter().map(|(name, value)| (name.as_str(), value.as_str())).collect();
            let Some(ask) = Ask::of(path, &headers, body).map(|ask| ask.over(scheme)) else {
                return Ok(false);
            };
            let bytes = PLAN_BYTES * fields.len() + path.len() + body.len();
            let mut fields = fields
                .iter()
                .map(|field| {
                    let field = field.get();
                    let run = match &field.runs {
                        Runner::Lent(lender, encoder) => {
                            Run { statements: lent_by(py, lender, adapter), encoder: encoder.clone() }
                        }
                        Runner::Whole(statements, encoder) => Run { statements: statements.clone(), encoder: encoder.clone() },
                    };
                    Ok(Field {
                        open: field.open.clone().into(),
                        template: field.template.get().0.clone(),
                        run,
                        cut_at: field.cut_at,
                        replicas: field.replicas.clone(),
                        recorder: recorder(py, queue, field.record.as_ref().map(|r| r.clone_ref(py)))?,
                        stats: field.stats.clone(),
                    })
                })
                .collect::<PyResult<Vec<_>>>()?;
            let reads = match statement {
                None => Reads::Fields(fields),
                Some((tail, constants, says_warnings, close)) => {
                    let (Some(read), true) = (fields.pop(), fields.is_empty()) else {
                        return Err(PyValueError::new_err("a read of any front but GraphQL's is one statement's"));
                    };
                    let constants = constants.into_iter().map(|(name, text)| (name.into(), text.into())).collect();
                    let (tail, close) = (tail.into(), close.into());
                    Reads::Statement(Box::new(Statement { read, tail, says_warnings, constants, close }))
                }
            };
            let valid_until = valid_until
                .map(|at| seconds("valid_until", at.max(0.0)).map(|since| UNIX_EPOCH + since))
                .transpose()?;
            let plan = Kept {
                epochs: epochs.0.clone(),
                valid_until,
                destination: Destination { source_id: source_id.into(), pool: pool.into() },
                tables: tables.into(),
                role_limit_ms,
                served: Served {
                    reads,
                    rate: rated(rate),
                    recorder: recorder(py, queue, record)?,
                    tracer: tracer(adapter, trace),
                    sessions: sessions(session),
                },
                bytes,
            };
            // An unsecured caller's role is the header it sent; a resolved one's is its principal's.
            let role = role.or(ask.headers.roles).unwrap_or_default();
            Ok(self.0.keep(&ask, role, bound.into_iter().map(Into::into).collect(), plan))
        }

        /// Keeps a read the response cache answers: from `answers`, under the key `entry`. `names`
        /// and `records` are its root fields'; `stats`: whether its role may be shown the query stats.
        #[pyo3(signature = (adapter, scheme, path, headers, body, role, answers, entry, names, records, *, stats, epochs, tables, role_limit_ms, rate, record, queue, trace))]
        #[allow(clippy::too_many_arguments)]
        fn keep_cached(
            &self,
            py: Python<'_>,
            adapter: &PyAdapter,
            scheme: &str,
            path: &str,
            headers: Vec<(String, String)>,
            body: &[u8],
            role: Option<&str>,
            answers: &PyStore,
            entry: &str,
            names: Vec<Vec<u8>>,
            records: Vec<Option<Py<PyAny>>>,
            stats: bool,
            epochs: &PyEpochs,
            tables: Vec<i64>,
            role_limit_ms: Option<u64>,
            rate: Option<(String, u32)>,
            record: Option<Py<PyAny>>,
            queue: &PyQueue,
            trace: Option<Py<PyAny>>,
        ) -> PyResult<bool> {
            let reads = Reads::Cached(Cached {
                store: answers.0.clone(),
                entry: entry.into(),
                meta: format!("{entry}:meta").into(),
                names: names.into_iter().map(Into::into).collect(),
                recorders: records.into_iter().map(|record| recorder(py, queue, record)).collect::<PyResult<_>>()?,
                stats,
            });
            let (recorder, tracer) = (recorder(py, queue, record)?, tracer(adapter, trace));
            let served = Served { reads, rate: rated(rate), recorder, tracer, sessions: None };
            Ok(self.keep_answer((scheme, path, headers, body, role), epochs, tables, role_limit_ms, served))
        }

        /// Keeps a SQL or Cypher read the response cache answers: from `answers`, encoded as `field`
        /// beside the entry `entry`, its parts written between the texts `around`.
        #[pyo3(signature = (adapter, scheme, path, headers, body, role, answers, entry, field, *, around, session=None, epochs, tables, role_limit_ms, rate, record, queue, trace))]
        #[allow(clippy::too_many_arguments)]
        fn keep_encoded(
            &self,
            py: Python<'_>,
            adapter: &PyAdapter,
            scheme: &str,
            path: &str,
            headers: Vec<(String, String)>,
            body: &[u8],
            role: Option<&str>,
            answers: &PyStore,
            entry: &str,
            field: &str,
            around: Vec<Vec<u8>>,
            session: Option<SessionParts>,
            epochs: &PyEpochs,
            tables: Vec<i64>,
            role_limit_ms: Option<u64>,
            rate: Option<(String, u32)>,
            record: Option<Py<PyAny>>,
            queue: &PyQueue,
            trace: Option<Py<PyAny>>,
        ) -> PyResult<bool> {
            let reads = Reads::Encoded(Encoded {
                store: answers.0.clone(),
                entry: entry.into(),
                meta: format!("{entry}:meta").into(),
                beside: format!("{entry}:enc").into(),
                field: field.into(),
                around: around.into_iter().map(Into::into).collect(),
            });
            let (recorder, tracer) = (recorder(py, queue, record)?, tracer(adapter, trace));
            let served = Served { reads, rate: rated(rate), recorder, tracer, sessions: sessions(session) };
            Ok(self.keep_answer((scheme, path, headers, body, role), epochs, tables, role_limit_ms, served))
        }

        /// How many reads are kept.
        fn __len__(&self) -> usize {
            self.0.len()
        }
    }

    /// A request as Python was sent it: its scheme, path, headers and body, and its principal's role.
    type Sent<'a> = (&'a str, &'a str, Vec<(String, String)>, &'a [u8], Option<&'a str>);

    impl PyOrg {
        /// Keeps a read `served` answers from the response cache, for requests of the same text and
        /// values: its key there holds them all.
        fn keep_answer(
            &self,
            (scheme, path, headers, body, role): Sent<'_>,
            epochs: &PyEpochs,
            tables: Vec<i64>,
            role_limit_ms: Option<u64>,
            served: Served,
        ) -> bool {
            let headers: Vec<_> = headers.iter().map(|(name, value)| (name.as_str(), value.as_str())).collect();
            let Some(ask) = Ask::of(path, &headers, body).map(|ask| ask.over(scheme)) else {
                return false;
            };
            let plan = Kept {
                epochs: epochs.0.clone(),
                valid_until: None,
                // It runs no statement: the store answers, whatever the sources.
                destination: Destination { source_id: "".into(), pool: "".into() },
                tables: tables.into(),
                role_limit_ms,
                served,
                bytes: CACHED_BYTES + path.len() + body.len(),
            };
            let role = role.or(ask.headers.roles).unwrap_or_default();
            self.0.keep(&ask, role, Vec::new(), plan)
        }
    }

    /// What follows the rows of a read of any front but GraphQL's, the role's own values of the session
    /// variables it reads, whether its document says its warnings, and its end.
    type StatementParts = (Vec<u8>, Vec<(String, String)>, bool, Vec<u8>);

    /// An answer's headers after its Date, each stretch of them as it is sent, or the name of the
    /// value that stands there.
    type HeaderParts = Vec<(String, Vec<u8>)>;

    fn pieces(parts: HeaderParts) -> PyResult<Arc<[Piece]>> {
        let piece = |(kind, text): (String, Vec<u8>)| {
            Ok(match &*kind {
                "text" => Piece::Text(text.into()),
                "length" => Piece::Length,
                "age" => Piece::Age,
                "warned" => Piece::Warned,
                "origin" => Piece::Origin,
                _ => return Err(PyValueError::new_err(format!("an answer has no {kind:?}"))),
            })
        };
        parts.into_iter().map(piece).collect()
    }

    /// How one front's requests are answered: the seconds each may take, and its answers' headers,
    /// each to its own origin and to a page of another.
    #[pyclass(name = "Answers", module = "provisa._encoders.http_graphql", frozen)]
    pub struct PyAnswers(Answers);

    #[pymethods]
    impl PyAnswers {
        #[new]
        #[pyo3(signature = (*, timeout_s, headers, hit, warned))]
        fn new(
            timeout_s: f64,
            headers: (HeaderParts, HeaderParts),
            hit: (HeaderParts, HeaderParts),
            warned: (HeaderParts, HeaderParts),
        ) -> PyResult<Self> {
            let written = |(own, to_origin)| PyResult::Ok(crate::Written { own: pieces(own)?, to_origin: pieces(to_origin)? });
            Ok(Self(Answers {
                timeout: seconds("timeout_s", timeout_s)?,
                headers: written(headers)?,
                hit: written(hit)?,
                warned: written(warned)?,
            }))
        }
    }

    /// Everything a request is served with.
    #[pyclass(name = "Front", module = "provisa._encoders.http_graphql", frozen)]
    pub struct PyFront {
        orgs: Vec<(Py<PyOrg>, u64)>,
        home: Arc<str>,
        secured: Option<(Py<PyPrincipals>, Py<PyWatch>, u64)>,
        anonymous: Arc<str>,
        answers: [Answers; 10],
        batch_rows: u64,
        dated: bool,
        access_log: bool,
        rates: Arc<crate::rate::Rates>,
    }

    #[pymethods]
    impl PyFront {
        #[new]
        #[pyo3(signature = (orgs, *, home, secured, anonymous, graphql, sql, cypher, sparql, rest, jsonapi, odata, batch_rows, dated, access_log, rates))]
        #[allow(clippy::too_many_arguments)]
        fn new(
            orgs: Vec<(Py<PyOrg>, u64)>,
            home: &str,
            secured: Option<(Py<PyPrincipals>, Py<PyWatch>, u64)>,
            anonymous: &str,
            graphql: &PyAnswers,
            sql: &PyAnswers,
            cypher: &PyAnswers,
            sparql: [PyRef<'_, PyAnswers>; 4],
            rest: &PyAnswers,
            jsonapi: &PyAnswers,
            odata: &PyAnswers,
            batch_rows: u64,
            dated: bool,
            access_log: bool,
            rates: &PyRates,
        ) -> Self {
            let (home, anonymous) = (home.into(), anonymous.into());
            let [json, xml, csv, tsv] = sparql;
            Self {
                orgs,
                home,
                secured,
                anonymous,
                // SPARQL's, in the order of `sparql::Format`.
                answers: [
                    graphql.0.clone(),
                    sql.0.clone(),
                    cypher.0.clone(),
                    json.0.clone(),
                    xml.0.clone(),
                    csv.0.clone(),
                    tsv.0.clone(),
                    rest.0.clone(),
                    jsonapi.0.clone(),
                    odata.0.clone(),
                ],
                batch_rows,
                dated,
                access_log,
                rates: rates.0.clone(),
            }
        }
    }

    /// A template, the client's and the server's addresses, the Host, the User-Agent and a `GET`'s
    /// query string as sent, when it began in nanoseconds since 1970, how many it took, how many each root field's read did, the
    /// rows answered, and for an answer of the response cache how many finding and writing it did.
    type TraceParts = (
        Py<PyAny>,
        (String, u16),
        (String, u16),
        Option<String>,
        Option<String>,
        Option<String>,
        u64,
        u64,
        Vec<u64>,
        u64,
        Option<(u64, u64)>,
    );

    /// The root field, the kind, the SQLSTATE, the message and the fields of a statement's failure;
    /// last, the exception itself when Python's driver or encoder raised it.
    pub(super) type FailureParts<'py> =
        (usize, &'static str, String, String, Vec<(u8, Bound<'py, PyBytes>)>, Option<Py<PyAny>>);

    /// What each driver of Python's tells of a statement of its source's that failed.
    struct Tells;

    impl Teller for Tells {
        fn told(&self, failure: Untold) -> Option<String> {
            Python::with_gil(|py| {
                let error = match failure {
                    Untold::Pg(failure) => {
                        let (sqlstate, message, fields) = match failure {
                            Failure::Server(e) => (Some(e.sqlstate), e.message.into(), e.fields),
                            lost => (None, lost.to_string(), Vec::new()),
                        };
                        let fields: Vec<_> =
                            fields.iter().map(|(code, text)| (*code, PyBytes::new(py, text.as_bytes()))).collect();
                        let driver = py.import("provisa.executor.drivers.postgresql")?;
                        driver.call_method1("failed_statement", (sqlstate.as_deref(), message, fields))?
                    }
                    Untold::File(failure) => {
                        let driver = py.import("provisa.executor.drivers.sqlite_file")?;
                        driver.call_method1("failed_file_statement", (failure.said,))?
                    }
                };
                error.str()?.extract()
            })
            .map_err(|e: PyErr| Python::with_gil(|py| e.write_unraisable(py, None)))
            .ok()
        }
    }

    /// The `failure` of the read numbered `field`, as Python is told it.
    pub(super) fn parts_of(py: Python<'_>, field: usize, failure: Fault) -> PyResult<FailureParts<'_>> {
        let failure = match failure {
            Fault::Statement(failure) => failure,
            Fault::Raised(error) => {
                // Only PyJob.raised makes one.
                let error = error
                    .downcast::<Py<PyAny>>()
                    .map_err(|_| PyValueError::new_err("a raised failure holds no Python exception"))?;
                return Ok((field, "raised", String::new(), String::new(), Vec::new(), Some(*error)));
            }
        };
        let said = failure.to_string();
        Ok(match failure {
            Failure::Server(e) => {
                let fields = e.fields.iter().map(|(code, text)| (*code, PyBytes::new(py, text.as_bytes()))).collect();
                (field, "server", e.sqlstate.into(), e.message.into(), fields, None)
            }
            Failure::Deadline => (field, "deadline", String::new(), said, Vec::new(), None),
            Failure::ClientGone => (field, "left", String::new(), said, Vec::new(), None),
            Failure::Lost(_) | Failure::NoConnection => (field, "lost", String::new(), said, Vec::new(), None),
        })
    }

    /// One worker's adapter.
    #[pyclass(name = "Adapter", module = "provisa._encoders.http_graphql", frozen)]
    pub struct PyAdapter(pub Arc<Adapter>, Arc<Returned>, Arc<Traces>, Arc<Cancels>);

    #[pymethods]
    impl PyAdapter {
        #[new]
        fn new(secret: &str) -> Self {
            Self(Arc::new(Adapter::new(secret, Arc::new(Tells))), Arc::default(), Arc::default(), Arc::default())
        }

        #[pyo3(signature = (front))]
        fn publish(&self, front: Option<&PyFront>) {
            self.0.publish(front.map(|front| Front {
                secured: front.secured.as_ref().map(|(principals, watch, rules)| Secured {
                    principals: principals.get().0.clone(),
                    watch: watch.get().0.clone(),
                    rules: *rules,
                }),
                home: front.home.clone(),
                orgs: front
                    .orgs
                    .iter()
                    .map(|(org, model)| (org.get().0.id.clone(), (org.get().0.clone(), *model)))
                    .collect(),
                anonymous: front.anonymous.clone(),
                answers: front.answers.clone(),
                batch_rows: front.batch_rows,
                dated: front.dated,
                access_log: front.access_log,
                rates: front.rates.clone(),
            }));
        }

        #[pyo3(signature = (host, org))]
        fn host(&self, host: &str, org: Option<&str>) {
            self.0.host(host, org);
        }

        fn expire(&self) {
            self.0.expire();
        }

        /// The model in force is the one numbered `number`; 0: no connection's socket stays lent
        /// (../lent.rs).
        fn under(&self, number: u64) {
            self.0.under(number);
        }

        /// The RUNs answered while their connections' sockets were lent, since the start.
        #[getter]
        fn lent(&self) -> u64 {
            self.0.lent()
        }

        /// Each of them since the last call whose span or metrics are to be written: what its read
        /// was kept with, its org, when it began and how long it took in nanoseconds, and its rows.
        fn take_runs(&self, py: Python<'_>) -> Vec<(Py<PyAny>, String, u64, u64, Option<u64>)> {
            let parts = |run: crate::RunSeen| {
                let facts: &Py<PyAny> = run.facts.downcast_ref().expect("bolt_keep() gives an object of Python's");
                let began = run.at.duration_since(UNIX_EPOCH).map_or(0, |d| d.as_nanos() as u64);
                (facts.clone_ref(py), run.org.to_string(), began, run.took.as_nanos() as u64, run.rows)
            };
            self.0.take_runs().into_iter().map(parts).collect()
        }

        fn take_failure<'py>(&self, py: Python<'py>, named: &str) -> PyResult<Option<FailureParts<'py>>> {
            let Some((field, failure)) = self.0.take_failure(named) else { return Ok(None) };
            parts_of(py, field, failure).map(Some)
        }

        /// The deadlines of the runs of Python's whose clients left, for Python to end: waiting at
        /// most `timeout_s` for one, for a run to tell (`take_untaken`), or for a connection to
        /// open (`take_openings`).
        fn take_cancelled(&self, py: Python<'_>, timeout_s: f64) -> PyResult<Vec<Py<PyAny>>> {
            let timeout = seconds("timeout_s", timeout_s)?;
            let cancels = self.3.clone();
            Ok(py.allow_threads(move || cancels.take(timeout)))
        }

        /// Each run no thread of its line took in as long as its source's pool has a borrower
        /// wait, with the seconds it waited: Python tells it what the pool says to such a borrower
        /// (`PyJob.raised`).
        fn take_untaken(&self) -> Vec<(PyJob, f64)> {
            self.3.take_untaken().into_iter().map(|(job, wait_s)| (PyJob(Mutex::new(Some(job))), wait_s)).collect()
        }

        /// Each connection a read waits for, that psycopg's pool is to open.
        fn take_openings(&self) -> Vec<PyOpening> {
            self.3.take_openings()
        }

        /// The connections to give back to psycopg's pool, waiting at most `timeout_s` for one.
        fn take_returned(&self, py: Python<'_>, timeout_s: f64) -> PyResult<Vec<Py<PyAny>>> {
            let timeout = seconds("timeout_s", timeout_s)?;
            Ok(py.allow_threads(|| self.1.take(timeout)))
        }

        fn take_log(&self) -> Vec<(String, u16, &'static str, String, u16)> {
            let lines = self.0.take_log().into_iter();
            let line = |line: crate::LogLine| {
                (line.client.ip().to_string(), line.client.port(), line.method, line.target.into(), line.status)
            };
            lines.map(line).collect()
        }

        /// How many requests were Python's since the last call, by why.
        fn take_passes(&self) -> Vec<(&'static str, u64)> {
            self.0.take_passes()
        }

        fn take_cut(&self) -> Vec<(String, String)> {
            self.0.take_cut()
        }

        /// The requests answered since the last call whose plans were kept with a template.
        fn take_traces(&self, py: Python<'_>) -> Vec<TraceParts> {
            let held = mem::take(&mut *self.2.held());
            held.into_iter()
                .map(|(template, seen)| {
                    let address = |of: std::net::SocketAddr| (of.ip().to_string(), of.port());
                    let began = seen.at.duration_since(UNIX_EPOCH).map_or(0, |d| d.as_nanos() as u64);
                    (
                        template.clone_ref(py),
                        address(seen.client),
                        address(seen.dialled),
                        seen.host.map(Into::into),
                        seen.agent.map(Into::into),
                        seen.string.map(Into::into),
                        began,
                        seen.took.as_nanos() as u64,
                        seen.reads.iter().map(|d| d.as_nanos() as u64).collect(),
                        seen.rows,
                        seen.cached.map(|times| (times.read.as_nanos() as u64, times.written.as_nanos() as u64)),
                    )
                })
                .collect()
        }

        fn take_egress(&self) -> HashMap<String, u64> {
            self.0.take_egress().into_iter().map(|(org, bytes)| (org.to_string(), bytes)).collect()
        }

        fn take_answered(&self) -> Vec<(String, String)> {
            self.0.take_answered().into_iter().map(|(org, source)| (org.to_string(), source.to_string())).collect()
        }

        #[getter]
        fn served(&self) -> u64 {
            self.0.served()
        }
    }

    /// Whether `value` is of the kind a kept read binds rather than compiles: `text` is its JSON.
    #[pyfunction]
    pub fn bindable(text: &str) -> bool {
        json::bindable(text).is_some()
    }

    /// Where each value written in `query` stands, as the adapter reads it as a variable named by
    /// its number (written.rs): each as the start and the end of its text, in characters.
    #[pyfunction]
    pub fn written(query: &str) -> Vec<(usize, usize)> {
        let chars = |to: usize| query[..to].chars().count();
        crate::written::written(query).into_iter().map(|at| (chars(at.start), chars(at.end))).collect()
    }

    /// The filter of the REST read `target` asks for, and where each value in it that a kept read
    /// may bind stands, named by its number (rest.rs): the start and the end of its text, in
    /// characters. None when the adapter reads no such request.
    #[pyfunction]
    pub fn rest_filter(target: &str) -> Option<(String, Vec<(usize, usize)>)> {
        let (filter, written) = crate::rest::filter(target)?;
        let chars = |to: usize| filter[..to].chars().count();
        let written = written.into_iter().map(|at| (chars(at.start), chars(at.end))).collect();
        Some((filter, written))
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        /// A run as its source's line holds it, the request's hold on it, and where the deadlines
        /// of the runs to end go. `parts`: what the request reads, kept open while it waits.
        fn asked(py: Python<'_>) -> (PyJob, Asked, Arc<Cancels>, mpsc::Receiver<Part>) {
            let line = runs();
            let cancels = line.cancels.clone();
            let (parts, given) = mpsc::channel(1);
            let begun = Arc::new(Mutex::new(Begun { left: false, taken: false, deadline: None }));
            let until = Instant::now() + Duration::from_secs(30);
            let reader = Arc::new(py.None());
            let job = Job { reader: reader.clone(), values: Vec::new(), until, taken_by: until.min(Instant::now() + Duration::from_secs(10)), wait_s: 10.0, parts, begun: begun.clone() };
            let asked = Asked { begun, line, wait_s: 10.0 };
            (PyJob(Mutex::new(Some(job))), asked, cancels, given)
        }

        /// A source's line, with no thread of its own.
        fn runs() -> Arc<Runs> {
            Arc::new(Runs {
                jobs: Mutex::default(),
                any: Condvar::new(),
                closed: AtomicBool::new(false),
                cancels: Arc::new(Cancels::default()),
                wait: Duration::from_secs(10),
                free: AtomicUsize::new(0),
            })
        }

        #[test]
        fn a_request_that_stops_waiting_however_it_stops_ends_the_run_it_began() {
            pyo3::prepare_freethreaded_python();
            Python::with_gil(|py| {
                let (job, asked, cancels, _given) = asked(py);
                assert!(job.begin(py.None()));
                // Its client was lost while it was sent, or it was handed to Python: no cancel.
                drop(asked);
                assert_eq!(cancels.take(Duration::ZERO).len(), 1);
            });
        }

        #[test]
        fn a_request_that_stops_waiting_before_its_run_begins_has_it_run_nothing() {
            pyo3::prepare_freethreaded_python();
            Python::with_gil(|py| {
                let (job, asked, cancels, _given) = asked(py);
                drop(asked);
                assert!(!job.begin(py.None()));
                assert!(cancels.take(Duration::ZERO).is_empty());
            });
        }

        #[test]
        fn a_run_that_gave_its_last_part_is_not_ended_when_its_request_lets_go() {
            pyo3::prepare_freethreaded_python();
            Python::with_gil(|py| {
                let (job, asked, cancels, mut given) = asked(py);
                assert!(job.begin(py.None()));
                assert!(job.expired(py));
                assert!(matches!(given.try_recv(), Ok(Part::Deadline)));
                drop(asked);
                assert!(cancels.take(Duration::ZERO).is_empty());
            });
        }

        #[test]
        fn a_run_no_thread_took_in_time_runs_nothing_and_is_told_so_without_the_gil() {
            pyo3::prepare_freethreaded_python();
            Python::with_gil(|py| {
                let line = runs();
                let lined = Lined { line: line.clone(), reader: Arc::new(py.None()) };
                let started = lined.start(Vec::new(), Instant::now() + Duration::from_secs(30)).expect("the line is open");
                let (run, mut parts) = (started.run, started.parts);
                // Told on the listener's thread (here one of the module's pool) while Python holds
                // the GIL here, and never lets it go.
                let (sent, got) = std::sync::mpsc::channel();
                ops_runtime::submit(move || {
                    let told = run.untaken();
                    sent.send((told, run)).expect("sent");
                })
                .expect("the shared pool takes it");
                let (told, run) = got.recv_timeout(Duration::from_secs(5)).expect("untaken waited for the GIL");
                assert!(told, "never taken");
                assert!(PyLine(line.clone()).take(py, 0.0).expect("take").is_none(), "left in its line");
                // Python's cancelling thread tells it what the pool says, as its last part.
                let mut untaken = line.cancels.take_untaken();
                let (job, wait_s) = untaken.pop().expect("told");
                assert!(untaken.is_empty());
                assert!((9.0..=10.0).contains(&wait_s), "{wait_s}");
                let job = PyJob(Mutex::new(Some(job)));
                let error = PyValueError::new_err("no connection returned").into_value(py).into_any();
                assert!(job.raised(py, "no connection returned".into(), error));
                assert!(matches!(parts.try_recv(), Ok(Part::Raised { said, .. }) if said == "no connection returned"));
                drop(run);
            });
        }

        #[test]
        fn a_run_taken_from_its_line_waits_in_the_pool_only_for_what_is_left_of_its_wait() {
            pyo3::prepare_freethreaded_python();
            Python::with_gil(|py| {
                let line = runs();
                let lined = Lined { line: line.clone(), reader: Arc::new(py.None()) };
                let started = lined.start(Vec::new(), Instant::now() + Duration::from_secs(30)).expect("the line is open");
                std::thread::sleep(Duration::from_millis(300));
                let job = PyLine(line.clone()).take(py, 0.0).expect("take").expect("in its line");
                let whole = job.pool_wait_s().expect("held");
                let left = job.pool_wait_left_s().expect("held");
                assert!((9.9..=10.0).contains(&whole), "{whole}");
                assert!(left <= whole - 0.3, "the wait in the line is not taken from it: {left}");
                // A request with less time than the pool's wait has its pool wait end with it.
                let soon = lined.start(Vec::new(), Instant::now() + Duration::from_secs(2)).expect("the line is open");
                let job = PyLine(line).take(py, 0.0).expect("take").expect("in its line");
                assert!(job.pool_wait_s().expect("held") <= 2.0);
                drop((started, soon));
            });
        }

        #[test]
        fn a_run_a_thread_took_waits_on_for_its_parts() {
            pyo3::prepare_freethreaded_python();
            Python::with_gil(|py| {
                let (job, asked, _cancels, _given) = asked(py);
                job.held().as_ref().expect("held").begun.lock().expect("begun").taken = true;
                assert!(!py.allow_threads(|| asked.untaken()));
                assert!(job.begin(py.None()));
            });
        }

        #[test]
        fn a_run_begun_past_its_deadline_with_a_thread_free_is_taken_and_not_told_no_connection() {
            // Python's own path, a connection free: the request's timeout (`_registered`), never
            // a pool's "no connection returned within 0.0s" with nothing checked out.
            pyo3::prepare_freethreaded_python();
            Python::with_gil(|py| {
                let line = runs();
                let lined = Lined { line: line.clone(), reader: Arc::new(py.None()) };
                // One of the line's threads waits in `take`, not yet woken to the run.
                line.free.fetch_add(1, Ordering::Relaxed);
                let started = lined.start(Vec::new(), Instant::now()).expect("the line is open");
                assert!(started.taken_by <= Instant::now(), "its wait ends at its deadline");
                let run = started.run;
                let (untaken, run) = py.allow_threads(move || (run.untaken(), run));
                assert!(!untaken, "told no connection");
                line.free.fetch_sub(1, Ordering::Relaxed);
                let taken = PyLine(line).take(py, 0.0).expect("take").expect("the run is still given");
                assert!(taken.begin(py.None()));
                drop(run);
            });
        }

        #[test]
        fn a_run_begun_past_its_deadline_with_every_thread_busy_is_told_no_connection() {
            pyo3::prepare_freethreaded_python();
            Python::with_gil(|py| {
                let line = runs();
                let lined = Lined { line: line.clone(), reader: Arc::new(py.None()) };
                let started = lined.start(Vec::new(), Instant::now()).expect("the line is open");
                let run = started.run;
                let (untaken, run) = py.allow_threads(move || (run.untaken(), run));
                assert!(untaken, "never taken");
                assert_eq!(line.cancels.take_untaken().len(), 1);
                assert!(PyLine(line).take(py, 0.0).expect("take").is_none());
                drop(run);
            });
        }

        #[test]
        fn the_exception_a_run_raised_is_the_one_its_request_is_given() {
            pyo3::prepare_freethreaded_python();
            Python::with_gil(|py| {
                let (job, _asked, _cancels, mut given) = asked(py);
                let error = PyValueError::new_err("the source refused it").into_value(py).into_any();
                assert!(job.raised(py, "the source refused it".into(), error.clone_ref(py)));
                let Ok(Part::Raised { said, error: thrown }) = given.try_recv() else { panic!("no exception given") };
                assert_eq!(said, "the source refused it");
                let thrown = thrown.downcast::<Py<PyAny>>().expect("a Python exception");
                assert!(thrown.is(&error));
            });
        }
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyAdapter>()?;
    m.add_class::<PyRates>()?;
    m.add_class::<PySessions>()?;
    #[cfg(unix)]
    {
        m.add_class::<here::PyField>()?;
        m.add_class::<here::PyLine>()?;
        m.add_class::<here::PyRun>()?;
        m.add_class::<here::PyNumbers>()?;
        m.add_class::<here::PyJob>()?;
        m.add_class::<here::PyOpening>()?;
        m.add_class::<here::PyOrg>()?;
        m.add_class::<here::PyFront>()?;
        m.add_class::<here::PyAnswers>()?;
        m.add_class::<bolt::PyGrants>()?;
        m.add_class::<bolt::PyStop>()?;
        m.add_class::<bolt::PyAnswer>()?;
        m.add_class::<bolt::PyBack>()?;
        m.add_function(wrap_pyfunction!(bolt::bolt_bindable, &m)?)?;
        m.add_function(wrap_pyfunction!(bolt::bolt_holds, &m)?)?;
        m.add_function(wrap_pyfunction!(bolt::bolt_keep, &m)?)?;
        m.add_function(wrap_pyfunction!(here::bindable, &m)?)?;
        m.add_function(wrap_pyfunction!(here::written, &m)?)?;
        m.add_function(wrap_pyfunction!(here::rest_filter, &m)?)?;
    }
    Ok(m)
}
