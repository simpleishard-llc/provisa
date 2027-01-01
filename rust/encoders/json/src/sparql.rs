//! REQ-2404: a SPARQL SELECT's or ASK's answer as `GET` and `POST /data/sparql` write it
//! (provisa/sparql_query/results.py): each row's RDF terms read from the JSON the statement built of
//! them (gql/terms.py) and made the terms rdflib makes of them, then written as rdflib's serializers
//! write SPARQL results in JSON, XML, CSV and TSV.
//!
//! What this does not write in Python's words, byte for byte, it does not write: the whole answer is
//! Python's then (`Unwritten::Python`). That is a graph session's node, a key that is neither a whole
//! number nor a text, a literal whose datatype rdflib reads into a value and writes back otherwise
//! (a text typed as a number, a date of a form not listed here), and text that is not UTF-8.

use std::borrow::Cow;

use crate::fmt;
use crate::json::{self, Floats};
use crate::kept::Unwritten;
use crate::pyval::P;
use crate::text;

type Done = Result<(), Unwritten>;

const XSD: &str = "http://www.w3.org/2001/XMLSchema#";
/// The namespaces whose datatypes rdflib may read a literal's text into a value of.
const KNOWN: &str = "http://www.w3.org/";
/// The characters rdflib refuses in an IRI it writes as N3 (`term._invalid_uri_chars`).
const NOT_IN_N3: &[u8] = b"<>\" {}|\\^`";
/// The column that says a walk with no upper bound was cut (gql/translator_types.py).
const CUT_COLUMN: &str = "__cut";

/// What the query is.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Form {
    Select,
    Ask,
}

impl Form {
    pub fn named(name: &str) -> Option<Self> {
        match name {
            "SELECT" => Some(Self::Select),
            "ASK" => Some(Self::Ask),
            _ => None,
        }
    }
}

/// The media type the answer is written in (results.RESULT_FORMATS).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Format {
    Json,
    Xml,
    Csv,
    Tsv,
}

impl Format {
    pub const ALL: [Self; 4] = [Self::Json, Self::Xml, Self::Csv, Self::Tsv];

    /// By rdflib's name of it.
    pub fn named(name: &str) -> Option<Self> {
        match name {
            "json" => Some(Self::Json),
            "xml" => Some(Self::Xml),
            "csv" => Some(Self::Csv),
            "tsv" => Some(Self::Tsv),
            _ => None,
        }
    }

    pub fn media(self) -> &'static str {
        match self {
            Self::Json => "application/sparql-results+json",
            Self::Xml => "application/sparql-results+xml",
            Self::Csv => "text/csv",
            Self::Tsv => "text/tab-separated-values",
        }
    }
}

/// A SELECT's or an ASK's answer: what is written of it whatever its rows.
pub struct Results {
    form: Form,
    format: Format,
    /// What a subject's IRI begins with (gql/iri.py, `iri_base`).
    base: Box<str>,
    /// Each variable the answer projects, and the column of the rows that holds its terms.
    variables: Vec<(Box<str>, usize)>,
    /// The column that says a walk was cut, when the rows have one.
    cut: Option<usize>,
}

impl Results {
    /// None when a variable is in no column of `columns`, or in two.
    pub fn new(form: Form, format: Format, base: String, variables: Vec<String>, columns: &[String]) -> Option<Self> {
        if form == Form::Ask && matches!(format, Format::Csv | Format::Tsv) {
            return None; // a boolean has no CSV or TSV
        }
        let column = |name: &str| {
            let mut at = columns.iter().enumerate().filter(|(_, c)| **c == *name).map(|(j, _)| j);
            match (at.next(), at.next()) {
                (Some(j), None) => Some(j),
                _ => None,
            }
        };
        let variables = variables.into_iter().map(|v| column(&v).map(|j| (v.into(), j))).collect::<Option<Vec<_>>>()?;
        let cut = columns.iter().position(|c| c.eq_ignore_ascii_case(CUT_COLUMN));
        if cut.is_some_and(|j| variables.iter().any(|(_, at)| *at == j)) {
            return None;
        }
        Some(Self { form, format, base: base.into(), variables, cut })
    }

