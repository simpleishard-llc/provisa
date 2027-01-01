// provisa._encoders.mysqlexec: the MySQL driver as the Python driver calls it
// (provisa/executor/drivers/mysql_rust.py).
//
// The GIL is held to read the arguments and to build Python rows for a caller that asks for them,
// and for nothing else: connecting, signing in, sending, waiting and reading run without it.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::GILOnceCell;
use pyo3::types::{PyBytes, PyDate, PyDateTime, PyDelta, PyList, PyString, PyTuple, PyTzInfo};

use crate::conn::{Conn, Done, Started};
use crate::result::RawResult;
use crate::value::{read, Value};
use crate::{Error, Opts, Pool};

pyo3::create_exception!(
    provisa._encoders.mysqlexec,
    MySQLError,
    PyException,
    "A failure of the MySQL driver: args are (kind, code, message, sqlstate), kind one of \
     'server' (the server's error packet), 'client' (PyMySQL's client error number), \
     'pool_timeout' and 'closed'."
);

fn raise(e: Error) -> PyErr {
    let (kind, code, message, sqlstate) = match e {
        Error::Server { code, sqlstate, message } => ("server", code as i32, message, sqlstate),
        Error::Client { code, message } => ("client", code as i32, message, None),
        Error::PoolTimeout(m) => ("pool_timeout", 0, m, None),
        Error::Closed(m) => ("closed", 0, m, None),
    };
    MySQLError::new_err((kind, code, message, sqlstate))
}

fn seconds(name: &str, value: f64) -> PyResult<Duration> {
    Duration::try_from_secs_f64(value).map_err(|e| PyValueError::new_err(format!("{name}: {e}")))
}

/// A source's pool (`least` connections opened now).
#[pyclass(name = "Pool", module = "provisa._encoders.mysqlexec", frozen)]
pub struct PyPool(Arc<Pool>);

#[pymethods]
impl PyPool {
    #[new]
    #[pyo3(signature = (host, port, user, password, database, *, trusted, session, least, most, connect_timeout_s))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        py: Python<'_>,
        host: String,
        port: u16,
        user: String,
        password: Vec<u8>,
        database: Option<String>,
        trusted: Option<Vec<Vec<u8>>>,
        session: Vec<String>,
        least: usize,
        most: usize,
        connect_timeout_s: f64,
    ) -> PyResult<Self> {
        let opts = Opts {
            host,
            port,
            user,
            password,
            database,
            trusted,
            session,
            connect_timeout: seconds("connect_timeout_s", connect_timeout_s)?,
        };
        let pool = py.allow_threads(|| Pool::new(opts, least, most)).map_err(raise)?;
        Ok(Self(Arc::new(pool)))
    }

    /// `mysql:host:port/database`.
    #[getter]
    fn name(&self) -> String {
        self.0.opts().name()
    }

    /// A connection, waiting at most `wait_s` for one.
    fn lend(&self, py: Python<'_>, wait_s: f64) -> PyResult<PyLent> {
        let wait = seconds("wait_s", wait_s)?;
        let pool = self.0.clone();
        let conn = py.allow_threads(|| pool.lend(wait)).map_err(raise)?;
        Ok(PyLent {
            pool: self.0.clone(),
            thread_id: conn.thread_id,
            conn: Mutex::new(Some(conn)),
            killed: AtomicBool::new(false),
        })
    }

    /// `(open, idle)`.
    fn counts(&self) -> (usize, usize) {
        self.0.counts()
    }

    /// Close every idle connection; one still lent closes as it comes back.
    fn close(&self, py: Python<'_>) {
        py.allow_threads(|| self.0.close());
    }
}

/// A connection lent to one caller. Given back, it returns to the pool when it can serve the next
/// statement; dropped without that, or after `kill`, it is closed.
#[pyclass(name = "Lent", module = "provisa._encoders.mysqlexec", frozen)]
pub struct PyLent {
    pool: Arc<Pool>,
    /// The connection's server thread, read without its lock: `kill` runs on another thread
    /// while the statement holds the connection.
    thread_id: u32,
    conn: Mutex<Option<Conn>>,
    killed: AtomicBool,
}

