//! REQ-2135, REQ-2165, REQ-2194: the triples of a CONSTRUCT, a DESCRIBE or an export as Turtle,
//! N-Triples or JSON-LD, written as its rows come.
//!
//! rdflib wrote these from a graph it held whole. The graph is the same; where a format has several
//! texts of one, this writes the one that needs no more than the rows at hand: Turtle states every
//! prefix it was given and a subject again when its triples do not follow one another, and writes blank
//! nodes by label; JSON-LD is the expanded array of node objects, a subject again in the same way.
//!
//! A graph holds a triple once. The last `HELD` are held, so an answer of no more writes each once; one
//! that repeats after that many others is written again, which states the same graph.

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};

use crate::fmt;
use crate::given::Cells;
use crate::kept::Unwritten;
use crate::pyval::P;
use crate::rdf::{iri_n3, local, n3_number, Done, Term, Terms, RDF_TYPE};
use crate::sparql::{column, cut_column, is_cut};

/// The triples held to write each once, and the bytes of them.
const HELD: usize = 65_536;
const HELD_BYTES: usize = 16 * 1024 * 1024;

/// The media type the triples are written in (results.GRAPH_FORMATS).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Format {
    Turtle,
    NTriples,
    JsonLd,
}

impl Format {
    /// By rdflib's name of it.
    pub fn named(name: &str) -> Option<Self> {
        match name {
            "turtle" => Some(Self::Turtle),
            "nt" => Some(Self::NTriples),
            "json-ld" => Some(Self::JsonLd),
            _ => None,
        }
    }
}

/// A subject or a predicate written, in the N3 of it.
type N3 = Vec<u8>;

/// The triples written so far, and what the next follows.
pub struct Triples {
    format: Format,
    /// Each namespace a prefix is of, and the prefix.
    prefixes: HashMap<Vec<u8>, String>,
    seen: HashSet<Box<[u8]>>,
    seen_bytes: usize,
    /// The subject of the last triple.
    subject: Option<N3>,
    /// The predicates of the open statement (Turtle: the last) or node object (JSON-LD: all of them).
    predicates: Vec<N3>,
    /// The triples given that are ones, a repeated one counted again.
    pub count: u64,
}

