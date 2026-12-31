// REQ-2489: a Redis source, read live. Provisa compiles each read into a plan in Redis's own query
// form (provisa/redis/code_source.py) and gives it in the read's context: the keys an equality on
// the key column names, else a SCAN whose MATCH is the table's key pattern (narrowed to a LIKE on
// the key column); the fields to read; the filters Redis has no form for, applied here to each
// key's row before it is sent; and the limit, where every filter is applied exactly. Each key is
// read with its TYPE beside its HMGET (a hash table's) or GET (a string table's) in one pipelined
// round per SCAN page, so a key of another type, or one that is gone, is no row. Rows are sent a
// SCAN page at a time, typed as the call's schema types them. The server is reached over plain
// TCP, its password read from Provisa at each read, as the source's own reader reaches it.

use std::cmp::Ordering;
use std::collections::HashSet;
use std::sync::Arc;
use std::time::Duration;

use arrow::array::{
    ArrayRef, BooleanBuilder, Date32Builder, Float64Builder, Int64Builder, RecordBatch,
    RecordBatchOptions, StringBuilder, TimestampMicrosecondBuilder,
};
use arrow::datatypes::{DataType, Schema, TimeUnit};
use chrono::{NaiveDate, NaiveDateTime};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::TcpStream;
use tokio::sync::mpsc;

use crate::python::{self, Raised};
use crate::rows::BATCH;
use crate::secret::{self, Asked};
use crate::value::Value;

/// How long one round with the server may take: the source's reader's socket timeout.
const LIMIT: Duration = Duration::from_secs(30);
/// The keys a SCAN is asked to look at in each step, as the source's reader asks.
const SCAN_COUNT: &str = "500";
/// How many batches wait to be sent before the next SCAN page is read.
const WAITING: usize = 1;

/// How a column's values, always text in Redis, are read (code_source.decoding).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Decoding {
    Text,
    Integer,
    Double,
    Decimal,
    Boolean,
    Date,
    Timestamp,
    /// JSON text, sent as it is.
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
            other => return Err(format!("a Redis column is not read as {other:?}")),
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum ValueType {
    Hash,
    Str,
}

#[derive(Clone)]
struct Column {
    name: String,
    /// The hash field it reads; None: the key column, or a string table's value.
    field: Option<String>,
    decoding: Decoding,
}

#[derive(Clone)]
struct Table {
    name: String,
    pattern: String,
    key_column: String,
    value_type: ValueType,
    columns: Vec<Column>,
}

pub struct Source {
    host: String,
    port: u16,
    /// The declared secret the password is read from; None: the server asks for none.
    password: Option<String>,
    tables: Vec<Table>,
}

fn text(value: &Value<'static>, name: &str) -> Result<String, String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or_else(|| format!("a Redis source's operations give its {name}"))
}

fn table_of(name: String, table: &Value<'static>) -> Result<Table, String> {
    let value_type = match table.get("value_type").and_then(Value::as_str) {
        Some("hash") => ValueType::Hash,
        Some("string") => ValueType::Str,
        // A zset or list table is refused at its read, by name (code_source.compiled_read).
        Some(_) => ValueType::Hash,
        None => return Err("a Redis table gives its value type".into()),
    };
    let Some(Value::Map(columns)) = table.get("columns") else {
        return Err("a Redis table gives its columns".into());
    };
    let mut read = Vec::with_capacity(columns.len());
    for (column, spec) in columns {
        let decoding = spec
            .get("decoding")
            .and_then(Value::as_str)
            .ok_or("a Redis column's decoding is a name")?;
        let field = match spec.get("field") {
            Some(Value::Null) => None,
            Some(named) => Some(
                named
                    .as_str()
                    .ok_or("a Redis column's field is a name")?
                    .to_owned(),
            ),
            None => return Err("a Redis column gives its field".into()),
        };
        read.push(Column {
            name: String::from_utf8_lossy(column).into_owned(),
            field,
            decoding: Decoding::named(decoding)?,
        });
    }
    Ok(Table {
        name,
        pattern: text(table, "key_pattern")?,
        key_column: text(table, "key_column")?,
        value_type,
        columns: read,
    })
}

