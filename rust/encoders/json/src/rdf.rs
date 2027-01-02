//! REQ-2135, REQ-2194: the RDF terms of a SPARQL answer, read from the JSON its statement built of
//! them (gql/terms.py): a row of a table, whose IRI is built from its key (gql/iri.py); a graph
//! session's node, which its session names (sparql_query/session_graph.py, `SessionTerms`); an IRI; a
//! glossary term; and a literal.
//!
//! A literal is held as rdflib holds it, whose serializers wrote these answers first: a text typed as a
//! number, a boolean, a date or a time is read and written back (`007` is `7`), and one its datatype
//! has no value for stands as it is. The durations, base64Binary and the XML and HTML literals, which a
//! query writes as constants and no column holds, stand as they were written.

use std::borrow::Cow;
use std::collections::HashMap;

use crate::json::{self, Floats};
use crate::kept::Unwritten;
use crate::pyval::P;
use crate::{fmt, pywrite, text};

pub type Done = Result<(), Unwritten>;

pub const XSD: &str = "http://www.w3.org/2001/XMLSchema#";
pub const RDF_TYPE: &[u8] = b"http://www.w3.org/1999/02/22-rdf-syntax-ns#type";
/// The characters rdflib refuses in an IRI it writes as N3 (`term._invalid_uri_chars`).
const NOT_IN_N3: &[u8] = b"<>\" {}|\\^`";
/// The deepest a JSON value an expression made is written: a JSON answer's own depth.
const DEPTH: usize = 255;
/// A decimal's exponent past this is not written out in digits.
const EXPONENT_DIGITS: usize = 6;

pub fn refused<T>(said: impl Into<String>) -> Result<T, Unwritten> {
    Err(Unwritten::Refused(said.into()))
}

/// The names a graph session gives the nodes of its answers (`SessionTerms`).
#[derive(Default)]
pub struct Session {
    /// Each session node an IRI names, and that IRI.
    pub iris: HashMap<String, String>,
    /// Each model label, and its domain and table.
    pub models: HashMap<String, (String, String)>,
}

/// What the terms of an answer are named by.
pub struct Terms {
    /// What a subject's IRI begins with (gql/iri.py, `iri_base`).
    base: Box<str>,
    /// None of an answer read over no session, which holds no session's node.
    session: Option<Session>,
}

impl Terms {
    pub fn new(base: String, session: Option<Session>) -> Self {
        Self { base: base.into(), session }
    }

    /// The RDF term of one cell; None for an unbound variable.
    pub fn of(&self, cell: &P) -> Result<Option<Term<'static>>, Unwritten> {
        let read;
        let value = match cell {
            P::None => return Ok(None),
            P::Str(text) => {
                read = match json::parse(text, Floats::Plain) {
                    Ok(read) => read,
                    Err(_) => return refused("an RDF term of the answer is not JSON"),
                };
                &read
            }
            cell => cell,
        };
        let P::Dict(entries) = value else { return refused("an RDF term of the answer is not an object") };
        let term = if let Some(node) = get(entries, "session") {
            self.session_node(node)?
        } else if let Some(node) = get(entries, "node") {
            let P::Dict(node) = node else { return refused("a subject of the answer is not an object") };
            let (Some(domain), Some(table), Some(P::List(keys))) = (get(node, "domain"), get(node, "table"), get(node, "key")) else {
                return refused("a subject of the answer does not name its table and key");
            };
            self.subject(&as_text(domain)?, &as_text(table)?, keys.iter().map(as_text))?
        } else if let Some(iri) = get(entries, "iri") {
            Term::Iri(Cow::Owned(utf8(iri)?.to_vec()))
        } else if let Some(name) = get(entries, "term") {
            let mut iri = self.under("/vocab/term/");
            segment(&mut iri, &as_text(name)?);
            Term::Iri(Cow::Owned(iri))
        } else if let Some(value) = get(entries, "literal") {
            literal(value, get(entries, "datatype"), get(entries, "lang"))?
        } else {
            return refused("an RDF term of the answer is of no kind");
        };
        Ok(Some(term.into_owned()))
    }

    fn under(&self, path: &str) -> Vec<u8> {
        let mut iri = Vec::with_capacity(self.base.len() + path.len() + 32);
        iri.extend_from_slice(self.base.as_bytes());
        iri.extend_from_slice(path.as_bytes());
        iri
    }

    /// The IRI of a table's row (`iri.subject_iri`).
    fn subject<'k>(
        &self,
        domain: &[u8],
        table: &[u8],
        keys: impl Iterator<Item = Result<Cow<'k, [u8]>, Unwritten>>,
    ) -> Result<Term<'static>, Unwritten> {
        let mut iri = self.under("/id/");
        segment(&mut iri, domain);
        iri.push(b'/');
        segment(&mut iri, table);
        iri.push(b'/');
        let mut none = true;
        for key in keys {
            if !none {
                iri.push(b';');
            }
            none = false;
            segment(&mut iri, &key?);
        }
        if none {
            return refused(format!(
                "A subject of {}.{} needs its key values",
                String::from_utf8_lossy(domain),
                String::from_utf8_lossy(table)
            ));
        }
        Ok(Term::Iri(Cow::Owned(iri)))
    }

    /// `SessionTerms.term`: a session node's IRI, or a blank node where it has none; a model row's IRI.
    fn session_node(&self, node: &P) -> Result<Term<'static>, Unwritten> {
        // A session's node is answered only by a read over a session.
        let Some(session) = &self.session else { return refused("a session node is answered only by a read over a session") };
        let id = std::str::from_utf8(utf8(node)?).expect("checked to be UTF-8");
        if let Some(iri) = session.iris.get(id) {
            return Ok(Term::Iri(Cow::Owned(iri.clone().into_bytes())));
        }
        let Some((label, key)) = id.split_once('|') else {
            return Ok(Term::Blank(Cow::Owned(id.bytes().filter(|b| b.is_ascii_alphanumeric() || *b == b'_').collect())));
        };
        let Some((domain, table)) = session.models.get(label) else {
            return refused(format!("the answer names a row of {label:?}, no label of the model"));
        };
        self.subject(domain.as_bytes(), table.as_bytes(), model_keys(key).into_iter().map(|key| Ok(Cow::Owned(key))))
    }
}

