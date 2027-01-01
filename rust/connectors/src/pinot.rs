// REQ-2491: an Apache Pinot cluster, read live. Provisa's query compiler writes each read's
// statement as Pinot's SQL (provisa/pinot/code_source.py) and gives it in the read's context; this
// POSTs it to the broker's /query/sql, as the Python client (provisa/pinot/fetch.py) does, and
// sends the answer's rows, typed as the call's schema types them, a batch at a time. A failed
// query (the answer's `exceptions`) is raised with the Python client's words. A call cancelled
// before the broker answers leaves the answer unread.

use std::borrow::Cow;
use std::sync::Arc;
use std::time::Duration;

use arrow::array::{
    ArrayRef, BooleanBuilder, Float64Builder, Int64Builder, RecordBatch, RecordBatchOptions,
    StringBuilder, TimestampMicrosecondBuilder,
};
use arrow::datatypes::{DataType, Schema, TimeUnit};
use hyper::body::Bytes;
use tokio::sync::mpsc;

use crate::http::{Body, Client, Headers, Wording};
use crate::python::{self, Raised};
use crate::rows::BATCH;
use crate::trino::micros;
use crate::url::Url;
use crate::value::{self, dumps, Form, Value};

/// How long the broker may take to answer a statement (the Python client's timeout).
const LIMIT: Duration = Duration::from_secs(60);
/// How many batches wait to be sent before the next is made.
const WAITING: usize = 1;

struct Table {
    name: String,
    columns: Vec<String>,
}

pub struct Source {
    broker: String,
    user_agent: String,
    tables: Vec<Table>,
}

fn text(value: &Value<'static>, name: &str) -> Result<String, String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or_else(|| format!("a Pinot source's operations give its {name}"))
}

impl Source {
    /// The source the operations `value` give (code_source.operations).
    pub fn read(value: &Value<'static>) -> Result<Self, String> {
        let Some(Value::Map(tables)) = value.get("tables") else {
            return Err("a Pinot source's operations give its tables".into());
        };
        let mut read = Vec::with_capacity(tables.len());
        for (name, table) in tables {
            let Some(Value::Map(columns)) = table.get("columns") else {
                return Err("a Pinot table gives its columns".into());
            };
            read.push(Table {
                name: String::from_utf8_lossy(name).into_owned(),
                columns: columns
                    .iter()
                    .map(|(column, _)| String::from_utf8_lossy(column).into_owned())
                    .collect(),
            });
        }
        Ok(Self {
            broker: text(value, "broker")?,
            user_agent: text(value, "user_agent")?,
            tables: read,
        })
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.tables.iter().any(|t| t.name == name)
    }

    /// The batches of the table `name`'s read: its statement the one `context` gives, its rows
    /// batches of `schema`, received once the broker answers. Dropping the receiver leaves the
    /// answer unread.
    pub async fn pages(
        &self,
        name: &str,
        context: &Value<'static>,
        schema: Arc<Schema>,
    ) -> Result<mpsc::Receiver<Result<RecordBatch, Raised>>, Raised> {
        let table = self.tables.iter().find(|t| t.name == name).ok_or_else(|| {
            Raised::new("LookupError", format!("the code has no function {name}"))
        })?;
        let statement = context
            .get("statement")
            .and_then(Value::as_str)
            .ok_or_else(|| {
                Raised::value(format!(
                    "{name}: a Pinot read is given its compiled statement in its context"
                ))
            })?
            .to_owned();
        if let Some(field) = schema
            .fields()
            .iter()
            .find(|f| !table.columns.iter().any(|c| c == f.name()))
        {
            return Err(Raised::value(format!(
                "{name} has no column {}",
                field.name()
            )));
        }
        let url = Url::parse(&format!("{}/query/sql", self.broker.trim_end_matches('/')))?;
        let client = Client::new(LIMIT, Wording::Blocking, &self.user_agent);
        let (sent, received) = mpsc::channel(WAITING);
        tokio::spawn(run(client, url, statement, schema, sent));
        Ok(received)
    }
}

async fn run(
    mut client: Client,
    url: Url,
    statement: String,
    schema: Arc<Schema>,
    sent: mpsc::Sender<Result<RecordBatch, Raised>>,
) {
    let asked = tokio::select! {
        asked = ask(&mut client, url, &statement) => asked,
        () = sent.closed() => return, // the call is gone before the broker answered
    };
    let batches = match asked {
        Ok(answer) => rows(&answer, &schema),
        Err(raised) => vec![Err(raised)],
    };
    for batch in batches {
        let failed = batch.is_err();
        if sent.send(batch).await.is_err() || failed {
            return;
        }
    }
}

/// The broker's answer to `statement`, a failed query raised as the Python client raises it.
async fn ask(client: &mut Client, url: Url, statement: &str) -> Result<Value<'static>, Raised> {
    let payload = Value::Map(vec![(
        Cow::Borrowed(&b"sql"[..]),
        Value::Str(Cow::Owned(statement.as_bytes().to_vec())),
    )]);
    let body = Body {
        content_type: "application/json".into(),
        bytes: Bytes::from(dumps(&payload, Form::Plain)?),
    };
    let answer = client
        .request("POST", url, &Headers::default(), Some(&body))
        .await?;
    answer.succeeded()?;
    let answer = value::parse(&answer.body)?.owned();
    match answer.get("exceptions") {
        Some(Value::List(exceptions)) if !exceptions.is_empty() => Err(Raised::value(format!(
            "Pinot query {} failed: {}",
            python::repr_text(statement.as_bytes()),
            python::repr(&Value::List(exceptions.clone()))
        ))),
        _ => Ok(answer),
    }
}