impl Source {
    /// The source the operations `value` give (code_source.operations).
    pub fn read(value: &Value<'static>) -> Result<Self, String> {
        let password = match value.get("password") {
            Some(Value::Null) => None,
            Some(held) => Some(text(held, "$secret")?),
            None => return Err("a Redis source's operations give its password".into()),
        };
        let port = match value.get("port") {
            Some(Value::Int(port)) => {
                u16::try_from(*port).map_err(|_| format!("a Redis port is not {port}"))?
            }
            _ => return Err("a Redis source's operations give its port".into()),
        };
        let Some(Value::Map(tables)) = value.get("tables") else {
            return Err("a Redis source's operations give its tables".into());
        };
        let mut read = Vec::with_capacity(tables.len());
        for (name, table) in tables {
            read.push(table_of(String::from_utf8_lossy(name).into_owned(), table)?);
        }
        Ok(Self {
            host: text(value, "host")?,
            port,
            password,
            tables: read,
        })
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.tables.iter().any(|t| t.name == name)
    }

    /// The batches of the table `name`'s read, its plan the one `context` gives, each a batch of
    /// `schema`, received as the server answers. Dropping the receiver ends the read.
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
        let plan = Plan::read(name, table, context)?;
        let fields = schema
            .fields()
            .iter()
            .map(|field| {
                table
                    .columns
                    .iter()
                    .find(|c| &c.name == field.name())
                    .cloned()
                    .ok_or_else(|| Raised::value(format!("{name} has no column {}", field.name())))
            })
            .collect::<Result<Vec<_>, _>>()?;
        let password = match &self.password {
            Some(secret_name) => Some(secret::get(secret_name, asked).await?),
            None => None,
        };
        let read = Read {
            address: format!("{}:{}", self.host, self.port),
            password,
            table: table.clone(),
            schema,
            fields,
            plan,
        };
        let (sent, received) = mpsc::channel(WAITING);
        tokio::spawn(async move {
            let failed = tokio::select! {
                done = read.run(&sent) => done.err(),
                () = sent.closed() => None, // the call is gone: the read ends
            };
            if let Some(raised) = failed {
                let _ = sent.send(Err(raised)).await;
            }
        });
        Ok(received)
    }
}

// -- the plan ----------------------------------------------------------------------------------

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Op {
    Eq,
    Ne,
    In,
    Like,
    Gt,
    Gte,
    Lt,
    Lte,
}

/// A filter's value, as a row's value read as its column is compares with it (code_source._typed):
/// a date as days and a timestamp as microseconds since the epoch, both integers.
#[derive(Clone, Debug, PartialEq)]
enum Typed {
    Text(String),
    Int(i64),
    Float(f64),
    Bool(bool),
}

/// A filter the worker applies to each row exactly (code_source._exact).
struct Condition {
    /// The hash field of its column: None for the key column.
    field: Option<String>,
    /// Its column's name, for a refusal's words.
    column: String,
    decoding: Decoding,
    op: Op,
    values: Vec<Typed>,
}

fn typed(value: &Value<'static>, decoding: Decoding) -> Result<Typed, Raised> {
    let refused = || {
        Raised::value(format!(
            "a Redis filter's value {} is not of its column's type",
            python::repr(value)
        ))
    };
    Ok(match (decoding, value) {
        (Decoding::Text, Value::Str(_)) => {
            Typed::Text(value.as_str().ok_or_else(refused)?.to_owned())
        }
        (Decoding::Integer | Decoding::Date | Decoding::Timestamp, Value::Int(i)) => Typed::Int(*i),
        (Decoding::Double, Value::Float(f)) => Typed::Float(*f),
        (Decoding::Double, Value::Int(i)) => Typed::Float(*i as f64),
        (Decoding::Boolean, Value::Bool(b)) => Typed::Bool(*b),
        _ => return Err(refused()),
    })
}

struct Plan {
    /// The keys named; None: the keys a SCAN of `matched` finds.
    keys: Option<Vec<String>>,
    matched: String,
    /// The hash fields read, in HMGET's order.
    read: Vec<String>,
    conditions: Vec<Condition>,
    limit: Option<usize>,
}

fn texts(value: Option<&Value<'static>>, what: &str) -> Result<Vec<String>, Raised> {
    let Some(Value::List(items)) = value else {
        return Err(Raised::value(format!(
            "a Redis read's plan gives its {what}"
        )));
    };
    items
        .iter()
        .map(|item| {
            item.as_str()
                .map(str::to_owned)
                .ok_or_else(|| Raised::value(format!("a Redis read's {what} are text")))
        })
        .collect()
}

