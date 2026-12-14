//! REQ-2404: a nested list PostgreSQL returned as an array of its rows, written as the JSON
//! PostgreSQL's own functions write of it, byte for byte.
//!
//! The statement (provisa.transpiler.nested_reads) selects the text of `array_agg(row)`, or of the
//! row of a to-one: `{"(1,2.50,\"a b\")","(2,,x)"}`. A row that has reads nested in it is followed by
//! each of them, `-` for none, and a list of such rows is them one after another in brackets:
//! `[(1,2.50){"(a)","(b)"}(2,){}]`. Held in the row, a nested read would have its quotes doubled at
//! every level, and so would its text. A row holds its values without their names: `RowsShape` says, once for the
//! statement, each member's name and how its text is read. PostgreSQL's JSON of a value is, but for
//! its quotes, the text of it, so a number's digits and a date are copied; a value of a type with
//! no rule here comes as the JSON the statement had PostgreSQL write of it (`to_json`).

use std::sync::Arc;

use pyo3::prelude::*;
use pyo3::types::PyTuple;

use crate::pyval::{Error, Res, P};

/// How a member's text is read.
enum Member {
    /// A number: its digits, or NaN and the infinities in quotes.
    Number,
    /// A number answered as the string of its digits.
    Digits,
    Bool,
    /// Any text, a date, a time or a uuid.
    Text,
    /// A timestamp, with a zone or without.
    Stamp,
    /// JSON already.
    Json,
    /// The same JSON in every row, which the row does not hold.
    Constant(Vec<u8>),
    /// A read nested in this one.
    Rows(Shape),
}

/// A list's rows, or a to-one's.
struct Shape {
    /// A to-one: one object, not a list of them.
    one: bool,
    /// Written as `json_build_object` and `json_agg` of it space an object, else as `row_to_json`
    /// and `json_agg` of a row do.
    spaced: bool,
    /// Whether a read is nested in it.
    nests: bool,
    /// Each member with its name as JSON, the separators about it included.
    members: Vec<(Vec<u8>, Member)>,
}

/// `RowsShape((one, spaced, ((name, kind, held), ...)))`: `kind` `"number"`, `"digits"`, `"bool"`,
/// `"text"`, `"stamp"`, `"json"`, `"constant"` (`held` its JSON) or `"rows"` (`held` the nested
/// read's own tuple).
#[pyclass(frozen, module = "provisa._encoders.json")]
pub struct RowsShape(Arc<Shape>);

impl Shape {
    fn of(said: &Bound<'_, PyAny>) -> PyResult<Shape> {
        let (one, spaced, said): (bool, bool, Bound<'_, PyTuple>) = said.extract()?;
        let mut members: Vec<(Vec<u8>, Member)> = Vec::with_capacity(said.len());
        for item in said.iter() {
            let (name, kind, held): (String, String, Bound<'_, PyAny>) = item.extract()?;
            let member = match kind.as_str() {
                "number" => Member::Number,
                "digits" => Member::Digits,
                "bool" => Member::Bool,
                "text" => Member::Text,
                "stamp" => Member::Stamp,
                "json" => Member::Json,
                "constant" => Member::Constant(held.extract::<String>()?.into_bytes()),
                "rows" => Member::Rows(Shape::of(&held)?),
                other => return Err(pyo3::exceptions::PyValueError::new_err(format!("not a row's member: {other:?}"))),
            };
            let mut written = Vec::with_capacity(name.len() + 5);
            if !members.is_empty() {
                written.extend_from_slice(if spaced { b", " } else { b"," });
            }
            string(&mut written, name.as_bytes());
            written.extend_from_slice(if spaced { b" : " } else { b":" });
            members.push((written, member));
        }
        let nests = members.iter().any(|(_, m)| matches!(m, Member::Rows(_)));
        Ok(Shape { one, spaced, nests, members })
    }
}

#[pymethods]
impl RowsShape {
    #[new]
    fn new(said: &Bound<'_, PyAny>) -> PyResult<Self> {
        Ok(RowsShape(Arc::new(Shape::of(said)?)))
    }

    /// The JSON text of a cell psycopg loaded, for a consumer that reads a result's rows.
    fn json(&self, py: Python<'_>, cell: &str) -> PyResult<String> {
        let shape = self.0.clone();
        let written = py.allow_threads(|| shape.json(cell.as_bytes()));
        // SAFETY: what is written is the cell's text, its bytes past ASCII as they were.
        written.map(|b| unsafe { String::from_utf8_unchecked(b) }).map_err(crate::py_err)
    }
}

/// A column's kind (pgraw's module doc): a type's, or the shape of a nested read.
#[derive(Clone)]
pub enum Kind {
    Type(i64),
    Rows(Rows),
}

/// A nested read's shape, as a column's cells are read by it.
#[derive(Clone)]
pub struct Rows(Arc<Shape>);

impl<'py> FromPyObject<'py> for Kind {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        if let Ok(shape) = ob.downcast::<RowsShape>() {
            return Ok(Kind::Rows(Rows(shape.get().0.clone())));
        }
        Ok(Kind::Type(ob.extract()?))
    }
}

impl Rows {
    /// A cell from its text: the text of its JSON.
    pub fn cell(&self, cell: &[u8]) -> Res<P<'static>> {
        std::str::from_utf8(cell).map_err(|_| refused("a value's text is not UTF-8"))?;
        Ok(P::Str(std::borrow::Cow::Owned(self.0.json(cell)?)))
    }
}

