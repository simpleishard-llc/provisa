// provisa._encoders.plans: the registry of kept plans as the Python pipeline uses it.
//
// Python's plans are Python objects, kept with the objects they were made from (compared by
// identity) and the versions and settings they were made under (compared by value). The registry's
// lock is taken with the GIL held and never waits for it.

use std::sync::{Arc, Mutex};

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyFrozenSet, PyInt, PyList, PySet, PyString, PyTuple};

use crate::{Answer, Claim, Digest, Digester, Epochs, Flight, Key, ModelVersion, Registry, Room, Stage, Ticket};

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

/// One value of a key or of the versions, as parts that tell its type from every other's: a list
/// and a tuple of equal items are one value, 1 and true and "1" are three.
fn write(digester: &mut Digester, value: &Bound<'_, PyAny>) -> PyResult<()> {
    if let Ok(text) = value.downcast::<PyString>() {
        digester.part(b's', text.to_cow()?.as_bytes());
    } else if value.is_none() {
        digester.open(b'n', 0);
    } else if let Ok(flag) = value.downcast::<PyBool>() {
        digester.part(b'b', &[u8::from(flag.is_true())]);
    } else if let Ok(number) = value.downcast::<PyInt>() {
        match number.extract::<i64>() {
            Ok(small) => digester.part(b'i', &small.to_le_bytes()),
            Err(_) => digester.part(b'I', number.str()?.to_cow()?.as_bytes()),
        }
    } else if let Ok(number) = value.downcast::<PyFloat>() {
        digester.part(b'f', &number.value().to_le_bytes());
    } else if let Ok(items) = value.downcast::<PyTuple>() {
        digester.open(b'l', items.len());
        for item in items {
            write(digester, &item)?;
        }
    } else if let Ok(items) = value.downcast::<PyList>() {
        digester.open(b'l', items.len());
        for item in items {
            write(digester, &item)?;
        }
    } else if let Ok(items) = value.downcast::<PyDict>() {
        // In the order of its keys' own digests, so two equal dicts are one value.
        let mut written = Vec::with_capacity(items.len());
        for (key, held) in items {
            written.push((digest_of(&key)?, digest_of(&held)?));
        }
        written.sort_unstable();
        digester.open(b'd', written.len());
        for (key, held) in &written {
            digester.part(b'k', key);
            digester.part(b'v', held);
        }
    } else if value.is_instance_of::<PyFrozenSet>() || value.is_instance_of::<PySet>() {
        let mut written = value
            .try_iter()?
            .map(|item| digest_of(&item?))
            .collect::<PyResult<Vec<Digest>>>()?;
        written.sort_unstable();
        digester.open(b'e', written.len());
        for held in &written {
            digester.part(b'v', held);
        }
    } else {
        // Any other value by its type's name and its text: a date, a Decimal, a UUID.
        digester.part(b'o', value.get_type().fully_qualified_name()?.to_cow()?.as_bytes());
        digester.part(b't', value.str()?.to_cow()?.as_bytes());
    }
    Ok(())
}

fn digest_of(value: &Bound<'_, PyAny>) -> PyResult<Digest> {
    let mut digester = Digester::default();
    write(&mut digester, value)?;
    Ok(digester.finish())
}

/// What a plan is found by.
#[pyclass(name = "Key", module = "provisa._encoders.plans", frozen, eq, hash)]
#[derive(PartialEq, Eq, Hash)]
pub struct PyKey(Key);

#[pymethods]
impl PyKey {
    /// `stage` and `role` verbatim; `query` and the `rest` of what the plan is a function of, which
    /// a caller writes and has no bound, by their digests.
    #[new]
    #[pyo3(signature = (stage, role, query=None, *rest))]
    fn new(stage: &str, role: &str, query: Option<&Bound<'_, PyAny>>, rest: &Bound<'_, PyTuple>) -> PyResult<Self> {
        let Some(stage) = Stage::named(stage) else {
            return Err(PyValueError::new_err(format!("not a stage of a plan: {stage:?}")));
        };
        Ok(Self(Key {
            stage,
            query: query.map_or(Ok([0; 32]), digest_of)?,
            shape: digest_of(rest)?,
            role: role.into(),
            entitlement: [0; 32],
            domains: [0; 32],
        }))
    }

    /// The key of the same plan in its form for `values`.
    fn beside(&self, values: &Bound<'_, PyAny>) -> PyResult<Self> {
        let mut digester = Digester::default();
        digester.part(b'k', &self.0.shape);
        write(&mut digester, values)?;
        Ok(Self(Key {
            shape: digester.finish(),
            ..self.0.clone()
        }))
    }
}

/// What a plan was made under. Two are equal when every object is the same object and every value
/// is equal.
#[pyclass(name = "Under", module = "provisa._encoders.plans", frozen, eq)]
#[derive(PartialEq)]
pub struct PyUnder(Arc<Under>);

struct Under {
    objects: Vec<Py<PyAny>>,
    values: Digest,
}

impl PartialEq for Under {
    fn eq(&self, other: &Self) -> bool {
        self.values == other.values
            && self.objects.len() == other.objects.len()
            && self.objects.iter().zip(&other.objects).all(|(a, b)| a.is(b))
    }
}

