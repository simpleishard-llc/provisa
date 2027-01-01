// A SPARQL request (provisa/api/rest/sparql_router.py, `_query_text`), read as the SPARQL 1.1
// Protocol sends it: `?query=` on a `GET`, an `application/sparql-query` body or a form's `query`
// field on a `POST`. What else the request may say (an update, a dataset, the domain filter's
// selection, a form of answer it does not accept, a query string on a `POST`) is Python's, and so is
// anything Python reads otherwise: a value that is not UTF-8, a `%` that begins no escape, a field
// named twice.
//
// The answer's form is chosen as Python chooses it (sparql_query/results.py, `negotiate`), once for a
// SELECT and once for an ASK: the read is kept under both, so a request is answered in the form Python
// gave the request it was kept from.

use std::borrow::Cow;

use crate::json::Body;

/// The media type of an answer (sparql_query/results.py, `RESULT_FORMATS`), in that order.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Format {
    Json,
    Xml,
    Csv,
    Tsv,
}

impl Format {
    const SELECT: [Self; 4] = [Self::Json, Self::Xml, Self::Csv, Self::Tsv];
    /// A boolean has no CSV or TSV.
    const ASK: [Self; 2] = [Self::Json, Self::Xml];

    pub fn index(self) -> usize {
        self as usize
    }

    fn media(self) -> &'static str {
        match self {
            Self::Json => "application/sparql-results+json",
            Self::Xml => "application/sparql-results+xml",
            Self::Csv => "text/csv",
            Self::Tsv => "text/tab-separated-values",
        }
    }
}

/// How a SPARQL request was asked, beyond its query.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Asked<'a> {
    /// A `GET`'s query string as it was sent, which its span names; None for a `POST`.
    pub target: Option<&'a str>,
    /// Whether a `POST` sent its query as a form's field.
    pub form: bool,
    /// The form of the answer to a SELECT.
    pub select: Format,
    /// The form of the answer to an ASK; None where Python refuses the request one (406).
    pub ask: Option<Format>,
}

impl Asked<'_> {
    /// What names the read beside its query.
    pub fn parts(&self) -> Vec<u8> {
        let mut parts = vec![b's', self.select as u8, b'a', self.ask.map_or(9, |f| f as u8), b'f', self.form.into()];
        if let Some(target) = self.target {
            parts.push(b'?');
            parts.extend_from_slice(target.as_bytes());
        }
        parts
    }
}

/// The request's query, and how it was asked; None for any request that is Python's.
pub fn body<'a>(query_string: Option<&'a str>, sent: &[(&str, &str)], body: &'a [u8]) -> Option<Body<'a>> {
    let accept = once(sent, "accept")?;
    let select = negotiate(accept, &Format::SELECT).ok()??;
    let ask = negotiate(accept, &Format::ASK).ok()?;
    let (query, form) = match query_string {
        Some(string) => {
            if !body.is_empty() {
                return None;
            }
            (only_query(string.as_bytes())?, false)
        }
        None => {
            let sent_kind = once(sent, "content-type")??;
            let first = sent_kind.split(';').next().unwrap_or_default().trim_matches([' ', '\t']);
            let kind = first.to_ascii_lowercase();
            match kind.as_str() {
                "application/sparql-query" => (Cow::Borrowed(std::str::from_utf8(body).ok()?), false),
                // Python reads a byte past ASCII in a form as Latin-1. Starlette reads the form's
                // fields only where python_multipart.parse_options_header names the type: past a
                // ';' that function keeps the type's case, so only the exact name is read there.
                "application/x-www-form-urlencoded"
                    if body.is_ascii() && (!sent_kind.contains(';') || first == kind) =>
                {
                    (only_query(body)?, true)
                }
                _ => return None,
            }
        }
    };
    if query.is_empty() {
        return None;
    }
    let sparql = Some(Asked { target: query_string, form, select, ask });
    Some(Body { query, operation: None, variables: Vec::new(), written: Vec::new(), sql: None, sparql })
}

