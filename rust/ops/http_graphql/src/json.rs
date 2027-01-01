// The JSON a GraphQL request is, read without changing a value: a variable is the text it was
// sent as. Whatever Python's json or its GraphQL handler would read otherwise is None, and the
// request is Python's.

use std::borrow::Cow;
use std::ops::Range;

use ops_bind::Value;

use crate::written::written;

/// Deeper than any variable this serves.
const MAX_DEPTH: usize = 64;

#[derive(Debug)]
pub struct Body<'a> {
    pub query: Cow<'a, str>,
    pub operation: Option<Cow<'a, str>>,
    /// By name, each with its value's text as it was sent.
    pub variables: Vec<(Cow<'a, str>, &'a str)>,
    /// Where each value written in the query stands (written.rs): each is read as a variable
    /// named by its number, a name no variable of the request has.
    pub written: Vec<Range<usize>>,
    /// Of a SQL request: whether it is one page its caller bounds, and whether it came with a
    /// list of values, which one with none is not. None for any other request.
    pub sql: Option<(bool, bool)>,
    /// Of a SPARQL request: how it was asked, and the form of answer it accepts (sparql.rs).
    pub sparql: Option<crate::sparql::Asked<'a>>,
}

impl Body<'_> {
    pub fn variable(&self, name: &str) -> Option<&str> {
        if name.starts_with(|c: char| c.is_ascii_digit()) {
            let at = self.written.get(name.parse::<usize>().ok()?)?;
            return Some(&self.query[at.clone()]);
        }
        let at = self.variables.binary_search_by(|(held, _)| (**held).cmp(name)).ok()?;
        Some(self.variables[at].1)
    }

    /// Each value written in the query, by the name it is read as, and its text.
    pub fn values_written(&self) -> impl Iterator<Item = (Cow<'_, str>, &str)> {
        self.written.iter().enumerate().map(|(n, at)| (Cow::Owned(n.to_string()), &self.query[at.clone()]))
    }
}

/// A GraphQL request with no extensions and no role of its own; None for any other body.
pub fn body(text: &[u8]) -> Option<Body<'_>> {
    let mut at = Reader { text: std::str::from_utf8(text).ok()?, at: 0 };
    let (mut query, mut operation, mut variables) = (None, None, None);
    for (name, value) in at.object(0)? {
        let mut value = Reader { text: value, at: 0 };
        let null = value.text == "null";
        match &*name {
            "query" => query = Some(value.string()?),
            "operationName" if !null => operation = Some(value.string()?),
            "variables" if !null => variables = Some(value.object(0)?),
            "extensions" | "role" if !null => return None,
            _ => {}
        }
    }
    at.end()?;
    let query = query.filter(|q| !q.is_empty())?;
    let variables: Vec<_> = variables.unwrap_or_default();
    // A value written in the query is read by its number: no variable may be named as one is.
    if variables.iter().any(|(name, _)| name.starts_with(|c: char| c.is_ascii_digit())) {
        return None;
    }
    let written = written(&query);
    Some(Body { query, operation, variables, written, sql: None, sparql: None })
}

/// The name a SQL request's value is read as: its placeholder's.
pub fn placeholder(number: usize) -> String {
    format!("${number}")
}