impl PyLent {
    fn conn(&self) -> MutexGuard<'_, Option<Conn>> {
        self.conn.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn with<T: Send>(&self, py: Python<'_>, f: impl FnOnce(&mut Conn) -> crate::Result<T> + Send) -> PyResult<T> {
        py.allow_threads(|| {
            let mut held = self.conn();
            let conn = held.as_mut().ok_or_else(|| Error::Closed("the connection was given back".into()))?;
            f(conn)
        })
        .map_err(raise)
    }
}

#[pymethods]
impl PyLent {
    /// The server's thread for this connection: what `kill` names.
    #[getter]
    fn thread_id(&self) -> u32 {
        self.thread_id
    }

    /// Whether the server reads a backslash in a string as itself (NO_BACKSLASH_ESCAPES).
    #[getter]
    fn no_backslash_escapes(&self) -> bool {
        self.conn().as_ref().is_some_and(Conn::no_backslash_escapes)
    }

    /// Whether the server last said a transaction is open (`ping` asks it).
    #[getter]
    fn in_transaction(&self) -> bool {
        self.conn().as_ref().is_some_and(Conn::in_transaction)
    }

    /// Whether the server last said each statement commits by itself.
    #[getter]
    fn autocommit(&self) -> bool {
        self.conn().as_ref().is_some_and(Conn::autocommit)
    }

    /// Ask the server for its status: an error a statement ended with carries none.
    fn ping(&self, py: Python<'_>) -> PyResult<()> {
        self.with(py, Conn::ping)
    }

    /// Whether a result's rows are still arriving.
    #[getter]
    fn in_rows(&self) -> bool {
        self.conn().as_ref().is_some_and(Conn::in_rows)
    }

    /// The whole of `sql`'s first result: a `RawResult`, or a `Done` for one with no rows.
    fn query(&self, py: Python<'_>, sql: &[u8]) -> PyResult<PyObject> {
        let sql = sql.to_vec();
        match self.with(py, move |c| c.query(&sql))? {
            Ok(rows) => Ok(Py::new(py, PyRawResult(Arc::new(rows)))?.into_any()),
            Err(done) => Ok(Py::new(py, PyDone(done))?.into_any()),
        }
    }

    /// Send `sql` and read its head: its column names, whose rows `next_rows` reads, or a `Done`.
    fn start(&self, py: Python<'_>, sql: &[u8]) -> PyResult<PyObject> {
        let sql = sql.to_vec();
        match self.with(py, move |c| c.start(&sql))? {
            Started::Rows(columns) => Ok(PyList::new(py, columns.iter().map(|c| c.name.as_str()))?.into_any().unbind()),
            Started::Done(done) => Ok(Py::new(py, PyDone(done))?.into_any()),
        }
    }

    /// Up to `most` more rows of the result being read (none once it has ended).
    fn next_rows(&self, py: Python<'_>, most: usize) -> PyResult<PyRawResult> {
        let rows = self.with(py, move |c| c.next_rows(most))?;
        Ok(PyRawResult(Arc::new(rows)))
    }

    /// End the running statement from a second connection (KILL QUERY); this one is then closed
    /// when given back, as the cancel may reach the server after the statement has ended.
    fn kill(&self, py: Python<'_>) -> PyResult<()> {
        // Never the connection's lock: the statement being killed holds it.
        self.killed.store(true, Ordering::SeqCst);
        let (pool, id) = (self.pool.clone(), self.thread_id);
        py.allow_threads(|| pool.kill(id)).map_err(raise)
    }

    /// Back to the pool: kept when it can serve the next statement (never inside a transaction) and
    /// was not killed.
    fn give_back(&self, py: Python<'_>) {
        let conn = self.conn().take();
        if let Some(conn) = conn {
            let pool = self.pool.clone();
            let killed = self.killed.load(Ordering::SeqCst);
            py.allow_threads(move || if killed { pool.discard(conn) } else { pool.give_back(conn) });
        }
    }

    /// Closed, its place in the pool freed.
    fn discard(&self, py: Python<'_>) {
        let conn = self.conn().take();
        if let Some(conn) = conn {
            let pool = self.pool.clone();
            py.allow_threads(move || pool.discard(conn));
        }
    }
}