/// The one value of the header `name` (in any case), None when there is none; Python's when it is
/// sent twice.
fn once<'a>(sent: &[(&str, &'a str)], name: &str) -> Option<Option<&'a str>> {
    let mut said = sent.iter().filter(|(held, _)| held.eq_ignore_ascii_case(name)).map(|(_, value)| *value);
    match (said.next(), said.next()) {
        (_, Some(_)) => None,
        (value, None) => Some(value),
    }
}

/// `negotiate(accept, form)` of `formats`, the form's: Ok(None) where Python refuses it (406), Err
/// where Python reads the header otherwise than this does.
fn negotiate(accept: Option<&str>, formats: &[Format]) -> Result<Option<Format>, ()> {
    let Some(accept) = accept.filter(|accept| !accept.is_empty()) else { return Ok(Some(formats[0])) };
    // Python's str.strip and str.lower read more than ASCII spaces and letters: such a header is
    // Python's.
    if !accept.bytes().all(|b| b == b'\t' || (b' '..=b'~').contains(&b)) {
        return Err(());
    }
    let mut ranked = Vec::new();
    for (at, part) in accept.split(',').enumerate() {
        let mut pieces = part.split(';').map(|piece| piece.trim_matches([' ', '\t']));
        let media = pieces.next().unwrap_or_default().to_ascii_lowercase();
        let mut q = 1.0_f64;
        for piece in pieces {
            if let Some(number) = piece.strip_prefix("q=") {
                q = quality(number).ok_or(())?;
            }
        }
        let media = match media.as_str() {
            "application/json" => Format::Json.media().to_string(),
            "text/plain" => "application/n-triples".to_string(),
            _ => media,
        };
        ranked.push((q, at, media));
    }
    ranked.sort_by(|a, b| b.0.total_cmp(&a.0).then(a.1.cmp(&b.1)));
    for (_, _, media) in &ranked {
        if matches!(media.as_str(), "*/*" | "application/*" | "text/*") {
            return Ok(Some(formats[0]));
        }
        if let Some(format) = formats.iter().find(|f| f.media() == media) {
            return Ok(Some(*format));
        }
    }
    Ok(None)
}

/// A quality Python's `float()` reads as this does: digits, with a point among or around them.
fn quality(text: &str) -> Option<f64> {
    let (whole, fraction) = text.split_once('.').unwrap_or((text, ""));
    let digits = |part: &str| part.bytes().all(|b| b.is_ascii_digit());
    if whole.is_empty() && fraction.is_empty() || !digits(whole) || !digits(fraction) {
        return None;
    }
    text.parse().ok()
}

/// The value of the one field of `text`, `query`, as Python decodes a query string or a form.
fn only_query(text: &[u8]) -> Option<Cow<'_, str>> {
    let mut fields = text.split(|b| *b == b'&');
    let (Some(field), None) = (fields.next(), fields.next()) else { return None };
    let at = field.iter().position(|b| *b == b'=')?;
    if decoded(&field[..at])? != "query" {
        return None;
    }
    decoded(&field[at + 1..])
}

