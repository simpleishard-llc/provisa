// provisa._encoders.pgexec: the execute as the Python driver calls it
// (provisa/executor/drivers/postgresql.py).
//
// The GIL is held to read the arguments and to have psycopg take each result, and for nothing
// else: sending, waiting and reading the socket run without it.

use std::ffi::{c_void, CString};
use std::ptr::NonNull;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::types::PyBytes;

use crate::exchange::{drive, Exchange, Run, Turn};
use crate::lender::{self, Grant, Refused};
use crate::libpq::{libpq, status};
use crate::stop::{GRACE, LAST_ROWS};
use crate::{After, Cancelled, Conn, Facts, Format, Lent, ServerError, Session, Stop, Values};

/// What the driver read of a connection when it first lent it.
#[pyclass(name = "Facts", module = "provisa._encoders.pgexec", frozen, eq)]
#[derive(PartialEq)]
pub struct PyFacts(pub Arc<Facts>);

#[pymethods]
impl PyFacts {
    #[new]
    #[pyo3(signature = (pool, *, raw_readable, zone, prepares))]
    fn new(pool: &str, raw_readable: bool, zone: Option<&str>, prepares: bool) -> Self {
        Self(Arc::new(Facts {
            pool: pool.into(),
            raw_readable,
            zone: zone.map(Into::into),
            prepares,
        }))
    }

    fn __repr__(&self) -> String {
        format!("{:?}", self.0)
    }
}

/// Ends one statement from another thread.
#[pyclass(name = "Stop", module = "provisa._encoders.pgexec", frozen)]
pub struct PyStop(pub Stop);

#[pymethods]
impl PyStop {
    #[new]
    fn new() -> Self {
        Self(Stop::new())
    }

    /// The request's deadline has passed or its client has left: asks the server to end the
    /// statement this was given to. Returns at once.
    fn cancel(&self) {
        self.0.cancel(Cancelled::Deadline);
    }
}

/// psycopg's exception `name` with `message`.
fn psycopg_error(py: Python<'_>, name: &str, message: String) -> PyErr {
    let made = py.import("psycopg.errors").and_then(|m| m.getattr(name)?.call1((message,)));
    made.map_or_else(|e| e, PyErr::from_value)
}

/// The address of the `PGconn` psycopg's `pgconn` holds.
fn address(pgconn: &Bound<'_, PyAny>) -> PyResult<Conn> {
    let ptr: Option<usize> = pgconn.getattr("pgconn_ptr")?.extract()?;
    match NonNull::new(ptr.unwrap_or(0) as *mut c_void) {
        Some(conn) => Ok(Conn(conn)),
        None => Err(psycopg_error(pgconn.py(), "OperationalError", "the connection is closed".into())),
    }
}

/// One connection of psycopg's, for as long as it is open.
#[pyclass(name = "Session", module = "provisa._encoders.pgexec", frozen)]
pub struct PySession(pub Arc<Session>);

#[pymethods]
impl PySession {
    /// `prepared_max`: the most statements the connection keeps prepared. `wipe`: what is sent as
    /// each borrower gives the connection back, to undo all it may have left there.
    #[new]
    #[pyo3(signature = (pgconn, facts, prepared_max, wipe=None))]
    fn new(pgconn: &Bound<'_, PyAny>, facts: &PyFacts, prepared_max: usize, wipe: Option<&str>) -> PyResult<Self> {
        let pq = libpq().map_err(pyo3::exceptions::PyRuntimeError::new_err)?;
        let wipe = wipe.map(CString::new).transpose()?;
        let session = Session::new(pq, address(pgconn)?, facts.0.clone(), prepared_max, wipe);
        Ok(Self(Arc::new(session)))
    }

    /// Whether the connection must be closed rather than lent again.
    #[getter]
    fn discarded(&self) -> bool {
        self.0.discarded()
    }

    /// Waits for the wipe sent as the connection was last given back, before it goes to psycopg's
    /// pool, which closes a connection the server still answers.
    fn settle(&self, py: Python<'_>) {
        py.allow_threads(|| Exchange::settle(&self.0));
    }

