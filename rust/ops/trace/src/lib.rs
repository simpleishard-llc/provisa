// REQ-2442, REQ-2445: the span recorder of provisa._encoders.
//
// A request hands its span in with one call (`send`): what it already holds -- its name, ids,
// start and end, and the facts it gathered -- and nothing built for it. The span is queued without
// a lock and without waking any thread: the thread that takes batches is woken once per batch, or
// takes what is queued at its interval. Everything else is done with a batch, off the request path
// (`take`): the strings
// whose redaction is asked once per batch (`Batch::strings`, `Batch::replace`), the trace store's
// rows as one Arrow batch per day (`Batch::rows`), and the recent-spans view.
//
// The queue drops nothing: a span sent is kept until a batch takes it (REQ-2442: the traces are
// always kept).

use std::any::Any;
use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::fmt::Write as _;
use std::hash::{BuildHasherDefault, Hasher};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::time::Duration;

use arrow::array::{ArrayRef, Date32Builder, Int32Builder, Int64Builder, StringBuilder, TimestampMicrosecondBuilder};
use arrow::datatypes::{DataType, Field, Schema, TimeUnit};
use arrow::error::ArrowError;
use arrow::record_batch::RecordBatch;

pub mod export;
pub mod otlp;
#[cfg(feature = "python")]
pub mod python;
mod tls;

/// The attribute a span records its org under (provisa.otel_compat.ORG_ATTRIBUTE).
pub const ORG_ATTRIBUTE: &str = "provisa.tenant";

/// Span attribute -> trace store column (provisa.observability.ops_schema.TRACE_ATTR_COLS).
const ATTRIBUTE_COLUMNS: [(&str, usize); 5] = [
    ("provisa.table", 0),
    ("provisa.domain", 1),
    ("provisa.role", 2),
    ("provisa.query_text", 3),
    ("provisa.tenant", 4),
];

/// An attribute's value, as OpenTelemetry allows one: a scalar or a list of them.
#[derive(Clone, Debug, PartialEq)]
pub enum Value {
    Str(String),
    Int(i64),
    Float(f64),
    Bool(bool),
    List(Vec<Value>),
}

impl AsRef<Value> for Value {
    fn as_ref(&self) -> &Value {
        self
    }
}

/// Something that happened during a span.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Event {
    pub name: String,
    pub time_ns: i64,
    pub attributes: Vec<(String, Value)>,
    /// How many of its attributes had a value OpenTelemetry allows none of, and are not among them.
    pub dropped_attributes: u32,
}

/// One ended span, as the request held it.
pub struct Span {
    pub name: String,
    pub scope: String,
    /// The wire's numbering (OTLP SpanKind: INTERNAL 1, SERVER 2, ...).
    pub kind: i32,
    pub trace_id: u128,
    pub span_id: u64,
    pub parent_span_id: Option<u64>,
    pub start_ns: i64,
    pub end_ns: i64,
    /// UNSET 0, OK 1, ERROR 2.
    pub status_code: i32,
    pub status_message: Option<String>,
    pub attributes: Vec<(String, Value)>,
    pub events: Vec<Event>,
    /// The org whose recent spans show it, where that is not the one it was started for.
    pub shown_to: Option<String>,
    /// What the caller handed in with the span and reads off the request path (its events, as
    /// the request kept them).
    pub extra: Option<Box<dyn Any + Send + Sync>>,
}

impl Span {
    /// The org the span was started for, None for no org's.
    pub fn org(&self) -> Option<&str> {
        self.attributes.iter().find_map(|(k, v)| match v {
            Value::Str(s) if k == ORG_ATTRIBUTE => Some(s.as_str()),
            _ => None,
        })
    }

    /// The attributes a channel is given: without those `dropped` names, and with each string
    /// `changed` names (its org, attribute and value) replaced. Most channels filter nothing.
    fn kept(&self, dropped: &HashSet<String>, changed: &HashMap<Key, String>) -> Vec<(&str, Cow<'_, Value>)> {
        let org = if changed.is_empty() {
            None
        } else {
            self.org().map(str::to_owned)
        };
        self.attributes
            .iter()
            .filter(|(k, _)| dropped.is_empty() || !dropped.contains(k))
            .map(|(k, v)| {
                let mut v = Cow::Borrowed(v);
                if !changed.is_empty() {
                    replace_in(v.to_mut(), &org, k, changed);
                }
                (k.as_str(), v)
            })
            .collect()
    }
}