/// A SQL request whose last statement's result is asked for, its values named `$1` on, and the
/// role it names; None for any other body.
pub fn sql(text: &[u8]) -> Option<(Body<'_>, Option<Cow<'_, str>>)> {
    let mut at = Reader { text: std::str::from_utf8(text).ok()?, at: 0 };
    let (mut query, mut role, mut paged, mut params) = (None, None, false, None);
    for (name, value) in at.object(0)? {
        let string = || Reader { text: value, at: 0 }.string();
        match &*name {
            "sql" => query = Some(string()?),
            "role" => role = Some(string()?),
            "results" if string()? != "last" => return None,
            "paged" => paged = value.parse().ok()?,
            "params" if value != "null" => params = Some(items(value)?),
            _ => {}
        }
    }
    at.end()?;
    let query = query.filter(|q| !q.is_empty())?;
    let given = params.is_some();
    let named = params.unwrap_or_default().into_iter().enumerate();
    let mut variables: Vec<(Cow<'_, str>, &str)> = named.map(|(n, value)| (Cow::Owned(placeholder(n + 1)), value)).collect();
    variables.sort_unstable_by(|a, b| a.0.cmp(&b.0));
    let body = Body { query, operation: None, variables, written: Vec::new(), sql: Some((paged, given)), sparql: None };
    Some((body, role))
}

/// A Cypher request whose last statement's result is asked for, and its parameters; None for any
/// other body.
pub fn cypher(text: &[u8]) -> Option<Body<'_>> {
    let mut at = Reader { text: std::str::from_utf8(text).ok()?, at: 0 };
    let (mut query, mut variables) = (None, Vec::new());
    for (name, value) in at.object(0)? {
        let mut value = Reader { text: value, at: 0 };
        match &*name {
            "query" => query = Some(value.string()?),
            "variables" if value.text != "null" => variables = value.object(0)?,
            // Python's to refuse: a Cypher query's values are its variables (REQ-352).
            "params" => return None,
            "results" if value.string()? != "last" => return None,
            _ => {}
        }
    }
    at.end()?;
    // A name that is a number is a written value's (`Body::variable`), and this has none.
    if variables.iter().any(|(name, _)| name.starts_with(|c: char| c.is_ascii_digit())) {
        return None;
    }
    let query = query.filter(|q| !q.is_empty())?;
    Some(Body { query, operation: None, variables, written: Vec::new(), sql: None, sparql: None })
}

/// The value of a variable that may be bound, not compiled into the statement: a GraphQL Int, or
/// a text, a date's included (REQ-1877, amended 2026-12-14: one the compiler reads apart from
/// other text is in the plan's key, never bound). None: the statement depends on the value itself.
pub fn bindable(text: &str) -> Option<Value> {
    if text.starts_with('"') {
        let text = Reader { text, at: 0 }.string()?;
        return Some(Value::Text(text.into()));
    }
    let whole = text.strip_prefix('-').unwrap_or(text);
    if text == "-0" || !whole.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    text.parse::<i32>().ok().map(|n| Value::Int(n.into()))
}

/// `text` as a JSON string, as orjson writes one.
pub fn quoted(text: &str) -> String {
    let mut out = String::with_capacity(text.len() + 2);
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\t' => out.push_str("\\t"),
            '\r' => out.push_str("\\r"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if c < ' ' => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

/// An answer as the response cache keeps it: the document without its lists
/// (provisa/cache/parts.py, `Landing.outer`).
#[derive(Debug, PartialEq, Eq)]
pub struct Outer<'a> {
    pub segments: Vec<Segment<'a>>,
    pub rows: u64,
    /// How many root fields it answers.
    pub roots: usize,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Segment<'a> {
    Text(Cow<'a, str>),
    /// The name of the root field so numbered, as the request names it.
    Name(usize),
    /// The list kept under this key, of so many elements.
    List(Cow<'a, str>, u64),
}

/// What Python kept under an answer's key; None for anything it does not write.
pub fn outer(text: &[u8]) -> Option<Outer<'_>> {
    let mut at = Reader { text: std::str::from_utf8(text).ok()?, at: 0 };
    let (mut segments, mut rows, mut roots) = (None, None, None);
    for (name, value) in at.object(0)? {
        match &*name {
            "segments" => segments = Some(items(value)?.into_iter().map(segment).collect::<Option<Vec<_>>>()?),
            "rows" => rows = Some(value.parse().ok()?),
            "names" => roots = Some(items(value)?.len()),
            _ => return None,
        }
    }
    at.end()?;
    let (segments, roots): (Vec<_>, usize) = (segments?, roots?);
    if segments.iter().any(|segment| matches!(segment, Segment::Name(at) if *at >= roots)) {
        return None;
    }
    Some(Outer { segments, rows: rows?, roots })
}

/// What the store keeps beside an answer (provisa/cache/store.py).
#[derive(Debug, PartialEq)]
pub struct Kept<'a> {
    /// The instant it was kept, in seconds since 1970.
    pub at: f64,
    /// What each root's rows were read from, each root's as the JSON it is kept in.
    pub reads: Vec<&'a str>,
    /// The list of them all.
    pub all: &'a str,
}

/// Reads what is kept beside an answer; None for anything Python does not write.
pub fn kept(meta: &[u8]) -> Option<Kept<'_>> {
    let mut at = Reader { text: std::str::from_utf8(meta).ok()?, at: 0 };
    let held = at.object(0)?;
    let named = |wanted: &str| held.iter().find(|(name, _)| name == wanted).map(|(_, value)| *value);
    let all = named("reads")?;
    Some(Kept { at: named("cached_at")?.parse().ok()?, reads: items(all)?, all })
}

