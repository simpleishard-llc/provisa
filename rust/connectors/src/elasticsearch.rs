// REQ-2487: an Elasticsearch cluster, read live. Provisa's query compiler writes each read's
// search in the Query DSL (provisa/elasticsearch/code_source.py) and gives it in the read's
// context, with the index's _search path and the number of rows it stops at; this reads it as the
// source's reader always has, with Elasticsearch's scroll: the search POSTed with a scroll kept,
// then each next page of the scroll, until a page holds no hit or the rows it stops at are read.
// Each page's rows are sent as they come, typed as the call's schema types them: a column from
// the document's _source by its path, a date from the hit's fields, as the index answers it in
// milliseconds since the epoch. A scroll left before its last page is cleared on the cluster.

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
use crate::secret::{self, Asked};
use crate::url::Url;
use crate::value::{self, dumps, Form, Value};

/// How long one request to the cluster may take.
const LIMIT: Duration = Duration::from_secs(300);
/// The statuses a busy cluster answers, asked again on, and how many times it is.
const RETRIED: [u16; 4] = [429, 502, 503, 504];
const ATTEMPTS: u32 = 5;
/// The first wait before a request is made again; each next one is twice as long.
const FIRST_WAIT: Duration = Duration::from_millis(100);
/// How many batches wait to be sent before the next page is asked for.
const WAITING: usize = 1;
/// How long the cluster keeps a scroll between two pages (code_source: the reader's keepalive).
const KEEPALIVE: &str = "1m";

/// A column: where its value is, read as the call's schema types its field (the declared type
/// code_source.decoding gives it).
#[derive(Clone, Debug)]
struct Column {
    name: String,
    /// Its field's dot path in the document, and in the hit's fields.
    path: String,
    /// Read from the hit's fields (a date, formatted), else from the document.
    dated: bool,
}

struct Table {
    name: String,
    columns: Vec<Column>,
}

pub struct Source {
    server: String,
    /// The user and the declared secret its password is read from; None: no credential is sent.
    login: Option<(String, String)>,
    user_agent: String,
    tables: Vec<Table>,
}

fn text(value: &Value<'static>, name: &str) -> Result<String, String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or_else(|| format!("an Elasticsearch source's operations give its {name}"))
}

fn column(name: &[u8], given: &Value<'static>) -> Result<Column, String> {
    let dated = match given.get("dated") {
        Some(Value::Bool(dated)) => *dated,
        _ => return Err("an Elasticsearch column says whether it is a date".into()),
    };
    Ok(Column {
        name: String::from_utf8_lossy(name).into_owned(),
        path: given
            .get("path")
            .and_then(Value::as_str)
            .ok_or("an Elasticsearch column gives its path")?
            .to_owned(),
        dated,
    })
}

impl Source {
    /// The source the operations `value` give (code_source.operations).
    pub fn read(value: &Value<'static>) -> Result<Self, String> {
        let login =
            match (value.get("user"), value.get("password")) {
                (Some(Value::Null), Some(Value::Null)) => None,
                (Some(Value::Str(_)), Some(held @ Value::Map(_))) => {
                    Some((text(value, "user")?, text(held, "$secret")?))
                }
                _ => return Err(
                    "an Elasticsearch source's operations give its user and password, or neither"
                        .into(),
                ),
            };
        let Some(Value::Map(tables)) = value.get("tables") else {
            return Err("an Elasticsearch source's operations give its tables".into());
        };
        let mut read = Vec::with_capacity(tables.len());
        for (name, table) in tables {
            let Some(Value::Map(columns)) = table.get("columns") else {
                return Err("an Elasticsearch table gives its columns".into());
            };
            read.push(Table {
                name: String::from_utf8_lossy(name).into_owned(),
                columns: columns
                    .iter()
                    .map(|(name, given)| column(name, given))
                    .collect::<Result<_, _>>()?,
            });
        }
        Ok(Self {
            server: text(value, "server")?.trim_end_matches('/').to_owned(),
            login,
            user_agent: text(value, "user_agent")?,
            tables: read,
        })
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.tables.iter().any(|t| t.name == name)
    }