impl Plan {
    fn read(name: &str, table: &Table, context: &Value<'static>) -> Result<Self, Raised> {
        let plan = context.get("plan").ok_or_else(|| {
            Raised::value(format!(
                "{name}: a Redis read is given its compiled plan in its context"
            ))
        })?;
        let keys = match plan.get("keys") {
            Some(Value::Null) => None,
            given => Some(texts(given, "keys")?),
        };
        let matched = plan
            .get("match")
            .and_then(Value::as_str)
            .ok_or_else(|| Raised::value("a Redis read's plan gives its match"))?
            .to_owned();
        let field_of = |column: &str| -> Result<Option<String>, Raised> {
            if column == table.key_column {
                return Ok(None);
            }
            let found = table
                .columns
                .iter()
                .find(|c| c.name == column)
                .ok_or_else(|| Raised::value(format!("{name} has no column {column}")))?;
            Ok(Some(
                found.field.clone().unwrap_or_else(|| column.to_owned()),
            ))
        };
        let mut read = Vec::new();
        for column in texts(plan.get("columns"), "columns")? {
            if let Some(field) = field_of(&column)? {
                if !read.contains(&field) {
                    read.push(field);
                }
            }
        }
        let Some(Value::List(given)) = plan.get("where") else {
            return Err(Raised::value("a Redis read's plan gives its filters"));
        };
        let mut conditions = Vec::with_capacity(given.len());
        for condition in given {
            let column = condition
                .get("column")
                .and_then(Value::as_str)
                .ok_or_else(|| Raised::value("a Redis filter names its column"))?;
            let op = match condition.get("op").and_then(Value::as_str) {
                Some("eq") => Op::Eq,
                Some("ne") => Op::Ne,
                Some("in") => Op::In,
                Some("like") => Op::Like,
                Some("gt") => Op::Gt,
                Some("gte") => Op::Gte,
                Some("lt") => Op::Lt,
                Some("lte") => Op::Lte,
                other => {
                    return Err(Raised::value(format!(
                        "a Redis filter is applied by no operator {other:?}"
                    )))
                }
            };
            let decoding = table
                .columns
                .iter()
                .find(|c| c.name == column)
                .map(|c| c.decoding)
                .ok_or_else(|| Raised::value(format!("{name} has no column {column}")))?;
            let Some(Value::List(given)) = condition.get("values") else {
                return Err(Raised::value("a Redis filter gives its values"));
            };
            let values = given
                .iter()
                .map(|v| typed(v, decoding))
                .collect::<Result<Vec<_>, _>>()?;
            conditions.push(Condition {
                field: field_of(column)?,
                column: column.to_owned(),
                decoding,
                op,
                values,
            });
        }
        let limit = match plan.get("limit") {
            Some(Value::Null) => None,
            Some(Value::Int(n)) => Some(
                usize::try_from(*n)
                    .map_err(|_| Raised::value(format!("a Redis read's limit is not {n}")))?,
            ),
            _ => return Err(Raised::value("a Redis read's plan gives its limit")),
        };
        Ok(Self {
            keys,
            matched,
            read,
            conditions,
            limit,
        })
    }
}

/// Whether `text` is matched by the PostgreSQL LIKE `pattern`, its escape a backslash: `%` any
/// characters, `_` one.
fn like(text: &[char], pattern: &[char]) -> bool {
    match pattern.split_first() {
        None => text.is_empty(),
        Some(('%', rest)) => (0..=text.len()).any(|at| like(&text[at..], rest)),
        Some(('_', rest)) => !text.is_empty() && like(&text[1..], rest),
        Some(('\\', rest)) => {
            let (literal, rest) = match rest.split_first() {
                Some((c, rest)) => (*c, rest),
                None => ('\\', rest),
            };
            text.first() == Some(&literal) && like(&text[1..], rest)
        }
        Some((c, rest)) => text.first() == Some(c) && like(&text[1..], rest),
    }
}

