// provisa._encoders.trace: the span recorder as provisa.otel_compat and provisa.api.otel_setup use
// it.
//
// `record` takes what a request holds: the GIL is held while it is read, and the span is queued
// without a lock and without waking a thread (releasing the GIL for that would cost more than it).
// A batch is taken by a thread off the request path, which waits without the GIL.

use std::collections::{HashMap, HashSet};
use std::time::Duration;

use arrow::pyarrow::ToPyArrow;
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

use crate::export::{Compression, Exporter, Protocol, Settings, Trust};
use crate::{otlp, Batch, Event, Key, Resource, Span, Value};

fn value(v: &Bound<'_, PyAny>, key: &str) -> PyResult<Value> {
    // A bool is an int to Python: asked first.
    if v.is_instance_of::<PyBool>() {
        Ok(Value::Bool(v.extract()?))
    } else if v.is_instance_of::<PyString>() {
        Ok(Value::Str(v.extract()?))
    } else if v.is_instance_of::<PyInt>() {
        Ok(Value::Int(v.extract()?))
    } else if v.is_instance_of::<PyFloat>() {
        Ok(Value::Float(v.extract()?))
    } else if v.is_instance_of::<PyList>() || v.is_instance_of::<PyTuple>() {
        v.try_iter()?
            .map(|item| value(&item?, key))
            .collect::<PyResult<Vec<_>>>()
            .map(Value::List)
    } else {
        Err(PyTypeError::new_err(format!(
            "span attribute {key:?}: a {} is not an attribute value",
            v.get_type().name()?
        )))
    }
}

fn py_value(py: Python<'_>, v: &Value) -> PyResult<PyObject> {
    Ok(match v {
        Value::Str(s) => s.into_pyobject(py)?.into_any().unbind(),
        Value::Int(i) => i.into_pyobject(py)?.into_any().unbind(),
        Value::Float(f) => f.into_pyobject(py)?.into_any().unbind(),
        Value::Bool(b) => b.into_pyobject(py)?.to_owned().into_any().unbind(),
        // OpenTelemetry keeps a sequence as a tuple.
        Value::List(items) => PyTuple::new(py, items.iter().map(|i| py_value(py, i)).collect::<PyResult<Vec<_>>>()?)?
            .into_any()
            .unbind(),
    })
}

fn attributes<'py>(py: Python<'py>, of: &[(String, Value)]) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    for (k, v) in of {
        d.set_item(k, py_value(py, v)?)?;
    }
    Ok(d)
}

