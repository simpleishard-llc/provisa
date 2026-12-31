//! REQ-2404: the rows of a Cypher read as `POST /data/cypher` answers them, written from the results
//! the compiled execute takes: a node, a relationship, a path or a list of them from the JSON the
//! statement built of it (gql/assembler.py, `assemble_rows` and `to_serializable`), each under the
//! number it is registered by (REQ-394), and any other value as openCypher writes it
//! (gql/temporal.py, `cypher_text`).
//!
//! What this does not write in Python's words, byte for byte, it does not write: the whole answer is
//! Python's then (`Unwritten::Python`), a refusal and its wording with it. None of it has been sent.

use crate::convert::{convert, number};
use crate::fmt;
use crate::pyval::{Dt, Tz, P};
use crate::pywrite;
use crate::rows::Kind;
use crate::text;

use encoder_cells::shapes::{
    holds_list_of, numbered, opened, plain, Dict, Edge, Held, Node, Numbered, Path, Properties, Shape, Unwritten, MAX_DEPTH,
};
pub use encoder_cells::shapes::{Holds, Numbers};

/// The column that says a walk with no upper bound was cut (gql/translator_types.py).
const CUT_COLUMN: &str = "__cut";
/// The types whose NaN and infinities come as their text, by oid: money, numeric.
const DECIMAL: [i64; 2] = [790, 1700];

type Done = Result<(), Unwritten>;

struct Column {
    /// `"name":`; None for the one that says a walk was cut.
    open: Option<Box<[u8]>>,
    holds: Holds,
    /// A NaN or an infinity comes as its text.
    decimal: bool,
}

/// The rows' columns, and the form their decimals have.
pub struct Rows {
    columns: Vec<Column>,
    exact: bool,
    /// The entries at which a list may have been cut (compiler/list_cap.py): Python says so.
    list_limit: Option<usize>,
}

impl Rows {
    /// None when a column is of a type whose values are not written here.
    pub fn new(columns: Vec<(String, Holds)>, exact: bool, read: &[(u32, Kind)], list_limit: Option<usize>) -> Option<Self> {
        if columns.len() != read.len() {
            return None;
        }
        let column = |((name, holds), (_, kind)): ((String, Holds), &(u32, Kind))| {
            // What comes as its parts has a form only in Bolt.
            if holds.is_parts() || !holds.is_read_of(kind) {
                return None;
            }
            let decimal = matches!(kind, Kind::Type(kind) if DECIMAL.contains(&kind.abs()));
            let mut open = Vec::new();
            fmt::write_str(&mut open, name.as_bytes());
            open.push(b':');
            let open = (!name.eq_ignore_ascii_case(CUT_COLUMN)).then(|| open.into());
            Some(Column { open, holds, decimal })
        };
        Some(Self { columns: columns.into_iter().zip(read).map(column).collect::<Option<_>>()?, exact, list_limit })
    }

    /// Writes the `count` rows of `cells`, each column's, after a comma each when `more`.
    pub(crate) fn write(&self, out: &mut Vec<u8>, cells: &[Vec<P>], count: usize, mut more: bool, numbers: &Numbers) -> Done {
        let held = numbers.held();
        for row in 0..count {
            if more {
                out.push(b',');
            }
            more = true;
            out.push(b'{');
            let mut first = true;
            for (column, cells) in self.columns.iter().zip(cells) {
                let cell = &cells[row];
                if self.list_limit.is_some_and(|limit| holds_list_of(cell, limit)) {
                    return Err(Unwritten::Python);
                }
                let Some(open) = &column.open else {
                    match cell {
                        P::None | P::Bool(false) => continue,
                        // Python refuses a walk that was cut.
                        _ => return Err(Unwritten::Python),
                    }
                };
                if !first {
                    out.push(b',');
                }
                first = false;
                out.extend_from_slice(open);
                self.cell(out, column, cell, &held)?;
            }
            out.push(b'}');
        }
        Ok(())
    }