    /// Runs `statement` (`$n` placeholders) and gives psycopg's `PGresult` of it, the first when
    /// the text holds several statements. `values`, `types` and `formats` are as psycopg's
    /// transformer dumps them. With `zone`, the statement runs in a transaction of its own that
    /// holds the session's TimeZone. A refusal is psycopg's own exception. `stop` ends it.
    #[pyo3(signature = (pgconn, stop, statement, values, types, formats, zone=None))]
    #[allow(clippy::too_many_arguments)] // psycopg's dumped statement, part by part
    fn run<'py>(
        &self,
        pgconn: &Bound<'py, PyAny>,
        stop: &PyStop,
        statement: &[u8],
        values: Option<Vec<Option<Bound<'py, PyAny>>>>,
        types: Vec<u32>,
        formats: Option<Vec<i32>>,
        zone: Option<&str>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let values = (values, types, formats);
        self.taking(pgconn, stop, statement, values, |run| run, zone)?.next(pgconn.py())
    }

    /// As `run`, its rows given at most `rows` at a time, as they arrive.
    #[allow(clippy::too_many_arguments)] // psycopg's dumped statement, part by part
    fn read<'py>(
        &self,
        pgconn: &Bound<'py, PyAny>,
        stop: &PyStop,
        statement: &[u8],
        values: Option<Vec<Option<Bound<'py, PyAny>>>>,
        types: Vec<u32>,
        formats: Option<Vec<i32>>,
        rows: i32,
    ) -> PyResult<PyReading> {
        let values = (values, types, formats);
        let taking = self.taking(pgconn, stop, statement, values, |run| run.in_chunks(rows), None)?;
        Ok(PyReading(Mutex::new(taking)))
    }
}

/// A statement's values, their types and their formats as psycopg dumps them.
type Dumped<'py> = (Option<Vec<Option<Bound<'py, PyAny>>>>, Vec<u32>, Option<Vec<i32>>);

impl PySession {
    fn taking(
        &self,
        pgconn: &Bound<'_, PyAny>,
        stop: &PyStop,
        statement: &[u8],
        (values, types, formats): Dumped<'_>,
        read: impl FnOnce(Run) -> Run,
        zone: Option<&str>,
    ) -> PyResult<Taking> {
        if address(pgconn)? != self.0.conn {
            return Err(PyValueError::new_err("the session is another connection's"));
        }
        let text = CString::new(statement).map_err(|_| PyValueError::new_err("a statement with a NUL"))?;
        let sent = dumped(values.unwrap_or_default(), &types, formats.unwrap_or_default())?;
        if !self.0.begin() {
            return Err(PyValueError::new_err("the connection is running another statement"));
        }
        let run = read(Run::new(self.0.clone(), stop.0.clone(), text, types.into(), sent, zone, Format::Text));
        let pgconn = pgconn.clone().unbind();
        Ok(Taking { pgconn, run, stop: stop.0.clone(), ended: false, rows: None, answer: None, refusal: None })
    }
}

/// A statement whose rows are taken as they arrive. Dropped before its end, it leaves its session
/// discarded.
#[pyclass(name = "Reading", module = "provisa._encoders.pgexec", frozen)]
pub struct PyReading(Mutex<Taking>);

#[pymethods]
impl PyReading {
    /// Whether the statement has ended: its session may run another.
    #[getter]
    fn ended(&self) -> bool {
        self.taking().ended
    }

    /// The next rows, as psycopg's `PGresult`. The last has none, and says the statement has
    /// ended. A refusal is psycopg's own exception, and the end too.
    fn next<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let mut taking = self.taking();
        if taking.ended {
            return Err(PyValueError::new_err("the statement has ended"));
        }
        taking.next(py)
    }

    /// Ends the statement, whose other rows nobody reads. `Session.discarded` says whether its
    /// connection is lost with it.
    fn abandon(&self, py: Python<'_>) -> PyResult<()> {
        self.taking().abandon(py)
    }
}

