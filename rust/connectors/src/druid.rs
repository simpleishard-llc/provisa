// REQ-2491: an Apache Druid broker, read live. Provisa's query compiler writes each read's
// statement in Druid's dialect (provisa/druid/code_source.py) and gives it in the read's context;
// this POSTs it to the broker's /druid/v2/sql, as the Python client did, asking for its rows as
// arrays under a header naming their columns, and sends them in batches typed as the call's schema
// types them. A call cancelled before the broker answers cancels the query there (a DELETE of
// /druid/v2/sql/<its sqlQueryId>).

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use arrow::array::RecordBatch;
use arrow::datatypes::Schema;
use hyper::body::Bytes;
use tokio::sync::mpsc;

use crate::http::{Body, Client, Headers, Wording};
use crate::python::Raised;
use crate::rows::BATCH;
use crate::trino::{batch, Decoding};
use crate::url::Url;
use crate::value::{self, dumps, Form, Value};

/// How long a read or a write of a request may wait: the Python client's timeout.
const LIMIT: Duration = Duration::from_secs(30);
/// How many batches wait to be sent before the next is made.
const WAITING: usize = 1;
/// Whose answer a failure names.
const SAID: &str = "Druid";

/// How a column read as `name` (code_source.decoding) is read from Druid's answer.
fn decoding(name: &str) -> Result<Decoding, String> {
    Ok(match name {
        "integer" => Decoding::Integer,
        "double" => Decoding::Double,
        "boolean" => Decoding::Boolean,
        "instant" => Decoding::Instant,
        "dimension" => Decoding::Dumped,
        "json" => Decoding::Json,
        other => return Err(format!("a Druid column is not read as {other:?}")),
    })
}

struct Table {
    name: String,
    columns: Vec<(String, Decoding)>,
}

pub struct Source {
    server: String,
    user_agent: String,
    tables: Vec<Table>,
}

fn text(value: &Value<'static>, name: &str) -> Result<String, String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or_else(|| format!("a Druid source's operations give its {name}"))
}

/// A query id the broker has from no other call: the process's, its start and its count.
fn query_id() -> String {
    static COUNT: AtomicU64 = AtomicU64::new(0);
    let since = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_nanos());
    let count = COUNT.fetch_add(1, Ordering::Relaxed);
    format!("provisa-{}-{since}-{count}", std::process::id())
}

fn key(name: &str) -> value::Text<'static> {
    std::borrow::Cow::Owned(name.as_bytes().to_vec())
}

impl Source {
    /// The source the operations `value` give (code_source.operations).
    pub fn read(value: &Value<'static>) -> Result<Self, String> {
        let Some(Value::Map(tables)) = value.get("tables") else {
            return Err("a Druid source's operations give its tables".into());
        };
        let mut read = Vec::with_capacity(tables.len());
        for (name, table) in tables {
            let Some(Value::Map(columns)) = table.get("columns") else {
                return Err("a Druid table gives its columns".into());
            };
            let mut decoded = Vec::with_capacity(columns.len());
            for (column, named) in columns {
                let named = named.as_str().ok_or("a Druid column's decoding is a name")?;
                decoded.push((String::from_utf8_lossy(column).into_owned(), decoding(named)?));
            }
            read.push(Table {
                name: String::from_utf8_lossy(name).into_owned(),
                columns: decoded,
            });
        }
        Ok(Self {
            server: text(value, "server")?,
            user_agent: text(value, "user_agent")?,
            tables: read,
        })
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.tables.iter().any(|t| t.name == name)
    }