/// Whether `text` is matched by the Redis glob `pattern` (util.c stringmatchlen): `*` any bytes,
/// `?` one, `[...]` one of a set (`^` negating, `a-z` a range), `\` the next byte itself.
fn glob(text: &[u8], pattern: &[u8]) -> bool {
    match pattern.split_first() {
        None => text.is_empty(),
        Some((b'*', rest)) => (0..=text.len()).any(|at| glob(&text[at..], rest)),
        Some((b'?', rest)) => !text.is_empty() && glob(&text[1..], rest),
        Some((b'[', rest)) => {
            let Some((&first, _)) = text.split_first() else {
                return false;
            };
            let (negated, mut set) = match rest.split_first() {
                Some((b'^', set)) => (true, set),
                _ => (false, rest),
            };
            let mut found = false;
            loop {
                match set {
                    [] => break,
                    [b'\\', c, more @ ..] => {
                        found |= *c == first;
                        set = more;
                    }
                    [b']', more @ ..] => {
                        set = more;
                        return found != negated && glob(&text[1..], set);
                    }
                    [low, b'-', high, more @ ..] if *high != b']' => {
                        let (low, high) = if low <= high {
                            (low, high)
                        } else {
                            (high, low)
                        };
                        found |= (*low..=*high).contains(&first);
                        set = more;
                    }
                    [c, more @ ..] => {
                        found |= *c == first;
                        set = more;
                    }
                }
            }
            // An unclosed set ends the pattern, as Redis reads it.
            found != negated && text.len() == 1
        }
        Some((b'\\', rest)) if !rest.is_empty() => {
            text.first() == Some(&rest[0]) && glob(&text[1..], &rest[1..])
        }
        Some((c, rest)) => text.first() == Some(c) && glob(&text[1..], rest),
    }
}

/// SQL's order of doubles, as DuckDB and PostgreSQL keep it: NaN equals NaN and is above every
/// other value, and -0 equals 0.
fn sql_order(a: f64, b: f64) -> Ordering {
    match (a.is_nan(), b.is_nan()) {
        (true, true) => Ordering::Equal,
        (true, false) => Ordering::Greater,
        (false, true) => Ordering::Less,
        (false, false) => a.partial_cmp(&b).expect("neither is NaN"),
    }
}

impl Condition {
    /// The row's `value` (Redis's text) as its column reads it, for the key `key`.
    fn read(&self, value: &str, key: &str) -> Result<Typed, Raised> {
        let refused = |to: &str| {
            Raised::new(
                "ValueError",
                format!(
                    "the Redis key {key:?}'s {} value {} is not a {to}",
                    self.column,
                    python::repr_text(value.as_bytes())
                ),
            )
        };
        Ok(match self.decoding {
            Decoding::Text | Decoding::Decimal | Decoding::Json => Typed::Text(value.to_owned()),
            Decoding::Integer => Typed::Int(
                value
                    .trim()
                    .parse()
                    .map_err(|_| refused("64-bit integer"))?,
            ),
            Decoding::Double => Typed::Float(value.trim().parse().map_err(|_| refused("double"))?),
            Decoding::Boolean => Typed::Bool(truth(value).ok_or_else(|| refused("boolean"))?),
            Decoding::Date => Typed::Int(i64::from(days(value).ok_or_else(|| refused("date"))?)),
            Decoding::Timestamp => Typed::Int(micros(value).ok_or_else(|| refused("timestamp"))?),
        })
    }

    /// Whether a row whose column holds `value` is kept; a null is kept by none.
    fn keeps(&self, value: Option<&str>, key: &str) -> Result<bool, Raised> {
        let Some(value) = value else {
            return Ok(false);
        };
        if self.op == Op::Like {
            let text: Vec<char> = value.chars().collect();
            return Ok(self.values.iter().all(|pattern| match pattern {
                Typed::Text(pattern) => like(&text, &pattern.chars().collect::<Vec<_>>()),
                _ => false,
            }));
        }
        let held = self.read(value, key)?;
        let order = |given: &Typed| -> Option<Ordering> {
            match (&held, given) {
                (Typed::Text(a), Typed::Text(b)) => (a == b).then_some(Ordering::Equal),
                (Typed::Int(a), Typed::Int(b)) => Some(a.cmp(b)),
                (Typed::Float(a), Typed::Float(b)) => Some(sql_order(*a, *b)),
                (Typed::Bool(a), Typed::Bool(b)) => Some(a.cmp(b)),
                _ => None,
            }
        };
        let equal = |given: &Typed| order(given) == Some(Ordering::Equal);
        Ok(match self.op {
            Op::Eq | Op::In => self.values.iter().any(equal),
            Op::Ne => !self.values.iter().any(equal),
            Op::Gt => self
                .values
                .iter()
                .all(|v| order(v) == Some(Ordering::Greater)),
            Op::Gte => self
                .values
                .iter()
                .all(|v| matches!(order(v), Some(Ordering::Greater | Ordering::Equal))),
            Op::Lt => self.values.iter().all(|v| order(v) == Some(Ordering::Less)),
            Op::Lte => self
                .values
                .iter()
                .all(|v| matches!(order(v), Some(Ordering::Less | Ordering::Equal))),
            Op::Like => unreachable!("a LIKE is applied above"),
        })
    }
}