impl PyReading {
    /// One caller at a time reads a statement: `next` holds this while it waits, the GIL released.
    fn taking(&self) -> MutexGuard<'_, Taking> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

/// Each value's bytes as libpq is given them.
fn dumped(values: Vec<Option<Bound<'_, PyAny>>>, types: &[u32], formats: Vec<i32>) -> PyResult<Values> {
    if values.len() != types.len() || values.len() != formats.len() {
        return Err(PyValueError::new_err("each value has one type and one format"));
    }
    let mut sent = Values::with_capacity(values.len());
    for (value, format) in values.iter().zip(formats) {
        let binary = format != 0;
        match value {
            None => sent.push(None, binary),
            Some(v) => match v.downcast::<PyBytes>() {
                Ok(b) => sent.push(Some(b.as_bytes()), binary),
                // Any other buffer a dumper gives (bytearray, memoryview), copied to bytes.
                Err(_) => {
                    let copied = v.py().get_type::<PyBytes>().call1((v,))?;
                    sent.push(Some(&copied.extract::<PyBackedBytes>()?), binary);
                }
            },
        }
    }
    Ok(sent)
}

/// A run whose results psycopg takes.
struct Taking {
    pgconn: Py<PyAny>,
    run: Run,
    stop: Stop,
    ended: bool,
    /// The rows that have just arrived, of a statement read in chunks.
    rows: Option<Py<PyAny>>,
    /// The caller's statement's first whole result.
    answer: Option<Py<PyAny>>,
    /// The first result that is an error.
    refusal: Option<Py<PyAny>>,
}

impl Taking {
    /// The next rows, or the statement run to its end.
    fn next<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let mut signal = None;
        let turn = loop {
            let turn = match self.run.at_hand() {
                Some(turn) => turn,
                None => {
                    let (run, signal) = (&mut self.run, &mut signal);
                    // Between two waits, as psycopg does: Ctrl-C on the main thread ends the
                    // statement, and the statement's end gives the connection back.
                    let mut tick = |stop: &Stop| {
                        if let (None, Err(e)) = (&signal, Python::with_gil(|py| py.check_signals())) {
                            *signal = Some(e);
                            stop.cancel(Cancelled::ClientGone);
                        }
                    };
                    py.allow_threads(|| drive(run, None, &mut tick))
                }
            };
            match turn {
                Turn::Answer => self.take(py)?,
                turn => break turn,
            }
            if signal.is_none() {
                if let Some(rows) = self.rows.take() {
                    return Ok(rows.into_bound(py));
                }
            }
        };
        self.ended = true;
        let words = self.lost(py, turn)?;
        // A cancel request still on its way is waited for, so it does not reach the next
        // statement.
        if self.stop.asked().is_some() {
            py.allow_threads(|| self.run.end());
        }
        self.run.end();
        if let (None, Some(unwiped)) = (&signal, self.run.refusal()) {
            return Err(failed(py, unwiped)?);
        }
        match (signal, self.refusal.take(), words, self.answer.take()) {
            (Some(signal), ..) => Err(signal),
            (None, Some(refusal), ..) => Err(refused(py, refusal.bind(py), self.pgconn.bind(py))?),
            (None, None, Some(words), _) => Err(psycopg_error(py, "OperationalError", words)),
            (None, None, None, Some(answer)) => Ok(answer.into_bound(py)),
            (None, None, None, None) => {
                Err(psycopg_error(py, "InternalError", "got no result from the query".into()))
            }
        }
    }

    fn abandon(&mut self, py: Python<'_>) -> PyResult<()> {
        // A statement the server has ended is not cancelled: the request would outlive it, and take
        // the connection with it. Its last rows are at most what the sockets hold.
        let until = Instant::now() + LAST_ROWS;
        while !self.ended {
            match self.run.at_hand() {
                Some(Turn::Answer) => self.take(py)?,
                Some(_) => self.ended = true,
                None if self.stop.asked().is_none() && py.allow_threads(|| self.run.arrives(until)) => {}
                None => {
                    self.stop.cancel(Cancelled::ClientGone);
                    let turn = py.allow_threads(|| drive(&mut self.run, None, &mut |_| {}));
                    self.ended = turn != Turn::Answer;
                }
            }
            self.rows = None;
        }
        py.allow_threads(|| self.run.end());
        Ok(())
    }

    /// Has psycopg take the result that has arrived.
    fn take(&mut self, py: Python<'_>) -> PyResult<()> {
        let result = self.pgconn.bind(py).call_method0("get_result")?;
        if result.is_none() {
            // SAFETY: no result is passed.
            unsafe { self.run.took(None) };
            return Ok(());
        }
        let ptr: usize = result.getattr("pgresult_ptr")?.extract()?;
        let answering = self.run.answering();
        let ptr = ptr as *const c_void;
        // SAFETY: psycopg's PGresult is alive, and its pointer is of this run's connection.
        let (ok, rows) = unsafe { (self.run.took(Some(ptr)), self.run.is_rows(ptr)) };
        if !ok && self.refusal.is_none() {
            self.refusal = Some(result.unbind());
        } else if ok && rows {
            self.rows = Some(result.unbind());
        } else if ok && answering && self.answer.is_none() {
            self.answer = Some(result.unbind());
        }
        Ok(())
    }

    /// What ended the run short of its end, in psycopg's words.
    fn lost(&self, py: Python<'_>, turn: Turn) -> PyResult<Option<String>> {
        match turn {
            Turn::Lost(step) => {
                let said: String = self.pgconn.bind(py).call_method0("get_error_message")?.extract()?;
                Ok(Some(format!("{step} failed: {said}")))
            }
            Turn::Stopped => Ok(Some(format!(
                "the statement did not end within {}s of its cancellation",
                GRACE.as_secs_f64()
            ))),
            _ => Ok(None),
        }
    }
}

/// psycopg's exception for what the server refused of a run's own, as the compiled adapter's is told.
fn failed(py: Python<'_>, error: ServerError) -> PyResult<PyErr> {
    let fields: Vec<_> = error.fields.iter().map(|(code, text)| (*code, PyBytes::new(py, text.as_bytes()))).collect();
    let driver = py.import("provisa.executor.drivers.postgresql")?;
    let made = driver.call_method1("failed_statement", (&*error.sqlstate, &*error.message, fields))?;
    Ok(PyErr::from_value(made))
}

