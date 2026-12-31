// An OpenAPI source served: its tables' reads, the reads by keys, its queries and its commands
// (what provisa/openapi/code_source.py's Python code did, each step in its order).

use std::borrow::Cow;
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use arrow::datatypes::Schema;
use arrow::record_batch::RecordBatch;

use crate::body::{self, Fields, File};
use crate::document::{
    Auth, Command, Document, Encoding, Endpoint, Held, Loader, Pages, Place, Sent, Table,
};
use crate::http::{withheld, Answer, Body, Client, Headers, Wording};
use crate::key::{key, Key};
use crate::python::{self, Raised};
use crate::rows::{at_path, coerced, items, Rows};
use crate::secret::{self, Asked};
use crate::url::{shown_address, Params, Url};
use crate::value::{self, dumps, parse, set, Form, Map, Value};
use crate::wait;

const TRIES: usize = 3;
/// How long each operation of a call's socket may take.
pub const LIMIT: Duration = Duration::from_secs(30);
/// How long a read may take in all, each of its pages with it.
pub const IN_ALL: Duration = Duration::from_secs(90);
/// How long each operation of a token's request may take.
const TOKEN_LIMIT: Duration = Duration::from_secs(10);
/// A token this close to lapsing is not sent.
const TOKEN_MARGIN: Duration = Duration::from_secs(30);
/// How much of an answer that is not JSON its error quotes.
const QUOTED: usize = 300;
/// The argument an operation's body is given as.
const BODY: &str = "body";
/// What a body that is the list of keys itself is given under.
const KEYS: &str = "keys";
const JSON: &str = "application/json";

/// A warning a read's answer carries, as the wire carries it.
pub type Warning = Map<'static>;

/// What one read answered: its batches, each refused one where it stands, and its warning.
pub struct Read {
    pub batches: Vec<Result<RecordBatch, Raised>>,
    pub warning: Option<Warning>,
}

pub struct Source {
    document: Document,
    /// The tokens held, by the credential that obtained them.
    tokens: Mutex<HashMap<Vec<String>, (String, Instant)>>,
}

/// A credential as a call carries it: the source's, its secret read now.
struct Credential<'d> {
    auth: Option<(&'d Auth, String)>,
}

/// An answer cut at its last page allowed, with more to read.
struct Cut {
    pages: usize,
    rows: usize,
}

fn call_failed(text: String) -> Raised {
    Raised::new("ApiCallError", text)
}

/// A value as a query parameter or a form field is written.
fn written(value: &Value) -> Result<String, Raised> {
    Ok(match value {
        Value::Null => String::new(),
        Value::Bool(b) => if *b { "true" } else { "false" }.to_owned(),
        _ => python::utf8(&python::str_of(value))?.to_owned(),
    })
}

fn set_param(params: &mut Params, name: &str, value: &Value) -> Result<(), Raised> {
    let values = match value {
        Value::List(items) => items.iter().map(written).collect::<Result<_, _>>()?,
        value => vec![written(value)?],
    };
    match params.iter_mut().find(|(n, _)| n == name) {
        Some(held) => held.1 = values,
        None => params.push((name.to_owned(), values)),
    }
    Ok(())
}

/// An answer's body as JSON, or as the error that says what it answered.
pub fn decoded(answer: &Answer) -> Result<Value<'_>, Raised> {
    let quoted = |raised: Raised| {
        if raised.kind != "JSONDecodeError" {
            return raised;
        }
        let kind = answer.header("content-type").filter(|k| !k.is_empty());
        let start: String = answer.text().chars().take(QUOTED).collect();
        Raised::new(
            "ApiAnswerNotJson",
            format!(
                "{} {} answered {} {}, not JSON ({}): {}",
                answer.method,
                shown_address(&answer.url.to_string()),
                answer.status,
                kind.as_deref().unwrap_or("with no content type"),
                raised.text,
                python::repr_text(start.as_bytes())
            ),
        )
    };
    match python::json_text(&answer.body)? {
        Cow::Borrowed(text) => parse(text).map_err(quoted),
        Cow::Owned(text) => parse(&text).map(Value::owned).map_err(quoted),
    }
}

