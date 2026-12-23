// provisa._encoders.runtime: what Python reads of the module's threads.

use pyo3::prelude::*;

/// How many threads provisa._encoders has started in this process (none until one has work).
#[pyfunction]
fn threads() -> usize {
    crate::threads()
}

/// The names of the recorders registered with the background thread, in order.
#[pyfunction]
fn recorders() -> Vec<&'static str> {
    crate::recorders()
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_function(wrap_pyfunction!(threads, &m)?)?;
    m.add_function(wrap_pyfunction!(recorders, &m)?)?;
    Ok(m)
}