/// A model row's key text as its key values: split at each `|` no backslash escapes, each unescaped.
fn model_keys(key: &str) -> Vec<Vec<u8>> {
    let mut values = vec![Vec::new()];
    let mut escaped = false;
    for b in key.bytes() {
        match b {
            b'\\' if !escaped => {
                escaped = true;
                continue;
            }
            b'|' if !escaped => values.push(Vec::new()),
            b => values.last_mut().expect("begun with one").push(b),
        }
        escaped = false;
    }
    values
}

fn get<'p, 'a>(entries: &'p [(Cow<'a, [u8]>, P<'a>)], name: &str) -> Option<&'p P<'a>> {
    entries.iter().find(|(key, _)| **key == *name.as_bytes()).map(|(_, value)| value)
}

/// The text of a value that is one, when it is UTF-8 (a lone surrogate's escape is not).
fn utf8<'p>(value: &'p P) -> Result<&'p [u8], Unwritten> {
    match value {
        P::Str(text) if std::str::from_utf8(text).is_ok() => Ok(text),
        P::Str(_) => refused("a text of the answer holds a lone UTF-16 surrogate, which is no character"),
        _ => refused("a name in an RDF term of the answer is not a text"),
    }
}

/// `str(value)`.
fn as_text<'p>(value: &'p P) -> Result<Cow<'p, [u8]>, Unwritten> {
    if let P::Str(_) = value {
        return utf8(value).map(Cow::Borrowed);
    }
    let mut said = Vec::new();
    pywrite::py_str(&mut said, value);
    Ok(Cow::Owned(said))
}

/// `urllib.parse.quote(value, safe="")` (gql/iri.py, `_segment`).
fn segment(out: &mut Vec<u8>, text: &[u8]) {
    const HEX: &[u8; 16] = b"0123456789ABCDEF";
    for &b in text {
        if b.is_ascii_alphanumeric() || b"_.-~".contains(&b) {
            out.push(b);
        } else {
            out.extend_from_slice(&[b'%', HEX[(b >> 4) as usize], HEX[(b & 15) as usize]]);
        }
    }
}

// -- a term ---------------------------------------------------------------------------------------

