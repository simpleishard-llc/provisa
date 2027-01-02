// provisa._encoders.audit: the queue as provisa/audit/writer.py uses it.
//
// A record is an `AuditRecord`, which the queue keeps and never reads. The GIL is held to hand one
// in and to hand a batch out; every wait is without it.

use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime};

use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::{Bounded, Dropped, Haste, Limits, Queue, Record, Refused};

pyo3::create_exception!(
    provisa._encoders.audit,
    AuditQueueFull,
    PyRuntimeError,
    "The audit queue stayed full for the request's whole remaining deadline."
);

/// How often a wait on Python's behalf looks for a signal, so that Ctrl-C ends it.
const SIGNALS: Duration = Duration::from_millis(100);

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

/// What a request adds to a record made before its outcome was known.
#[pyclass(name = "Event", module = "provisa._encoders.audit", frozen)]
pub struct PyEvent(crate::Event);

#[pymethods]
impl PyEvent {
    #[new]
    #[pyo3(signature = (*, user_id, status_code, duration_ms, logged_at, trace_id, row_count, bytes_sent=None, region=None, cache_age=None, cache_reads=None))]
    fn new(
        user_id: &str,
        status_code: u16,
        duration_ms: u64,
        logged_at: SystemTime,
        trace_id: Option<&str>,
        row_count: Option<u64>,
        bytes_sent: Option<u64>,
        region: Option<&str>,
        cache_age: Option<u64>,
        cache_reads: Option<&str>,
    ) -> Self {
        Self(crate::Event {
            user_id: user_id.into(),
            status: status_code,
            duration_ms,
            logged_at,
            trace_id: trace_id.map(Into::into),
            rows: row_count,
            bytes: bytes_sent,
            region: region.map(Into::into),
            cache_age,
            cache_reads: cache_reads.map(Into::into),
            replicas: Vec::new(),
            query_text: None,
        })
    }

    #[getter]
    fn status_code(&self) -> u16 {
        self.0.status
    }

    #[getter]
    fn row_count(&self) -> Option<u64> {
        self.0.rows
    }

    /// It, once `bytes_sent` of the answer were sent to the caller.
    fn answered(&self, bytes_sent: u64) -> Self {
        Self(crate::Event { bytes: Some(bytes_sent), ..self.0.clone() })
    }
}

/// The `AuditRecord` a request without Python would have made: `constant`'s fields, with those the
/// event gives. Its instance is filled directly: `dataclasses.replace` hands every field back
/// through the frozen `__init__`.
fn joined<'py>(py: Python<'py>, constant: &Py<PyAny>, event: &crate::Event) -> PyResult<Bound<'py, PyAny>> {
    let constant = constant.bind(py);
    let class = constant.get_type();
    let record = class.call_method1(intern!(py, "__new__"), (&class,))?;
    let fields = record.getattr(intern!(py, "__dict__"))?.downcast_into::<PyDict>()?;
    fields.update(
        constant
            .getattr(intern!(py, "__dict__"))?
            .downcast::<PyDict>()?
            .as_mapping(),
    )?;
    fields.set_item(intern!(py, "user_id"), &*event.user_id)?;
    fields.set_item(intern!(py, "status_code"), event.status)?;
    fields.set_item(intern!(py, "duration_ms"), event.duration_ms)?;
    fields.set_item(intern!(py, "logged_at"), event.logged_at)?;
    fields.set_item(intern!(py, "trace_id"), event.trace_id.as_deref())?;
    fields.set_item(intern!(py, "row_count"), event.rows)?;
    fields.set_item(intern!(py, "bytes_sent"), event.bytes)?;
    if let Some(region) = &event.region {
        fields.set_item(intern!(py, "region"), &**region)?;
    }
    if let Some(text) = &event.query_text {
        fields.set_item(intern!(py, "query_text"), &**text)?;
    }
    if event.cache_age.is_some() || !event.replicas.is_empty() {
        let replicas: Vec<_> = event
            .replicas
            .iter()
            .map(|read| (&*read.key, read.built_us, read.past))
            .collect();
        let age = constant.call_method1(
            intern!(py, "answered_age"),
            (event.cache_age, event.cache_reads.as_deref(), replicas),
        )?;
        fields.set_item(intern!(py, "data_age"), age)?;
    }
    Ok(record)
}

/// The queue between this process's requests and its one writer thread. `0` is what an adapter
/// with no GIL enqueues to.
#[pyclass(name = "Queue", module = "provisa._encoders.audit", frozen)]
pub struct PyQueue(pub Arc<Bounded<Py<PyAny>>>);

#[pymethods]
impl PyQueue {
    #[new]
    fn new(limits: &PyLimits) -> Self {
        Self(Arc::new(Bounded::new(limits.0)))
    }

    /// Called by the thread that drains, before it does: the queue accepts records from now on.
    /// False when it was closed first.
    fn open(&self) -> bool {
        self.0.open()
    }

    #[getter]
    fn is_open(&self) -> bool {
        self.0.is_open()
    }

    /// Whether the draining thread sleeps until records come.
    #[getter]
    fn is_waiting(&self) -> bool {
        self.0.is_waiting()
    }