    /// The columns whose text is JSON.
    pub fn json_columns(&self) -> impl Iterator<Item = usize> + '_ {
        self.variables.iter().map(|(_, j)| *j)
    }

    /// The column that says a walk was cut.
    pub fn cut_column(&self) -> Option<usize> {
        self.cut
    }

    /// All of the document before its rows.
    pub fn open(&self, out: &mut Vec<u8>) {
        match (self.form, self.format) {
            (Form::Ask, Format::Json) => out.extend_from_slice(b"{\"head\":{},\"boolean\":"),
            (Form::Ask, _) => {
                xml_open(out);
                out.extend_from_slice(b"<head></head><boolean>");
            }
            (Form::Select, Format::Json) => out.extend_from_slice(b"{\"results\":{\"bindings\":["),
            (Form::Select, Format::Xml) => {
                xml_open(out);
                out.extend_from_slice(b"<head>");
                for (name, _) in &self.variables {
                    out.extend_from_slice(b"<variable name=");
                    quote_attribute(out, name.as_bytes());
                    out.extend_from_slice(b"></variable>");
                }
                out.extend_from_slice(b"</head><results>");
            }
            (Form::Select, Format::Csv) => {
                let names: Vec<&[u8]> = self.variables.iter().map(|(name, _)| name.as_bytes()).collect();
                csv_row(out, &names);
            }
            (Form::Select, Format::Tsv) => {
                for (at, (name, _)) in self.variables.iter().enumerate() {
                    if at > 0 {
                        out.push(b'\t');
                    }
                    out.push(b'?');
                    out.extend_from_slice(name.as_bytes());
                }
                out.push(b'\n');
            }
        }
    }

    /// Writes the `count` rows of `cells`, each column's; `written` rows came before them.
    pub fn rows(&self, out: &mut Vec<u8>, cells: &[Vec<P>], count: usize, written: u64) -> Done {
        if let Some(cut) = self.cut {
            // Python warns of a walk that was cut.
            if cells[cut][..count].iter().any(|cell| !matches!(cell, P::None | P::Bool(false))) {
                return Err(Unwritten::Python);
            }
        }
        if self.form == Form::Ask {
            return Ok(());
        }
        let mut terms: Vec<Option<Term<'static>>> = Vec::with_capacity(self.variables.len());
        for row in 0..count {
            terms.clear();
            for (_, j) in &self.variables {
                terms.push(self.term(&cells[*j][row])?);
            }
            self.row(out, &terms, written + row as u64 > 0)?;
        }
        Ok(())
    }

    /// All of the document after its rows, of `written` rows.
    pub fn close(&self, out: &mut Vec<u8>, written: u64) {
        let answer: &[u8] = if written > 0 { b"true" } else { b"false" };
        match (self.form, self.format) {
            (Form::Ask, Format::Json) => {
                out.extend_from_slice(answer);
                out.push(b'}');
            }
            (Form::Ask, _) => {
                out.extend_from_slice(answer);
                out.extend_from_slice(b"</boolean></sparql>");
            }
            (Form::Select, Format::Json) => {
                out.extend_from_slice(b"]},\"head\":{\"vars\":[");
                for (at, (name, _)) in self.variables.iter().enumerate() {
                    if at > 0 {
                        out.push(b',');
                    }
                    fmt::write_str(out, name.as_bytes());
                }
                out.extend_from_slice(b"]}}");
            }
            (Form::Select, Format::Xml) => out.extend_from_slice(b"</results></sparql>"),
            (Form::Select, Format::Csv | Format::Tsv) => {}
        }
    }

    fn row(&self, out: &mut Vec<u8>, terms: &[Option<Term>], more: bool) -> Done {
        match self.format {
            Format::Json => {
                if more {
                    out.push(b',');
                }
                out.push(b'{');
                let mut first = true;
                for ((name, _), term) in self.variables.iter().zip(terms) {
                    let Some(term) = term else { continue };
                    if !first {
                        out.push(b',');
                    }
                    first = false;
                    fmt::write_str(out, name.as_bytes());
                    out.push(b':');
                    term.json(out);
                }
                out.push(b'}');
            }
            Format::Xml => {
                out.extend_from_slice(b"<result>");
                for ((name, _), term) in self.variables.iter().zip(terms) {
                    let Some(term) = term else { continue };
                    out.extend_from_slice(b"<binding name=");
                    quote_attribute(out, name.as_bytes());
                    out.push(b'>');
                    term.xml(out);
                    out.extend_from_slice(b"</binding>");
                }
                out.extend_from_slice(b"</result>");
            }
            Format::Csv => {
                let cells: Vec<&[u8]> = terms.iter().map(|term| term.as_ref().map_or(&b""[..], Term::text)).collect();
                csv_row(out, &cells);
            }
            Format::Tsv => {
                for (at, term) in terms.iter().enumerate() {
                    if at > 0 {
                        out.push(b'\t');
                    }
                    if let Some(term) = term {
                        term.tsv(out)?;
                    }
                }
                out.push(b'\n');
            }
        }
        Ok(())
    }

    /// The RDF term of one cell (results.rdf_term); None for an unbound variable.
    fn term(&self, cell: &P) -> Result<Option<Term<'static>>, Unwritten> {
        let read;
        let value = match cell {
            P::None => return Ok(None),
            P::Str(text) => {
                read = json::parse(text, Floats::JsonNumber).map_err(|_| Unwritten::Python)?;
                &read
            }
            P::Dict(_) => cell,
            _ => return Err(Unwritten::Python),
        };
        let P::Dict(entries) = value else { return Err(Unwritten::Python) };
        let get = |name: &str| entries.iter().find(|(key, _)| **key == *name.as_bytes()).map(|(_, value)| value);
        let term = if get("session").is_some() {
            // A graph session's node, named by the session's own terms.
            return Err(Unwritten::Python);
        } else if let Some(node) = get("node") {
            let P::Dict(node) = node else { return Err(Unwritten::Python) };
            let get = |name: &str| node.iter().find(|(key, _)| **key == *name.as_bytes()).map(|(_, value)| value);
            let (Some(domain), Some(table), Some(P::List(keys))) = (get("domain"), get("table"), get("key")) else {
                return Err(Unwritten::Python);
            };
            if keys.is_empty() {
                return Err(Unwritten::Python); // Python refuses a subject with no key
            }
            let mut iri = Vec::with_capacity(self.base.len() + 32);
            iri.extend_from_slice(self.base.as_bytes());
            iri.extend_from_slice(b"/id/");
            segment(&mut iri, domain)?;
            iri.push(b'/');
            segment(&mut iri, table)?;
            iri.push(b'/');
            for (at, key) in keys.iter().enumerate() {
                if at > 0 {
                    iri.push(b';');
                }
                segment(&mut iri, key)?;
            }
            Term::Iri(Cow::Owned(iri))
        } else if let Some(iri) = get("iri") {
            Term::Iri(Cow::Owned(utf8(iri)?.to_vec()))
        } else if let Some(name) = get("term") {
            let mut iri = Vec::with_capacity(self.base.len() + 32);
            iri.extend_from_slice(self.base.as_bytes());
            iri.extend_from_slice(b"/vocab/term/");
            let P::Str(_) = name else { return Err(Unwritten::Python) };
            segment(&mut iri, name)?;
            Term::Iri(Cow::Owned(iri))
        } else {
            literal(get("literal").ok_or(Unwritten::Python)?, get("datatype"), get("lang"))?
        };
        Ok(Some(term.into_owned()))
    }
}

