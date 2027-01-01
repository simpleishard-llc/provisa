// REQ-2491: a SPARQL endpoint, read live. Provisa's query compiler writes each read's query (the
// table's SELECT with the statement's filters, order and limit pushed into it,
// provisa/sparql/code_source.py) and gives it in the read's context; this POSTs it as the API
// caller does (SPARQL 1.1 Protocol, the query form-encoded, the results asked for as JSON), made
// again after a refusal that may pass, and reads each binding's value into the column of its
// variable as the API caller's flattener reads it: text as `str`, an integer as `int`, a number
// as `float`, a boolean by its four words, a date by `date.fromisoformat` and a timestamp by
// `datetime.fromisoformat`, one with an offset as its UTC wall time. An unbound variable is null.

use std::sync::Arc;

use arrow::array::{
    ArrayRef, BooleanBuilder, Date32Builder, Float64Builder, Int64Builder, RecordBatch,
    RecordBatchOptions, StringBuilder, TimestampMicrosecondBuilder,
};
use arrow::datatypes::{DataType, Schema, TimeUnit};
use chrono::NaiveDate;
use hyper::body::Bytes;

use crate::body;
use crate::http::{Body, Client, Headers, Wording};
use crate::isoformat;
use crate::openapi::{self, Read};
use crate::python::{self, Raised};
use crate::rows::BATCH;
use crate::secret::{self, Asked};
use crate::value::Value;

/// The results format a table is read in (sparql_headers): an endpoint's default is its own.
const RESULTS: &str = "application/sparql-results+json";
const FORM: &str = "application/x-www-form-urlencoded";

/// How a column's values are read from a binding (code_source._DECODINGS).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decoding {
    Text,
    Integer,
    Number,
    Boolean,
    Date,
    Timestamp,
}

impl Decoding {
    fn named(name: &str) -> Result<Self, String> {
        Ok(match name {
            "text" => Self::Text,
            "integer" => Self::Integer,
            "number" => Self::Number,
            "boolean" => Self::Boolean,
            "date" => Self::Date,
            "timestamp" => Self::Timestamp,
            other => return Err(format!("a SPARQL column is not read as {other:?}")),
        })
    }
}

/// The credential the source declares, its secret read from Provisa at each call.
enum Auth {
    Bearer {
        token: String,
    },
    Basic {
        username: Username,
        password: String,
    },
}

/// A username as entered, or the declared secret it is read from at each call.
enum Username {
    Given(String),
    Secret(String),
}

struct Table {
    name: String,
    columns: Vec<(String, Decoding)>,
}

pub struct Source {
    source_id: String,
    endpoint: String,
    auth: Option<Auth>,
    user_agent: String,
    tables: Vec<Table>,
}

fn text(value: &Value<'static>, name: &str) -> Result<String, String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or_else(|| format!("a SPARQL source's operations give its {name}"))
}

fn secret_name(value: &Value<'static>, name: &str) -> Result<String, String> {
    let held = value
        .get(name)
        .ok_or_else(|| format!("a SPARQL source's credential gives its {name}"))?;
    text(held, "$secret")
}

impl Source {
    /// The source the operations `value` give (code_source.operations).
    pub fn read(value: &Value<'static>) -> Result<Self, String> {
        let auth = match value.get("auth") {
            Some(Value::Null) => None,
            Some(auth) => Some(match auth.get("type").and_then(Value::as_str) {
                Some("bearer") => Auth::Bearer {
                    token: secret_name(auth, "token")?,
                },
                Some("basic") => Auth::Basic {
                    username: match auth.get("username") {
                        Some(Value::Map(_)) => Username::Secret(secret_name(auth, "username")?),
                        _ => Username::Given(text(auth, "username")?),
                    },
                    password: secret_name(auth, "password")?,
                },
                _ => return Err("a SPARQL source's credential is bearer or basic".into()),
            }),
            None => return Err("a SPARQL source's operations give its auth".into()),
        };
        let Some(Value::Map(tables)) = value.get("tables") else {
            return Err("a SPARQL source's operations give its tables".into());
        };
        let mut read = Vec::with_capacity(tables.len());
        for (name, table) in tables {
            let Some(Value::Map(columns)) = table.get("columns") else {
                return Err("a SPARQL table gives its columns".into());
            };
            let mut decoded = Vec::with_capacity(columns.len());
            for (column, decoding) in columns {
                let decoding = decoding
                    .as_str()
                    .ok_or("a SPARQL column's decoding is a name")?;
                decoded.push((
                    String::from_utf8_lossy(column).into_owned(),
                    Decoding::named(decoding)?,
                ));
            }
            read.push(Table {
                name: String::from_utf8_lossy(name).into_owned(),
                columns: decoded,
            });
        }
        Ok(Self {
            source_id: text(value, "source_id")?,
            endpoint: text(value, "endpoint")?,
            auth,
            user_agent: text(value, "user_agent")?,
            tables: read,
        })
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.tables.iter().any(|t| t.name == name)
    }

