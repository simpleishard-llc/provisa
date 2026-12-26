// A remote GraphQL source served: its tables' reads -- a list field, or a connection page by page --,
// the reads by a list of keys, its queries and its commands (what provisa/graphql_remote/discovered.py
// and graphql_remote/executor.py did in Python, each step in its order, with their error texts).
//
// It is given the source as provisa/graphql_remote/discovered.py's `operations` writes it: every query
// text is built here from the field, its selections and the arguments a call gives.

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::sync::Arc;
use std::time::Duration;

use arrow::datatypes::Schema;

use crate::http::{Answer, Body, Client, Headers, Wording};
use crate::key::{key, Key};
use crate::openapi::{Read, Warning};
use crate::python::{self, Raised};
use crate::rows::{Column, Rows, Type};
use crate::secret::{self, Asked};
use crate::url::Url;
use crate::value::{self, dumps, parse, Form, Map, Value};

/// How long each operation of a request's socket may take (httpx's `timeout=30.0`).
const LIMIT: Duration = Duration::from_secs(30);
/// A remote that limits request rate answers one of these, saying in Retry-After how many seconds
/// to wait. The request is sent again after that wait, this many times at most, and only when the
/// wait asked for is no longer than this.
const RETRY_AFTER_STATUSES: [u16; 2] = [403, 429];
const RETRY_AFTER_ATTEMPTS: usize = 3;
const RETRY_AFTER_MAX_SECONDS: f64 = 120.0;
/// The remote's gateway gave up on a page: it is asked for again at half the size.
const PAGE_TOO_HEAVY: [u16; 2] = [502, 504];
const CURSOR_VAR: &str = "pageCursor";
const JSON: &str = "application/json";
const OBJECT_FIELD_AFTER: &str = "' must have a selection of subfields";

/// A document that is not one, said to whoever started the worker.
type Parsed<T> = Result<T, String>;

/// A credential: the declared secret it is read from, or the text it is.
enum Held {
    Secret(String),
    Text(String),
}

enum Auth {
    Bearer(Held),
    Basic { username: String, password: Held },
    Header { name: String, token: Held },
}

struct Argument {
    name: String,
    remote: String,
    gql_type: String,
}

/// A selection as it is sent: its text, its first word (what the retry without the fields that
/// need a selection of subfields compares), and the alias and subfield of a scalar projection.
#[derive(Clone)]
struct Selection {
    text: String,
    head: String,
    projection: Option<(String, String)>,
}

/// How a root field is read.
struct ReadSpec {
    field: String,
    rows_path: Option<Vec<String>>,
    limit_arg: Option<String>,
    cursor_type: Option<String>,
    arguments: Vec<Argument>,
}

/// How a table's rows are fetched by a list of its key's values in one request.
struct Fetch {
    style: String,
    field: String,
    arg: String,
    arg_type: String,
    key: Option<String>,
    op: Option<String>,
    on: Option<String>,
    own: bool,
    selections: Vec<Selection>,
}

struct Table {
    read: ReadSpec,
    columns: Vec<Column>,
    selections: Vec<Selection>,
    key: Option<String>,
    fetch: Option<Fetch>,
}

struct Query {
    read: ReadSpec,
    table: String,
}

struct Command {
    arguments: Vec<Argument>,
    answer: String,
    rows: bool,
}

pub struct Source {
    url: String,
    user_agent: String,
    auth: Option<Auth>,
    max_list_items: i64,
    max_rows: i64,
    tables: HashMap<String, Table>,
    queries: HashMap<String, Query>,
    commands: HashMap<String, Command>,
}

// -- the document --------------------------------------------------------------------------------

fn field<'v>(value: &'v Value<'static>, name: &str) -> Parsed<&'v Value<'static>> {
    value
        .get(name)
        .ok_or_else(|| format!("the operations have no {name}"))
}

fn text(value: &Value<'static>, name: &str) -> Parsed<String> {
    field(value, name)?
        .as_str()
        .map(str::to_owned)
        .ok_or_else(|| format!("{name} is not a text"))
}

fn maybe(value: &Value<'static>, name: &str) -> Parsed<Option<String>> {
    match field(value, name)? {
        Value::Null => Ok(None),
        _ => text(value, name).map(Some),
    }
}

fn whole(value: &Value<'static>, name: &str) -> Parsed<i64> {
    match field(value, name)? {
        Value::Int(i) => Ok(*i),
        _ => Err(format!("{name} is not a whole number")),
    }
}

fn list<'v>(value: &'v Value<'static>, name: &str) -> Parsed<&'v [Value<'static>]> {
    match field(value, name)? {
        Value::List(items) => Ok(items),
        _ => Err(format!("{name} is not a list")),
    }
}