/// An RDF term of the answer, as rdflib holds it.
enum Term<'a> {
    Iri(Cow<'a, [u8]>),
    /// `void`: its value is one Python holds false (a zero, `False`), whose text XML leaves out
    /// (`XMLGenerator.characters` writes nothing of a false value).
    Literal { text: Cow<'a, [u8]>, datatype: Option<Cow<'a, [u8]>>, lang: Option<Cow<'a, [u8]>>, void: bool },
}

impl Term<'_> {
    fn into_owned(self) -> Term<'static> {
        let owned = |text: Cow<[u8]>| Cow::Owned(text.into_owned());
        match self {
            Term::Iri(iri) => Term::Iri(owned(iri)),
            Term::Literal { text, datatype, lang, void } => {
                Term::Literal { text: owned(text), datatype: datatype.map(owned), lang: lang.map(owned), void }
            }
        }
    }

    /// `str()` of it.
    fn text(&self) -> &[u8] {
        match self {
            Term::Iri(iri) => iri,
            Term::Literal { text, .. } => text,
        }
    }

    /// As jsonresults.termToJSON writes it, in orjson's spelling.
    fn json(&self, out: &mut Vec<u8>) {
        match self {
            Term::Iri(iri) => {
                out.extend_from_slice(b"{\"type\":\"uri\",\"value\":");
                fmt::write_str(out, iri);
            }
            Term::Literal { text, datatype, lang, .. } => {
                out.extend_from_slice(b"{\"type\":\"literal\",\"value\":");
                fmt::write_str(out, text);
                if let Some(datatype) = datatype {
                    out.extend_from_slice(b",\"datatype\":");
                    fmt::write_str(out, datatype);
                }
                if let Some(lang) = lang {
                    out.extend_from_slice(b",\"xml:lang\":");
                    fmt::write_str(out, lang);
                }
            }
        }
        out.push(b'}');
    }

    /// As xmlresults.SPARQLXMLWriter writes it, through saxutils.
    fn xml(&self, out: &mut Vec<u8>) {
        match self {
            Term::Iri(iri) => {
                out.extend_from_slice(b"<uri>");
                escape(out, iri);
                out.extend_from_slice(b"</uri>");
            }
            Term::Literal { text, datatype, lang, void } => {
                out.extend_from_slice(b"<literal");
                if let Some(lang) = lang {
                    out.extend_from_slice(b" xml:lang=");
                    quote_attribute(out, lang);
                } else if let Some(datatype) = datatype {
                    out.extend_from_slice(b" datatype=");
                    quote_attribute(out, datatype);
                }
                out.push(b'>');
                if !void {
                    escape(out, text);
                }
                out.extend_from_slice(b"</literal>");
            }
        }
    }

    /// As results._tsv_cell writes it: its N3, a text typed as one plain.
    fn tsv(&self, out: &mut Vec<u8>) -> Done {
        let mut n3 = Vec::new();
        match self {
            Term::Iri(iri) => {
                if iri.iter().any(|b| NOT_IN_N3.contains(b)) {
                    return Err(Unwritten::Python); // rdflib refuses to write it
                }
                n3.push(b'<');
                n3.extend_from_slice(iri);
                n3.push(b'>');
            }
            Term::Literal { text, datatype, lang, .. } => {
                quote_encode(&mut n3, text);
                let datatype = datatype.as_deref().filter(|d| *d != format!("{XSD}string").as_bytes());
                if let Some(lang) = lang {
                    n3.push(b'@');
                    n3.extend_from_slice(lang);
                } else if let Some(datatype) = datatype {
                    n3.extend_from_slice(b"^^<");
                    n3.extend_from_slice(datatype);
                    n3.push(b'>');
                }
            }
        }
        for b in n3 {
            match b {
                b'\t' => out.extend_from_slice(b"\\t"),
                b'\n' => out.extend_from_slice(b"\\n"),
                b'\r' => out.extend_from_slice(b"\\r"),
                b => out.push(b),
            }
        }
        Ok(())
    }
}

