//! What Python gives and is given of a kept Bolt RUN (../bolt.rs): what each session may read, the
//! reads kept for it, and an answer whose rows are taken a few at a time with the GIL let go.

use std::any::Any;
use std::collections::HashMap;
use std::mem::ManuallyDrop;
use std::net::TcpStream;
use std::os::fd::{FromRawFd, RawFd};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use encoder_cells::rows::Kind;
use encoder_cells::shapes::Holds;
use ops_audit::python::PyQueue;
use ops_bind::python::PyTemplate;
use ops_pgexec::Cancelled;
use ops_plans::python::PyEpochs;
use ops_plans::{Destination, Kept};
use ops_token::python::{PyPlanes, PyWatch};
use ops_token::{Grants as Stamps, SessionValue};
use packstream_encoder::python::{python_of, text_of};
use packstream_encoder::records::Unnumbered;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

use super::here::{
    parts_of, recorder, replicas, seconds, sessions, FailureParts, PyAdapter, PyNumbers, PyOrg, PyRun, ReplicaParts, SessionParts,
    PLAN_BYTES,
};
use crate::bolt::{Asked, Columns, Grant, Grants, Read, Registers, Run, Words};
use crate::core::{Answering, RowLimit, Short, Stop, Stopped, Taken, Unwritten};
use crate::lent::{Access, Back, Left, Lent, Open, Sending, Talk, Terms};
use crate::{Fault, Live, Reads, Served};

fn locked<T>(of: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    of.lock().unwrap_or_else(PoisonError::into_inner)
}

/// The names of the parameters of the RUN `message` whose values a kept read may bind; None for a
/// message the adapter does not read.
#[pyfunction]
pub fn bolt_bindable(message: &[u8]) -> Option<Vec<String>> {
    Some(Run::of(message)?.bindable().into_iter().map(Into::into).collect())
}

/// Whether the RUN `message` has a read in `org` that can be served to `role` (`ops`: over a database
/// that shows the domains of the operation too).
#[pyfunction]
pub fn bolt_holds(org: &PyOrg, message: &[u8], ops: bool, role: &str) -> bool {
    Run::of(message).is_some_and(|run| org.0.holds(&run.asked(ops), role))
}

/// Keeps in `org` the read the RUN `message` was answered by. `columns`: each one's name and what it holds,
/// `read` how each is read from libpq, `offsets` whether an instant is told by its offset; `facts`:
/// what Python says of each answer, given back with it (`BoltAnswer.facts`); `words`: what is said of
/// one where Python does not (`PyGrants.serve`): its columns' names and what it says when its row
/// limit cut it, packed, and whether it is read whole; `bound`: the parameters the template binds; `limit`: the rows a
/// client may have where the statement asks for one more, and the record of an answer cut there.
/// False when it is not kept: a column's values are written by Python alone, or it is no such
/// message.
#[pyfunction]
#[pyo3(signature = (org, adapter, message, *, ops, role, bound, template, run, columns, read, offsets, numbers, facts, words, limit, constants, replicas, record, queue, session, epochs, tables, source_id, pool, role_limit_ms))]
#[allow(clippy::too_many_arguments)]
pub fn bolt_keep(
    py: Python<'_>,
    org: &PyOrg,
    adapter: &PyAdapter,
    message: &[u8],
    ops: bool,
    role: &str,
    bound: Vec<String>,
    template: &PyTemplate,
    run: &PyRun,
    columns: Vec<(String, String)>,
    read: Vec<(u32, Kind)>,
    offsets: bool,
    numbers: &PyNumbers,
    facts: Py<PyAny>,
    words: (Vec<u8>, Option<Vec<u8>>, bool),
    limit: Option<(u64, Option<Py<PyAny>>)>,
    constants: Vec<(String, String)>,
    replicas: Vec<ReplicaParts>,
    record: Option<Py<PyAny>>,
    queue: &PyQueue,
    session: SessionParts,
    epochs: &PyEpochs,
    tables: Vec<i64>,
    source_id: &str,
    pool: &str,
    role_limit_ms: Option<u64>,
) -> PyResult<bool> {
    let Some(asked) = Run::of(message) else { return Ok(false) };
    let holds = |(name, holds): (String, String)| match Holds::named(&holds) {
        Some(holds) => Ok((name, holds)),
        None => Err(PyValueError::new_err(format!("a column holds no {holds:?}"))),
    };
    let columns = columns.into_iter().map(holds).collect::<PyResult<Vec<_>>>()?;
    let Some(columns) = Columns::new(columns, read, offsets, numbers.0.clone()) else { return Ok(false) };
    let limit = limit.map(|(rows, record)| Ok::<_, PyErr>(RowLimit { rows, recorder: recorder(py, queue, record)? })).transpose()?;
    let reads = Reads::Bolt(Box::new(Read {
        template: template.0.clone(),
        statements: run.statements(py, adapter)?,
        columns: Arc::new(columns),
        facts: Arc::new(facts),
        words: Arc::new(Words { fields: words.0.into(), cut: words.1.map(Into::into), whole: words.2 }),
        limit,
        replicas: self::replicas(replicas),
        recorder: recorder(py, queue, record)?,
        constants: constants.into_iter().map(|(name, text)| (name.into(), text.into())).collect(),
    }));
    let plan = Kept {
        epochs: epochs.0.clone(),
        valid_until: None,
        destination: Destination { source_id: source_id.into(), pool: pool.into() },
        tables: tables.into(),
        role_limit_ms,
        served: Served { reads, rate: None, recorder: None, tracer: None, sessions: sessions(Some(session)) },
        bytes: PLAN_BYTES + message.len(),
    };
    Ok(org.0.keep(&asked.asked(ops), role, bound.into_iter().map(Into::into).collect(), plan))
}

