// REQ-2491: a Neo4j graph, read live. Provisa's query compiler writes each read's statement (the
// table's Cypher as a subquery, the statement's filters, order and limit after it,
// provisa/neo4j/code_source.py) and gives it in the read's context with its parameters; this POSTs
// it as the API caller does (the transaction API's `{"statements": [...]}` envelope to
// /db/<database>/tx/commit), made again after a refusal that may pass, and reads each row's values
// into the columns of their names as the API caller's flattener reads them: text as `str`, an
// integer as `int`, a number as `float`, a boolean by its four words, a date by
// `date.fromisoformat` and a timestamp by `datetime.fromisoformat` (one with an offset as its UTC
// wall time), a json column's value as itself. A column a row does not hold is null. An answer
// with `errors` is a failed read, told as neo4j/refusal.py tells it (REQ-2087).
//
// Neo4j does not end a statement because its client has gone (REQ-1905): each statement carries a
// parameter of its own (neo4j/stop.py's MARK), and a read left before its answer finds the
// transaction holding that value and terminates it.

use std::sync::Arc;

use arrow::array::{
    ArrayRef, BooleanBuilder, Date32Builder, Float64Builder, Int64Builder, RecordBatch,
    RecordBatchOptions, StringBuilder, TimestampMicrosecondBuilder,
};
use arrow::datatypes::{DataType, Schema, TimeUnit};
use chrono::NaiveDate;
use hyper::body::Bytes;

use crate::body;
use crate::http::{Answer, Body, Client, Headers, Wording};
use crate::iso::{iso_date, iso_timestamp};
use crate::openapi::{self, Read};
use crate::python::{self, Raised};
use crate::rows::BATCH;
use crate::secret::{self, Asked};
use crate::value::{self, dumps, Form, Map, Value};

const JSON: &str = "application/json";
/// What finds the transaction a read's statement is in, and what ends it (neo4j/stop.py).
const FIND: &str = "SHOW TRANSACTIONS YIELD transactionId, parameters WHERE parameters.provisa_statement = $of RETURN transactionId";
const END: &str = "TERMINATE TRANSACTIONS $ids";
/// How long each request of a cancel may take (neo4j/stop.py's `_SECONDS`).
const CANCEL_LIMIT: std::time::Duration = std::time::Duration::from_secs(5);

/// How a column's values are read from a row (code_source._DECODINGS).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decoding {
    Text,
    Integer,
    Number,
    Boolean,
    Date,
    Timestamp,
    /// The value itself, as JSON.
    Json,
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
            "json" => Self::Json,
            other => return Err(format!("a Neo4j column is not read as {other:?}")),
        })
    }
}

/// The login the source holds, each part named as a declared secret read from Provisa at each call.
struct Auth {
    username: Username,
    password: String,
}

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
    url: String,
    auth: Option<Auth>,
    user_agent: String,
    tables: Vec<Table>,
}

fn text(value: &Value<'static>, name: &str) -> Result<String, String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or_else(|| format!("a Neo4j source's operations give its {name}"))
}

impl Source {
    /// The source the operations `value` give (code_source.operations).
    pub fn read(value: &Value<'static>) -> Result<Self, String> {
        let auth = match value.get("auth") {
            Some(Value::Null) => None,
            Some(auth) if auth.get("type").and_then(Value::as_str) == Some("basic") => {
                let held = auth
                    .get("password")
                    .ok_or("a Neo4j source's credential gives its password")?;
                let username = match auth.get("username") {
                    Some(held @ Value::Map(_)) => Username::Secret(text(held, "$secret")?),
                    _ => Username::Given(text(auth, "username")?),
                };
                Some(Auth {
                    username,
                    password: text(held, "$secret")?,
                })
            }
            Some(_) => return Err("a Neo4j source's credential is basic".into()),
            None => return Err("a Neo4j source's operations give its auth".into()),
        };
        let Some(Value::Map(tables)) = value.get("tables") else {
            return Err("a Neo4j source's operations give its tables".into());
        };
        let mut read = Vec::with_capacity(tables.len());
        for (name, table) in tables {
            let Some(Value::Map(columns)) = table.get("columns") else {
                return Err("a Neo4j table gives its columns".into());
            };
            let mut decoded = Vec::with_capacity(columns.len());
            for (column, decoding) in columns {
                let decoding = decoding
                    .as_str()
                    .ok_or("a Neo4j column's decoding is a name")?;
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
            url: text(value, "url")?,
            auth,
            user_agent: text(value, "user_agent")?,
            tables: read,
        })
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.tables.iter().any(|t| t.name == name)
    }