    fn cell(&self, out: &mut Vec<u8>, column: &Column, cell: &P, held: &Held) -> Done {
        if cell.is_none() {
            out.extend_from_slice(b"null");
            return Ok(());
        }
        match column.holds {
            Holds::Value { money } => self.value(out, cell, column.decimal, money, 0),
            Holds::Numbers => numbers(out, cell, held),
            holds => {
                let data = opened(cell, holds)?;
                shape(out, &Shape::of(holds, &data)?, held)
            }
        }
    }

    /// A value of no graph kind, as `to_serializable` and then `json_response.dumps` write it.
    fn value(&self, out: &mut Vec<u8>, p: &P, decimal: bool, money: bool, depth: usize) -> Done {
        match p {
            P::None => out.extend_from_slice(b"null"),
            P::Bool(b) => out.extend_from_slice(if *b { b"true" } else { b"false" }),
            P::Int(i) => fmt::write_int(out, *i),
            P::Float(f) => float(out, *f, false)?,
            P::Float4(f) => float(out, *f as f64, true)?,
            // A number that is none, which Python refuses.
            P::Str(_) if decimal => return Err(Unwritten::Python),
            P::Str(s) => string(out, s)?,
            P::Dec(_) if money => written(out, &number(p.clone()))?,
            P::Dec(_) | P::Uuid(_) | P::Bytes(_) | P::Td(_) | P::Iv(..) => written(out, &convert(p.clone(), self.exact))?,
            P::Date(days) => {
                out.push(b'"');
                date(out, *days)?;
                out.push(b'"');
            }
            P::Time(us) => {
                out.push(b'"');
                clock(out, *us);
                out.push(b'"');
            }
            P::Dt(at) => date_time(out, at)?,
            P::InfDate(sign) | P::InfDt(sign, _) => {
                out.extend_from_slice(if *sign > 0 { b"\"infinity\"" } else { b"\"-infinity\"" })
            }
            P::List(items) if depth < MAX_DEPTH => {
                out.push(b'[');
                for (at, item) in items.iter().enumerate() {
                    if at > 0 {
                        out.push(b',');
                    }
                    self.value(out, item, decimal, money, depth + 1)?;
                }
                out.push(b']');
            }
            _ => return Err(Unwritten::Python),
        }
        Ok(())
    }
}

/// `p` in the response's JSON; what that refuses, Python refuses.
fn written(out: &mut Vec<u8>, p: &P) -> Done {
    pywrite::write(out, p, 0).map_err(|_| Unwritten::Python)
}

fn string(out: &mut Vec<u8>, s: &[u8]) -> Done {
    pywrite::write_text(out, s).map_err(|_| Unwritten::Python)
}

fn float(out: &mut Vec<u8>, f: f64, real: bool) -> Done {
    out.extend_from_slice(&fmt::response_float(f, real).ok_or(Unwritten::Python)?);
    Ok(())
}

/// `YYYY-MM-DD`, of a year Python's calendar holds.
fn date(out: &mut Vec<u8>, days: i64) -> Done {
    if !(1..=9999).contains(&fmt::civil(days).0) {
        return Err(Unwritten::Python);
    }
    text::date_iso(out, days);
    Ok(())
}

/// `HH:MM`, with its seconds when it has any and their fraction without its last zeros.
fn clock(out: &mut Vec<u8>, us: i64) {
    let from = out.len();
    text::time_iso(out, us, true);
    if us % 60_000_000 == 0 {
        out.truncate(from + 5);
    }
}

/// A date time with no zone, or one in UTC; one in another Python writes.
fn date_time(out: &mut Vec<u8>, at: &Dt) -> Done {
    let (days, us) = text::split_days(at.local_us);
    out.push(b'"');
    date(out, days)?;
    out.push(b'T');
    clock(out, us);
    match (at.offset, at.tz) {
        (None, _) => {}
        (Some(0), Tz::Py(0) | Tz::ZoneUtc) => out.push(b'Z'),
        _ => return Err(Unwritten::Python),
    }
    out.push(b'"');
    Ok(())
}