/// Ends one RUN from another thread, for as long as its rows are read.
#[pyclass(name = "BoltStop", module = "provisa._encoders.http_graphql", frozen)]
pub struct PyStop(Stop);

#[pymethods]
impl PyStop {
    #[new]
    fn new() -> Self {
        Self(Stop::default())
    }

    /// Its deadline has passed. Returns at once.
    fn cancel(&self) {
        self.0.cancel(Cancelled::Deadline);
    }
}

/// What one session's RUNs are answered from: each database Python resolved for it since it signed
/// in, by the name it was given.
#[pyclass(name = "BoltGrants", module = "provisa._encoders.http_graphql", frozen)]
pub struct PyGrants(Mutex<Grants>);

/// An answer begun, why the RUN is Python's, or the failure of its statement: one of the three.
type Said<'py> = (Option<PyAnswer>, Option<&'static str>, Option<FailureParts<'py>>);

#[pymethods]
impl PyGrants {
    #[new]
    fn new() -> Self {
        Self(Mutex::default())
    }

    fn __len__(&self) -> usize {
        locked(&self.0).len()
    }

    /// Nothing is granted any more.
    fn clear(&self) {
        locked(&self.0).clear();
    }

    /// A RUN of `database` (None: it names none) reads `org` as `role`. `user_id`: whom its records
    /// name; `graph_user`: whose graph session it reads; `session`: the session variables it binds.
    #[pyo3(signature = (database, org, *, role, user_id, graph_user, session, ops))]
    #[allow(clippy::too_many_arguments)]
    fn grant(
        &self,
        database: Option<&str>,
        org: &PyOrg,
        role: &str,
        user_id: &str,
        graph_user: &str,
        session: HashMap<String, String>,
        ops: bool,
    ) {
        let session = session.into_iter().map(|(name, text)| (name.into(), SessionValue::One(text.into()))).collect();
        let (org, role, user_id) = (org.0.clone(), role.into(), user_id.into());
        let grant = Grant { org, role, user_id, graph_user: graph_user.into(), session, ops };
        locked(&self.0).insert(database.map(Into::into), Arc::new(grant));
    }