/// One request of an API call, made again after a refusal that may pass: 429, or the server's own
/// (the API caller's ``_request_with_retry``): a 404 raised by name, any other failure as
/// ``raise_for_status`` raises it, but one `refused` tells in the source's own words.
pub async fn answered(
    client: &mut Client,
    method: &str,
    url: &str,
    params: &Params,
    headers: &Headers,
    body: Option<&Body>,
    refused: impl Fn(&Answer) -> Result<(), Raised>,
) -> Result<Answer, Raised> {
    for attempt in 1.. {
        let url = Url::parse(url)?.with_params(params)?;
        let answer = client.request(method, url, headers, body).await?;
        if answer.status == 404 {
            let shown = shown_address(&answer.url.to_string());
            return Err(Raised::new(
                "ApiNotFoundError",
                format!("404 Not Found: {shown}"),
            ));
        }
        refused(&answer)?;
        if answer.status != 429 && answer.status < 500 {
            answer.succeeded()?;
            return Ok(answer);
        }
        let asked = answer.header("retry-after");
        let named = asked
            .as_ref()
            .map_or(String::new(), |asked| format!(" (Retry-After: {asked})"));
        let wait = match &asked {
            None => f64::from(1 << (attempt - 1)),
            Some(asked) => wait::asked(asked, chrono::Utc::now()).ok_or_else(|| {
                call_failed(format!(
                    "API call refused with an unreadable wait: {}{named}",
                    answer.status
                ))
            })?,
        };
        if wait > IN_ALL.as_secs_f64() {
            return Err(call_failed(format!(
                "API call refused for longer than a call may take ({}s): {}{named}",
                IN_ALL.as_secs(),
                answer.status
            )));
        }
        if attempt == TRIES {
            let said: String = answer.text().chars().take(200).collect();
            return Err(call_failed(format!(
                "API call failed after {TRIES} retries: {}{named} {said}",
                answer.status
            )));
        }
        tokio::time::sleep(Duration::from_secs_f64(wait)).await;
    }
    unreachable!("the last try returns")
}

/// The address of the `rel="next"` link of a `Link` header.
fn next_link(link: &str) -> Option<String> {
    link.match_indices('<').find_map(|(at, _)| {
        let (address, rest) = link[at + 1..].split_once('>')?;
        let rest = rest.strip_prefix(';')?.trim_start();
        (!address.is_empty() && rest.starts_with("rel=\"next\"")).then(|| address.to_owned())
    })
}

fn is_short(endpoint: &Endpoint, page: &Value, size: usize) -> Result<bool, Raised> {
    Ok(matches!(at_path(page, endpoint.root.as_deref())?, Value::List(rows) if rows.len() < size))
}

/// The `field` of the last row of a full page: what the next page starts after.
fn last_row(endpoint: &Endpoint, page: &Value, field: &str) -> Result<Vec<String>, Raised> {
    let last = match at_path(page, endpoint.root.as_deref())? {
        Value::List(rows) => rows.last(),
        _ => None,
    };
    match last.and_then(|row| row.get(field)).filter(|v| !matches!(v, Value::Null)) {
        Some(found) => {
            let mut params = Params::new();
            set_param(&mut params, field, found)?;
            Ok(params.remove(0).1)
        }
        None => Err(call_failed(format!(
            "{}: its paging starts each page after the last row's {}, and the last row of a page has none",
            endpoint.table,
            python::repr_text(field.as_bytes())
        ))),
    }
}

/// Where the next page starts, as `page` answers it at the dotted `field`.
fn answered_cursor<'v, 'a>(page: &'v Value<'a>, field: &str) -> &'v Value<'a> {
    field
        .split('.')
        .try_fold(page, |at, part| at.get(part))
        .unwrap_or(&Value::Null)
}

/// A call as it is sent.
struct Prepared {
    url: String,
    params: Params,
    headers: Headers,
    body: Option<Body>,
}

impl Source {
    pub fn new(document: Document) -> Self {
        Self {
            document,
            tokens: Mutex::default(),
        }
    }

    fn client(&self) -> Client {
        Client::new(LIMIT, Wording::Async, &self.document.user_agent)
    }

    // -- the credential ----------------------------------------------------------------------------------