/// The spans sent and not yet taken. Sending is lock-free (the channel's list); only the one
/// thread that takes batches holds the receiver.
struct Queue {
    sent: Sender<Span>,
    taken: Mutex<Receiver<Span>>,
}

/// How many spans are queued, and whether a wait of `take` is to end now.
struct Waiting {
    woken: bool,
}

static QUEUE: OnceLock<Queue> = OnceLock::new();
static QUEUED: AtomicUsize = AtomicUsize::new(0);
static WAITING: Mutex<Waiting> = Mutex::new(Waiting { woken: false });
static READY: Condvar = Condvar::new();
/// How many queued spans make a batch taken at once, without waiting out the interval.
static BATCH: AtomicUsize = AtomicUsize::new(512);

fn queue() -> &'static Queue {
    QUEUE.get_or_init(|| {
        let (sent, taken) = channel();
        Queue {
            sent,
            taken: Mutex::new(taken),
        }
    })
}

/// Sets how many queued spans are a batch taken at once.
pub fn set_batch(spans: usize) {
    BATCH.store(spans.max(1), Ordering::Relaxed);
}

/// Queues `span`. Nothing waits on it: the thread that takes batches is woken once a batch is
/// queued, not by each span.
pub fn send(span: Span) {
    // Counted before it is queued, so a take never counts off more than were counted on.
    let queued = QUEUED.fetch_add(1, Ordering::AcqRel) + 1;
    queue()
        .sent
        .send(span)
        .expect("the receiver lives as long as the process");
    if queued == BATCH.load(Ordering::Relaxed) {
        let _guard = WAITING.lock().expect("no wait panics");
        READY.notify_all();
    }
}

/// The queued spans, once a batch of them is queued, `wake` was called, or `timeout` has passed.
pub fn take(timeout: Duration) -> Vec<Span> {
    let at = BATCH.load(Ordering::Relaxed);
    let mut waiting = WAITING.lock().expect("no wait panics");
    if !waiting.woken && QUEUED.load(Ordering::Acquire) < at {
        waiting = READY
            .wait_timeout_while(waiting, timeout, |w| !w.woken && QUEUED.load(Ordering::Acquire) < at)
            .expect("no wait panics")
            .0;
    }
    waiting.woken = false;
    drop(waiting);
    let spans: Vec<Span> = queue().taken.lock().expect("no take panics").try_iter().collect();
    QUEUED.fetch_sub(spans.len(), Ordering::AcqRel);
    spans
}

/// In a process just forked: the spans queued are the parent's, which takes them; this one
/// drops its copy of them.
pub fn forked() {
    let dropped = queue().taken.lock().expect("no take panics").try_iter().count();
    QUEUED.fetch_sub(dropped, Ordering::AcqRel);
}

/// Ends the wait of `take` now, or of the next one if none is waiting.
pub fn wake() {
    let mut waiting = WAITING.lock().expect("no wait panics");
    waiting.woken = true;
    READY.notify_all();
}

/// A string a batch holds: the org of its span, the attribute it stands under (None: it is the
/// span's name), and the string.
pub type Key = (Option<String>, Option<String>, String);

/// FNV-1a: the batch's strings are hashed once each to be asked once, by no one's choosing, so
/// the default hasher's resistance to chosen keys buys nothing there and costs most of the pass.
struct Fnv(u64);

impl Default for Fnv {
    fn default() -> Self {
        Self(0xcbf2_9ce4_8422_2325)
    }
}

/// The strings of a batch already met: (org, attribute, string).
type Seen<'a> = HashSet<(Option<&'a str>, Option<&'a str>, &'a str), BuildHasherDefault<Fnv>>;

impl Hasher for Fnv {
    fn finish(&self) -> u64 {
        self.0
    }

    fn write(&mut self, bytes: &[u8]) {
        let mut h = self.0;
        for b in bytes {
            h = (h ^ u64::from(*b)).wrapping_mul(0x0100_0000_01b3);
        }
        self.0 = h;
    }
}

/// What every row of the trace store says of the process: its resource.
#[derive(Clone, Debug, Default)]
pub struct Resource {
    pub service_name: Option<String>,
    pub service_namespace: Option<String>,
    /// The resource's attributes, as the row's JSON.
    pub attributes_json: String,
}

/// Spans taken together, off the request path.
pub struct Batch {
    pub spans: Vec<Span>,
}

