// REQ-2491: a Qdrant source's collection tables, read live. Provisa's query compiler writes each
// read's scroll (provisa/qdrant/code_source.py) and gives it in the read's context as JSON: the
// collection, the request body (its filter, payload and vectors) and the most points it reads. This
// POSTs it to the collection's /points/scroll page by page, as Qdrant's client pages a scroll
// (next_page_offset), and sends each page's points as they come, each point read as Provisa's
// driver reads one (provisa/qdrant/fetch.py, document; provisa/mongodb/pipeline_rows.py, project,
// dates as text): its payload, its id at "@id" and its vectors at "@vector", each column the value
// at its path, typed as the call's schema types it. A value of another type than its column's
// fails the read with the driver's words. A call cancelled before its last page asks for no more.

use std::sync::Arc;
use std::time::Duration;

use arrow::array::{
    ArrayRef, BooleanBuilder, Date32Builder, Float64Builder, Int64Builder, RecordBatch,
    RecordBatchOptions, StringBuilder, TimestampMicrosecondBuilder,
};
use arrow::datatypes::{DataType, Schema, TimeUnit};
use chrono::{Days, FixedOffset, NaiveDate, NaiveDateTime, NaiveTime, TimeZone};
use hyper::body::Bytes;
use tokio::sync::mpsc;

use crate::http::{Body, Client, Headers, Wording};
use crate::python::{self, Raised};
use crate::secret::{self, Asked};
use crate::url::{quote_all, Url};
use crate::value::{self, dumps, set, Form, Map, Value};

/// How long one scroll request may take: Qdrant answers a page of points well within it.
const LIMIT: Duration = Duration::from_secs(300);
/// The points one scroll request asks for, as Provisa's driver pages a scroll (direct._BATCH).
const PAGE: i64 = 256;
/// How many pages wait to be sent before the next is asked for.
const WAITING: usize = 1;

/// How a column's values are read from a point (code_source.decoding).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decoding {
    Integer,
    Double,
    Decimal,
    Boolean,
    Timestamp,
    Date,
    Json,
    Text,
}

impl Decoding {
    fn named(name: &str) -> Result<Self, String> {
        Ok(match name {
            "integer" => Self::Integer,
            "double" => Self::Double,
            "decimal" => Self::Decimal,
            "boolean" => Self::Boolean,
            "timestamp" => Self::Timestamp,
            "date" => Self::Date,
            "json" => Self::Json,
            "text" => Self::Text,
            other => return Err(format!("a Qdrant column is not read as {other:?}")),
        })
    }
}

#[derive(Clone)]
struct Column {
    name: String,
    path: Vec<String>,
    /// Its type as it is registered, named in a refusal.
    registered: String,
    decoding: Decoding,
}

struct Table {
    name: String,
    collection: String,
    columns: Vec<Column>,
}

pub struct Source {
    /// The REST address, its prefix included (code_source.rest_url).
    url: String,
    /// The declared secret the API key is read from; None: the source sends none.
    api_key: Option<String>,
    user_agent: String,
    tables: Vec<Table>,
}

fn text_of(value: &Value<'static>, name: &str, what: &str) -> Result<String, String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or_else(|| format!("{what} gives its {name}"))
}