    /// What every request carries: the credential, read from Provisa now (a rotated one is the
    /// next call's).
    async fn headers(&self, asked: &Asked) -> Result<Headers, Raised> {
        let mut headers = Headers::default();
        if let Some(Auth { username, password }) = &self.auth {
            let username = match username {
                Username::Given(name) => name.clone(),
                Username::Secret(secret) => secret::get(secret, asked).await?,
            };
            let password = secret::get(password, asked).await?;
            headers.set("Authorization", body::basic(&username, &password));
        }
        Ok(headers)
    }

    /// The rows of the table `name`'s read: its statement and parameters the ones `context`
    /// gives, each row of the answer a row of `schema`.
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
        let given = |key: &str| {
            context.get(key).ok_or_else(|| {
                Raised::value(format!(
                    "{name}: a Neo4j read is given its compiled {key} in its context"
                ))
            })
        };
        let statement = given("statement")?
            .as_str()
            .ok_or_else(|| Raised::value(format!("{name}: a Neo4j read's statement is text")))?;
        let (Value::Map(parameters), Value::Map(mark)) = (given("parameters")?, given("mark")?)
        else {
            return Err(Raised::value(format!(
                "{name}: a Neo4j read's parameters and mark are maps"
            )));
        };
        let decodings = schema
            .fields()
            .iter()
            .map(|field| {
                table
                    .columns
                    .iter()
                    .find(|(column, _)| column == field.name())
                    .map(|(column, decoding)| (column.clone(), *decoding))
                    .ok_or_else(|| Raised::value(format!("{name} has no column {}", field.name())))
            })
            .collect::<Result<Vec<_>, _>>()?;
        let mut sent: Map<'static> = parameters.clone();
        for (key, value) in mark {
            value::set(&mut sent, key.clone(), value.clone());
        }
        let envelope = envelope(statement, sent);
        let headers = self.headers(asked).await?;
        let body = Body {
            content_type: JSON.into(),
            bytes: Bytes::from(dumps(&envelope, Form::Plain)?),
        };
        let mut pending = Pending {
            url: self.url.clone(),
            headers: headers.clone(),
            user_agent: self.user_agent.clone(),
            mark: mark.first().map(|(_, v)| v.clone()),
            answered: false,
        };
        let mut client = Client::new(openapi::LIMIT, Wording::Async, &self.user_agent);
        let no_params = Vec::new();
        let call = openapi::answered(
            &mut client,
            "POST",
            &self.url,
            &no_params,
            &headers,
            Some(&body),
            |answer| self.login_taken(answer),
        );
        let answer = match tokio::time::timeout(openapi::IN_ALL, call).await {
            Err(_) => return Err(self.out_of_time(name)), // `pending` ends the statement
            Ok(answer) => {
                pending.answered = true;
                answer?
            }
        };
        let answered = openapi::decoded(&answer)?;
        if let Some(Value::List(errors)) = answered.get("errors") {
            if !errors.is_empty() {
                return Err(Raised::value(query_failed(errors)));
            }
        }
        let mut batches = Vec::new();
        if let Some(Value::List(results)) = answered.get("results") {
            for result in results {
                let names: Vec<Option<&[u8]>> = match result.get("columns") {
                    Some(Value::List(names)) => names
                        .iter()
                        .map(|n| match n {
                            Value::Str(text) => Some(text.as_ref()),
                            _ => None,
                        })
                        .collect(),
                    _ => Vec::new(),
                };
                let rows: Vec<&Value> = match result.get("data") {
                    Some(Value::List(data)) => data.iter().collect(),
                    _ => Vec::new(),
                };
                for chunk in rows.chunks(BATCH) {
                    batches.push(batch(&schema, &decodings, &names, chunk));
                }
            }
        }
        Ok(Read {
            batches,
            warning: None,
        })
    }

    /// An answer refusing the login, told as neo4j/refusal.py's `login_refused` tells it (REQ-295):
    /// the source named, never the address or a part of the login.
    fn login_taken(&self, answer: &Answer) -> Result<(), Raised> {
        if answer.status != 401 {
            return Ok(());
        }
        let source = python::repr_text(self.source_id.as_bytes());
        Err(Raised::new(
            "Neo4jLoginRefused",
            if self.auth.is_some() {
                format!(
                    "Neo4j refused the login of source {source}: correct it in the source's settings"
                )
            } else {
                format!(
                    "the Neo4j of source {source} asks for a login and the source has none: \
                     add one in the source's settings"
                )
            },
        ))
    }

    fn out_of_time(&self, name: &str) -> Raised {
        Raised::new(
            "ApiCallError",
            format!(
                "API call to {} exceeded total_timeout={}.0s (source={}, table={}) -- \
                 response kept streaming without idling past a single connect/read op, \
                 so httpx's per-op timeout={}.0s never tripped",
                python::repr_text(crate::url::shown_address(&self.url).as_bytes()),
                openapi::IN_ALL.as_secs(),
                python::repr_text(self.source_id.as_bytes()),
                python::repr_text(name.as_bytes()),
                openapi::LIMIT.as_secs()
            ),
        )
    }
}

