// A source's saved operations, as Provisa hands them to its worker (provisa/openapi/code_source.py's
// `operations`): what each table, query and command is called through. No credential is in it: the
// source's is named as the declared secret it is read from at each call.

use std::collections::HashMap;

use crate::http::Headers;
use crate::python;
use crate::rows::{Column, Type};
use crate::value::{Map, Value};

/// A document that is not one, said to whoever started the worker.
type Read<T> = Result<T, String>;

pub struct Document {
    pub source_id: String,
    pub base_url: String,
    pub auth: Option<Auth>,
    pub headers: Headers,
    pub user_agent: String,
    pub tables: HashMap<String, Table>,
    pub queries: HashMap<String, Endpoint>,
    pub commands: HashMap<String, Command>,
}

/// A credential: the declared secret it is read from, or the text it is.
pub enum Held {
    Secret(String),
    Text(String),
}

pub enum Auth {
    Bearer(Held),
    Basic {
        username: String,
        password: Held,
    },
    ApiKey {
        name: String,
        key: Held,
    },
    ClientCredentials {
        id: String,
        secret: Held,
        token_url: String,
        scope: Option<String>,
        params: Vec<(String, String)>,
    },
}

pub struct Table {
    pub endpoint: Endpoint,
    pub loader: Option<Loader>,
}

/// How a table's rows are fetched by a list of one column's values, in one call.
pub struct Loader {
    pub key: String,
    /// The operation's name, for a message.
    pub operation: String,
    /// The parameter the values are sent in; None: the body is the list itself.
    pub parameter: Option<String>,
    pub sent: Sent,
    pub endpoint: Endpoint,
}

pub enum Sent {
    Body,
    Repeated,
    Joined(String),
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Place {
    Query,
    Path,
    Header,
    Body,
}

/// A parameter an endpoint takes: the column it is given under, and the name it is sent under.
pub struct Parameter {
    pub column: String,
    pub name: String,
    pub place: Place,
}

pub struct Endpoint {
    pub table: String,
    pub method: String,
    pub path: String,
    pub columns: Vec<Column>,
    pub parameters: Vec<Parameter>,
    pub defaults: Map<'static>,
    pub paging: Option<Paging>,
    /// The dotted path of the answer's rows.
    pub root: Option<String>,
    pub headers: Headers,
    /// Whether the body is its one parameter's value, and not an object of parameters.
    pub list_body: bool,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Pages {
    One,
    Link,
    Cursor,
    Offset,
    LastRow,
    Number,
}

pub struct Paging {
    pub kind: Pages,
    pub cursor_field: Option<String>,
    pub cursor_param: Option<String>,
    pub page_param: Option<String>,
    pub page_size_param: Option<String>,
    pub page_size: usize,
    pub max_pages: usize,
}

pub enum Encoding {
    Json,
    Form,
    /// The file properties, each with the type its part is sent as.
    Multipart(Vec<(String, String)>),
}

pub struct Command {
    pub method: String,
    pub path: String,
    pub server: Option<String>,
    pub headers: Headers,
    pub encoding: Encoding,
    /// Whether it answers with a file.
    pub binary: bool,
}

fn field<'v>(value: &'v Value<'static>, name: &str) -> Read<&'v Value<'static>> {
    value
        .get(name)
        .ok_or_else(|| format!("the operations have no {name}"))
}

fn as_text(value: &Value, name: &str) -> Read<String> {
    value
        .as_str()
        .map(str::to_owned)
        .ok_or_else(|| format!("{name} is not a text"))
}

fn text(value: &Value<'static>, name: &str) -> Read<String> {
    as_text(field(value, name)?, name)
}

fn maybe(value: &Value<'static>, name: &str) -> Read<Option<String>> {
    match field(value, name)? {
        Value::Null => Ok(None),
        held => as_text(held, name).map(Some),
    }
}

fn flag(value: &Value<'static>, name: &str) -> Read<bool> {
    match field(value, name)? {
        Value::Bool(b) => Ok(*b),
        _ => Err(format!("{name} is not true or false")),
    }
}

fn count(value: &Value<'static>, name: &str) -> Read<usize> {
    match field(value, name)? {
        Value::Int(i) => usize::try_from(*i).map_err(|_| format!("{name} is below zero")),
        _ => Err(format!("{name} is not a count")),
    }
}

fn map<'v>(value: &'v Value<'static>, name: &str) -> Read<&'v Map<'static>> {
    match field(value, name)? {
        Value::Map(map) => Ok(map),
        _ => Err(format!("{name} is not an object")),
    }
}

fn list<'v>(value: &'v Value<'static>, name: &str) -> Read<&'v [Value<'static>]> {
    match field(value, name)? {
        Value::List(items) => Ok(items),
        _ => Err(format!("{name} is not a list")),
    }
}

fn texts(value: &Value<'static>, name: &str) -> Read<Vec<(String, String)>> {
    map(value, name)?
        .iter()
        .map(|(k, v)| Ok((python::shown(k), as_text(v, name)?)))
        .collect()
}