fn strings_of<'a>(value: &'a Value, out: &mut Vec<&'a str>) {
    match value {
        Value::Str(s) => out.push(s),
        Value::List(items) => items.iter().for_each(|v| strings_of(v, out)),
        _ => {}
    }
}

/// `text` replaced by what `changed` maps it to, under `org` and the attribute `name`.
fn replace_text(text: &mut String, org: &Option<String>, name: Option<&str>, changed: &HashMap<Key, String>) {
    let key = (org.clone(), name.map(str::to_owned), std::mem::take(text));
    *text = changed.get(&key).cloned().unwrap_or(key.2);
}

fn replace_in(value: &mut Value, org: &Option<String>, name: &str, changed: &HashMap<Key, String>) {
    match value {
        Value::Str(s) => replace_text(s, org, Some(name), changed),
        Value::List(items) => items.iter_mut().for_each(|v| replace_in(v, org, name, changed)),
        _ => {}
    }
}

impl Batch {
    /// Every distinct string of the batch -- each span's name and every string among its
    /// attributes -- with its org and the attribute it stands under, in the order first met.
    pub fn strings(&self) -> Vec<Key> {
        let mut seen = Seen::default();
        let mut out = Vec::new();
        for span in &self.spans {
            let org = span.org();
            // The span's name, its status message and its events' names stand under no attribute.
            let events = span.events.iter();
            for s in std::iter::once(&span.name)
                .chain(span.status_message.as_ref())
                .chain(events.clone().map(|e| &e.name))
            {
                if seen.insert((org, None, s)) {
                    out.push((org.map(str::to_owned), None, s.clone()));
                }
            }
            for (name, value) in span.attributes.iter().chain(events.flat_map(|e| &e.attributes)) {
                let mut found = Vec::new();
                strings_of(value, &mut found);
                for s in found {
                    if seen.insert((org, Some(name), s)) {
                        out.push((org.map(str::to_owned), Some(name.clone()), s.to_owned()));
                    }
                }
            }
        }
        out
    }

    /// Each string `changed` names replaced by what it maps to. The org is read before any
    /// attribute changes, so every string of a span is looked up under the org it was asked for.
    pub fn replace(&mut self, changed: &HashMap<Key, String>) {
        if changed.is_empty() {
            return;
        }
        for span in &mut self.spans {
            let org = span.org().map(str::to_owned);
            replace_text(&mut span.name, &org, None, changed);
            if let Some(message) = &mut span.status_message {
                replace_text(message, &org, None, changed);
            }
            for (name, value) in &mut span.attributes {
                replace_in(value, &org, name, changed);
            }
            for event in &mut span.events {
                replace_text(&mut event.name, &org, None, changed);
                for (name, value) in &mut event.attributes {
                    replace_in(value, &org, name, changed);
                }
            }
        }
    }

    /// The trace store's rows of the batch, one Arrow batch per day they fall on (days since the
    /// epoch), in the trace store's schema: without the attributes `dropped` names, and with each
    /// string `changed` names (its org, attribute and value) replaced.
    pub fn rows(
        &self,
        resource: &Resource,
        dropped: &HashSet<String>,
        changed: &HashMap<Key, String>,
    ) -> Result<Vec<(i32, RecordBatch)>, ArrowError> {
        let mut days: Vec<(i32, Vec<usize>)> = Vec::new();
        for (at, span) in self.spans.iter().enumerate() {
            // A span of the batch is a record of its own: a request span, or a root.
            let day = if span.start_ns != 0 {
                day_of(micros(span.start_ns))
            } else {
                i32::MIN
            };
            match days.iter_mut().find(|(d, _)| *d == day) {
                Some((_, rows)) => rows.push(at),
                None => days.push((day, vec![at])),
            }
        }
        days.into_iter()
            .map(|(day, rows)| Ok((day, self.day_rows(&rows, resource, dropped, changed)?)))
            .collect()
    }