    /// What every request carries: its JSON, and the password, read from Provisa now (a rotated
    /// one is the next call's).
    async fn headers(&self, asked: &Asked) -> Result<Headers, Raised> {
        let mut headers = Headers::default();
        if let Some((user, name)) = &self.login {
            let password = secret::get(name, asked).await?;
            headers.set("Authorization", crate::body::basic(user, &password));
        }
        Ok(headers)
    }

    /// The pages of the table `name`'s read: its search the one `context` gives, each page's
    /// rows batches of `schema`, received as the cluster answers them. Dropping the receiver
    /// clears the scroll.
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
        let given = |key: &str| {
            context.get(key).and_then(Value::as_str).ok_or_else(|| {
                Raised::value(format!(
                    "{name}: an Elasticsearch read is given its compiled {key} in its context"
                ))
            })
        };
        let path = given("path")?.to_owned();
        let search = given("search")?.to_owned();
        let stop_at = match context.get("stop_at") {
            Some(Value::Null) => None,
            Some(Value::Int(n)) if *n >= 0 => Some(*n as usize),
            _ => {
                return Err(Raised::value(format!(
                    "{name}: an Elasticsearch read is given the rows it stops at, or null"
                )))
            }
        };
        let plain = match context.get("plain") {
            Some(Value::List(paths)) => paths
                .iter()
                .map(|p| p.as_str().map(str::to_owned))
                .collect::<Option<Vec<_>>>(),
            _ => None,
        }
        .ok_or_else(|| {
            Raised::value(format!(
                "{name}: an Elasticsearch read is given the paths a hit it counts reads plainly"
            ))
        })?;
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
        let scroll = Scroll {
            client: Client::new(LIMIT, Wording::Async, &self.user_agent),
            user_agent: self.user_agent.clone(),
            server: self.server.clone(),
            headers: self.headers(asked).await?,
            schema,
            columns,
            stop_at,
            plain,
            id: None,
        };
        let start = Url::parse(&format!("{}{path}?scroll={KEEPALIVE}", self.server))?;
        let (sent, received) = mpsc::channel(WAITING);
        tokio::spawn(scroll.run(start, search, sent));
        Ok(received)
    }
}

fn json_body(bytes: Vec<u8>) -> Body {
    Body {
        content_type: "application/json".into(),
        bytes: Bytes::from(bytes),
    }
}

/// The JSON object `{"scroll_id": id}`, with the keepalive when the scroll goes on.
fn scroll_body(id: &str, keep: bool) -> Result<Body, Raised> {
    let mut map = Vec::new();
    if keep {
        value::set(&mut map, b"scroll".to_vec().into(), Value::text(KEEPALIVE));
    }
    value::set(&mut map, b"scroll_id".to_vec().into(), Value::text(id));
    Ok(json_body(dumps(&Value::Map(map), Form::Wire)?))
}

/// One scroll in flight: the scroll it reads next, cleared on the cluster when it is dropped.
struct Scroll {
    client: Client,
    user_agent: String,
    server: String,
    headers: Headers,
    schema: Arc<Schema>,
    columns: Vec<Column>,
    stop_at: Option<usize>,
    /// The document paths a hit counted towards `stop_at` reads through no list
    /// (code_source.compiled_read): a hit reading one through a list may be dropped by the
    /// residual statement, so the scroll reads on past it.
    plain: Vec<String>,
    id: Option<String>,
}

impl Drop for Scroll {
    fn drop(&mut self) {
        let Some(id) = self.id.take() else {
            return;
        };
        let (headers, user_agent) = (self.headers.clone(), self.user_agent.clone());
        let server = self.server.clone();
        tokio::spawn(async move {
            let (Ok(url), Ok(body)) = (
                Url::parse(&format!("{server}/_search/scroll")),
                scroll_body(&id, false),
            ) else {
                return;
            };
            let mut client = Client::new(LIMIT, Wording::Async, &user_agent);
            // The scroll's end on the cluster: nothing waits on its answer.
            let _ = client.request("DELETE", url, &headers, Some(&body)).await;
        });
    }
}