    /// What every request carries: the results format asked for, and the credential, read from
    /// Provisa now (a rotated one is the next call's).
    async fn headers(&self, asked: &Asked) -> Result<Headers, Raised> {
        let mut headers = Headers::default();
        headers.set("Accept", RESULTS);
        match &self.auth {
            None => {}
            Some(Auth::Bearer { token }) => {
                let token = secret::get(token, asked).await?;
                headers.set("Authorization", format!("Bearer {token}"));
            }
            Some(Auth::Basic { username, password }) => {
                let username = match username {
                    Username::Given(name) => name.clone(),
                    Username::Secret(secret) => secret::get(secret, asked).await?,
                };
                let password = secret::get(password, asked).await?;
                headers.set("Authorization", body::basic(&username, &password));
            }
        }
        Ok(headers)
    }

    /// The rows of the table `name`'s read: its query the one `context` gives, each binding a row
    /// of `schema`.
    pub async fn table(
        &self,
        name: &str,
        context: &Value<'static>,
        schema: Arc<Schema>,
        asked: &Asked,
    ) -> Result<Read, Raised> {
        let table = self.tables.iter().find(|t| t.name == name).ok_or_else(|| {
            Raised::new("LookupError", format!("the code has no function {name}"))
        })?;
        let query = context
            .get("query")
            .and_then(Value::as_str)
            .ok_or_else(|| {
                Raised::value(format!(
                    "{name}: a SPARQL read is given its compiled query in its context"
                ))
            })?;
        let fields = schema
            .fields()
            .iter()
            .map(|field| {
                table
                    .columns
                    .iter()
                    .position(|(column, _)| column == field.name())
                    .ok_or_else(|| Raised::value(format!("{name} has no column {}", field.name())))
            })
            .collect::<Result<Vec<_>, _>>()?;
        let headers = self.headers(asked).await?;
        let body = Body {
            content_type: FORM.into(),
            bytes: Bytes::from(body::form(&vec![("query".to_owned(), query.to_owned())])),
        };
        let mut client = Client::new(openapi::LIMIT, Wording::Async, &self.user_agent);
        let no_params = Vec::new();
        let call = openapi::answered(
            &mut client,
            "POST",
            &self.endpoint,
            &no_params,
            &headers,
            Some(&body),
            |_| Ok(()),
        );
        let answer = tokio::time::timeout(openapi::IN_ALL, call)
            .await
            .map_err(|_| {
                Raised::new(
                    "ApiCallError",
                    format!(
                        "API call to {} exceeded total_timeout={}.0s (source={}, table={}) -- \
                         response kept streaming without idling past a single connect/read op, \
                         so httpx's per-op timeout={}.0s never tripped",
                        python::repr_text(crate::url::shown_address(&self.endpoint).as_bytes()),
                        openapi::IN_ALL.as_secs(),
                        python::repr_text(self.source_id.as_bytes()),
                        python::repr_text(name.as_bytes()),
                        openapi::LIMIT.as_secs()
                    ),
                )
            })??;
        let results = openapi::decoded(&answer)?;
        let bindings = match results.get("results").and_then(|r| r.get("bindings")) {
            Some(Value::List(bindings)) => &bindings[..],
            _ => &[],
        };
        let mut batches = Vec::new();
        for rows in bindings.chunks(BATCH) {
            batches.push(batch(&schema, &table.columns, &fields, rows)?);
        }
        Ok(Read {
            batches: batches.into_iter().map(Ok).collect(),
            warning: None,
        })
    }
}

// -- a binding's values ---------------------------------------------------------------------------

enum Builder {
    Text(StringBuilder),
    Integer(Int64Builder),
    Number(Float64Builder),
    Boolean(BooleanBuilder),
    Date(Date32Builder),
    Timestamp(TimestampMicrosecondBuilder),
}

impl Builder {
    fn of(data_type: &DataType) -> Result<Self, Raised> {
        Ok(match data_type {
            DataType::Utf8 => Self::Text(StringBuilder::new()),
            DataType::Int64 => Self::Integer(Int64Builder::new()),
            DataType::Float64 => Self::Number(Float64Builder::new()),
            DataType::Boolean => Self::Boolean(BooleanBuilder::new()),
            DataType::Date32 => Self::Date(Date32Builder::new()),
            DataType::Timestamp(TimeUnit::Microsecond, zone) => {
                Self::Timestamp(TimestampMicrosecondBuilder::new().with_timezone_opt(zone.clone()))
            }
            other => {
                return Err(Raised::new(
                    "TypeError",
                    format!("a SPARQL value is made for no {other} field"),
                ))
            }
        })
    }

