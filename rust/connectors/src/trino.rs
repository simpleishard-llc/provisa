// REQ-2486: a remote Trino or Presto coordinator, read live. Provisa's query compiler writes each
// read's statement in Trino's dialect (provisa/trino_source/code_source.py) and gives it in the
// read's context; this reads it as Trino's client protocol serves it: the statement POSTed to
// /v1/statement, then each page its nextUri names, until an answer names none. Each page's rows
// are sent as they come, typed as the call's schema types them. A call cancelled before its last
// page cancels the query on the coordinator (a DELETE of its nextUri). With a password, a page
// named at another address is not read: the query is cancelled at the coordinator's own.

use std::sync::Arc;
use std::time::Duration;

use arrow::array::{
    ArrayRef, BooleanBuilder, Date32Builder, Float64Builder, Int64Builder, RecordBatch,
    RecordBatchOptions, StringBuilder, TimestampMicrosecondBuilder,
};
use arrow::datatypes::{DataType, Schema, TimeUnit};
use chrono::{NaiveDate, NaiveDateTime};
use hyper::body::Bytes;
use tokio::sync::mpsc;

use crate::http::{Body, Client, Headers, Wording};
use crate::python::{self, Raised};
use crate::rows::BATCH;
use crate::secret::{self, Asked};
use crate::url::Url;
use crate::value::{self, dumps, Form, Value};

/// How long one request to the coordinator may take (a page waits on the query: Trino answers
/// a page within about a second, so this bounds a coordinator that stopped answering).
const LIMIT: Duration = Duration::from_secs(300);
/// The statuses a coordinator asks to be asked again on, and how many times it is.
const RETRIED: [u16; 4] = [429, 502, 503, 504];
const ATTEMPTS: u32 = 5;
/// The first wait before a request is made again; each next one is twice as long.
const FIRST_WAIT: Duration = Duration::from_millis(100);
/// How many pages wait to be sent before the next is asked for.
const WAITING: usize = 1;

/// How a column's values are read from Trino's answer (code_source.decoding), or Druid's
/// (druid.rs, provisa/druid/code_source.py).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decoding {
    Text,
    Integer,
    Double,
    Decimal,
    Boolean,
    Date,
    Timestamp,
    /// A json value: Trino answers its JSON text.
    JsonText,
    /// An array, map or row: Trino answers it as JSON.
    Json,
    /// REQ-2491: a Druid time: ISO 8601 in UTC (`YYYY-MM-DDTHH:MM:SS.fffZ`).
    Instant,
    /// REQ-2491: a Druid text, or a multi-value dimension's list: text kept as it is, a list as
    /// `json.dumps` writes it.
    Dumped,
}

impl Decoding {
    fn named(name: &str) -> Result<Self, String> {
        Ok(match name {
            "text" => Self::Text,
            "integer" => Self::Integer,
            "double" => Self::Double,
            "decimal" => Self::Decimal,
            "boolean" => Self::Boolean,
            "date" => Self::Date,
            "timestamp" => Self::Timestamp,
            "json_text" => Self::JsonText,
            "json" => Self::Json,
            other => return Err(format!("a Trino column is not read as {other:?}")),
        })
    }
}

struct Table {
    name: String,
    columns: Vec<(String, Decoding)>,
}

pub struct Source {
    server: String,
    catalog: String,
    user: String,
    /// The declared secret the password is read from; None: the coordinator asks for none.
    password: Option<String>,
    user_agent: String,
    tables: Vec<Table>,
}

fn text(value: &Value<'static>, name: &str) -> Result<String, String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or_else(|| format!("a Trino source's operations give its {name}"))
}