impl Source {
    /// The source the operations `value` give (code_source.operations).
    pub fn read(value: &Value<'static>) -> Result<Self, String> {
        let source = "a Qdrant source's operations";
        let api_key = match value.get("api_key") {
            Some(Value::Null) => None,
            Some(held) => Some(text_of(held, "$secret", "a Qdrant source's API key")?),
            None => return Err(format!("{source} give its api_key")),
        };
        let Some(Value::Map(tables)) = value.get("tables") else {
            return Err(format!("{source} give its tables"));
        };
        let mut read = Vec::with_capacity(tables.len());
        for (name, table) in tables {
            let Some(Value::Map(columns)) = table.get("columns") else {
                return Err("a Qdrant table gives its columns".into());
            };
            let mut held = Vec::with_capacity(columns.len());
            for (column, how) in columns {
                let path = text_of(how, "path", "a Qdrant column")?;
                held.push(Column {
                    name: String::from_utf8_lossy(column).into_owned(),
                    path: path.split('.').map(str::to_owned).collect(),
                    registered: text_of(how, "type", "a Qdrant column")?,
                    decoding: Decoding::named(&text_of(how, "decoding", "a Qdrant column")?)?,
                });
            }
            read.push(Table {
                name: String::from_utf8_lossy(name).into_owned(),
                collection: text_of(table, "collection", "a Qdrant table")?,
                columns: held,
            });
        }
        Ok(Self {
            url: text_of(value, "url", source)?,
            api_key,
            user_agent: text_of(value, "user_agent", source)?,
            tables: read,
        })
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.tables.iter().any(|t| t.name == name)
    }

    /// What every request carries: the API key, read from Provisa now (a rotated one is the next
    /// call's), as Qdrant's client sends it.
    async fn headers(&self, asked: &Asked) -> Result<Headers, Raised> {
        let mut headers = Headers::default();
        if let Some(name) = &self.api_key {
            headers.set("api-key", secret::get(name, asked).await?);
        }
        Ok(headers)
    }

    /// The pages of the table `name`'s read: its scroll the one `context` gives, each page's
    /// points a batch of `schema`, received as Qdrant answers them. Dropping the receiver asks for
    /// no more pages.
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
        let given = context.get("scroll").and_then(Value::as_str).ok_or_else(|| {
            Raised::value(format!(
                "{name}: a Qdrant read is given its compiled scroll in its context"
            ))
        })?;
        let scroll = value::parse(given.as_bytes())?.owned();
        let Some(Value::Map(body)) = scroll.get("body").cloned() else {
            return Err(Raised::value(format!("{name}: a scroll gives its body")));
        };
        let limit = match scroll.get("limit") {
            Some(Value::Null) => None,
            Some(Value::Int(limit)) if *limit >= 0 => Some(*limit),
            _ => return Err(Raised::value(format!("{name}: a scroll's limit is a count"))),
        };
        let collection = scroll
            .get("collection")
            .and_then(Value::as_str)
            .ok_or_else(|| Raised::value(format!("{name}: a scroll names its collection")))?;
        if collection != table.collection {
            return Err(Raised::value(format!(
                "{name} reads collection {}, not {collection}",
                table.collection
            )));
        }
        let columns = schema
            .fields()
            .iter()
            .map(|field| {
                table
                    .columns
                    .iter()
                    .find(|c| c.name == *field.name())
                    .cloned()
                    .ok_or_else(|| Raised::value(format!("{name} has no column {}", field.name())))
            })
            .collect::<Result<Vec<_>, _>>()?;
        let url = Url::parse(&format!(
            "{}/collections/{}/points/scroll",
            self.url.trim_end_matches('/'),
            quote_all(collection)
        ))?;
        let scroll = Scroll {
            client: Client::new(LIMIT, Wording::Async, &self.user_agent),
            headers: self.headers(asked).await?,
            url,
            table: table.name.clone(),
            body,
            limit,
            schema,
            columns,
        };
        let (sent, received) = mpsc::channel(WAITING);
        tokio::spawn(scroll.run(sent));
        Ok(received)
    }
}

/// One read in flight: the scroll request, asked again from each page's next offset.
struct Scroll {
    client: Client,
    headers: Headers,
    url: Url,
    table: String,
    body: Map<'static>,
    limit: Option<i64>,
    schema: Arc<Schema>,
    columns: Vec<Column>,
}

