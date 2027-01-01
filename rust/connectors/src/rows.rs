// An answer's rows as Arrow: each declared column's value coerced as Python's mapping coerces it
// (`int`, `float`, `str`, the mapping's boolean, a JSON value as it is), then taken into the field
// of its name as pyarrow takes that Python value, with both's failures. `arrow-json` (56) reads some
// of these values otherwise -- as text, 1.50 is "1.50" and true is "true", not "1.5" and "True" -- and
// refuses others: an object where text is declared, a boolean written as text or a number, NaN, a
// lone surrogate. So the values are read here.

use std::borrow::Cow;
use std::sync::Arc;

use arrow::array::{
    ArrayRef, BooleanBuilder, Float64Builder, Int64Builder, RecordBatch, RecordBatchOptions,
    StringBuilder,
};
use arrow::datatypes::{DataType, Schema};

use crate::python::{self, Raised};
use crate::value::{dumps, Form, Map, Text, Value};

/// How many rows a frame carries.
pub const BATCH: usize = 1000;
/// The field a loader call's row carries its key in.
pub const KEY: &str = "$key";

/// A column's declared type.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Type {
    Text,
    Integer,
    Number,
    Boolean,
    Json,
}

impl Type {
    pub fn named(name: &str) -> Result<Self, Raised> {
        Ok(match name {
            "string" => Self::Text,
            "integer" => Self::Integer,
            "number" => Self::Number,
            "boolean" => Self::Boolean,
            "jsonb" => Self::Json,
            _ => {
                return Err(Raised::value(format!(
                    "a column's type is not one served: {name:?}"
                )))
            }
        })
    }
}

/// `value` as `column` holds it; refused naming the column and its type where it cannot.
pub fn coerced<'v>(value: &'v Value, column: &Column) -> Result<Coerced<'v>, Raised> {
    let refused = |kind| move |_| Raised::not_of_type(&column.name, kind);
    Ok(match (value, column.kind) {
        (Value::Null, _) => Coerced::Null,
        (_, Type::Json) => Coerced::Json(value),
        (_, Type::Text) => Coerced::Text(python::str_of(value)),
        (_, Type::Integer) => match python::int_of(value).map_err(refused("integer"))? {
            Value::Int(i) => Coerced::Integer(i),
            Value::Big(digits) => Coerced::Large(digits),
            _ => unreachable!("int() gives an integer"),
        },
        (_, Type::Number) => {
            Coerced::Number(python::float_of(value).map_err(refused("number"))?)
        }
        (_, Type::Boolean) => {
            Coerced::Boolean(python::bool_of(value).map_err(refused("boolean"))?)
        }
    })
}

/// `value` as Python holds it, uncoerced: what pyarrow is then given.
pub fn as_given<'v>(value: &'v Value) -> Coerced<'v> {
    match value {
        Value::Null => Coerced::Null,
        Value::Str(text) => Coerced::Text(Cow::Borrowed(text.as_ref())),
        Value::Int(i) => Coerced::Integer(*i),
        Value::Big(digits) => Coerced::Large(Cow::Borrowed(digits.as_ref())),
        Value::Float(f) => Coerced::Number(*f),
        Value::Bool(b) => Coerced::Boolean(*b),
        other => Coerced::Json(other),
    }
}

/// A coerced value: what Python's row holds.
#[derive(Debug)]
pub enum Coerced<'v> {
    Null,
    Text(Text<'v>),
    Integer(i64),
    Large(Cow<'v, str>),
    Number(f64),
    Boolean(bool),
    Json(&'v Value<'v>),
}

impl<'v> Coerced<'v> {
    pub fn value(self) -> Value<'v> {
        match self {
            Self::Null => Value::Null,
            Self::Text(text) => Value::Str(text),
            Self::Integer(i) => Value::Int(i),
            Self::Large(digits) => Value::Big(digits),
            Self::Number(f) => Value::Float(f),
            Self::Boolean(b) => Value::Bool(b),
            Self::Json(value) => value.clone(),
        }
    }
}