/// An answer as the response cache keeps it encoded (provisa/cache/encoded.py, `pack`).
#[derive(Debug, PartialEq, Eq)]
pub struct Encoding<'a> {
    /// How many rows it answers with.
    pub rows: u64,
    /// The JSON of each part of the document that is the answer's own, in their order.
    pub parts: Vec<&'a [u8]>,
}

/// What Python kept encoded: a header behind its length, then `count` parts. None for one that says
/// something of itself, or for anything Python does not write for an answer of rows.
pub fn encoded(data: &[u8], count: usize) -> Option<Encoding<'_>> {
    let (size, data) = data.split_first_chunk::<4>()?;
    let (header, data) = data.split_at_checked(u32::from_be_bytes(*size) as usize)?;
    let object = |text| {
        let mut at = Reader { text, at: 0 };
        let held = at.object(0)?;
        at.end()?;
        Some(held)
    };
    let (mut lengths, mut rows) = (None, None);
    for (name, value) in object(std::str::from_utf8(header).ok()?)? {
        match &*name {
            "lengths" => lengths = Some(items(value)?),
            "facts" => rows = object(value)?.iter().find(|(name, _)| name == "rows").and_then(|(_, n)| n.parse().ok()),
            "warnings" if items(value)?.is_empty() => {}
            _ => return None,
        }
    }
    let lengths = lengths?;
    if lengths.len() != count {
        return None;
    }
    let (mut parts, mut rest) = (Vec::new(), data);
    for length in lengths {
        let part;
        (part, rest) = rest.split_at_checked(length.parse().ok()?)?;
        parts.push(part);
    }
    rest.is_empty().then_some(Encoding { rows: rows?, parts })
}

/// A list of objects, each its names with their values' texts, slices of `text`; None for any other
/// JSON, and for one Python reads otherwise.
pub fn entries(text: &str) -> Option<Vec<Vec<(Cow<'_, str>, &str)>>> {
    let mut at = Reader { text, at: 0 };
    let list = at.value(0)?;
    at.end()?;
    items(list)?.into_iter().map(|entry| Reader { text: entry, at: 0 }.object(1)).collect()
}

fn segment(text: &str) -> Option<Segment<'_>> {
    let held = items(text)?;
    let string = |text| Reader { text, at: 0 }.string();
    match (string(held.first()?)?.as_ref(), &held[1..]) {
        ("t", [text]) => Some(Segment::Text(string(text)?)),
        ("n", [at]) => Some(Segment::Name(at.parse().ok()?)),
        ("p", [key, count]) => Some(Segment::List(string(key)?, count.parse().ok()?)),
        _ => None,
    }
}

/// The text of each of a list's values.
fn items(text: &str) -> Option<Vec<&str>> {
    let mut at = Reader { text, at: 0 };
    let mut held = Vec::new();
    at.take(b'[')?;
    at.space();
    if at.take(b']').is_some() {
        return Some(held);
    }
    loop {
        held.push(at.value(1)?);
        at.space();
        if at.take(b',').is_none() {
            at.take(b']')?;
            return Some(held);
        }
    }
}

struct Reader<'a> {
    text: &'a str,
    at: usize,
}

impl<'a> Reader<'a> {
    fn peek(&self) -> Option<u8> {
        self.text.as_bytes().get(self.at).copied()
    }