impl Scroll {
    async fn run(mut self, sent: mpsc::Sender<Result<RecordBatch, Raised>>) {
        let mut read = 0;
        let mut offset: Option<Value<'static>> = None;
        loop {
            let want = match self.limit {
                Some(limit) => (limit - read).min(PAGE),
                None => PAGE,
            };
            if want <= 0 {
                return;
            }
            let asked = tokio::select! {
                asked = self.ask(want, offset.take()) => asked,
                () = sent.closed() => return, // the call is gone
            };
            let (points, next) = match asked {
                Ok(page) => page,
                Err(raised) => {
                    let _ = sent.send(Err(raised)).await;
                    return;
                }
            };
            read += i64::try_from(points.len()).expect("a page's points fit an i64");
            let batch = batch(&self.table, &self.schema, &self.columns, &points);
            let failed = batch.is_err();
            if sent.send(batch).await.is_err() || failed {
                return;
            }
            match next {
                Some(next) => offset = Some(next),
                None => return,
            }
        }
    }

    /// One page: its points, and the offset the next page starts at (None: this was the last).
    async fn ask(
        &mut self,
        want: i64,
        offset: Option<Value<'static>>,
    ) -> Result<(Vec<Value<'static>>, Option<Value<'static>>), Raised> {
        let mut body = self.body.clone();
        set(&mut body, "limit".as_bytes().to_vec().into(), Value::Int(want));
        if let Some(offset) = offset {
            set(&mut body, "offset".as_bytes().to_vec().into(), offset);
        }
        let bytes = dumps(&Value::Map(body), Form::Plain)?;
        let sent = Body {
            content_type: "application/json".into(),
            bytes: Bytes::from(bytes),
        };
        let answer = self
            .client
            .request("POST", self.url.clone(), &self.headers, Some(&sent))
            .await?;
        if answer.status / 100 != 2 {
            return Err(unexpected(answer.status, &answer.reason, &answer.body));
        }
        let page = value::parse(&answer.body)?.owned();
        let Some(result) = page.get("result") else {
            return Err(Raised::value("a Qdrant scroll answered no result"));
        };
        let points = match result.get("points") {
            Some(Value::List(points)) => points.clone(),
            _ => return Err(Raised::value("a Qdrant scroll answered no points")),
        };
        let next = match result.get("next_page_offset") {
            None | Some(Value::Null) => None,
            Some(next) => Some(next.clone()),
        };
        Ok((points, next))
    }
}

/// qdrant_client's UnexpectedResponse, as it words an answer that is not a success.
fn unexpected(status: u16, reason: &str, content: &[u8]) -> Raised {
    const MOST: usize = 200;
    let reason = if reason.is_empty() {
        "(Unrecognized Status Code)".to_owned()
    } else {
        format!("({reason})")
    };
    let shown = if content.len() <= MOST {
        python::repr_bytes(content)
    } else {
        let mut cut = content[..MOST - 3].to_vec();
        cut.extend_from_slice(b" ...");
        python::repr_bytes(&cut)
    };
    Raised::new(
        "UnexpectedResponse",
        format!("Unexpected Response: {status} {reason}\nRaw response content:\n{shown}"),
    )
}

/// The value at `path` of `point` read as the driver's document holds it (fetch.document): its
/// payload, its id at "@id", and its score and vectors at "@score" and "@vector" where the point
/// holds them; each further part of the path walks an object, anything else is no value.
fn at_path<'v>(point: &'v Value<'static>, path: &[String]) -> Option<&'v Value<'static>> {
    let first = path.first()?;
    let held = |key: &str| point.get(key).filter(|v| !matches!(v, Value::Null));
    let payload = || point.get("payload").and_then(|p| p.get(first));
    let mut node = match first.as_str() {
        "@id" => point.get("id")?,
        "@score" => held("score").or_else(payload)?,
        "@vector" => held("vector").or_else(payload)?,
        _ => payload()?,
    };
    for part in &path[1..] {
        node = match node {
            Value::Map(_) => node.get(part)?,
            _ => return None,
        };
    }
    Some(node)
}

fn mismatch(table: &str, column: &Column, value: &Value) -> Raised {
    Raised::new(
        "PipelineOutputMismatch",
        format!(
            "Table {}: the pipeline returned a {} for column {}, which is {}",
            python::repr_text(table.as_bytes()),
            python::type_name(value),
            python::repr_text(column.name.as_bytes()),
            column.registered
        ),
    )
}

