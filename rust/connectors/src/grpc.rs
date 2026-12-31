// REQ-2491: a remote gRPC service's tables, read as provisa/grpc_remote/executor.py reads them: the
// request built from a read's inputs, a unary method's answer one row, a server stream's messages
// one row each, every message read as protobuf's MessageToDict reads it (preserving_proto_field_name)
// and its rows sent as they come. The proto is data (provisa/grpc_remote/code_source.py's plan of
// the compiled descriptor set); gRPC is spoken over HTTP/2 on hyper.

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::io::Read as _;
use std::pin::Pin;
use std::sync::{Arc, OnceLock};
use std::task::{Context, Poll};

use arrow::datatypes::Schema;
use arrow::record_batch::RecordBatch;
use base64::prelude::{Engine, BASE64_STANDARD};
use chrono::{Duration as Days, NaiveDate};
use http_body_util::{BodyExt, Full};
use hyper::body::{Body as _, Bytes, Incoming};
use hyper::client::conn::http2;
use hyper::header::{HeaderMap, HeaderValue};
use tokio::io::{AsyncRead, AsyncWrite, ReadBuf};
use tokio::net::TcpStream;
use tokio::sync::mpsc;
use tokio_rustls::rustls::pki_types::pem::PemObject;
use tokio_rustls::rustls::pki_types::{CertificateDer, ServerName};
use tokio_rustls::rustls::{crypto::aws_lc_rs, ClientConfig, RootCertStore};
use tokio_rustls::TlsConnector;

use crate::http::CERTIFICATES_ENV;
use crate::key::{key, Key};
use crate::python::{self, Raised};
use crate::rows::{Column, Rows, Type, BATCH};
use crate::secret::Asked;
use crate::value::{self, Map, Value};

/// How many batches wait to be sent before the stream waits to read more.
const WAITING: usize = 4;
/// grpcio's default limit on a message it receives.
const MOST_RECEIVED: usize = 4 * 1024 * 1024;

// -- the proto --------------------------------------------------------------------------------------

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Ty {
    Double,
    Float,
    Int64,
    Uint64,
    Int32,
    Fixed64,
    Fixed32,
    Bool,
    String,
    Message,
    Bytes,
    Uint32,
    Enum,
    Sfixed32,
    Sfixed64,
    Sint32,
    Sint64,
}

impl Ty {
    /// FieldDescriptor.type's number; a group (10) is not served.
    fn of(number: i64) -> Result<Self, String> {
        Ok(match number {
            1 => Self::Double,
            2 => Self::Float,
            3 => Self::Int64,
            4 => Self::Uint64,
            5 => Self::Int32,
            6 => Self::Fixed64,
            7 => Self::Fixed32,
            8 => Self::Bool,
            9 => Self::String,
            11 => Self::Message,
            12 => Self::Bytes,
            13 => Self::Uint32,
            14 => Self::Enum,
            15 => Self::Sfixed32,
            16 => Self::Sfixed64,
            17 => Self::Sint32,
            18 => Self::Sint64,
            other => return Err(format!("a field of type {other} is not one served")),
        })
    }

    /// The wire type a value of this type is written with, unpacked.
    fn wire(self) -> u8 {
        match self {
            Self::Double | Self::Fixed64 | Self::Sfixed64 => 1,
            Self::Float | Self::Fixed32 | Self::Sfixed32 => 5,
            Self::String | Self::Bytes | Self::Message => 2,
            _ => 0,
        }
    }

    fn packable(self) -> bool {
        !matches!(self, Self::String | Self::Bytes | Self::Message)
    }
}

#[derive(Debug)]
struct Field {
    name: String,
    number: u32,
    ty: Ty,
    repeated: bool,
    packed: bool,
    presence: bool,
    oneof: Option<String>,
    message: Option<String>,
    enumeration: Option<String>,
    map: bool,
}

#[derive(Debug)]
struct Message {
    /// By number.
    fields: Vec<Field>,
    wrapper: bool,
}

impl Message {
    fn by_number(&self, number: u32) -> Option<usize> {
        self.fields.binary_search_by_key(&number, |f| f.number).ok()
    }

    fn by_name(&self, name: &[u8]) -> Option<&Field> {
        self.fields.iter().find(|f| f.name.as_bytes() == name)
    }
}

#[derive(Debug)]
struct Enum {
    values: Vec<(i32, String)>,
    closed: bool,
}

#[derive(Debug)]
struct Proto {
    messages: HashMap<String, Message>,
    enums: HashMap<String, Enum>,
}

type Parsed<T> = Result<T, String>;

fn text(value: &Value<'static>, name: &str) -> Parsed<String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or_else(|| format!("a gRPC source's operations give {name} as text"))
}

fn optional_text(value: &Value<'static>, name: &str) -> Parsed<Option<String>> {
    match value.get(name) {
        Some(Value::Null) => Ok(None),
        Some(Value::Str(t)) => Ok(Some(String::from_utf8_lossy(t).into_owned())),
        _ => Err(format!("a gRPC source's operations give {name} as text or null")),
    }
}

fn flag(value: &Value<'static>, name: &str) -> Parsed<bool> {
    match value.get(name) {
        Some(Value::Bool(b)) => Ok(*b),
        _ => Err(format!("a gRPC source's operations give {name} as true or false")),
    }
}

fn whole(value: &Value<'static>, name: &str) -> Parsed<i64> {
    match value.get(name) {
        Some(Value::Int(i)) => Ok(*i),
        _ => Err(format!("a gRPC source's operations give {name} as a whole number")),
    }
}

fn entries<'v>(value: &'v Value<'static>, name: &str) -> Parsed<&'v Map<'static>> {
    match value.get(name) {
        Some(Value::Map(map)) => Ok(map),
        _ => Err(format!("a gRPC source's operations give {name} as an object")),
    }
}

fn items<'v>(value: &'v Value<'static>, name: &str) -> Parsed<&'v [Value<'static>]> {
    match value.get(name) {
        Some(Value::List(list)) => Ok(list),
        _ => Err(format!("a gRPC source's operations give {name} as a list")),
    }
}

fn named(text: &[u8]) -> String {
    String::from_utf8_lossy(text).into_owned()
}

impl Proto {
    fn read(value: &Value<'static>) -> Parsed<Self> {
        let mut messages = HashMap::new();
        for (name, message) in entries(value, "messages")? {
            let mut fields = Vec::new();
            for field in items(message, "fields")? {
                fields.push(Field {
                    name: text(field, "name")?,
                    number: u32::try_from(whole(field, "number")?).map_err(|e| e.to_string())?,
                    ty: Ty::of(whole(field, "type")?)?,
                    repeated: flag(field, "repeated")?,
                    packed: flag(field, "packed")?,
                    presence: flag(field, "presence")?,
                    oneof: optional_text(field, "oneof")?,
                    message: optional_text(field, "message")?,
                    enumeration: optional_text(field, "enum")?,
                    map: flag(field, "map")?,
                });
            }
            fields.sort_by_key(|f| f.number);
            messages.insert(
                named(name),
                Message {
                    fields,
                    wrapper: flag(message, "wrapper")?,
                },
            );
        }
        let mut enums = HashMap::new();
        for (name, enumeration) in entries(value, "enums")? {
            let mut values = Vec::new();
            for pair in items(enumeration, "values")? {
                match pair {
                    Value::List(pair) => match pair.as_slice() {
                        [Value::Int(number), Value::Str(name)] => values.push((
                            i32::try_from(*number).map_err(|e| e.to_string())?,
                            named(name),
                        )),
                        _ => return Err("an enum's value is its number and its name".into()),
                    },
                    _ => return Err("an enum's value is its number and its name".into()),
                }
            }
            enums.insert(
                named(name),
                Enum {
                    values,
                    closed: flag(enumeration, "closed")?,
                },
            );
        }
        Ok(Self { messages, enums })
    }