/// `Literal(value, lang=lang, datatype=datatype if datatype and not lang else None)` as rdflib holds
/// it: its text, and its datatype, given or inferred.
fn literal<'a>(value: &'a P, datatype: Option<&'a P>, lang: Option<&'a P>) -> Result<Term<'a>, Unwritten> {
    let lang = match lang {
        None | Some(P::None) => None,
        Some(P::Str(tag)) if is_language(tag) => Some(Cow::Borrowed(&tag[..])),
        Some(_) => return Err(Unwritten::Python),
    };
    let datatype = match datatype {
        None | Some(P::None) => None,
        Some(P::Str(iri)) if !iri.is_empty() => Some(std::str::from_utf8(iri).map_err(|_| Unwritten::Python)?),
        Some(_) => return Err(Unwritten::Python),
    };
    if lang.is_some() {
        return Ok(Term::Literal { text: Cow::Borrowed(utf8(value)?), datatype: None, lang, void: false });
    }
    let void = match value {
        P::Int(i) => *i == 0,
        P::JNum(number) => number.parse::<f64>().is_ok_and(|f| f == 0.0),
        P::Bool(b) => !b,
        _ => false,
    };
    let typed = |text: Vec<u8>, datatype: &str| Term::Literal {
        text: Cow::Owned(text),
        datatype: Some(Cow::Owned(datatype.as_bytes().to_vec())),
        lang: None,
        void,
    };
    let local = datatype.and_then(|d| d.strip_prefix(XSD));
    let term = match value {
        P::Str(text) => {
            utf8(value)?;
            match (datatype, local) {
                (None, _) => Term::Literal { text: Cow::Borrowed(&text[..]), datatype: None, lang: None, void: false },
                (Some(d), Some("string")) => typed(text.to_vec(), d),
                (Some(d), Some("date")) => typed(date(text).ok_or(Unwritten::Python)?, d),
                (Some(d), Some("dateTime")) => typed(date_time(text).ok_or(Unwritten::Python)?, d),
                (Some(d), Some("time")) => typed(time(text).ok_or(Unwritten::Python)?, d),
                // rdflib reads no value of a datatype it does not know: the text stands as it is.
                (Some(d), _) if !d.starts_with(KNOWN) => typed(text.to_vec(), d),
                _ => return Err(Unwritten::Python),
            }
        }
        P::Int(_) | P::BigInt(_) => {
            let mut text = Vec::new();
            match value {
                P::Int(i) => fmt::write_int(&mut text, *i),
                P::BigInt(digits) => text.extend_from_slice(digits.as_bytes()),
                _ => unreachable!("an int"),
            }
            match (datatype, local) {
                (None, _) => typed(text, &format!("{XSD}integer")),
                (Some(d), Some("integer" | "decimal" | "double" | "string")) => typed(text, d),
                _ => return Err(Unwritten::Python),
            }
        }
        P::JNum(number) => {
            let f: f64 = number.parse().map_err(|_| Unwritten::Python)?;
            if !f.is_finite() {
                return Err(Unwritten::Python);
            }
            let mut text = Vec::new();
            text::float_repr(&mut text, f);
            match (datatype, local) {
                (None, _) => typed(text, &format!("{XSD}double")),
                (Some(d), Some("decimal" | "double" | "string")) => typed(text, d),
                _ => return Err(Unwritten::Python),
            }
        }
        P::Bool(b) => {
            let text = if *b { b"true".to_vec() } else { b"false".to_vec() };
            match (datatype, local) {
                (None, _) => typed(text, &format!("{XSD}boolean")),
                (Some(d), Some("boolean" | "string")) => typed(text, d),
                _ => return Err(Unwritten::Python),
            }
        }
        _ => return Err(Unwritten::Python),
    };
    Ok(term)
}