/// An RDF term of the answer, as rdflib holds it.
#[derive(Clone, Debug)]
pub enum Term<'a> {
    Iri(Cow<'a, [u8]>),
    /// A blank node, by its label.
    Blank(Cow<'a, [u8]>),
    /// `void`: its value is one Python holds false (a zero, `False`), whose text XML leaves out
    /// (`XMLGenerator.characters` writes nothing of a false value).
    Literal { text: Cow<'a, [u8]>, datatype: Option<Cow<'a, [u8]>>, lang: Option<Cow<'a, [u8]>>, void: bool },
}

impl<'a> Term<'a> {
    pub fn into_owned(self) -> Term<'static> {
        let owned = |text: Cow<[u8]>| Cow::Owned(text.into_owned());
        match self {
            Term::Iri(iri) => Term::Iri(owned(iri)),
            Term::Blank(label) => Term::Blank(owned(label)),
            Term::Literal { text, datatype, lang, void } => {
                Term::Literal { text: owned(text), datatype: datatype.map(owned), lang: lang.map(owned), void }
            }
        }
    }

    /// The IRI or blank node (`_:` and its label) `name` is.
    pub fn named(name: &'a str) -> Self {
        match name.strip_prefix("_:") {
            Some(label) => Term::Blank(Cow::Borrowed(label.as_bytes())),
            None => Term::Iri(Cow::Borrowed(name.as_bytes())),
        }
    }
}

/// `<iri>`, refused in rdflib's words where N3 cannot hold it.
pub fn iri_n3(out: &mut Vec<u8>, iri: &[u8]) -> Done {
    if iri.iter().any(|b| NOT_IN_N3.contains(b)) {
        return refused(format!(
            "\"{}\" does not look like a valid URI, I cannot serialize this as N3/Turtle. Perhaps you wanted to urlencode it?",
            String::from_utf8_lossy(iri)
        ));
    }
    out.push(b'<');
    out.extend_from_slice(iri);
    out.push(b'>');
    Ok(())
}

/// The text of a number N3 writes: an infinity and a NaN in XSD's words, not Python's.
pub fn n3_number<'t>(text: &'t [u8], datatype: Option<&[u8]>) -> &'t [u8] {
    if !matches!(datatype.and_then(local), Some("double" | "float" | "decimal")) {
        return text;
    }
    match text {
        b"inf" | b"Infinity" => b"INF",
        b"-inf" | b"-Infinity" => b"-INF",
        b"nan" => b"NaN",
        text => text,
    }
}

/// The name of an XSD datatype.
pub fn local(datatype: &[u8]) -> Option<&str> {
    std::str::from_utf8(datatype.strip_prefix(XSD.as_bytes())?).ok()
}

/// `Literal(value, lang=lang, datatype=datatype if datatype and not lang else None)` as rdflib holds
/// it: its text, and its datatype, given or inferred.
fn literal<'a>(value: &'a P, datatype: Option<&'a P>, lang: Option<&'a P>) -> Result<Term<'a>, Unwritten> {
    let said = |given: Option<&'a P>| match given {
        None | Some(P::None) => Ok(None),
        Some(given) => utf8(given).map(|said| (!said.is_empty()).then_some(said)),
    };
    let lang = said(lang)?;
    let datatype = if lang.is_some() { None } else { said(datatype)? };
    let held = match value {
        P::Str(_) => Some(Cow::Borrowed(utf8(value)?)),
        // REQ-2135: a JSON value an expression made is its JSON text, never Python's text of it.
        P::List(_) | P::Dict(_) => {
            let mut said = Vec::new();
            json_text(&mut said, value, 0)?;
            Some(Cow::Owned(said))
        }
        _ => None,
    };
    if let Some(text) = held {
        if let Some(tag) = lang.filter(|tag| !is_language(tag)) {
            return refused(format!("'{}' is not a valid language tag!", String::from_utf8_lossy(tag)));
        }
        let (text, void) = match datatype {
            Some(datatype) => lexical(text, datatype),
            None => (text, false),
        };
        return Ok(Term::Literal { text, datatype: datatype.map(Cow::Borrowed), lang: lang.map(Cow::Borrowed), void });
    }
    // A number or a boolean has a datatype, so no language.
    let mut text = Vec::new();
    let (inferred, void) = match value {
        P::Int(i) => {
            fmt::write_int(&mut text, *i);
            ("integer", *i == 0)
        }
        P::BigInt(digits) => {
            text.extend_from_slice(digits.as_bytes());
            ("integer", false)
        }
        P::JNum(_) | P::Float(_) | P::Float4(_) => {
            let f = match value {
                P::JNum(number) => number.parse().expect("JSON's number is a float"),
                P::Float4(f) => f64::from(*f),
                P::Float(f) => *f,
                _ => unreachable!("a float"),
            };
            text::float_repr(&mut text, f);
            ("double", f == 0.0)
        }
        P::Dec(d) => {
            text::decimal_f(&mut text, d);
            ("decimal", d.coef == "0")
        }
        P::Bool(b) => {
            text.extend_from_slice(if *b { b"true" } else { b"false" });
            ("boolean", !b)
        }
        P::None => return refused("a literal of the answer has no value"),
        _ => return refused("a literal of the answer is of no type JSON has"),
    };
    let datatype = datatype.map_or_else(|| Cow::Owned(format!("{XSD}{inferred}").into_bytes()), Cow::Borrowed);
    Ok(Term::Literal { text: Cow::Owned(text), datatype: Some(datatype), lang: None, void })
}