impl Scroll {
    async fn run(
        mut self,
        start: Url,
        search: String,
        sent: mpsc::Sender<Result<RecordBatch, Raised>>,
    ) {
        if self.stop_at == Some(0) {
            return; // no row is asked for
        }
        let body = json_body(search.into_bytes());
        let mut asked = tokio::select! {
            asked = self.ask("POST", start, &body) => asked,
            () = sent.closed() => return, // the call is gone before the search was sent
        };
        let mut read = 0usize;
        loop {
            let page = match asked {
                Ok(page) => page,
                Err(raised) => {
                    let _ = sent.send(Err(raised)).await;
                    return;
                }
            };
            if let Some(id) = page.get("_scroll_id").and_then(Value::as_str) {
                self.id = Some(id.to_owned());
            }
            let hits = match page.get("hits").and_then(|h| h.get("hits")) {
                Some(Value::List(hits)) => hits.as_slice(),
                _ => {
                    let raised = Raised::value("an Elasticsearch page of hits holds no hits");
                    let _ = sent.send(Err(raised)).await;
                    return;
                }
            };
            if hits.is_empty() {
                return;
            }
            let wanted = match self.stop_at {
                Some(stop) => {
                    let mut wanted = hits.len();
                    for (at, hit) in hits.iter().enumerate() {
                        if self.plain.iter().all(|path| plain(hit, path)) {
                            read += 1;
                            if read >= stop {
                                wanted = at + 1;
                                break;
                            }
                        }
                    }
                    wanted
                }
                None => hits.len(),
            };
            for rows in hits[..wanted].chunks(BATCH) {
                let batch = batch(&self.schema, &self.columns, rows);
                let failed = batch.is_err();
                if sent.send(batch).await.is_err() || failed {
                    return; // the call is gone, or this page failed: the scroll is cleared
                }
            }
            if self.stop_at.is_some_and(|stop| read >= stop) {
                return;
            }
            let Some(id) = self.id.clone() else {
                let raised = Raised::value("an Elasticsearch page of a scroll names no scroll");
                let _ = sent.send(Err(raised)).await;
                return;
            };
            let next = match (
                Url::parse(&format!("{}/_search/scroll", self.server)),
                scroll_body(&id, true),
            ) {
                (Ok(url), Ok(body)) => (url, body),
                (Err(raised), _) | (_, Err(raised)) => {
                    let _ = sent.send(Err(raised)).await;
                    return;
                }
            };
            // A call cancelled while its next page is awaited clears the scroll at once.
            asked = tokio::select! {
                asked = self.ask("POST", next.0, &next.1) => asked,
                () = sent.closed() => return,
            };
        }
    }

    /// One request of the scroll, asked again while the cluster says it is busy; its answer
    /// read, a refusal raised with Elasticsearch's words.
    async fn ask(&mut self, method: &str, url: Url, body: &Body) -> Result<Value<'static>, Raised> {
        let mut wait = FIRST_WAIT;
        let mut attempt = 1;
        let answer = loop {
            let answer = self
                .client
                .request(method, url.clone(), &self.headers, Some(body))
                .await?;
            if !RETRIED.contains(&answer.status) || attempt == ATTEMPTS {
                break answer;
            }
            tokio::time::sleep(wait).await;
            wait *= 2;
            attempt += 1;
        };
        let page = value::parse(&answer.body).map(Value::owned);
        if answer.status / 100 != 2 {
            if let Some(said) = page.as_ref().ok().and_then(|p| p.get("error")).map(refusal) {
                self.id = None; // a refused search holds no scroll
                return Err(Raised::new("ElasticsearchError", said));
            }
            answer.succeeded()?;
        }
        let page = page?;
        if page.get("timed_out").is_some_and(Value::truthy) {
            return Err(Raised::new(
                "ElasticsearchError",
                "the search timed out before it read every shard",
            ));
        }
        let shards = page.get("_shards");
        if let Some(Value::Int(failed)) = shards.and_then(|s| s.get("failed")) {
            if *failed > 0 {
                let first = shards
                    .and_then(|s| s.get("failures"))
                    .and_then(|f| match f {
                        Value::List(each) => each.first(),
                        _ => None,
                    })
                    .and_then(|f| f.get("reason"))
                    .map_or_else(|| "no reason given".to_owned(), refusal);
                return Err(Raised::new(
                    "ElasticsearchError",
                    format!("{failed} shards failed the search: {first}"),
                ));
            }
        }
        Ok(page)
    }
}