enum Builder {
    Text(StringBuilder),
    Integer(Int64Builder),
    Number(Float64Builder),
    Boolean(BooleanBuilder),
    /// A json field: the wire's JSON of the value, as text.
    Json(StringBuilder),
    /// A numeric field: the value's digits, as text.
    Digits(StringBuilder),
}

fn unconverted(value: &Value, to: &str) -> Raised {
    Raised::new(
        "ArrowInvalid",
        format!(
            "Could not convert {} with type {}: tried to convert to {to}",
            python::repr(value),
            python::type_name(value)
        ),
    )
}

impl Builder {
    fn of(data_type: &DataType, ir: Option<&str>) -> Option<Self> {
        Some(match (data_type, ir) {
            (DataType::Utf8, Some("json")) => Self::Json(StringBuilder::new()),
            (DataType::Utf8, Some("numeric")) => Self::Digits(StringBuilder::new()),
            (DataType::Utf8, _) => Self::Text(StringBuilder::new()),
            (DataType::Int64, _) => Self::Integer(Int64Builder::new()),
            (DataType::Float64, _) => Self::Number(Float64Builder::new()),
            (DataType::Boolean, _) => Self::Boolean(BooleanBuilder::new()),
            _ => return None,
        })
    }

    fn null(&mut self) {
        match self {
            Self::Text(b) | Self::Json(b) | Self::Digits(b) => b.append_null(),
            Self::Integer(b) => b.append_null(),
            Self::Number(b) => b.append_null(),
            Self::Boolean(b) => b.append_null(),
        }
    }

    /// `value` appended, or what pyarrow raises for it in a field of this type.
    fn append(&mut self, value: Coerced) -> Result<(), Raised> {
        match (self, value) {
            (builder, Coerced::Null) => builder.null(),
            (Self::Json(b), Coerced::Json(value)) => {
                b.append_value(ascii(dumps(value, Form::Wire)?))
            }
            (Self::Json(b), other) => b.append_value(ascii(dumps(&other.value(), Form::Wire)?)),
            (Self::Digits(b), other) => {
                b.append_value(python::utf8(&python::str_of(&other.value()))?)
            }
            (Self::Text(b), Coerced::Text(text)) => b.append_value(python::utf8(&text)?),
            (Self::Text(_), other) => {
                let kind = python::type_name(&other.value());
                return Err(Raised::new(
                    "ArrowTypeError",
                    format!("Expected bytes, got a '{kind}' object"),
                ));
            }
            (Self::Integer(b), Coerced::Integer(i)) => b.append_value(i),
            (Self::Integer(_), Coerced::Large(_)) => {
                return Err(Raised::new(
                    "OverflowError",
                    "Python int too large to convert to C long",
                ));
            }
            (Self::Integer(b), Coerced::Number(f))
                if (-(2f64.powi(63))..2f64.powi(63)).contains(&f.trunc()) =>
            {
                b.append_value(f.trunc() as i64);
            }
            (Self::Integer(_), Coerced::Boolean(_)) => {
                return Err(Raised::new("ArrowTypeError", "Expected integer, got bool"));
            }
            (Self::Integer(_), other) => return Err(unconverted(&other.value(), "int64")),
            (Self::Number(b), Coerced::Number(f)) => b.append_value(f),
            (Self::Number(b), Coerced::Boolean(v)) => b.append_value(f64::from(u8::from(v))),
            (Self::Number(b), Coerced::Integer(i)) => {
                if i.unsigned_abs() > 1 << 53 {
                    let said = "is outside of the range exactly representable by a IEEE 754 double precision value";
                    return Err(Raised::new(
                        "ArrowInvalid",
                        format!("Integer value {i} {said}"),
                    ));
                }
                b.append_value(i as f64);
            }
            (Self::Number(_), Coerced::Large(_)) => {
                return Err(Raised::new(
                    "ArrowInvalid",
                    "PyLong is too large to fit int64",
                ));
            }
            (Self::Number(_), other) => return Err(unconverted(&other.value(), "double")),
            (Self::Boolean(b), Coerced::Boolean(v)) => b.append_value(v),
            (Self::Boolean(_), other) => return Err(unconverted(&other.value(), "boolean")),
        }
        Ok(())
    }

