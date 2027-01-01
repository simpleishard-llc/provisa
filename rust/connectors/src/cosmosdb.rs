// REQ-2491: an Azure Cosmos DB for NoSQL container, read live. Provisa's query compiler writes each
// read's queries in Cosmos DB SQL (provisa/cosmosdb/code_source.py) and gives them in the read's
// context; this reads them as the Cosmos DB REST API serves them: the container's partition key
// ranges read first (GET .../pkranges), then each query POSTed to each range in turn
// (x-ms-documentdb-partitionkeyrangeid), each range's pages followed by their continuation until
// one names none. A query per range is one partition's, so its TOP and ORDER BY are the range's
// own; the engine applies the statement to what every range answers. Each page's documents are
// sent as they come, each value read into its column as the Python reader reads it
// (mongodb.pipeline_rows.project with dates held as text). A request is signed with the account
// key (HMAC-SHA256 over the verb, resource and date, as azure-cosmos signs it) or carries a
// Microsoft Entra service principal's token, given for the account's scope.

use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use arrow::array::{
    ArrayRef, BooleanBuilder, Date32Builder, Float64Builder, Int64Builder, RecordBatch,
    RecordBatchOptions, StringBuilder, TimestampMicrosecondBuilder,
};
use arrow::datatypes::{DataType, Schema, TimeUnit};
use base64::prelude::*;
use chrono::{DateTime, NaiveDate, NaiveDateTime, NaiveTime};
use hyper::body::Bytes;
use tokio::sync::mpsc;

use crate::http::{Answer, Body, Client, Headers, Wording};
use crate::python::{self, Raised};
use crate::secret::{self, Asked};
use crate::url::Url;
use crate::value::{self, dumps, Form, Value};

/// How long one request to the account may take.
const LIMIT: Duration = Duration::from_secs(300);
/// The REST API version every request names (azure-cosmos http_constants.Versions.CurrentVersion).
const API_VERSION: &str = "2020-07-15";
/// A throttled request is asked again after the wait the account names, this many times at most
/// (azure-cosmos's default retry count for throttling).
const THROTTLED_RETRIES: u32 = 9;
/// How many pages wait to be sent before the next is asked for.
const WAITING: usize = 1;
/// How a source signs in (code_source.account): its account key, or a Microsoft Entra service
/// principal.
const KEY_AUTH: &str = "key";
const ENTRA_AUTH: &str = "entra";

/// How a column's values are read from a document (code_source.decoding).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decoding {
    Text,
    Integer,
    Double,
    Decimal,
    Boolean,
    Date,
    Timestamp,
    Json,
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
            "json" => Self::Json,
            other => return Err(format!("a Cosmos DB column is not read as {other:?}")),
        })
    }
}

/// A column: how its values are read, and the type it is registered as (named in a refusal).
#[derive(Clone)]
struct Column {
    name: String,
    decoding: Decoding,
    registered: String,
}

struct Table {
    name: String,
    container: String,
    columns: Vec<Column>,
}

/// Text the operations give, or the declared secret it is read from at each call.
enum Held {
    Given(String),
    Secret(String),
}

pub struct Source {
    endpoint: Held,
    database: String,
    entra: Option<(String, String)>,
    /// The declared secret the account key, or the service principal's client secret, is read from.
    secret: String,
    authority: String,
    page_rows: i64,
    user_agent: String,
    tables: Vec<Table>,
}

fn text(value: &Value<'static>, name: &str) -> Result<String, String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or_else(|| format!("a Cosmos DB source's operations give its {name}"))
}

fn secret_name(value: &Value<'static>, name: &str) -> Result<String, String> {
    match value.get(name) {
        Some(held @ Value::Map(_)) => text(held, "$secret"),
        _ => Err(format!(
            "a Cosmos DB source's operations give its {name} as a declared secret"
        )),
    }
}