impl Triples {
    pub fn new(format: Format, prefixes: &[(String, String)]) -> Self {
        let named = |name: &str| {
            name.is_empty() || (name.starts_with(|c: char| c.is_ascii_alphabetic()) && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-'))
        };
        // A prefix whose name Turtle has none of is not stated: its IRIs are written whole.
        let prefixes = prefixes.iter().filter(|(name, _)| named(name));
        Self {
            format,
            prefixes: prefixes.map(|(name, iri)| (iri.clone().into_bytes(), name.clone())).collect(),
            seen: HashSet::new(),
            seen_bytes: 0,
            subject: None,
            predicates: Vec::new(),
            count: 0,
        }
    }

    /// All of the document before its triples.
    pub fn open(&self, out: &mut Vec<u8>) -> Done {
        match self.format {
            Format::NTriples => {}
            Format::JsonLd => out.push(b'['),
            Format::Turtle => {
                let mut stated: Vec<_> = self.prefixes.iter().map(|(iri, name)| (name, iri)).collect();
                stated.sort();
                for (name, iri) in stated {
                    out.extend_from_slice(b"@prefix ");
                    out.extend_from_slice(name.as_bytes());
                    out.extend_from_slice(b": ");
                    iri_n3(out, iri)?;
                    out.extend_from_slice(b" .\n");
                }
            }
        }
        Ok(())
    }

    /// Writes one triple, unless it is held as written. What is of no RDF triple -- a literal as its
    /// subject, a predicate that is no IRI -- is none (SPARQL 1.1, 16.2).
    pub fn push(&mut self, out: &mut Vec<u8>, s: &Term, p: &Term, o: &Term) -> Done {
        if matches!(s, Term::Literal { .. }) || !matches!(p, Term::Iri(_)) {
            return Ok(());
        }
        let (mut subject, mut predicate, mut line) = (Vec::new(), Vec::new(), Vec::new());
        plain(&mut subject, s)?;
        plain(&mut predicate, p)?;
        line.extend_from_slice(&subject);
        line.push(b' ');
        line.extend_from_slice(&predicate);
        line.push(b' ');
        plain(&mut line, o)?;
        line.extend_from_slice(b" .\n");
        self.count += 1;
        if self.seen.contains(&line[..]) {
            return Ok(());
        }
        if self.seen.len() >= HELD || self.seen_bytes + line.len() > HELD_BYTES {
            self.seen.clear();
            self.seen_bytes = 0;
        }
        self.seen_bytes += line.len();
        match self.format {
            Format::NTriples => out.extend_from_slice(&line),
            Format::Turtle => self.turtle(out, subject, predicate, [s, p, o])?,
            Format::JsonLd => self.json_ld(out, subject, predicate, [s, p, o]),
        }
        self.seen.insert(line.into_boxed_slice());
        Ok(())
    }

    /// All of the document after its triples.
    pub fn close(&self, out: &mut Vec<u8>) {
        match (self.format, self.subject.is_some()) {
            (Format::Turtle, true) => out.extend_from_slice(b" .\n"),
            (Format::JsonLd, true) => out.extend_from_slice(b"]}]"),
            (Format::JsonLd, false) => out.push(b']'),
            _ => {}
        }
    }

    fn turtle(&mut self, out: &mut Vec<u8>, subject: N3, predicate: N3, [s, p, o]: [&Term; 3]) -> Done {
        if self.subject.as_ref() != Some(&subject) {
            out.extend_from_slice(if self.subject.is_some() { b" .\n\n" } else { b"\n" });
            self.short(out, s)?;
            out.push(b' ');
        } else if self.predicates.last() == Some(&predicate) {
            out.extend_from_slice(b",\n        ");
            return self.short(out, o);
        } else {
            out.extend_from_slice(b" ;\n    ");
        }
        if matches!(p, Term::Iri(iri) if **iri == *RDF_TYPE) {
            out.push(b'a');
        } else {
            self.short(out, p)?;
        }
        out.push(b' ');
        self.subject = Some(subject);
        self.predicates = vec![predicate];
        self.short(out, o)
    }

    /// A term as Turtle shortens it: an IRI by its prefix, a number or a boolean as it is.
    fn short(&self, out: &mut Vec<u8>, term: &Term) -> Done {
        match term {
            Term::Iri(iri) if self.prefixed(out, iri) => Ok(()),
            Term::Literal { text, datatype: Some(datatype), lang: None, .. } if is_bare(text, datatype) => {
                out.extend_from_slice(text);
                Ok(())
            }
            Term::Literal { text, datatype: Some(datatype), lang: None, .. } => {
                quoted(out, n3_number(text, Some(datatype)));
                out.extend_from_slice(b"^^");
                if self.prefixed(out, datatype) { Ok(()) } else { iri_n3(out, datatype) }
            }
            term => plain(out, term),
        }
    }

    /// Writes `iri` as a prefixed name; whether it is one, its local part of letters, digits, `_` and
    /// `-` alone.
    fn prefixed(&self, out: &mut Vec<u8>, iri: &[u8]) -> bool {
        let Some(at) = iri.iter().rposition(|b| matches!(b, b'#' | b'/')) else { return false };
        let (namespace, name) = iri.split_at(at + 1);
        let fits = name.first().is_some_and(|b| b.is_ascii_alphabetic() || *b == b'_')
            && name.iter().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'));
        let Some(prefix) = self.prefixes.get(namespace).filter(|_| fits) else { return false };
        out.extend_from_slice(prefix.as_bytes());
        out.push(b':');
        out.extend_from_slice(name);
        true
    }

    fn json_ld(&mut self, out: &mut Vec<u8>, subject: N3, predicate: N3, [s, p, o]: [&Term; 3]) {
        // A class is one only by its name; a literal is a value of the property.
        let typed = matches!(p, Term::Iri(iri) if **iri == *RDF_TYPE) && !matches!(o, Term::Literal { .. });
        let key = if typed { b"@type".to_vec() } else { predicate };
        let same = self.subject.as_ref() == Some(&subject);
        if same && self.predicates.last() == Some(&key) {
            out.push(b',');
        } else {
            if same && !self.predicates.contains(&key) {
                out.extend_from_slice(b"],");
            } else {
                // A node object has a property once: a subject given one again is another object.
                if self.subject.is_some() {
                    out.extend_from_slice(b"]},\n");
                }
                out.extend_from_slice(b"{\"@id\":");
                fmt::write_str(out, &name(s));
                out.push(b',');
                self.predicates.clear();
                self.subject = Some(subject);
            }
            fmt::write_str(out, if typed { Cow::Borrowed(&b"@type"[..]) } else { name(p) }.as_ref());
            out.extend_from_slice(b":[");
            self.predicates.push(key);
        }
        match o {
            o if typed => fmt::write_str(out, &name(o)),
            Term::Literal { text, datatype, lang, .. } => {
                out.extend_from_slice(b"{\"@value\":");
                fmt::write_str(out, n3_number(text, datatype.as_deref()));
                if let Some(lang) = lang {
                    out.extend_from_slice(b",\"@language\":");
                    fmt::write_str(out, lang);
                } else if let Some(datatype) = datatype {
                    out.extend_from_slice(b",\"@type\":");
                    fmt::write_str(out, datatype);
                }
                out.push(b'}');
            }
            o => {
                out.extend_from_slice(b"{\"@id\":");
                fmt::write_str(out, &name(o));
                out.push(b'}');
            }
        }
    }
}

/// An IRI, or a blank node's `_:` and label.
fn name<'t>(term: &'t Term) -> Cow<'t, [u8]> {
    match term {
        Term::Iri(iri) => Cow::Borrowed(iri),
        Term::Blank(label) => Cow::Owned([b"_:", &label[..]].concat()),
        Term::Literal { .. } => unreachable!("a literal is no node"),
    }
}