// -- the protocol ------------------------------------------------------------------------------

/// A reply, as RESP2 gives it.
#[derive(Debug)]
enum Reply {
    Simple(Vec<u8>),
    Error(String),
    /// An integer, which no command read here answers with.
    Integer,
    Bulk(Option<Vec<u8>>),
    Array(Option<Vec<Reply>>),
}

fn failed(said: impl Into<String>) -> Raised {
    Raised::new("ConnectionError", said)
}

/// One connection to the server.
struct Connection {
    stream: BufReader<TcpStream>,
}

impl Connection {
    async fn open(address: &str, password: Option<&str>) -> Result<Self, Raised> {
        let stream = tokio::time::timeout(LIMIT, TcpStream::connect(address))
            .await
            .map_err(|_| failed(format!("Timeout connecting to {address}")))?
            .map_err(|e| failed(format!("Error connecting to {address}: {e}")))?;
        let mut connection = Self {
            stream: BufReader::new(stream),
        };
        if let Some(password) = password {
            let [answer] = connection
                .round(&[vec![b"AUTH".to_vec(), password.into()]])
                .await?;
            if let Reply::Error(said) = answer {
                return Err(Raised::new("AuthenticationError", said));
            }
        }
        Ok(connection)
    }

    /// The replies to `commands`, sent together and read in turn, within one round's time.
    async fn round<const N: usize>(
        &mut self,
        commands: &[Vec<Vec<u8>>; N],
    ) -> Result<[Reply; N], Raised> {
        let replies = self.pipelined(commands).await?;
        Ok(replies
            .try_into()
            .expect("one reply is read for each command"))
    }

    async fn pipelined(&mut self, commands: &[Vec<Vec<u8>>]) -> Result<Vec<Reply>, Raised> {
        let mut sent = Vec::new();
        for command in commands {
            sent.extend_from_slice(format!("*{}\r\n", command.len()).as_bytes());
            for part in command {
                sent.extend_from_slice(format!("${}\r\n", part.len()).as_bytes());
                sent.extend_from_slice(part);
                sent.extend_from_slice(b"\r\n");
            }
        }
        let work = async {
            self.stream
                .get_mut()
                .write_all(&sent)
                .await
                .map_err(|e| failed(format!("Error writing to the Redis server: {e}")))?;
            let mut replies = Vec::with_capacity(commands.len());
            for _ in commands {
                replies.push(self.reply().await?);
            }
            Ok(replies)
        };
        tokio::time::timeout(LIMIT, work)
            .await
            .map_err(|_| Raised::new("TimeoutError", "Timeout reading from the Redis server"))?
    }

    async fn line(&mut self) -> Result<Vec<u8>, Raised> {
        let mut line = Vec::new();
        let read = self
            .stream
            .read_until(b'\n', &mut line)
            .await
            .map_err(|e| failed(format!("Error reading from the Redis server: {e}")))?;
        if read == 0 || !line.ends_with(b"\r\n") {
            return Err(failed("Connection closed by the Redis server"));
        }
        line.truncate(line.len() - 2);
        Ok(line)
    }

    fn number(text: &[u8]) -> Result<i64, Raised> {
        std::str::from_utf8(text)
            .ok()
            .and_then(|t| t.parse().ok())
            .ok_or_else(|| failed("the Redis server answered no length"))
    }

    fn reply(
        &mut self,
    ) -> std::pin::Pin<Box<dyn std::future::Future<Output = Result<Reply, Raised>> + Send + '_>>
    {
        Box::pin(async move {
            let line = self.line().await?;
            let (&kind, rest) = line
                .split_first()
                .ok_or_else(|| failed("the Redis server answered an empty line"))?;
            Ok(match kind {
                b'+' => Reply::Simple(rest.to_vec()),
                // RESP3's null, which a server speaking it answers for a missing value.
                b'_' => Reply::Bulk(None),
                b'-' => Reply::Error(String::from_utf8_lossy(rest).into_owned()),
                b':' => {
                    Self::number(rest)?;
                    Reply::Integer
                }
                b'$' => {
                    let length = Self::number(rest)?;
                    if length < 0 {
                        Reply::Bulk(None)
                    } else {
                        let mut bulk = vec![0; length as usize + 2];
                        self.stream.read_exact(&mut bulk).await.map_err(|e| {
                            failed(format!("Error reading from the Redis server: {e}"))
                        })?;
                        bulk.truncate(length as usize);
                        Reply::Bulk(Some(bulk))
                    }
                }
                b'*' => {
                    let length = Self::number(rest)?;
                    if length < 0 {
                        Reply::Array(None)
                    } else {
                        let mut items = Vec::with_capacity(length as usize);
                        for _ in 0..length {
                            items.push(self.reply().await?);
                        }
                        Reply::Array(Some(items))
                    }
                }
                other => {
                    return Err(failed(format!(
                        "the Redis server answered a reply of kind {:?}",
                        other as char
                    )))
                }
            })
        })
    }
}