    fn message(&self, name: &str) -> Result<&Message, Raised> {
        self.messages
            .get(name)
            .ok_or_else(|| Raised::new("KeyError", format!("the proto has no message {name}")))
    }
}

// -- the wire ---------------------------------------------------------------------------------------

fn undecodable() -> Raised {
    Raised::new("DecodeError", "Error parsing message")
}

/// A field's value as the wire carries it.
#[derive(Clone, Copy, Debug)]
enum Raw<'b> {
    Varint(u64),
    Fixed32(u32),
    Fixed64(u64),
    Bytes(&'b [u8]),
}

struct Wire<'b> {
    left: &'b [u8],
}

impl<'b> Wire<'b> {
    fn varint(&mut self) -> Result<u64, Raised> {
        let mut value = 0u64;
        for shift in (0..70).step_by(7) {
            let (&byte, rest) = self.left.split_first().ok_or_else(undecodable)?;
            self.left = rest;
            if shift < 64 {
                value |= u64::from(byte & 0x7f) << shift;
            }
            if byte & 0x80 == 0 {
                return Ok(value);
            }
        }
        Err(undecodable())
    }

    fn take(&mut self, n: usize) -> Result<&'b [u8], Raised> {
        if self.left.len() < n {
            return Err(undecodable());
        }
        let (taken, rest) = self.left.split_at(n);
        self.left = rest;
        Ok(taken)
    }

    /// The next field: its number, its wire type and its value.
    fn field(&mut self) -> Result<(u32, u8, Raw<'b>), Raised> {
        let tag = self.varint()?;
        let number = u32::try_from(tag >> 3).map_err(|_| undecodable())?;
        let wire = (tag & 7) as u8;
        if number == 0 {
            return Err(undecodable());
        }
        let raw = match wire {
            0 => Raw::Varint(self.varint()?),
            1 => Raw::Fixed64(u64::from_le_bytes(self.take(8)?.try_into().expect("8 bytes"))),
            2 => {
                let n = usize::try_from(self.varint()?).map_err(|_| undecodable())?;
                Raw::Bytes(self.take(n)?)
            }
            5 => Raw::Fixed32(u32::from_le_bytes(self.take(4)?.try_into().expect("4 bytes"))),
            _ => return Err(undecodable()),
        };
        Ok((number, wire, raw))
    }
}

/// The values of a packed field.
fn unpacked(bytes: &[u8], ty: Ty) -> Result<Vec<Raw<'_>>, Raised> {
    let mut wire = Wire { left: bytes };
    let mut found = Vec::new();
    while !wire.left.is_empty() {
        found.push(match ty.wire() {
            0 => Raw::Varint(wire.varint()?),
            1 => Raw::Fixed64(u64::from_le_bytes(wire.take(8)?.try_into().expect("8 bytes"))),
            _ => Raw::Fixed32(u32::from_le_bytes(wire.take(4)?.try_into().expect("4 bytes"))),
        });
    }
    Ok(found)
}

/// What one field of a message holds once its every occurrence on the wire is read.
enum Got<'b> {
    One(Raw<'b>),
    /// A singular message: its occurrences, merged by reading them as one.
    Merged(Vec<u8>),
    Many(Vec<Raw<'b>>),
}

// -- a message as MessageToDict reads it ------------------------------------------------------------

fn named_value(name: &str, value: Value<'static>) -> (Cow<'static, [u8]>, Value<'static>) {
    (Cow::Owned(name.as_bytes().to_vec()), value)
}

/// type_checkers.ToShortestFloat: the fewest digits, from six, that read back as the same float.
fn shortest(f: f32) -> f64 {
    let original = f64::from(f);
    for precision in 6..=17 {
        let written = format!("{:.*e}", precision - 1, original);
        let read: f64 = written.parse().expect("Rust reads the float it wrote");
        if read as f32 == f {
            return read;
        }
    }
    original
}

fn unfinite(f: f64) -> Option<Value<'static>> {
    if f.is_nan() {
        Some(Value::text("NaN"))
    } else if f.is_infinite() {
        Some(Value::text(if f > 0.0 { "Infinity" } else { "-Infinity" }))
    } else {
        None
    }
}

fn zigzag(v: u64) -> i64 {
    ((v >> 1) as i64) ^ -((v & 1) as i64)
}

fn bits(raw: Raw) -> u64 {
    match raw {
        Raw::Varint(v) | Raw::Fixed64(v) => v,
        Raw::Fixed32(v) => u64::from(v),
        Raw::Bytes(_) => 0,
    }
}

/// Whether `raw` is its type's default: a field of no presence holding it is not listed.
fn is_default(raw: Raw) -> bool {
    match raw {
        Raw::Bytes(b) => b.is_empty(),
        other => bits(other) == 0,
    }
}

/// The default a field is read as where it is absent: a wrapper's value, a map entry's.
fn default_raw(ty: Ty) -> Raw<'static> {
    match ty.wire() {
        1 => Raw::Fixed64(0),
        5 => Raw::Fixed32(0),
        2 => Raw::Bytes(&[]),
        _ => Raw::Varint(0),
    }
}

fn not_serialized(text: String) -> Raised {
    Raised::new("SerializeToJsonError", text)
}

