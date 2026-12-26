// A request's head: how long the request is, and whether the adapter may look at it.

use crate::json;
use crate::sparql;

/// The most a request's body may hold for the adapter to read it.
const MAX_BODY: u64 = 1024 * 1024;
/// A head longer than this is Python's to take or refuse.
const MAX_HEAD: usize = 64 * 1024;

/// The front a request is of, by its path.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Surface {
    GraphQl,
    /// SQL over HTTP: one statement and the values of its placeholders.
    Sql,
    /// Cypher over HTTP: one statement and its parameters.
    Cypher,
    /// SPARQL over HTTP: one query, `GET` or `POST` as the SPARQL 1.1 Protocol sends it.
    Sparql,
}

impl Surface {
    pub const ALL: [Self; 4] = [Self::GraphQl, Self::Sql, Self::Cypher, Self::Sparql];

    pub fn path(self) -> &'static str {
        match self {
            Self::GraphQl => "/data/graphql",
            Self::Sql => "/data/sql",
            Self::Cypher => "/data/cypher",
            Self::Sparql => "/data/sparql",
        }
    }

    pub fn at(path: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|surface| surface.path() == path)
    }
}

/// Names the failure of a kept read Python is to raise: its value is the adapter's own secret and
/// the failure's number, so one a client sends says nothing.
pub const FAILURE_HEADER: &str = "x-provisa-kept-failure";

/// What the bytes a client has sent so far are.
#[derive(Debug, PartialEq, Eq)]
pub enum Next {
    /// Not a whole head yet.
    More,
    /// Nothing this reads: the connection is Python's for good (an upgrade, a chunked body, another
    /// version of HTTP, a malformed head).
    Forever,
    Request {
        /// Head and body.
        length: u64,
        /// Its answer has no body, whatever its head says.
        head_only: bool,
        /// The client asked for the connection to be closed after the answer.
        close: bool,
        /// Worth reading whole: a `POST` to a front's path with a body within `MAX_BODY`.
        ask: bool,
    },
}

struct Head<'a> {
    method: &'a str,
    target: &'a str,
    headers: Vec<(&'a str, &'a str)>,
    /// Where the body begins.
    length: usize,
}

enum Parsed<'a> {
    More,
    Malformed,
    Head(Head<'a>),
}

fn is_token(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&b)
}

fn parse(read: &[u8]) -> Parsed<'_> {
    let within = &read[..read.len().min(MAX_HEAD)];
    let Some(end) = within.windows(4).position(|w| w == b"\r\n\r\n") else {
        return if within.len() == MAX_HEAD || !begins(within) { Parsed::Malformed } else { Parsed::More };
    };
    match lines(&read[..end]) {
        Some((method, target, headers)) => Parsed::Head(Head { method, target, headers, length: end + 4 }),
        None => Parsed::Malformed,
    }
}

/// Whether a head may begin with `read`. What cannot be one is Python's to answer at once, not when
/// the client has sent a whole head it never will (a TLS client on a plain port).
fn begins(read: &[u8]) -> bool {
    let lines_end = read.windows(2).rposition(|w| w == b"\r\n");
    read.iter().all(|&b| is_text(b)) && lines_end.is_none_or(|end| lines(&read[..end]).is_some())
}

fn is_text(b: u8) -> bool {
    matches!(b, b'\t' | b'\r' | b'\n' | b' '..=b'~')
}

type Lines<'a> = (&'a str, &'a str, Vec<(&'a str, &'a str)>);

/// None for any head that is not plain HTTP/1.1 in ASCII.
fn lines(head: &[u8]) -> Option<Lines<'_>> {
    if !head.iter().all(|&b| is_text(b)) {
        return None;
    }
    let mut lines = std::str::from_utf8(head).ok()?.split("\r\n");
    let mut first = lines.next()?.split(' ');
    let (method, target, version) = (first.next()?, first.next()?, first.next()?);
    if first.next().is_some() || version != "HTTP/1.1" || method.is_empty() || target.is_empty() {
        return None;
    }
    let mut headers = Vec::new();
    for line in lines {
        let (name, value) = line.split_once(':')?;
        // A lone line break, or a value folded onto a second line, is in neither part of a header.
        if name.is_empty() || !name.bytes().all(is_token) || value.contains(['\r', '\n']) {
            return None;
        }
        headers.push((name, value.trim_matches([' ', '\t'])));
    }
    Some((method, target, headers))
}