    /// Accepts `record` now. False when the queue is full; RuntimeError when nothing drains it.
    /// With `event`, the record is the constant part the event completes. `wake`: `Haste`.
    #[pyo3(signature = (record, event=None, *, wake=true))]
    fn try_enqueue(&self, record: Py<PyAny>, event: Option<&PyEvent>, wake: bool) -> PyResult<bool> {
        match self.0.try_enqueue(of(record, event), haste(wake)) {
            Ok(()) => Ok(true),
            Err(refused) => match refused.1 {
                Refused::Full { .. } => Ok(false),
                Refused::NotRunning => Err(not_running()),
            },
        }
    }

    /// Accepts `record`, waiting for room up to `wait_s` (None: the limit for a caller with no
    /// deadline), then raises `AuditQueueFull`.
    #[pyo3(signature = (record, event, wait_s, *, wake=true))]
    fn enqueue(
        &self,
        py: Python<'_>,
        record: Py<PyAny>,
        event: Option<&PyEvent>,
        wait_s: Option<f64>,
        wake: bool,
    ) -> PyResult<()> {
        let waited = match wait_s {
            Some(given) => seconds("wait_s", given)?,
            None => self.0.limits().no_deadline_wait,
        };
        let until = Instant::now() + waited;
        let mut record = of(record, event);
        loop {
            let turn = until.min(Instant::now() + SIGNALS);
            match py.allow_threads(|| self.0.offer(record, haste(wake), turn)) {
                Ok(()) => return Ok(()),
                Err(refused) => match *refused {
                    (_, Refused::NotRunning) => return Err(not_running()),
                    (_, Refused::Full { capacity, .. }) if Instant::now() >= until => {
                        return Err(AuditQueueFull::new_err(Refused::Full { capacity, waited }.to_string()));
                    }
                    (back, Refused::Full { .. }) => record = back,
                },
            }
            py.check_signals()?;
        }
    }

    /// The writer's: up to `most` records in the order accepted, waiting `idle_s` for the first.
    fn drain<'py>(&self, py: Python<'py>, most: usize, idle_s: f64) -> PyResult<Vec<Bound<'py, PyAny>>> {
        let idle = seconds("idle_s", idle_s)?;
        py.allow_threads(|| self.0.drain(most, idle))
            .into_iter()
            .map(|record| match record {
                Record::Whole(whole) => Ok(whole.into_bound(py)),
                Record::Parts(constant, event) => joined(py, &constant, &event),
            })
            .collect()
    }

    /// The writer's: what an adapter's requests dropped at a full queue since the last call, each as
    /// (the plan's record, the user, whether served, how many, the first's time, the last's).
    #[allow(clippy::type_complexity)]
    fn take_dropped(&self, py: Python<'_>) -> Vec<(Py<PyAny>, String, bool, u64, SystemTime, SystemTime)> {
        let of = |d: Dropped<Py<PyAny>>| {
            (
                d.constant.clone_ref(py),
                d.user_id.to_string(),
                d.served,
                d.count,
                d.first,
                d.last,
            )
        };
        self.0.take_dropped().into_iter().map(of).collect()
    }

    /// How many records an adapter's requests dropped that `take_dropped` has not taken yet.
    #[getter]
    fn dropped(&self) -> u64 {
        self.0.dropped()
    }

    /// The writer's: `n` drained records are dealt with.
    fn settle(&self, n: u64) {
        self.0.settle(n);
    }

    /// The records accepted and not yet settled, with those an adapter's requests keep room for
    /// (`Bounded::hold`): a writer ends only once they are in.
    #[getter]
    fn pending(&self) -> u64 {
        self.0.pending()
    }

    /// Waits until every record accepted before the call is settled. False on timeout.
    fn flush(&self, py: Python<'_>, timeout_s: f64) -> PyResult<bool> {
        let until = Instant::now() + seconds("timeout_s", timeout_s)?;
        let target = self.0.progress().accepted;
        loop {
            let turn = until.min(Instant::now() + SIGNALS);
            if py.allow_threads(|| self.0.settled_to(target, turn)) {
                return Ok(true);
            }
            if Instant::now() >= until {
                return Ok(false);
            }
            py.check_signals()?;
        }
    }

    /// Accepts no more, and refuses the callers a full queue holds. What is queued is still drained.
    fn close(&self) {
        self.0.close();
    }
}

fn of(record: Py<PyAny>, event: Option<&PyEvent>) -> Record<Py<PyAny>> {
    match event {
        None => Record::Whole(record),
        Some(event) => Record::Parts(Arc::new(record), event.0.clone()),
    }
}

pub fn haste(wake: bool) -> Haste {
    if wake {
        Haste::Wake
    } else {
        Haste::None
    }
}

fn not_running() -> PyErr {
    PyRuntimeError::new_err(Refused::NotRunning.to_string())
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyLimits>()?;
    m.add_class::<PyEvent>()?;
    m.add_class::<PyQueue>()?;
    m.add("AuditQueueFull", py.get_type::<AuditQueueFull>())?;
    Ok(m)
}