/// The batches of the answer's rows: each field of `schema` the value of its column in the
/// answer's `dataSchema`, a field the statement read nothing of null.
fn rows(answer: &Value<'static>, schema: &Arc<Schema>) -> Vec<Result<RecordBatch, Raised>> {
    let Some(result) = answer.get("resultTable") else {
        return Vec::new(); // a statement answered with no table holds no row
    };
    let names: Vec<Option<&str>> = match result.get("dataSchema").and_then(|s| s.get("columnNames"))
    {
        Some(Value::List(names)) => names.iter().map(Value::as_str).collect(),
        _ => return vec![Err(Raised::value("a Pinot answer names no columns"))],
    };
    let places: Vec<Option<usize>> = schema
        .fields()
        .iter()
        .map(|field| names.iter().position(|n| *n == Some(field.name().as_str())))
        .collect();
    let Some(Value::List(rows)) = result.get("rows") else {
        return Vec::new();
    };
    rows.chunks(BATCH)
        .map(|rows| batch(schema, &places, rows))
        .collect()
}

fn refused(value: &Value, to: &str) -> Raised {
    Raised::new(
        "ArrowInvalid",
        format!("a Pinot value {} is not a {to}", python::repr(value)),
    )
}

enum Builder {
    Text(StringBuilder),
    Integer(Int64Builder),
    Double(Float64Builder),
    Boolean(BooleanBuilder),
    Timestamp(TimestampMicrosecondBuilder),
}

impl Builder {
    fn of(data_type: &DataType) -> Result<Self, Raised> {
        Ok(match data_type {
            DataType::Utf8 => Self::Text(StringBuilder::new()),
            DataType::Int64 => Self::Integer(Int64Builder::new()),
            DataType::Float64 => Self::Double(Float64Builder::new()),
            DataType::Boolean => Self::Boolean(BooleanBuilder::new()),
            DataType::Timestamp(TimeUnit::Microsecond, zone) => {
                Self::Timestamp(TimestampMicrosecondBuilder::new().with_timezone_opt(zone.clone()))
            }
            other => {
                return Err(Raised::new(
                    "TypeError",
                    format!("a Pinot value is made for no {other} field"),
                ))
            }
        })
    }

    fn null(&mut self) {
        match self {
            Self::Text(b) => b.append_null(),
            Self::Integer(b) => b.append_null(),
            Self::Double(b) => b.append_null(),
            Self::Boolean(b) => b.append_null(),
            Self::Timestamp(b) => b.append_null(),
        }
    }

    fn append(&mut self, value: &Value) -> Result<(), Raised> {
        if matches!(value, Value::Null) {
            self.null();
            return Ok(());
        }
        match self {
            Self::Text(b) => match value {
                Value::Str(text) => b.append_value(python::utf8(text)?),
                Value::Int(_) | Value::Big(_) | Value::Float(_) | Value::Bool(_) => {
                    b.append_value(python::utf8(&python::str_of(value))?);
                }
                _ => b.append_value(
                    String::from_utf8(dumps(value, Form::Plain)?).expect("JSON text is UTF-8"),
                ),
            },
            Self::Integer(b) => match value {
                Value::Int(i) => b.append_value(*i),
                _ => return Err(refused(value, "64-bit integer")),
            },
            Self::Double(b) => match value {
                Value::Float(f) => b.append_value(*f),
                Value::Int(i) => b.append_value(*i as f64),
                // A BIG_DECIMAL, and a double Pinot answers as text (NaN, Infinity).
                Value::Str(text) => b.append_value(python::float_of_text(text)?),
                _ => return Err(refused(value, "double")),
            },
            Self::Boolean(b) => match value {
                Value::Bool(v) => b.append_value(*v),
                _ => return Err(refused(value, "boolean")),
            },
            Self::Timestamp(b) => match value {
                // Pinot answers a timestamp as its UTC wall time, `YYYY-MM-DD HH:MM:SS.f`.
                Value::Str(text) => match std::str::from_utf8(text).ok().and_then(micros) {
                    Some(at) => b.append_value(at),
                    None => return Err(refused(value, "timestamp")),
                },
                _ => return Err(refused(value, "timestamp")),
            },
        }
        Ok(())
    }

    fn finish(&mut self) -> ArrayRef {
        match self {
            Self::Text(b) => Arc::new(b.finish()),
            Self::Integer(b) => Arc::new(b.finish()),
            Self::Double(b) => Arc::new(b.finish()),
            Self::Boolean(b) => Arc::new(b.finish()),
            Self::Timestamp(b) => Arc::new(b.finish()),
        }
    }
}

fn batch(
    schema: &Arc<Schema>,
    places: &[Option<usize>],
    rows: &[Value<'static>],
) -> Result<RecordBatch, Raised> {
    let mut builders = schema
        .fields()
        .iter()
        .map(|f| Builder::of(f.data_type()))
        .collect::<Result<Vec<_>, _>>()?;
    for row in rows {
        let Value::List(values) = row else {
            return Err(Raised::value("a Pinot row is a list of its values"));
        };
        for (at, builder) in builders.iter_mut().enumerate() {
            match places[at].map(|place| values.get(place)) {
                None => builder.null(),
                Some(Some(value)) => builder.append(value)?,
                Some(None) => return Err(Raised::value("a Pinot row is shorter than its columns")),
            }
        }
    }
    let arrays: Vec<ArrayRef> = builders.iter_mut().map(Builder::finish).collect();
    let options = RecordBatchOptions::new().with_row_count(Some(rows.len()));
    RecordBatch::try_new_with_options(schema.clone(), arrays, &options)
        .map_err(|e| Raised::new("ArrowInvalid", e.to_string()))
}