pub fn next(read: &[u8]) -> Next {
    let head = match parse(read) {
        Parsed::More => return Next::More,
        Parsed::Malformed => return Next::Forever,
        Parsed::Head(head) => head,
    };
    let (mut body, mut close) = (None, false);
    for (name, value) in &head.headers {
        if name.eq_ignore_ascii_case("content-length") {
            if body.is_some() || value.is_empty() || !value.bytes().all(|b| b.is_ascii_digit()) {
                return Next::Forever;
            }
            let Ok(length) = value.parse::<u64>() else { return Next::Forever };
            body = Some(length);
        } else if ["transfer-encoding", "upgrade", "expect"].iter().any(|n| name.eq_ignore_ascii_case(n)) {
            return Next::Forever;
        } else if name.eq_ignore_ascii_case("connection") {
            for token in value.split(',').map(str::trim) {
                if token.eq_ignore_ascii_case("close") {
                    close = true;
                } else if !token.eq_ignore_ascii_case("keep-alive") {
                    return Next::Forever;
                }
            }
        }
    }
    if head.method == "CONNECT" {
        return Next::Forever;
    }
    let Some(length) = (head.length as u64).checked_add(body.unwrap_or(0)) else {
        return Next::Forever;
    };
    // A SPARQL query may be asked with GET, its query in the target (sparql.rs).
    let asked_by_get = head.method == "GET"
        && body.unwrap_or(0) == 0
        && head.target.split_once('?').is_some_and(|(path, _)| path == Surface::Sparql.path());
    Next::Request {
        length,
        head_only: head.method == "HEAD",
        close,
        ask: asked_by_get
            || head.method == "POST" && Surface::at(head.target).is_some() && body.is_some_and(|b| b <= MAX_BODY),
    }
}

/// What every HTTP front reads of a request's headers: who the caller is, and where the answer
/// goes. None when a header names something only Python knows.
#[derive(Debug)]
pub struct Headers<'a> {
    pub host: Option<&'a str>,
    /// The org the client names (`x-org-provisa`).
    pub org: Option<&'a str>,
    pub roles: Option<&'a str>,
    pub authorization: Option<&'a str>,
    pub agent: Option<&'a str>,
    /// The page of another origin the client is: the answer names it.
    pub origin: Option<&'a str>,
    /// Whether the answer is to carry its query stats (`x-provisa-stats`), as it was sent.
    stats: Option<&'a str>,
}

impl<'a> Headers<'a> {
    /// `headers` (names in any case), when none is one only Python knows; `accepts`: whether the
    /// front writes the answer an `Accept` asks for.
    pub fn of(headers: &[(&'a str, &'a str)], accepts: fn(&str) -> bool) -> Option<Self> {
        let mut held = Self { host: None, org: None, roles: None, authorization: None, agent: None, origin: None, stats: None };
        for &(name, value) in headers {
            let name = name.to_ascii_lowercase();
            let once = |held: &mut Option<&'a str>| held.replace(value).is_none();
            let known = match name.as_str() {
                "host" => once(&mut held.host),
                "x-org-provisa" => once(&mut held.org),
                "x-provisa-role" => once(&mut held.roles),
                "authorization" => once(&mut held.authorization),
                "user-agent" => once(&mut held.agent),
                "accept" => accepts(value),
                "origin" => once(&mut held.origin),
                "x-provisa-stats" => once(&mut held.stats),
                // Response caching, and a client a proxy speaks for.
                "cache-control" | "pragma" | "forwarded" => false,
                // A trace this request is part of: its span has a parent only Python reads.
                "traceparent" | "tracestate" | "baggage" | "b3" => false,
                other => !other.starts_with("x-provisa-") && !other.starts_with("x-forwarded-"),
            };
            if !known {
                return None;
            }
        }
        Some(held)
    }

    /// Whether the answer is to carry its query stats, as Python reads it.
    pub fn stats(&self) -> bool {
        self.stats.is_some_and(|said| said.eq_ignore_ascii_case("true"))
    }
}

/// What a kept plan may answer: a plain read asked for as JSON, with nothing about it only Python
/// knows.
#[derive(Debug)]
pub struct Ask<'a> {
    pub surface: Surface,
    pub headers: Headers<'a>,
    pub body: json::Body<'a>,
}

impl<'a> Ask<'a> {
    /// None when the request, head and body, is Python's.
    pub fn read(request: &'a [u8]) -> Option<Self> {
        let Parsed::Head(head) = parse(request) else { return None };
        let body = &request[head.length..];
        // A query string is a SPARQL GET's alone, and that has no body.
        match (head.method, head.target.contains('?')) {
            ("GET", true) if body.is_empty() => {}
            ("POST", false) => {}
            _ => return None,
        }
        Self::of(head.target, &head.headers, body)
    }

