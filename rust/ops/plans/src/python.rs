// provisa._encoders.plans: what Python hands the kept-plan registry.

use std::sync::Arc;

use pyo3::prelude::*;

use crate::{Epochs, ModelVersion};

/// The versions in force, as Python publishes them when any moves.
#[pyclass(name = "Epochs", module = "provisa._encoders.plans", frozen, eq)]
#[derive(PartialEq)]
pub struct PyEpochs(pub Arc<Epochs>);

#[pymethods]
impl PyEpochs {
    #[new]
    #[pyo3(signature = (schema_boot_id, schema_version, *, governance, replicas, hot, views, sources, engine))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        schema_boot_id: &str,
        schema_version: u64,
        governance: u64,
        replicas: u64,
        hot: u64,
        views: u64,
        sources: u64,
        engine: u64,
    ) -> Self {
        let model = ModelVersion {
            boot: schema_boot_id.into(),
            schema: schema_version,
        };
        Self(Arc::new(Epochs {
            model,
            governance,
            replicas,
            hot,
            views,
            sources,
            engine,
        }))
    }

    fn __repr__(&self) -> String {
        format!("{:?}", self.0)
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyEpochs>()?;
    Ok(m)
}