/// Writes `items`, each by `write`, after a comma each but the first.
fn listed<T>(out: &mut Vec<u8>, items: impl IntoIterator<Item = T>, mut write: impl FnMut(&mut Vec<u8>, T) -> Done) -> Done {
    for (at, item) in items.into_iter().enumerate() {
        if at > 0 {
            out.push(b',');
        }
        write(out, item)?;
    }
    Ok(())
}

/// The ids a column holds, each its node's number (`node_numbers.numbered`).
fn numbers(out: &mut Vec<u8>, p: &P, held: &Held) -> Done {
    let number = |identity| held.node(identity).ok_or(Unwritten::Python);
    match p {
        P::None => out.extend_from_slice(b"null"),
        P::Int(i) => fmt::write_int(out, *i),
        P::Str(s) => match numbered(s)? {
            Numbered::Of(identity) => fmt::write_int(out, number(identity)?.into()),
            Numbered::TextOf(identity) => out.extend_from_slice(format!("\"{}\"", number(identity)?).as_bytes()),
            Numbered::Text(text) => string(out, text)?,
        },
        P::List(items) => {
            out.push(b'[');
            listed(out, items, |out, item| numbers(out, item, held))?;
            out.push(b']');
        }
        _ => return Err(Unwritten::Python),
    }
    Ok(())
}

fn shape(out: &mut Vec<u8>, shape: &Shape, held: &Held) -> Done {
    match shape {
        Shape::Null => out.extend_from_slice(b"null"),
        Shape::Node(of) => node(out, of, held)?,
        Shape::Edge(of) => edge(out, of, held)?,
        Shape::Path(of) => path(out, of, held)?,
        Shape::List(items) => {
            out.push(b'[');
            listed(out, items, |out, item| self::shape(out, item, held))?;
            out.push(b']');
        }
        Shape::Properties(of) => properties(out, *of)?,
        Shape::Json(of) => json_value(out, of, 0)?,
    }
    Ok(())
}

/// A node's number, or its identity where that names no registered node.
fn id(out: &mut Vec<u8>, node: &Node, held: &Held) -> Done {
    if !node.is_registered() {
        return string(out, node.identity.as_bytes());
    }
    fmt::write_int(out, held.node(&node.identity).ok_or(Unwritten::Python)?.into());
    Ok(())
}

fn node(out: &mut Vec<u8>, node: &Node, held: &Held) -> Done {
    out.extend_from_slice(b"{\"id\":");
    id(out, node, held)?;
    out.extend_from_slice(b",\"label\":");
    string(out, node.label()?)?;
    out.extend_from_slice(b",\"tableLabel\":");
    string(out, node.table_label()?)?;
    out.extend_from_slice(b",\"properties\":");
    properties(out, node.properties()?)?;
    out.push(b'}');
    Ok(())
}

fn edge(out: &mut Vec<u8>, edge: &Edge, held: &Held) -> Done {
    out.extend_from_slice(b"{\"identity\":");
    fmt::write_int(out, held.edge(&edge.identity).ok_or(Unwritten::Python)?.into());
    out.extend_from_slice(b",\"start\":");
    id(out, &edge.start, held)?;
    out.extend_from_slice(b",\"end\":");
    id(out, &edge.end, held)?;
    out.extend_from_slice(b",\"type\":");
    string(out, edge.kind()?)?;
    out.extend_from_slice(b",\"properties\":");
    properties(out, edge.properties()?)?;
    out.extend_from_slice(b",\"startNode\":");
    node(out, &edge.start, held)?;
    out.extend_from_slice(b",\"endNode\":");
    node(out, &edge.end, held)?;
    if let Some(table) = edge.junction_table()? {
        out.extend_from_slice(b",\"junctionTable\":");
        string(out, table)?;
    }
    out.push(b'}');
    Ok(())
}

fn path(out: &mut Vec<u8>, path: &Path, held: &Held) -> Done {
    out.extend_from_slice(b"{\"nodes\":[");
    listed(out, &path.nodes, |out, of| node(out, of, held))?;
    out.extend_from_slice(b"],\"edges\":[");
    listed(out, &path.edges, |out, of| edge(out, of, held))?;
    out.extend_from_slice(b"]}");
    Ok(())
}