fn utf8(bytes: Vec<u8>, key: &str) -> Result<String, Raised> {
    String::from_utf8(bytes).map_err(|_| {
        Raised::new(
            "UnicodeDecodeError",
            format!("a value of the Redis key {key:?} is not UTF-8 text"),
        )
    })
}

// -- the read ----------------------------------------------------------------------------------

struct Read {
    address: String,
    password: Option<String>,
    table: Table,
    schema: Arc<Schema>,
    fields: Vec<Column>,
    plan: Plan,
}

/// One key's row: its key, and each field read (by its place in the plan's `read`); a string
/// table's value in place of every field.
struct Row {
    key: String,
    values: Vec<Option<String>>,
}

impl Read {
    async fn run(&self, sent: &mpsc::Sender<Result<RecordBatch, Raised>>) -> Result<(), Raised> {
        let mut connection = Connection::open(&self.address, self.password.as_deref()).await?;
        let mut left = self.plan.limit;
        if left == Some(0) {
            return Ok(());
        }
        if let Some(keys) = &self.plan.keys {
            for chunk in keys.chunks(BATCH) {
                if !self
                    .send(&mut connection, chunk.to_vec(), &mut left, sent)
                    .await?
                {
                    return Ok(());
                }
            }
            return Ok(());
        }
        let mut seen: HashSet<Vec<u8>> = HashSet::new();
        let mut cursor = b"0".to_vec();
        loop {
            let [answer] = connection
                .round(&[vec![
                    b"SCAN".to_vec(),
                    cursor.clone(),
                    b"MATCH".to_vec(),
                    self.plan.matched.clone().into_bytes(),
                    b"COUNT".to_vec(),
                    SCAN_COUNT.into(),
                ]])
                .await?;
            let (next, found) = match answer {
                Reply::Array(Some(mut parts)) if parts.len() == 2 => {
                    let found = parts.pop().expect("two parts");
                    let next = parts.pop().expect("two parts");
                    match (next, found) {
                        (Reply::Bulk(Some(next)), Reply::Array(Some(found))) => (next, found),
                        _ => return Err(failed("the Redis server answered SCAN in no known form")),
                    }
                }
                Reply::Error(said) => return Err(Raised::new("ResponseError", said)),
                _ => return Err(failed("the Redis server answered SCAN in no known form")),
            };
            let mut keys = Vec::with_capacity(found.len());
            for key in found {
                let Reply::Bulk(Some(key)) = key else {
                    return Err(failed("the Redis server answered a key in no known form"));
                };
                // A SCAN may name a key twice; one its MATCH found beyond the table's pattern (a
                // LIKE's glob) is no key of the table, and is never read.
                if glob(&key, self.table.pattern.as_bytes()) && seen.insert(key.clone()) {
                    let shown = String::from_utf8_lossy(&key).into_owned();
                    keys.push(utf8(key, &shown)?);
                }
            }
            if !keys.is_empty() && !self.send(&mut connection, keys, &mut left, sent).await? {
                return Ok(());
            }
            if next == b"0" {
                return Ok(());
            }
            cursor = next;
        }
    }

    /// The rows of `keys` read and sent: false once the read is done (its limit met, or the call
    /// gone).
    async fn send(
        &self,
        connection: &mut Connection,
        keys: Vec<String>,
        left: &mut Option<usize>,
        sent: &mpsc::Sender<Result<RecordBatch, Raised>>,
    ) -> Result<bool, Raised> {
        let keys: Vec<String> = keys
            .into_iter()
            .filter(|key| glob(key.as_bytes(), self.table.pattern.as_bytes()))
            .collect();
        if keys.is_empty() {
            return Ok(true);
        }
        let mut rows = self.rows(connection, keys).await?;
        if let Some(n) = left {
            rows.truncate(*n);
            *n -= rows.len();
        }
        if !rows.is_empty() {
            let batch = self.batch(&rows)?;
            if sent.send(Ok(batch)).await.is_err() {
                return Ok(false);
            }
        }
        Ok(*left != Some(0))
    }