/// An Elasticsearch error object in its own words: `type: reason`.
fn refusal(error: &Value) -> String {
    match (
        error.get("type").and_then(Value::as_str),
        error.get("reason").and_then(Value::as_str),
    ) {
        (Some(kind), Some(reason)) => format!("{kind}: {reason}"),
        _ => python::repr(error),
    }
}

/// The value at the dot path `path` of the document `source`: through its objects alone, a
/// path through a list or a missing field null (fetch._pluck).
fn pluck<'v>(source: &'v Value<'static>, path: &str) -> &'v Value<'static> {
    let mut at = source;
    for part in path.split('.') {
        match at.get(part) {
            Some(inner) => at = inner,
            None => return &Value::Null,
        }
    }
    at
}

/// Whether the dot path `path` of `hit`'s document reaches its value through no list, the value
/// itself no list: read as the index holds it. A missing field is plain (null, as indexed).
fn plain(hit: &Value<'static>, path: &str) -> bool {
    let Some(mut at) = hit.get("_source") else {
        return true;
    };
    for part in path.split('.') {
        match at {
            Value::List(_) => return false,
            _ => match at.get(part) {
                Some(inner) => at = inner,
                None => return true,
            },
        }
    }
    !matches!(at, Value::List(_))
}

fn refused(value: &Value, to: &str) -> Raised {
    Raised::new(
        "ArrowInvalid",
        format!(
            "an Elasticsearch value {} is not a {to}",
            python::repr(value)
        ),
    )
}

