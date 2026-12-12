// provisa._encoders.pgexec: what Python hands the execute.

use std::sync::Arc;

use pyo3::prelude::*;

use crate::Facts;

/// What the driver read of a connection when it opened it.
#[pyclass(name = "Facts", module = "provisa._encoders.pgexec", frozen, eq)]
#[derive(PartialEq)]
pub struct PyFacts(pub Arc<Facts>);

#[pymethods]
impl PyFacts {
    #[new]
    #[pyo3(signature = (source_id, *, raw_readable, prepares))]
    fn new(source_id: &str, raw_readable: bool, prepares: bool) -> Self {
        Self(Arc::new(Facts {
            source_id: source_id.into(),
            raw_readable,
            prepares,
        }))
    }

    fn __repr__(&self) -> String {
        format!("{:?}", self.0)
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyFacts>()?;
    Ok(m)
}