/// `datetime.fromisoformat(text.replace("Z", "+00:00"))`, as Python 3.12 reads it: the instant,
/// and its offset (None: a wall time, read as UTC).
fn from_isoformat(text: &str) -> Option<(NaiveDateTime, Option<FixedOffset>)> {
    let text = text.replace('Z', "+00:00");
    let bytes = text.as_bytes();
    if !bytes.is_ascii() {
        return None;
    }
    let (day, rest) = iso_date(&text)?;
    if rest.is_empty() {
        return Some((day.and_time(NaiveTime::MIN), None));
    }
    // Any one character parts the date from the time.
    let time = &rest[1..];
    let zone_at = time.find(['+', '-']).unwrap_or(time.len());
    let (clock, zone) = time.split_at(zone_at);
    let clock = iso_time(clock)?;
    let zone = if zone.is_empty() {
        None
    } else {
        Some(iso_offset(zone)?)
    };
    Some((day.and_time(clock), zone))
}

fn digits(text: &str) -> Option<u32> {
    if text.is_empty() || !text.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    text.parse().ok()
}

/// The date at the start of `text` (YYYY-MM-DD, YYYYMMDD, YYYY-Www[-D], YYYYWww[D]) and what
/// follows it.
fn iso_date(text: &str) -> Option<(NaiveDate, &str)> {
    let year = i32::try_from(digits(text.get(..4)?)?).ok()?;
    let rest = &text[4..];
    let extended = rest.starts_with('-');
    let rest = if extended { &rest[1..] } else { rest };
    if let Some(week) = rest.strip_prefix('W') {
        let number = digits(week.get(..2)?)?;
        let after = &week[2..];
        let (weekday, after) = match (extended, after.as_bytes().first()) {
            (true, Some(b'-')) => (digits(after.get(1..2)?)?, &after[2..]),
            (false, Some(b'0'..=b'9')) if after.len() == 1 || !after.as_bytes()[1].is_ascii_digit() => {
                (digits(&after[..1])?, &after[1..])
            }
            _ => (1, after),
        };
        if !(1..=7).contains(&weekday) || !(1..=53).contains(&number) {
            return None;
        }
        let first = NaiveDate::from_isoywd_opt(year, 1, chrono::Weekday::Mon)?;
        let day = first.checked_add_days(Days::new(u64::from((number - 1) * 7 + weekday - 1)))?;
        return Some((day, after));
    }
    let (month, rest) = (digits(rest.get(..2)?)?, &rest[2..]);
    let rest = if extended {
        rest.strip_prefix('-')?
    } else {
        rest
    };
    let (dom, rest) = (digits(rest.get(..2)?)?, &rest[2..]);
    Some((NaiveDate::from_ymd_opt(year, month, dom)?, rest))
}

/// A time of day: HH[:MM[:SS[.f...]]] or HH[MM[SS[.f...]]], a fraction's digits past six cut.
fn iso_time(text: &str) -> Option<NaiveTime> {
    let (whole, fraction) = match text.find(['.', ',']) {
        Some(at) => (&text[..at], Some(&text[at + 1..])),
        None => (text, None),
    };
    let parts: Vec<&str> = if whole.contains(':') {
        whole.split(':').collect()
    } else {
        whole
            .as_bytes()
            .chunks(2)
            .map(|c| std::str::from_utf8(c).ok())
            .collect::<Option<Vec<_>>>()?
    };
    if parts.is_empty() || parts.len() > 3 || parts.iter().any(|p| p.len() != 2) {
        return None;
    }
    let numbers = parts.iter().map(|p| digits(p)).collect::<Option<Vec<_>>>()?;
    let micros = match fraction {
        None => 0,
        Some(written) => {
            if parts.len() != 3 || digits(written).is_none() {
                return None;
            }
            let mut kept = written.as_bytes()[..written.len().min(6)].to_vec();
            kept.resize(6, b'0');
            std::str::from_utf8(&kept).ok()?.parse().ok()?
        }
    };
    let at = |i: usize| numbers.get(i).copied().unwrap_or(0);
    NaiveTime::from_hms_micro_opt(at(0), at(1), at(2), micros)
}