impl Source {
    /// The source the operations `value` give (code_source.operations).
    pub fn read(value: &Value<'static>) -> Result<Self, String> {
        let password = match value.get("password") {
            Some(Value::Null) => None,
            Some(held) => Some(text(held, "$secret")?),
            None => return Err("a Trino source's operations give its password".into()),
        };
        let Some(Value::Map(tables)) = value.get("tables") else {
            return Err("a Trino source's operations give its tables".into());
        };
        let mut read = Vec::with_capacity(tables.len());
        for (name, table) in tables {
            let Some(Value::Map(columns)) = table.get("columns") else {
                return Err("a Trino table gives its columns".into());
            };
            let mut decoded = Vec::with_capacity(columns.len());
            for (column, decoding) in columns {
                let decoding = decoding
                    .as_str()
                    .ok_or("a Trino column's decoding is a name")?;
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
            server: text(value, "server")?,
            catalog: text(value, "catalog")?,
            user: text(value, "user")?,
            password,
            user_agent: text(value, "user_agent")?,
            tables: read,
        })
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.tables.iter().any(|t| t.name == name)
    }

    /// What every request carries: the user, the catalog, and the password, read from Provisa
    /// now (a rotated one is the next call's).
    async fn headers(&self, asked: &Asked) -> Result<Headers, Raised> {
        let mut headers = Headers::default();
        headers.set("X-Trino-User", self.user.clone());
        headers.set("X-Trino-Source", "provisa");
        headers.set("X-Trino-Catalog", self.catalog.clone());
        if let Some(name) = &self.password {
            let password = secret::get(name, asked).await?;
            headers.set("Authorization", crate::body::basic(&self.user, &password));
        }
        Ok(headers)
    }

    /// The pages of the table `name`'s read: its statement the one `context` gives, each page's
    /// rows a batch of `schema`, received as the coordinator answers them. Dropping the receiver
    /// cancels the query.
    pub async fn pages(
        &self,
        name: &str,
        context: &Value<'static>,
        schema: Arc<Schema>,
        asked: &Asked,
    ) -> Result<mpsc::Receiver<Result<RecordBatch, Raised>>, Raised> {
        let table = self.tables.iter().find(|t| t.name == name).ok_or_else(|| {
            Raised::new("LookupError", format!("the code has no function {name}"))
        })?;
        let statement = context
            .get("statement")
            .and_then(Value::as_str)
            .ok_or_else(|| {
                Raised::value(format!(
                    "{name}: a Trino read is given its compiled statement in its context"
                ))
            })?
            .to_owned();
        let decodings = schema
            .fields()
            .iter()
            .map(|field| {
                table
                    .columns
                    .iter()
                    .find(|(column, _)| column == field.name())
                    .map(|(_, decoding)| *decoding)
                    .ok_or_else(|| Raised::value(format!("{name} has no column {}", field.name())))
            })
            .collect::<Result<Vec<_>, _>>()?;
        let start = Url::parse(&format!(
            "{}/v1/statement",
            self.server.trim_end_matches('/')
        ))?;
        let query = Query {
            client: Client::new(LIMIT, Wording::Async, &self.user_agent),
            user_agent: self.user_agent.clone(),
            headers: self.headers(asked).await?,
            schema,
            decodings,
            start: start.clone(),
            next: None,
        };
        let (sent, received) = mpsc::channel(WAITING);
        tokio::spawn(query.run(start, statement, sent));
        Ok(received)
    }
}

/// One query in flight: the page it waits for next, cancelled on the coordinator when it is
/// dropped before its last page.
struct Query {
    client: Client,
    user_agent: String,
    headers: Headers,
    schema: Arc<Schema>,
    decodings: Vec<Decoding>,
    /// Where its statement is posted: the coordinator's own address.
    start: Url,
    next: Option<Url>,
}

impl Drop for Query {
    fn drop(&mut self) {
        let Some(next) = self.next.take() else {
            return;
        };
        let (headers, user_agent) = (self.headers.clone(), self.user_agent.clone());
        tokio::spawn(async move {
            let mut client = Client::new(LIMIT, Wording::Async, &user_agent);
            // The query's end on the coordinator: nothing waits on its answer.
            let _ = client.request("DELETE", next, &headers, None).await;
        });
    }
}