fn properties(out: &mut Vec<u8>, of: Properties) -> Done {
    out.push(b'{');
    listed(out, of.held(), |out, (name, value)| entry(out, name, value, 0))?;
    out.push(b'}');
    Ok(())
}

/// An entry of a map read from JSON.
fn entry(out: &mut Vec<u8>, name: &[u8], value: &P, depth: usize) -> Done {
    string(out, name)?;
    out.push(b':');
    json_value(out, value, depth)
}

/// A value read from JSON (`json.loads`), written again.
fn json_value(out: &mut Vec<u8>, p: &P, depth: usize) -> Done {
    if depth > MAX_DEPTH {
        return Err(Unwritten::Python);
    }
    match p {
        P::None => out.extend_from_slice(b"null"),
        P::Bool(b) => out.extend_from_slice(if *b { b"true" } else { b"false" }),
        P::Int(i) => fmt::write_int(out, *i),
        P::BigInt(digits) => out.extend_from_slice(digits.as_bytes()),
        P::JNum(digits) => float(out, digits.parse().map_err(|_| Unwritten::Python)?, false)?,
        // In a property that is a number, no number: only the model tells it from a text (REQ-778).
        P::Str(s) if matches!(&**s, b"NaN" | b"Infinity" | b"-Infinity") => return Err(Unwritten::Python),
        P::Str(s) => string(out, s)?,
        P::List(items) => {
            out.push(b'[');
            listed(out, items, |out, item| json_value(out, item, depth + 1))?;
            out.push(b']');
        }
        P::Dict(held) => {
            let held: &Dict = held;
            plain(held)?;
            out.push(b'{');
            listed(out, held, |out, (name, value)| entry(out, name, value, depth + 1))?;
            out.push(b'}');
        }
        _ => return Err(Unwritten::Python),
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn numbers_of(nodes: &[(&str, i64)], edges: &[(&str, i64)]) -> Numbers {
        let owned = |held: &[(&str, i64)]| held.iter().map(|(k, v)| (k.to_string(), *v)).collect();
        let numbers = Numbers::default();
        numbers.learn(owned(nodes), owned(edges));
        numbers
    }

    fn one(holds: Holds, oid: i64, cell: P) -> Result<String, Unwritten> {
        let numbers = numbers_of(&[("A|1", 7), ("B|2", 8)], &[("R:1-2", 9)]);
        let rows = Rows::new(vec![("x".into(), holds)], false, &[(oid as u32, Kind::Type(oid))], None).expect("written");
        let mut out = Vec::new();
        rows.write(&mut out, &[vec![cell]], 1, false, &numbers)?;
        Ok(String::from_utf8(out).unwrap())
    }

    fn drawn(holds: Holds, json: &str) -> Result<String, Unwritten> {
        one(holds, 114, P::owned_str(json.into()))
    }

    const A: &str = r#"{"id":"A|1","label":"A","tableLabel":"T","properties":{"n":1.50,"none":null,"z":{"k":null},"big":123456789012345678901234567890}}"#;
    const A_WRITTEN: &str =
        r#"{"id":7,"label":"A","tableLabel":"T","properties":{"n":1.5,"z":{"k":null},"big":123456789012345678901234567890}}"#;

    #[test]
    fn a_node_has_its_number_and_the_properties_that_hold_a_value() {
        assert_eq!(drawn(Holds::Node, A).unwrap(), format!(r#"{{"x":{A_WRITTEN}}}"#));
        assert_eq!(drawn(Holds::Either, A).unwrap(), format!(r#"{{"x":{A_WRITTEN}}}"#));
        assert_eq!(drawn(Holds::Node, r#"{"id":null,"label":"A","properties":{}}"#).unwrap(), r#"{"x":null}"#);
        let plain = r#"{"id":5,"label":"A","properties":{}}"#;
        assert_eq!(drawn(Holds::Node, plain).unwrap(), r#"{"x":{"id":"5","label":"A","tableLabel":"","properties":{}}}"#);
    }

    #[test]
    fn a_list_leaves_out_what_matched_nothing() {
        let list = format!(r#"[{A},null,{{"id":null}},[{A}]]"#);
        assert_eq!(drawn(Holds::Node, &list).unwrap(), format!(r#"{{"x":[{A_WRITTEN},[{A_WRITTEN}]]}}"#));
        assert_eq!(drawn(Holds::Node, r#"[{"id":null}]"#).unwrap(), r#"{"x":[]}"#);
    }

    #[test]
    fn a_relationship_carries_its_ends_and_a_null_one_is_null() {
        let b = r#"{"id":"B|2","label":"B","tableLabel":"B","properties":{}}"#;
        let r = |end: &str| {
            format!(r#"{{"identity":"R:1-2","start":"A|1","end":"B|2","type":"R","properties":{{"w":null}},"startNode":{A},"endNode":{end},"junctionTable":"j"}}"#)
        };
        let ends = format!(r#""startNode":{A_WRITTEN},"endNode":{}"#, b.replace("\"B|2\"", "8"));
        let written = format!(r#"{{"identity":9,"start":7,"end":8,"type":"R","properties":{{}},{ends},"junctionTable":"j"}}"#);
        assert_eq!(drawn(Holds::Edge, &r(b)).unwrap(), format!(r#"{{"x":{written}}}"#));
        assert_eq!(drawn(Holds::Either, &r(b)).unwrap(), format!(r#"{{"x":{written}}}"#));
        let untyped = r(b).replace(r#""identity":"R:1-2","start":"A|1","end":"B|2""#, r#""id":"R:1-2""#);
        assert_eq!(drawn(Holds::Edge, &untyped).unwrap(), format!(r#"{{"x":{written}}}"#));
        let nothing = r#"{"id":null,"label":"B"}"#;
        assert_eq!(drawn(Holds::Edge, &r(nothing)).unwrap(), r#"{"x":null}"#);
        let path = |r: &str| format!(r#"{{"nodes":[{A},{b}],"edges":[{r}]}}"#);
        let nodes = format!(r#"{A_WRITTEN},{}"#, b.replace("\"B|2\"", "8"));
        assert_eq!(drawn(Holds::Path, &path(&r(b))).unwrap(), format!(r#"{{"x":{{"nodes":[{nodes}],"edges":[{written}]}}}}"#));
        assert_eq!(drawn(Holds::Path, &path(&r(nothing))).unwrap(), r#"{"x":null}"#);
        assert_eq!(drawn(Holds::Either, &path(&r(b))), drawn(Holds::Path, &path(&r(b))));
        assert_eq!(drawn(Holds::Either, r#"{"start":"A|1","end":"B|2","length":1}"#), Err(Unwritten::Python));
    }

    #[test]
    fn a_value_read_from_its_json_is_written_as_it_was_read() {
        assert_eq!(drawn(Holds::Json, r#"[1.50, null, {"k": null}, "é"]"#).unwrap(), r#"{"x":[1.5,null,{"k":null},"é"]}"#);
        assert_eq!(drawn(Holds::Json, "3").unwrap(), r#"{"x":3}"#);
        assert_eq!(drawn(Holds::Properties, r#"{"a": 1, "b": null}"#).unwrap(), r#"{"x":{"a":1}}"#);
        assert_eq!(drawn(Holds::Properties, "[1]"), Err(Unwritten::Python));
    }

    #[test]
    fn one_that_says_no_properties_has_none() {
        let none = r#"{"x":{"id":7,"label":"A","tableLabel":"","properties":{}}}"#;
        assert_eq!(drawn(Holds::Node, r#"{"id":"A|1","label":"A"}"#).unwrap(), none);
        assert_eq!(drawn(Holds::Node, r#"{"id":"A|1","label":"A","properties":null}"#).unwrap(), none);
    }

    #[test]
    fn what_python_alone_writes_is_python_s() {
        for (holds, json) in [
            (Holds::Node, r#"{"id":"A|9","label":"A","properties":{}}"#),
            (Holds::Node, r#"{"id":"A|1","label":null,"properties":{}}"#),
            (Holds::Node, r#"{"id":"A|1","label":"A","hue":1}"#),
            (Holds::Node, r#"{"id":"A|1","label":"A","properties":{"p":"NaN"}}"#),
            (Holds::Node, r#"{"id":"A|1","label":"A","properties":{"p":1e999}}"#),
            (Holds::Node, r#"{"id":"A|1","label":"A","properties":{"p":"\ud800"}}"#),
            (Holds::Node, r#"{"id":"A|1","label":"A","properties":{"p":[{"id":"A|1","label":"A","properties":{}}]}}"#),
            (Holds::Node, "null"),
            (Holds::Node, "3"),
            (Holds::Path, r#"{"start":"A|1","end":"B|2","length":1}"#),
            (Holds::Edge, r#"{"id":"R:1-2","type":"R","start_node":{"id":"A|1"},"end_node":{"id":"B|2"}}"#),
        ] {
            assert_eq!(drawn(holds, json), Err(Unwritten::Python), "{json}");
        }
        assert_eq!(one(Holds::Value { money: false }, 1700, P::str("NaN")), Err(Unwritten::Python));
        assert_eq!(one(Holds::Value { money: false }, 701, P::Float(f64::INFINITY)), Err(Unwritten::Python));
        assert_eq!(one(Holds::Value { money: false }, 1082, P::Date(-1_000_000)), Err(Unwritten::Python));
        assert_eq!(one(Holds::Numbers, 25, P::str("provisa:node-number:A|9")), Err(Unwritten::Python));
        assert!(Rows::new(vec![("x".into(), Holds::Value { money: false })], false, &[(3802, Kind::Type(3802))], None).is_none());
    }

    #[test]
    fn a_time_is_written_as_opencypher_writes_it() {
        const MINUTE: i64 = 60_000_000;
        let value = |oid, p| one(Holds::Value { money: false }, oid, p).unwrap();
        assert_eq!(value(1083, P::Time(510 * MINUTE)), r#"{"x":"08:30"}"#);
        assert_eq!(value(1083, P::Time(MINUTE + 500_000)), r#"{"x":"00:01:00.5"}"#);
        let at = |offset, tz| P::Dt(Dt { local_us: 1_000_000, offset, tz });
        assert_eq!(value(1114, at(None, Tz::Naive)), r#"{"x":"1970-01-01T00:00:01"}"#);
        assert_eq!(value(1184, at(Some(0), Tz::Py(0))), r#"{"x":"1970-01-01T00:00:01Z"}"#);
        assert_eq!(one(Holds::Value { money: false }, 1184, at(Some(3600), Tz::Py(3600))), Err(Unwritten::Python));
    }

    #[test]
    fn a_marked_identity_is_its_node_s_number() {
        assert_eq!(one(Holds::Numbers, 25, P::str("provisa:node-number:A|1")).unwrap(), r#"{"x":7}"#);
        assert_eq!(one(Holds::Numbers, 25, P::str("provisa:node-number-text:A|1")).unwrap(), r#"{"x":"7"}"#);
        let list = P::List(vec![P::str("provisa:node-number:B|2"), P::None]);
        assert_eq!(one(Holds::Numbers, -25, list).unwrap(), r#"{"x":[8,null]}"#);
    }

    #[test]
    fn the_column_that_says_a_walk_was_cut_is_no_answer_s() {
        let read = [(23, Kind::Type(23)), (16, Kind::Type(16))];
        let value = Holds::Value { money: false };
        let rows = Rows::new(vec![("n".into(), value), ("__CUT".into(), value)], false, &read, None).unwrap();
        let write = |cut| {
            let mut out = Vec::new();
            rows.write(&mut out, &[vec![P::Int(1)], vec![P::Bool(cut)]], 1, true, &Numbers::default()).map(|()| out)
        };
        assert_eq!(write(false).unwrap(), br#",{"n":1}"#);
        assert_eq!(write(true), Err(Unwritten::Python));
    }
}