    /// The source's credential, its secret read from Provisa now: a rotated one is the next call's.
    async fn credential(&self, asked: &Asked) -> Result<Credential<'_>, Raised> {
        let Some(auth) = &self.document.auth else {
            return Ok(Credential { auth: None });
        };
        let held = match auth {
            Auth::Bearer(held)
            | Auth::Basic { password: held, .. }
            | Auth::ApiKey { key: held, .. }
            | Auth::ClientCredentials { secret: held, .. } => held,
        };
        let secret = match held {
            Held::Secret(name) => secret::get(name, asked).await?,
            Held::Text(text) => text.clone(),
        };
        Ok(Credential {
            auth: Some((auth, secret)),
        })
    }

    async fn apply(
        &self,
        credential: &Credential<'_>,
        headers: &mut Headers,
    ) -> Result<(), Raised> {
        let Some((auth, secret)) = &credential.auth else {
            return Ok(());
        };
        match auth {
            Auth::Bearer(_) => headers.set(
                "Authorization",
                format!("Bearer {}", secret::resolved(secret)?),
            ),
            Auth::Basic { username, .. } => {
                let password = secret::resolved(secret)?;
                headers.set(
                    "Authorization",
                    body::basic(&secret::resolved(username)?, &password),
                );
            }
            Auth::ApiKey { name, .. } => headers.set(name.clone(), secret::resolved(secret)?),
            Auth::ClientCredentials {
                id,
                token_url,
                scope,
                params,
                ..
            } => {
                let (id, secret) = (secret::resolved(id)?, secret::resolved(secret)?);
                let token = self
                    .token(id, secret, token_url, scope.as_deref(), params)
                    .await?;
                headers.set("Authorization", format!("Bearer {token}"));
            }
        }
        Ok(())
    }

    /// An OAuth2 client credentials token, held until shortly before its issuer says it lapses.
    async fn token(
        &self,
        id: String,
        secret: String,
        token_url: &str,
        scope: Option<&str>,
        extra: &[(String, String)],
    ) -> Result<String, Raised> {
        let holder = vec![id.clone(), secret.clone()];
        if let Some((token, lapses)) = self.tokens.lock().expect("no holder panics").get(&holder) {
            if Instant::now() + TOKEN_MARGIN < *lapses {
                return Ok(token.clone());
            }
        }
        let mut fields: Fields = vec![
            ("grant_type".into(), "client_credentials".into()),
            ("client_id".into(), id),
            ("client_secret".into(), secret),
        ];
        if let Some(scope) = scope {
            fields.push(("scope".into(), scope.to_owned()));
        }
        for (name, value) in extra {
            body::set(&mut fields, name.clone(), value.clone());
        }
        let form = Body {
            content_type: "application/x-www-form-urlencoded".into(),
            bytes: body::form(&fields).into(),
        };
        let mut client = Client::new(TOKEN_LIMIT, Wording::Blocking, &self.document.user_agent);
        let answer = client
            .request(
                "POST",
                Url::parse(token_url)?,
                &Headers::default(),
                Some(&form),
            )
            .await?;
        answer.succeeded()?;
        let text = python::json_text(&answer.body)?;
        let answered = parse(&text)?;
        if !matches!(answered, Value::Map(_)) {
            let kind = python::type_name(&answered);
            return Err(Raised::new(
                "AttributeError",
                format!("'{kind}' object has no attribute 'get'"),
            ));
        }
        let token = answered
            .get("access_token")
            .ok_or_else(|| Raised::key("access_token"))?;
        let token = python::string(token);
        // An issuer that states no life gives nothing to hold the token by: it is asked again at
        // the next call.
        let life = answered
            .get("expires_in")
            .and_then(|life| python::float_of(life).ok())
            .filter(|life| *life > 0.0);
        if let Some(lapses) = life.map(|s| Instant::now() + Duration::from_secs_f64(s.min(1e9))) {
            self.tokens
                .lock()
                .expect("no holder panics")
                .insert(holder, (token.clone(), lapses));
        }
        Ok(token)
    }

    // -- a read ----------------------------------------------------------------------------------------------

    async fn prepared(
        &self,
        endpoint: &Endpoint,
        params: &Map<'static>,
        credential: &Credential<'_>,
    ) -> Result<Prepared, Raised> {
        let mut url = endpoint.path.clone();
        let mut query = Params::new();
        let mut headers = endpoint.headers.clone();
        let mut parts: Map = Vec::new();
        for parameter in &endpoint.parameters {
            let given = value::get(params, &parameter.name).filter(|v| v.truthy());
            let given = given.or_else(|| value::get(params, &parameter.column));
            let Some(given) = given.filter(|v| !matches!(v, Value::Null)) else {
                continue;
            };
            match parameter.place {
                Place::Query => set_param(&mut query, &parameter.name, given)?,
                Place::Path => {
                    let text = python::str_of(given);
                    url = url.replace(&format!("{{{}}}", parameter.name), python::utf8(&text)?);
                }
                Place::Header => headers.set(parameter.name.clone(), python::string(given)),
                Place::Body => set(
                    &mut parts,
                    parameter.name.clone().into_bytes().into(),
                    given.clone(),
                ),
            }
        }
        let base = secret::resolved(&self.document.base_url)?;
        if url.is_empty() {
            url = base;
        } else if !url.starts_with("http") {
            url = format!(
                "{}/{}",
                base.trim_end_matches('/'),
                url.trim_start_matches('/')
            );
        }
        headers.update(&self.document.headers);
        self.apply(credential, &mut headers).await?;
        let sent = if endpoint.list_body {
            let named: Vec<String> = parts
                .iter()
                .map(|(name, _)| python::repr_text(name))
                .collect();
            match <[_; 1]>::try_from(parts) {
                Ok([(_, value)]) => Some(value),
                Err(_) => {
                    return Err(Raised::value(format!(
                        "api endpoint {}: a json_value body is one parameter's value, and the call gives [{}]",
                        python::repr_text(endpoint.table.as_bytes()),
                        named.join(", ")
                    )))
                }
            }
        } else {
            (!parts.is_empty()).then_some(Value::Map(parts))
        };
        let body = sent.map(|value| json_body(&value)).transpose()?;
        Ok(Prepared {
            url,
            params: query,
            headers,
            body,
        })
    }

    /// One page's request, again after a refusal that may pass: 429, or the server's own.
    async fn answered(
        &self,
        client: &mut Client,
        method: &str,
        call: &Prepared,
        url: &str,
    ) -> Result<Answer, Raised> {
        // A next page's address is the answer's: elsewhere, the credential does not go with it.
        let own = Url::parse(&call.url)?;
        let headers = if !own.same_server(&Url::parse(url)?) {
            call.headers.without_secrets()
        } else {
            call.headers.clone()
        };
        let settled =
            |answer: &Answer| match withheld(&own, &answer.url, &call.headers, answer.status) {
                Some(kept) => Err(Raised::new(
                    "HTTPStatusError",
                    format!("{} answered {}; {kept}", answer.url.server(), answer.status),
                )),
                None => Ok(()),
            };
        answered(
            client,
            method,
            url,
            &call.params,
            &headers,
            call.body.as_ref(),
            settled,
        )
        .await
    }

    /// The pages of a call, each given to `take` as it arrives, which answers how many rows it
    /// holds. What `take` refuses is raised once every page has come: a page that does not come is
    /// the failure there is then.
    async fn pages(
        &self,
        endpoint: &Endpoint,
        mut call: Prepared,
        take: &mut (dyn FnMut(&Value) -> Result<usize, Raised> + Send),
    ) -> Result<Option<Cut>, Raised> {
        let mut client = self.client();
        let method = &endpoint.method;
        let mut refused: Option<Raised> = None;
        let (mut taken, mut rows, mut last) = (0, 0, 0);
        let mut took = |page: &Value, refused: &mut Option<Raised>| {
            taken += 1;
            if refused.is_none() {
                match take(page) {
                    Ok(held) => {
                        last = held;
                        rows += held;
                    }
                    Err(raised) => *refused = Some(raised),
                }
            }
        };
        let mut more = None;
        let paging = endpoint.paging.as_ref();
        match paging.filter(|p| p.kind != Pages::One) {
            None => {
                let answer = self.answered(&mut client, method, &call, &call.url).await?;
                took(&decoded(&answer)?, &mut refused);
            }
            Some(paging) => {
                let (size, most) = (paging.page_size, paging.max_pages);
                let named = |name: &Option<String>, usual: &str| {
                    name.clone().unwrap_or_else(|| usual.to_owned())
                };
                let sized = Value::Int(size as i64);
                let mut url = call.url.clone();
                match paging.kind {
                    Pages::Cursor => {
                        if let Some(name) = &paging.page_size_param {
                            set_param(&mut call.params, name, &sized)?;
                        }
                    }
                    Pages::LastRow => set_param(
                        &mut call.params,
                        &named(&paging.page_size_param, "limit"),
                        &sized,
                    )?,
                    _ => {}
                }
                for number in 0..most {
                    let at = |n: usize| Value::Int(n as i64);
                    match paging.kind {
                        Pages::Offset => {
                            set_param(
                                &mut call.params,
                                &named(&paging.page_size_param, "limit"),
                                &sized,
                            )?;
                            set_param(
                                &mut call.params,
                                &named(&paging.page_param, "offset"),
                                &at(number * size),
                            )?;
                        }
                        Pages::Number => {
                            set_param(
                                &mut call.params,
                                &named(&paging.page_param, "page"),
                                &at(number + 1),
                            )?;
                            set_param(
                                &mut call.params,
                                &named(&paging.page_size_param, "per_page"),
                                &sized,
                            )?;
                        }
                        _ => {}
                    }
                    let answer = self.answered(&mut client, method, &call, &url).await?;
                    let page = decoded(&answer)?;
                    took(&page, &mut refused);
                    match paging.kind {
                        Pages::Link => {
                            let next = answer.header("link").as_deref().and_then(next_link);
                            more = Some(next.is_some());
                            call.params.clear();
                            match next {
                                Some(next) => url = next,
                                None => break,
                            }
                        }
                        Pages::Cursor => {
                            let cursor = answered_cursor(
                                &page,
                                paging.cursor_field.as_deref().unwrap_or("next_cursor"),
                            );
                            more = Some(cursor.truthy());
                            if !cursor.truthy() {
                                break;
                            }
                            set_param(
                                &mut call.params,
                                &named(&paging.cursor_param, "cursor"),
                                cursor,
                            )?;
                        }
                        _ if is_short(endpoint, &page, size)? => break,
                        Pages::LastRow => {
                            let field = named(&paging.cursor_field, "id");
                            let after = last_row(endpoint, &page, &field)?;
                            let name = named(&paging.cursor_param, "starting_after");
                            match call.params.iter_mut().find(|(n, _)| *n == name) {
                                Some(held) => held.1 = after,
                                None => call.params.push((name, after)),
                            }
                        }
                        _ => {}
                    }
                }
            }
        }
        if let Some(raised) = refused {
            return Err(raised);
        }
        let cut =
            paging.is_some_and(|p| taken >= p.max_pages && more.unwrap_or(last >= p.page_size));
        Ok(cut.then_some(Cut { pages: taken, rows }))
    }

    /// The rows an endpoint answers for `given`, each page to `take`; the warning of a cut answer.
    async fn read(
        &self,
        endpoint: &Endpoint,
        given: Map<'static>,
        asked: &Asked,
        take: &mut (dyn FnMut(&Value) -> Result<usize, Raised> + Send),
    ) -> Result<Option<Warning>, Raised> {
        let mut params = endpoint.defaults.clone();
        for (name, value) in given {
            set(&mut params, name, value);
        }
        let credential = self.credential(asked).await?;
        let call = self.prepared(endpoint, &params, &credential).await?;
        let shown = shown_address(&call.url);
        let cut = tokio::time::timeout(IN_ALL, self.pages(endpoint, call, take)).await.map_err(|_| {
            call_failed(format!(
                "API call to {} exceeded total_timeout={}.0s (source={}, table={}) -- response kept streaming \
                 without idling past a single connect/read op, so httpx's per-op timeout={}.0s never tripped",
                python::repr_text(shown.as_bytes()),
                IN_ALL.as_secs(),
                python::repr_text(self.document.source_id.as_bytes()),
                python::repr_text(endpoint.table.as_bytes()),
                LIMIT.as_secs()
            ))
        })??;
        Ok(cut.map(|cut| {
            let (table, pages, rows) = (&endpoint.table, cut.pages, cut.rows);
            let field = |name: &'static str, value| (Cow::Borrowed(name.as_bytes()), value);
            vec![
                field("code", Value::text("api.answer_cut")),
                field(
                    "params",
                    Value::Map(vec![
                        field("table", Value::text(table.clone())),
                        field("max_pages", Value::Int(pages as i64)),
                        field("rows", Value::Int(rows as i64)),
                    ]),
                ),
                field(
                    "message",
                    Value::text(format!(
                        "the answer for {table} was cut at max_pages={pages} ({rows} rows): the API has more. \
                         Raise the endpoint's max_pages or its page size to read it all."
                    )),
                ),
            ]
        }))
    }

    async fn plain(
        &self,
        endpoint: &Endpoint,
        given: Map<'static>,
        schema: Arc<Schema>,
        asked: &Asked,
    ) -> Result<Read, Raised> {
        let mut rows = Rows::new(schema, &endpoint.columns)?;
        let mut take = |page: &Value| {
            let mut held = 0;
            let root = at_path(page, endpoint.root.as_deref())?;
            items(root, endpoint.root.as_deref(), &endpoint.columns, |item| {
                held += 1;
                rows.row(item, None)
            })?;
            Ok(held)
        };
        let warning = self.read(endpoint, given, asked, &mut take).await?;
        Ok(Read {
            batches: rows.finish(),
            warning,
        })
    }

    /// The rows a loader answers for the values `ids`, sent in one call, by the value each row
    /// carries: matched by the row's own, never by its place in the answer. `wanted`: each batch
    /// of rows to give, by the value it is of and the key it is sent with.
    async fn looked_up(
        &self,
        loader: &Loader,
        ids: Vec<Value<'static>>,
        wanted: Vec<(Option<String>, Option<Key>)>,
        schema: Arc<Schema>,
        asked: &Asked,
    ) -> Result<Read, Raised> {
        let value = match &loader.sent {
            Sent::Joined(separator) => {
                let written: Vec<_> = ids.iter().map(python::str_of).collect();
                Value::Str(Cow::Owned(written.join(separator.as_bytes())))
            }
            _ => Value::List(ids),
        };
        let name = loader.parameter.as_deref().unwrap_or(KEYS);
        let given = vec![(Cow::Owned(name.as_bytes().to_vec()), value)];
        let endpoint = &loader.endpoint;
        let mut answered: Vec<Map<'static>> = Vec::new();
        let mut found: HashMap<Key, Vec<usize>> = HashMap::new();
        let mut take = |page: &Value| {
            let mut held = 0;
            let root = at_path(page, endpoint.root.as_deref())?;
            items(root, endpoint.root.as_deref(), &endpoint.columns, |item| {
                held += 1;
                let mut row: Map<'static> = Vec::with_capacity(endpoint.columns.len());
                for column in &endpoint.columns {
                    let given = value::get(item, &column.name).unwrap_or(&Value::Null);
                    let value = coerced(given, column.kind)?;
                    if column.name == loader.key {
                        if let Some(key) = key(&value.value())? {
                            found.entry(key).or_default().push(answered.len());
                        }
                    }
                    set(
                        &mut row,
                        Cow::Owned(column.name.clone().into_bytes()),
                        given.clone().owned(),
                    );
                }
                answered.push(row);
                Ok(())
            })?;
            Ok(held)
        };
        let warning = self.read(endpoint, given, asked, &mut take).await?;
        let mut rows = Rows::new(schema, &endpoint.columns)?;
        for (hashed, value) in wanted {
            for &at in value
                .and_then(|value| found.get(&value))
                .into_iter()
                .flatten()
            {
                rows.row(&answered[at], hashed.as_deref())?;
            }
        }
        Ok(Read {
            batches: rows.finish(),
            warning,
        })
    }

    /// A loader's call: each of `keys`, by its hash, answered with the rows that carry it.
    async fn load(
        &self,
        name: &str,
        table: &Table,
        keys: &Map<'static>,
        schema: Arc<Schema>,
        asked: &Asked,
    ) -> Result<Read, Raised> {
        let loader = table
            .loader
            .as_ref()
            .ok_or_else(|| Raised::value(format!("table {name} has no loader")))?;
        let mut ids: Vec<Value<'static>> = Vec::new();
        let mut sent = std::collections::HashSet::new();
        let mut wanted = Vec::with_capacity(keys.len());
        for (hashed, given) in keys {
            let Value::Map(fields) = given else {
                return Err(Raised::new(
                    "TypeError",
                    "a join's key is not an object".to_owned(),
                ));
            };
            let [(_, id)] = &fields[..] else {
                return Err(not_its_key(name, loader, fields));
            };
            if fields[0].0.as_ref() != loader.key.as_bytes() {
                return Err(not_its_key(name, loader, fields));
            }
            let id_key = key(id)?;
            if id_key.is_none() || sent.insert(id_key.clone()) {
                ids.push(id.clone());
            }
            wanted.push((Some(python::shown(hashed)), id_key));
        }
        self.looked_up(loader, ids, wanted, schema, asked).await
    }

    pub async fn table(
        &self,
        name: &str,
        inputs: Map<'static>,
        keys: Option<&Map<'static>>,
        schema: Arc<Schema>,
        asked: &Asked,
    ) -> Result<Read, Raised> {
        let table = self
            .document
            .tables
            .get(name)
            .ok_or_else(|| Raised::key(name))?;
        if let Some(keys) = keys {
            return self.load(name, table, keys, schema, asked).await;
        }
        let Some((loader, id)) = table
            .loader
            .as_ref()
            .and_then(|l| Some((l, value::get(&inputs, &l.key)?.clone())))
        else {
            return self.plain(&table.endpoint, inputs, schema, asked).await;
        };
        let mut others: Vec<String> = inputs
            .iter()
            .map(|(n, _)| python::shown(n))
            .filter(|n| *n != loader.key)
            .collect();
        if !others.is_empty() {
            others.sort();
            return Err(Raised::value(format!(
                "table {name}: its key {} is read by {}, which takes none of {}",
                loader.key,
                loader.operation,
                others.join(", ")
            )));
        }
        let wanted = vec![(None, key(&id)?)];
        self.looked_up(loader, vec![id], wanted, schema, asked)
            .await
    }

    pub async fn query(
        &self,
        name: &str,
        given: Map<'static>,
        schema: Arc<Schema>,
        asked: &Asked,
    ) -> Result<Read, Raised> {
        let endpoint = self
            .document
            .queries
            .get(name)
            .ok_or_else(|| Raised::key(name))?;
        self.plain(endpoint, given, schema, asked).await
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.document.tables.contains_key(name)
    }

    pub fn is_command(&self, name: &str) -> bool {
        self.document.commands.contains_key(name)
    }

    // -- a command -----------------------------------------------------------------------------------------------

    pub async fn command(
        &self,
        name: &str,
        mut given: Map<'static>,
        asked: &Asked,
    ) -> Result<Value<'static>, Raised> {
        let command = self
            .document
            .commands
            .get(name)
            .ok_or_else(|| Raised::key(name))?;
        let credential = self.credential(asked).await?;
        let path = with_arguments(&command.path, &mut given)?;
        let at = given
            .iter()
            .position(|(n, _)| n.as_ref() == BODY.as_bytes());
        let body = at.map_or(Value::Null, |at| given.remove(at).1);
        let mut headers = command.headers.clone();
        self.apply(&credential, &mut headers).await?;
        let body = sent_body(name, command, body, &mut headers)?;
        let address = match &command.server {
            Some(server) => server.clone(),
            None => secret::resolved(&self.document.base_url)?,
        };
        let mut url = Url::parse(&format!("{}{path}", address.trim_end_matches('/')))?;
        if !given.is_empty() {
            let mut params = Params::new();
            for (name, value) in &given {
                set_param(&mut params, python::utf8(name)?, value)?;
            }
            url = url.with_params(&params)?;
        }
        let answer = self
            .client()
            .request(&command.method.to_uppercase(), url, &headers, body.as_ref())
            .await?;
        if answer.status >= 400 {
            let said = match said(&answer)? {
                Value::Str(text) => python::shown(&text),
                other => String::from_utf8_lossy(&dumps(&other, Form::Plain)?).into_owned(),
            };
            let status = if answer.status >= 500 { 502 } else { 422 };
            return Err(Raised::new(
                "ApiError",
                format!(
                    "{status}: {} refused {name}: {said}",
                    self.document.source_id
                ),
            ));
        }
        if command.binary {
            let hex: String = answer.body.iter().map(|b| format!("{b:02x}")).collect();
            return Ok(result(Value::text(format!("\\x{hex}"))));
        }
        Ok(match said(&answer)? {
            row @ Value::Map(_) => Value::List(vec![row]),
            Value::List(rows) if rows.iter().all(|r| matches!(r, Value::Map(_))) => {
                Value::List(rows)
            }
            other => result(other),
        })
    }
}