/// `json.dumps(value, ensure_ascii=False)`.
fn json_text(out: &mut Vec<u8>, value: &P, depth: usize) -> Done {
    if depth > DEPTH {
        return refused("a literal of the answer nests deeper than a JSON answer can");
    }
    match value {
        P::None => out.extend_from_slice(b"null"),
        P::Bool(b) => out.extend_from_slice(if *b { b"true" } else { b"false" }),
        P::Int(i) => fmt::write_int(out, *i),
        P::BigInt(digits) => out.extend_from_slice(digits.as_bytes()),
        P::JNum(number) => text::float_repr(out, number.parse().expect("JSON's number is a float")),
        P::Float(f) => match text::float_special(*f) {
            Some(special) => out.extend_from_slice(special),
            None => text::float_repr(out, *f),
        },
        P::Str(_) => json_string(out, utf8(value)?),
        P::List(items) => {
            out.push(b'[');
            for (at, item) in items.iter().enumerate() {
                if at > 0 {
                    out.extend_from_slice(b", ");
                }
                json_text(out, item, depth + 1)?;
            }
            out.push(b']');
        }
        P::Dict(entries) => {
            out.push(b'{');
            for (at, (key, item)) in entries.iter().enumerate() {
                if at > 0 {
                    out.extend_from_slice(b", ");
                }
                json_string(out, utf8(&P::Str(Cow::Borrowed(&key[..])))?);
                out.extend_from_slice(b": ");
                json_text(out, item, depth + 1)?;
            }
            out.push(b'}');
        }
        _ => return refused("a literal of the answer holds a value JSON has no form of"),
    }
    Ok(())
}

/// `json.encoder.py_encode_basestring`.
fn json_string(out: &mut Vec<u8>, text: &[u8]) {
    out.push(b'"');
    for &b in text {
        match b {
            b'"' => out.extend_from_slice(b"\\\""),
            b'\\' => out.extend_from_slice(b"\\\\"),
            b'\n' => out.extend_from_slice(b"\\n"),
            b'\r' => out.extend_from_slice(b"\\r"),
            b'\t' => out.extend_from_slice(b"\\t"),
            0x08 => out.extend_from_slice(b"\\b"),
            0x0c => out.extend_from_slice(b"\\f"),
            0..=0x1f => out.extend_from_slice(format!("\\u{b:04x}").as_bytes()),
            b => out.push(b),
        }
    }
    out.push(b'"');
}

/// A language tag as rdflib takes it and keeps it, in the case it was given.
fn is_language(tag: &[u8]) -> bool {
    let mut parts = tag.split(|b| *b == b'-');
    let first = parts.next().unwrap_or_default();
    (1..=8).contains(&first.len())
        && first.iter().all(u8::is_ascii_alphabetic)
        && parts.all(|part| (1..=8).contains(&part.len()) && part.iter().all(u8::is_ascii_alphanumeric))
}

// -- a typed text, read and written back ------------------------------------------------------------

