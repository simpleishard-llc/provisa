//! REQ-2135, REQ-2194, REQ-2404: a SPARQL SELECT's or ASK's answer as `GET` and `POST /data/sparql`
//! write it: each row's RDF terms (rdf.rs) as SPARQL results in JSON, XML, CSV or TSV, in the bytes of
//! rdflib's serializers of them, which wrote these answers first.

use std::borrow::Cow;

use crate::fmt;
use crate::given::Cells;
use crate::kept::Unwritten;
use crate::pyval::P;
use crate::rdf::{iri_n3, n3_number, Done, Term, Terms, XSD};

/// The column that says a walk with no upper bound was cut (gql/translator_types.py).
pub const CUT_COLUMN: &str = "__cut";

/// Whether `cell`, of the column that says so, says a walk was cut.
pub fn is_cut(cell: &P) -> bool {
    !matches!(cell, P::None | P::Bool(false) | P::Int(0))
}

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
    terms: Terms,
    /// Each variable the answer projects, and the column of the rows that holds its terms: none of a
    /// variable its pattern never binds.
    variables: Vec<(Box<str>, Option<usize>)>,
    /// The column that says a walk was cut, when the rows have one.
    cut: Option<usize>,
}

/// The column named `name`, the last of them as a row by name holds it.
pub fn column(columns: &[String], name: &str) -> Option<usize> {
    columns.iter().rposition(|column| column == name)
}

/// The column that says a walk was cut.
pub fn cut_column(columns: &[String]) -> Option<usize> {
    columns.iter().position(|column| column.eq_ignore_ascii_case(CUT_COLUMN))
}

impl Results {
    /// None of a boolean in CSV or TSV, which have none. A variable named as the column that says a walk
    /// was cut is never bound: that column is no answer's.
    pub fn new(form: Form, format: Format, terms: Terms, variables: Vec<String>, columns: &[String]) -> Option<Self> {
        if form == Form::Ask && matches!(format, Format::Csv | Format::Tsv) {
            return None;
        }
        let cut = cut_column(columns);
        let held = |name: String| {
            let at = column(columns, &name).filter(|j| Some(*j) != cut);
            (name.into(), at)
        };
        let variables = variables.into_iter().map(held).collect();
        Some(Self { form, format, terms, variables, cut })
    }

    /// The columns whose text is JSON.
    pub fn json_columns(&self) -> impl Iterator<Item = usize> + '_ {
        self.variables.iter().filter_map(|(_, j)| *j)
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

    /// Writes the `count` rows of `cells`; `written` rows came before them. Whether one of them says a
    /// walk was cut.
    pub fn rows(&self, out: &mut Vec<u8>, cells: &impl Cells, count: usize, written: u64) -> Result<bool, Unwritten> {
        let mut was_cut = false;
        if let Some(cut) = self.cut {
            for row in 0..count {
                was_cut |= is_cut(&*cells.cell(cut, row)?);
            }
        }
        if self.form == Form::Ask {
            return Ok(was_cut);
        }
        let mut terms: Vec<Option<Term<'static>>> = Vec::with_capacity(self.variables.len());
        for row in 0..count {
            terms.clear();
            for (_, column) in &self.variables {
                terms.push(match column {
                    Some(j) => self.terms.of(&*cells.cell(*j, row)?)?,
                    None => None,
                });
            }
            self.row(out, &terms, written + row as u64 > 0)?;
        }
        Ok(was_cut)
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
                let cells: Vec<Cow<[u8]>> = terms.iter().map(|term| term.as_ref().map_or(Cow::Borrowed(&b""[..]), Term::csv)).collect();
                csv_row(out, &cells.iter().map(|cell| &**cell).collect::<Vec<_>>());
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
}

impl Term<'_> {
    /// As csvresults.serializeTerm writes it.
    fn csv(&self) -> Cow<'_, [u8]> {
        match self {
            Term::Iri(text) | Term::Literal { text, .. } => Cow::Borrowed(text),
            Term::Blank(label) => Cow::Owned([b"_:", &label[..]].concat()),
        }
    }

    /// As jsonresults.termToJSON writes it, in orjson's spelling.
    fn json(&self, out: &mut Vec<u8>) {
        match self {
            Term::Iri(iri) => {
                out.extend_from_slice(b"{\"type\":\"uri\",\"value\":");
                fmt::write_str(out, iri);
            }
            Term::Blank(label) => {
                out.extend_from_slice(b"{\"type\":\"bnode\",\"value\":");
                fmt::write_str(out, label);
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
            Term::Blank(label) => {
                out.extend_from_slice(b"<bnode>");
                escape(out, label);
                out.extend_from_slice(b"</bnode>");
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

    /// Its N3, a text typed as one plain, its tabs and the ends of its lines escaped: rdflib reads this
    /// format and has no serializer of it.
    fn tsv(&self, out: &mut Vec<u8>) -> Done {
        let mut n3 = Vec::new();
        match self {
            Term::Iri(iri) => iri_n3(&mut n3, iri)?,
            Term::Blank(label) => {
                n3.extend_from_slice(b"_:");
                n3.extend_from_slice(label);
            }
            Term::Literal { text, datatype, lang, .. } => {
                quote_encode(&mut n3, n3_number(text, datatype.as_deref()));
                if let Some(lang) = lang {
                    n3.push(b'@');
                    n3.extend_from_slice(lang);
                } else if let Some(datatype) = datatype.as_deref().filter(|d| *d != format!("{XSD}string").as_bytes()) {
                    n3.extend_from_slice(b"^^");
                    iri_n3(&mut n3, datatype)?;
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

/// The answer to `variables` of `rows` (each a row's cells, by column: the JSON text of a term, or
/// None), as `form` and `format` write it; None when it cannot be written. For tests.
pub fn written(
    form: Form,
    format: Format,
    base: String,
    variables: Vec<String>,
    columns: Vec<String>,
    rows: Vec<Vec<Option<String>>>,
) -> Option<Vec<u8>> {
    let results = Results::new(form, format, Terms::new(base, None), variables, &columns)?;
    let count = rows.len();
    let mut cells: Vec<Vec<P<'static>>> = columns.iter().map(|_| Vec::with_capacity(count)).collect();
    for row in rows {
        if row.len() != columns.len() {
            return None;
        }
        for (column, cell) in cells.iter_mut().zip(row) {
            column.push(cell.map_or(P::None, P::owned_str));
        }
    }
    let mut out = Vec::new();
    results.open(&mut out);
    if results.rows(&mut out, &cells, count, 0).ok()? {
        return None;
    }
    results.close(&mut out, count as u64);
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
            (format!(r#"{{"literal":"007","datatype":"{x}integer"}}"#), "7", Some(format!("{x}integer"))),
            (format!(r#"{{"literal":"plain"}}"#), "plain", None),
        ] {
            let mut expected = format!(r#"{{"type":"literal","value":"{value}""#);
            if let Some(datatype) = datatype {
                expected.push_str(&format!(r#","datatype":"{datatype}""#));
            }
            assert!(one(Format::Json, &term).unwrap().contains(&expected), "{term}");
        }
    }

    #[test]
    fn an_unbound_variable_alone_is_a_quoted_empty_cell() {
        let rows = vec![vec![None]];
        let out = written(Form::Select, Format::Csv, "h".into(), vec!["a".into()], vec!["a".into()], rows).unwrap();
        assert_eq!(out, b"a\r\n\"\"\r\n");
    }
}