/// The text of a value that is one, when it is UTF-8 (a lone surrogate's escape is not).
fn utf8<'p>(value: &'p P) -> Result<&'p [u8], Unwritten> {
    let P::Str(text) = value else { return Err(Unwritten::Python) };
    std::str::from_utf8(text).map_err(|_| Unwritten::Python)?;
    Ok(text)
}

/// A language tag as rdflib takes it and keeps it, in the case it was given.
fn is_language(tag: &[u8]) -> bool {
    let mut parts = tag.split(|b| *b == b'-');
    let first = parts.next().unwrap_or_default();
    (1..=8).contains(&first.len())
        && first.iter().all(u8::is_ascii_alphabetic)
        && parts.all(|part| (1..=8).contains(&part.len()) && part.iter().all(u8::is_ascii_alphanumeric))
}

/// `urllib.parse.quote(str(value), safe="")` of a key, a domain or a table (gql/iri.py, `_segment`).
fn segment(out: &mut Vec<u8>, value: &P) -> Done {
    const HEX: &[u8; 16] = b"0123456789ABCDEF";
    let text: Cow<[u8]> = match value {
        P::Str(_) => Cow::Borrowed(utf8(value)?),
        P::Int(i) => {
            let mut digits = Vec::new();
            fmt::write_int(&mut digits, *i);
            Cow::Owned(digits)
        }
        P::BigInt(digits) => Cow::Borrowed(digits.as_bytes()),
        _ => return Err(Unwritten::Python),
    };
    for &b in text.iter() {
        if b.is_ascii_alphanumeric() || b"_.-~".contains(&b) {
            out.push(b);
        } else {
            out.extend_from_slice(&[b'%', HEX[(b >> 4) as usize], HEX[(b & 15) as usize]]);
        }
    }
    Ok(())
}