/// The transaction API's envelope of one statement and its parameters.
fn envelope(statement: &str, parameters: Map<'static>) -> Value<'static> {
    let one: Map<'static> = vec![
        (b"statement".as_slice().into(), Value::text(statement)),
        (b"parameters".as_slice().into(), Value::Map(parameters)),
    ];
    Value::Map(vec![(
        b"statements".as_slice().into(),
        Value::List(vec![Value::Map(one)]),
    )])
}

/// A read's statement in flight: ended in Neo4j when the read is left before its answer.
struct Pending {
    url: String,
    headers: Headers,
    user_agent: String,
    mark: Option<Value<'static>>,
    answered: bool,
}

impl Drop for Pending {
    fn drop(&mut self) {
        if self.answered {
            return;
        }
        let Some(mark) = self.mark.take() else {
            return;
        };
        let (url, headers, user_agent) = (
            self.url.clone(),
            self.headers.clone(),
            self.user_agent.clone(),
        );
        tokio::spawn(async move {
            // The read is gone: nothing waits on its cancel's answer, nor on its failure.
            let _ = terminate(&url, &headers, &user_agent, mark).await;
        });
    }
}

/// The first column of `statement`'s rows, its parameters `parameters`.
async fn first_column(
    client: &mut Client,
    url: &str,
    headers: &Headers,
    statement: &str,
    parameters: Map<'static>,
) -> Result<Vec<Value<'static>>, Raised> {
    let body = Body {
        content_type: JSON.into(),
        bytes: Bytes::from(dumps(&envelope(statement, parameters), Form::Plain)?),
    };
    let target = crate::url::Url::parse(url)?;
    let answer = client.request("POST", target, headers, Some(&body)).await?;
    answer.succeeded()?;
    let answered = value::parse(&answer.body)?.owned();
    if let Some(Value::List(errors)) = answered.get("errors") {
        if !errors.is_empty() {
            return Err(Raised::new(
                "RuntimeError",
                format!(
                    "neo4j could not cancel a statement: {}",
                    python::repr(&Value::List(errors.clone()))
                ),
            ));
        }
    }
    let mut found = Vec::new();
    if let Some(Value::List(results)) = answered.get("results") {
        if let Some(Value::List(data)) = results.first().and_then(|r| r.get("data")) {
            for entry in data {
                if let Some(Value::List(row)) = entry.get("row") {
                    if let Some(first) = row.first() {
                        found.push(first.clone());
                    }
                }
            }
        }
    }
    Ok(found)
}

/// End the transaction whose statement carries `mark`, if it is still running (stop.terminate).
async fn terminate(
    url: &str,
    headers: &Headers,
    user_agent: &str,
    mark: Value<'static>,
) -> Result<(), Raised> {
    let mut client = Client::new(CANCEL_LIMIT, Wording::Async, user_agent);
    let of: Map<'static> = vec![(b"of".as_slice().into(), mark)];
    let running = first_column(&mut client, url, headers, FIND, of).await?;
    if !running.is_empty() {
        let ids: Map<'static> = vec![(b"ids".as_slice().into(), Value::List(running))];
        first_column(&mut client, url, headers, END, ids).await?;
    }
    Ok(())
}

// -- what Neo4j's errors tell (neo4j/refusal.py) -----------------------------------------------------

/// What raises as Neo4j reads the statement, before a row: its message is told.
const OF_THE_STATEMENT: &str = "Neo.ClientError.Statement.SyntaxError";

/// Whether `code` is a Neo4j status code: `Neo.` and dotted words.
fn is_code(code: &str) -> bool {
    let Some(rest) = code.strip_prefix("Neo.") else {
        return false;
    };
    let word = |w: &str| !w.is_empty() && w.chars().all(|c| c.is_alphanumeric() || c == '_');
    rest.split('.').all(word)
}

fn told(error: &Value) -> String {
    let code = match error.get("code") {
        Some(Value::Str(code)) => std::str::from_utf8(code).ok(),
        _ => None,
    };
    let Some(code) = code.filter(|c| is_code(c)) else {
        return "the source refused the statement".into();
    };
    let message = if code == OF_THE_STATEMENT {
        error.get("message").map(python::str_of)
    } else {
        None
    };
    match message {
        Some(message) if !message.is_empty() => {
            let message = python::shown(&message);
            let first = message.lines().next().unwrap_or("");
            format!("{code}: {first}")
        }
        _ => code.to_owned(),
    }
}

