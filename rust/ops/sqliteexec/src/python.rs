// provisa._encoders.sqliteexec: a SQLite source's file as Python opens it for the adapter and lets
// it go for a write (provisa/api/kept_reads.py).

use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;

use crate::{Failure, File};

pyo3::create_exception!(
    provisa._encoders.sqliteexec,
    SQLiteRefused,
    PyException,
    "SQLite does not take a statement, or does not open the file: its result code and its message."
);

fn raise(failure: Failure) -> PyErr {
    SQLiteRefused::new_err((failure.code, failure.said))
}

/// One file's read-only connections, at most `most` of them.
#[pyclass(name = "File", module = "provisa._encoders.sqliteexec", frozen)]
pub struct PyFile(pub Arc<File>);

#[pymethods]
impl PyFile {
    #[new]
    fn new(path: PathBuf, most: usize) -> PyResult<Self> {
        Ok(Self(Arc::new(File::new(path, most).map_err(raise)?)))
    }

    /// How many columns `sql` gives, a read written with `$1` to `$count`; None while a writer
    /// holds the file. `SQLiteRefused` for a statement this SQLite does not take.
    fn check(&self, py: Python<'_>, sql: &str, count: usize) -> PyResult<Option<usize>> {
        let file = self.0.clone();
        py.allow_threads(move || file.check(sql, count)).transpose().map_err(raise)
    }

    /// Whether nothing is read of it now: closed, or a writer holds it.
    #[getter]
    fn away(&self) -> bool {
        self.0.away()
    }

    /// Reads nothing more of the file until `resume`, for a writer.
    fn pause(&self) {
        self.0.pause();
    }

    /// Whether every connection of a paused file is closed, waiting at most `wait_s`.
    fn let_go(&self, py: Python<'_>, wait_s: f64) -> PyResult<bool> {
        let wait = Duration::try_from_secs_f64(wait_s).map_err(|e| PyValueError::new_err(format!("wait_s: {e}")))?;
        let file = self.0.clone();
        Ok(py.allow_threads(move || file.let_go(wait)))
    }

    /// The writer that paused it has ended.
    fn resume(&self) {
        self.0.resume();
    }

    /// Reads nothing more of the file, ever.
    fn close(&self) {
        self.0.close();
    }

    /// The connections lent, and those open and idle.
    fn counts(&self) -> (usize, usize) {
        self.0.counts()
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyFile>()?;
    m.add("SQLiteRefused", py.get_type::<SQLiteRefused>())?;
    Ok(m)
}