/// Microseconds since the epoch of a date the index answers in `epoch_millis`: whole
/// milliseconds, and a date_nanos's fraction of one.
fn micros(written: &str) -> Option<i64> {
    let (whole, fraction) = written.split_once('.').unwrap_or((written, ""));
    let millis: i64 = whole.parse().ok()?;
    if !fraction.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let mut digits = fraction.as_bytes()[..fraction.len().min(3)].to_vec();
    digits.resize(3, b'0');
    let part: i64 = std::str::from_utf8(&digits).ok()?.parse().ok()?;
    let whole_micros = millis.checked_mul(1000)?;
    if whole.starts_with('-') {
        whole_micros.checked_sub(part)
    } else {
        whole_micros.checked_add(part)
    }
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
                    format!("an Elasticsearch value is made for no {other} field"),
                ))
            }
        })
    }

    fn append(&mut self, value: &Value) -> Result<(), Raised> {
        if matches!(value, Value::Null) {
            match self {
                Self::Text(b) => b.append_null(),
                Self::Integer(b) => b.append_null(),
                Self::Double(b) => b.append_null(),
                Self::Boolean(b) => b.append_null(),
                Self::Timestamp(b) => b.append_null(),
            }
            return Ok(());
        }
        match self {
            Self::Text(b) => match value {
                Value::Str(text) => b.append_value(python::utf8(text)?),
                // An object, a list, a number or a boolean: as the document's JSON has it.
                _ => b.append_value(
                    String::from_utf8(dumps(value, Form::Plain)?)
                        .map_err(|e| Raised::new("UnicodeDecodeError", e.to_string()))?,
                ),
            },
            // The cluster indexes a number given as text (its coerce): read as it indexed it.
            Self::Integer(b) => match value {
                Value::Int(i) => b.append_value(*i),
                Value::Float(f) if f.fract() == 0.0 && f.abs() < 9.0e15 => {
                    b.append_value(*f as i64);
                }
                Value::Str(text) => match python::utf8(text)?.trim().parse::<i64>() {
                    Ok(i) => b.append_value(i),
                    Err(_) => return Err(refused(value, "64-bit integer")),
                },
                _ => return Err(refused(value, "64-bit integer")),
            },
            Self::Double(b) => match value {
                Value::Float(f) => b.append_value(*f),
                Value::Int(i) => b.append_value(*i as f64),
                Value::Str(text) => b.append_value(python::float_of_text(text)?),
                _ => return Err(refused(value, "double")),
            },
            Self::Boolean(b) => match value {
                Value::Bool(v) => b.append_value(*v),
                Value::Str(text) if text.as_ref() == b"true" => b.append_value(true),
                Value::Str(text) if text.as_ref() == b"false" => b.append_value(false),
                _ => return Err(refused(value, "boolean")),
            },
            Self::Timestamp(b) => {
                let at = match value {
                    Value::Int(millis) => millis.checked_mul(1000),
                    Value::Str(text) => python::utf8(text).ok().and_then(micros),
                    _ => None,
                };
                match at {
                    Some(at) => b.append_value(at),
                    None => return Err(refused(value, "timestamp")),
                }
            }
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

/// The value of `column` in `hit`: its date from the hit's fields, as the index answers it (one
/// value, or none), else its value in the document.
fn value_of<'h>(hit: &'h Value<'static>, column: &Column) -> Result<&'h Value<'static>, Raised> {
    if !column.dated {
        return Ok(match hit.get("_source") {
            Some(source) => pluck(source, &column.path),
            None => &Value::Null,
        });
    }
    match hit.get("fields").and_then(|f| f.get(&column.path)) {
        None => Ok(&Value::Null),
        Some(Value::List(each)) if each.len() <= 1 => Ok(each.first().unwrap_or(&Value::Null)),
        Some(other) => Err(Raised::new(
            "ArrowInvalid",
            format!(
                "the Elasticsearch date {} holds {}, not one instant",
                column.path,
                python::repr(other)
            ),
        )),
    }
}

/// A batch of `schema` from `hits`: each field the value of its column.
fn batch(
    schema: &Arc<Schema>,
    columns: &[Column],
    hits: &[Value<'static>],
) -> Result<RecordBatch, Raised> {
    let mut builders = schema
        .fields()
        .iter()
        .map(|f| Builder::of(f.data_type()))
        .collect::<Result<Vec<_>, _>>()?;
    for hit in hits {
        for (column, builder) in columns.iter().zip(builders.iter_mut()) {
            builder.append(value_of(hit, column)?)?;
        }
    }
    let arrays: Vec<ArrayRef> = builders.iter_mut().map(Builder::finish).collect();
    let options = RecordBatchOptions::new().with_row_count(Some(hits.len()));
    RecordBatch::try_new_with_options(schema.clone(), arrays, &options)
        .map_err(|e| Raised::new("ArrowInvalid", e.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_date_is_read_to_the_microsecond_from_its_milliseconds() {
        assert_eq!(micros("1500"), Some(1_500_000));
        assert_eq!(micros("1704157445000.123456"), Some(1_704_157_445_000_123));
        assert_eq!(micros("-1000"), Some(-1_000_000));
        assert_eq!(micros("-1000.5"), Some(-1_000_500));
        assert_eq!(micros("2024-01-02"), None);
    }

    #[test]
    fn a_path_is_read_through_objects_alone() {
        let doc = value::parse(br#"{"a": {"b": 1}, "c": [{"d": 2}]}"#)
            .unwrap()
            .owned();
        assert!(matches!(pluck(&doc, "a.b"), Value::Int(1)));
        assert!(matches!(pluck(&doc, "c.d"), Value::Null));
        assert!(matches!(pluck(&doc, "x"), Value::Null));
    }

    #[test]
    fn a_hit_is_plain_where_its_path_crosses_no_list() {
        let hit = value::parse(
            br#"{"_source": {"a": {"b": 1}, "c": [{"d": 2}], "t": ["x", "y"], "e": []}}"#,
        )
        .unwrap()
        .owned();
        assert!(plain(&hit, "a.b"));
        assert!(plain(&hit, "missing.path"));
        assert!(!plain(&hit, "c.d"));
        assert!(!plain(&hit, "t"));
        assert!(!plain(&hit, "e"));
    }
}