    /// Answers the RUN `message` from a kept read. `begins`: the database its transaction's BEGIN
    /// named; `major`: the version of Bolt spoken; `left_s`: what is left of its time;
    /// `register(nodes, edges)`: gives the numbers of those that have none yet, by identity.
    #[pyo3(signature = (adapter, message, *, begins, major, left_s, stop, register))]
    #[allow(clippy::too_many_arguments)]
    fn run<'py>(
        &self,
        py: Python<'py>,
        adapter: &PyAdapter,
        message: &[u8],
        begins: Option<&str>,
        major: u8,
        left_s: f64,
        stop: &PyStop,
        register: Py<PyAny>,
    ) -> PyResult<Said<'py>> {
        let begun = Instant::now();
        let until = begun + seconds("left_s", left_s.max(0.0))?;
        let registers = Arc::new(Registering::new(Arc::new(register)));
        let (adapter, stop) = (adapter.0.clone(), stop.0.clone());
        let answered = py.allow_threads(|| {
            let grants = locked(&self.0).clone();
            let asked = Asked { grants: &grants, begins, major, begun, until, stop, registers: registers.clone() };
            adapter.run(message, asked)
        });
        Ok(match answered {
            Ok(answered) => (Some(PyAnswer::of(py, &*answered.facts, answered.answer, registers)), None, None),
            // Registering failed: Python, which registers them itself, says how.
            Err(Short::Python(why)) => (None, Some(why.said()), None),
            Err(Short::Failed(at, fault)) => (None, None, Some(parts_of(py, at, fault)?)),
        })
    }

    /// Answers what comes on the socket `fd`, which is this thread's alone, until a message is
    /// Python's (../lent.rs). `unread`: what was read of it already. `org`: whose bytes are metered;
    /// `under`: the number of the model these databases were resolved under; `access`: the access
    /// stamps the session rests on and where they are read; `ends`: when the first of what it rests
    /// on does, in seconds since 1970; `asked_s`: how long an outside directory's last answer still
    /// holds; `timeout_s`: how long a request may take; `traced`: whether each RUN is told of
    /// (`PyAdapter.take_runs`); `in_tx`, `begins`, `next_qid`, `last_qid`: where the session stands.
    /// The rest as `run`.
    #[pyo3(signature = (adapter, fd, unread, *, org, under, access, ends, asked_s, major, timeout_s, traced, register, in_tx, begins, next_qid, last_qid))]
    #[allow(clippy::too_many_arguments)]
    fn serve(
        &self,
        py: Python<'_>,
        adapter: &PyAdapter,
        fd: RawFd,
        unread: Vec<u8>,
        org: &str,
        under: u64,
        access: Option<(Py<PyWatch>, Py<PyPlanes>, u64, u64, u64)>,
        ends: Option<i64>,
        asked_s: Option<f64>,
        major: u8,
        timeout_s: f64,
        traced: bool,
        register: Py<PyAny>,
        in_tx: bool,
        begins: Option<&str>,
        next_qid: i64,
        last_qid: Option<i64>,
    ) -> PyResult<PyBack> {
        let asked_until = asked_s.map(|s| seconds("asked_s", s.max(0.0))).transpose()?.map(|left| Instant::now() + left);
        let access = access.map(|(watch, planes, platform, home, org)| Access {
            watch: watch.get().0.clone(),
            planes: planes.get().0.clone(),
            grants: Stamps { platform, home, org },
        });
        let timeout = seconds("timeout_s", timeout_s)?;
        let (org, register) = (org.into(), Arc::new(register));
        let grants = locked(&self.0).clone();
        let talk = Talk { in_tx, begins: begins.map(Into::into), next_qid, last_qid };
        // SAFETY: the caller holds it open until this returns, and it is not closed here.
        let socket = ManuallyDrop::new(unsafe { TcpStream::from_raw_fd(fd) });
        let back = py.allow_threads(|| {
            socket.set_nonblocking(false)?;
            let lent = Lent {
                adapter: &adapter.0,
                grants: &grants,
                terms: Terms { under, access, ends, asked_until },
                major,
                org,
                timeout,
                traced,
                registers: || Arc::new(Registering::new(register.clone())),
                talk,
                open: None,
                sending: Sending::to(&socket),
            };
            let back = lent.serve(unread);
            // Python's loop waits for it, and is never held up by it.
            socket.set_nonblocking(true).map(|()| back)
        })?;
        PyBack::of(py, back)
    }
}