    /// The rows of `keys` the filters keep: each key read with its TYPE beside its HMGET or GET.
    async fn rows(
        &self,
        connection: &mut Connection,
        keys: Vec<String>,
    ) -> Result<Vec<Row>, Raised> {
        let hash = self.table.value_type == ValueType::Hash;
        let mut commands = Vec::with_capacity(keys.len() * 2);
        for key in &keys {
            commands.push(vec![b"TYPE".to_vec(), key.clone().into_bytes()]);
            if hash && !self.plan.read.is_empty() {
                let mut hmget = vec![b"HMGET".to_vec(), key.clone().into_bytes()];
                hmget.extend(self.plan.read.iter().map(|f| f.clone().into_bytes()));
                commands.push(hmget);
            } else if !hash {
                commands.push(vec![b"GET".to_vec(), key.clone().into_bytes()]);
            }
        }
        let mut replies = connection.pipelined(&commands).await?.into_iter();
        let wanted = if hash { "hash" } else { "string" };
        let mut rows = Vec::with_capacity(keys.len());
        for key in keys {
            let kind = replies.next().expect("a reply to each TYPE");
            let answer = if hash && self.plan.read.is_empty() {
                None
            } else {
                Some(replies.next().expect("a reply to each read"))
            };
            match kind {
                Reply::Simple(found) if found == wanted.as_bytes() => {}
                Reply::Error(said) => return Err(Raised::new("ResponseError", said)),
                _ => continue, // of another type, or gone since the SCAN
            }
            let values = match answer {
                None => Vec::new(),
                Some(Reply::Array(Some(items))) => items
                    .into_iter()
                    .map(|item| match item {
                        Reply::Bulk(Some(v)) | Reply::Simple(v) => utf8(v, &key).map(Some),
                        _ => Ok(None),
                    })
                    .collect::<Result<Vec<_>, _>>()?,
                Some(Reply::Bulk(Some(v)) | Reply::Simple(v)) => vec![Some(utf8(v, &key)?)],
                // Its type changed between its TYPE and its read: it is no row of this table.
                Some(Reply::Error(said)) if said.starts_with("WRONGTYPE") => continue,
                Some(Reply::Error(said)) => return Err(Raised::new("ResponseError", said)),
                // Gone between its TYPE and its read.
                Some(Reply::Bulk(None)) => continue,
                Some(_) => return Err(failed("the Redis server answered a read in no known form")),
            };
            let row = Row { key, values };
            let mut kept = true;
            for condition in &self.plan.conditions {
                if !condition.keeps(self.value(&row, condition.field.as_deref()), &row.key)? {
                    kept = false;
                    break;
                }
            }
            if kept {
                rows.push(row);
            }
        }
        Ok(rows)
    }

    /// The value a row holds for the hash field `field`; None: its key.
    fn value<'r>(&self, row: &'r Row, field: Option<&str>) -> Option<&'r str> {
        let Some(field) = field else {
            return Some(&row.key);
        };
        if self.table.value_type == ValueType::Str {
            return row.values.first().and_then(|v| v.as_deref());
        }
        let at = self.plan.read.iter().position(|f| f == field)?;
        row.values.get(at).and_then(|v| v.as_deref())
    }

    /// The batch of `schema` of `rows`: each field the value of its column, the key column the
    /// key, a column the read did not read null.
    fn batch(&self, rows: &[Row]) -> Result<RecordBatch, Raised> {
        let mut builders = self
            .schema
            .fields()
            .iter()
            .map(|f| Builder::of(f.data_type()))
            .collect::<Result<Vec<_>, _>>()?;
        for row in rows {
            for (column, builder) in self.fields.iter().zip(builders.iter_mut()) {
                let value = if column.name == self.table.key_column {
                    Some(row.key.as_str())
                } else if self.table.value_type == ValueType::Str {
                    row.values.first().and_then(|v| v.as_deref())
                } else {
                    let field = column.field.as_deref().unwrap_or(&column.name);
                    self.plan
                        .read
                        .iter()
                        .position(|f| f == field)
                        .and_then(|at| row.values.get(at))
                        .and_then(|v| v.as_deref())
                };
                builder.append(value, column, &row.key)?;
            }
        }
        let arrays: Vec<ArrayRef> = builders.iter_mut().map(Builder::finish).collect();
        let options = RecordBatchOptions::new().with_row_count(Some(rows.len()));
        RecordBatch::try_new_with_options(self.schema.clone(), arrays, &options)
            .map_err(|e| Raised::new("ArrowInvalid", e.to_string()))
    }
}