/// A term as N-Triples writes it.
fn plain(out: &mut Vec<u8>, term: &Term) -> Done {
    match term {
        Term::Iri(iri) => iri_n3(out, iri)?,
        Term::Blank(_) => out.extend_from_slice(&name(term)),
        Term::Literal { text, datatype, lang, .. } => {
            quoted(out, n3_number(text, datatype.as_deref()));
            if let Some(lang) = lang {
                out.push(b'@');
                out.extend_from_slice(lang);
            } else if let Some(datatype) = datatype {
                out.extend_from_slice(b"^^");
                iri_n3(out, datatype)?;
            }
        }
    }
    Ok(())
}

fn quoted(out: &mut Vec<u8>, text: &[u8]) {
    out.push(b'"');
    for &b in text {
        match b {
            b'\\' => out.extend_from_slice(b"\\\\"),
            b'"' => out.extend_from_slice(b"\\\""),
            b'\n' => out.extend_from_slice(b"\\n"),
            b'\r' => out.extend_from_slice(b"\\r"),
            b => out.push(b),
        }
    }
    out.push(b'"');
}

/// Whether Turtle reads `text` bare as a literal of `datatype`.
fn is_bare(text: &[u8], datatype: &[u8]) -> bool {
    let digits = |text: &[u8]| !text.is_empty() && text.iter().all(u8::is_ascii_digit);
    let unsigned = |text: &'_ [u8]| text.len() - text.strip_prefix(b"-").unwrap_or(text).len();
    let body = &text[unsigned(text)..];
    let halves = |at: usize| (&body[..at], &body[at + 1..]);
    let point = |text: &[u8]| text.iter().position(|b| *b == b'.');
    match local(datatype) {
        Some("integer") => digits(body),
        Some("boolean") => matches!(text, b"true" | b"false"),
        Some("decimal") => point(body).is_some_and(|at| digits(halves(at).0) && digits(halves(at).1)),
        Some("double") => body.iter().position(|b| *b == b'e').is_some_and(|at| {
            let (mantissa, exponent) = halves(at);
            let whole = point(mantissa).map_or(digits(mantissa), |at| digits(&mantissa[..at]) && digits(&mantissa[at + 1..]));
            whole && digits(exponent.strip_prefix(b"-").or(exponent.strip_prefix(b"+")).unwrap_or(exponent))
        }),
        _ => false,
    }
}

/// The text of one column's last cell, and its term: the predicate of a graph's rows repeats, and so
/// does a wide row's subject.
#[derive(Default)]
struct Last {
    text: Vec<u8>,
    term: Option<Term<'static>>,
}

impl Last {
    fn read(&mut self, terms: &Terms, cell: &P) -> Done {
        match cell {
            P::Str(text) if self.term.is_some() && self.text == **text => {}
            P::Str(text) => {
                self.term = terms.of(cell)?;
                self.text.clear();
                self.text.extend_from_slice(text);
            }
            cell => {
                self.term = terms.of(cell)?;
                self.text.clear();
            }
        }
        Ok(())
    }
}

/// A CONSTRUCT's answer: its rows' terms, one triple in columns `s`, `p` and `o`.
pub struct Graph {
    terms: Terms,
    /// None of a term the rows have no column of: it is never bound, so they hold no triple.
    columns: Option<[usize; 3]>,
    cut: Option<usize>,
    last: [Last; 3],
    pub triples: Triples,
}

impl Graph {
    pub fn new(terms: Terms, columns: &[String], triples: Triples) -> Self {
        let mut graph = Self { terms, columns: None, cut: None, last: Default::default(), triples };
        graph.read(columns);
        graph
    }