/// A socket given back: what is still to be read and sent, where the session stands, and the
/// message, or the answer, Python goes on with.
#[pyclass(name = "BoltBack", module = "provisa._encoders.http_graphql", frozen)]
pub struct PyBack {
    /// What was read and not answered: the next message, from its start.
    #[pyo3(get)]
    unread: Py<PyBytes>,
    /// What was answered and not sent. It was metered.
    #[pyo3(get)]
    unsent: Py<PyBytes>,
    #[pyo3(get)]
    in_tx: bool,
    #[pyo3(get)]
    begins: Option<String>,
    #[pyo3(get)]
    next_qid: i64,
    #[pyo3(get)]
    last_qid: Option<i64>,
    /// A RUN no kept read answered, whole; then why it is Python's, or how its read failed.
    #[pyo3(get)]
    run: Option<Py<PyBytes>>,
    #[pyo3(get)]
    why: Option<&'static str>,
    /// Without a RUN: how the open answer ended in the middle of a PULL.
    #[pyo3(get)]
    failure: Option<Py<PyAny>>,
    /// The open answer, what ends it, and whether its client was told that it began.
    #[pyo3(get)]
    answer: Option<Py<PyAnswer>>,
    #[pyo3(get)]
    stop: Option<Py<PyStop>>,
    #[pyo3(get)]
    told: bool,
    /// Of the answer, or of the one that failed: how long ago its RUN came, and its qid.
    #[pyo3(get)]
    spent_s: f64,
    #[pyo3(get)]
    qid: Option<i64>,
    _live: Option<Live>,
}

impl PyBack {
    fn of(py: Python<'_>, back: Back<Registering>) -> PyResult<Self> {
        let bytes = |of: &[u8]| PyBytes::new(py, of).unbind();
        let parts = |parts: FailureParts<'_>| parts.into_pyobject(py).map(|parts| parts.into_any().unbind());
        let mut given = Self {
            unread: bytes(&back.unread),
            unsent: bytes(&back.unsent),
            in_tx: back.talk.in_tx,
            begins: back.talk.begins.map(Into::into),
            next_qid: back.talk.next_qid,
            last_qid: back.talk.last_qid,
            run: None,
            why: None,
            failure: None,
            answer: None,
            stop: None,
            told: false,
            spent_s: 0.0,
            qid: None,
            _live: None,
        };
        let mut spent = Duration::ZERO;
        match back.left {
            Left::Nothing => {}
            Left::Run(message, short) => {
                given.run = Some(bytes(&message));
                match short {
                    Short::Python(why) => given.why = Some(why.said()),
                    Short::Failed(at, fault) => given.failure = Some(parts(parts_of(py, at, fault)?)?),
                }
            }
            Left::Failed { why, registers, begun, qid } => {
                given.failure = Some(parts(ended_by(py, why, &registers)?)?);
                (spent, given.qid) = (begun.elapsed(), qid);
            }
        }
        if let Some(Open { answer, stop, facts, registers, begun, qid, told, live, .. }) = back.open {
            given.answer = Some(Py::new(py, PyAnswer::of(py, &*facts, answer, registers))?);
            given.stop = Some(Py::new(py, PyStop(stop))?);
            given._live = Some(live);
            (spent, given.qid, given.told) = (begun.elapsed(), qid, told);
        }
        given.spent_s = spent.as_secs_f64();
        Ok(given)
    }
}

/// What registering one answer's nodes and relationships is asked with: each by its identity.
type Unregistered = (Py<PyDict>, Py<PyDict>);

/// The nodes and relationships of one answer that Python registers.
struct Registering {
    register: Arc<Py<PyAny>>,
    /// Those asked for since they were last registered. Most answers ask for none, and take no GIL
    /// to say so.
    asked: Mutex<Option<Unregistered>>,
    /// What registering them raised.
    failed: Mutex<Option<PyErr>>,
}

impl Registering {
    fn new(register: Arc<Py<PyAny>>) -> Self {
        Self { register, asked: Mutex::default(), failed: Mutex::default() }
    }

    fn none(py: Python<'_>) -> Unregistered {
        (PyDict::new(py).unbind(), PyDict::new(py).unbind())
    }

    fn failing<T>(&self, done: PyResult<T>) -> Result<T, Unwritten> {
        done.map_err(|error| {
            *locked(&self.failed) = Some(error);
            Unwritten::Python
        })
    }
}

impl Registers for Registering {
    fn ask(&self, edge: bool, of: Unnumbered<'_>) -> Result<(), Unwritten> {
        self.failing(Python::with_gil(|py| {
            let properties = PyDict::new(py);
            for (name, value) in of.properties.held() {
                properties.set_item(text_of(py, name)?, python_of(py, value)?)?;
            }
            let mut asked = locked(&self.asked);
            let (nodes, edges) = asked.get_or_insert_with(|| Self::none(py));
            let into = if edge { edges } else { nodes };
            into.bind(py).set_item(of.identity, (text_of(py, of.kind)?, properties))
        }))
    }

