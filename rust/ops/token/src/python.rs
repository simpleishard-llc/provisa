// provisa._encoders.token: what Python hands the token check and the kept principals, and what it
// is told.

use std::sync::Arc;
use std::time::Duration;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::{
    AccessStamp, Candidate, Grants, Moment, Planes, Principal, PrincipalKey, Principals, Reading, Watch, BOUND,
};
use crate::{Algorithm, Checker, Claims, Detail, Key, Refusal, RoleHeader, Rules};
use crate::{Segment, Serving, SessionValue, TokenCheck, Undecided, Verdict};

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

    #[getter]
    fn keys_valid_until(&self) -> Option<i64> {
        self.0.rules().keys_valid_until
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

/// What a kept principal is found by.
#[pyclass(name = "PrincipalKey", module = "provisa._encoders.token", frozen)]
pub struct PyKey(pub PrincipalKey);

#[pymethods]
impl PyKey {
    #[new]
    #[pyo3(signature = (credential, *, org, roles, env))]
    fn new(credential: &str, org: Option<&str>, roles: Option<&str>, env: Option<&str>) -> Self {
        Self(PrincipalKey::new(credential, org, roles, env))
    }
}

/// The access stamps and the clock one read of the control plane gave.
#[pyclass(name = "Reading", module = "provisa._encoders.token", frozen)]
pub struct PyReading(pub Reading);

#[pymethods]
impl PyReading {
    #[new]
    #[pyo3(signature = (*, platform, home, org, at))]
    fn new(platform: u64, home: u64, org: u64, at: i64) -> Self {
        Self(Reading {
            grants: Grants { platform, home, org },
            at,
        })
    }

    /// The control plane's clock.
    #[getter]
    fn at(&self) -> i64 {
        self.0.at
    }

    #[getter]
    fn platform(&self) -> u64 {
        self.0.grants.platform
    }

    #[getter]
    fn home(&self) -> u64 {
        self.0.grants.home
    }

    #[getter]
    fn org(&self) -> u64 {
        self.0.grants.org
    }

    fn __repr__(&self) -> String {
        format!("{:?}", self.0)
    }
}

/// The schemas whose stamps one org's principals rest on.
#[pyclass(name = "Planes", module = "provisa._encoders.token", frozen)]
pub struct PyPlanes(pub Arc<Planes>);

#[pymethods]
impl PyPlanes {
    #[new]
    #[pyo3(signature = (*, platform, home, org))]
    fn new(platform: &str, home: &str, org: &str) -> PyResult<Self> {
        let planes = Planes::new(platform, home, org);
        let planes = planes.ok_or_else(|| PyValueError::new_err("a schema name with a NUL"))?;
        Ok(Self(Arc::new(planes)))
    }

    #[getter]
    fn schemas(&self) -> (&str, &str, &str) {
        let [platform, home, org] = self.0.schemas();
        (platform, home, org)
    }
}

/// An instant, for a read that starts now.
#[pyclass(name = "Moment", module = "provisa._encoders.token", frozen)]
pub struct PyMoment(pub Moment);

#[pymethods]
impl PyMoment {
    /// `ago`: that many seconds before now, for a test.
    #[new]
    #[pyo3(signature = (*, ago=0.0))]
    fn new(ago: f64) -> PyResult<Self> {
        let now = Moment::now();
        let ago = Duration::try_from_secs_f64(ago).map_err(|e| PyValueError::new_err(e.to_string()))?;
        let running = now.running.checked_sub(ago);
        let wall = now.wall.checked_sub(ago);
        match (running, wall) {
            (Some(running), Some(wall)) => Ok(Self(Moment { running, wall })),
            _ => Err(PyValueError::new_err("before the clock began")),
        }
    }
}

/// What this worker last read of the access stamps.
#[pyclass(name = "Watch", module = "provisa._encoders.token", frozen)]
pub struct PyWatch(pub Arc<Watch>);

#[pymethods]
impl PyWatch {
    #[new]
    fn new() -> Self {
        Self(Arc::default())
    }

    /// The stamps of `planes`; None when they were not read within the bound.
    fn current(&self, planes: &PyPlanes) -> Option<PyReading> {
        self.0.current(&planes.0, Moment::now()).map(PyReading)
    }

    fn saw(&self, schema: &str, stamp: u64, at: i64, began: &PyMoment) {
        self.0.saw(schema, stamp, at, began.0);
    }

    /// The schemas to read now.
    fn watched(&self) -> Vec<String> {
        let schemas = self.0.watched(Moment::now());
        schemas.iter().map(|schema| schema.to_string()).collect()
    }

    fn forget(&self, schema: &str) {
        self.0.forget(schema);
    }
}

/// What a credential was resolved to.
#[pyclass(name = "Principal", module = "provisa._encoders.token", frozen)]
pub struct PyPrincipal(pub Arc<Principal>);

#[pymethods]
impl PyPrincipal {
    #[getter]
    fn user_id(&self) -> &str {
        &self.0.user_id
    }

    #[getter]
    fn org_id(&self) -> Option<&str> {
        self.0.org_id.as_deref()
    }

    #[getter]
    fn role_id(&self) -> &str {
        &self.0.role_id
    }

    /// The session values, by name.
    #[getter]
    fn session(&self) -> PyResult<Vec<(&str, &str)>> {
        let held = self.0.session.iter();
        held.map(|(name, value)| match value {
            SessionValue::One(text) => Ok((&**name, &**text)),
            SessionValue::Each(_) => Err(PyValueError::new_err(format!("{name} holds several values"))),
        })
        .collect()
    }

    #[getter]
    fn valid_until(&self) -> Option<i64> {
        self.0.valid_until
    }
}

/// A kept principal not held against the stamps yet.
#[pyclass(name = "Candidate", module = "provisa._encoders.token", frozen)]
pub struct PyCandidate(pub Candidate);

#[pymethods]
impl PyCandidate {
    #[getter]
    fn org_id(&self) -> Option<&str> {
        self.0.org_id()
    }

    #[getter]
    fn planes(&self) -> PyPlanes {
        PyPlanes(self.0.planes().clone())
    }
}

/// One worker's kept principals.
#[pyclass(name = "Principals", module = "provisa._encoders.token", frozen)]
pub struct PyPrincipals(pub Arc<Principals>);

#[pymethods]
impl PyPrincipals {
    /// At most `max` of them.
    #[new]
    fn new(max: usize) -> Self {
        Self(Arc::new(Principals::new(max)))
    }

    fn find(&self, key: &PyKey) -> Option<PyCandidate> {
        self.0.find(&key.0).map(PyCandidate)
    }

    /// `candidate`'s principal when nothing it rests on differs from `reading`. `now`: this
    /// process's clock.
    #[pyo3(signature = (candidate, reading, *, rules, model, now))]
    fn settle(
        &self,
        candidate: &PyCandidate,
        reading: &PyReading,
        rules: u64,
        model: u64,
        now: i64,
    ) -> Option<PyPrincipal> {
        self.0
            .settle(candidate.0.clone(), reading.0, Serving { rules, model }, now)
            .map(PyPrincipal)
    }

    /// Keeps what `key` was resolved to, under the stamps `reading` gave before the resolving
    /// began.
    #[pyo3(signature = (key, planes, reading, *, user_id, org_id, role_id, session, rules, model, valid_until))]
    #[allow(clippy::too_many_arguments)]
    fn keep(
        &self,
        key: &PyKey,
        planes: &PyPlanes,
        reading: &PyReading,
        user_id: &str,
        org_id: &str,
        role_id: &str,
        session: Vec<(String, String)>,
        rules: u64,
        model: u64,
        valid_until: i64,
    ) {
        let value = |(name, value): (String, String)| (name.into(), SessionValue::One(value.into()));
        let grants: Grants = reading.0.grants;
        let principal = Principal {
            user_id: user_id.into(),
            org_id: Some(org_id.into()),
            role_id: role_id.into(),
            session: session.into_iter().map(value).collect(),
            access: AccessStamp {
                grants,
                serving: Serving { rules, model },
            },
            valid_until: Some(valid_until),
        };
        self.0.keep(key.0, principal, planes.0.clone());
    }

    fn __len__(&self) -> usize {
        self.0.len()
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyRules>()?;
    m.add_class::<PyVerdict>()?;
    m.add_class::<PyKey>()?;
    m.add_class::<PyReading>()?;
    m.add_class::<PyPlanes>()?;
    m.add_class::<PyMoment>()?;
    m.add_class::<PyWatch>()?;
    m.add("BOUND_S", BOUND.as_secs())?;
    m.add_class::<PyPrincipal>()?;
    m.add_class::<PyCandidate>()?;
    m.add_class::<PyPrincipals>()?;
    m.add_function(wrap_pyfunction!(role_names, &m)?)?;
    Ok(m)
}