impl Source {
    /// The source the operations `value` give (code_source.operations).
    pub fn read(value: &Value<'static>) -> Result<Self, String> {
        let endpoint = match value.get("endpoint") {
            Some(Value::Str(_)) => Held::Given(text(value, "endpoint")?),
            Some(Value::Map(_)) => Held::Secret(secret_name(value, "endpoint")?),
            _ => return Err("a Cosmos DB source's operations give its endpoint".into()),
        };
        let entra = match text(value, "auth")?.as_str() {
            KEY_AUTH => None,
            ENTRA_AUTH => Some((text(value, "tenant_id")?, text(value, "client_id")?)),
            other => return Err(format!("a Cosmos DB source does not sign in by {other:?}")),
        };
        let page_rows = match value.get("page_rows") {
            Some(Value::Int(rows)) if *rows > 0 => *rows,
            _ => return Err("a Cosmos DB source's operations give its page_rows".into()),
        };
        let Some(Value::Map(tables)) = value.get("tables") else {
            return Err("a Cosmos DB source's operations give its tables".into());
        };
        let mut read = Vec::with_capacity(tables.len());
        for (name, table) in tables {
            let Some(Value::Map(columns)) = table.get("columns") else {
                return Err("a Cosmos DB table gives its columns".into());
            };
            let mut decoded = Vec::with_capacity(columns.len());
            for (column, held) in columns {
                decoded.push(Column {
                    name: String::from_utf8_lossy(column).into_owned(),
                    decoding: Decoding::named(&text(held, "decoding")?)?,
                    registered: text(held, "type")?,
                });
            }
            read.push(Table {
                name: String::from_utf8_lossy(name).into_owned(),
                container: text(table, "container")?,
                columns: decoded,
            });
        }
        Ok(Self {
            endpoint,
            database: text(value, "database")?,
            entra,
            secret: secret_name(value, "secret")?,
            authority: text(value, "authority")?,
            page_rows,
            user_agent: text(value, "user_agent")?,
            tables: read,
        })
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.tables.iter().any(|t| t.name == name)
    }

    /// How each request is signed: the account key, or a token the service principal is given
    /// now for the account's scope. Each is read from Provisa now (a rotated one is the next
    /// call's).
    async fn signing(&self, endpoint: &Url, asked: &Asked) -> Result<Signing, Raised> {
        let secret = secret::get(&self.secret, asked).await?;
        let Some((tenant, client)) = &self.entra else {
            let key = BASE64_STANDARD
                .decode(secret.trim())
                .map_err(|_| Raised::value("the Cosmos DB account key is not base64 text"))?;
            return Ok(Signing::Key(key));
        };
        let scope = format!("{}://{}/.default", endpoint.scheme, endpoint.host);
        let fields = vec![
            ("grant_type".to_owned(), "client_credentials".to_owned()),
            ("client_id".to_owned(), client.clone()),
            ("client_secret".to_owned(), secret),
            ("scope".to_owned(), scope),
        ];
        let url = Url::parse(&format!(
            "{}/{}/oauth2/v2.0/token",
            self.authority.trim_end_matches('/'),
            tenant
        ))?;
        let body = Body {
            content_type: "application/x-www-form-urlencoded".into(),
            bytes: Bytes::from(crate::body::form(&fields).into_bytes()),
        };
        let mut http = Client::new(LIMIT, Wording::Async, &self.user_agent);
        let answer = http
            .request("POST", url, &Headers::default(), Some(&body))
            .await?;
        if answer.status / 100 != 2 {
            return Err(Raised::new(
                "ClientAuthenticationError",
                format!(
                    "the Microsoft Entra service principal {client} was refused a token: {}",
                    answer.text()
                ),
            ));
        }
        let token = value::parse(&answer.body)?
            .get("access_token")
            .and_then(Value::as_str)
            .map(str::to_owned)
            .ok_or_else(|| Raised::value("Microsoft Entra answered no access_token"))?;
        Ok(Signing::Token(token))
    }