fn refused(m: &str) -> Error {
    Error::Value(m.into())
}

fn corrupt() -> Error {
    refused("a nested list's text is not an array of the rows its statement gave it")
}

/// What ends a value that is not in quotes, and how a quote or a backslash in one that is was
/// written.
#[derive(Clone, Copy)]
enum Within {
    /// An array: `}`, and a backslash before each.
    Array,
    /// A row: `)`, and each twice.
    Row,
}

/// The value of an array or a row that starts at `at`, and where it ends. One written with a quote
/// or a backslash in it is put in `held`.
fn next<'a>(text: &'a [u8], at: usize, within: Within, held: &'a mut Vec<u8>) -> Res<(Option<&'a [u8]>, usize)> {
    let close = match within {
        Within::Array => b'}',
        Within::Row => b')',
    };
    if text.get(at) != Some(&b'"') {
        let len = text[at..].iter().position(|c| *c == b',' || *c == close).ok_or_else(corrupt)?;
        return Ok(((len > 0).then_some(&text[at..at + len]), at + len));
    }
    let start = at + 1;
    let mut from = start;
    let mut escaped = false;
    loop {
        let k = from + text[from..].iter().position(|c| *c == b'"' || *c == b'\\').ok_or_else(corrupt)?;
        // A quote or a backslash of the value comes after another: of a row's, after its like.
        let of_value = text[k] == b'\\' || (matches!(within, Within::Row) && text.get(k + 1) == Some(&b'"'));
        if !escaped && of_value {
            held.clear();
            escaped = true;
        }
        if escaped {
            held.extend_from_slice(&text[from..k]);
        }
        if !of_value {
            let whole: &[u8] = if escaped { held } else { &text[start..k] };
            return Ok((Some(whole), k + 1));
        }
        held.push(*text.get(k + 1).ok_or_else(corrupt)?);
        from = k + 2;
    }
}

/// Where the row that starts at `at` ends: a quote in one of its values is two.
fn past(text: &[u8], at: usize) -> Res<usize> {
    let mut quoted = false;
    for (i, c) in text[at..].iter().enumerate() {
        match c {
            b'"' => quoted = !quoted,
            b')' if !quoted => return Ok(at + i + 1),
            _ => {}
        }
    }
    Err(corrupt())
}

impl Shape {
    fn json(&self, text: &[u8]) -> Res<Vec<u8>> {
        let mut out = Vec::with_capacity(text.len() * 2);
        let end = self.write(text, 0, &mut Vec::new(), &mut out)?;
        if end != text.len() {
            return Err(corrupt());
        }
        Ok(out)
    }

    /// The read's value, the text of it starting at `at`; answers where that ends. `spare`: buffers
    /// for the values in it.
    fn write(&self, text: &[u8], mut at: usize, spare: &mut Vec<Vec<u8>>, out: &mut Vec<u8>) -> Res<usize> {
        if self.one {
            return self.row(text, at, spare, out);
        }
        if text[at..].starts_with(b"{}") {
            out.extend_from_slice(b"[]");
            return Ok(at + 2);
        }
        let apart: &[u8] = if self.spaced { b", " } else { b", \n " };
        out.push(b'[');
        if self.nests {
            if text.get(at) != Some(&b'[') {
                return Err(corrupt());
            }
            at = self.row(text, at + 1, spare, out)?;
            while text.get(at) == Some(&b'(') {
                out.extend_from_slice(apart);
                at = self.row(text, at, spare, out)?;
            }
        } else {
            let mut held = spare.pop().unwrap_or_default();
            let mut open = b'{';
            while text.get(at) == Some(&open) {
                if open == b',' {
                    out.extend_from_slice(apart);
                }
                let (row, end) = next(text, at + 1, Within::Array, &mut held)?;
                let row = row.ok_or_else(corrupt)?;
                if self.row(row, 0, spare, out)? != row.len() {
                    return Err(corrupt());
                }
                (open, at) = (b',', end);
            }
            spare.push(held);
        }
        if text.get(at) != Some(if self.nests { &b']' } else { &b'}' }) {
            return Err(corrupt());
        }
        out.push(b']');
        Ok(at + 1)
    }