/// `unquote_plus` of `text`, when every `%` begins an escape and what they spell is UTF-8.
pub fn decoded(text: &[u8]) -> Option<Cow<'_, str>> {
    if !text.iter().any(|b| matches!(b, b'%' | b'+')) {
        return std::str::from_utf8(text).ok().map(Cow::Borrowed);
    }
    let hex = |b: u8| (b as char).to_digit(16).map(|d| d as u8);
    let mut out = Vec::with_capacity(text.len());
    let mut at = 0;
    while at < text.len() {
        match text[at] {
            b'+' => out.push(b' '),
            b'%' => {
                let (high, low) = (hex(*text.get(at + 1)?)?, hex(*text.get(at + 2)?)?);
                out.push(high << 4 | low);
                at += 2;
            }
            b => out.push(b),
        }
        at += 1;
    }
    String::from_utf8(out).ok().map(Cow::Owned)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_answer_s_form_is_chosen_as_python_chooses_it() {
        for (accept, select, ask) in [
            (None, Some(Format::Json), Some(Format::Json)),
            (Some(""), Some(Format::Json), Some(Format::Json)),
            (Some("application/json"), Some(Format::Json), Some(Format::Json)),
            (Some("text/csv"), Some(Format::Csv), None),
            (Some("text/csv;q=0.5, application/sparql-results+xml"), Some(Format::Xml), Some(Format::Xml)),
            (Some("text/tab-separated-values, */*;q=0.1"), Some(Format::Tsv), Some(Format::Json)),
            (Some("text/*"), Some(Format::Json), Some(Format::Json)),
            (Some("text/turtle"), None, None),
            (Some("TEXT/CSV"), Some(Format::Csv), None),
        ] {
            assert_eq!(negotiate(accept, &Format::SELECT), Ok(select), "{accept:?}");
            assert_eq!(negotiate(accept, &Format::ASK), Ok(ask), "{accept:?}");
        }
        for odd in ["text/csv;q=1e0", "text/csv;q=", "text/csv;q=.", "text/csv;q= 1"] {
            assert_eq!(negotiate(Some(odd), &Format::SELECT), Err(()), "{odd}");
        }
    }

    #[test]
    fn an_accept_python_reads_otherwise_is_python_s() {
        for accept in ["text/csv\u{b}", "text/csv;q=1e0", "text/csv;q=-1", "TEXT/CSV\u{e9}", "text/csv;q= 1"] {
            assert_eq!(negotiate(Some(accept), &Format::SELECT), Err(()), "{accept:?}");
        }
        assert_eq!(negotiate(Some("text/csv;level=1"), &Format::SELECT), Ok(Some(Format::Csv)));
    }

    #[test]
    fn a_query_is_read_from_its_one_field() {
        assert_eq!(only_query(b"query=SELECT+*+%7B%3Fs+%3Fp+%3Fo%7D").as_deref(), Some("SELECT * {?s ?p ?o}"));
        assert_eq!(only_query(b"query=a;b").as_deref(), Some("a;b"));
        assert_eq!(only_query(b"query=caf%C3%A9").as_deref(), Some("caf\u{e9}"));
        for odd in [&b"query=a&domains=x"[..], b"query", b"update=x", b"query=%", b"query=%zz", b"query=%ff", b"query=a&", b""] {
            assert_eq!(only_query(odd), None, "{odd:?}");
        }
    }

    #[test]
    fn a_form_python_reads_no_field_of_is_python_s() {
        // Starlette reads a form's fields only where python_multipart.parse_options_header names
        // the type exactly: past a parameter it keeps the type's case, so Python reads no query.
        let form = [("content-type", "Application/X-WWW-Form-Urlencoded; charset=utf-8")];
        assert!(body(None, &form, b"query=ASK+%7B%7D").is_none());
    }

    #[test]
    fn a_post_says_how_its_body_holds_the_query() {
        let query = [("Content-Type", "application/sparql-query; charset=utf-8")];
        assert_eq!(body(None, &query, b"ASK {}").unwrap().query, "ASK {}");
        let form = [("content-type", "application/x-www-form-urlencoded")];
        let read = body(None, &form, b"query=ASK+%7B%7D").unwrap();
        assert_eq!((&*read.query, read.sparql.unwrap().form), ("ASK {}", true));
        assert!(body(None, &form, "query=caf\u{e9}".as_bytes()).is_none());
        assert!(body(None, &[("content-type", "application/sparql-update")], b"x").is_none());
        assert!(body(None, &[], b"ASK {}").is_none());
        let twice = [("accept", "text/csv"), ("accept", "text/csv")];
        assert!(body(Some("query=a"), &twice, b"").is_none());
        assert!(body(Some("query=a"), &[], b"x").is_none());
        let get = body(Some("query=a"), &[], b"").unwrap();
        assert_eq!(get.sparql.unwrap().target, Some("query=a"));
    }
}