fn not_its_key(name: &str, loader: &Loader, fields: &Map) -> Raised {
    let mut given: Vec<String> = fields.iter().map(|(n, _)| python::shown(n)).collect();
    given.sort();
    let given = if given.is_empty() {
        "nothing".to_owned()
    } else {
        given.join(", ")
    };
    Raised::value(format!(
        "table {name}: a join's key gives {given}, and its loader {} looks up {} alone",
        loader.operation, loader.key
    ))
}

/// The one row an answer that is no rows is given in.
fn result(value: Value<'static>) -> Value<'static> {
    Value::List(vec![Value::Map(vec![(Cow::Borrowed(b"result"), value)])])
}

/// What an operation answered: its JSON, or its text where it is none.
fn said(answer: &Answer) -> Result<Value<'static>, Raised> {
    let read = python::json_text(&answer.body).and_then(|text| parse(&text).map(Value::owned));
    match read {
        Err(raised) if raised.kind != "RecursionError" => Ok(Value::text(answer.text())),
        read => read,
    }
}

/// `path` with each `{name}` the argument of that name, taken from `given`.
fn with_arguments(path: &str, given: &mut Map<'static>) -> Result<String, Raised> {
    let mut out = String::new();
    let mut rest = path;
    while let Some(open) = rest.find('{') {
        let Some(close) = rest[open + 1..].find('}').filter(|size| *size > 0) else {
            break;
        };
        let name = &rest[open + 1..open + 1 + close];
        let at = given
            .iter()
            .position(|(n, _)| n.as_ref() == name.as_bytes())
            .ok_or_else(|| Raised::key(name))?;
        out.push_str(&rest[..open]);
        out.push_str(python::utf8(&python::str_of(&given.remove(at).1))?);
        rest = &rest[open + close + 2..];
    }
    out.push_str(rest);
    Ok(out)
}