/// `<?xml ...?>` and the open `sparql` element, as XMLGenerator writes them.
fn xml_open(out: &mut Vec<u8>) {
    out.extend_from_slice(
        b"<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<sparql xmlns=\"http://www.w3.org/2005/sparql-results#\" \
          xmlns:xml=\"http://www.w3.org/XML/1998/namespace\">",
    );
}

/// `saxutils.escape`.
fn escape(out: &mut Vec<u8>, text: &[u8]) {
    for &b in text {
        match b {
            b'&' => out.extend_from_slice(b"&amp;"),
            b'<' => out.extend_from_slice(b"&lt;"),
            b'>' => out.extend_from_slice(b"&gt;"),
            b => out.push(b),
        }
    }
}

/// `saxutils.quoteattr`.
fn quote_attribute(out: &mut Vec<u8>, text: &[u8]) {
    let mut held = Vec::with_capacity(text.len());
    for &b in text {
        match b {
            b'&' => held.extend_from_slice(b"&amp;"),
            b'<' => held.extend_from_slice(b"&lt;"),
            b'>' => held.extend_from_slice(b"&gt;"),
            b'\n' => held.extend_from_slice(b"&#10;"),
            b'\r' => held.extend_from_slice(b"&#13;"),
            b'\t' => held.extend_from_slice(b"&#9;"),
            b => held.push(b),
        }
    }
    let quote = if held.contains(&b'"') {
        if held.contains(&b'\'') {
            let mut quoted = Vec::with_capacity(held.len());
            for b in held {
                if b == b'"' {
                    quoted.extend_from_slice(b"&quot;");
                } else {
                    quoted.push(b);
                }
            }
            held = quoted;
            b'"'
        } else {
            b'\''
        }
    } else {
        b'"'
    };
    out.push(quote);
    out.extend_from_slice(&held);
    out.push(quote);
}

/// One row as `csv.writer` writes it, with the excel dialect.
fn csv_row(out: &mut Vec<u8>, cells: &[&[u8]]) {
    if let [only] = cells {
        if only.is_empty() {
            out.extend_from_slice(b"\"\"\r\n");
            return;
        }
    }
    for (at, cell) in cells.iter().enumerate() {
        if at > 0 {
            out.push(b',');
        }
        if cell.iter().any(|b| matches!(b, b',' | b'"' | b'\r' | b'\n')) {
            out.push(b'"');
            for &b in cell.iter() {
                if b == b'"' {
                    out.push(b'"');
                }
                out.push(b);
            }
            out.push(b'"');
        } else {
            out.extend_from_slice(cell);
        }
    }
    out.extend_from_slice(b"\r\n");
}