impl Proto {
    /// The value of one scalar, enum or message field's value, as _FieldToJsonObject gives it.
    fn scalar(&self, field: &Field, raw: Raw) -> Result<Value<'static>, Raised> {
        let v = bits(raw);
        Ok(match field.ty {
            Ty::Double => {
                let f = f64::from_bits(v);
                unfinite(f).unwrap_or(Value::Float(f))
            }
            Ty::Float => {
                let f = f32::from_bits(v as u32);
                unfinite(f64::from(f)).unwrap_or_else(|| Value::Float(shortest(f)))
            }
            Ty::Int64 | Ty::Sfixed64 => Value::text((v as i64).to_string()),
            Ty::Sint64 => Value::text(zigzag(v).to_string()),
            Ty::Uint64 | Ty::Fixed64 => Value::text(v.to_string()),
            Ty::Int32 => Value::Int(i64::from(v as u32 as i32)),
            Ty::Sfixed32 => Value::Int(i64::from(v as u32 as i32)),
            Ty::Sint32 => Value::Int(i64::from(zigzag(u64::from(v as u32)) as i32)),
            Ty::Uint32 | Ty::Fixed32 => Value::Int(i64::from(v as u32)),
            Ty::Bool => Value::Bool(v != 0),
            Ty::String => match raw {
                Raw::Bytes(b) => {
                    std::str::from_utf8(b).map_err(|_| undecodable())?;
                    Value::Str(Cow::Owned(b.to_vec()))
                }
                _ => return Err(undecodable()),
            },
            Ty::Bytes => match raw {
                Raw::Bytes(b) => Value::text(BASE64_STANDARD.encode(b)),
                _ => return Err(undecodable()),
            },
            Ty::Enum => {
                let number = v as u32 as i32;
                let name = field.enumeration.as_deref().unwrap_or_default();
                if name == "google.protobuf.NullValue" {
                    return Ok(Value::Null);
                }
                let enumeration = self.enums.get(name).ok_or_else(|| {
                    Raised::new("KeyError", format!("the proto has no enum {name}"))
                })?;
                match enumeration.values.iter().find(|(n, _)| *n == number) {
                    Some((_, name)) => Value::text(name.clone()),
                    None if enumeration.closed => {
                        return Err(not_serialized(
                            "Enum field contains an integer value which can not mapped to an enum value."
                                .into(),
                        ))
                    }
                    None => Value::Int(i64::from(number)),
                }
            }
            Ty::Message => match raw {
                Raw::Bytes(b) => self.decode(field.message.as_deref().unwrap_or_default(), b)?,
                _ => return Err(undecodable()),
            },
        })
    }

    /// Every field of message `name` the wire sets, by its index, as protobuf merges them.
    fn fields<'b>(
        &self,
        message: &Message,
        bytes: &'b [u8],
    ) -> Result<Vec<Option<Got<'b>>>, Raised> {
        let mut got: Vec<Option<Got<'b>>> = (0..message.fields.len()).map(|_| None).collect();
        let mut wire = Wire { left: bytes };
        while !wire.left.is_empty() {
            let (number, wire_type, raw) = wire.field()?;
            let Some(at) = message.by_number(number) else {
                continue; // an unknown field
            };
            let field = &message.fields[at];
            let packed = field.repeated && field.ty.packable() && wire_type == 2;
            if !packed && wire_type != field.ty.wire() {
                continue; // a wire type the field does not take: an unknown field
            }
            if field.repeated {
                let values = match &mut got[at] {
                    Some(Got::Many(values)) => values,
                    slot => {
                        *slot = Some(Got::Many(Vec::new()));
                        let Some(Got::Many(values)) = slot else {
                            unreachable!()
                        };
                        values
                    }
                };
                match (packed, raw) {
                    (true, Raw::Bytes(b)) => values.extend(unpacked(b, field.ty)?),
                    _ => values.push(raw),
                }
                continue;
            }
            if let Some(oneof) = &field.oneof {
                for (other, slot) in message.fields.iter().zip(got.iter_mut()) {
                    if other.number != number && other.oneof.as_ref() == Some(oneof) {
                        *slot = None;
                    }
                }
            }
            if field.ty == Ty::Message {
                let Raw::Bytes(b) = raw else {
                    unreachable!("a message's wire type is 2")
                };
                match &mut got[at] {
                    Some(Got::Merged(held)) => held.extend_from_slice(b),
                    slot => *slot = Some(Got::Merged(b.to_vec())),
                }
            } else {
                got[at] = Some(Got::One(raw));
            }
        }
        Ok(got)
    }

    /// The message `name` of `bytes` as MessageToDict gives it.
    fn decode(&self, name: &str, bytes: &[u8]) -> Result<Value<'static>, Raised> {
        let message = self.message(name)?;
        let got = self.fields(message, bytes)?;
        if message.wrapper {
            let field = &message.fields[0];
            let raw = match &got[0] {
                Some(Got::One(raw)) => *raw,
                _ => default_raw(field.ty),
            };
            return self.scalar(field, raw);
        }
        match name {
            "google.protobuf.Timestamp" => return timestamp(&got),
            "google.protobuf.Duration" => return duration(&got),
            "google.protobuf.FieldMask" => return field_mask(&got),
            "google.protobuf.Struct" => return self.structure(message, &got),
            "google.protobuf.ListValue" => return self.list_value(message, &got),
            "google.protobuf.Value" => return self.json_value(message, &got),
            "google.protobuf.Any" => return self.any(&got),
            _ => {}
        }
        Ok(Value::Map(self.regular(message, got)?))
    }

    /// _RegularMessageToJsonObject: each field the message lists, in the order of its numbers.
    fn regular(&self, message: &Message, got: Vec<Option<Got>>) -> Result<Map<'static>, Raised> {
        let mut out = Map::new();
        for (field, held) in message.fields.iter().zip(got) {
            let Some(held) = held else { continue };
            let value = match held {
                Got::Many(values) if field.map => {
                    if values.is_empty() {
                        continue;
                    }
                    Value::Map(self.map_entries(field, &values)?)
                }
                Got::Many(values) => {
                    if values.is_empty() {
                        continue;
                    }
                    let mut list = Vec::with_capacity(values.len());
                    for raw in values {
                        list.push(self.scalar(field, raw)?);
                    }
                    Value::List(list)
                }
                Got::Merged(bytes) => self.scalar(field, Raw::Bytes(&bytes))?,
                Got::One(raw) => {
                    if !field.presence && is_default(raw) {
                        continue;
                    }
                    self.scalar(field, raw)?
                }
            };
            out.push(named_value(&field.name, value));
        }
        Ok(out)
    }

    /// A map field's entries, each key as its text, the last of a repeated key kept in its place.
    fn map_entries(&self, field: &Field, entries: &[Raw]) -> Result<Map<'static>, Raised> {
        let entry = self.message(field.message.as_deref().unwrap_or_default())?;
        let (Some(k), Some(v)) = (entry.by_number(1), entry.by_number(2)) else {
            return Err(Raised::value(format!("{}: a map entry has a key and a value", field.name)));
        };
        let mut out = Map::new();
        for raw in entries {
            let Raw::Bytes(bytes) = raw else {
                return Err(undecodable());
            };
            let got = self.fields(entry, bytes)?;
            let key_field = &entry.fields[k];
            let key_raw = match &got[k] {
                Some(Got::One(raw)) => *raw,
                _ => default_raw(key_field.ty),
            };
            let key_text = match (key_field.ty, key_raw) {
                (Ty::Bool, raw) => Value::text(if bits(raw) != 0 { "true" } else { "false" }),
                (Ty::String, Raw::Bytes(b)) => {
                    std::str::from_utf8(b).map_err(|_| undecodable())?;
                    Value::Str(Cow::Owned(b.to_vec()))
                }
                (_, raw) => match self.scalar(key_field, raw)? {
                    Value::Int(i) => Value::text(i.to_string()),
                    other => other,
                },
            };
            let value_field = &entry.fields[v];
            let value = match &got[v] {
                Some(Got::One(raw)) => self.scalar(value_field, *raw)?,
                Some(Got::Merged(bytes)) => self.scalar(value_field, Raw::Bytes(bytes))?,
                _ => self.scalar(value_field, default_raw(value_field.ty))?,
            };
            let Value::Str(key_text) = key_text else {
                unreachable!("a map key is text")
            };
            value::set(&mut out, key_text, value);
        }
        Ok(out)
    }

    fn structure(&self, message: &Message, got: &[Option<Got>]) -> Result<Value<'static>, Raised> {
        let field = &message.fields[0];
        match &got[0] {
            Some(Got::Many(values)) => Ok(Value::Map(self.map_entries(field, values)?)),
            _ => Ok(Value::Map(Map::new())),
        }
    }

    fn list_value(&self, message: &Message, got: &[Option<Got>]) -> Result<Value<'static>, Raised> {
        let field = &message.fields[0];
        let mut list = Vec::new();
        if let Some(Got::Many(values)) = &got[0] {
            for raw in values {
                list.push(self.scalar(field, *raw)?);
            }
        }
        Ok(Value::List(list))
    }

    /// _ValueMessageToJsonObject: the kind it holds, null where none.
    fn json_value(&self, message: &Message, got: &[Option<Got>]) -> Result<Value<'static>, Raised> {
        for (field, held) in message.fields.iter().zip(got) {
            let value = match held {
                None => continue,
                Some(Got::One(raw)) => self.scalar(field, *raw)?,
                Some(Got::Merged(bytes)) => self.scalar(field, Raw::Bytes(bytes))?,
                Some(Got::Many(_)) => continue,
            };
            if field.name == "number_value" {
                if let Value::Str(_) = value {
                    return Err(not_serialized(
                        "Fail to serialize Infinity or NaN for Value.number_value".into(),
                    ));
                }
            }
            return Ok(value);
        }
        Ok(Value::Null)
    }

    fn any(&self, got: &[Option<Got>]) -> Result<Value<'static>, Raised> {
        let url = match &got[0] {
            Some(Got::One(Raw::Bytes(b))) => named(b),
            _ => String::new(),
        };
        let packed: &[u8] = match &got[1] {
            Some(Got::One(Raw::Bytes(b))) => b,
            _ => &[],
        };
        if url.is_empty() && packed.is_empty() {
            return Ok(Value::Map(Map::new()));
        }
        let type_name = url.rsplit('/').next().unwrap_or_default();
        // The Python client's MessageToDict finds a packed type in the process's default pool,
        // which holds the well-known types and never the source's own (executor.load_stubs
        // builds those in a pool of their own): a packed message of the source's is refused.
        let known = type_name.starts_with("google.protobuf.");
        let Some(message) = self.messages.get(type_name).filter(|_| known) else {
            return Err(Raised::new(
                "TypeError",
                format!("Can not find message descriptor by type_url: {url}"),
            ));
        };
        let mut out = vec![named_value("@type", Value::text(url.clone()))];
        let inner = self.decode(type_name, packed)?;
        let special = message.wrapper
            || matches!(
                type_name,
                "google.protobuf.Timestamp"
                    | "google.protobuf.Duration"
                    | "google.protobuf.FieldMask"
                    | "google.protobuf.Struct"
                    | "google.protobuf.ListValue"
                    | "google.protobuf.Value"
                    | "google.protobuf.Any"
            );
        match inner {
            inner if special => out.push(named_value("value", inner)),
            Value::Map(fields) => out.extend(fields),
            other => out.push(named_value("value", other)),
        }
        Ok(Value::Map(out))
    }
}

