// provisa._encoders.token: what Python hands the token check, and what it is told.

use std::sync::Arc;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::{Algorithm, Checker, Claims, Detail, Key, Refusal, RoleHeader, Rules};
use crate::{Segment, TokenCheck, Undecided, Verdict};

/// One provider's check, as Python publishes it: `keys` is `(kid, algorithm, material)` each, and
/// `unusable` a `(kid, algorithm, text)` for each key whose tokens are all refused with `text`.
#[pyclass(name = "Rules", module = "provisa._encoders.token", frozen)]
pub struct PyRules(pub Arc<Checker>);

type KeyArg = (Option<String>, String, Vec<u8>);
type UnusableArg = (Option<String>, String, String);

fn key(kid: Option<String>, name: &str, material: Result<Arc<[u8]>, Box<str>>) -> PyResult<Key> {
    let algorithm = Algorithm::named(name)
        .ok_or_else(|| PyValueError::new_err(format!("{name:?} is not an algorithm Provisa accepts")))?;
    Ok(Key {
        kid: kid.map(Into::into),
        algorithm,
        material,
    })
}

#[pymethods]
impl PyRules {
    #[new]
    #[pyo3(signature = (generation, keys, *, unusable=Vec::new(), keys_valid_until=None, audience=None, issuer=None, required=Vec::new(), leeway_s=0))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        generation: u64,
        keys: Vec<KeyArg>,
        unusable: Vec<UnusableArg>,
        keys_valid_until: Option<i64>,
        audience: Option<Vec<String>>,
        issuer: Option<String>,
        required: Vec<String>,
        leeway_s: u32,
    ) -> PyResult<Self> {
        let usable = keys
            .into_iter()
            .map(|(kid, name, material)| key(kid, &name, Ok(material.into())));
        let unusable = unusable
            .into_iter()
            .map(|(kid, name, text)| key(kid, &name, Err(text.into())));
        let boxed = |names: Vec<String>| names.into_iter().map(Into::into).collect();
        let rules = Rules {
            generation,
            keys: usable.chain(unusable).collect::<PyResult<_>>()?,
            keys_valid_until,
            audience: audience.map(boxed),
            issuer: issuer.map(Into::into),
            required: required.into_iter().map(Into::into).collect(),
            leeway_s,
        };
        let checker = Checker::new(Arc::new(rules)).map_err(PyValueError::new_err)?;
        Ok(Self(Arc::new(checker)))
    }

    /// The GIL is kept: the check is shorter than a wait to take it again.
    fn check(&self, token: &str, now: i64) -> PyVerdict {
        PyVerdict(self.0.check(token, now))
    }

    #[getter]
    fn generation(&self) -> u64 {
        self.0.rules().generation
    }

    fn __repr__(&self) -> String {
        format!("{:?}", self.0.rules())
    }
}

/// The result of one check.
#[pyclass(name = "Verdict", module = "provisa._encoders.token", frozen)]
pub struct PyVerdict(Verdict);

#[pymethods]
impl PyVerdict {
    /// The valid token's payload, JSON text; None for a token that is not.
    #[getter]
    fn payload<'py>(&self, py: Python<'py>) -> Option<Bound<'py, PyBytes>> {
        match &self.0 {
            Verdict::Valid(Claims { payload, .. }) => Some(PyBytes::new(py, payload)),
            _ => None,
        }
    }

    /// Why the token is refused: PyJWT's class by name, and its text.
    #[getter]
    fn refusal(&self) -> Option<(String, &str)> {
        self.refused().map(|r| (format!("{:?}", r.class), &*r.text))
    }

    /// The claim a MissingRequiredClaimError names.
    #[getter]
    fn missing(&self) -> Option<&str> {
        match &self.refused()?.detail {
            Detail::Claim(name) => Some(name),
            _ => None,
        }
    }

    /// The segment, by its place in the token, whose text is not JSON.
    #[getter]
    fn not_json(&self) -> Option<usize> {
        match self.refused()?.detail {
            Detail::NotJson(Segment::Header) => Some(0),
            Detail::NotJson(Segment::Payload) => Some(1),
            _ => None,
        }
    }

    /// Whether the JWKS must be read before this token can be checked.
    #[getter]
    fn keys_stale(&self) -> bool {
        matches!(self.0, Verdict::Undecided(Undecided::KeysStale { .. }))
    }

    /// The kid the undecided token names, as UTF-8.
    #[getter]
    fn kid<'py>(&self, py: Python<'py>) -> Option<Bound<'py, PyBytes>> {
        match &self.0 {
            Verdict::Undecided(Undecided::KeysStale { kid }) => kid.as_ref().map(|kid| PyBytes::new(py, kid)),
            _ => None,
        }
    }
}

impl PyVerdict {
    fn refused(&self) -> Option<&Refusal> {
        match &self.0 {
            Verdict::Refused(refusal) => Some(refusal),
            _ => None,
        }
    }
}

/// The roles a role header names, in its order, each once.
#[pyfunction]
fn role_names(header: &str) -> Vec<String> {
    RoleHeader::parse(header).0.into_iter().map(Into::into).collect()
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyRules>()?;
    m.add_class::<PyVerdict>()?;
    m.add_function(wrap_pyfunction!(role_names, &m)?)?;
    Ok(m)
}