/// `Literal._quote_encode`.
fn quote_encode(out: &mut Vec<u8>, text: &[u8]) {
    if text.contains(&b'\n') {
        let mut encoded = Vec::with_capacity(text.len() + 8);
        for &b in text {
            if b == b'\\' {
                encoded.extend_from_slice(b"\\\\");
            } else {
                encoded.push(b);
            }
        }
        if text.windows(3).any(|w| w == b"\"\"\"") {
            encoded = replace(&encoded, b"\"\"\"", b"\\\"\\\"\\\"");
        }
        let n = encoded.len();
        if n >= 2 && encoded[n - 1] == b'"' && encoded[n - 2] != b'\\' {
            encoded.truncate(n - 1);
            encoded.extend_from_slice(b"\\\"");
        }
        out.extend_from_slice(b"\"\"\"");
        for b in encoded {
            if b == b'\r' {
                out.extend_from_slice(b"\\r");
            } else {
                out.push(b);
            }
        }
        out.extend_from_slice(b"\"\"\"");
    } else {
        out.push(b'"');
        for &b in text {
            match b {
                b'\\' => out.extend_from_slice(b"\\\\"),
                b'"' => out.extend_from_slice(b"\\\""),
                b'\r' => out.extend_from_slice(b"\\r"),
                b => out.push(b),
            }
        }
        out.push(b'"');
    }
}

fn replace(text: &[u8], from: &[u8], to: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    let mut at = 0;
    while at < text.len() {
        if text[at..].starts_with(from) {
            out.extend_from_slice(to);
            at += from.len();
        } else {
            out.push(text[at]);
            at += 1;
        }
    }
    out
}

// -- the dates rdflib reads and writes back ---------------------------------------------------------

fn digits(text: &[u8]) -> Option<u32> {
    if text.is_empty() || !text.iter().all(u8::is_ascii_digit) {
        return None;
    }
    std::str::from_utf8(text).ok()?.parse().ok()
}