impl Query {
    async fn run(
        mut self,
        start: Url,
        statement: String,
        sent: mpsc::Sender<Result<RecordBatch, Raised>>,
    ) {
        let body = Body {
            content_type: "text/plain; charset=utf-8".into(),
            bytes: Bytes::from(statement.into_bytes()),
        };
        let mut asked = tokio::select! {
            asked = self.ask("POST", start, Some(&body)) => asked,
            () = sent.closed() => return, // the call is gone before the statement was taken
        };
        loop {
            let page = match asked {
                Ok(page) => page,
                Err(raised) => {
                    let _ = sent.send(Err(raised)).await;
                    return;
                }
            };
            let read = self.page(&page);
            let next = page.get("nextUri").and_then(Value::as_str);
            let next = match next.map(Url::parse).transpose() {
                Ok(next) => next,
                Err(raised) => {
                    self.next = None; // it names no address to end the query at
                    let _ = sent.send(Err(raised)).await;
                    return;
                }
            };
            if let Some(elsewhere) = next.as_ref().filter(|url| !self.followed(url)) {
                // The query is ended at the coordinator's own address: the other is sent nothing.
                self.next = Some(self.start.at_own_server(elsewhere));
                let _ = sent.send(Err(self.refusal(elsewhere))).await;
                return;
            }
            self.next.clone_from(&next);
            for batch in read {
                let failed = batch.is_err();
                if sent.send(batch).await.is_err() || failed {
                    return; // the call is gone, or this page failed: the query is cancelled
                }
            }
            let Some(url) = next else {
                return;
            };
            // A call cancelled while its next page is awaited cancels the query at once.
            asked = tokio::select! {
                asked = self.ask("GET", url, None) => asked,
                () = sent.closed() => return,
            };
        }
    }

    /// Whether the page at `next` is read: the password goes with every request, so with one it is
    /// only at the coordinator's own address.
    fn followed(&self, next: &Url) -> bool {
        !self.headers.has("Authorization") || self.start.same_server(next)
    }

    /// The refusal of the page at `next`. Its server alone is shown: the page's path holds the
    /// query's slug, which lets whoever has it read the query's result.
    fn refusal(&self, next: &Url) -> Raised {
        Raised::new(
            "NextPageRefused",
            format!(
                "the Trino source at {} names its next page at another address, {}, which is not \
                 followed; behind a proxy, a coordinator names its own with \
                 http-server.process-forwarded=true",
                self.start.server(),
                next.server()
            ),
        )
    }

    /// One request of the query, asked again while the coordinator says it is busy; its answer
    /// read, a failure of the query raised with Trino's words.
    async fn ask(
        &mut self,
        method: &str,
        url: Url,
        body: Option<&Body>,
    ) -> Result<Value<'static>, Raised> {
        let mut wait = FIRST_WAIT;
        let mut attempt = 1;
        let answer = loop {
            let answer = self
                .client
                .request(method, url.clone(), &self.headers, body)
                .await?;
            if !RETRIED.contains(&answer.status) || attempt == ATTEMPTS {
                break answer;
            }
            tokio::time::sleep(wait).await;
            wait *= 2;
            attempt += 1;
        };
        answer.succeeded()?;
        let page = value::parse(&answer.body)?.owned();
        if let Some(error) = page.get("error") {
            self.next = None; // a failed query has ended on the coordinator
            let words = (
                error.get("errorName").and_then(Value::as_str),
                error.get("message").and_then(Value::as_str),
            );
            let said = match words {
                (Some(named), Some(message)) => format!("{named}: {message}"),
                _ => python::repr(error),
            };
            return Err(Raised::new("TrinoQueryError", said));
        }
        Ok(page)
    }

    /// The batches of one page's rows.
    fn page(&self, page: &Value<'static>) -> Vec<Result<RecordBatch, Raised>> {
        let Some(Value::List(rows)) = page.get("data") else {
            return Vec::new();
        };
        let places = match places(page, &self.schema) {
            Ok(places) => places,
            Err(raised) => return vec![Err(raised)],
        };
        rows.chunks(BATCH)
            .map(|rows| batch(&self.schema, &self.decodings, &places, rows, "Trino"))
            .collect()
    }
}