    fn numbers(&self) -> Result<(HashMap<String, i64>, HashMap<String, i64>), Unwritten> {
        self.failing(Python::with_gil(|py| {
            let asked = locked(&self.asked).take().unwrap_or_else(|| Self::none(py));
            self.register.bind(py).call1(asked)?.extract()
        }))
    }
}

/// An answer begun: its rows as RECORD messages in their chunks, a few at a time.
#[pyclass(name = "BoltAnswer", module = "provisa._encoders.http_graphql", frozen)]
pub struct PyAnswer {
    /// What its read was kept with.
    #[pyo3(get)]
    facts: Py<PyAny>,
    /// What it warns of, each as `extensions.warnings` holds it.
    #[pyo3(get)]
    warnings: Vec<String>,
    /// How many rows it has, when its first batch was all of them.
    #[pyo3(get)]
    rows: Option<u64>,
    held: Mutex<Option<Answering>>,
    registers: Arc<Registering>,
}

/// The records, how many, whether more are left, whether the limit left rows out, and the failure
/// that ended the answer in place of all of them.
type Records<'py> = (Bound<'py, PyBytes>, u64, bool, bool, Option<FailureParts<'py>>);

#[pymethods]
impl PyAnswer {
    /// At most `most` of its rows, and no more than are written: fewer do not mean the end.
    fn take<'py>(&self, py: Python<'py>, most: u64) -> PyResult<Records<'py>> {
        self.next(py, move |answer| answer.take(most))
    }

    /// As `take`, of rows its client wants none of.
    fn skip<'py>(&self, py: Python<'py>, most: u64) -> PyResult<Records<'py>> {
        self.next(py, move |answer| answer.skip(most))
    }

    /// Reads what is left of it now, to be taken later: its connection is given back meanwhile.
    fn read_whole(&self, py: Python<'_>) {
        py.allow_threads(|| {
            if let Some(answer) = &mut *locked(&self.held) {
                answer.read_whole();
            }
        });
    }

    /// Its deadline has passed, while its client held it or a wait for its rows was cut short.
    /// Nothing, when it has ended.
    fn expired(&self, py: Python<'_>) {
        py.allow_threads(|| {
            if let Some(answer) = locked(&self.held).take() {
                answer.expired();
            }
        });
    }

    /// No more of it is read. Its record counts the rows given.
    fn close(&self, py: Python<'_>) {
        py.allow_threads(|| drop(locked(&self.held).take()));
    }
}

/// How an answer whose client was told that it began ended, as Python is told.
fn ended_by<'py>(py: Python<'py>, why: Stopped, registers: &Registering) -> PyResult<FailureParts<'py>> {
    Ok(match (locked(&registers.failed).take(), why.short(0)) {
        (Some(error), _) => parts_of(py, 0, Fault::Raised(Box::new(error.into_value(py).into_any())))?,
        (None, Short::Failed(at, fault)) => parts_of(py, at, fault)?,
        (None, Short::Python(why)) => (0, "unwritten", String::new(), why.said().into(), Vec::new(), None),
    })
}

impl PyAnswer {
    fn of(py: Python<'_>, facts: &(dyn Any + Send + Sync), answer: Answering, registers: Arc<Registering>) -> Self {
        let facts: &Py<PyAny> = facts.downcast_ref().expect("bolt_keep() gives an object of Python's");
        Self {
            facts: facts.clone_ref(py),
            warnings: answer.warnings().iter().map(|said| said.to_string()).collect(),
            rows: answer.rows(),
            held: Mutex::new(Some(answer)),
            registers,
        }
    }

    fn next<'py>(
        &self,
        py: Python<'py>,
        take: impl FnOnce(Answering) -> Result<Taken, crate::core::Stopped> + Send,
    ) -> PyResult<Records<'py>> {
        let taken = py.allow_threads(|| {
            let answer = locked(&self.held).take()?;
            Some(take(answer).map(|Taken { bytes, rows, rest, cut }| {
                let more = rest.is_some();
                *locked(&self.held) = rest;
                (bytes, rows, more, cut)
            }))
        });
        let failure = match taken.ok_or_else(|| PyRuntimeError::new_err("the answer has ended"))? {
            Ok((bytes, rows, more, cut)) => return Ok((PyBytes::new(py, &bytes), rows, more, cut, None)),
            Err(stopped) => ended_by(py, stopped, &self.registers)?,
        };
        Ok((PyBytes::new(py, b""), 0, false, false, Some(failure)))
    }
}