fn one_int(got: &[Option<Got>], at: usize) -> i64 {
    match got.get(at) {
        Some(Some(Got::One(raw))) => bits(*raw) as i64,
        _ => 0,
    }
}

/// Timestamp.ToJsonString.
fn timestamp(got: &[Option<Got>]) -> Result<Value<'static>, Raised> {
    let seconds = one_int(got, 0);
    let nanos = i64::from(one_int(got, 1) as i32);
    if !(-62_135_596_800..=253_402_300_799).contains(&seconds) || !(0..1_000_000_000).contains(&nanos)
    {
        return Err(Raised::value(format!(
            "Timestamp is not valid: Seconds {seconds} must be in range [-62135596800, 253402300799] and nanos {nanos} in [0, 999999999]."
        )));
    }
    let epoch = NaiveDate::from_ymd_opt(1970, 1, 1)
        .expect("a date")
        .and_hms_opt(0, 0, 0)
        .expect("a time");
    let at = epoch + Days::seconds(seconds);
    let mut written = at.format("%Y-%m-%dT%H:%M:%S").to_string();
    written.push_str(&fraction(nanos));
    written.push('Z');
    Ok(Value::text(written))
}

/// `.fff`, `.ffffff` or `.fffffffff`, as the fewest of them say `nanos`; nothing for none.
fn fraction(nanos: i64) -> String {
    if nanos == 0 {
        String::new()
    } else if nanos % 1_000_000 == 0 {
        format!(".{:03}", nanos / 1_000_000)
    } else if nanos % 1_000 == 0 {
        format!(".{:06}", nanos / 1_000)
    } else {
        format!(".{nanos:09}")
    }
}

/// Duration.ToJsonString.
fn duration(got: &[Option<Got>]) -> Result<Value<'static>, Raised> {
    let seconds = one_int(got, 0);
    let nanos = i64::from(one_int(got, 1) as i32);
    let valid = seconds.abs() <= 315_576_000_000
        && nanos.abs() < 1_000_000_000
        && !((seconds < 0 && nanos > 0) || (seconds > 0 && nanos < 0));
    if !valid {
        return Err(Raised::value(format!(
            "Duration is not valid: Seconds {seconds} and nanos {nanos} must be in range and of one sign."
        )));
    }
    let (sign, seconds, nanos) = if seconds < 0 || nanos < 0 {
        ("-", -seconds, -nanos)
    } else {
        ("", seconds, nanos)
    };
    Ok(Value::text(format!("{sign}{seconds}{}s", fraction(nanos))))
}

/// FieldMask.ToJsonString: each path in lower camel case, joined by commas.
fn field_mask(got: &[Option<Got>]) -> Result<Value<'static>, Raised> {
    let mut paths = Vec::new();
    if let Some(Some(Got::Many(values))) = got.first() {
        for raw in values {
            let Raw::Bytes(b) = raw else {
                return Err(undecodable());
            };
            let path = std::str::from_utf8(b).map_err(|_| undecodable())?;
            let mut camel = String::with_capacity(path.len());
            let mut after = false;
            for c in path.chars() {
                if c.is_ascii_uppercase() {
                    return Err(Raised::value(format!(
                        "Fail to print FieldMask to Json string: Path name {path} must not contain uppercase letters."
                    )));
                }
                if after {
                    if !c.is_ascii_lowercase() {
                        return Err(Raised::value(format!(
                            "Fail to print FieldMask to Json string: The character after a \"_\" must be a lowercase letter in path name {path}."
                        )));
                    }
                    camel.push(c.to_ascii_uppercase());
                    after = false;
                } else if c == '_' {
                    after = true;
                } else {
                    camel.push(c);
                }
            }
            if after {
                return Err(Raised::value(format!(
                    "Fail to print FieldMask to Json string: Trailing \"_\" in path name {path}."
                )));
            }
            paths.push(camel);
        }
    }
    Ok(Value::text(paths.join(",")))
}

// -- a request, from a read's values ----------------------------------------------------------------

fn varint_into(out: &mut Vec<u8>, mut v: u64) {
    while v >= 0x80 {
        out.push((v as u8) | 0x80);
        v >>= 7;
    }
    out.push(v as u8);
}

fn tag_into(out: &mut Vec<u8>, number: u32, wire: u8) {
    varint_into(out, (u64::from(number) << 3) | u64::from(wire));
}

fn wrong_type(field: &Field, value: &Value) -> Raised {
    Raised::new(
        "TypeError",
        format!(
            "bad argument type for built-in operation: field {} given {}",
            field.name,
            python::type_name(value)
        ),
    )
}

fn out_of_range(field: &Field, value: &Value) -> Raised {
    Raised::value(format!(
        "Value out of range: {} for field {}",
        python::repr(value),
        field.name
    ))
}

impl Proto {
    /// The message `name` holding `given`'s fields: a name that is no field of it left out, a null
    /// left unset, as the message's constructor takes them (executor._build_request).
    fn encode(&self, name: &str, given: &Map) -> Result<Vec<u8>, Raised> {
        let message = self.message(name)?;
        let mut out = Vec::new();
        let mut set: Vec<(&Field, &Value)> = given
            .iter()
            .filter_map(|(k, v)| Some((message.by_name(k)?, v)))
            .filter(|(_, v)| !matches!(v, Value::Null))
            .collect();
        set.sort_by_key(|(f, _)| f.number);
        for (field, value) in set {
            self.encode_field(field, value, &mut out)?;
        }
        Ok(out)
    }

