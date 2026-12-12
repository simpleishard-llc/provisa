// provisa._encoders.token: what Python hands the token check.

use std::sync::Arc;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::{Algorithm, Key, Rules};

/// One provider's check, as Python publishes it: `keys` is `(kid, algorithm, material)` each.
#[pyclass(name = "Rules", module = "provisa._encoders.token", frozen)]
pub struct PyRules(pub Arc<Rules>);

type KeyArg = (Option<String>, String, Vec<u8>);

#[pymethods]
impl PyRules {
    #[new]
    #[pyo3(signature = (generation, keys, *, keys_valid_until=None, audience=None, issuer=None, required=Vec::new(), leeway_s=0))]
    fn new(
        generation: u64,
        keys: Vec<KeyArg>,
        keys_valid_until: Option<i64>,
        audience: Option<Vec<String>>,
        issuer: Option<String>,
        required: Vec<String>,
        leeway_s: u32,
    ) -> PyResult<Self> {
        let keys = keys
            .into_iter()
            .map(|(kid, name, material)| {
                let algorithm = Algorithm::named(&name)
                    .ok_or_else(|| PyValueError::new_err(format!("{name:?} is not an algorithm Provisa accepts")))?;
                Ok(Key {
                    kid: kid.map(Into::into),
                    algorithm,
                    material: material.into(),
                })
            })
            .collect::<PyResult<Vec<_>>>()?;
        if keys.is_empty() {
            return Err(PyValueError::new_err("token rules hold no key"));
        }
        let boxed = |names: Vec<String>| names.into_iter().map(Into::into).collect();
        Ok(Self(Arc::new(Rules {
            generation,
            keys,
            keys_valid_until,
            audience: audience.map(boxed),
            issuer: issuer.map(Into::into),
            required: required.into_iter().map(Into::into).collect(),
            leeway_s,
        })))
    }

    #[getter]
    fn generation(&self) -> u64 {
        self.0.generation
    }

    fn __repr__(&self) -> String {
        format!("{:?}", self.0)
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyRules>()?;
    Ok(m)
}
