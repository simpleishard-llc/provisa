// OTLP: a batch's spans as the protobuf a collector takes, opentelemetry.proto.collector.trace.v1's
// ExportTraceServiceRequest, field for field as the OpenTelemetry SDK's exporter writes them
// (tests/unit/test_otel_rust_export.py holds the two to be equal).

use std::collections::{HashMap, HashSet};

use crate::{Batch, Event, Key, Span, Value};

/// SpanFlags.CONTEXT_HAS_IS_REMOTE_MASK: the flags say whether the parent is remote; none is.
const FLAGS: u32 = 0x100;

/// The process's resource, as each request names it.
#[derive(Clone, Debug, Default)]
pub struct Resource {
    pub attributes: Vec<(String, Value)>,
    pub schema_url: String,
}

/// One request's bytes and how many spans it carries. Two requests' bytes one after the other are
/// one request with the spans of both: its resource spans are a repeated field.
pub struct Request {
    pub bytes: Vec<u8>,
    pub spans: usize,
}

fn varint(out: &mut Vec<u8>, mut v: u64) {
    while v >= 0x80 {
        out.push(v as u8 | 0x80);
        v >>= 7;
    }
    out.push(v as u8);
}

const VARINT: u32 = 0;
const FIXED64: u32 = 1;
const BYTES: u32 = 2;
const FIXED32: u32 = 5;

fn tag(out: &mut Vec<u8>, field: u32, wire: u32) {
    varint(out, u64::from(field << 3 | wire));
}

fn bytes(out: &mut Vec<u8>, field: u32, value: &[u8]) {
    tag(out, field, BYTES);
    varint(out, value.len() as u64);
    out.extend_from_slice(value);
}

/// A field that proto3 leaves out at its default.
fn text(out: &mut Vec<u8>, field: u32, value: &str) {
    if !value.is_empty() {
        bytes(out, field, value.as_bytes());
    }
}

fn number(out: &mut Vec<u8>, field: u32, value: u64) {
    if value != 0 {
        tag(out, field, VARINT);
        varint(out, value);
    }
}

fn instant(out: &mut Vec<u8>, field: u32, ns: i64) {
    if ns != 0 {
        tag(out, field, FIXED64);
        out.extend_from_slice(&(ns as u64).to_le_bytes());
    }
}

fn message(out: &mut Vec<u8>, field: u32, write: impl FnOnce(&mut Vec<u8>)) {
    let mut inner = Vec::new();
    write(&mut inner);
    bytes(out, field, &inner);
}

/// AnyValue: its kind is a oneof, written whatever the value.
fn any_value(out: &mut Vec<u8>, value: &Value) {
    match value {
        Value::Str(s) => bytes(out, 1, s.as_bytes()),
        Value::Bool(b) => {
            tag(out, 2, VARINT);
            out.push(u8::from(*b));
        }
        Value::Int(i) => {
            tag(out, 3, VARINT);
            varint(out, *i as u64);
        }
        Value::Float(f) => {
            tag(out, 4, FIXED64);
            out.extend_from_slice(&f.to_le_bytes());
        }
        Value::List(items) => message(out, 5, |out| {
            for item in items {
                message(out, 1, |out| any_value(out, item));
            }
        }),
    }
}

fn key_value(out: &mut Vec<u8>, field: u32, key: &str, value: &Value) {
    message(out, field, |out| {
        text(out, 1, key);
        message(out, 2, |out| any_value(out, value));
    });
}

fn event(out: &mut Vec<u8>, event: &Event) {
    instant(out, 1, event.time_ns);
    text(out, 2, &event.name);
    for (key, value) in &event.attributes {
        key_value(out, 3, key, value);
    }
    number(out, 4, u64::from(event.dropped_attributes));
}

fn span(out: &mut Vec<u8>, span: &Span, dropped: &HashSet<String>, changed: &HashMap<Key, String>) {
    bytes(out, 1, &span.trace_id.to_be_bytes());
    bytes(out, 2, &span.span_id.to_be_bytes());
    if let Some(parent) = span.parent_span_id {
        bytes(out, 4, &parent.to_be_bytes());
    }
    text(out, 5, &span.name);
    number(out, 6, span.kind as u64);
    instant(out, 7, span.start_ns);
    instant(out, 8, span.end_ns);
    for (key, value) in span.kept(dropped, changed) {
        key_value(out, 9, key, value.as_ref());
    }
    for e in &span.events {
        message(out, 11, |out| event(out, e));
    }
    message(out, 15, |out| {
        text(out, 2, span.status_message.as_deref().unwrap_or(""));
        number(out, 3, span.status_code as u64);
    });
    tag(out, 16, FIXED32);
    out.extend_from_slice(&FLAGS.to_le_bytes());
}

impl Batch {
    /// The batch as requests of at most `most` spans each, without the attributes `dropped` names
    /// and with each string `changed` names replaced.
    pub fn otlp(
        &self,
        resource: &Resource,
        dropped: &HashSet<String>,
        changed: &HashMap<Key, String>,
        most: usize,
    ) -> Vec<Request> {
        self.spans
            .chunks(most.max(1))
            .map(|spans| {
                let mut scopes: Vec<(&str, Vec<u8>)> = Vec::new();
                for s in spans {
                    let at = scopes.iter().position(|(name, _)| *name == s.scope).unwrap_or_else(|| {
                        let mut out = Vec::with_capacity(spans.len() * 512);
                        message(&mut out, 1, |out| text(out, 1, &s.scope));
                        scopes.push((&s.scope, out));
                        scopes.len() - 1
                    });
                    message(&mut scopes[at].1, 2, |out| span(out, s, dropped, changed));
                }
                let mut request = Vec::new();
                message(&mut request, 1, |out| {
                    message(out, 1, |out| {
                        for (key, value) in &resource.attributes {
                            key_value(out, 1, key, value);
                        }
                    });
                    for (_, scope) in &scopes {
                        bytes(out, 2, scope);
                    }
                    text(out, 3, &resource.schema_url);
                });
                Request {
                    bytes: request,
                    spans: spans.len(),
                }
            })
            .collect()
    }
}