/// psycopg's exception for a result that is no answer (`Cursor._raise_for_result`).
fn refused(py: Python<'_>, result: &Bound<'_, PyAny>, pgconn: &Bound<'_, PyAny>) -> PyResult<PyErr> {
    let code: i32 = result.getattr("status")?.extract()?;
    if matches!(code, status::COPY_IN | status::COPY_OUT | status::COPY_BOTH) {
        let words = "COPY cannot be used with this method; use copy() instead";
        return Ok(psycopg_error(py, "ProgrammingError", words.into()));
    }
    let encoding = pgconn.getattr("_encoding")?;
    let made = py.import("psycopg.errors")?.call_method1("error_from_result", (result, encoding))?;
    Ok(PyErr::from_value(made))
}

/// What the lender keeps of a connection: the driver's own object for it, and its session.
pub struct Owner {
    pub held: Py<PyAny>,
    pub session: Py<PySession>,
}

impl lender::Wiped for Owner {
    fn wiped(&self) -> bool {
        self.session.get().0.wiped()
    }
}

/// The one place a source's connections are lent.
#[pyclass(name = "Lender", module = "provisa._encoders.pgexec", frozen)]
pub struct PyLender(pub lender::Lender<Owner>);

#[pymethods]
impl PyLender {
    /// For a psycopg pool of `min_size` to `max_size` connections.
    #[new]
    fn new(min_size: usize, max_size: usize) -> Self {
        Self(lender::Lender::new(min_size, max_size))
    }

    /// The object of a connection no one uses, waiting at most `timeout` seconds in arrival
    /// order; None when the caller may take one from psycopg's pool instead. `returned` ends that
    /// right.
    fn lend(&self, py: Python<'_>, timeout: f64) -> PyResult<Option<Py<PyAny>>> {
        // As psycopg's pool: no budget left is no connection, whoever is idle.
        let given = if timeout <= 0.0 {
            Err(Refused::NoConnection)
        } else {
            match self.0.lend() {
                Ok(None) => py.allow_threads(|| self.0.wait(Duration::from_secs_f64(timeout))),
                Ok(Some(grant)) => Ok(grant),
                Err(e) => Err(e),
            }
        };
        match given {
            Ok(Grant::Lent(lent)) => Ok(Some(lent.owner.held)),
            Ok(Grant::Open) => Ok(None),
            Err(e) => {
                let (name, words) = match e {
                    Refused::NoConnection => {
                        ("PoolTimeout", format!("couldn't get a connection after {timeout:.2} sec"))
                    }
                    Refused::Closed => ("PoolClosed", "the pool is already closed".into()),
                    Refused::Unopened => unreachable!("only a borrower another opens for is told so"),
                };
                Err(PyErr::from_value(py.import("psycopg_pool")?.getattr(name)?.call1((words,))?))
            }
        }
    }

    /// Takes a connection back. `keep`: it is open and in no transaction; `expires_in`: the
    /// seconds psycopg's pool keeps it for. True when the caller is to give it to psycopg's pool,
    /// and then call `returned`.
    fn give_back(&self, held: Py<PyAny>, session: Py<PySession>, keep: bool, expires_in: f64) -> bool {
        if keep {
            session.get().0.wipe(); // before another may be lent it
        }
        let after = if keep && !session.get().0.discarded() { After::Keep } else { After::Discard };
        let expires = Instant::now() + Duration::from_secs_f64(expires_in.max(0.0));
        let lent = Lent { owner: Owner { held, session }, expires };
        self.0.give_back(lent, after).is_some()
    }

    /// A connection is back in psycopg's pool, or none was got from it.
    fn returned(&self) {
        self.0.returned();
    }

    /// The connections past the smallest size that no one has used for `max_idle` seconds, for
    /// psycopg's pool, which closes what it does not need. `returned` follows each.
    fn surplus(&self, max_idle: f64) -> Vec<Py<PyAny>> {
        self.0.surplus(Duration::from_secs_f64(max_idle)).into_iter().map(|l| l.owner.held).collect()
    }

    /// Whether it holds more connections than the smallest size.
    fn above_min(&self) -> bool {
        self.0.above_min()
    }

    /// Lends nothing more. The idle connections, for psycopg's pool.
    fn close(&self) -> Vec<Py<PyAny>> {
        self.0.close().into_iter().map(|l| l.owner.held).collect()
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyFacts>()?;
    m.add_class::<PyStop>()?;
    m.add_class::<PySession>()?;
    m.add_class::<PyReading>()?;
    m.add_class::<PyLender>()?;
    Ok(m)
}