    /// The row that starts at `at`, with the reads nested in it; answers where they end.
    fn row(&self, text: &[u8], mut at: usize, spare: &mut Vec<Vec<u8>>, out: &mut Vec<u8>) -> Res<usize> {
        let mut below = if self.nests { past(text, at)? } else { 0 };
        let mut open = b'(';
        let mut held = spare.pop().unwrap_or_default();
        out.push(b'{');
        for (name, member) in &self.members {
            out.extend_from_slice(name);
            match member {
                Member::Constant(json) => out.extend_from_slice(json),
                Member::Rows(_) if text.get(below) == Some(&b'-') => {
                    out.extend_from_slice(b"null");
                    below += 1;
                }
                Member::Rows(read) => below = read.write(text, below, spare, out)?,
                _ => {
                    if text.get(at) != Some(&open) {
                        return Err(corrupt());
                    }
                    let (value, end) = next(text, at + 1, Within::Row, &mut held)?;
                    match value {
                        Some(value) => member.write(value, out)?,
                        None => out.extend_from_slice(b"null"),
                    }
                    (open, at) = (b',', end);
                }
            }
        }
        out.push(b'}');
        spare.push(held);
        // A row of no values but those nested in it is still its two brackets.
        if open == b'(' && text.get(at) == Some(&b'(') {
            at += 1;
        }
        if text.get(at) != Some(&b')') {
            return Err(corrupt());
        }
        Ok(if self.nests { below } else { at + 1 })
    }
}

impl Member {
    /// A value of it from its text.
    fn write(&self, text: &[u8], out: &mut Vec<u8>) -> Res<()> {
        match self {
            Member::Number | Member::Digits => {
                let special = matches!(text, b"NaN" | b"Infinity" | b"-Infinity");
                if !special && !text.iter().all(|c| matches!(c, b'0'..=b'9' | b'.' | b'-' | b'+' | b'e')) {
                    return Err(refused("a nested row holds what is no number where its statement read one"));
                }
                if special || matches!(self, Member::Digits) {
                    quoted(out, text);
                } else {
                    out.extend_from_slice(text);
                }
            }
            Member::Bool => out.extend_from_slice(match text {
                b"t" => b"true",
                b"f" => b"false",
                _ => return Err(refused("a nested row holds what is no boolean where its statement read one")),
            }),
            Member::Text => string(out, text),
            Member::Stamp => stamp(out, text)?,
            Member::Json => out.extend_from_slice(text),
            Member::Rows(_) | Member::Constant(_) => unreachable!("not a value of the row's own"),
        }
        Ok(())
    }
}

/// `2024-01-02 03:04:05.5+02 BC` as PostgreSQL's JSON has it: a `T` in the gap, an offset's minutes
/// always said.
fn stamp(out: &mut Vec<u8>, text: &[u8]) -> Res<()> {
    if matches!(text, b"infinity" | b"-infinity") {
        quoted(out, text);
        return Ok(());
    }
    let gap = text.iter().position(|c| *c == b' ').ok_or_else(|| refused("a nested timestamp is not in PostgreSQL's ISO text"))?;
    let (clock, era) = match text[gap + 1..].strip_suffix(b" BC") {
        Some(clock) => (clock, &b" BC"[..]),
        None => (&text[gap + 1..], &b""[..]),
    };
    out.push(b'"');
    out.extend_from_slice(&text[..gap]);
    out.push(b'T');
    out.extend_from_slice(clock);
    if clock.iter().position(|c| *c == b'+' || *c == b'-').is_some_and(|sign| clock.len() - sign == 3) {
        out.extend_from_slice(b":00");
    }
    out.extend_from_slice(era);
    out.push(b'"');
    Ok(())
}

fn quoted(out: &mut Vec<u8>, s: &[u8]) {
    out.push(b'"');
    out.extend_from_slice(s);
    out.push(b'"');
}

/// `s` as PostgreSQL's escape_json writes it.
fn string(out: &mut Vec<u8>, s: &[u8]) {
    out.push(b'"');
    let mut from = 0;
    for (i, &c) in s.iter().enumerate() {
        if c >= b' ' && c != b'"' && c != b'\\' {
            continue;
        }
        out.extend_from_slice(&s[from..i]);
        from = i + 1;
        match c {
            b'"' => out.extend_from_slice(b"\\\""),
            b'\\' => out.extend_from_slice(b"\\\\"),
            0x08 => out.extend_from_slice(b"\\b"),
            0x0c => out.extend_from_slice(b"\\f"),
            b'\n' => out.extend_from_slice(b"\\n"),
            b'\r' => out.extend_from_slice(b"\\r"),
            b'\t' => out.extend_from_slice(b"\\t"),
            _ => out.extend_from_slice(format!("\\u{c:04x}").as_bytes()),
        }
    }
    out.extend_from_slice(&s[from..]);
    out.push(b'"');
}