    /// The pages of the table `name`'s read: its queries the ones `context` gives, each page's
    /// documents a batch of `schema`, received as the account answers them. Dropping the receiver
    /// ends the read.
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
        let compiled = context
            .get("cosmos")
            .and_then(Value::as_str)
            .ok_or_else(|| {
                Raised::value(format!(
                    "{name}: a Cosmos DB read is given its compiled queries in its context"
                ))
            })?;
        let read = value::parse(compiled.as_bytes())?.owned();
        let Some(Value::List(queries)) = read.get("queries") else {
            return Err(Raised::value(format!(
                "{name}: a Cosmos DB read gives its queries"
            )));
        };
        let bodies = query_bodies(name, queries)?;
        let plain = match read.get("plain") {
            Some(Value::Null) => None,
            Some(Value::List(queries)) => Some(query_bodies(name, queries)?),
            _ => {
                return Err(Raised::value(format!(
                    "{name}: a Cosmos DB read gives its plain queries"
                )))
            }
        };
        let Some(Value::Map(aliases)) = read.get("aliases") else {
            return Err(Raised::value(format!(
                "{name}: a Cosmos DB read gives its aliases"
            )));
        };
        let stop = match read.get("stop") {
            Some(Value::Null) => None,
            Some(Value::Int(rows)) if *rows >= 0 => Some(*rows as usize),
            _ => {
                return Err(Raised::value(format!(
                    "{name}: a Cosmos DB read gives its stop"
                )))
            }
        };
        let mut fields = Vec::with_capacity(schema.fields().len());
        for field in schema.fields() {
            let column = table
                .columns
                .iter()
                .find(|c| &c.name == field.name())
                .ok_or_else(|| Raised::value(format!("{name} has no column {}", field.name())))?;
            let alias = value::get(aliases, field.name())
                .and_then(Value::as_str)
                .map(str::to_owned);
            fields.push((column.clone(), alias));
        }
        let endpoint_text = match &self.endpoint {
            Held::Given(endpoint) => endpoint.clone(),
            Held::Secret(name) => secret::get(name, asked).await?,
        };
        let endpoint = Url::parse(endpoint_text.trim_end_matches('/'))?;
        let signing = self.signing(&endpoint, asked).await?;
        let link = format!("dbs/{}/colls/{}", self.database, table.container);
        let read = Read {
            client: Client::new(LIMIT, Wording::Async, &self.user_agent),
            base: endpoint_text.trim_end_matches('/').to_owned(),
            path: format!(
                "dbs/{}/colls/{}",
                crate::url::quote_all(&self.database),
                crate::url::quote_all(&table.container)
            ),
            link,
            signing,
            page_rows: self.page_rows,
            table: name.to_owned(),
            schema,
            fields,
            stop,
        };
        let (sent, received) = mpsc::channel(WAITING);
        tokio::spawn(read.run(bodies, plain, sent));
        Ok(received)
    }
}