/// A UTC offset: +HH, +HHMM, +HH:MM or +HH:MM:SS.
fn iso_offset(text: &str) -> Option<FixedOffset> {
    let sign = if text.starts_with('-') { -1 } else { 1 };
    let clock = iso_time(&text[1..])?;
    let seconds = i32::try_from(chrono::Timelike::num_seconds_from_midnight(&clock)).ok()?;
    if chrono::Timelike::nanosecond(&clock) != 0 {
        return None;
    }
    FixedOffset::east_opt(sign * seconds)
}

/// The micros since the epoch of a timestamp written as text: an offset's instant, a wall time
/// read as UTC.
fn instant(text: &str) -> Option<i64> {
    let (wall, zone) = from_isoformat(text)?;
    let utc = match zone {
        Some(zone) => zone.from_local_datetime(&wall).single()?.naive_utc(),
        None => wall,
    };
    Some(utc.and_utc().timestamp_micros())
}

/// The days since the epoch of the date a timestamp written as text falls on, in its own offset.
fn day_of(text: &str) -> Option<i32> {
    let (wall, _) = from_isoformat(text)?;
    let epoch = NaiveDate::from_ymd_opt(1970, 1, 1)?;
    i32::try_from((wall.date() - epoch).num_days()).ok()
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
    fn of(data_type: &DataType) -> Result<Self, Raised> {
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
                    format!("a Qdrant value is made for no {other} field"),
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
            Self::Date(b) => b.append_null(),
            Self::Timestamp(b) => b.append_null(),
        }
    }

    /// `value`, read as the driver's `_cell` reads it into a column of `column`'s type.
    fn append(&mut self, value: &Value, table: &str, column: &Column) -> Result<(), Raised> {
        let refused = || mismatch(table, column, value);
        let wrong = |to: &str| {
            Raised::new(
                "TypeError",
                format!("a Qdrant {:?} column is made for no {to} field", column.decoding),
            )
        };
        match (column.decoding, self) {
            (Decoding::Integer, Self::Integer(b)) => match value {
                Value::Int(i) => b.append_value(*i),
                Value::Big(_) => {
                    return Err(Raised::new(
                        "ArrowInvalid",
                        format!("a Qdrant value {} is not a 64-bit integer", python::repr(value)),
                    ))
                }
                _ => return Err(refused()),
            },
            (Decoding::Double, Self::Double(b)) => match value {
                Value::Int(i) => b.append_value(*i as f64),
                Value::Big(_) => b.append_value(python::float_of(value)?),
                Value::Float(f) => b.append_value(*f),
                _ => return Err(refused()),
            },
            (Decoding::Decimal, Self::Text(b)) => match value {
                Value::Int(i) => b.append_value(i.to_string()),
                Value::Big(digits) => b.append_value(digits.as_ref()),
                Value::Float(f) => b.append_value(python::float_text(*f)),
                _ => return Err(refused()),
            },
            (Decoding::Boolean, Self::Boolean(b)) => match value {
                Value::Bool(v) => b.append_value(*v),
                _ => return Err(refused()),
            },
            (Decoding::Text, Self::Text(b)) => match value {
                Value::Str(text) => b.append_value(python::utf8(text)?),
                _ => return Err(refused()),
            },
            (Decoding::Timestamp, Self::Timestamp(b)) => match value.as_str().and_then(instant) {
                Some(at) => b.append_value(at),
                None => return Err(refused()),
            },
            (Decoding::Date, Self::Date(b)) => match value.as_str().and_then(day_of) {
                Some(day) => b.append_value(day),
                None => return Err(refused()),
            },
            (Decoding::Json, Self::Text(b)) => b.append_value(
                String::from_utf8(dumps(value, Form::Wire)?).expect("the wire's JSON is ASCII"),
            ),
            (_, Self::Text(_)) => return Err(wrong("text")),
            (_, Self::Integer(_)) => return Err(wrong("integer")),
            (_, Self::Double(_)) => return Err(wrong("double")),
            (_, Self::Boolean(_)) => return Err(wrong("boolean")),
            (_, Self::Date(_)) => return Err(wrong("date")),
            (_, Self::Timestamp(_)) => return Err(wrong("timestamp")),
        }
        Ok(())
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

/// A batch of `schema` from one page's `points`: each field the value at its column's path.
fn batch(
    table: &str,
    schema: &Arc<Schema>,
    columns: &[Column],
    points: &[Value<'static>],
) -> Result<RecordBatch, Raised> {
    let mut builders = schema
        .fields()
        .iter()
        .map(|f| Builder::of(f.data_type()))
        .collect::<Result<Vec<_>, _>>()?;
    for point in points {
        for (column, builder) in columns.iter().zip(builders.iter_mut()) {
            match at_path(point, &column.path) {
                None | Some(Value::Null) => builder.null(),
                Some(value) => builder.append(value, table, column)?,
            }
        }
    }
    let arrays: Vec<ArrayRef> = builders.iter_mut().map(Builder::finish).collect();
    let options = RecordBatchOptions::new().with_row_count(Some(points.len()));
    RecordBatch::try_new_with_options(schema.clone(), arrays, &options)
        .map_err(|e| Raised::new("ArrowInvalid", e.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at(text: &str) -> Option<String> {
        from_isoformat(text).map(|(wall, zone)| match zone {
            Some(zone) => format!("{wall}{zone}"),
            None => wall.to_string(),
        })
    }

    #[test]
    fn a_timestamp_is_read_as_python_reads_its_isoformat() {
        assert_eq!(at("2024-01-02").as_deref(), Some("2024-01-02 00:00:00"));
        assert_eq!(at("20240102").as_deref(), Some("2024-01-02 00:00:00"));
        assert_eq!(at("2024-01-02T03").as_deref(), Some("2024-01-02 03:00:00"));
        assert_eq!(at("2024-01-02X03:04:05").as_deref(), Some("2024-01-02 03:04:05"));
        assert_eq!(
            at("2024-01-02T03:04:05.1234567").as_deref(),
            Some("2024-01-02 03:04:05.123456")
        );
        assert_eq!(at("2024-01-02T03:04:05,5").as_deref(), Some("2024-01-02 03:04:05.500"));
        assert_eq!(at("20240102T030405").as_deref(), Some("2024-01-02 03:04:05"));
        assert_eq!(at("2024-01-02T03:04:05Z").as_deref(), Some("2024-01-02 03:04:05+00:00"));
        assert_eq!(at("2024-01-02T03:04:05+0130").as_deref(), Some("2024-01-02 03:04:05+01:30"));
        assert_eq!(at("2024-01-02T03:04:05+01").as_deref(), Some("2024-01-02 03:04:05+01:00"));
        assert_eq!(at("2024-W01-1").as_deref(), Some("2024-01-01 00:00:00"));
        for refused in [
            "2024-01-02T03:04:05z",
            "2024-01-02T24:00:00",
            "2024-01-02T03:04:5",
            "2024-1-02",
            "2024-01-02T03:04:05.",
            "someday",
        ] {
            assert_eq!(at(refused), None, "{refused}");
        }
    }

    #[test]
    fn an_offset_instant_is_its_utc_micros_and_its_own_day() {
        assert_eq!(instant("1970-01-01T01:00:00+01:00"), Some(0));
        assert_eq!(instant("1970-01-01 00:00:01.5"), Some(1_500_000));
        assert_eq!(day_of("1970-01-02T00:30:00+01:00"), Some(1));
    }
}