#[cfg(test)]
mod tests {
    use super::*;

    fn shape(one: bool, members: Vec<Member>) -> Shape {
        let named = members.into_iter().enumerate().map(|(i, m)| (format!("{}\"{i}\":", if i > 0 { "," } else { "" }).into_bytes(), m));
        let members: Vec<(Vec<u8>, Member)> = named.collect();
        Shape { one, spaced: false, nests: members.iter().any(|(_, m)| matches!(m, Member::Rows(_))), members }
    }

    fn said(shape: &Shape, text: &str) -> Option<String> {
        shape.json(text.as_bytes()).ok().map(|b| String::from_utf8(b).unwrap())
    }

    #[test]
    fn a_text_is_itself_however_it_was_quoted() {
        let of = shape(false, vec![Member::Text, Member::Text]);
        assert_eq!(said(&of, r#"{"(a,)","(\"\",\"b c\")"}"#).unwrap(), "[{\"0\":\"a\",\"1\":null}, \n {\"0\":\"\",\"1\":\"b c\"}]");
        // a"b\c in a row in an array: each doubled, then each escaped.
        assert_eq!(said(&of, r#"{"(\"a\"\"b\\\\c\",NULL)"}"#).unwrap(), r#"[{"0":"a\"b\\c","1":"NULL"}]"#);
        assert_eq!(said(&of, "{}").unwrap(), "[]");
    }

    #[test]
    fn a_list_in_a_row_in_a_list() {
        let of = shape(false, vec![Member::Rows(shape(false, vec![Member::Text])), Member::Number]);
        let text = r#"[(1){"(a)","(\"b c\")"}(NaN){}]"#;
        assert_eq!(said(&of, text).unwrap(), "[{\"0\":[{\"0\":\"a\"}, \n {\"0\":\"b c\"}],\"1\":1}, \n {\"0\":[],\"1\":\"NaN\"}]");
        for text in ["[]", "[(1){}", "[(1)]", "[(1){}x]", "[(1){}]]", "[(1,2){}]", "[(1", "[(1)-", "[(1){\"(a)\"]"] {
            assert!(said(&of, text).is_none(), "{text}");
        }
    }

    #[test]
    fn a_to_one_in_a_row_and_one_with_no_value_of_its_own() {
        let named = shape(true, vec![Member::Text]);
        let of = shape(true, vec![Member::Text, Member::Rows(named), Member::Rows(shape(true, vec![Member::Rows(shape(false, vec![Member::Bool]))]))]);
        // A quote and a bracket in the row's own value end neither.
        assert_eq!(
            said(&of, r#"("a"")("" b")(c)(){"(t)"}"#).unwrap(),
            r#"{"0":"a\")(\" b","1":{"0":"c"},"2":{"0":[{"0":true}]}}"#
        );
        assert_eq!(said(&of, "()--").unwrap(), r#"{"0":null,"1":null,"2":null}"#);
    }

    #[test]
    fn a_timestamp_has_its_t_and_its_offset_s_minutes() {
        let of = shape(true, vec![Member::Stamp]);
        for (text, json) in [
            ("2024-01-02 03:04:05", "2024-01-02T03:04:05"),
            ("2024-01-02 03:04:05.5+00", "2024-01-02T03:04:05.5+00:00"),
            ("0044-03-15 01:02:03-03:30 BC", "0044-03-15T01:02:03-03:30 BC"),
            ("0044-03-15 01:02:03+00 BC", "0044-03-15T01:02:03+00:00 BC"),
            ("1800-01-01 00:00:00-00:01:15", "1800-01-01T00:00:00-00:01:15"),
        ] {
            assert_eq!(said(&of, &format!("(\"{text}\")")).unwrap(), format!("{{\"0\":\"{json}\"}}"));
        }
        assert_eq!(said(&of, "(-infinity)").unwrap(), "{\"0\":\"-infinity\"}");
    }

    #[test]
    fn what_the_statement_did_not_give_is_refused() {
        let of = shape(false, vec![Member::Number, Member::Bool]);
        for text in ["", "{", "{}x", "{\"(1,t)\"", "{\"(1,t\"}", "{\"(1,t)\"}}", "{\"(1)\"}", "{\"(1,t,2)\"}", "{\"(x,t)\"}", "{\"(1,x)\"}", "{(1,t)}", "{\"(1,t)\\"] {
            assert!(said(&of, text).is_none(), "{text}");
        }
    }
}