    /// The batches of the table `name`'s read: its statement the one `context` gives, its rows
    /// batches of `schema`. Dropping the receiver before the broker answers cancels the query.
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
                    "{name}: a Druid read is given its compiled statement in its context"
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
        let server = self.server.trim_end_matches('/').to_owned();
        let id = query_id();
        let query = Query {
            user_agent: self.user_agent.clone(),
            server: server.clone(),
            schema,
            decodings,
            pending: Some(id.clone()),
        };
        let asked = Url::parse(&format!("{server}/druid/v2/sql"))?;
        let body = Value::Map(vec![
            (key("query"), Value::text(statement)),
            (key("resultFormat"), Value::text("array")),
            (key("header"), Value::Bool(true)),
            (
                key("context"),
                Value::Map(vec![
                    (key("sqlQueryId"), Value::text(id)),
                    (key("sqlTimeZone"), Value::text("Etc/UTC")),
                ]),
            ),
        ]);
        let body = Body {
            content_type: "application/json".into(),
            bytes: Bytes::from(dumps(&body, Form::Plain)?),
        };
        let (sent, received) = mpsc::channel(WAITING);
        tokio::spawn(query.run(asked, body, sent));
        Ok(received)
    }
}

/// One query in flight: cancelled on the broker when it is dropped before the broker answers.
struct Query {
    user_agent: String,
    server: String,
    schema: Arc<Schema>,
    decodings: Vec<Decoding>,
    /// The query's id while the broker has not answered it.
    pending: Option<String>,
}

impl Drop for Query {
    fn drop(&mut self) {
        let Some(id) = self.pending.take() else {
            return;
        };
        let (server, user_agent) = (self.server.clone(), self.user_agent.clone());
        tokio::spawn(async move {
            let Ok(url) = Url::parse(&format!("{server}/druid/v2/sql/{id}")) else {
                return;
            };
            let mut client = Client::new(LIMIT, Wording::Async, &user_agent);
            // The query's end on the broker: nothing waits on its answer.
            let _ = client
                .request("DELETE", url, &Headers::default(), None)
                .await;
        });
    }
}

impl Query {
    async fn run(mut self, url: Url, body: Body, sent: mpsc::Sender<Result<RecordBatch, Raised>>) {
        let mut client = Client::new(LIMIT, Wording::Async, &self.user_agent);
        let headers = Headers::default();
        let answer = tokio::select! {
            answer = client.request("POST", url, &headers, Some(&body)) => answer,
            () = sent.closed() => return, // the call is gone before the broker answered
        };
        self.pending = None; // the broker has answered: its query has ended there
        for batch in self.batches(answer) {
            let failed = batch.is_err();
            if sent.send(batch).await.is_err() || failed {
                return;
            }
        }
    }

    /// The batches of the broker's answer: its header row naming the columns, then each row.
    fn batches(
        &self,
        answer: Result<crate::http::Answer, Raised>,
    ) -> Vec<Result<RecordBatch, Raised>> {
        let read = answer.and_then(|answer| {
            answer.succeeded()?;
            Ok(value::parse(&answer.body)?.owned())
        });
        let rows = match read {
            Ok(Value::List(rows)) => rows,
            Ok(_) => return vec![Err(Raised::value("a Druid answer is a list of its rows"))],
            Err(raised) => return vec![Err(raised)],
        };
        let Some((header, rows)) = rows.split_first() else {
            return vec![Err(Raised::value("a Druid answer names no columns"))];
        };
        let places = match places(header, &self.schema) {
            Ok(places) => places,
            Err(raised) => return vec![Err(raised)],
        };
        rows.chunks(BATCH)
            .map(|rows| batch(&self.schema, &self.decodings, &places, rows, SAID))
            .collect()
    }
}

/// Where each field of `schema` is in the answer's rows: its column of the `header`, None where
/// the statement read none of it.
fn places(header: &Value<'static>, schema: &Schema) -> Result<Vec<Option<usize>>, Raised> {
    let Value::List(names) = header else {
        return Err(Raised::value("a Druid answer's header is a list of its columns"));
    };
    let names: Vec<Option<&str>> = names.iter().map(Value::as_str).collect();
    Ok(schema
        .fields()
        .iter()
        .map(|field| names.iter().position(|n| *n == Some(field.name().as_str())))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_query_has_its_own_id() {
        assert_ne!(query_id(), query_id());
    }

    #[test]
    fn a_column_is_read_as_its_decoding_names() {
        assert_eq!(decoding("instant"), Ok(Decoding::Instant));
        assert_eq!(decoding("dimension"), Ok(Decoding::Dumped));
        assert!(decoding("decimal").is_err());
    }
}
