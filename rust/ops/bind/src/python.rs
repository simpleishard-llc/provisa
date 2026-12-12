// provisa._encoders.bind: what Python hands the binder.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::Style;

/// A bind style by the name bind_style.py gives it.
#[pyclass(name = "Style", module = "provisa._encoders.bind", frozen, eq, hash)]
#[derive(PartialEq, Eq, Hash)]
pub struct PyStyle(pub Style);

#[pymethods]
impl PyStyle {
    #[new]
    fn new(name: &str) -> PyResult<Self> {
        Style::named(name)
            .map(Self)
            .ok_or_else(|| PyValueError::new_err(format!("{name:?} is not a bind style")))
    }

    #[getter]
    fn name(&self) -> &'static str {
        Style::ALL
            .iter()
            .find(|(s, _)| *s == self.0)
            .map(|(_, n)| *n)
            .expect("ALL lists every style")
    }

    #[getter]
    fn positional(&self) -> bool {
        self.0.positional()
    }

    #[getter]
    fn writes_values(&self) -> bool {
        self.0.writes_values()
    }

    fn __repr__(&self) -> String {
        format!("Style({:?})", self.name())
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyStyle>()?;
    Ok(m)
}
