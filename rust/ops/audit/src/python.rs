// provisa._encoders.audit: what Python hands the audit queue.

use std::time::Duration;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::Limits;

/// The queue's bounds, writer.py's constants.
#[pyclass(name = "Limits", module = "provisa._encoders.audit", frozen, eq)]
#[derive(PartialEq)]
pub struct PyLimits(pub Limits);

fn seconds(name: &str, value: f64) -> PyResult<Duration> {
    Duration::try_from_secs_f64(value).map_err(|e| PyValueError::new_err(format!("{name}: {e}")))
}

#[pymethods]
impl PyLimits {
    #[new]
    #[pyo3(signature = (*, capacity, batch, batch_wait_s, no_deadline_wait_s))]
    fn new(capacity: usize, batch: usize, batch_wait_s: f64, no_deadline_wait_s: f64) -> PyResult<Self> {
        if capacity == 0 || batch == 0 {
            return Err(PyValueError::new_err(
                "an audit queue and its batches hold at least one record",
            ));
        }
        Ok(Self(Limits {
            capacity,
            batch,
            batch_wait: seconds("batch_wait_s", batch_wait_s)?,
            no_deadline_wait: seconds("no_deadline_wait_s", no_deadline_wait_s)?,
        }))
    }

    fn __repr__(&self) -> String {
        format!("{:?}", self.0)
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyLimits>()?;
    Ok(m)
}