impl Drop for PyLent {
    fn drop(&mut self) {
        if let Some(conn) = self.conn.get_mut().unwrap_or_else(PoisonError::into_inner).take() {
            self.pool.discard(conn);
        }
    }
}

/// What a statement with no rows said.
#[pyclass(name = "Done", module = "provisa._encoders.mysqlexec", frozen)]
pub struct PyDone(Done);

#[pymethods]
impl PyDone {
    /// The rows it changed.
    #[getter]
    fn affected(&self) -> u64 {
        self.0.affected
    }

    /// LAST_INSERT_ID() as its OK carried it.
    #[getter]
    fn insert_id(&self) -> u64 {
        self.0.insert_id
    }

    fn __repr__(&self) -> String {
        format!("Done(affected={}, insert_id={})", self.0.affected, self.0.insert_id)
    }
}

/// Rows as the server sent them. The encoders read them where they are (json.MyBatches); `rows()`
/// builds the Python rows PyMySQL would, for a caller that reads rows.
#[pyclass(name = "RawResult", module = "provisa._encoders.mysqlexec", frozen)]
pub struct PyRawResult(pub Arc<RawResult>);

static DECIMAL: GILOnceCell<Py<PyAny>> = GILOnceCell::new();

#[pymethods]
impl PyRawResult {
    fn __len__(&self) -> usize {
        self.0.rows()
    }

    /// The columns' names.
    #[getter]
    fn columns(&self) -> Vec<String> {
        self.0.columns().iter().map(|c| c.name.clone()).collect()
    }

    /// The rule each column is read by (`int`, `decimal`, `timestamp`, `text`, `bytes`, ...).
    #[getter]
    fn rules(&self) -> Vec<&'static str> {
        self.0.columns().iter().map(|c| c.rule.name()).collect()
    }

    /// Each row as a tuple of the values PyMySQL's converters make (the driver's TIMESTAMP rule
    /// with them): int, float, Decimal, datetime, date, timedelta, str, bytes or None.
    fn rows<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let r = &*self.0;
        let decimal = DECIMAL.get_or_try_init(py, || py.import("decimal")?.getattr("Decimal").map(Bound::unbind))?.bind(py);
        let utc = PyTzInfo::utc(py)?;
        let out = PyList::empty(py);
        for i in 0..r.rows() {
            let mut row = Vec::with_capacity(r.width());
            for (j, column) in r.columns().iter().enumerate() {
                let value = read(column.rule, r.cell(i, j)).map_err(PyValueError::new_err)?;
                row.push(match value {
                    Value::Null => py.None().into_bound(py),
                    Value::Int(v) => v.into_pyobject(py)?.into_any(),
                    Value::Float(v) => v.into_pyobject(py)?.into_any(),
                    Value::Decimal(t) => decimal.call1((t,))?,
                    Value::DateTime(c, in_utc) => PyDateTime::new(
                        py,
                        c.year,
                        c.month,
                        c.day,
                        c.hour,
                        c.minute,
                        c.second,
                        c.micro,
                        if in_utc { Some(&*utc) } else { None },
                    )?
                    .into_any(),
                    Value::Date(y, m, d) => PyDate::new(py, y, m, d)?.into_any(),
                    Value::Duration(us) => {
                        let (secs, micro) = (us.div_euclid(1_000_000), us.rem_euclid(1_000_000));
                        let (days, secs) = (secs.div_euclid(86_400), secs.rem_euclid(86_400));
                        PyDelta::new(py, days as i32, secs as i32, micro as i32, false)?.into_any()
                    }
                    Value::Text(t) => PyString::new(py, t).into_any(),
                    Value::Bytes(b) => PyBytes::new(py, b).into_any(),
                });
            }
            out.append(PyTuple::new(py, row)?)?;
        }
        Ok(out)
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyPool>()?;
    m.add_class::<PyLent>()?;
    m.add_class::<PyDone>()?;
    m.add_class::<PyRawResult>()?;
    m.add("MySQLError", py.get_type::<MySQLError>())?;
    Ok(m)
}