fn each<T>(
    value: &Value<'static>,
    name: &str,
    read: fn(&Value<'static>) -> Read<T>,
) -> Read<HashMap<String, T>> {
    map(value, name)?
        .iter()
        .map(|(k, v)| Ok((python::shown(k), read(v)?)))
        .collect()
}

fn held(value: &Value<'static>, name: &str) -> Read<Held> {
    match field(value, name)? {
        named @ Value::Map(_) => Ok(Held::Secret(text(named, "$secret")?)),
        given => as_text(given, name).map(Held::Text),
    }
}

fn auth(value: &Value<'static>) -> Read<Option<Auth>> {
    let value = match field(value, "auth")? {
        Value::Null => return Ok(None),
        value => value,
    };
    Ok(Some(match text(value, "type")?.as_str() {
        "bearer" => Auth::Bearer(held(value, "token")?),
        "basic" => Auth::Basic {
            username: text(value, "username")?,
            password: held(value, "password")?,
        },
        "api_key" => Auth::ApiKey {
            name: text(value, "name")?,
            key: held(value, "key")?,
        },
        "oauth2_client_credentials" => Auth::ClientCredentials {
            id: text(value, "client_id")?,
            secret: held(value, "client_secret")?,
            token_url: text(value, "token_url")?,
            scope: if value.get("scope").is_some() {
                maybe(value, "scope")?
            } else {
                None
            },
            params: if value.get("token_params").is_some() {
                texts(value, "token_params")?
            } else {
                Vec::new()
            },
        },
        other => return Err(format!("auth type {other:?} is not one served")),
    }))
}

fn endpoint(value: &Value<'static>) -> Read<Endpoint> {
    let mut columns = Vec::new();
    let mut parameters = Vec::new();
    for column in list(value, "columns")? {
        let name = text(column, "name")?;
        let kind = Type::named(&text(column, "type")?).map_err(|raised| raised.text)?;
        if let Some(place) = maybe(column, "param_type")? {
            parameters.push(Parameter {
                name: maybe(column, "param_name")?
                    .filter(|n| !n.is_empty())
                    .unwrap_or_else(|| name.clone()),
                column: name.clone(),
                place: match place.as_str() {
                    "query" => Place::Query,
                    "path" => Place::Path,
                    "header" => Place::Header,
                    "body" => Place::Body,
                    other => return Err(format!("parameter {name}: {other:?} is no place of one")),
                },
            });
        }
        columns.push(Column { name, kind });
    }
    let paging = match field(value, "pagination")? {
        Value::Null => None,
        paging => Some(Paging {
            kind: match maybe(paging, "type")?.as_deref() {
                None => Pages::One,
                Some("link_header") => Pages::Link,
                Some("cursor") => Pages::Cursor,
                Some("offset") => Pages::Offset,
                Some("last_row") => Pages::LastRow,
                Some("page_number") => Pages::Number,
                Some(other) => return Err(format!("paging type {other:?} is not one served")),
            },
            cursor_field: maybe(paging, "cursor_field")?.filter(|n| !n.is_empty()),
            cursor_param: maybe(paging, "cursor_param")?.filter(|n| !n.is_empty()),
            page_param: maybe(paging, "page_param")?.filter(|n| !n.is_empty()),
            page_size_param: maybe(paging, "page_size_param")?.filter(|n| !n.is_empty()),
            page_size: count(paging, "page_size")?,
            max_pages: count(paging, "max_pages")?,
        }),
    };
    Ok(Endpoint {
        table: text(value, "table")?,
        method: text(value, "method")?,
        path: text(value, "path")?,
        columns,
        parameters,
        defaults: map(value, "defaults")?.clone(),
        paging,
        root: maybe(value, "root")?,
        headers: Headers(texts(value, "headers")?),
        list_body: flag(value, "list_body")?,
    })
}

fn table(value: &Value<'static>) -> Read<Table> {
    let loader = match field(value, "loader")? {
        Value::Null => None,
        loader => Some(Loader {
            key: text(loader, "key")?,
            operation: text(loader, "operation")?,
            parameter: maybe(loader, "parameter")?,
            sent: match (flag(loader, "body")?, maybe(loader, "separator")?) {
                (true, _) => Sent::Body,
                (false, None) => Sent::Repeated,
                (false, Some(separator)) => Sent::Joined(separator),
            },
            endpoint: endpoint(field(loader, "endpoint")?)?,
        }),
    };
    Ok(Table {
        endpoint: endpoint(field(value, "endpoint")?)?,
        loader,
    })
}

fn command(value: &Value<'static>) -> Read<Command> {
    Ok(Command {
        method: text(value, "method")?,
        path: text(value, "path")?,
        server: maybe(value, "server")?.filter(|s| !s.is_empty()),
        headers: Headers(texts(value, "headers")?),
        encoding: match text(value, "encoding")?.as_str() {
            "json" => Encoding::Json,
            "form" => Encoding::Form,
            "multipart" => Encoding::Multipart(texts(value, "files")?),
            other => return Err(format!("a body's encoding {other:?} is not one served")),
        },
        binary: flag(value, "binary")?,
    })
}

impl Document {
    pub fn read(value: &Value<'static>) -> Read<Self> {
        match text(value, "type")?.as_str() {
            "openapi" => {}
            other => return Err(format!("source type {other:?} is not one served")),
        }
        Ok(Self {
            source_id: text(value, "source_id")?,
            base_url: text(value, "base_url")?,
            auth: auth(value)?,
            headers: Headers(texts(value, "headers")?),
            user_agent: text(value, "user_agent")?,
            tables: each(value, "tables", table)?,
            queries: each(value, "queries", endpoint)?,
            commands: each(value, "commands", command)?,
        })
    }
}