/// The events a request kept, each (name, attributes, time in ns). An attribute with a value
/// OpenTelemetry allows none of is left out and counted, as its SDK leaves it out.
fn read_events(kept: &Bound<'_, PyAny>) -> PyResult<Vec<Event>> {
    let mut events = Vec::new();
    for event in kept.try_iter()? {
        let (name, attributes, time_ns): (String, Bound<'_, PyDict>, i64) = event?.extract()?;
        let mut read = Event {
            name,
            time_ns,
            ..Event::default()
        };
        for (k, v) in attributes.iter() {
            let key: String = k.extract()?;
            match value(&v, &key) {
                Ok(v) => read.attributes.push((key, v)),
                Err(_) => read.dropped_attributes += 1,
            }
        }
        events.push(read);
    }
    Ok(events)
}

/// Queues one ended span: what the request holds of it, read here and nothing built for it.
#[pyfunction]
#[pyo3(signature = (name, scope, kind, trace_id, span_id, parent_span_id, start_ns, end_ns, attributes, status_code=0, status_message=None, events=None, shown_to=None))]
#[allow(clippy::too_many_arguments)]
fn record(
    name: String,
    scope: String,
    kind: i32,
    trace_id: u128,
    span_id: u64,
    parent_span_id: Option<u64>,
    start_ns: i64,
    end_ns: i64,
    attributes: &Bound<'_, PyDict>,
    status_code: i32,
    status_message: Option<String>,
    events: Option<PyObject>,
    shown_to: Option<String>,
) -> PyResult<()> {
    let mut read = Vec::with_capacity(attributes.len());
    for (k, v) in attributes.iter() {
        let key: String = k.extract()?;
        let v = value(&v, &key)?;
        read.push((key, v));
    }
    let span = Span {
        name,
        scope,
        kind,
        trace_id,
        span_id,
        parent_span_id,
        start_ns,
        end_ns,
        status_code,
        status_message,
        attributes: read,
        events: Vec::new(),
        shown_to,
        extra: events.map(|e| Box::new(e) as Box<dyn std::any::Any + Send + Sync>),
    };
    crate::send(span);
    Ok(())
}

fn seconds(value: f64) -> PyResult<Duration> {
    Duration::try_from_secs_f64(value).map_err(|e| PyValueError::new_err(format!("{e}")))
}

/// The queued spans, once a batch of them is queued, `wake` was called, or `timeout_s` passed.
#[pyfunction]
fn take(py: Python<'_>, timeout_s: f64) -> PyResult<PyBatch> {
    let timeout = seconds(timeout_s)?;
    let spans = py.allow_threads(|| crate::take(timeout));
    Ok(PyBatch(Batch { spans }))
}

/// Ends the current (or next) wait of `take` now.
#[pyfunction]
fn wake(py: Python<'_>) {
    py.allow_threads(crate::wake)
}

/// In a process just forked: drops the parent's queued spans, which the parent takes.
#[pyfunction]
fn forked() {
    crate::forked()
}

/// Sets how many pending spans are a batch taken at once.
#[pyfunction]
fn set_batch(spans: usize) {
    crate::set_batch(spans)
}

/// Spans taken together, off the request path.
#[pyclass(name = "Batch", module = "provisa._encoders.trace")]
pub struct PyBatch(Batch);

fn keys(changed: Vec<(Option<String>, Option<String>, String, String)>) -> HashMap<Key, String> {
    changed
        .into_iter()
        .map(|(org, name, from, to)| ((org, name, from), to))
        .collect()
}

#[pymethods]
impl PyBatch {
    fn __len__(&self) -> usize {
        self.0.spans.len()
    }

    /// Reads the events the requests kept with their spans: before anything else is asked of the
    /// batch, whose strings and requests carry them.
    fn read_events(&mut self, py: Python<'_>) -> PyResult<()> {
        for span in &mut self.0.spans {
            if let Some(kept) = span.extra.take().and_then(|e| e.downcast::<PyObject>().ok()) {
                span.events = read_events(kept.bind(py))?;
            }
        }
        Ok(())
    }

    /// Each distinct string of the batch as (org, attribute or None for the span's name, string).
    fn strings(&self) -> Vec<Key> {
        self.0.strings()
    }

    /// Replaces each (org, attribute, string) of `changed` by the fourth item.
    fn replace(&mut self, py: Python<'_>, changed: Vec<(Option<String>, Option<String>, String, String)>) {
        let changed = keys(changed);
        let batch = &mut self.0;
        py.allow_threads(|| batch.replace(&changed))
    }

    /// The trace store's rows: {days since the epoch: pyarrow.RecordBatch}, without the attributes
    /// `dropped` names and with each (org, attribute, string) of `changed` replaced.
    #[pyo3(signature = (service_name, service_namespace, resource_json, dropped, changed))]
    fn rows<'py>(
        &self,
        py: Python<'py>,
        service_name: Option<String>,
        service_namespace: Option<String>,
        resource_json: String,
        dropped: Vec<String>,
        changed: Vec<(Option<String>, Option<String>, String, String)>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let resource = Resource {
            service_name,
            service_namespace,
            attributes_json: resource_json,
        };
        let dropped: HashSet<String> = dropped.into_iter().collect();
        let changed = keys(changed);
        let batch = &self.0;
        let days = py
            .allow_threads(|| batch.rows(&resource, &dropped, &changed))
            .map_err(|e| PyRuntimeError::new_err(format!("the trace store's rows: {e}")))?;
        let out = PyDict::new(py);
        for (day, rows) in days {
            out.set_item(day, rows.to_pyarrow(py)?)?;
        }
        Ok(out)
    }

    /// The batch as OTLP requests of at most `most` spans, as `Exporter.send` gives them.
    fn otlp<'py>(&self, py: Python<'py>, resource: &PyResource, most: usize) -> Vec<Bound<'py, PyBytes>> {
        self.0
            .otlp(&resource.0, &HashSet::new(), &HashMap::new(), most)
            .iter()
            .map(|r| PyBytes::new(py, &r.bytes))
            .collect()
    }

    /// The last `limit` spans, newest first, as tuples: (name, scope, kind, trace_id, span_id,
    /// parent_span_id, start_ns, end_ns, status_code, status_message, attributes, events, the org
    /// whose recent spans show it when that is not its own).
    #[pyo3(signature = (limit=None))]
    fn spans<'py>(&self, py: Python<'py>, limit: Option<usize>) -> PyResult<Vec<Bound<'py, PyTuple>>> {
        let n = limit.unwrap_or(self.0.spans.len());
        self.0
            .spans
            .iter()
            .rev()
            .take(n)
            .map(|s| {
                let events = s
                    .events
                    .iter()
                    .map(|e| (e.name.as_str(), attributes(py, &e.attributes)?, e.time_ns).into_pyobject(py))
                    .collect::<PyResult<Vec<_>>>()?;
                PyTuple::new(
                    py,
                    [
                        s.name.clone().into_pyobject(py)?.into_any().unbind(),
                        s.scope.clone().into_pyobject(py)?.into_any().unbind(),
                        s.kind.into_pyobject(py)?.into_any().unbind(),
                        s.trace_id.into_pyobject(py)?.into_any().unbind(),
                        s.span_id.into_pyobject(py)?.into_any().unbind(),
                        s.parent_span_id.into_pyobject(py)?.into_any().unbind(),
                        s.start_ns.into_pyobject(py)?.into_any().unbind(),
                        s.end_ns.into_pyobject(py)?.into_any().unbind(),
                        s.status_code.into_pyobject(py)?.into_any().unbind(),
                        s.status_message.clone().into_pyobject(py)?.into_any().unbind(),
                        attributes(py, &s.attributes)?.into_any().unbind(),
                        PyList::new(py, events)?.into_any().unbind(),
                        s.shown_to.clone().into_pyobject(py)?.into_any().unbind(),
                    ],
                )
            })
            .collect()
    }
}

