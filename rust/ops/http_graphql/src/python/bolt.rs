//! What Python gives and is given of a kept Bolt RUN (../bolt.rs): what each session may read, the
//! reads kept for it, and an answer whose rows are taken a few at a time with the GIL let go.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Instant;

use encoder_cells::rows::Kind;
use encoder_cells::shapes::Holds;
use ops_audit::python::PyQueue;
use ops_bind::python::PyTemplate;
use ops_pgexec::Cancelled;
use ops_plans::python::PyEpochs;
use ops_plans::{Destination, Kept};
use ops_token::SessionValue;
use packstream_encoder::python::{python_of, text_of};
use packstream_encoder::records::Unnumbered;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

use super::here::{
    parts_of, recorder, replicas, seconds, sessions, FailureParts, PyAdapter, PyNumbers, PyOrg, PyRun, ReplicaParts, SessionParts,
    PLAN_BYTES,
};
use crate::bolt::{Asked, Columns, Grant, Grants, Read, Registers, Run};
use crate::core::{Answering, RowLimit, Short, Stop, Taken, Unwritten};
use crate::{Fault, Reads, Served};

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
/// what Python says of each answer, given back with it (`BoltAnswer.facts`); `bound`: the parameters the template binds; `limit`: the rows a
/// client may have where the statement asks for one more, and the record of an answer cut there.
/// False when it is not kept: a column's values are written by Python alone, or it is no such
/// message.
#[pyfunction]
#[pyo3(signature = (org, adapter, message, *, ops, role, bound, template, run, columns, read, offsets, numbers, facts, limit, constants, replicas, record, queue, session, epochs, tables, source_id, pool, role_limit_ms))]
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
        let registers = Arc::new(Registering::new(py, register));
        let (adapter, stop) = (adapter.0.clone(), stop.0.clone());
        let answered = py.allow_threads(|| {
            let grants = locked(&self.0).clone();
            let asked = Asked { grants: &grants, begins, major, begun, until, stop, registers: registers.clone() };
            adapter.run(message, asked)
        });
        Ok(match answered {
            Ok(answered) => {
                let facts: &Py<PyAny> = answered.facts.downcast_ref().expect("bolt_keep() gives an object of Python's");
                let answer = PyAnswer {
                    facts: facts.clone_ref(py),
                    warnings: answered.answer.warnings().iter().map(|said| said.to_string()).collect(),
                    rows: answered.answer.rows(),
                    held: Mutex::new(Some(answered.answer)),
                    registers,
                };
                (Some(answer), None, None)
            }
            // Registering failed: Python, which registers them itself, says how.
            Err(Short::Python(why)) => (None, Some(why.said()), None),
            Err(Short::Failed(at, fault)) => (None, None, Some(parts_of(py, at, fault)?)),
        })
    }
}

/// The nodes and relationships of one answer that Python registers.
struct Registering {
    register: Py<PyAny>,
    /// Those asked for since they were last registered.
    asked: Mutex<(Py<PyDict>, Py<PyDict>)>,
    /// What registering them raised.
    failed: Mutex<Option<PyErr>>,
}

impl Registering {
    fn new(py: Python<'_>, register: Py<PyAny>) -> Self {
        let none = || PyDict::new(py).unbind();
        Self { register, asked: Mutex::new((none(), none())), failed: Mutex::default() }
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
            let asked = locked(&self.asked);
            let into = if edge { &asked.1 } else { &asked.0 };
            into.bind(py).set_item(of.identity, (text_of(py, of.kind)?, properties))
        }))
    }

    fn numbers(&self) -> Result<(HashMap<String, i64>, HashMap<String, i64>), Unwritten> {
        self.failing(Python::with_gil(|py| {
            let none = || PyDict::new(py).unbind();
            let (nodes, edges) = std::mem::replace(&mut *locked(&self.asked), (none(), none()));
            self.register.bind(py).call1((nodes, edges))?.extract()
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

impl PyAnswer {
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
            Err(stopped) => match (locked(&self.registers.failed).take(), stopped.short(0)) {
                (Some(error), _) => parts_of(py, 0, Fault::Raised(Box::new(error.into_value(py).into_any())))?,
                (None, Short::Failed(at, fault)) => parts_of(py, at, fault)?,
                (None, Short::Python(why)) => (0, "unwritten", String::new(), why.said().into(), Vec::new(), None),
            },
        };
        Ok((PyBytes::new(py, b""), 0, false, false, Some(failure)))
    }
}