    fn null(&mut self) {
        match self {
            Self::Text(b) => b.append_null(),
            Self::Integer(b) => b.append_null(),
            Self::Number(b) => b.append_null(),
            Self::Boolean(b) => b.append_null(),
            Self::Date(b) => b.append_null(),
            Self::Timestamp(b) => b.append_null(),
        }
    }

    /// `value`, a binding's, read as `decoding` reads it (the flattener's `_extract_value`).
    /// A value `column`'s type does not hold is refused naming the column and the type.
    fn append(&mut self, value: &Value, column: &str, decoding: Decoding) -> Result<(), Raised> {
        if matches!(value, Value::Null) {
            self.null();
            return Ok(());
        }
        let mistyped = || Raised::new("TypeError", "a SPARQL value is made for another field");
        let refused = |kind| move |_| Raised::not_of_type(column, kind);
        match (self, decoding) {
            (Self::Text(b), Decoding::Text) => {
                b.append_value(python::utf8(&python::str_of(value))?)
            }
            (Self::Integer(b), Decoding::Integer) => {
                match python::int_of(value).map_err(refused("integer"))? {
                    Value::Int(i) => b.append_value(i),
                    _ => {
                        return Err(Raised::new(
                            "OverflowError",
                            "Python int too large to convert to C long",
                        ))
                    }
                }
            }
            (Self::Number(b), Decoding::Number) => {
                b.append_value(python::float_of(value).map_err(refused("number"))?)
            }
            (Self::Boolean(b), Decoding::Boolean) => {
                b.append_value(python::bool_of(value).map_err(refused("boolean"))?)
            }
            (Self::Date(b), Decoding::Date) => {
                let day = isoformat::date(&python::str_of(value)).map_err(refused("date"))?;
                let epoch = NaiveDate::from_ymd_opt(1970, 1, 1).expect("the epoch is a date");
                let days = i32::try_from((day - epoch).num_days()).expect("a year has 4 digits");
                b.append_value(days);
            }
            (Self::Timestamp(b), Decoding::Timestamp) => {
                let at = isoformat::utc_timestamp(&python::str_of(value))
                    .map_err(refused("timestamp"))?;
                b.append_value(at.and_utc().timestamp_micros());
            }
            _ => return Err(mistyped()),
        }
        Ok(())
    }

    fn finish(&mut self) -> ArrayRef {
        match self {
            Self::Text(b) => Arc::new(b.finish()),
            Self::Integer(b) => Arc::new(b.finish()),
            Self::Number(b) => Arc::new(b.finish()),
            Self::Boolean(b) => Arc::new(b.finish()),
            Self::Date(b) => Arc::new(b.finish()),
            Self::Timestamp(b) => Arc::new(b.finish()),
        }
    }
}

/// A binding's term as the API caller's normalizer reads it: a term's `value`, or the binding
/// as it is where it is no term.
fn term_value<'v, 'a>(term: &'v Value<'a>) -> &'v Value<'a> {
    const UNBOUND: &Value<'static> = &Value::Null;
    match (term, term.get("value")) {
        (Value::Map(_), Some(value)) => value,
        (Value::Map(_), None) => UNBOUND, // `term.get("value")`: a term with no value is None
        (other, _) => other,
    }
}

/// A batch of `schema` from `rows`, each a binding: each field the value of its variable
/// (`fields`: the column of each field), read as its column reads it. The first value no column
/// reads is raised, as the flattener raises it, column by column of each row in turn.
fn batch(
    schema: &Arc<Schema>,
    columns: &[(String, Decoding)],
    fields: &[usize],
    rows: &[Value<'_>],
) -> Result<RecordBatch, Raised> {
    let mut builders = schema
        .fields()
        .iter()
        .map(|f| Builder::of(f.data_type()))
        .collect::<Result<Vec<_>, _>>()?;
    let mut order: Vec<usize> = (0..fields.len()).collect();
    order.sort_by_key(|at| fields[*at]);
    for row in rows {
        for &at in &order {
            let (variable, decoding) = &columns[fields[at]];
            match row.get(variable) {
                None => builders[at].null(),
                Some(term) => builders[at].append(term_value(term), variable, *decoding)?,
            }
        }
    }
    let arrays: Vec<ArrayRef> = builders.iter_mut().map(Builder::finish).collect();
    let options = RecordBatchOptions::new().with_row_count(Some(rows.len()));
    RecordBatch::try_new_with_options(schema.clone(), arrays, &options)
        .map_err(|e| Raised::new("ArrowInvalid", e.to_string()))
}