    fn day_rows(
        &self,
        rows: &[usize],
        resource: &Resource,
        dropped: &HashSet<String>,
        changed: &HashMap<Key, String>,
    ) -> Result<RecordBatch, ArrowError> {
        let n = rows.len();
        let text = || StringBuilder::with_capacity(n, n * 16);
        let (mut trace_id, mut span_id, mut parent, mut name) = (text(), text(), text(), text());
        let mut kind = Int32Builder::with_capacity(n);
        let (mut service, mut namespace) = (text(), text());
        let mut start = TimestampMicrosecondBuilder::with_capacity(n);
        let mut end = TimestampMicrosecondBuilder::with_capacity(n);
        let mut duration = Int64Builder::with_capacity(n);
        let mut status = Int32Builder::with_capacity(n);
        let (mut message, mut scope, mut attributes, mut resource_attributes) = (text(), text(), text(), text());
        let mut extracted: [StringBuilder; 5] = [text(), text(), text(), text(), text()];
        let mut date = Date32Builder::with_capacity(n);
        for &at in rows {
            let span = &self.spans[at];
            let kept = span.kept(dropped, changed);
            trace_id.append_value(format!("{:032x}", span.trace_id));
            span_id.append_value(format!("{:016x}", span.span_id));
            parent.append_option(span.parent_span_id.map(|p| format!("{p:016x}")));
            name.append_value(&span.name);
            kind.append_value(span.kind);
            service.append_option(resource.service_name.as_deref());
            namespace.append_option(resource.service_namespace.as_deref());
            let started = (span.start_ns != 0).then(|| micros(span.start_ns));
            start.append_option(started);
            end.append_option((span.end_ns != 0).then(|| micros(span.end_ns)));
            duration.append_option((span.start_ns != 0 && span.end_ns != 0).then(|| span.end_ns - span.start_ns));
            status.append_value(span.status_code);
            message.append_option(span.status_message.as_deref().filter(|m| !m.is_empty()));
            scope.append_value(&span.scope);
            attributes.append_value(json_object(&kept));
            resource_attributes.append_value(&resource.attributes_json);
            for (key, column) in ATTRIBUTE_COLUMNS {
                let value = kept.iter().find(|(k, _)| *k == key).map(|(_, v)| match v.as_ref() {
                    Value::Str(s) => s.clone(),
                    other => {
                        let mut out = String::new();
                        json_value(other, &mut out);
                        out
                    }
                });
                extracted[column].append_option(value);
            }
            date.append_option(started.map(day_of));
        }
        let [mut table, mut domain, mut role, mut query, mut tenant] = extracted;
        let columns: Vec<ArrayRef> = vec![
            Arc::new(trace_id.finish()),
            Arc::new(span_id.finish()),
            Arc::new(parent.finish()),
            Arc::new(name.finish()),
            Arc::new(kind.finish()),
            Arc::new(service.finish()),
            Arc::new(namespace.finish()),
            Arc::new(start.finish()),
            Arc::new(end.finish()),
            Arc::new(duration.finish()),
            Arc::new(status.finish()),
            Arc::new(message.finish()),
            Arc::new(scope.finish()),
            Arc::new(attributes.finish()),
            Arc::new(resource_attributes.finish()),
            Arc::new(table.finish()),
            Arc::new(domain.finish()),
            Arc::new(role.finish()),
            Arc::new(query.finish()),
            Arc::new(tenant.finish()),
            Arc::new(date.finish()),
        ];
        RecordBatch::try_new(Arc::new(schema()), columns)
    }
}

/// The trace store's schema (provisa.observability.native_traces.TRACES_SCHEMA).
pub fn schema() -> Schema {
    let text = |name: &str| Field::new(name, DataType::Utf8, true);
    let int = |name: &str| Field::new(name, DataType::Int32, true);
    let instant = |name: &str| Field::new(name, DataType::Timestamp(TimeUnit::Microsecond, None), true);
    Schema::new(vec![
        text("trace_id"),
        text("span_id"),
        text("parent_span_id"),
        text("span_name"),
        int("span_kind"),
        text("service_name"),
        text("service_namespace"),
        instant("timestamp"),
        instant("end_timestamp"),
        Field::new("duration", DataType::Int64, true),
        int("status_code"),
        text("status_message"),
        text("scope_name"),
        text("span_attributes"),
        text("resource_attributes"),
        text("table_name"),
        text("domain_id"),
        text("role_id"),
        text("query_text"),
        text("tenant_id"),
        Field::new("_date", DataType::Date32, true),
    ])
}

/// Microseconds since the epoch: the resolution every store of the lane keeps.
fn micros(ns: i64) -> i64 {
    ns.div_euclid(1_000)
}

fn day_of(micros: i64) -> i32 {
    micros.div_euclid(86_400_000_000) as i32
}