fn each<T>(
    value: &Value<'static>,
    name: &str,
    read: fn(&Value<'static>) -> Parsed<T>,
) -> Parsed<HashMap<String, T>> {
    match field(value, name)? {
        Value::Map(map) => map
            .iter()
            .map(|(k, v)| Ok((python::shown(k), read(v)?)))
            .collect(),
        _ => Err(format!("{name} is not an object")),
    }
}

fn held(value: &Value<'static>, name: &str) -> Parsed<Held> {
    match value.get(name) {
        Some(named @ Value::Map(_)) => Ok(Held::Secret(text(named, "$secret")?)),
        Some(Value::Str(given)) => Ok(Held::Text(python::shown(given))),
        // `auth.get(name, "")`: a credential left out is sent empty.
        None => Ok(Held::Text(String::new())),
        Some(_) => Err(format!("{name} is not a text")),
    }
}

fn auth(value: &Value<'static>) -> Parsed<Option<Auth>> {
    let auth = match field(value, "auth")? {
        Value::Null => return Ok(None),
        Value::Map(map) if map.is_empty() => return Ok(None),
        auth => auth,
    };
    let kind = match auth.get("type") {
        None => "none".to_owned(),
        Some(_) => text(auth, "type")?,
    };
    Ok(Some(match kind.as_str() {
        "none" => return Ok(None),
        "bearer" => Auth::Bearer(held(auth, "token")?),
        "basic" => Auth::Basic {
            username: match auth.get("username") {
                None => String::new(),
                Some(given) => python::string(given),
            },
            password: held(auth, "password")?,
        },
        "header" => Auth::Header {
            name: text(auth, "header")?,
            token: held(auth, "token")?,
        },
        other => return Err(format!("auth type {other:?} is not one served")),
    }))
}

/// A credential as a request carries it: its secret read from Provisa now.
async fn read(held: &Held, asked: &Asked) -> Result<String, Raised> {
    match held {
        Held::Secret(name) => secret::get(name, asked).await,
        Held::Text(text) => Ok(text.clone()),
    }
}

fn arguments(value: &Value<'static>) -> Parsed<Vec<Argument>> {
    list(value, "arguments")?
        .iter()
        .map(|a| {
            Ok(Argument {
                name: text(a, "name")?,
                remote: text(a, "remote")?,
                gql_type: text(a, "gql_type")?,
            })
        })
        .collect()
}

fn selection(value: &Value<'static>) -> Parsed<Selection> {
    let projection = match field(value, "projection")? {
        Value::Null => None,
        Value::List(parts) => match &parts[..] {
            [Value::Str(alias), Value::Str(sub)] => {
                Some((python::shown(alias), python::shown(sub)))
            }
            _ => return Err("a projection is an alias and a subfield".into()),
        },
        _ => return Err("a projection is an alias and a subfield".into()),
    };
    Ok(Selection {
        text: text(value, "text")?,
        head: text(value, "head")?,
        projection,
    })
}

fn read_spec(value: &Value<'static>) -> Parsed<ReadSpec> {
    let rows_path = match field(value, "rows_path")? {
        Value::Null => None,
        Value::List(parts) => Some(
            parts
                .iter()
                .map(|p| p.as_str().map(str::to_owned).ok_or("a rows path is texts"))
                .collect::<Result<_, _>>()?,
        ),
        _ => return Err("rows_path is not a list".into()),
    };
    Ok(ReadSpec {
        field: text(value, "field")?,
        rows_path,
        limit_arg: maybe(value, "limit_arg")?,
        cursor_type: maybe(value, "cursor_type")?,
        arguments: arguments(value)?,
    })
}

/// The mapper's column type.
fn column_type(name: &str) -> Parsed<Type> {
    Ok(match name {
        "text" => Type::Text,
        "integer" => Type::Integer,
        "numeric" => Type::Number,
        "boolean" => Type::Boolean,
        "jsonb" => Type::Json,
        other => return Err(format!("a column's type is not one served: {other:?}")),
    })
}

fn table(value: &Value<'static>) -> Parsed<Table> {
    let mut columns = Vec::new();
    let mut selections = Vec::new();
    for column in list(value, "columns")? {
        columns.push(Column {
            name: text(column, "name")?,
            kind: column_type(&text(column, "type")?)?,
        });
        selections.push(selection(column)?);
    }
    let fetch = match field(value, "fetch")? {
        Value::Null => None,
        fetch => Some(Fetch {
            style: text(fetch, "style")?,
            field: text(fetch, "field")?,
            arg: text(fetch, "arg")?,
            arg_type: text(fetch, "arg_type")?,
            key: maybe(fetch, "key")?,
            op: maybe(fetch, "op")?,
            on: maybe(fetch, "on")?,
            own: matches!(field(fetch, "own")?, Value::Bool(true)),
            selections: list(fetch, "selections")?
                .iter()
                .map(selection)
                .collect::<Result<_, _>>()?,
        }),
    };
    Ok(Table {
        read: read_spec(field(value, "read")?)?,
        columns,
        selections,
        key: maybe(value, "key")?,
        fetch,
    })
}

fn query(value: &Value<'static>) -> Parsed<Query> {
    Ok(Query {
        read: read_spec(field(value, "read")?)?,
        table: text(value, "table")?,
    })
}

fn command(value: &Value<'static>) -> Parsed<Command> {
    Ok(Command {
        arguments: arguments(value)?,
        answer: text(value, "answer")?,
        rows: matches!(field(value, "rows")?, Value::Bool(true)),
    })
}

// -- Python's own steps ----------------------------------------------------------------------------

fn no_attribute(value: &Value, attribute: &str) -> Raised {
    Raised::new(
        "AttributeError",
        format!(
            "'{}' object has no attribute '{attribute}'",
            python::type_name(value)
        ),
    )
}

/// `value.get(name)`: None where the dict has no such key.
fn get<'v, 'a>(value: &'v Value<'a>, name: &str) -> Result<Option<&'v Value<'a>>, Raised> {
    match value {
        Value::Map(map) => Ok(value::get(map, name)),
        other => Err(no_attribute(other, "get")),
    }
}

/// `value.get(name) or {}`, as what is then asked of it.
fn get_or_empty<'v, 'a>(value: &'v Value<'a>, name: &str) -> Result<&'v Value<'a>, Raised> {
    static EMPTY: Value<'static> = Value::Map(Vec::new());
    Ok(get(value, name)?.filter(|v| v.truthy()).unwrap_or(&EMPTY))
}

/// `for item in value`.
fn iterated(value: &Value<'static>) -> Result<Vec<Value<'static>>, Raised> {
    match value {
        Value::List(items) => Ok(items.clone()),
        Value::Map(map) => Ok(map.iter().map(|(k, _)| Value::Str(k.clone())).collect()),
        Value::Str(text) => Ok(String::from_utf8_lossy(text)
            .chars()
            .map(|c| Value::text(c.to_string()))
            .collect()),
        other => Err(Raised::new(
            "TypeError",
            format!("'{}' object is not iterable", python::type_name(other)),
        )),
    }
}

/// The JSON of an answer, a lone `\u` that is not an escape read as the two characters it is
/// (executor._safe_json: some servers write Windows paths so).
fn safe_json(answer: &Answer) -> Result<Value<'static>, Raised> {
    let first = python::json_text(&answer.body).and_then(|text| parse(&text).map(Value::owned));
    match first {
        Err(raised) if raised.kind == "JSONDecodeError" => {
            let text = answer.text();
            let bytes = text.as_bytes();
            let mut fixed = Vec::with_capacity(bytes.len() + 8);
            let mut at = 0;
            while at < bytes.len() {
                let escape = bytes[at] == b'\\'
                    && bytes.get(at + 1) == Some(&b'u')
                    && (at == 0 || bytes[at - 1] != b'\\')
                    && !(bytes.len() >= at + 6
                        && bytes[at + 2..at + 6].iter().all(u8::is_ascii_hexdigit));
                if escape {
                    fixed.extend_from_slice(b"\\\\u");
                    at += 2;
                } else {
                    fixed.push(bytes[at]);
                    at += 1;
                }
            }
            parse(&fixed).map(Value::owned)
        }
        read => read,
    }
}

/// The field names a GraphQL error list says need a selection of subfields
/// (`Field 'x' of type 'X' must have a selection of subfields`).
fn object_fields(errors: &[Value<'static>]) -> Result<HashSet<String>, Raised> {
    let mut found = HashSet::new();
    for error in errors {
        let message = get(error, "message")?
            .map(python::string)
            .unwrap_or_default();
        let mut rest = message.as_str();
        while let Some(at) = rest.find("Field '") {
            let after = &rest[at + 7..];
            let matched = after.find('\'').filter(|n| *n > 0).and_then(|n| {
                let (name, tail) = (&after[..n], &after[n..]);
                let typed = tail.strip_prefix("' of type '")?;
                let end = typed.find('\'').filter(|n| *n > 0)?;
                typed[end..]
                    .starts_with(OBJECT_FIELD_AFTER)
                    .then(|| name.to_owned())
            });
            if let Some(name) = matched {
                found.insert(name);
                break;
            }
            rest = &rest[at + 1..];
        }
    }
    Ok(found)
}

/// The code a GraphQL error carries (executor.error_code).
fn error_code(error: &Value<'static>) -> Result<Option<String>, Raised> {
    let code = match get(error, "type")? {
        Some(Value::Null) | None => get_or_empty(error, "extensions")
            .and_then(|extensions| get(extensions, "code"))?
            .cloned(),
        found => found.cloned(),
    };
    Ok(code.and_then(|c| c.as_str().map(str::to_owned)))
}

/// Raised unless every error answers for a single field of a single row, which no source's
/// policy declares for a code source's read: so any error fails it (RemoteErrors).
fn refused_by(errors: &Value<'static>) -> Result<(), Raised> {
    let each = iterated(errors)?;
    if let Some(first) = each.first() {
        get(first, "path")?;
        error_code(first)?;
        return Err(Raised::new(
            "RemoteErrors",
            format!("Remote GraphQL errors: {}", python::repr(errors)),
        ));
    }
    Ok(())
}

fn named(name: &str, value: Value<'static>) -> (Cow<'static, [u8]>, Value<'static>) {
    (Cow::Owned(name.as_bytes().to_vec()), value)
}

fn json_body(value: &Value) -> Result<Body, Raised> {
    Ok(Body {
        content_type: JSON.into(),
        bytes: dumps(value, Form::Plain)?.into(),
    })
}

/// The rows of `selections` that alias an object's one subfield down to a scalar, given its value.
fn flatten(rows: &mut [Value<'static>], selections: &[Selection]) {
    let projections: Vec<&(String, String)> = selections
        .iter()
        .filter_map(|s| s.projection.as_ref())
        .collect();
    if projections.is_empty() {
        return;
    }
    for row in rows {
        let Value::Map(map) = row else { continue };
        for (alias, sub) in &projections {
            let held = map.iter_mut().find(|(k, _)| k.as_ref() == alias.as_bytes());
            if let Some((_, value @ Value::Map(_))) = held {
                let inner = value.get(sub).cloned().unwrap_or(Value::Null);
                *value = inner;
            }
        }
    }
}

fn texts(selections: &[Selection]) -> String {
    if selections.is_empty() {
        return "__typename".into();
    }
    selections
        .iter()
        .map(|s| s.text.as_str())
        .collect::<Vec<_>>()
        .join("\n")
}

/// The query of a root field read directly: `supplied` passed as variables, `extra` as literal
/// `name: value` pairs.
fn field_query(
    field: &str,
    selections: &[Selection],
    supplied: &[&Argument],
    extra: &[String],
) -> String {
    let mut passed: Vec<String> = supplied
        .iter()
        .map(|a| format!("{}: ${}", a.remote, a.remote))
        .collect();
    passed.extend(extra.iter().cloned());
    let root = if passed.is_empty() {
        field.to_owned()
    } else {
        format!("{field}({})", passed.join(", "))
    };
    let declared: Vec<String> = supplied
        .iter()
        .map(|a| format!("${}: {}", a.remote, a.gql_type))
        .collect();
    let head = if declared.is_empty() {
        "query".to_owned()
    } else {
        format!("query({})", declared.join(", "))
    };
    format!("{head} {{ {root} {{ {} }} }}", texts(selections))
}

/// The query of one page of a connection (REQ-309): the page arguments on the connection field,
/// which is the root field when nothing precedes the row list.
fn connection_query(
    field: &str,
    selections: &[Selection],
    rows_path: &[String],
    supplied: &[&Argument],
    page_size: i64,
    cursor_type: &str,
) -> String {
    let by_edges = rows_path.ends_with(&["edges".to_owned(), "node".to_owned()]);
    let holders = &rows_path[..rows_path.len().saturating_sub(if by_edges { 2 } else { 1 })];
    let selected = texts(selections);
    let rows = if by_edges {
        format!("edges {{ node {{ {selected} }} }}")
    } else {
        format!("nodes {{ {selected} }}")
    };
    let mut body = format!("{rows} pageInfo {{ hasNextPage endCursor }}");
    let mut page_args = format!("first: {page_size}, after: ${CURSOR_VAR}");
    for holder in holders.iter().rev() {
        body = format!("{holder}({page_args}) {{ {body} }}");
        page_args = String::new();
    }
    let mut passed: Vec<String> = supplied
        .iter()
        .map(|a| format!("{}: ${}", a.remote, a.remote))
        .collect();
    if !page_args.is_empty() {
        passed.push(page_args);
    }
    let mut declared: Vec<String> = supplied
        .iter()
        .map(|a| format!("${}: {}", a.remote, a.gql_type))
        .collect();
    declared.push(format!("${CURSOR_VAR}: {cursor_type}"));
    let root = if passed.is_empty() {
        field.to_owned()
    } else {
        format!("{field}({})", passed.join(", "))
    };
    format!("query({}) {{ {root} {{ {body} }} }}", declared.join(", "))
}

/// A read of a root field, as one call makes it.
struct Call<'s> {
    field: &'s str,
    selections: Vec<Selection>,
    variables: Map<'static>,
    /// The arguments declared, those the variables give a value for supplied.
    arguments: Vec<&'s Argument>,
    rows_path: Option<&'s [String]>,
    limit_arg: Option<&'s str>,
    cursor_type: Option<&'s str>,
    /// The page size of a connection, and the limit argument's value of a list.
    limit: Option<i64>,
    max_rows: Option<i64>,
}

impl Source {
    pub fn read(value: &Value<'static>) -> Parsed<Self> {
        Ok(Self {
            url: text(value, "url")?,
            user_agent: text(value, "user_agent")?,
            auth: auth(value)?,
            max_list_items: whole(value, "max_list_items")?,
            max_rows: whole(value, "max_rows")?,
            tables: each(value, "tables", table)?,
            queries: each(value, "queries", query)?,
            commands: each(value, "commands", command)?,
        })
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.tables.contains_key(name)
    }

    pub fn is_command(&self, name: &str) -> bool {
        self.commands.contains_key(name)
    }

    fn client(&self) -> Client {
        Client::new(LIMIT, Wording::Async, &self.user_agent)
    }

    /// What every request carries: its type, and the source's credential, its secret read from
    /// Provisa now (a rotated one is the next call's).
    async fn headers(&self, asked: &Asked) -> Result<Headers, Raised> {
        let mut headers = Headers::default();
        headers.set("Content-Type", JSON);
        match &self.auth {
            None => {}
            Some(Auth::Bearer(token)) => {
                headers.set(
                    "Authorization",
                    format!("Bearer {}", read(token, asked).await?),
                );
            }
            Some(Auth::Basic { username, password }) => {
                let password = read(password, asked).await?;
                headers.set("Authorization", crate::body::basic(username, &password));
            }
            Some(Auth::Header { name, token }) => {
                headers.set(name.clone(), read(token, asked).await?);
            }
        }
        Ok(headers)
    }

    /// POST the query, waiting out a rate limit the remote puts a time on (executor._post): a
    /// 403 or 429 whose Retry-After is a count of seconds. A refusal asking for a longer wait, or
    /// still refused after the last attempt, is answered for the caller to raise.
    async fn post(
        &self,
        client: &mut Client,
        payload: &Value<'static>,
        headers: &Headers,
    ) -> Result<Answer, Raised> {
        let body = json_body(payload)?;
        for attempt in 0..=RETRY_AFTER_ATTEMPTS {
            let answer = client
                .request("POST", Url::parse(&self.url)?, headers, Some(&body))
                .await?;
            let asked = answer.header("retry-after").unwrap_or_default();
            let wait = (RETRY_AFTER_STATUSES.contains(&answer.status)
                && !asked.is_empty()
                && asked.bytes().all(|b| b.is_ascii_digit()))
            .then(|| asked.parse::<f64>().unwrap_or(f64::INFINITY));
            let Some(wait) = wait else {
                return Ok(answer);
            };
            if wait > RETRY_AFTER_MAX_SECONDS || attempt == RETRY_AFTER_ATTEMPTS {
                return Ok(answer);
            }
            tokio::time::sleep(Duration::from_secs_f64(wait)).await;
        }
        unreachable!("the last attempt returns")
    }

    /// The rows a read answers (executor.execute_remote), and the warning of one cut at its bound.
    async fn rows(
        &self,
        call: Call<'_>,
        asked: &Asked,
    ) -> Result<(Vec<Value<'static>>, Option<Warning>), Raised> {
        let headers = self.headers(asked).await?;
        let mut client = self.client();
        if let Some(rows_path) = call.rows_path {
            return self
                .connection(&mut client, &headers, call, rows_path)
                .await;
        }
        let mut selected = call.selections.clone();
        let mut extra = Vec::new();
        if let (Some(limit_arg), Some(limit)) = (call.limit_arg, call.limit) {
            extra.push(format!("{limit_arg}: {limit}"));
        }
        let supplied: Vec<&Argument> = call
            .arguments
            .iter()
            .copied()
            .filter(|a| value::get(&call.variables, &a.remote).is_some())
            .collect();
        let mut data = Value::Map(Vec::new());
        for attempt in 0..2 {
            let mut payload = vec![named(
                "query",
                Value::text(field_query(call.field, &selected, &supplied, &extra)),
            )];
            if !call.variables.is_empty() {
                payload.push(named("variables", Value::Map(call.variables.clone())));
            }
            let answer = self
                .post(&mut client, &Value::Map(payload), &headers)
                .await?;
            answer.succeeded()?;
            data = safe_json(&answer)?;
            let errors = match &data {
                Value::Map(map) => value::get(map, "errors").cloned(),
                _ => None,
            };
            if let Some(errors) = errors {
                let found = object_fields(&iterated(&errors)?)?;
                if !found.is_empty() && attempt == 0 {
                    selected.retain(|s| !found.contains(&s.head));
                    continue;
                }
                refused_by(&errors)?;
            }
            break;
        }
        let rows = match get_or_empty(&data, "data")? {
            Value::Map(map) => value::get(map, call.field).cloned(),
            other => return Err(no_attribute(other, "get")),
        };
        let mut rows = match rows {
            None => Vec::new(),
            Some(Value::List(items)) => items,
            Some(other) => vec![other],
        };
        flatten(&mut rows, &selected);
        Ok((rows, None))
    }

    /// A connection's rows, page by page, up to `max_rows` (executor._execute_connection).
    async fn connection(
        &self,
        client: &mut Client,
        headers: &Headers,
        call: Call<'_>,
        rows_path: &[String],
    ) -> Result<(Vec<Value<'static>>, Option<Warning>), Raised> {
        let Some(mut page_size) = call.limit else {
            return Err(Raised::value(format!(
                "{}: a connection table's read names its page size",
                call.field
            )));
        };
        let Some(cursor_type) = call.cursor_type else {
            return Err(Raised::value(format!(
                "{}: a connection table's pagination names the type of its `after` argument \
                 (cursor_type); refresh the source to introspect it",
                call.field
            )));
        };
        let by_edges = rows_path.ends_with(&["edges".to_owned(), "node".to_owned()]);
        let holders = &rows_path[..rows_path.len().saturating_sub(if by_edges { 2 } else { 1 })];
        let table = std::iter::once(call.field)
            .chain(holders.iter().map(String::as_str))
            .collect::<Vec<_>>()
            .join(".");
        let supplied: Vec<&Argument> = call
            .arguments
            .iter()
            .copied()
            .filter(|a| value::get(&call.variables, &a.remote).is_some())
            .collect();
        let mut rows: Vec<Value<'static>> = Vec::new();
        let mut cursor = Value::Null;
        let mut read = 0i64;
        let mut cut = None;
        loop {
            // One page, asked for again at half the size while the remote will not compute it.
            let connection = loop {
                let query = connection_query(
                    call.field,
                    &call.selections,
                    rows_path,
                    &supplied,
                    page_size,
                    cursor_type,
                );
                let mut variables = call.variables.clone();
                value::set(
                    &mut variables,
                    Cow::Borrowed(CURSOR_VAR.as_bytes()),
                    cursor.clone(),
                );
                let payload = Value::Map(vec![
                    named("query", Value::text(query)),
                    named("variables", Value::Map(variables)),
                ]);
                let answer = self.post(client, &payload, headers).await?;
                if PAGE_TOO_HEAVY.contains(&answer.status) {
                    if page_size > 1 {
                        page_size = (page_size / 2).max(1);
                        continue;
                    }
                    return Err(Raised::value(format!(
                        "graphql_remote {table}: the remote will not compute even one row of \
                         this table with the columns selected (it answered {}); register the \
                         table with fewer columns",
                        answer.status
                    )));
                }
                answer.succeeded()?;
                let data = safe_json(&answer)?;
                let errors = get_or_empty(&data, "errors")?.clone();
                if errors.truthy() {
                    for error in iterated(&errors)? {
                        error_code(&error)?;
                    }
                    refused_by(&errors)?;
                }
                let mut connection = get_or_empty(&data, "data")
                    .and_then(|d| get(d, call.field))?
                    .cloned()
                    .unwrap_or(Value::Null);
                for holder in holders {
                    if matches!(connection, Value::Null) {
                        break;
                    }
                    connection = get(&connection, holder)?.cloned().unwrap_or(Value::Null);
                }
                break connection;
            };
            if matches!(connection, Value::Null) {
                break;
            }
            let info = get_or_empty(&connection, "pageInfo")?.clone();
            let more = get(&info, "hasNextPage")?.is_some_and(Value::truthy);
            let page: Vec<Value<'static>> = if by_edges {
                let mut nodes = Vec::new();
                for edge in iterated(get_or_empty_list(&connection, "edges")?)? {
                    if edge.truthy() {
                        nodes.push(get(&edge, "node")?.cloned().unwrap_or(Value::Null));
                    }
                }
                nodes
            } else {
                iterated(get_or_empty_list(&connection, "nodes")?)?
            };
            let page: Vec<Value<'static>> = page
                .into_iter()
                .filter(|r| matches!(r, Value::Map(_)))
                .collect();
            let size = page.len() as i64;
            read += size;
            if let Some(most) = call.max_rows {
                if read >= most && (more || read > most) {
                    let kept = (size - (read - most)).max(0) as usize;
                    rows.extend(page.into_iter().take(kept));
                    cut = Some(cut_warning(&table, most));
                    break;
                }
            }
            rows.extend(page);
            if !more {
                break;
            }
            cursor = get(&info, "endCursor")?.cloned().unwrap_or(Value::Null);
        }
        flatten(&mut rows, &call.selections);
        Ok((rows, cut))
    }

    // -- the reads ---------------------------------------------------------------------------------

    /// A plain read of `spec` with the inputs `given` (by sql name), its rows those of `columns`.
    fn plain_call<'s>(
        &self,
        spec: &'s ReadSpec,
        selections: &[Selection],
        given: &Map,
    ) -> Call<'s> {
        let mut variables = Map::new();
        for (name, value) in given {
            let Some(argument) = spec
                .arguments
                .iter()
                .find(|a| a.name.as_bytes() == name.as_ref())
            else {
                continue;
            };
            if !matches!(value, Value::Null) {
                value::set(
                    &mut variables,
                    Cow::Owned(argument.remote.as_bytes().to_vec()),
                    value.clone().owned(),
                );
            }
        }
        Call {
            field: &spec.field,
            selections: selections.to_vec(),
            variables,
            arguments: spec.arguments.iter().collect(),
            rows_path: spec.rows_path.as_deref(),
            limit_arg: spec.limit_arg.as_deref(),
            cursor_type: spec.cursor_type.as_deref(),
            limit: Some(self.max_list_items),
            max_rows: Some(self.max_rows),
        }
    }

    /// The rows of `table` whose key is one of `values`, in one request (by_keys.key_request).
    async fn by_keys(
        &self,
        table: &Table,
        values: Vec<Value<'static>>,
        asked: &Asked,
    ) -> Result<Vec<Value<'static>>, Raised> {
        let (Some(fetch), Some(key_column)) = (&table.fetch, &table.key) else {
            return Err(Raised::value(
                "only a table with a loader key is read by its keys",
            ));
        };
        let key = fetch.key.clone().unwrap_or_default();
        let list = Value::List(values.clone());
        let sent = match fetch.style.as_str() {
            "where_in" => Value::Map(vec![named(&key, Value::Map(vec![named("_in", list)]))]),
            "filter_in" => {
                let op = fetch.op.clone().unwrap_or_default();
                Value::Map(vec![named(&key, Value::Map(vec![named(&op, list)]))])
            }
            "ids" => list,
            "entities" => {
                let on = fetch.on.clone().map_or(Value::Null, Value::text);
                Value::List(
                    values
                        .into_iter()
                        .map(|v| Value::Map(vec![named("__typename", on.clone()), named(&key, v)]))
                        .collect(),
                )
            }
            other => {
                return Err(Raised::value(format!(
                    "a key fetch of style {} is not one graphql_remote.by_keys builds",
                    python::repr_text(other.as_bytes())
                )))
            }
        };
        let argument = Argument {
            name: fetch.arg.clone(),
            remote: fetch.arg.clone(),
            gql_type: fetch.arg_type.clone(),
        };
        let connection = fetch.own && table.read.rows_path.is_some();
        let call = Call {
            field: &fetch.field,
            selections: fetch.selections.clone(),
            variables: vec![named(&fetch.arg, sent)],
            arguments: vec![&argument],
            rows_path: if fetch.own {
                table.read.rows_path.as_deref()
            } else {
                None
            },
            limit_arg: if connection {
                table.read.limit_arg.as_deref()
            } else {
                None
            },
            cursor_type: if connection {
                table.read.cursor_type.as_deref()
            } else {
                None
            },
            limit: connection.then_some(self.max_list_items),
            max_rows: None,
        };
        let (rows, _) = self.rows(call, asked).await?;
        Ok(rows
            .into_iter()
            .filter(|r| matches!(r, Value::Map(map) if value::get(map, key_column).is_some()))
            .collect())
    }

    pub async fn table(
        &self,
        name: &str,
        inputs: Map<'static>,
        keys: Option<&Map<'static>>,
        context: &Value<'static>,
        schema: Arc<Schema>,
        asked: &Asked,
    ) -> Result<Read, Raised> {
        let table = self.tables.get(name).ok_or_else(|| Raised::key(name))?;
        let mut rows = Rows::as_given(schema, &table.columns)?;
        if let Some(keys) = keys {
            let key_column = table.key.clone().unwrap_or_default();
            let mut wanted: Vec<(String, Option<Key>)> = Vec::with_capacity(keys.len());
            let mut values = Vec::new();
            let mut sent = HashSet::new();
            for (hashed, given) in keys {
                let value = match given {
                    Value::Map(fields) => value::get(fields, &key_column),
                    other => return Err(no_attribute(other, "get")),
                };
                let Some(value) = value.filter(|v| !matches!(v, Value::Null)) else {
                    return Err(Raised::value(format!(
                        "{name}: a loader key gives no {key_column}: {}",
                        python::repr(given)
                    )));
                };
                let found = key(value)?;
                if found.is_none() || sent.insert(found.clone()) {
                    values.push(value.clone());
                }
                wanted.push((python::shown(hashed), found));
            }
            let answered = self.by_keys(table, values, asked).await?;
            let mut by_value: HashMap<Key, Vec<usize>> = HashMap::new();
            for (at, row) in answered.iter().enumerate() {
                let value = row.get(&key_column).unwrap_or(&Value::Null);
                if let Some(found) = key(value)? {
                    by_value.entry(found).or_default().push(at);
                }
            }
            for (hashed, found) in wanted {
                for &at in found.and_then(|f| by_value.get(&f)).into_iter().flatten() {
                    if let Value::Map(row) = &answered[at] {
                        rows.row(row, Some(&hashed))?;
                    }
                }
            }
            return Ok(Read {
                batches: rows.finish(),
                warning: None,
            });
        }
        let keyed = match &table.key {
            None => None,
            Some(key_column) => match value::get(&inputs, key_column) {
                Some(value) if !matches!(value, Value::Null) => Some(vec![value.clone()]),
                _ => filtered_keys(key_column, context)?,
            },
        };
        let (answered, warning) = match keyed {
            Some(values) => (self.by_keys(table, values, asked).await?, None),
            None => {
                let call = self.plain_call(&table.read, &table.selections, &inputs);
                self.rows(call, asked).await?
            }
        };
        for row in &answered {
            if let Value::Map(row) = row {
                rows.row(row, None)?;
            }
        }
        Ok(Read {
            batches: rows.finish(),
            warning,
        })
    }

    pub async fn query(
        &self,
        name: &str,
        given: Map<'static>,
        schema: Arc<Schema>,
        asked: &Asked,
    ) -> Result<Read, Raised> {
        let query = self.queries.get(name).ok_or_else(|| Raised::key(name))?;
        let table = self
            .tables
            .get(&query.table)
            .ok_or_else(|| Raised::key(&query.table))?;
        let call = self.plain_call(&query.read, &table.selections, &given);
        let (answered, warning) = self.rows(call, asked).await?;
        let mut rows = Rows::as_given(schema, &table.columns)?;
        for row in &answered {
            if let Value::Map(row) = row {
                rows.row(row, None)?;
            }
        }
        Ok(Read {
            batches: rows.finish(),
            warning,
        })
    }

    // -- a command ---------------------------------------------------------------------------------

    /// The mutation `name` called with `given` (by sql name): its answer.
    async fn mutated(
        &self,
        name: &str,
        given: Map<'static>,
        asked: &Asked,
    ) -> Result<(Value<'static>, bool), Raised> {
        let command = self.commands.get(name).ok_or_else(|| Raised::key(name))?;
        let mut variables = Map::new();
        for (given_name, value) in given {
            if matches!(value, Value::Null) {
                continue;
            }
            let argument = command
                .arguments
                .iter()
                .find(|a| a.name.as_bytes() == given_name.as_ref())
                .ok_or_else(|| Raised::key(&python::shown(&given_name)))?;
            value::set(
                &mut variables,
                Cow::Owned(argument.remote.as_bytes().to_vec()),
                value,
            );
        }
        let passed: Vec<&Argument> = variables
            .iter()
            .filter_map(|(remote, _)| {
                command
                    .arguments
                    .iter()
                    .find(|a| a.remote.as_bytes() == remote.as_ref())
            })
            .collect();
        let (head, call) = if passed.is_empty() {
            (String::new(), String::new())
        } else {
            let declared: Vec<String> = passed
                .iter()
                .map(|a| format!("${}: {}", a.remote, a.gql_type))
                .collect();
            let call: Vec<String> = passed
                .iter()
                .map(|a| format!("{}: ${}", a.remote, a.remote))
                .collect();
            (
                format!("({})", declared.join(", ")),
                format!("({})", call.join(", ")),
            )
        };
        let answer = if command.answer.is_empty() {
            String::new()
        } else {
            format!(" {}", command.answer)
        };
        let document = format!("mutation{head} {{ {name}{call}{answer} }}");
        let payload = Value::Map(vec![
            named("query", Value::text(document)),
            named("variables", Value::Map(variables)),
        ]);
        let headers = self.headers(asked).await?;
        let answer = self
            .client()
            .request(
                "POST",
                Url::parse(&self.url)?,
                &headers,
                Some(&json_body(&payload)?),
            )
            .await?;
        answer.succeeded()?;
        let body = safe_json(&answer)?;
        if let Some(errors) = get(&body, "errors")?.filter(|e| e.truthy()) {
            return Err(Raised::value(format!(
                "{name}: the remote refused the mutation: {}",
                python::repr(errors)
            )));
        }
        let answered = get_or_empty(&body, "data")
            .and_then(|data| get(data, name))?
            .cloned()
            .unwrap_or(Value::Null);
        Ok((answered, command.rows))
    }

    /// A command that answers with one value: that value.
    pub async fn command(
        &self,
        name: &str,
        given: Map<'static>,
        asked: &Asked,
    ) -> Result<Value<'static>, Raised> {
        let (answered, rows) = self.mutated(name, given, asked).await?;
        if !rows {
            return Ok(answered);
        }
        let rows = match answered {
            Value::List(items) => items,
            other => vec![other],
        };
        Ok(Value::List(
            rows.into_iter()
                .filter(|r| matches!(r, Value::Map(_)))
                .collect(),
        ))
    }

    /// A command that answers with its table's rows: those rows.
    pub async fn command_rows(
        &self,
        name: &str,
        given: Map<'static>,
        schema: Arc<Schema>,
        asked: &Asked,
    ) -> Result<Read, Raised> {
        let returned = self.commands.get(name).ok_or_else(|| Raised::key(name))?;
        if !returned.rows {
            return Err(Raised::new(
                "TypeError",
                format!("{name}: its answer is one value, not rows"),
            ));
        }
        let Value::List(answered) = self.command(name, given, asked).await? else {
            unreachable!("a command answering rows answers a list")
        };
        // The rows' columns are those of the table the command answers with: its schema's fields.
        let columns: Vec<Column> = schema
            .fields()
            .iter()
            .map(|f| Column {
                name: f.name().clone(),
                kind: Type::Json,
            })
            .collect();
        let mut rows = Rows::as_given(schema, &columns)?;
        for row in &answered {
            if let Value::Map(row) = row {
                rows.row(row, None)?;
            }
        }
        Ok(Read {
            batches: rows.finish(),
            warning: None,
        })
    }
}