// -- the values --------------------------------------------------------------------------------

/// Micros since the epoch of `YYYY-MM-DD HH:MM:SS[.fraction]` (or with a `T`), a UTC wall time.
fn micros(written: &str) -> Option<i64> {
    let written = written.trim().replacen('T', " ", 1);
    let (whole, fraction) = written.split_once('.').unwrap_or((&written, ""));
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

fn days(written: &str) -> Option<i32> {
    let day = NaiveDate::parse_from_str(written.trim(), "%Y-%m-%d").ok()?;
    let epoch = NaiveDate::from_ymd_opt(1970, 1, 1)?;
    i32::try_from((day - epoch).num_days()).ok()
}

fn truth(written: &str) -> Option<bool> {
    match written.trim().to_ascii_lowercase().as_str() {
        "true" | "t" | "1" => Some(true),
        "false" | "f" | "0" => Some(false),
        _ => None,
    }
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
                    format!("a Redis value is made for no {other} field"),
                ))
            }
        })
    }

    fn append(&mut self, value: Option<&str>, column: &Column, key: &str) -> Result<(), Raised> {
        let Some(value) = value else {
            match self {
                Self::Text(b) => b.append_null(),
                Self::Integer(b) => b.append_null(),
                Self::Double(b) => b.append_null(),
                Self::Boolean(b) => b.append_null(),
                Self::Date(b) => b.append_null(),
                Self::Timestamp(b) => b.append_null(),
            }
            return Ok(());
        };
        let refused = |to: &str| {
            Raised::new(
                "ValueError",
                format!(
                    "the Redis key {key:?}'s {} value {} is not a {to}",
                    column.name,
                    python::repr_text(value.as_bytes())
                ),
            )
        };
        match self {
            Self::Text(b) => {
                if column.decoding == Decoding::Decimal && value.trim().parse::<f64>().is_err() {
                    return Err(refused("decimal"));
                }
                b.append_value(value);
            }
            Self::Integer(b) => b.append_value(
                value
                    .trim()
                    .parse::<i64>()
                    .map_err(|_| refused("64-bit integer"))?,
            ),
            Self::Double(b) => {
                b.append_value(value.trim().parse::<f64>().map_err(|_| refused("double"))?)
            }
            Self::Boolean(b) => b.append_value(truth(value).ok_or_else(|| refused("boolean"))?),
            Self::Date(b) => b.append_value(days(value).ok_or_else(|| refused("date"))?),
            Self::Timestamp(b) => {
                b.append_value(micros(value).ok_or_else(|| refused("timestamp"))?)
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

#[cfg(test)]
mod tests {
    use super::*;

    fn chars(text: &str) -> Vec<char> {
        text.chars().collect()
    }

    #[test]
    fn like_is_postgresqls() {
        assert!(like(&chars("orders:1"), &chars("orders:%")));
        assert!(like(&chars("é:1"), &chars("_:1")));
        assert!(!like(&chars("orders:1"), &chars("order_")));
        assert!(like(&chars("50%"), &chars("50\\%")));
        assert!(!like(&chars("50x"), &chars("50\\%")));
    }

    #[test]
    fn glob_is_rediss() {
        assert!(glob(b"orders:1", b"orders:*"));
        assert!(!glob(b"order:1", b"orders:*"));
        assert!(glob(b"a?", b"a\\?"));
        assert!(!glob(b"ab", b"a\\?"));
        assert!(glob(b"b", b"[a-c]"));
        assert!(!glob(b"b", b"[^a-c]"));
        assert!(glob(b"x1", b"x?"));
    }

    #[test]
    fn values_are_read_as_their_columns_are() {
        assert_eq!(micros("1970-01-01 00:00:01.5"), Some(1_500_000));
        assert_eq!(micros("1970-01-01T00:00:01"), Some(1_000_000));
        assert_eq!(days("1970-01-02"), Some(1));
        assert_eq!(truth("TRUE"), Some(true));
        assert_eq!(truth("yes"), None);
    }
}