/// Where each field of `schema` is in a page's rows: its column of the answer's `columns`, None
/// where the statement read none of it.
fn places(page: &Value<'static>, schema: &Schema) -> Result<Vec<Option<usize>>, Raised> {
    let Some(Value::List(columns)) = page.get("columns") else {
        return Err(Raised::value("a Trino page of rows names no columns"));
    };
    let names: Vec<Option<&str>> = columns
        .iter()
        .map(|c| c.get("name").and_then(Value::as_str))
        .collect();
    Ok(schema
        .fields()
        .iter()
        .map(|field| names.iter().position(|n| *n == Some(field.name().as_str())))
        .collect())
}

fn refused(value: &Value, to: &str, said: &str) -> Raised {
    Raised::new(
        "ArrowInvalid",
        format!("a {said} value {} is not a {to}", python::repr(value)),
    )
}

/// Micros since the epoch of Trino's `YYYY-MM-DD HH:MM:SS[.fraction]`, a UTC wall time.
pub(crate) fn micros(written: &str) -> Option<i64> {
    let (whole, fraction) = written.split_once('.').unwrap_or((written, ""));
    let stamp = NaiveDateTime::parse_from_str(whole, "%Y-%m-%d %H:%M:%S").ok()?;
    if !fraction.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let mut digits = fraction.as_bytes()[..fraction.len().min(6)].to_vec();
    digits.resize(6, b'0');
    let part: i64 = std::str::from_utf8(&digits).ok()?.parse().ok()?;
    stamp
        .and_utc()
        .timestamp()
        .checked_mul(1_000_000)?
        .checked_add(part)
}

/// Micros since the epoch of Druid's `YYYY-MM-DDTHH:MM:SS[.fraction]Z`, a UTC instant.
fn instant(written: &str) -> Option<i64> {
    let (day, time) = written.strip_suffix('Z')?.split_once('T')?;
    micros(&format!("{day} {time}"))
}

fn days(written: &str) -> Option<i32> {
    let day = NaiveDate::parse_from_str(written, "%Y-%m-%d").ok()?;
    let epoch = NaiveDate::from_ymd_opt(1970, 1, 1)?;
    i32::try_from((day - epoch).num_days()).ok()
}

enum Builder {
    Text(StringBuilder),
    Integer(Int64Builder),
    Double(Float64Builder),
    Boolean(BooleanBuilder),
    Date(Date32Builder),
    Timestamp(TimestampMicrosecondBuilder),
}

impl Builder {
    fn of(data_type: &DataType, said: &str) -> Result<Self, Raised> {
        Ok(match data_type {
            DataType::Utf8 => Self::Text(StringBuilder::new()),
            DataType::Int64 => Self::Integer(Int64Builder::new()),
            DataType::Float64 => Self::Double(Float64Builder::new()),
            DataType::Boolean => Self::Boolean(BooleanBuilder::new()),
            DataType::Date32 => Self::Date(Date32Builder::new()),
            DataType::Timestamp(TimeUnit::Microsecond, zone) => {
                Self::Timestamp(TimestampMicrosecondBuilder::new().with_timezone_opt(zone.clone()))
            }
            other => {
                return Err(Raised::new(
                    "TypeError",
                    format!("a {said} value is made for no {other} field"),
                ))
            }
        })
    }