    fn encode_field(&self, field: &Field, value: &Value, out: &mut Vec<u8>) -> Result<(), Raised> {
        if field.map {
            let Value::Map(pairs) = value else {
                return Err(wrong_type(field, value));
            };
            let entry = self.message(field.message.as_deref().unwrap_or_default())?;
            let (Some(k), Some(v)) = (entry.by_number(1), entry.by_number(2)) else {
                return Err(Raised::value(format!("{}: a map entry has a key and a value", field.name)));
            };
            for (key_text, item) in pairs {
                let key_field = &entry.fields[k];
                let key_value = match key_field.ty {
                    Ty::String => Value::Str(key_text.clone()),
                    _ => return Err(wrong_type(key_field, &Value::Str(key_text.clone()))),
                };
                let mut written = Vec::new();
                self.encode_one(key_field, &key_value, &mut written, true)?;
                if !matches!(item, Value::Null) {
                    self.encode_one(&entry.fields[v], item, &mut written, true)?;
                }
                tag_into(out, field.number, 2);
                varint_into(out, written.len() as u64);
                out.extend_from_slice(&written);
            }
            return Ok(());
        }
        if field.repeated {
            let Value::List(values) = value else {
                return Err(wrong_type(field, value));
            };
            if field.packed && field.ty.packable() {
                if values.is_empty() {
                    return Ok(());
                }
                let mut packed = Vec::new();
                for item in values {
                    self.scalar_bytes(field, item, &mut packed)?;
                }
                tag_into(out, field.number, 2);
                varint_into(out, packed.len() as u64);
                out.extend_from_slice(&packed);
            } else {
                for item in values {
                    self.encode_one(field, item, out, true)?;
                }
            }
            return Ok(());
        }
        self.encode_one(field, value, out, field.presence)
    }

    /// One value of `field`, tagged; a field of no presence holding its default is not written.
    fn encode_one(
        &self,
        field: &Field,
        value: &Value,
        out: &mut Vec<u8>,
        always: bool,
    ) -> Result<(), Raised> {
        if field.ty == Ty::Message {
            let Value::Map(fields) = value else {
                return Err(wrong_type(field, value));
            };
            let written = self.encode(field.message.as_deref().unwrap_or_default(), fields)?;
            tag_into(out, field.number, 2);
            varint_into(out, written.len() as u64);
            out.extend_from_slice(&written);
            return Ok(());
        }
        let mut written = Vec::new();
        let default = self.scalar_bytes(field, value, &mut written)?;
        if default && !always {
            return Ok(());
        }
        tag_into(out, field.number, field.ty.wire());
        out.extend_from_slice(&written);
        Ok(())
    }

    /// A scalar's bytes, untagged; whether it is its type's default.
    fn scalar_bytes(&self, field: &Field, value: &Value, out: &mut Vec<u8>) -> Result<bool, Raised> {
        let integer = || -> Result<i128, Raised> {
            match value {
                Value::Int(i) => Ok(i128::from(*i)),
                Value::Bool(b) => Ok(i128::from(*b)),
                Value::Big(digits) => digits.parse::<i128>().map_err(|_| out_of_range(field, value)),
                _ => Err(wrong_type(field, value)),
            }
        };
        let number = || -> Result<f64, Raised> {
            match value {
                Value::Int(i) => Ok(*i as f64),
                Value::Bool(b) => Ok(f64::from(u8::from(*b))),
                Value::Float(f) => Ok(*f),
                Value::Big(digits) => digits.parse::<f64>().map_err(|_| wrong_type(field, value)),
                _ => Err(wrong_type(field, value)),
            }
        };
        let ranged = |v: i128, low: i128, high: i128| -> Result<i128, Raised> {
            if (low..=high).contains(&v) {
                Ok(v)
            } else {
                Err(out_of_range(field, value))
            }
        };
        let i32_range = (i128::from(i32::MIN), i128::from(i32::MAX));
        let i64_range = (i128::from(i64::MIN), i128::from(i64::MAX));
        match field.ty {
            Ty::Double => {
                let f = number()?;
                out.extend_from_slice(&f.to_le_bytes());
                Ok(f.to_bits() == 0)
            }
            Ty::Float => {
                let f = number()? as f32;
                out.extend_from_slice(&f.to_le_bytes());
                Ok(f.to_bits() == 0)
            }
            Ty::Int32 => {
                let v = ranged(integer()?, i32_range.0, i32_range.1)? as i64;
                varint_into(out, v as u64);
                Ok(v == 0)
            }
            Ty::Int64 => {
                let v = ranged(integer()?, i64_range.0, i64_range.1)? as i64;
                varint_into(out, v as u64);
                Ok(v == 0)
            }
            Ty::Uint32 => {
                let v = ranged(integer()?, 0, i128::from(u32::MAX))? as u64;
                varint_into(out, v);
                Ok(v == 0)
            }
            Ty::Uint64 => {
                let v = ranged(integer()?, 0, i128::from(u64::MAX))? as u64;
                varint_into(out, v);
                Ok(v == 0)
            }
            Ty::Sint32 => {
                let v = ranged(integer()?, i32_range.0, i32_range.1)? as i32;
                varint_into(out, u64::from(((v << 1) ^ (v >> 31)) as u32));
                Ok(v == 0)
            }
            Ty::Sint64 => {
                let v = ranged(integer()?, i64_range.0, i64_range.1)? as i64;
                varint_into(out, ((v << 1) ^ (v >> 63)) as u64);
                Ok(v == 0)
            }
            Ty::Fixed32 => {
                let v = ranged(integer()?, 0, i128::from(u32::MAX))? as u32;
                out.extend_from_slice(&v.to_le_bytes());
                Ok(v == 0)
            }
            Ty::Sfixed32 => {
                let v = ranged(integer()?, i32_range.0, i32_range.1)? as i32;
                out.extend_from_slice(&v.to_le_bytes());
                Ok(v == 0)
            }
            Ty::Fixed64 => {
                let v = ranged(integer()?, 0, i128::from(u64::MAX))? as u64;
                out.extend_from_slice(&v.to_le_bytes());
                Ok(v == 0)
            }
            Ty::Sfixed64 => {
                let v = ranged(integer()?, i64_range.0, i64_range.1)? as i64;
                out.extend_from_slice(&v.to_le_bytes());
                Ok(v == 0)
            }
            Ty::Bool => {
                let b = match value {
                    Value::Bool(b) => *b,
                    Value::Int(i) => *i != 0,
                    _ => return Err(wrong_type(field, value)),
                };
                out.push(u8::from(b));
                Ok(!b)
            }
            Ty::String => {
                let Value::Str(text) = value else {
                    return Err(wrong_type(field, value));
                };
                varint_into(out, text.len() as u64);
                out.extend_from_slice(text);
                Ok(text.is_empty())
            }
            Ty::Enum => {
                let name = field.enumeration.as_deref().unwrap_or_default();
                let enumeration = self.enums.get(name).ok_or_else(|| {
                    Raised::new("KeyError", format!("the proto has no enum {name}"))
                })?;
                let number = match value {
                    Value::Str(text) => enumeration
                        .values
                        .iter()
                        .find(|(_, n)| n.as_bytes() == text.as_ref())
                        .map(|(number, _)| *number)
                        .ok_or_else(|| {
                            Raised::value(format!(
                                "unknown enum label \"{}\"",
                                String::from_utf8_lossy(text)
                            ))
                        })?,
                    _ => {
                        let v = ranged(integer()?, i32_range.0, i32_range.1)? as i32;
                        if enumeration.closed && !enumeration.values.iter().any(|(n, _)| *n == v) {
                            return Err(Raised::value(format!("Unknown enum value: {v}")));
                        }
                        v
                    }
                };
                varint_into(out, i64::from(number) as u64);
                Ok(number == 0)
            }
            Ty::Bytes | Ty::Message => Err(wrong_type(field, value)),
        }
    }
}

// -- gRPC over HTTP/2 -------------------------------------------------------------------------------

/// A socket as hyper reads and writes one.
struct Io<S>(S);

impl<S: AsyncRead + Unpin> hyper::rt::Read for Io<S> {
    fn poll_read(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        mut buf: hyper::rt::ReadBufCursor<'_>,
    ) -> Poll<std::io::Result<()>> {
        let mut read = [0u8; 16 * 1024];
        let room = buf.remaining().min(read.len());
        let mut read = ReadBuf::new(&mut read[..room]);
        std::task::ready!(Pin::new(&mut self.0).poll_read(cx, &mut read))?;
        buf.put_slice(read.filled());
        Poll::Ready(Ok(()))
    }
}