/// `text` as its datatype writes the value it is of, and whether Python holds that value false; as it
/// is where it is of none.
fn lexical<'a>(given: Cow<'a, [u8]>, datatype: &[u8]) -> (Cow<'a, [u8]>, bool) {
    let Some(name) = local(datatype) else { return (given, false) };
    let text = std::str::from_utf8(&given).expect("a literal's text is UTF-8");
    let read = match name {
        "integer" | "long" | "int" | "short" | "byte" | "nonPositiveInteger" | "nonNegativeInteger" | "negativeInteger"
        | "positiveInteger" | "unsignedLong" | "unsignedInt" | "unsignedShort" | "unsignedByte" => integer(text),
        "decimal" => decimal(text),
        "double" | "float" => float(text),
        "boolean" => {
            let holds = matches!(text.to_lowercase().as_str(), "1" | "true");
            Some((if holds { "true" } else { "false" }.into(), !holds))
        }
        "dateTime" => date_time(text).map(|said| (said, false)),
        "date" => xsd_date(text).map(|said| (said, false)),
        "time" => clock(text.strip_prefix('T').unwrap_or(text)).map(|said| (said, false)),
        "hexBinary" => (text.len() % 2 == 0 && !text.is_empty() && text.bytes().all(|b| b.is_ascii_hexdigit()))
            .then(|| (text.to_ascii_lowercase(), false)),
        "normalizedString" => Some((spaced(text), false)),
        "token" => {
            let words = spaced(text);
            Some((words.trim().split(' ').filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" "), false))
        }
        _ => None,
    };
    match read {
        Some((said, void)) => (Cow::Owned(said.into_bytes()), void),
        None => (given, false),
    }
}

fn spaced(text: &str) -> String {
    text.replace(['\t', '\n', '\r'], " ")
}

/// `text` without the underscores Python lets stand between two digits; None where one stands
/// elsewhere.
fn ungrouped(text: &str) -> Option<Cow<'_, str>> {
    if !text.contains('_') {
        return Some(Cow::Borrowed(text));
    }
    let bytes = text.as_bytes();
    let digit = |at: Option<usize>| at.and_then(|at| bytes.get(at)).is_some_and(u8::is_ascii_digit);
    let between = (0..bytes.len()).filter(|at| bytes[*at] == b'_').all(|at| digit(at.checked_sub(1)) && digit(Some(at + 1)));
    between.then(|| Cow::Owned(text.replace('_', "")))
}

fn signed(text: &str) -> (bool, &str) {
    match text.as_bytes().first() {
        Some(b'-') => (true, &text[1..]),
        Some(b'+') => (false, &text[1..]),
        _ => (false, text),
    }
}

/// `str(int(text))`.
fn integer(text: &str) -> Option<(String, bool)> {
    let text = ungrouped(text.trim())?;
    let (neg, digits) = signed(&text);
    if digits.is_empty() || digits.len() > 4300 || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let digits = digits.trim_start_matches('0');
    Some(match (digits.is_empty(), neg) {
        (true, _) => ("0".into(), true),
        (false, true) => (format!("-{digits}"), false),
        (false, false) => (digits.into(), false),
    })
}

/// `f"{Decimal(text):f}"`.
fn decimal(text: &str) -> Option<(String, bool)> {
    let text = text.trim().replace('_', "");
    let (neg, body) = signed(&text);
    let sign = if neg { "-" } else { "" };
    let lower = body.to_ascii_lowercase();
    if matches!(lower.as_str(), "inf" | "infinity") {
        return Some((format!("{sign}Infinity"), false));
    }
    for (said, name) in [("snan", "sNaN"), ("nan", "NaN")] {
        if let Some(payload) = lower.strip_prefix(said) {
            let digits = payload.bytes().all(|b| b.is_ascii_digit());
            return digits.then(|| (format!("{sign}{name}{}", payload.trim_start_matches('0')), false));
        }
    }
    let (mantissa, exponent) = body.split_once(['e', 'E']).map_or((body, None), |(m, e)| (m, Some(e)));
    if let Some(exponent) = exponent {
        let digits = signed(exponent).1;
        if digits.is_empty() || digits.len() > EXPONENT_DIGITS || !digits.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
    }
    let (whole, fraction) = mantissa.split_once('.').unwrap_or((mantissa, ""));
    if whole.len() + fraction.len() == 0 || !whole.bytes().chain(fraction.bytes()).all(|b| b.is_ascii_digit()) {
        return None;
    }
    let mut read = text::decimal_of_number(&format!("{whole}.{fraction}e{}", exponent.unwrap_or("0").trim_start_matches('+')));
    read.neg = neg;
    let mut said = Vec::new();
    text::decimal_f(&mut said, &read);
    Some((String::from_utf8(said).expect("a decimal is ASCII"), read.coef == "0"))
}

/// `str(float(text))`.
fn float(text: &str) -> Option<(String, bool)> {
    let value: f64 = ungrouped(text.trim())?.parse().ok()?;
    let mut said = Vec::new();
    text::float_repr(&mut said, value);
    Some((String::from_utf8(said).expect("a float is ASCII"), value == 0.0))
}