/// `attributes` as Python's json.dumps writes a dict: the same separators, and every character
/// past ASCII escaped.
pub fn json_object<V: AsRef<Value>>(attributes: &[(&str, V)]) -> String {
    let mut out = String::with_capacity(attributes.len() * 32);
    out.push('{');
    for (i, (key, value)) in attributes.iter().enumerate() {
        if i > 0 {
            out.push_str(", ");
        }
        json_string(key, &mut out);
        out.push_str(": ");
        json_value(value.as_ref(), &mut out);
    }
    out.push('}');
    out
}

fn json_value(value: &Value, out: &mut String) {
    match value {
        Value::Str(s) => json_string(s, out),
        Value::Int(i) => {
            let _ = write!(out, "{i}");
        }
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Float(f) => json_float(*f, out),
        Value::List(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                json_value(item, out);
            }
            out.push(']');
        }
    }
}

/// A float as Python's repr writes it: the shortest form that reads back the same, with ".0" on a
/// whole number and an exponent below 1e-4 and from 1e16.
fn json_float(f: f64, out: &mut String) {
    if f.is_nan() {
        out.push_str("NaN");
    } else if f.is_infinite() {
        out.push_str(if f > 0.0 { "Infinity" } else { "-Infinity" });
    } else if f == 0.0 || (1e-4..1e16).contains(&f.abs()) {
        let s = format!("{f}");
        out.push_str(&s);
        if !s.contains('.') {
            out.push_str(".0");
        }
    } else {
        // Rust writes 1e16 and 1e-5; Python writes 1e+16 and 1e-05.
        let s = format!("{f:e}");
        let (mantissa, exponent) = s.split_once('e').expect("{:e} writes an exponent");
        let (sign, digits) = match exponent.strip_prefix('-') {
            Some(d) => ('-', d),
            None => ('+', exponent),
        };
        let _ = write!(out, "{mantissa}e{sign}{digits:0>2}");
    }
}