/// `YYYY-MM-DD` of a year 1 to 9999, a month and a day that is in it: as it was given.
fn date(text: &[u8]) -> Option<Vec<u8>> {
    let valid = text.len() == 10 && text[4] == b'-' && text[7] == b'-' && {
        let (year, month, day) = (digits(&text[..4])?, digits(&text[5..7])?, digits(&text[8..])?);
        let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
        let days = [31, if leap { 29 } else { 28 }, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
        (1..=9999).contains(&year) && (1..=12).contains(&month) && day >= 1 && day <= days[month as usize - 1]
    };
    valid.then(|| text.to_vec())
}

/// `HH:MM:SS` with a fraction of at most six digits, as `time.isoformat` writes it back: the
/// fraction as six digits, none when it is zero.
fn clock(text: &[u8]) -> Option<Vec<u8>> {
    if text.len() < 8 || text[2] != b':' || text[5] != b':' {
        return None;
    }
    let (hour, minute, second) = (digits(&text[..2])?, digits(&text[3..5])?, digits(&text[6..8])?);
    if hour > 23 || minute > 59 || second > 59 {
        return None;
    }
    let mut out = text[..8].to_vec();
    match &text[8..] {
        [] => {}
        [b'.', fraction @ ..] if (1..=6).contains(&fraction.len()) => {
            let micros = digits(fraction)? * 10u32.pow(6 - fraction.len() as u32);
            if micros > 0 {
                out.extend_from_slice(format!(".{micros:06}").as_bytes());
            }
        }
        _ => return None,
    }
    Some(out)
}

fn time(text: &[u8]) -> Option<Vec<u8>> {
    clock(text)
}

/// A date, `T`, a time, and an offset of whole minutes or none.
fn date_time(text: &[u8]) -> Option<Vec<u8>> {
    if text.len() < 19 || text[10] != b'T' {
        return None;
    }
    let mut out = date(&text[..10])?;
    out.push(b'T');
    let rest = &text[11..];
    let zone = rest.iter().position(|b| matches!(b, b'+' | b'-')).unwrap_or(rest.len());
    out.extend_from_slice(&clock(&rest[..zone])?);
    let offset = &rest[zone..];
    if !offset.is_empty() {
        let valid = offset.len() == 6 && offset[3] == b':' && {
            let (hours, minutes) = (digits(&offset[1..3])?, digits(&offset[4..])?);
            hours <= 23 && minutes <= 59 && !(hours == 0 && minutes == 0 && offset[0] == b'-')
        };
        if !valid {
            return None;
        }
        out.extend_from_slice(offset);
    }
    Some(out)
}

/// The answer to `variables` of `rows` (each a row's cells, by column: the JSON text of a term, or
/// None), as `form` and `format` write it; None when Python writes it. For tests.
pub fn written(
    form: Form,
    format: Format,
    base: String,
    variables: Vec<String>,
    columns: Vec<String>,
    rows: Vec<Vec<Option<String>>>,
) -> Option<Vec<u8>> {
    let results = Results::new(form, format, base, variables, &columns)?;
    let mut cells: Vec<Vec<P>> = columns.iter().map(|_| Vec::with_capacity(rows.len())).collect();
    for row in &rows {
        if row.len() != columns.len() {
            return None;
        }
        for (column, cell) in cells.iter_mut().zip(row) {
            column.push(match cell {
                None => P::None,
                Some(text) => P::Str(Cow::Borrowed(text.as_bytes())),
            });
        }
    }
    let mut out = Vec::new();
    results.open(&mut out);
    results.rows(&mut out, &cells, rows.len(), 0).ok()?;
    results.close(&mut out, rows.len() as u64);
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn one(format: Format, term: &str) -> Option<String> {
        let rows = vec![vec![Some(term.to_string())]];
        written(Form::Select, format, "http://h".into(), vec!["a".into()], vec!["a".into()], rows)
            .map(|out| String::from_utf8(out).unwrap())
    }

    #[test]
    fn a_subject_is_named_by_its_table_and_key() {
        let node = r#"{"node":{"domain":"d","table":"t a","key":[1,"x/y"]}}"#;
        assert_eq!(
            one(Format::Json, node).unwrap(),
            r#"{"results":{"bindings":[{"a":{"type":"uri","value":"http://h/id/d/t%20a/1;x%2Fy"}}]},"head":{"vars":["a"]}}"#
        );
    }

    #[test]
    fn a_literal_is_written_as_rdflib_holds_it() {
        let x = XSD;
        for (term, value, datatype) in [
            (format!(r#"{{"literal":5}}"#), "5", Some(format!("{x}integer"))),
            (format!(r#"{{"literal":1.50,"datatype":"{x}decimal"}}"#), "1.5", Some(format!("{x}decimal"))),
            (format!(r#"{{"literal":1e-7,"datatype":"{x}double"}}"#), "1e-07", Some(format!("{x}double"))),
            (format!(r#"{{"literal":"03:04:05.25","datatype":"{x}time"}}"#), "03:04:05.250000", Some(format!("{x}time"))),
            (format!(r#"{{"literal":"plain"}}"#), "plain", None),
        ] {
            let mut expected = format!(r#"{{"type":"literal","value":"{value}""#);
            if let Some(datatype) = datatype {
                expected.push_str(&format!(r#","datatype":"{datatype}""#));
            }
            assert!(one(Format::Json, &term).unwrap().contains(&expected), "{term}");
        }
        assert_eq!(one(Format::Json, &format!(r#"{{"literal":"007","datatype":"{x}integer"}}"#)), None);
    }

    #[test]
    fn an_unbound_variable_alone_is_a_quoted_empty_cell() {
        let rows = vec![vec![None]];
        let out = written(Form::Select, Format::Csv, "h".into(), vec!["a".into()], vec!["a".into()], rows).unwrap();
        assert_eq!(out, b"a\r\n\"\"\r\n");
    }
}