/// `value.get(name) or []`.
fn get_or_empty_list<'v>(
    value: &'v Value<'static>,
    name: &str,
) -> Result<&'v Value<'static>, Raised> {
    static EMPTY: Value<'static> = Value::List(Vec::new());
    Ok(get(value, name)?.filter(|v| v.truthy()).unwrap_or(&EMPTY))
}

/// The key values a read's filters hold its rows to -- the first `eq` or `in` on the table's loader
/// key -- or None where none does (discovered._filtered_keys).
fn filtered_keys(
    key_column: &str,
    context: &Value<'static>,
) -> Result<Option<Vec<Value<'static>>>, Raised> {
    let Some(Value::List(filters)) = context.get("filters") else {
        return Ok(None);
    };
    for filter in filters {
        if filter.get("column").and_then(Value::as_str) != Some(key_column) {
            continue;
        }
        let value = filter.get("value").cloned().unwrap_or(Value::Null);
        match filter.get("op").and_then(Value::as_str) {
            Some("eq") => return Ok(Some(vec![value])),
            Some("in") => {
                let mut seen = HashSet::new();
                let mut values = Vec::new();
                for item in iterated(&value)? {
                    let found = key(&item)?;
                    if found.is_none() || seen.insert(found) {
                        values.push(item);
                    }
                }
                return Ok(Some(values));
            }
            _ => {}
        }
    }
    Ok(None)
}

/// The warning a read cut at `max_rows` carries (executor.answer_row_cut_warning).
fn cut_warning(table: &str, max_rows: i64) -> Warning {
    let field = |name: &'static str, value| (Cow::Borrowed(name.as_bytes()), value);
    vec![
        field("code", Value::text("api.answer_row_cut")),
        field(
            "params",
            Value::Map(vec![
                field("table", Value::text(table)),
                field("max_rows", Value::Int(max_rows)),
            ]),
        ),
        field(
            "message",
            Value::text(format!(
                "the answer for {table} was cut at max_rows={max_rows}: the remote has more. \
                 Raise graphql_remote.max_rows to read it all."
            )),
        ),
    ]
}