fn digits(text: &[u8]) -> Option<u32> {
    if text.is_empty() || !text.iter().all(u8::is_ascii_digit) {
        return None;
    }
    std::str::from_utf8(text).ok()?.parse().ok()
}

/// `date.fromisoformat(text).isoformat()` of `YYYY-MM-DD` and `YYYYMMDD`.
fn date(text: &[u8]) -> Option<String> {
    let (year, month, day) = match text.len() {
        10 if text[4] == b'-' && text[7] == b'-' => (&text[..4], &text[5..7], &text[8..]),
        8 => (&text[..4], &text[4..6], &text[6..]),
        _ => return None,
    };
    let (year, month, day) = (digits(year)?, digits(month)?, digits(day)?);
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days = [31, if leap { 29 } else { 28 }, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
    let valid = (1..=9999).contains(&year) && (1..=12).contains(&month) && day >= 1 && day <= days[month as usize - 1];
    valid.then(|| format!("{year:04}-{month:02}-{day:02}"))
}

/// rdflib's `parse_xsd_date`: a date, its time zone or its time left off.
fn xsd_date(text: &str) -> Option<String> {
    let text = text.strip_suffix(['Z', 'z']).unwrap_or(text);
    if text.starts_with('-') {
        return None; // before year 1, which Python has no date of
    }
    let day = if let Some((day, _)) = text.split_once('T') {
        day
    } else if let Some(at) = text.rfind('+').filter(|at| *at > 0) {
        &text[..at]
    } else {
        text.rsplit_once('-').filter(|(_, zone)| zone.contains(':')).map_or(text, |(day, _)| day)
    };
    if day.contains('-') { date(day.as_bytes()) } else { None }
}

/// The hours, minutes, seconds and microseconds `HH[:MM[:SS[.f]]]` says, its colons left out of all of
/// it or none: what follows a sixth digit of the fraction is dropped.
fn hours(text: &[u8]) -> Option<(u32, u32, u32, u32)> {
    let mut parts = [0u32; 3];
    let apart = text.get(2) == Some(&b':');
    let mut at = 0;
    for (n, part) in parts.iter_mut().enumerate() {
        *part = digits(text.get(at..at + 2)?)?;
        at += 2;
        match text.get(at) {
            None => return Some((parts[0], parts[1], parts[2], 0)),
            Some(b'.' | b',') if n == 2 => {}
            Some(b':') if apart && n < 2 => at += 1,
            Some(_) if !apart && n < 2 => {}
            Some(_) => return None,
        }
    }
    let fraction = &text[at + 1..];
    if !fraction.iter().all(u8::is_ascii_digit) {
        return None;
    }
    let kept = &fraction[..fraction.len().min(6)];
    Some((parts[0], parts[1], parts[2], digits(kept)? * 10u32.pow(6 - kept.len() as u32)))
}

fn fraction(micros: u32) -> String {
    if micros == 0 { String::new() } else { format!(".{micros:06}") }
}

/// `time.fromisoformat(text).isoformat()`.
fn clock(text: &str) -> Option<String> {
    let bytes = text.as_bytes();
    let zone = bytes.iter().position(|b| matches!(b, b'+' | b'-' | b'Z')).unwrap_or(bytes.len());
    let (hour, minute, second, micros) = hours(&bytes[..zone])?;
    if hour > 23 || minute > 59 || second > 59 {
        return None;
    }
    let said = format!("{hour:02}:{minute:02}:{second:02}{}", fraction(micros));
    let offset = match &bytes[zone..] {
        [] => String::new(),
        b"Z" => "+00:00".into(),
        [b'Z', ..] => return None,
        [sign, offset @ ..] => {
            let (hour, minute, second, micros) = hours(offset)?;
            let seconds = hour * 3600 + minute * 60 + second;
            if seconds >= 86_400 {
                return None;
            }
            let sign = if seconds == 0 && micros == 0 { '+' } else { char::from(*sign) };
            let past = if second == 0 && micros == 0 { String::new() } else { format!(":{:02}{}", seconds % 60, fraction(micros)) };
            format!("{sign}{:02}:{:02}{past}", seconds / 3600, seconds / 60 % 60)
        }
    };
    Some(said + &offset)
}

/// `datetime.fromisoformat(text).isoformat()`.
fn date_time(text: &str) -> Option<String> {
    let bytes = text.as_bytes();
    let length = if bytes.get(4) == Some(&b'-') { 10 } else { 8 };
    let day = date(bytes.get(..length)?)?;
    let Some(rest) = text.get(length..).filter(|rest| !rest.is_empty()) else {
        return (bytes.len() == length).then(|| format!("{day}T00:00:00"));
    };
    let mut rest = rest.chars();
    rest.next(); // any one character stands between a date and its time
    Some(format!("{day}T{}", clock(rest.as_str())?))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn said(term: &str) -> (String, Option<String>, bool) {
        let terms = Terms::new("http://h".into(), None);
        match terms.of(&P::Str(Cow::Borrowed(term.as_bytes()))).unwrap().unwrap() {
            Term::Literal { text, datatype, void, .. } => {
                let local = datatype.map(|d| local(&d).unwrap().to_string());
                (String::from_utf8(text.into_owned()).unwrap(), local, void)
            }
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn a_typed_text_is_read_and_written_back() {
        for (text, datatype, expected) in [
            ("007", "integer", "7"),
            (" +1_000 ", "integer", "1000"),
            ("abc", "integer", "abc"),
            ("1.50", "decimal", "1.50"),
            ("1e3", "decimal", "1000"),
            ("nan", "decimal", "NaN"),
            ("1e9999999999", "decimal", "1e9999999999"),
            ("1e3", "double", "1000.0"),
            ("Infinity", "double", "inf"),
            ("1", "boolean", "true"),
            ("2024-02-29 10:11:12+00", "dateTime", "2024-02-29T10:11:12+00:00"),
            ("2024-02-29T10:11:12.1234567Z", "dateTime", "2024-02-29T10:11:12.123456+00:00"),
            ("2024-02-29", "dateTime", "2024-02-29T00:00:00"),
            ("2024-02-29T10:11:12-05:30", "dateTime", "2024-02-29T10:11:12-05:30"),
            ("2024-13-29T10:11:12", "dateTime", "2024-13-29T10:11:12"),
            ("2024-02-29Z", "date", "2024-02-29"),
            ("2024-02-29-09:00", "date", "2024-02-29"),
            ("10:11", "time", "10:11:00"),
            ("P1D", "duration", "P1D"),
        ] {
            let term = format!(r#"{{"literal":"{text}","datatype":"{XSD}{datatype}"}}"#);
            assert_eq!(said(&term).0, expected, "{text} {datatype}");
        }
    }

    #[test]
    fn a_json_value_is_its_json_text() {
        assert_eq!(said_plain(r#"{"literal":{"a":[1,null,"é\n"],"b":1.50}}"#), "{\"a\": [1, null, \"é\\n\"], \"b\": 1.5}");
    }

    fn said_plain(term: &str) -> String {
        let terms = Terms::new("http://h".into(), None);
        match terms.of(&P::Str(Cow::Borrowed(term.as_bytes()))).unwrap().unwrap() {
            Term::Literal { text, datatype: None, .. } => String::from_utf8(text.into_owned()).unwrap(),
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn a_number_keeps_the_datatype_given_it() {
        assert_eq!(said(&format!(r#"{{"literal":0,"datatype":"{XSD}float"}}"#)), ("0".into(), Some("float".into()), true));
        assert_eq!(said(r#"{"literal":NaN}"#), ("nan".into(), Some("double".into()), false));
    }

    #[test]
    fn a_sessions_node_is_named_by_its_session() {
        let session = Session {
            iris: [("e:1".to_string(), "http://x/1".to_string())].into(),
            models: [("Order".to_string(), ("sales".to_string(), "orders".to_string()))].into(),
        };
        let terms = Terms::new("http://h".into(), Some(session));
        let of = |id: &str| match terms.of(&P::Dict(vec![(Cow::Borrowed(b"session"), P::owned_str(id.into()))])).unwrap().unwrap() {
            Term::Iri(iri) => String::from_utf8(iri.into_owned()).unwrap(),
            Term::Blank(label) => format!("_:{}", String::from_utf8(label.into_owned()).unwrap()),
            other => panic!("{other:?}"),
        };
        assert_eq!(of("e:1"), "http://x/1");
        assert_eq!(of("e:2"), "_:e2");
        assert_eq!(of(r"Order|a\|b|7"), "http://h/id/sales/orders/a%7Cb;7");
        assert!(terms.of(&P::Str(Cow::Borrowed(br#"{"other":1}"#))).is_err());
    }
}