impl<S: AsyncWrite + Unpin> hyper::rt::Write for Io<S> {
    fn poll_write(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &[u8],
    ) -> Poll<std::io::Result<usize>> {
        Pin::new(&mut self.0).poll_write(cx, buf)
    }

    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<std::io::Result<()>> {
        Pin::new(&mut self.0).poll_flush(cx)
    }

    fn poll_shutdown(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
    ) -> Poll<std::io::Result<()>> {
        Pin::new(&mut self.0).poll_shutdown(cx)
    }
}

#[derive(Clone)]
struct Spawned;

impl<F> hyper::rt::Executor<F> for Spawned
where
    F: std::future::Future + Send + 'static,
    F::Output: Send + 'static,
{
    fn execute(&self, task: F) {
        tokio::spawn(task);
    }
}

/// The TLS a service is reached with: its certificate checked against the worker's roots, h2.
fn connector() -> Result<TlsConnector, Raised> {
    static CONNECTOR: OnceLock<Result<TlsConnector, Raised>> = OnceLock::new();
    CONNECTOR
        .get_or_init(|| {
            let failed = |text: String| unavailable(text);
            let path = std::env::var(CERTIFICATES_ENV)
                .map_err(|_| failed(format!("${CERTIFICATES_ENV} is not set")))?;
            let pem = std::fs::read(&path).map_err(|e| failed(format!("{path}: {e}")))?;
            let mut roots = RootCertStore::empty();
            for certificate in CertificateDer::pem_slice_iter(&pem) {
                let certificate = certificate.map_err(|e| failed(format!("{path}: {e}")))?;
                roots
                    .add(certificate)
                    .map_err(|e| failed(format!("{path}: {e}")))?;
            }
            let mut config =
                ClientConfig::builder_with_provider(Arc::new(aws_lc_rs::default_provider()))
                    .with_safe_default_protocol_versions()
                    .map_err(|e| failed(e.to_string()))?
                    .with_root_certificates(roots)
                    .with_no_client_auth();
            config.alpn_protocols = vec![b"h2".to_vec()];
            Ok(TlsConnector::from(Arc::new(config)))
        })
        .clone()
}

/// gRPC's status codes, by number, as grpc.StatusCode names them.
const CODES: [&str; 17] = [
    "OK",
    "CANCELLED",
    "UNKNOWN",
    "INVALID_ARGUMENT",
    "DEADLINE_EXCEEDED",
    "NOT_FOUND",
    "ALREADY_EXISTS",
    "PERMISSION_DENIED",
    "RESOURCE_EXHAUSTED",
    "FAILED_PRECONDITION",
    "ABORTED",
    "OUT_OF_RANGE",
    "UNIMPLEMENTED",
    "INTERNAL",
    "UNAVAILABLE",
    "DATA_LOSS",
    "UNAUTHENTICATED",
];

/// A call the service did not answer: its status's name and what it said
/// (executor.UnaryCallFailed's words).
fn status(code: usize, details: &str) -> Raised {
    let name = CODES.get(code).copied().unwrap_or("UNKNOWN");
    Raised::new("AioRpcError", format!("{name}: {details}"))
}

fn unavailable(details: String) -> Raised {
    status(14, &details)
}

/// The status of a peer that answered HTTP with no gRPC status.
fn http_code(http: u16) -> usize {
    match http {
        400 => 13,
        401 => 16,
        403 => 7,
        404 => 12,
        429 | 502 | 503 | 504 => 14,
        _ => 2,
    }
}