    /// As `read`, from a request's target, its headers (names in any case) and its body apart: a
    /// target with a query string is a `GET`'s, any other a `POST`'s.
    pub fn of(target: &'a str, sent: &[(&'a str, &'a str)], body: &'a [u8]) -> Option<Self> {
        let (path, query) = match target.split_once('?') {
            Some((path, query)) => (path, Some(query)),
            None => (target, None),
        };
        let surface = Surface::at(path)?;
        if surface == Surface::Sparql {
            let headers = Headers::of(sent, |_| true)?;
            if headers.stats.is_some() {
                return None; // its stats are Python's to collect
            }
            let body = sparql::body(query, sent, body)?;
            return Some(Self { surface, headers, body });
        }
        if query.is_some() {
            return None;
        }
        let headers = Headers::of(sent, plain_json)?;
        let body = match surface {
            Surface::Sparql => unreachable!("read above"),
            Surface::GraphQl => json::body(body)?,
            // The stats of these are Python's to collect.
            Surface::Sql | Surface::Cypher if !says_json(sent) || headers.stats.is_some() => return None,
            Surface::Cypher => json::cypher(body)?,
            Surface::Sql => {
                let (body, role) = json::sql(body)?;
                // The body's role is the header's, in the header's words, or Python's to judge
                // (api/acting_role.py).
                if role.is_some_and(|role| headers.roles != Some(&*role)) {
                    return None;
                }
                body
            }
        };
        Some(Self { surface, headers, body })
    }
}

/// Whether the body is said once to be JSON: FastAPI reads no other as the request's fields.
fn says_json(headers: &[(&str, &str)]) -> bool {
    let mut said = headers.iter().filter(|(name, _)| name.eq_ignore_ascii_case("content-type"));
    let (Some((_, kind)), None) = (said.next(), said.next()) else { return false };
    kind.split(';').next().unwrap_or_default().trim().eq_ignore_ascii_case("application/json")
}