    fn finish(&mut self) -> ArrayRef {
        match self {
            Self::Text(b) | Self::Json(b) | Self::Digits(b) => Arc::new(b.finish()),
            Self::Integer(b) => Arc::new(b.finish()),
            Self::Number(b) => Arc::new(b.finish()),
            Self::Boolean(b) => Arc::new(b.finish()),
        }
    }
}

fn ascii(json: Vec<u8>) -> String {
    String::from_utf8(json).expect("the wire's JSON is ASCII")
}

/// One column of an endpoint's answer.
#[derive(Clone, Debug)]
pub struct Column {
    pub name: String,
    pub kind: Type,
}

/// The rows of one call, made into batches of its schema.
///
/// Python converts every row of the answer before it makes the first batch, and makes a batch
/// field by field: so a value no column can hold is raised by `row`, and one no field can hold is
/// kept with its batch, to be raised when that batch would have been sent.
pub struct Rows<'c> {
    schema: Arc<Schema>,
    columns: &'c [Column],
    /// The field each column's value goes to: the last column of a name gives it.
    fields: Vec<Option<usize>>,
    /// The fields no column gives, null in every row.
    empty: Vec<usize>,
    key: Option<usize>,
    builders: Vec<Builder>,
    /// Where each column was in the last row: an answer's rows mostly have their keys in one order.
    places: Vec<usize>,
    rows: usize,
    refused: Option<(usize, Raised)>,
    batches: Vec<Result<RecordBatch, Raised>>,
    /// Whether a value goes to its field as the answer gives it, uncoerced by its column's type:
    /// as Python's code returns a remote GraphQL row's (provisa/python/host.py's `send_rows`).
    given: bool,
}

impl<'c> Rows<'c> {
    pub fn new(schema: Arc<Schema>, columns: &'c [Column]) -> Result<Self, Raised> {
        let mut builders = Vec::with_capacity(schema.fields().len());
        for field in schema.fields() {
            let ir = field.metadata().get("provisa.ir").map(String::as_str);
            let builder = Builder::of(field.data_type(), ir).ok_or_else(|| {
                Raised::new(
                    "TypeError",
                    format!(
                        "field {}: no value is made for {}",
                        field.name(),
                        field.data_type()
                    ),
                )
            })?;
            builders.push(builder);
        }
        let last = |i: usize| !columns[i + 1..].iter().any(|c| c.name == columns[i].name);
        let place = |name: &str| schema.fields().iter().position(|f| f.name() == name);
        let fields: Vec<Option<usize>> = (0..columns.len())
            .map(|i| {
                if last(i) {
                    place(&columns[i].name)
                } else {
                    None
                }
            })
            .collect();
        let key = place(KEY);
        let empty = (0..builders.len())
            .filter(|f| !fields.contains(&Some(*f)) && key != Some(*f))
            .collect();
        Ok(Self {
            schema,
            columns,
            fields,
            empty,
            key,
            builders,
            places: vec![0; columns.len()],
            rows: 0,
            refused: None,
            batches: Vec::new(),
            given: false,
        })
    }

    /// Rows whose values go to their fields as the answer gives them (`given`).
    pub fn as_given(schema: Arc<Schema>, columns: &'c [Column]) -> Result<Self, Raised> {
        Ok(Self {
            given: true,
            ..Self::new(schema, columns)?
        })
    }

    fn found<'v, 'a>(place: &mut usize, item: &'v Map<'a>, name: &str) -> Option<&'v Value<'a>> {
        match item.get(*place) {
            Some((key, value)) if key.as_ref() == name.as_bytes() => Some(value),
            _ => {
                let at = item
                    .iter()
                    .position(|(key, _)| key.as_ref() == name.as_bytes())?;
                *place = at;
                Some(&item[at].1)
            }
        }
    }