/// grpc-message, percent-decoded.
fn percent_decoded(text: &[u8]) -> String {
    let mut out = Vec::with_capacity(text.len());
    let mut at = 0;
    while at < text.len() {
        if text[at] == b'%' && at + 2 < text.len() {
            if let Ok(byte) = u8::from_str_radix(&String::from_utf8_lossy(&text[at + 1..at + 3]), 16)
            {
                out.push(byte);
                at += 3;
                continue;
            }
        }
        out.push(text[at]);
        at += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// `host:port` or `[v6]:port`: the host, its port.
fn host_port(target: &str) -> Result<(String, u16), Raised> {
    let refused = || unavailable(format!("DNS resolution failed for {target}"));
    let (host, port) = if let Some(rest) = target.strip_prefix('[') {
        let (host, port) = rest.split_once("]:").ok_or_else(refused)?;
        (host.to_owned(), port)
    } else {
        let (host, port) = target.rsplit_once(':').ok_or_else(refused)?;
        (host.to_owned(), port)
    };
    Ok((host, port.parse().map_err(|_| refused())?))
}

/// One call's answer: its messages, read as they come, and its status at the end.
struct Answer {
    head: HeaderMap,
    body: Incoming,
    held: Vec<u8>,
    compressed: Option<String>,
    ended: bool,
}

impl Answer {
    /// A whole message is held, read without waiting.
    fn ready(&self) -> bool {
        self.held.len() >= 5 && {
            let n = u32::from_be_bytes(self.held[1..5].try_into().expect("4 bytes")) as usize;
            self.held.len() >= 5 + n
        }
    }

    fn take(&mut self) -> Result<Option<Vec<u8>>, Raised> {
        if self.held.len() < 5 {
            return Ok(None);
        }
        let n = u32::from_be_bytes(self.held[1..5].try_into().expect("4 bytes")) as usize;
        if n > MOST_RECEIVED {
            return Err(status(
                8,
                &format!("Received message larger than max ({n} vs. {MOST_RECEIVED})"),
            ));
        }
        if self.held.len() < 5 + n {
            return Ok(None);
        }
        let flag = self.held[0];
        let message: Vec<u8> = self.held.drain(..5 + n).skip(5).collect();
        if flag == 0 {
            return Ok(Some(message));
        }
        let mut out = Vec::new();
        let read = match self.compressed.as_deref() {
            Some("gzip") => flate2::read::GzDecoder::new(&message[..]).read_to_end(&mut out),
            Some("deflate") => flate2::read::ZlibDecoder::new(&message[..]).read_to_end(&mut out),
            other => {
                return Err(status(
                    13,
                    &format!("a compressed message of no encoding it can read ({other:?})"),
                ))
            }
        };
        read.map_err(|e| status(13, &format!("Failed to decompress a message: {e}")))?;
        Ok(Some(out))
    }

    /// The next message; None at the end of a call that succeeded.
    async fn next(&mut self) -> Result<Option<Vec<u8>>, Raised> {
        loop {
            if let Some(message) = self.take()? {
                return Ok(Some(message));
            }
            if self.ended {
                return Ok(None);
            }
            match self.body.frame().await {
                None => {
                    self.ended = true;
                    self.end(None)?;
                }
                Some(Err(e)) => return Err(unavailable(e.to_string())),
                Some(Ok(frame)) => match frame.into_data() {
                    Ok(data) => self.held.extend_from_slice(&data),
                    Err(frame) => {
                        if let Ok(trailers) = frame.into_trailers() {
                            self.ended = true;
                            self.end(Some(&trailers))?;
                        }
                    }
                },
            }
        }
    }

    /// The call's status, from its trailers or, an answer of them alone, its headers.
    fn end(&self, trailers: Option<&HeaderMap>) -> Result<(), Raised> {
        let said = |name: &str| {
            trailers
                .and_then(|t| t.get(name))
                .or_else(|| self.head.get(name))
                .map(HeaderValue::as_bytes)
        };
        let code = said("grpc-status")
            .and_then(|v| std::str::from_utf8(v).ok()?.parse::<usize>().ok());
        let Some(code) = code else {
            return Err(status(13, "the answer ended with no grpc-status"));
        };
        if code == 0 {
            if !self.held.is_empty() {
                return Err(status(13, "the answer ended within a message"));
            }
            return Ok(());
        }
        let details = said("grpc-message").map(percent_decoded).unwrap_or_default();
        Err(status(code, &details))
    }
}

struct Service {
    target: String,
    tls: bool,
    user_agent: String,
}

impl Service {
    async fn call(&self, method: &str, request: Vec<u8>) -> Result<Answer, Raised> {
        let (host, port) = host_port(&self.target)?;
        let stream = TcpStream::connect((host.as_str(), port))
            .await
            .map_err(|e| unavailable(format!("failed to connect to all addresses: {e}")))?;
        let _ = stream.set_nodelay(true);
        let mut sender = if self.tls {
            let name = ServerName::try_from(host.clone())
                .map_err(|e| unavailable(e.to_string()))?;
            let secured = connector()?
                .connect(name, stream)
                .await
                .map_err(|e| unavailable(format!("TLS: {e}")))?;
            let (sender, connection) = http2::handshake(Spawned, Io(secured))
                .await
                .map_err(|e| unavailable(e.to_string()))?;
            tokio::spawn(connection);
            sender
        } else {
            let (sender, connection) = http2::handshake(Spawned, Io(stream))
                .await
                .map_err(|e| unavailable(e.to_string()))?;
            tokio::spawn(connection);
            sender
        };
        let mut framed = Vec::with_capacity(request.len() + 5);
        framed.push(0);
        framed.extend_from_slice(&(request.len() as u32).to_be_bytes());
        framed.extend_from_slice(&request);
        let scheme = if self.tls { "https" } else { "http" };
        let authority = if host.contains(':') {
            format!("[{host}]:{port}")
        } else {
            format!("{host}:{port}")
        };
        let request = hyper::Request::post(format!("{scheme}://{authority}{method}"))
            .header("content-type", "application/grpc")
            .header("te", "trailers")
            .header("grpc-accept-encoding", "identity,deflate,gzip")
            .header("user-agent", self.user_agent.as_str())
            .body(Full::new(Bytes::from(framed)))
            .map_err(|e| status(13, &e.to_string()))?;
        sender
            .ready()
            .await
            .map_err(|e| unavailable(e.to_string()))?;
        let answered = sender
            .send_request(request)
            .await
            .map_err(|e| unavailable(e.to_string()))?;
        let (head, body) = answered.into_parts();
        if head.status.as_u16() != 200 {
            return Err(status(
                http_code(head.status.as_u16()),
                &format!("Received http2 header with status: {}", head.status.as_u16()),
            ));
        }
        let compressed = head
            .headers
            .get("grpc-encoding")
            .and_then(|v| v.to_str().ok())
            .filter(|v| *v != "identity")
            .map(str::to_owned);
        let ended = body.is_end_stream();
        let answer = Answer {
            head: head.headers,
            body,
            held: Vec::new(),
            compressed,
            ended,
        };
        if ended {
            answer.end(None)?;
        }
        Ok(answer)
    }
}

// -- the tables -------------------------------------------------------------------------------------

struct Fetch {
    method: String,
    input: String,
    output: String,
    streaming: bool,
    arg: String,
    rows_field: Option<String>,
    page_size_field: Option<String>,
}

struct Table {
    method: String,
    input: String,
    output: String,
    streaming: bool,
    columns: Vec<Column>,
    fetches: Vec<(String, Fetch)>,
}

pub struct Source {
    service: Arc<Service>,
    proto: Arc<Proto>,
    tables: HashMap<String, Arc<Table>>,
    loader_batch: usize,
}

fn column_type(name: &str) -> Parsed<Type> {
    match name {
        "string" => Ok(Type::Text),
        "integer" => Ok(Type::Integer),
        "number" => Ok(Type::Number),
        "boolean" => Ok(Type::Boolean),
        "jsonb" => Ok(Type::Json),
        other => Err(format!("a gRPC column's type is not one served: {other}")),
    }
}

impl Source {
    pub fn read(value: &Value<'static>) -> Parsed<Self> {
        let proto = Proto::read(value.get("proto").ok_or("a gRPC source gives its proto")?)?;
        let mut tables = HashMap::new();
        for (name, table) in entries(value, "tables")? {
            let mut columns = Vec::new();
            for column in items(table, "columns")? {
                columns.push(Column {
                    name: text(column, "name")?,
                    kind: column_type(&text(column, "type")?)?,
                });
            }
            let mut fetches = Vec::new();
            for (column, fetch) in entries(table, "fetches")? {
                fetches.push((
                    named(column),
                    Fetch {
                        method: text(fetch, "method")?,
                        input: text(fetch, "input")?,
                        output: text(fetch, "output")?,
                        streaming: flag(fetch, "streaming")?,
                        arg: text(fetch, "arg")?,
                        rows_field: optional_text(fetch, "rows_field")?,
                        page_size_field: optional_text(fetch, "page_size_field")?,
                    },
                ));
            }
            tables.insert(
                named(name),
                Arc::new(Table {
                    method: text(table, "method")?,
                    input: text(table, "input")?,
                    output: text(table, "output")?,
                    streaming: flag(table, "streaming")?,
                    columns,
                    fetches,
                }),
            );
        }
        let loader_batch = usize::try_from(whole(value, "loader_batch")?)
            .ok()
            .filter(|n| *n > 0)
            .ok_or("a gRPC source's loader batch is a positive whole number")?;
        Ok(Self {
            service: Arc::new(Service {
                target: text(value, "server_address")?,
                tls: flag(value, "tls")?,
                user_agent: text(value, "user_agent")?,
            }),
            proto: Arc::new(proto),
            tables,
            loader_batch,
        })
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.tables.contains_key(name)
    }

    /// The rows of a read of table `name`, each batch sent as its messages come: a join's `keys`
    /// fetched a batch at a time (by_keys, as the Python loader fetches them), any other read the
    /// table's method with `inputs` as its request.
    pub async fn pages(
        &self,
        name: &str,
        inputs: Map<'static>,
        keys: Option<&Map<'static>>,
        context: &Value<'static>,
        schema: Arc<Schema>,
        _asked: &Asked,
    ) -> Result<mpsc::Receiver<Result<RecordBatch, Raised>>, Raised> {
        let table = self
            .tables
            .get(name)
            .ok_or_else(|| Raised::new("LookupError", format!("the code has no function {name}")))?
            .clone();
        let plan = match keys {
            Some(keys) => self.keyed(name, &table, keys)?,
            // A filter on a key column is not sent as a fetch: a fetch asks for a page of as
            // many rows as keys, which holds every row only where the key is unique. The method is
            // called as the Python client calls it, and the engine filters what it answers.
            None => Plan::Method {
                inputs,
                limit: limited(&table, context),
            },
        };
        let read = Reading {
            service: self.service.clone(),
            proto: self.proto.clone(),
            table,
            schema,
            batch: self.loader_batch,
        };
        let (sent, received) = mpsc::channel(WAITING);
        tokio::spawn(async move {
            if let Err(raised) = read.run(plan, &sent).await {
                let _ = sent.send(Err(raised)).await;
            }
        });
        Ok(received)
    }

    /// A loader's call: the column its keys are of, and each key's hash with its value.
    fn keyed(&self, name: &str, table: &Table, keys: &Map<'static>) -> Result<Plan, Raised> {
        let mut column: Option<String> = None;
        let mut wanted = Vec::with_capacity(keys.len());
        let mut values = Vec::new();
        let mut sent = HashSet::new();
        for (hashed, given) in keys {
            let Value::Map(fields) = given else {
                return Err(Raised::new(
                    "AttributeError",
                    format!(
                        "'{}' object has no attribute 'get'",
                        python::type_name(given)
                    ),
                ));
            };
            let found = table
                .fetches
                .iter()
                .find(|(c, _)| value::get(fields, c).is_some())
                .map(|(c, _)| c.clone())
                .ok_or_else(|| {
                    Raised::value(format!(
                        "{name}: a loader key gives no column its rows are fetched by: {}",
                        python::repr(given)
                    ))
                })?;
            if column.as_ref().is_some_and(|c| *c != found) {
                return Err(Raised::value(format!(
                    "{name}: a loader's keys are of one column"
                )));
            }
            let value = value::get(fields, &found)
                .expect("found just now")
                .clone();
            let known = wire_key(&value)?;
            if known.is_none() || sent.insert(known.clone()) {
                values.push(value);
            }
            wanted.push((python::shown(hashed), known));
            column = Some(found);
        }
        Ok(Plan::Keys {
            column: column.unwrap_or_default(),
            wanted,
            values,
        })
    }
}

enum Plan {
    /// The table's method, its request the read's inputs; a stream ended after `limit` rows.
    Method {
        inputs: Map<'static>,
        limit: Option<usize>,
    },
    /// The rows keyed `values` through the fetch of `column`; a loader's, each answered under the
    /// hash of each key it was `wanted` by.
    Keys {
        column: String,
        wanted: Vec<(String, Option<Key>)>,
        values: Vec<Value<'static>>,
    },
}

/// A key as by_keys.rows_by_key compares it: an integer as its digits, as a 64-bit field's JSON.
fn wire_key(value: &Value) -> Result<Option<Key>, Raised> {
    match value {
        Value::Int(i) => Ok(Some(Key::Text(i.to_string().into_bytes()))),
        Value::Big(digits) => Ok(Some(Key::Text(digits.as_bytes().to_vec()))),
        other => key(other),
    }
}


/// The rows a stream is ended after: a read's limit, where it has no filter and no order, so its
/// first rows are the ones the statement keeps.
fn limited(table: &Table, context: &Value<'static>) -> Option<usize> {
    if !table.streaming {
        return None;
    }
    let empty = |name: &str| matches!(context.get(name), Some(Value::List(l)) if l.is_empty());
    match context.get("limit") {
        Some(Value::Int(n)) if *n >= 0 && empty("filters") && empty("order_by") => {
            usize::try_from(*n).ok()
        }
        _ => None,
    }
}

struct Reading {
    service: Arc<Service>,
    proto: Arc<Proto>,
    table: Arc<Table>,
    schema: Arc<Schema>,
    batch: usize,
}

type Sent = mpsc::Sender<Result<RecordBatch, Raised>>;

impl Reading {
    async fn run(&self, plan: Plan, sent: &Sent) -> Result<(), Raised> {
        match plan {
            Plan::Method { inputs, limit } => {
                let request = self.proto.encode(&self.table.input, &inputs)?;
                let answer = self.service.call(&self.table.method, request).await?;
                self.messages(answer, self.table.streaming, limit, sent)
                    .await
            }
            Plan::Keys {
                column,
                wanted,
                values,
            } => self.by_keys(&column, wanted, values, sent).await,
        }
    }

    /// The rows of `pending` as batches, sent; false when the reader has gone.
    async fn flush(&self, pending: &mut Vec<(Map<'static>, Option<String>)>, sent: &Sent) -> Result<bool, Raised> {
        if pending.is_empty() {
            return Ok(true);
        }
        let mut rows = Rows::new(self.schema.clone(), &self.table.columns)?;
        for (row, key) in pending.drain(..) {
            rows.row(&row, key.as_deref())?;
        }
        for batch in rows.finish() {
            if sent.send(batch).await.is_err() {
                return Ok(false);
            }
        }
        Ok(true)
    }

    fn row(&self, message: Value<'static>) -> Result<Map<'static>, Raised> {
        match message {
            Value::Map(map) => Ok(map),
            other => Err(Raised::new(
                "AttributeError",
                format!("'{}' object has no attribute 'get'", python::type_name(&other)),
            )),
        }
    }

    /// The method's rows as they come: a unary answer one row, a stream's each message one, the
    /// stream left once `limit` rows have come.
    async fn messages(
        &self,
        mut answer: Answer,
        streaming: bool,
        limit: Option<usize>,
        sent: &Sent,
    ) -> Result<(), Raised> {
        let mut pending = Vec::new();
        let mut count = 0usize;
        loop {
            if limit.is_some_and(|n| count >= n) {
                break; // the stream is dropped, and the service told the call is cancelled
            }
            let next = tokio::select! {
                next = answer.next() => next?,
                () = sent.closed() => return Ok(()),
            };
            let Some(message) = next else { break };
            pending.push((self.row(self.proto.decode(&self.table.output, &message)?)?, None));
            count += 1;
            if !streaming {
                continue;
            }
            if (pending.len() >= BATCH || !answer.ready()) && !self.flush(&mut pending, sent).await? {
                return Ok(());
            }
        }
        if !streaming && count != 1 {
            return Err(status(
                13,
                &format!("a unary call answered {count} messages"),
            ));
        }
        self.flush(&mut pending, sent).await?;
        Ok(())
    }

    /// The rows keyed `values`, a batch of at most `batch` keys a call
    /// (by_keys.key_request, answer_rows, rows_by_key).
    async fn by_keys(
        &self,
        column: &str,
        wanted: Vec<(String, Option<Key>)>,
        values: Vec<Value<'static>>,
        sent: &Sent,
    ) -> Result<(), Raised> {
        let (_, fetch) = self
            .table
            .fetches
            .iter()
            .find(|(c, _)| c == column)
            .expect("a key plan is of a column a fetch is");
        let mut matched: HashMap<Key, Vec<Map<'static>>> = HashMap::new();
        let mut pending = Vec::new();
        for chunk in values.chunks(self.batch) {
            let mut request = vec![named_value(&fetch.arg, Value::List(chunk.to_vec()))];
            if let Some(size) = &fetch.page_size_field {
                request.push(named_value(size, Value::Int(chunk.len() as i64)));
            }
            let asked: HashMap<Key, Value<'static>> = chunk
                .iter()
                .filter_map(|v| Some((wire_key(v).ok()??, v.clone())))
                .collect();
            let bytes = self.proto.encode(&fetch.input, &request)?;
            let mut answer = self.service.call(&fetch.method, bytes).await?;
            let mut answers = Vec::new();
            loop {
                let next = tokio::select! {
                    next = answer.next() => next?,
                    () = sent.closed() => return Ok(()),
                };
                let Some(message) = next else { break };
                answers.push(self.proto.decode(&fetch.output, &message)?);
            }
            let mut rows = Vec::new();
            for answered in answers {
                if fetch.streaming {
                    rows.push(answered);
                    continue;
                }
                let field = fetch.rows_field.as_deref().unwrap_or_default();
                if let Some(Value::List(listed)) = answered.get(field) {
                    rows.extend(listed.iter().cloned());
                }
            }
            for row in rows {
                let mut row = self.row(row)?;
                let held = value::get(&row, column).cloned().unwrap_or(Value::Null);
                let Some(found) = wire_key(&held)? else { continue };
                let Some(asked_value) = asked.get(&found) else { continue };
                value::set(&mut row, Cow::Owned(column.as_bytes().to_vec()), asked_value.clone());
                matched.entry(found).or_default().push(row);
            }
        }
        for (hashed, found) in wanted {
            for row in found.and_then(|f| matched.get(&f)).into_iter().flatten() {
                pending.push((row.clone(), Some(hashed.clone())));
            }
            if pending.len() >= BATCH && !self.flush(&mut pending, sent).await? {
                return Ok(());
            }
        }
        self.flush(&mut pending, sent).await?;
        Ok(())
    }
}