/// The failure in Neo4j's `errors`: the code of each, and its message only when it is of the
/// statement itself, since any other can quote what a row holds.
fn query_failed(errors: &[Value]) -> String {
    let told: Vec<String> = errors.iter().map(told).collect();
    format!("neo4j query failed: {}", told.join("; "))
}

// -- a row's values -----------------------------------------------------------------------------------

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
                    format!("a Neo4j value is made for no {other} field"),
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

    /// `value`, a row's, read as `decoding` reads it (the flattener's `_extract_value`).
    /// A value `column`'s type does not hold is refused naming the column and the type.
    fn append(&mut self, value: &Value, column: &str, decoding: Decoding) -> Result<(), Raised> {
        if matches!(value, Value::Null) {
            self.null();
            return Ok(());
        }
        let mistyped = || Raised::new("TypeError", "a Neo4j value is made for another field");
        let refused = |kind| move |_| Raised::not_of_type(column, kind);
        match (self, decoding) {
            (Self::Text(b), Decoding::Json) => b.append_value(
                String::from_utf8(dumps(value, Form::Wire)?).expect("the wire's JSON is ASCII"),
            ),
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
                let text = python::str_of(value);
                let day = std::str::from_utf8(&text)
                    .ok()
                    .and_then(iso_date)
                    .ok_or_else(|| Raised::not_of_type(column, "date"))?;
                let epoch = NaiveDate::from_ymd_opt(1970, 1, 1).expect("the epoch is a date");
                let days = i32::try_from((day - epoch).num_days()).expect("a year has 4 digits");
                b.append_value(days);
            }
            (Self::Timestamp(b), Decoding::Timestamp) => {
                let text = python::str_of(value);
                let at = std::str::from_utf8(&text)
                    .ok()
                    .and_then(iso_timestamp)
                    .ok_or_else(|| Raised::not_of_type(column, "timestamp"))?;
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

/// A batch of `schema` from `rows`, each an entry of a result's `data`: each field the value of
/// the result's column of its name (`decodings`: each field's column and how it is read), the
/// last of a repeated name kept as a dict keeps it. The first value no column reads is raised, as
/// the flattener raises it, column by column of each row in turn.
fn batch(
    schema: &Arc<Schema>,
    decodings: &[(String, Decoding)],
    names: &[Option<&[u8]>],
    rows: &[&Value],
) -> Result<RecordBatch, Raised> {
    let mut builders = schema
        .fields()
        .iter()
        .map(|f| Builder::of(f.data_type()))
        .collect::<Result<Vec<_>, _>>()?;
    let places: Vec<Option<usize>> = decodings
        .iter()
        .map(|(column, _)| names.iter().rposition(|n| *n == Some(column.as_bytes())))
        .collect();
    for row in rows {
        let values: &[Value] = match row.get("row") {
            Some(Value::List(values)) => values,
            _ => &[],
        };
        for (at, builder) in builders.iter_mut().enumerate() {
            // dict(zip(columns, row)): a column past the row's values is not held.
            match places[at].and_then(|place| values.get(place)) {
                None => builder.null(),
                Some(value) => builder.append(value, &decodings[at].0, decodings[at].1)?,
            }
        }
    }
    let arrays: Vec<ArrayRef> = builders.iter_mut().map(Builder::finish).collect();
    let options = RecordBatchOptions::new().with_row_count(Some(rows.len()));
    RecordBatch::try_new_with_options(schema.clone(), arrays, &options)
        .map_err(|e| Raised::new("ArrowInvalid", e.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn error(code: &str, message: &str) -> Value<'static> {
        Value::Map(vec![
            (b"code".as_slice().into(), Value::text(code)),
            (b"message".as_slice().into(), Value::text(message)),
        ])
    }

    #[test]
    fn a_syntax_error_is_told_with_its_first_line_and_another_by_its_code() {
        let errors = [
            error(
                "Neo.ClientError.Statement.SyntaxError",
                "Invalid input 'X'\n  \"MATCH X\"",
            ),
            error(
                "Neo.ClientError.Statement.ArgumentError",
                "row 7 holds 'secret'",
            ),
            error("not a code", "x"),
        ];
        assert_eq!(
            query_failed(&errors),
            "neo4j query failed: Neo.ClientError.Statement.SyntaxError: Invalid input 'X'; \
             Neo.ClientError.Statement.ArgumentError; the source refused the statement"
        );
    }

    #[test]
    fn a_code_is_neo_and_dotted_words() {
        assert!(is_code("Neo.ClientError.Statement.SyntaxError"));
        assert!(!is_code("Neo."));
        assert!(!is_code("Neo.Client Error"));
        assert!(!is_code("Other.Code"));
    }
}