    /// The row of `item`, with the key it answers in a loader's call.
    pub fn row(&mut self, item: &Map, key: Option<&str>) -> Result<(), Raised> {
        for (i, column) in self.columns.iter().enumerate() {
            let value = Self::found(&mut self.places[i], item, &column.name);
            let value = match value {
                None => Coerced::Null,
                Some(value) if self.given => as_given(value),
                Some(value) => coerced(value, column)?,
            };
            let Some(field) = self.fields[i] else {
                continue;
            };
            if let Err(raised) = self.builders[field].append(value) {
                self.builders[field].null();
                if self.refused.as_ref().is_none_or(|(at, _)| field < *at) {
                    self.refused = Some((field, raised));
                }
            }
        }
        for &field in &self.empty {
            self.builders[field].null();
        }
        if let (Some(field), Some(key)) = (self.key, key) {
            self.builders[field].append(Coerced::Text(Cow::Borrowed(key.as_bytes())))?;
        }
        self.rows += 1;
        if self.rows == BATCH {
            self.batch();
        }
        Ok(())
    }

    fn batch(&mut self) {
        let arrays: Vec<ArrayRef> = self.builders.iter_mut().map(Builder::finish).collect();
        let options = RecordBatchOptions::new().with_row_count(Some(self.rows));
        self.rows = 0;
        self.batches.push(match self.refused.take() {
            Some((_, raised)) => Err(raised),
            None => RecordBatch::try_new_with_options(self.schema.clone(), arrays, &options)
                .map_err(|e| Raised::new("ArrowInvalid", e.to_string())),
        });
    }

    /// Every batch, in order, each refused one where it stands.
    pub fn finish(mut self) -> Vec<Result<RecordBatch, Raised>> {
        if self.rows > 0 {
            self.batch();
        }
        self.batches
    }
}

/// The value at the dotted `path` of an answer: its rows' place.
pub fn at_path<'v, 'a>(answer: &'v Value<'a>, path: Option<&str>) -> Result<&'v Value<'a>, Raised> {
    let Some(path) = path.filter(|p| !p.is_empty()) else {
        return Ok(answer);
    };
    let mut current = answer;
    for part in path.split('.') {
        current = match current {
            Value::Map(_) => current.get(part).ok_or_else(|| Raised::key(part))?,
            Value::List(items) if !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit()) => {
                part.parse::<usize>()
                    .ok()
                    .and_then(|i| items.get(i))
                    .ok_or_else(|| Raised::new("IndexError", "list index out of range"))?
            }
            _ => {
                return Err(Raised::key(&format!(
                    "Cannot navigate path {}: {} not found in {}",
                    python::repr_text(path.as_bytes()),
                    python::repr_text(part.as_bytes()),
                    python::type_name(current)
                )))
            }
        };
    }
    Ok(current)
}

/// The rows' items under an answer's `root`, each given to `take`: the objects of a list, an
/// object as the one row it is, or a map of names to counts as a row for each of them.
pub fn items(
    root: &Value,
    path: Option<&str>,
    columns: &[Column],
    mut take: impl FnMut(&Map) -> Result<(), Raised>,
) -> Result<(), Raised> {
    match root {
        Value::Map(map)
            if counts(columns)
                && !map
                    .iter()
                    .any(|(_, v)| matches!(v, Value::Map(_) | Value::List(_))) =>
        {
            for (status, count) in map {
                let row = vec![
                    (Cow::Borrowed(&b"status"[..]), Value::Str(status.clone())),
                    (Cow::Borrowed(&b"count"[..]), count.clone()),
                ];
                take(&row)?;
            }
            Ok(())
        }
        Value::Map(map) => take(map),
        Value::List(items) => {
            for item in items {
                if let Value::Map(map) = item {
                    take(map)?;
                }
            }
            Ok(())
        }
        _ => Err(Raised::value(format!(
            "Expected dict or list at root path {}, got {}",
            path.map_or_else(|| "None".to_owned(), |p| python::repr_text(p.as_bytes())),
            python::type_name(root)
        ))),
    }
}

/// Whether the columns are a map-shaped answer's: `status` and `count` alone.
fn counts(columns: &[Column]) -> bool {
    let named = |name| columns.iter().any(|c| c.name == name);
    named("status")
        && named("count")
        && columns
            .iter()
            .all(|c| c.name == "status" || c.name == "count")
}