/// Whether what is accepted is JSON and no other form Provisa writes an answer in.
fn plain_json(accept: &str) -> bool {
    accept
        .split(',')
        .map(|part| part.split(';').next().unwrap_or_default().trim())
        .all(|kind| kind.eq_ignore_ascii_case("application/json") || kind == "*/*")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn request(head: &str, body: &str) -> Vec<u8> {
        format!("{head}\r\ncontent-length: {}\r\n\r\n{body}", body.len()).into_bytes()
    }

    const ASK: &str = "POST /data/graphql HTTP/1.1\r\nHost: a.example";

    #[test]
    fn a_request_is_measured_by_its_content_length() {
        let read = request(ASK, "{}");
        let length = read.len() as u64;
        assert_eq!(next(&read), Next::Request { length, head_only: false, close: false, ask: true });
        for cut in 0..read.len() - 2 {
            assert_eq!(next(&read[..cut]), Next::More, "{cut}");
        }
        let get = b"GET /data/graphql HTTP/1.1\r\nConnection: close\r\n\r\n";
        let length = get.len() as u64;
        assert_eq!(next(get), Next::Request { length, head_only: false, close: true, ask: false });
    }

    #[test]
    fn what_is_not_plainly_framed_is_pythons_for_good() {
        for head in [
            "GET / HTTP/1.0",
            "GET / HTTP/1.1\r\nUpgrade: websocket",
            "GET / HTTP/1.1\r\nConnection: upgrade",
            "POST / HTTP/1.1\r\nTransfer-Encoding: chunked",
            "POST / HTTP/1.1\r\nExpect: 100-continue",
            "POST / HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 2",
            "POST / HTTP/1.1\r\nContent-Length: +1",
            "POST / HTTP/1.1\r\nContent-Length : 1",
            "POST / HTTP/1.1\r\nA: b\r\n c",
            "POST / HTTP/1.1\nA: b",
            "nonsense",
        ] {
            assert_eq!(next(format!("{head}\r\n\r\n").as_bytes()), Next::Forever, "{head}");
        }
    }

    #[test]
    fn what_cannot_begin_a_head_is_pythons_before_it_ends() {
        for read in [&b"\x16\x03\x01\x00\x05\x01"[..], b"NONSENSE\r\n", b"GET / HTTP/1.1\r\nno colon\r\nA"] {
            assert_eq!(next(read), Next::Forever, "{read:?}");
        }
        for read in [&b""[..], b"GE", b"GET / HTTP/1.1\r", b"GET / HTTP/1.1\r\n", b"GET / HTTP/1.1\r\nHos"] {
            assert_eq!(next(read), Next::More, "{read:?}");
        }
    }

    #[test]
    fn a_header_only_python_knows_makes_the_request_pythons() {
        let body = r#"{"query":"{ a }"}"#;
        assert!(Ask::read(&request(ASK, body)).is_some());
        for (header, read) in [
            ("X-Provisa-Role: analyst", true),
            ("Accept: application/json", true),
            ("Accept: */*", true),
            ("Accept: application/graphql-response+json", false),
            ("Accept: text/csv, application/json", false),
            ("X-Provisa-Redirect: true", false),
            ("X-Provisa-Stats: true", true),
            ("X-Provisa-Stats: true\r\nX-Provisa-Stats: false", false),
            ("X-Provisa-Env: dev", false),
            ("X-Provisa-Anything: 1", false),
            (&format!("{FAILURE_HEADER}: 1"), false),
            ("Cache-Control: no-cache", false),
            ("X-Forwarded-For: 1.2.3.4", false),
            ("User-Agent: curl/8", true),
            ("traceparent: 00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01", false),
            ("Origin: https://a.example", true),
            ("Origin: https://a.example\r\nCookie: a=b", true),
            ("Origin: https://a.example\r\nOrigin: https://b.example", false),
            ("Cookie: a=b", true),
        ] {
            let given = request(&format!("{ASK}\r\n{header}"), body);
            assert_eq!(Ask::read(&given).is_some(), read, "{header}");
        }
    }

    #[test]
    fn query_stats_are_asked_for_in_pythons_words() {
        let body = r#"{"query":"{ a }"}"#;
        assert!(!Ask::read(&request(ASK, body)).unwrap().headers.stats());
        for (said, asked) in [("true", true), ("True", true), ("false", false), ("1", false), ("", false)] {
            let given = request(&format!("{ASK}\r\nX-Provisa-Stats: {said}"), body);
            assert_eq!(Ask::read(&given).unwrap().headers.stats(), asked, "{said:?}");
        }
    }

    #[test]
    fn a_sparql_query_is_asked_by_get_or_by_post() {
        let get = b"GET /data/sparql?query=ASK+%7B%7D HTTP/1.1\r\nHost: a.example\r\n\r\n";
        assert!(matches!(next(get), Next::Request { ask: true, .. }));
        let ask = Ask::read(get).unwrap();
        assert_eq!((ask.surface, &*ask.body.query), (Surface::Sparql, "ASK {}"));
        for python in [
            &b"GET /data/sparql?query=ASK+%7B%7D&domains=x HTTP/1.1\r\n\r\n"[..],
            b"GET /data/sparql?query=ASK+%7B%7D HTTP/1.1\r\nX-Provisa-Stats: true\r\n\r\n",
            b"GET /data/sparql?query=ASK+%7B%7D HTTP/1.1\r\nAccept: text/turtle\r\n\r\n",
            b"POST /data/sparql?query=ASK+%7B%7D HTTP/1.1\r\ncontent-length: 0\r\n\r\n",
            b"GET /data/cypher?query=x HTTP/1.1\r\n\r\n",
        ] {
            assert!(Ask::read(python).is_none(), "{}", String::from_utf8_lossy(python));
        }
        assert!(matches!(next(b"GET /data/graphql?query=x HTTP/1.1\r\n\r\n"), Next::Request { ask: false, .. }));
        let post = request("POST /data/sparql HTTP/1.1\r\nContent-Type: application/sparql-query", "ASK {}");
        assert!(matches!(next(&post), Next::Request { ask: true, .. }));
        assert_eq!(&*Ask::read(&post).unwrap().body.query, "ASK {}");
    }

    #[test]
    fn a_statement_is_read_when_its_body_is_said_to_be_json() {
        const SQL: &str = "POST /data/sql HTTP/1.1\r\nHost: a.example";
        let (plain, named) = (r#"{"sql":"SELECT 1"}"#, r#"{"sql":"SELECT 1","role":"analyst"}"#);
        let json = "Content-Type: application/json";
        for (headers, body, read) in [
            (json, plain, true),
            ("content-type: Application/JSON; charset=utf-8", plain, true),
            ("Accept: */*", plain, false),
            ("Content-Type: text/plain", plain, false),
            ("Content-Type: application/json\r\nContent-Type: application/json", plain, false),
            (json, named, false),
            ("Content-Type: application/json\r\nX-Provisa-Role: analyst", named, true),
            ("Content-Type: application/json\r\nX-Provisa-Role: clerk", named, false),
            ("Content-Type: application/json\r\nX-Provisa-Stats: true", plain, false),
            (json, r#"{"query":"{ a }"}"#, false),
        ] {
            let given = request(&format!("{SQL}\r\n{headers}"), body);
            assert!(matches!(next(&given), Next::Request { ask: true, .. }));
            assert_eq!(Ask::read(&given).is_some(), read, "{headers} {body}");
        }
        let stated = request(&format!("POST /data/sql/statements HTTP/1.1\r\n{json}"), plain);
        assert!(matches!(next(&stated), Next::Request { ask: false, .. }));
    }
}