fn json_string(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 || (c as u32) > 0x7e => {
                let mut units = [0u16; 2];
                for unit in c.encode_utf16(&mut units) {
                    let _ = write!(out, "\\u{unit:04x}");
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

#[cfg(test)]
mod tests {
    use super::*;
    use arrow::array::{Array, Date32Array, StringArray};

    fn span(name: &str, org: Option<&str>, attrs: Vec<(&str, Value)>) -> Span {
        let mut attributes: Vec<(String, Value)> = attrs.into_iter().map(|(k, v)| (k.to_owned(), v)).collect();
        if let Some(org) = org {
            attributes.push((ORG_ATTRIBUTE.to_owned(), Value::Str(org.to_owned())));
        }
        Span {
            name: name.to_owned(),
            scope: "provisa.pgwire.server".to_owned(),
            kind: 2,
            trace_id: 0xf900_7501_1713_dd7a_e3f9_1579_4390_8038,
            span_id: 0x9f6f_7562_a1b0_a602,
            parent_span_id: None,
            start_ns: 1_766_425_116_094_048_123,
            end_ns: 1_766_425_116_099_938_467,
            status_code: 0,
            status_message: None,
            attributes,
            events: Vec::new(),
            shown_to: None,
            extra: None,
        }
    }

    #[test]
    fn json_is_written_as_python_writes_it() {
        let attrs = vec![
            ("provisa.transport", Value::Str("pgwire".into())),
            ("stage.govern.ms", Value::Float(0.166)),
            ("whole", Value::Float(2.0)),
            ("small", Value::Float(1e-5)),
            ("big", Value::Float(1e16)),
            ("provisa.statements", Value::Int(1)),
            ("ok", Value::Bool(true)),
            ("provisa.sources", Value::List(vec![Value::Str("tpch-sales".into())])),
            ("text", Value::Str("é \"q\" \u{1f600}\n".into())),
        ];
        assert_eq!(
            json_object(&attrs),
            r#"{"provisa.transport": "pgwire", "stage.govern.ms": 0.166, "whole": 2.0, "small": 1e-05, "big": 1e+16, "provisa.statements": 1, "ok": true, "provisa.sources": ["tpch-sales"], "text": "\u00e9 \"q\" \ud83d\ude00\n"}"#
        );
    }

    #[test]
    fn strings_are_asked_once_per_org_and_attribute() {
        let batch = Batch {
            spans: vec![
                span(
                    "pgwire.query",
                    Some("a"),
                    vec![("db.source_id", Value::Str("s".into()))],
                ),
                span(
                    "pgwire.query",
                    Some("a"),
                    vec![("db.source_id", Value::Str("s".into()))],
                ),
                span(
                    "pgwire.query",
                    Some("b"),
                    vec![("provisa.sources", Value::List(vec![Value::Str("s".into())]))],
                ),
            ],
        };
        let strings = batch.strings();
        assert_eq!(
            strings,
            vec![
                (Some("a".into()), None, "pgwire.query".into()),
                (Some("a".into()), Some("db.source_id".into()), "s".into()),
                (Some("a".into()), Some(ORG_ATTRIBUTE.into()), "a".into()),
                (Some("b".into()), None, "pgwire.query".into()),
                (Some("b".into()), Some("provisa.sources".into()), "s".into()),
                (Some("b".into()), Some(ORG_ATTRIBUTE.into()), "b".into()),
            ]
        );
    }

    #[test]
    fn a_replaced_string_is_replaced_where_it_stands() {
        let mut failed = span(
            "secret-name",
            Some("a"),
            vec![(
                "x",
                Value::List(vec![Value::Str("secret".into()), Value::Str("kept".into())]),
            )],
        );
        failed.status_code = 2;
        failed.status_message = Some("secret-name".into());
        let mut batch = Batch { spans: vec![failed] };
        assert!(batch
            .strings()
            .contains(&(Some("a".into()), None, "secret-name".into())));
        let changed: HashMap<Key, String> = [
            ((Some("a".into()), None, "secret-name".into()), "[REDACTED]".into()),
            (
                (Some("a".into()), Some("x".into()), "secret".into()),
                "[REDACTED]".into(),
            ),
        ]
        .into();
        batch.replace(&changed);
        assert_eq!(batch.spans[0].name, "[REDACTED]");
        assert_eq!(batch.spans[0].status_message.as_deref(), Some("[REDACTED]"));
        assert_eq!(
            batch.spans[0].attributes[0].1,
            Value::List(vec![Value::Str("[REDACTED]".into()), Value::Str("kept".into())])
        );
    }

    #[test]
    fn rows_are_the_trace_stores() {
        let batch = Batch {
            spans: vec![span(
                "pgwire.query",
                Some("acme"),
                vec![
                    ("provisa.transport", Value::Str("pgwire".into())),
                    ("db.statement", Value::Str("select 1".into())),
                    ("gone", Value::Int(1)),
                ],
            )],
        };
        let resource = Resource {
            service_name: Some("provisa".into()),
            service_namespace: None,
            attributes_json: r#"{"service.name": "provisa"}"#.into(),
        };
        let dropped: HashSet<String> = ["gone".to_owned()].into();
        let changed: HashMap<Key, String> = [(
            (Some("acme".into()), Some("db.statement".into()), "select 1".into()),
            "select ?".into(),
        )]
        .into();
        let days = batch.rows(&resource, &dropped, &changed).unwrap();
        assert_eq!(days.len(), 1);
        let (day, rows) = &days[0];
        assert_eq!(rows.schema().as_ref(), &schema());
        let text = |name: &str| {
            rows.column_by_name(name)
                .unwrap()
                .as_any()
                .downcast_ref::<StringArray>()
                .unwrap()
                .clone()
        };
        assert_eq!(text("trace_id").value(0), "f90075011713dd7ae3f9157943908038");
        assert_eq!(text("span_id").value(0), "9f6f7562a1b0a602");
        assert!(text("parent_span_id").is_null(0));
        assert_eq!(
            text("span_attributes").value(0),
            r#"{"provisa.transport": "pgwire", "db.statement": "select ?", "provisa.tenant": "acme"}"#
        );
        assert_eq!(text("tenant_id").value(0), "acme");
        assert!(text("table_name").is_null(0));
        let date = rows
            .column_by_name("_date")
            .unwrap()
            .as_any()
            .downcast_ref::<Date32Array>()
            .unwrap();
        assert_eq!(date.value(0), *day);
        assert_eq!(*day, 20_444); // 2025-12-22
    }

    #[test]
    fn a_sent_span_is_taken_in_a_batch_and_none_is_dropped() {
        for n in 0..3000u64 {
            let mut s = span("pgwire.query", None, vec![]);
            s.span_id = n;
            send(s);
        }
        let mut taken = Vec::new();
        while taken.len() < 3000 {
            wake();
            taken.extend(take(Duration::from_secs(1)));
        }
        assert_eq!(
            taken.iter().map(|s| s.span_id).collect::<Vec<_>>(),
            (0..3000).collect::<Vec<_>>()
        );
    }
}