    fn append(&mut self, value: &Value, decoding: Decoding, said: &str) -> Result<(), Raised> {
        if matches!(value, Value::Null) {
            match self {
                Self::Text(b) => b.append_null(),
                Self::Integer(b) => b.append_null(),
                Self::Double(b) => b.append_null(),
                Self::Boolean(b) => b.append_null(),
                Self::Date(b) => b.append_null(),
                Self::Timestamp(b) => b.append_null(),
            }
            return Ok(());
        }
        match self {
            Self::Text(b) => match (decoding, value) {
                (Decoding::Json, _) => b.append_value(
                    String::from_utf8(dumps(value, Form::Wire)?).expect("the wire's JSON is ASCII"),
                ),
                (Decoding::Dumped, Value::List(_) | Value::Map(_)) => {
                    b.append_value(python::utf8(&dumps(value, Form::Plain)?)?);
                }
                (_, Value::Str(text)) => b.append_value(python::utf8(text)?),
                (_, Value::Int(_) | Value::Big(_) | Value::Float(_) | Value::Bool(_)) => {
                    b.append_value(python::utf8(&python::str_of(value))?);
                }
                _ => return Err(refused(value, "text", said)),
            },
            Self::Integer(b) => match value {
                Value::Int(i) => b.append_value(*i),
                _ => return Err(refused(value, "64-bit integer", said)),
            },
            Self::Double(b) => match value {
                Value::Float(f) => b.append_value(*f),
                Value::Int(i) => b.append_value(*i as f64),
                Value::Str(text) => b.append_value(python::float_of_text(text)?),
                _ => return Err(refused(value, "double", said)),
            },
            Self::Boolean(b) => match value {
                Value::Bool(v) => b.append_value(*v),
                _ => return Err(refused(value, "boolean", said)),
            },
            Self::Date(b) => match value.as_str().and_then(days) {
                Some(day) => b.append_value(day),
                None => return Err(refused(value, "date", said)),
            },
            Self::Timestamp(b) => {
                let read = if decoding == Decoding::Instant {
                    instant
                } else {
                    micros
                };
                match value.as_str().and_then(read) {
                    Some(at) => b.append_value(at),
                    None => return Err(refused(value, "timestamp", said)),
                }
            }
        }
        Ok(())
    }

    fn null(&mut self) {
        self.append(&Value::Null, Decoding::Text, "")
            .expect("every field takes a null");
    }

    fn finish(&mut self) -> ArrayRef {
        match self {
            Self::Text(b) => Arc::new(b.finish()),
            Self::Integer(b) => Arc::new(b.finish()),
            Self::Double(b) => Arc::new(b.finish()),
            Self::Boolean(b) => Arc::new(b.finish()),
            Self::Date(b) => Arc::new(b.finish()),
            Self::Timestamp(b) => Arc::new(b.finish()),
        }
    }
}

/// A batch of `schema` from `rows` of a page: each field the value of its column, a field the
/// statement read nothing of null. `said`: whose answer the rows are, as a failure names it.
pub(crate) fn batch(
    schema: &Arc<Schema>,
    decodings: &[Decoding],
    places: &[Option<usize>],
    rows: &[Value<'static>],
    said: &str,
) -> Result<RecordBatch, Raised> {
    let mut builders = schema
        .fields()
        .iter()
        .map(|f| Builder::of(f.data_type(), said))
        .collect::<Result<Vec<_>, _>>()?;
    for row in rows {
        let Value::List(values) = row else {
            return Err(Raised::value(format!("a {said} row is a list of its values")));
        };
        for (at, builder) in builders.iter_mut().enumerate() {
            match places[at].map(|place| values.get(place)) {
                None => builder.null(),
                Some(Some(value)) => builder.append(value, decodings[at], said)?,
                Some(None) => {
                    return Err(Raised::value(format!(
                        "a {said} row is shorter than its columns"
                    )))
                }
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

    #[test]
    fn a_wall_time_is_read_to_the_microsecond() {
        assert_eq!(micros("1970-01-01 00:00:01.5"), Some(1_500_000));
        assert_eq!(micros("2024-02-29 12:00:00"), Some(1_709_208_000_000_000));
        // Past six digits (a timestamp(9)), the rest is cut.
        assert_eq!(micros("1970-01-01 00:00:00.123456789"), Some(123_456));
        assert_eq!(micros("2024-02-29T12:00:00"), None);
    }

    #[test]
    fn a_druid_instant_is_read_to_the_microsecond() {
        assert_eq!(instant("1970-01-01T00:00:01.500Z"), Some(1_500_000));
        assert_eq!(instant("2024-02-29T12:00:00.000Z"), Some(1_709_208_000_000_000));
        assert_eq!(instant("2024-02-29 12:00:00"), None);
        assert_eq!(instant("2024-02-29T12:00:00.000+01:00"), None);
    }

    #[test]
    fn a_date_is_its_days_since_the_epoch() {
        assert_eq!(days("1970-01-02"), Some(1));
        assert_eq!(days("1969-12-31"), Some(-1));
        assert_eq!(days("someday"), None);
    }
}