fn json_body(value: &Value) -> Result<Body, Raised> {
    Ok(Body {
        content_type: JSON.into(),
        bytes: dumps(value, Form::Plain)?.into(),
    })
}

/// `value` as the fields of a form under `name`: what is nested, under bracketed names.
fn form_fields(value: &Value, name: String, fields: &mut Fields) -> Result<(), Raised> {
    match value {
        Value::Map(map) => {
            for (inner, value) in map {
                form_fields(value, format!("{name}[{}]", python::utf8(inner)?), fields)?;
            }
        }
        Value::List(items) => {
            for (i, value) in items.iter().enumerate() {
                form_fields(value, format!("{name}[{i}]"), fields)?;
            }
        }
        value => body::set(fields, name, written(value)?),
    }
    Ok(())
}

/// A file given to a command: a bytea in its text form, `\x` and hex digits.
fn file_bytes(operation: &str, name: &str, value: &Value) -> Result<Vec<u8>, Raised> {
    let digits = value.as_str().and_then(|text| text.strip_prefix("\\x"));
    let read = digits.and_then(|digits| {
        // As bytes.fromhex reads them: pairs, with any space between two.
        let mut out = Vec::with_capacity(digits.len() / 2);
        let mut rest = digits.trim_start_matches(|c: char| c.is_ascii_whitespace());
        while !rest.is_empty() {
            out.push(u8::from_str_radix(rest.get(..2).filter(|p| !p.starts_with('+'))?, 16).ok()?);
            rest = rest[2..].trim_start_matches(|c: char| c.is_ascii_whitespace());
        }
        Some(out)
    });
    read.ok_or_else(|| {
        let name = python::repr_text(name.as_bytes());
        let text = format!("422: {operation}: {name} is a file, given as a bytea in text form (\\x and hex digits)");
        Raised::new("ApiError", text)
    })
}