    /// The rows after this are of `columns`: another statement's.
    pub fn read(&mut self, columns: &[String]) {
        let at = |name| column(columns, name);
        self.columns = at("s").zip(at("p")).zip(at("o")).map(|((s, p), o)| [s, p, o]);
        self.cut = cut_column(columns);
    }

    /// Writes the triples of `cells`, a row an OPTIONAL left unbound in one of them being none. Whether
    /// a row says a walk was cut.
    pub fn rows(&mut self, out: &mut Vec<u8>, cells: &impl Cells) -> Result<bool, Unwritten> {
        let mut was_cut = false;
        for row in 0..cells.rows() {
            if let Some(cut) = self.cut {
                was_cut |= is_cut(&*cells.cell(cut, row)?);
            }
            let Some(columns) = self.columns else { continue };
            for (last, column) in self.last.iter_mut().zip(columns) {
                last.read(&self.terms, &*cells.cell(column, row)?)?;
            }
            if let [Last { term: Some(s), .. }, Last { term: Some(p), .. }, Last { term: Some(o), .. }] = &self.last {
                self.triples.push(out, s, p, o)?;
            }
        }
        Ok(was_cut)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::rdf::XSD;

    fn literal(text: &str, datatype: Option<&str>) -> Term<'static> {
        let datatype = datatype.map(|name| Cow::Owned(format!("{XSD}{name}").into_bytes()));
        Term::Literal { text: Cow::Owned(text.as_bytes().to_vec()), datatype, lang: None, void: false }
    }

    fn document(format: Format, triples: &[(Term, Term, Term)]) -> String {
        let prefixes = [("v".to_string(), "http://v/".to_string()), ("xsd".to_string(), XSD.to_string())];
        let mut writer = Triples::new(format, &prefixes);
        let mut out = Vec::new();
        writer.open(&mut out).unwrap();
        for (s, p, o) in triples {
            writer.push(&mut out, s, p, o).unwrap();
        }
        writer.close(&mut out);
        String::from_utf8(out).unwrap()
    }

    fn graph() -> Vec<(Term<'static>, Term<'static>, Term<'static>)> {
        let of = Term::named;
        let kind = of("http://www.w3.org/1999/02/22-rdf-syntax-ns#type");
        vec![
            (of("http://v/a"), kind.clone(), of("http://v/C")),
            (of("http://v/a"), of("http://v/n"), literal("5", Some("integer"))),
            (of("http://v/a"), of("http://v/n"), literal("a\"\n", None)),
            (of("http://v/a"), kind, of("http://v/C")),
            (of("_:b"), of("http://w/n"), literal("2024-01-01", Some("date"))),
            (literal("x", None), of("http://v/n"), of("http://v/a")),
        ]
    }

    #[test]
    fn turtle_runs_on_while_the_subject_does() {
        assert_eq!(
            document(Format::Turtle, &graph()),
            "@prefix v: <http://v/> .\n@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n\nv:a a v:C ;\n    v:n 5,\n        \
             \"a\\\"\\n\" .\n\n_:b <http://w/n> \"2024-01-01\"^^xsd:date .\n"
        );
    }

    #[test]
    fn n_triples_are_a_line_each_written_once() {
        let lines = document(Format::NTriples, &graph());
        assert_eq!(lines.lines().count(), 4);
        assert!(lines.contains("<http://v/a> <http://v/n> \"a\\\"\\n\" .\n"));
    }

    #[test]
    fn json_ld_is_node_objects() {
        assert_eq!(
            document(Format::JsonLd, &graph()),
            "[{\"@id\":\"http://v/a\",\"@type\":[\"http://v/C\"],\"http://v/n\":[{\"@value\":\"5\",\"@type\":\
             \"http://www.w3.org/2001/XMLSchema#integer\"},{\"@value\":\"a\\\"\\n\"}]},\n{\"@id\":\"_:b\",\"http://w/n\":\
             [{\"@value\":\"2024-01-01\",\"@type\":\"http://www.w3.org/2001/XMLSchema#date\"}]}]"
        );
        assert_eq!(document(Format::JsonLd, &[]), "[]");
    }

    #[test]
    fn a_number_is_bare_only_as_turtle_reads_it() {
        for (text, datatype, bare) in [
            ("-5", "integer", true),
            ("1.50", "decimal", true),
            ("1000", "decimal", false),
            ("1e-07", "double", true),
            ("1.5e+16", "double", true),
            ("1000.0", "double", false),
            ("inf", "double", false),
            ("x", "integer", false),
            ("5", "long", false),
        ] {
            assert_eq!(is_bare(text.as_bytes(), format!("{XSD}{datatype}").as_bytes()), bare, "{text} {datatype}");
        }
    }
}