#[pymethods]
impl PyUnder {
    #[new]
    fn new(objects: Vec<Py<PyAny>>, values: &Bound<'_, PyTuple>) -> PyResult<Self> {
        Ok(Self(Arc::new(Under {
            objects,
            values: digest_of(values)?,
        })))
    }
}

type Plan = Py<PyAny>;

/// The plans of one org runtime, or the decisions kept beside one plan.
#[pyclass(name = "Registry", module = "provisa._encoders.plans", frozen)]
pub struct PyRegistry(Arc<Registry<Under, Plan>>);

#[pymethods]
impl PyRegistry {
    #[new]
    fn new(entries: usize) -> Self {
        // A Python plan's size is not known, so these are bounded by their number.
        Self(Arc::new(Registry::new(Room {
            entries,
            bytes: usize::MAX,
        })))
    }

    /// The plan kept under `key`, made under the same as `under`; None when there is none.
    fn find(&self, py: Python<'_>, key: &PyKey, under: &PyUnder) -> Option<Plan> {
        let plan = self.0.find_under(&key.0, &under.0).ok()?;
        Some(plan.clone_ref(py))
    }

    /// For a request that found none: a `Ticket` when it compiles the plan, the `Flight` to wait
    /// for when another request does, None when the statement is known not to be kept.
    fn claim<'py>(&self, py: Python<'py>, key: &PyKey, under: &PyUnder) -> PyResult<Option<Bound<'py, PyAny>>> {
        Ok(match self.0.claim(&key.0, &under.0) {
            Claim::Compile(ticket) => {
                let ticket = PyTicket(Mutex::new(Some(ticket)));
                Some(Bound::new(py, ticket)?.into_any())
            }
            Claim::Wait(flight) => Some(Bound::new(py, PyFlight(flight))?.into_any()),
            Claim::Found(plan) => Some(Bound::new(py, PyFlight(Arc::new(Flight::landed(plan))))?.into_any()),
            Claim::Own => None,
        })
    }

    fn keep(&self, key: &PyKey, under: &PyUnder, plan: Plan) {
        self.0
            .keep_under(key.0.clone(), Arc::clone(&under.0), Arc::new(plan), 0);
    }

    fn clear(&self) {
        self.0.clear();
    }

    fn __len__(&self) -> usize {
        self.0.len()
    }
}

/// The right to compile one plan. Ended by the first call of any of its methods; dropped, it fails.
#[pyclass(name = "Ticket", module = "provisa._encoders.plans", frozen)]
pub struct PyTicket(Mutex<Option<Ticket<Under, Plan>>>);

impl PyTicket {
    /// The ticket, once. The lock is free before it is used: ending it calls Python.
    fn take(&self) -> Option<Ticket<Under, Plan>> {
        self.0.lock().unwrap_or_else(std::sync::PoisonError::into_inner).take()
    }
}

#[pymethods]
impl PyTicket {
    /// The compile gave `plan`, which the requests waiting are given. `keep`: and later ones.
    #[pyo3(signature = (plan, *, keep))]
    fn plan(&self, plan: Plan, keep: bool) {
        if let Some(ticket) = self.take() {
            ticket.plan(Arc::new(plan), 0, keep);
        }
    }

    /// The compile gave a plan of this request alone. `keep`: remember that of the statement.
    #[pyo3(signature = (*, keep))]
    fn not_kept(&self, keep: bool) {
        if let Some(ticket) = self.take() {
            ticket.not_kept(keep);
        }
    }

    /// The compile is over: it failed, unless it was answered.
    fn close(&self) {
        drop(self.take());
    }
}

/// Another request's compile.
#[pyclass(name = "Flight", module = "provisa._encoders.plans", frozen)]
pub struct PyFlight(Arc<Flight<Plan>>);

#[pymethods]
impl PyFlight {
    /// The plan it gave; None when it gave none to share, or has not ended.
    #[getter]
    fn plan(&self, py: Python<'_>) -> Option<Plan> {
        match self.0.answer() {
            Some(Answer::Plan(plan)) => Some(plan.clone_ref(py)),
            _ => None,
        }
    }

    /// Whether it has ended: with a `plan`, or with none, and then one of those waiting compiles.
    #[getter]
    fn ended(&self) -> bool {
        self.0.answer().is_some()
    }

    /// Calls `wake` once when it ends, on the thread that ends it. None when it has ended already.
    fn on_end(&self, wake: Py<PyAny>) -> Option<u64> {
        self.0.on_end(Box::new(move || {
            Python::with_gil(|py| {
                if let Err(error) = wake.call0(py) {
                    // A waiter that cannot be woken has ended; the others are woken all the same.
                    error.write_unraisable(py, Some(wake.bind(py)));
                }
            });
        }))
    }

    fn forget(&self, waiter: u64) {
        self.0.forget(waiter);
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyEpochs>()?;
    m.add_class::<PyKey>()?;
    m.add_class::<PyUnder>()?;
    m.add_class::<PyRegistry>()?;
    m.add_class::<PyTicket>()?;
    m.add_class::<PyFlight>()?;
    Ok(m)
}