fn sent_body(
    operation: &str,
    command: &Command,
    body: Value<'static>,
    headers: &mut Headers,
) -> Result<Option<Body>, Raised> {
    let files = match &command.encoding {
        Encoding::Json => {
            headers.set("Content-Type", JSON);
            return if matches!(body, Value::Null) {
                Ok(None)
            } else {
                json_body(&body).map(Some)
            };
        }
        Encoding::Form => &[][..],
        Encoding::Multipart(files) => files,
    };
    let body = match body {
        Value::Map(map) => map,
        other if !other.truthy() => Vec::new(),
        other => {
            let kind = python::type_name(&other);
            return Err(Raised::new(
                "AttributeError",
                format!("'{kind}' object has no attribute 'items'"),
            ));
        }
    };
    let mut parts = Vec::new();
    for (name, content_type) in files {
        if let Some(value) = value::get(&body, name) {
            let bytes = file_bytes(operation, name, value)?;
            parts.push(File {
                name: name.clone(),
                content_type: content_type.clone(),
                bytes,
            });
        }
    }
    let mut fields = Fields::new();
    for (name, value) in &body {
        let name = python::utf8(name)?;
        if !files.iter().any(|(file, _)| file == name) {
            form_fields(value, name.to_owned(), &mut fields)?;
        }
    }
    if parts.is_empty() {
        let form = || Body {
            content_type: "application/x-www-form-urlencoded".into(),
            bytes: body::form(&fields).into(),
        };
        return Ok((!fields.is_empty()).then(form));
    }
    let boundary = secret::boundary()?;
    Ok(Some(Body {
        content_type: format!("multipart/form-data; boundary={boundary}"),
        bytes: body::multipart(&fields, &parts, &boundary).into(),
    }))
}