/// Each query of `queries` as the body of its POST: its text and parameters.
fn query_bodies(name: &str, queries: &[Value<'static>]) -> Result<Vec<Bytes>, Raised> {
    let mut bodies = Vec::with_capacity(queries.len());
    for query in queries {
        let (Some(text), Some(parameters)) = (query.get("query"), query.get("parameters")) else {
            return Err(Raised::value(format!(
                "{name}: a Cosmos DB query gives its text and parameters"
            )));
        };
        let body = Value::Map(vec![
            (b"query".to_vec().into(), text.clone()),
            (b"parameters".to_vec().into(), parameters.clone()),
        ]);
        bodies.push(Bytes::from(dumps(&body, Form::Plain)?));
    }
    Ok(bodies)
}

/// The path Cosmos's default indexing policy leaves out: every other path is indexed under it.
const DEFAULT_EXCLUDED: &str = "/\"_etag\"/?";

/// Whether `collection` (its GET) indexes every path a query could order by: an ORDER BY on a
/// path its indexing policy leaves out is refused (400), where the same read unordered is
/// answered. Only a policy that includes ``/*`` and leaves out no path but the default one is.
pub fn orders_any_path(collection: &Value) -> bool {
    let Some(policy) = collection.get("indexingPolicy") else {
        return false;
    };
    let indexed = !policy
        .get("indexingMode")
        .and_then(Value::as_str)
        .is_some_and(|mode| mode.eq_ignore_ascii_case("none"));
    let paths = |name: &str| -> Vec<String> {
        match policy.get(name) {
            Some(Value::List(paths)) => paths
                .iter()
                .filter_map(|p| p.get("path").and_then(Value::as_str).map(str::to_owned))
                .collect(),
            _ => Vec::new(),
        }
    };
    indexed
        && paths("includedPaths").iter().any(|p| p == "/*")
        && paths("excludedPaths").iter().all(|p| p == DEFAULT_EXCLUDED)
}

enum Signing {
    Key(Vec<u8>),
    Token(String),
}

/// `urllib.parse.quote(text, "-_.!~*'()")`, as azure-cosmos quotes its Authorization header.
fn quoted(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for byte in text.bytes() {
        if byte.is_ascii_alphanumeric() || b"-_.!~*'()".contains(&byte) {
            out.push(byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

/// The date every request carries, as HTTP writes one (RFC 1123, in GMT).
fn http_date(now: SystemTime) -> String {
    let seconds = now
        .duration_since(UNIX_EPOCH)
        .expect("the clock is past the epoch")
        .as_secs();
    DateTime::from_timestamp(seconds as i64, 0)
        .expect("a time past the epoch is a date")
        .format("%a, %d %b %Y %H:%M:%S GMT")
        .to_string()
}

/// The master-key signature of a request (azure-cosmos auth: the verb, the resource type, its
/// link and the date, each on its own line, lower-cased but the link).
pub fn key_signature(key: &[u8], verb: &str, kind: &str, link: &str, date: &str) -> String {
    use aws_lc_rs::hmac;

    let text = format!(
        "{}\n{}\n{}\n{}\n\n",
        verb.to_lowercase(),
        kind.to_lowercase(),
        link,
        date.to_lowercase()
    );
    let tag = hmac::sign(&hmac::Key::new(hmac::HMAC_SHA256, key), text.as_bytes());
    let signature = BASE64_STANDARD.encode(tag.as_ref());
    quoted(&format!("type=master&ver=1.0&sig={signature}"))
}

/// One read in flight: its requests, and how each document is read into its row.
struct Read {
    client: Client,
    base: String,
    path: String,
    link: String,
    signing: Signing,
    page_rows: i64,
    table: String,
    schema: Arc<Schema>,
    fields: Vec<(Column, Option<String>)>,
    stop: Option<usize>,
}

impl Read {
    fn headers(&self, verb: &str, kind: &str) -> Headers {
        let date = http_date(SystemTime::now());
        let mut headers = Headers::default();
        headers.set("x-ms-version", API_VERSION);
        headers.set("x-ms-date", date.clone());
        let authorization = match &self.signing {
            Signing::Key(key) => key_signature(key, verb, kind, &self.link, &date),
            Signing::Token(token) => quoted(&format!("type=aad&ver=1.0&sig={token}")),
        };
        headers.set("authorization", authorization);
        headers
    }

    /// One request, asked again while the account throttles it (429, after the wait it names);
    /// a refusal raised with the account's words.
    async fn ask(
        &mut self,
        verb: &str,
        kind: &str,
        url: Url,
        extra: &Headers,
        body: Option<&Body>,
    ) -> Result<Answer, Raised> {
        let mut retries = 0;
        loop {
            let mut headers = self.headers(verb, kind);
            headers.update(extra);
            let answer = self
                .client
                .request(verb, url.clone(), &headers, body)
                .await?;
            if answer.status == 429 && retries < THROTTLED_RETRIES {
                if let Some(wait) = answer
                    .header("x-ms-retry-after-ms")
                    .and_then(|ms| ms.trim().parse::<f64>().ok())
                {
                    tokio::time::sleep(Duration::from_micros((wait * 1000.0) as u64)).await;
                    retries += 1;
                    continue;
                }
            }
            if answer.status / 100 == 2 {
                return Ok(answer);
            }
            return Err(refusal(&answer));
        }
    }

    /// The ids of the container's partition key ranges, the ranges a split left out.
    async fn ranges(&mut self) -> Result<Vec<String>, Raised> {
        let url = Url::parse(&format!("{}/{}/pkranges", self.base, self.path))?;
        let mut continuation: Option<String> = None;
        let mut listed: Vec<(String, Vec<String>)> = Vec::new();
        loop {
            let mut extra = Headers::default();
            if let Some(token) = &continuation {
                extra.set("x-ms-continuation", token.clone());
            }
            let answer = self
                .ask("GET", "pkranges", url.clone(), &extra, None)
                .await?;
            let page = value::parse(&answer.body)?.owned();
            let Some(Value::List(ranges)) = page.get("PartitionKeyRanges") else {
                return Err(Raised::value("Cosmos DB answered no PartitionKeyRanges"));
            };
            for range in ranges {
                let id = range
                    .get("id")
                    .and_then(Value::as_str)
                    .ok_or_else(|| Raised::value("a Cosmos DB partition key range names no id"))?;
                let parents = match range.get("parents") {
                    Some(Value::List(parents)) => parents
                        .iter()
                        .filter_map(Value::as_str)
                        .map(str::to_owned)
                        .collect(),
                    _ => Vec::new(),
                };
                listed.push((id.to_owned(), parents));
            }
            continuation = answer.header("x-ms-continuation").filter(|t| !t.is_empty());
            if continuation.is_none() {
                break;
            }
        }
        let parents: std::collections::HashSet<String> =
            listed.iter().flat_map(|(_, p)| p.iter().cloned()).collect();
        Ok(listed
            .into_iter()
            .map(|(id, _)| id)
            .filter(|id| !parents.contains(id))
            .collect())
    }

    /// The queries an ordered read sends: `ordered` where the container indexes every path,
    /// else `plain`.
    async fn chosen(
        &mut self,
        ordered: Vec<Bytes>,
        plain: Option<Vec<Bytes>>,
    ) -> Result<Vec<Bytes>, Raised> {
        let Some(plain) = plain else {
            return Ok(ordered);
        };
        let url = Url::parse(&format!("{}/{}", self.base, self.path))?;
        let answer = self
            .ask("GET", "colls", url, &Headers::default(), None)
            .await?;
        let collection = value::parse(&answer.body)?.owned();
        Ok(if orders_any_path(&collection) {
            ordered
        } else {
            plain
        })
    }

    async fn run(
        mut self,
        ordered: Vec<Bytes>,
        plain: Option<Vec<Bytes>>,
        sent: mpsc::Sender<Result<RecordBatch, Raised>>,
    ) {
        let bodies = tokio::select! {
            bodies = self.chosen(ordered, plain) => bodies,
            () = sent.closed() => return,
        };
        let bodies = match bodies {
            Ok(bodies) => bodies,
            Err(raised) => {
                let _ = sent.send(Err(raised)).await;
                return;
            }
        };
        let ranges = tokio::select! {
            ranges = self.ranges() => ranges,
            () = sent.closed() => return,
        };
        let ranges = match ranges {
            Ok(ranges) => ranges,
            Err(raised) => {
                let _ = sent.send(Err(raised)).await;
                return;
            }
        };
        let url = match Url::parse(&format!("{}/{}/docs", self.base, self.path)) {
            Ok(url) => url,
            Err(raised) => {
                let _ = sent.send(Err(raised)).await;
                return;
            }
        };
        let mut held = 0usize;
        for bytes in &bodies {
            let body = Body {
                content_type: "application/query+json".into(),
                bytes: bytes.clone(),
            };
            for range in &ranges {
                let mut continuation: Option<String> = None;
                loop {
                    let mut extra = Headers::default();
                    extra.set("x-ms-documentdb-isquery", "True");
                    extra.set("x-ms-documentdb-query-enablecrosspartition", "True");
                    extra.set("x-ms-documentdb-partitionkeyrangeid", range.clone());
                    extra.set("x-ms-max-item-count", self.page_rows.to_string());
                    if let Some(token) = &continuation {
                        extra.set("x-ms-continuation", token.clone());
                    }
                    let asked = tokio::select! {
                        asked = self.ask("POST", "docs", url.clone(), &extra, Some(&body)) => asked,
                        () = sent.closed() => return,
                    };
                    let answer = match asked {
                        Ok(answer) => answer,
                        Err(raised) => {
                            let _ = sent.send(Err(raised)).await;
                            return;
                        }
                    };
                    let page = match value::parse(&answer.body) {
                        Ok(page) => page.owned(),
                        Err(raised) => {
                            let _ = sent.send(Err(raised)).await;
                            return;
                        }
                    };
                    let Some(Value::List(documents)) = page.get("Documents") else {
                        let _ = sent
                            .send(Err(Raised::value(
                                "Cosmos DB answered a query with no Documents",
                            )))
                            .await;
                        return;
                    };
                    let mut documents = &documents[..];
                    if let Some(stop) = self.stop {
                        documents = &documents[..documents.len().min(stop - held)];
                    }
                    held += documents.len();
                    if !documents.is_empty() {
                        let batch = batch(&self.table, &self.schema, &self.fields, documents);
                        let failed = batch.is_err();
                        if sent.send(batch).await.is_err() || failed {
                            return;
                        }
                    }
                    if self.stop.is_some_and(|stop| held >= stop) {
                        return;
                    }
                    continuation = answer.header("x-ms-continuation").filter(|t| !t.is_empty());
                    if continuation.is_none() {
                        break;
                    }
                }
            }
        }
    }
}

/// A refused request, raised with the account's words: its code and message.
fn refusal(answer: &Answer) -> Raised {
    let said = value::parse(&answer.body).ok().map(|page| {
        let code = page.get("code").and_then(Value::as_str).map(str::to_owned);
        let message = page
            .get("message")
            .and_then(Value::as_str)
            .map(str::to_owned);
        (code, message)
    });
    match said {
        Some((Some(code), Some(message))) => Raised::new(
            "CosmosHttpResponseError",
            format!("Status code: {} ({code}) {message}", answer.status),
        ),
        _ => Raised::new(
            "CosmosHttpResponseError",
            format!("Status code: {} {}", answer.status, answer.text()),
        ),
    }
}

// -- a document's values, as the Python reader reads them -------------------------------------

/// The refusal the Python reader raises for a value not of its column's type
/// (pipeline_rows.PipelineOutputMismatch).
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

/// An ISO 8601 text as the Python reader reads it: ``datetime.fromisoformat`` (CPython 3.12's
/// ``_datetimemodule.c``, ported step for step) after a ``Z`` is written ``+00:00``. Its wall time,
/// and its offset east of UTC in microseconds where it names one; None where Python refuses it.
pub fn iso_moment(written: &str) -> Option<(NaiveDateTime, Option<i64>)> {
    let text: Vec<char> = written.replace('Z', "+00:00").chars().collect();
    if text.len() < 7 {
        return None;
    }
    let separator = iso_separator(&text)?;
    let day = iso_date(&text, separator)?;
    let (time, offset) = if text.len() > separator {
        iso_time(&text[separator + 1..])?
    } else {
        (NaiveTime::MIN, None)
    };
    Some((day.and_time(time), offset))
}

/// The character at `at`, or NUL past the end (C reads the string's terminator there).
fn char_at(text: &[char], at: usize) -> char {
    text.get(at).copied().unwrap_or('\0')
}

/// `count` ASCII digits from `at` as a number (C's parse_digits).
fn iso_digits(text: &[char], at: usize, count: usize) -> Option<u32> {
    let mut number = 0u32;
    for i in 0..count {
        let c = char_at(text, at + i);
        if !c.is_ascii_digit() {
            return None;
        }
        number = number * 10 + (c as u32 - '0' as u32);
    }
    Some(number)
}

/// Where the date ends and the separator stands (_find_isoformat_datetime_separator).
fn iso_separator(text: &[char]) -> Option<usize> {
    let len = text.len();
    if len == 7 {
        return Some(7);
    }
    if text[4] == '-' {
        if text[5] != 'W' {
            return Some(10);
        }
        if len < 8 {
            return None;
        }
        if len > 8 && text[8] == '-' {
            if len == 9 {
                return None;
            }
            if len > 10 && text[10].is_ascii_digit() {
                return Some(8);
            }
            return Some(10);
        }
        return Some(8);
    }
    if text[4] != 'W' {
        return Some(8);
    }
    let mut at = 7;
    while at < len && text[at].is_ascii_digit() {
        at += 1;
    }
    if at < 9 {
        return Some(at);
    }
    Some(if at % 2 == 0 { 7 } else { 8 })
}

/// The date of the text's first `len` characters (parse_isoformat_date, then the year range
/// datetime checks).
fn iso_date(text: &[char], len: usize) -> Option<NaiveDate> {
    let year = iso_digits(text, 0, 4)?;
    let separated = char_at(text, 4) == '-';
    let mut at = 4 + usize::from(separated);
    let day = if char_at(text, at) == 'W' {
        at += 1;
        let week = iso_digits(text, at, 2)?;
        at += 2;
        let weekday = if at < len {
            if separated {
                if char_at(text, at) != '-' {
                    return None;
                }
                at += 1;
            }
            iso_digits(text, at, 1)?
        } else {
            1
        };
        if !(1..=9999).contains(&year) || !(1..=7).contains(&weekday) {
            return None;
        }
        let weekday = chrono::Weekday::try_from(u8::try_from(weekday - 1).ok()?).ok()?;
        NaiveDate::from_isoywd_opt(i32::try_from(year).ok()?, week, weekday)?
    } else {
        let month = iso_digits(text, at, 2)?;
        at += 2;
        if separated {
            if char_at(text, at) != '-' {
                return None;
            }
            at += 1;
        }
        let day = iso_digits(text, at, 2)?;
        NaiveDate::from_ymd_opt(i32::try_from(year).ok()?, month, day)?
    };
    (1..=9999)
        .contains(&chrono::Datelike::year(&day))
        .then_some(day)
}

/// ``HH[:?MM[:?SS]][.,fraction]`` from `start`, the field ending at `end` (parse_hhmmss_micro):
/// its hour, minute, second and microsecond, and whether a character other than NUL follows.
fn iso_clock(text: &[char], start: usize, end: usize) -> Option<([u32; 4], bool)> {
    let mut held = [0u32; 4];
    let mut at = start;
    let mut separated = true;
    for (i, slot) in held.iter_mut().take(3).enumerate() {
        *slot = iso_digits(text, at, 2)?;
        at += 2;
        let c = char_at(text, at);
        at += 1;
        if i == 0 {
            separated = c == ':';
        }
        if at >= end {
            return Some((held, c != '\0'));
        }
        if separated && c == ':' {
            continue;
        }
        if c == '.' || c == ',' {
            break;
        }
        if !separated {
            at -= 1;
        } else {
            return None;
        }
    }
    let remains = end - at;
    let parsed = remains.min(6);
    let mut micros = iso_digits(text, at, parsed)?;
    if parsed < 6 {
        micros *= 10u32.pow(u32::try_from(6 - parsed).ok()?);
    }
    held[3] = micros;
    at += parsed;
    while char_at(text, at).is_ascii_digit() {
        at += 1;
    }
    Some((held, char_at(text, at) != '\0'))
}

/// The time after the separator, and its offset (parse_isoformat_time, then the ranges datetime
/// and timezone check).
fn iso_time(text: &[char]) -> Option<(NaiveTime, Option<i64>)> {
    let end = text.len();
    let zone = text
        .iter()
        .position(|c| matches!(c, 'Z' | '+' | '-'))
        .unwrap_or(end);
    let ([hour, minute, second, micros], more) = iso_clock(text, 0, zone)?;
    let time = NaiveTime::from_hms_micro_opt(hour, minute, second, micros)?;
    if zone == end {
        return (!more).then_some((time, None));
    }
    if text[zone] == 'Z' {
        return (zone + 1 == end).then_some((time, Some(0)));
    }
    let sign: i64 = if text[zone] == '-' { -1 } else { 1 };
    let ([h, m, s, us], more) = iso_clock(text, zone + 1, end)?;
    if more {
        return None;
    }
    let offset = sign
        * ((i64::from(h) * 3600 + i64::from(m) * 60 + i64::from(s)) * 1_000_000 + i64::from(us));
    (offset.abs() < 86_400_000_000).then_some((time, Some(offset)))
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
                    format!("a Cosmos DB value is made for no {other} field"),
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

    /// ``value`` read into its column as pipeline_rows._cell reads it; a value of another type
    /// refused as that reader refuses it.
    fn append(&mut self, table: &str, column: &Column, value: &Value) -> Result<(), Raised> {
        if matches!(value, Value::Null) {
            self.null();
            return Ok(());
        }
        let refused = || mismatch(table, column, value);
        match (column.decoding, &mut *self) {
            (Decoding::Integer, Self::Integer(b)) => match value {
                Value::Int(i) => b.append_value(*i),
                Value::Big(digits) => {
                    return Err(Raised::new(
                        "ArrowInvalid",
                        format!(
                            "the integer {digits} of column {} is past 64 bits",
                            column.name
                        ),
                    ))
                }
                _ => return Err(refused()),
            },
            (Decoding::Double, Self::Double(b)) => match value {
                Value::Float(f) => b.append_value(*f),
                Value::Int(i) => b.append_value(*i as f64),
                Value::Big(digits) => b.append_value(python::float_of_text(digits.as_bytes())?),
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
            (Decoding::Json, Self::Text(b)) => b.append_value(
                String::from_utf8(dumps(value, Form::Wire)?).expect("the wire's JSON is ASCII"),
            ),
            (Decoding::Date, Self::Date(b)) => {
                let Value::Str(written) = value else {
                    return Err(refused());
                };
                let (moment, _) = iso_moment(python::utf8(written)?).ok_or_else(refused)?;
                let epoch = NaiveDate::from_ymd_opt(1970, 1, 1).expect("the epoch is a date");
                let days =
                    i32::try_from((moment.date() - epoch).num_days()).map_err(|_| refused())?;
                b.append_value(days);
            }
            (Decoding::Timestamp, Self::Timestamp(b)) => {
                let Value::Str(written) = value else {
                    return Err(refused());
                };
                let (moment, offset) = iso_moment(python::utf8(written)?).ok_or_else(refused)?;
                let utc = moment.and_utc().timestamp_micros() - offset.unwrap_or(0);
                b.append_value(utc);
            }
            (decoding, _) => {
                return Err(Raised::new(
                    "TypeError",
                    format!(
                        "column {} read as {decoding:?} is made for another field",
                        column.name
                    ),
                ))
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
            Self::Date(b) => Arc::new(b.finish()),
            Self::Timestamp(b) => Arc::new(b.finish()),
        }
    }
}

/// A batch of `schema` from a page's `documents`: each field the value under its column's alias,
/// a field the query read nothing of (a dropped system field) null.
fn batch(
    table: &str,
    schema: &Arc<Schema>,
    fields: &[(Column, Option<String>)],
    documents: &[Value<'static>],
) -> Result<RecordBatch, Raised> {
    let mut builders = schema
        .fields()
        .iter()
        .map(|f| Builder::of(f.data_type()))
        .collect::<Result<Vec<_>, _>>()?;
    for document in documents {
        let Value::Map(held) = document else {
            return Err(Raised::value(
                "a Cosmos DB query answered a value that is no document",
            ));
        };
        for ((column, alias), builder) in fields.iter().zip(builders.iter_mut()) {
            match alias.as_deref().and_then(|a| value::get(held, a)) {
                None => builder.null(),
                Some(value) => builder.append(table, column, value)?,
            }
        }
    }
    let arrays: Vec<ArrayRef> = builders.iter_mut().map(Builder::finish).collect();
    let options = RecordBatchOptions::new().with_row_count(Some(documents.len()));
    RecordBatch::try_new_with_options(schema.clone(), arrays, &options)
        .map_err(|e| Raised::new("ArrowInvalid", e.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_iso_text_is_read_as_python_reads_it() {
        let at = |t: &str| iso_moment(t).map(|(m, o)| (m.to_string(), o));
        assert_eq!(at("2025-03-02"), Some(("2025-03-02 00:00:00".into(), None)));
        assert_eq!(at("20250302"), Some(("2025-03-02 00:00:00".into(), None)));
        assert_eq!(
            at("2025-03-02T10:20:30.1234567Z"),
            Some(("2025-03-02 10:20:30.123456".into(), Some(0)))
        );
        assert_eq!(
            at("2025-03-02T10:20:30.123+0530"),
            Some(("2025-03-02 10:20:30.123".into(), Some(19_800_000_000)))
        );
        assert_eq!(
            at("2025-03-02T10"),
            Some(("2025-03-02 10:00:00".into(), None))
        );
        assert_eq!(
            at("2025-03-02 10:20-05:00"),
            Some(("2025-03-02 10:20:00".into(), Some(-18_000_000_000)))
        );
        assert_eq!(at("2025-03-02T24:00:00"), None);
        assert_eq!(at("2025-W10-1"), Some(("2025-03-03 00:00:00".into(), None)));
        assert_eq!(at("2025W10110"), Some(("2025-03-03 10:00:00".into(), None)));
        assert_eq!(
            at("2025-03-02é10:00"),
            Some(("2025-03-02 10:00:00".into(), None))
        );
        assert_eq!(at("2025-03-0é"), None);
        assert_eq!(
            at("2025-03-02T10:20.5"),
            Some(("2025-03-02 10:20:00.500".into(), None))
        );
        assert_eq!(at("0000-01-01"), None);
        assert_eq!(at("9999-W52-6"), None);
        assert_eq!(at("someday"), None);
    }

    #[test]
    fn a_request_is_signed_as_azure_cosmos_signs_it() {
        // HMAC-SHA256 of "get\ndbs\n\nthu, 01 jan 1970 00:00:00 gmt\n\n" with the key b"key".
        let signed = key_signature(b"key", "GET", "dbs", "", "Thu, 01 Jan 1970 00:00:00 GMT");
        assert!(signed.starts_with("type%3Dmaster%26ver%3D1.0%26sig%3D"));
        assert_eq!(http_date(UNIX_EPOCH), "Thu, 01 Jan 1970 00:00:00 GMT");
    }
}