/// Sends the recorder's batches to one collector over OTLP, on a thread of its own.
#[pyclass(name = "Exporter", module = "provisa._encoders.trace", frozen)]
pub struct PyExporter {
    exporter: Exporter,
    most: usize,
}

#[pymethods]
impl PyExporter {
    /// `protocol`: "grpc" or "http/protobuf"; `compression`: "none", "gzip" or "deflate". The
    /// certificates are PEM. A ValueError says which setting this exporter does not carry.
    #[new]
    #[pyo3(signature = (endpoint, protocol, *, headers, timeout_s, compression, authorities, client, retried, most, delay_s))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        endpoint: String,
        protocol: &str,
        headers: Vec<(String, String)>,
        timeout_s: f64,
        compression: &str,
        authorities: Option<Vec<u8>>,
        client: Option<(Vec<u8>, Vec<u8>)>,
        retried: Vec<i32>,
        most: usize,
        delay_s: f64,
    ) -> PyResult<Self> {
        let settings = Settings {
            endpoint,
            protocol: match protocol {
                "grpc" => Protocol::Grpc,
                "http/protobuf" => Protocol::Http,
                other => return Err(PyValueError::new_err(format!("protocol {other:?}"))),
            },
            headers,
            timeout: seconds(timeout_s)?,
            compression: match compression {
                "none" => Compression::None,
                "gzip" => Compression::Gzip,
                "deflate" => Compression::Deflate,
                other => return Err(PyValueError::new_err(format!("compression {other:?}"))),
            },
            trust: authorities.map(|authorities| Trust { authorities, client }),
            retried,
            most,
            delay: seconds(delay_s)?,
        };
        Ok(Self {
            exporter: Exporter::new(settings).map_err(PyValueError::new_err)?,
            most,
        })
    }

    /// Gives the exporter `batch` as OTLP requests, under the resource named, without the
    /// attributes `dropped` names and with each (org, attribute, string) of `changed` replaced.
    fn send(
        &self,
        py: Python<'_>,
        batch: &PyBatch,
        resource: &PyResource,
        dropped: Vec<String>,
        changed: Vec<(Option<String>, Option<String>, String, String)>,
    ) -> PyResult<()> {
        let dropped: HashSet<String> = dropped.into_iter().collect();
        let changed = keys(changed);
        let (batch, resource) = (&batch.0, &resource.0);
        py.allow_threads(|| self.exporter.send(batch.otlp(resource, &dropped, &changed, self.most)))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    /// Waits until everything given so far is sent or has failed; whether it was in time.
    fn flush(&self, py: Python<'_>, timeout_s: f64) -> PyResult<bool> {
        let timeout = seconds(timeout_s)?;
        Ok(py.allow_threads(|| self.exporter.flush(timeout)))
    }

    /// Sends what is left, trying nothing again, and ends the thread; whether it was in time.
    fn shutdown(&self, py: Python<'_>, timeout_s: f64) -> PyResult<bool> {
        let timeout = seconds(timeout_s)?;
        Ok(py.allow_threads(|| self.exporter.shutdown(timeout)))
    }

    /// What became of each request since this was last asked: None for one sent, else why not.
    fn outcomes(&self) -> Vec<Option<String>> {
        self.exporter.outcomes().into_iter().map(Result::err).collect()
    }
}

/// The process's resource, as every OTLP request names it.
#[pyclass(name = "Resource", module = "provisa._encoders.trace", frozen)]
pub struct PyResource(otlp::Resource);

#[pymethods]
impl PyResource {
    #[new]
    fn new(attributes: &Bound<'_, PyDict>, schema_url: String) -> PyResult<Self> {
        let attributes = attributes
            .iter()
            .map(|(k, v)| {
                let key: String = k.extract()?;
                let v = value(&v, &key)?;
                Ok((key, v))
            })
            .collect::<PyResult<Vec<_>>>()?;
        Ok(Self(otlp::Resource { attributes, schema_url }))
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_function(wrap_pyfunction!(record, &m)?)?;
    m.add_function(wrap_pyfunction!(take, &m)?)?;
    m.add_function(wrap_pyfunction!(wake, &m)?)?;
    m.add_function(wrap_pyfunction!(set_batch, &m)?)?;
    m.add_function(wrap_pyfunction!(forked, &m)?)?;
    m.add_class::<PyBatch>()?;
    m.add_class::<PyExporter>()?;
    m.add_class::<PyResource>()?;
    Ok(m)
}