    fn space(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.at += 1;
        }
    }

    fn take(&mut self, b: u8) -> Option<()> {
        (self.peek() == Some(b)).then(|| self.at += 1)
    }

    fn end(&mut self) -> Option<()> {
        self.space();
        (self.at == self.text.len()).then_some(())
    }

    /// Each name with its value's text, by name; None when a name comes twice.
    fn object(&mut self, depth: usize) -> Option<Vec<(Cow<'a, str>, &'a str)>> {
        let mut held = Vec::new();
        self.space();
        self.take(b'{')?;
        self.space();
        if self.take(b'}').is_some() {
            return Some(held);
        }
        loop {
            self.space();
            let name = self.string()?;
            self.space();
            self.take(b':')?;
            held.push((name, self.value(depth + 1)?));
            self.space();
            if self.take(b',').is_none() {
                break;
            }
        }
        self.take(b'}')?;
        held.sort_unstable_by(|a, b| a.0.cmp(&b.0));
        held.windows(2).all(|pair| pair[0].0 != pair[1].0).then_some(held)
    }

    /// The next value's text.
    fn value(&mut self, depth: usize) -> Option<&'a str> {
        if depth > MAX_DEPTH {
            return None;
        }
        self.space();
        let from = self.at;
        match self.peek()? {
            b'{' => {
                self.object(depth)?;
            }
            b'[' => self.list(depth)?,
            b'"' => {
                self.string()?;
            }
            b't' => self.word("true")?,
            b'f' => self.word("false")?,
            b'n' => self.word("null")?,
            _ => self.number()?,
        }
        Some(&self.text[from..self.at])
    }

    fn list(&mut self, depth: usize) -> Option<()> {
        self.take(b'[')?;
        self.space();
        if self.take(b']').is_some() {
            return Some(());
        }
        loop {
            self.value(depth + 1)?;
            self.space();
            if self.take(b',').is_none() {
                return self.take(b']');
            }
        }
    }

    fn word(&mut self, word: &str) -> Option<()> {
        self.text[self.at..].starts_with(word).then(|| self.at += word.len())
    }

    fn digits(&mut self) -> Option<()> {
        let from = self.at;
        while matches!(self.peek(), Some(b'0'..=b'9')) {
            self.at += 1;
        }
        (self.at > from).then_some(())
    }

    fn number(&mut self) -> Option<()> {
        let _ = self.take(b'-');
        if self.take(b'0').is_none() {
            self.digits()?;
        }
        if self.take(b'.').is_some() {
            self.digits()?;
        }
        if self.take(b'e').or_else(|| self.take(b'E')).is_some() {
            let _ = self.take(b'+').or_else(|| self.take(b'-'));
            self.digits()?;
        }
        Some(())
    }

    fn string(&mut self) -> Option<Cow<'a, str>> {
        self.take(b'"')?;
        let from = self.at;
        let mut unescaped: Option<String> = None;
        let mut run = from;
        loop {
            match self.peek()? {
                b'"' => {
                    let rest = &self.text[run..self.at];
                    self.at += 1;
                    return Some(match unescaped {
                        None => Cow::Borrowed(rest),
                        Some(mut held) => {
                            held.push_str(rest);
                            Cow::Owned(held)
                        }
                    });
                }
                b'\\' => {
                    let held = unescaped.get_or_insert_default();
                    held.push_str(&self.text[run..self.at]);
                    self.at += 1;
                    let c = self.escape()?;
                    unescaped.as_mut()?.push(c);
                    run = self.at;
                }
                // Python refuses a control character in a string.
                0..=0x1f => return None,
                _ => self.at += 1,
            }
        }
    }

    fn escape(&mut self) -> Option<char> {
        let b = self.peek()?;
        self.at += 1;
        Some(match b {
            b'"' | b'\\' | b'/' => b as char,
            b'b' => '\u{8}',
            b'f' => '\u{c}',
            b'n' => '\n',
            b'r' => '\r',
            b't' => '\t',
            b'u' => {
                let unit = self.unit()?;
                if !(0xd800..0xdc00).contains(&unit) {
                    return char::from_u32(unit); // None for half a pair, which Python keeps
                }
                self.word("\\u")?;
                let low = self.unit()?;
                if !(0xdc00..0xe000).contains(&low) {
                    return None;
                }
                char::from_u32(0x10000 + ((unit - 0xd800) << 10) + (low - 0xdc00))?
            }
            _ => return None,
        })
    }

    fn unit(&mut self) -> Option<u32> {
        let hex = self.text.get(self.at..self.at + 4)?;
        if !hex.bytes().all(|b| b.is_ascii_hexdigit()) {
            return None;
        }
        self.at += 4;
        u32::from_str_radix(hex, 16).ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_request_keeps_each_variable_as_it_was_sent() {
        let read = body(br#" {"variables": {"z": 1.50, "a": {"b": [1, "\u0041"]}}, "query": "q \"x\" \ud83d\ude00", "other": [null]} "#)
            .unwrap();
        assert_eq!(read.query, "q \"x\" \u{1f600}");
        assert_eq!(read.operation, None);
        assert_eq!(read.variable("z"), Some("1.50"));
        assert_eq!(read.variable("a"), Some(r#"{"b": [1, "\u0041"]}"#));
        assert_eq!(read.variable("q"), None);
        let nulls = body(br#"{"query":"q","operationName":null,"variables":null,"extensions":null}"#).unwrap();
        assert!(nulls.variables.is_empty());
    }

    #[test]
    fn what_python_reads_otherwise_is_pythons() {
        for text in [
            "",
            "[]",
            "{}",
            r#"{"query":""}"#,
            r#"{"query":1}"#,
            r#"{"query":"a","query":"b"}"#,
            r#"{"query":"a","variables":[]}"#,
            r#"{"query":"a","variables":{"n":NaN}}"#,
            r#"{"query":"a","variables":{"n":01}}"#,
            r#"{"query":"a","variables":{"n":1,"n":2}}"#,
            r#"{"query":"a","extensions":{}}"#,
            r#"{"query":"a","role":"b"}"#,
            r#"{"query":"a"} x"#,
            r#"{"query":"\ud800"}"#,
            "{\"query\":\"a\nb\"}",
        ] {
            assert!(body(text.as_bytes()).is_none(), "{text}");
        }
        let deep = format!(r#"{{"query":"a","variables":{{"n":{}{}}}}}"#, "[".repeat(99), "]".repeat(99));
        assert!(body(deep.as_bytes()).is_none());
    }

    #[test]
    fn a_statement_s_values_are_named_as_its_placeholders() {
        let values = (0..12).map(|n| n.to_string()).collect::<Vec<_>>().join(", ");
        let sent = format!(r#"{{"sql": "SELECT \u0024\u0031", "params": [{values}], "paged": true, "results": "last"}}"#);
        let (read, role) = sql(sent.as_bytes()).unwrap();
        assert_eq!((&*read.query, read.sql, role), ("SELECT $1", Some((true, true)), None));
        for n in 1..=12 {
            assert_eq!(read.variable(&placeholder(n)), Some(&*(n - 1).to_string()));
        }
        assert_eq!(read.variable("$13"), None);
        let (read, role) = sql(br#"{"sql":"q","params":null,"role":"a"}"#).unwrap();
        assert_eq!((read.sql, role.as_deref()), (Some((false, false)), Some("a")));
        assert_eq!(sql(br#"{"sql":"q","params":[]}"#).unwrap().0.sql, Some((false, true)));
        for text in [
            r#"{"sql":""}"#,
            r#"{"query":"q"}"#,
            r#"{"sql":"q","results":"each"}"#,
            r#"{"sql":"q","results":null}"#,
            r#"{"sql":"q","paged":1}"#,
            r#"{"sql":"q","paged":"true"}"#,
            r#"{"sql":"q","paged":null}"#,
            r#"{"sql":"q","role":null}"#,
            r#"{"sql":"q","params":{}}"#,
            r#"{"sql":"q","params":[NaN]}"#,
            r#"{"sql":"q","sql":"r"}"#,
        ] {
            assert!(sql(text.as_bytes()).is_none(), "{text}");
        }
    }

    #[test]
    fn a_cypher_request_keeps_each_parameter_as_it_was_sent() {
        let read = cypher(br#"{"query":"RETURN $a","variables":{"b":[1],"a":1.50},"results":"last","x":1}"#).unwrap();
        assert_eq!((&*read.query, read.sql), ("RETURN $a", None));
        assert_eq!((read.variable("a"), read.variable("b"), read.variable("0")), (Some("1.50"), Some("[1]"), None));
        assert!(cypher(br#"{"query":"q"}"#).unwrap().variables.is_empty());
        assert!(cypher(br#"{"query":"q","variables":null}"#).unwrap().variables.is_empty());
        for text in [
            r#"{"query":""}"#,
            r#"{"sql":"q"}"#,
            r#"{"query":"q","results":"each"}"#,
            r#"{"query":"q","results":null}"#,
            r#"{"query":"q","params":null}"#,
            r#"{"query":"q","params":{}}"#,
            r#"{"query":"q","variables":{"a":1},"params":{"a":1}}"#,
            r#"{"query":"q","variables":[1]}"#,
            r#"{"query":"q","variables":{"0":1}}"#,
            r#"{"query":"q","variables":{"a":1,"a":2}}"#,
        ] {
            assert!(cypher(text.as_bytes()).is_none(), "{text}");
        }
    }

    #[test]
    fn a_value_the_statement_may_hold_as_text_is_not_bound() {
        assert_eq!(bindable("142"), Some(Value::Int(142)));
        assert_eq!(bindable("-7"), Some(Value::Int(-7)));
        assert_eq!(bindable(r#""a\nb""#), Some(Value::Text("a\nb".into())));
        assert_eq!(bindable(r#""2024-01-01T10:00:00Z""#), Some(Value::Text("2024-01-01T10:00:00Z".into())));
        for text in ["-0", "-", "2147483648", "1.0", "1e3", "null", "true", "[1]"] {
            assert_eq!(bindable(text), None, "{text}");
        }
    }

    #[test]
    fn a_kept_answer_is_read_as_python_wrote_it() {
        let entry = br#"{"segments":[["t","{\"data\":{"],["n",0],["p","k:0",2],["t",",\"\u00e9"]],"rows":7,"names":["a","b"]}"#;
        let segments = vec![
            Segment::Text(r#"{"data":{"#.into()),
            Segment::Name(0),
            Segment::List("k:0".into(), 2),
            Segment::Text(",\"é".into()),
        ];
        assert_eq!(outer(entry), Some(Outer { segments, rows: 7, roots: 2 }));
        for other in [&br#"{"segments":[],"rows":1}"#[..], br#"{"segments":[["n",0]],"rows":1,"names":[]}"#, b"ARROW1"] {
            assert_eq!(outer(other), None);
        }
        let replica = r#"[{"source": "s", "schema": "a", "table": "t", "built_at": "2026-12-14T01:02:03+00:00"}]"#;
        let read = format!(r#"{{"region": "us", "replicas": {replica}, "views": []}}"#);
        let all = format!(r#"[{read}, {{"region": "eu"}}]"#);
        let meta = format!(r#"{{"cached_at": 1765650000.25, "ttl": 300, "reads": {all}}}"#);
        let reads = vec![&*read, r#"{"region": "eu"}"#];
        assert_eq!(kept(meta.as_bytes()), Some(Kept { at: 1_765_650_000.25, reads, all: &all }));
        assert_eq!(kept(br#"{"cached_at": 1765650000.25, "ttl": 300}"#), None);
        assert_eq!(kept(b"{}"), None);
    }

    #[test]
    fn an_encoded_answer_is_read_as_python_packed_it() {
        let packed = |header: &str, parts: &str| {
            [&(header.len() as u32).to_be_bytes()[..], header.as_bytes(), parts.as_bytes()].concat()
        };
        let data = packed(r#"{"lengths":[9,5,4],"facts":{"rows":1},"warnings":[]}"#, r#"[{"a":1}]["a"]null"#);
        let parts = vec![&br#"[{"a":1}]"#[..], br#"["a"]"#, b"null"];
        assert_eq!(encoded(&data, 3), Some(Encoding { rows: 1, parts }));
        for (header, parts) in [
            (r#"{"lengths":[1,1,1],"facts":{},"warnings":[]}"#, "abc"),
            (r#"{"lengths":[1,1,1],"facts":{"rows":1},"warnings":[{"code":"c"}]}"#, "abc"),
            (r#"{"lengths":[1,1,1],"facts":{"rows":1},"warnings":[]}"#, "abcd"),
            (r#"{"lengths":[1,1,1],"facts":{"rows":1},"warnings":[]}"#, "ab"),
            (r#"{"lengths":[1,2],"facts":{"rows":1},"warnings":[]}"#, "abc"),
            ("[]", ""),
        ] {
            assert_eq!(encoded(&packed(header, parts), 3), None, "{header}");
        }
        for short in [&b""[..], b"\0\0\0", b"\0\0\0\x09{}"] {
            assert_eq!(encoded(short, 3), None);
        }
    }

    #[test]
    fn a_message_is_quoted_as_orjson_quotes_it() {
        assert_eq!(quoted("a \"b\" \\ \n\t\u{1}\u{7f}é/"), "\"a \\\"b\\\" \\\\ \\n\\t\\u0001\u{7f}é/\"");
    }
}
