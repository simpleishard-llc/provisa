//! REQ-2194: the rows of a Cypher read as Bolt's RECORD messages, from the engine's cells: what
//! `bolt.session` answers of them by way of Python's rows (gql/assembler.py, `assemble_rows` and
//! `to_serializable`), and nothing of what is not certain to be the same (`Unwritten::Python`).

use std::borrow::Cow;

use encoder_cells::pyval::{Dt, Reader, Tz, Zone, DAY_US, P};
use encoder_cells::rows::Kind;
use encoder_cells::shapes::{self, holds_list_of, numbered, opened, Dict, Edge, Held, Holds, Node, Numbered, Path, Properties, Shape, Unwritten};
use encoder_cells::{json, pywrite, text};

use crate::pack::{self, Ends, Form};

/// The column that says a walk with no upper bound was cut (gql/translator_types.py).
const CUT_COLUMN: &str = "__cut";
/// The first and the last day Python's calendar holds.
const DAYS: std::ops::RangeInclusive<i64> = -719_162..=2_932_896;

type Done = Result<(), Unwritten>;

/// Rows an engine gave, each column's cells.
pub trait Cells {
    fn rows(&self) -> usize;
    fn cell(&self, column: usize, row: usize) -> Result<Cow<'_, P<'_>>, Unwritten>;
}

/// Those of a source's own result, read.
impl Cells for Vec<Vec<P<'static>>> {
    fn rows(&self) -> usize {
        self.first().map_or(0, Vec::len)
    }

    fn cell(&self, column: usize, row: usize) -> Result<Cow<'_, P<'_>>, Unwritten> {
        Ok(Cow::Borrowed(&self[column][row]))
    }
}

/// Those of an Arrow batch.
pub struct Batch {
    pub columns: Vec<Reader>,
    pub rows: usize,
}

impl Cells for Batch {
    fn rows(&self) -> usize {
        self.rows
    }

    fn cell(&self, column: usize, row: usize) -> Result<Cow<'_, P<'_>>, Unwritten> {
        let cell = self.columns[column].get(row).map_err(|_| Unwritten::Python)?;
        Ok(Cow::Owned(match cell {
            // A row holds one of a REAL column widened, and one inside a list as its digits say
            // (ir_arrow.reals_as_written).
            P::Float4(real) => P::Float(real.into()),
            cell => cell,
        }))
    }
}

/// What the columns of a read's rows hold.
pub struct Records {
    /// None for the one that says a walk was cut, which is no value of the rows.
    columns: Vec<Option<Holds>>,
    width: usize,
    /// The entries at which a list may have been cut (compiler/list_cap.py): Python says so.
    list_limit: Option<usize>,
}

/// Something of the rows that has no number yet: what it is registered with (REQ-394).
pub struct Unnumbered<'e> {
    pub identity: &'e str,
    /// A node's label, a relationship's type.
    pub kind: &'e [u8],
    pub properties: Properties<'e, 'e>,
}

/// What is asked of each node (false) and relationship (true) that has no number.
type Ask<'f> = dyn FnMut(bool, Unnumbered<'_>) -> Done + 'f;

impl Records {
    /// Rows of the columns `columns`, each its name and what it holds.
    pub fn of(columns: impl IntoIterator<Item = (String, Holds)>, list_limit: Option<usize>) -> Self {
        let columns: Vec<_> = columns.into_iter().map(|(name, holds)| (!name.eq_ignore_ascii_case(CUT_COLUMN)).then_some(holds)).collect();
        Self { width: columns.iter().flatten().count(), columns, list_limit }
    }

    /// Whether each column, of PostgreSQL's types `kinds`, is read here: a value of any of them is.
    pub fn reads(&self, kinds: &[Kind]) -> bool {
        let read = |(holds, kind): (&Option<Holds>, &Kind)| {
            holds.is_none_or(|holds| if holds.is_json() { holds.is_read_of(kind) } else { matches!(kind, Kind::Type(_)) })
        };
        self.columns.len() == kinds.len() && self.columns.iter().zip(kinds).all(read)
    }

    /// How many columns the engine's rows have.
    pub fn columns(&self) -> usize {
        self.columns.len()
    }

    /// Asks `ask` of every node and relationship of `rows` that `held` has no number for, to be
    /// registered before the rows are written.
    pub fn unnumbered(&self, rows: &impl Cells, held: &Held, ask: &mut Ask<'_>) -> Done {
        for row in 0..rows.rows() {
            for (at, holds) in self.columns.iter().enumerate() {
                let Some(holds) = holds.filter(|holds| holds.is_json()) else { continue };
                let cell = rows.cell(at, row)?;
                if cell.is_none() {
                    continue;
                }
                let data = opened(&cell, holds)?;
                asked(&Shape::of(holds, &data)?, held, ask)?;
            }
        }
        Ok(())
    }

    /// Writes `rows` to `out`, each a message in its chunks, and where each ends to `ends`.
    pub fn write(&self, out: &mut Vec<u8>, ends: &mut Vec<usize>, rows: &impl Cells, held: &Held, form: Form) -> Done {
        for row in 0..rows.rows() {
            let start = pack::frame(out);
            pack::message(out, pack::RECORD, 1);
            pack::list(out, self.width);
            for (at, holds) in self.columns.iter().enumerate() {
                let cell = rows.cell(at, row)?;
                if self.list_limit.is_some_and(|limit| holds_list_of(&cell, limit)) {
                    return Err(Unwritten::Python);
                }
                match (holds, &*cell) {
                    (None, P::None | P::Bool(false)) => {}
                    // Python refuses a walk that was cut.
                    (None, _) => return Err(Unwritten::Python),
                    (Some(_), P::None) => pack::null(out),
                    (Some(Holds::Value { money }), cell) => value(out, cell, *money, form, 0)?,
                    (Some(Holds::Numbers), cell) => numbers(out, cell, held)?,
                    (Some(holds), cell) if holds.is_parts() => parts(out, cell, *holds, form)?,
                    (Some(holds), cell) => {
                        let data = opened(cell, *holds)?;
                        shape(out, &Shape::of(*holds, &data)?, held, form)?;
                    }
                }
            }
            pack::framed(out, start);
            ends.push(out.len());
        }
        Ok(())
    }
}

fn asked(shape: &Shape, held: &Held, ask: &mut Ask<'_>) -> Done {
    match shape {
        Shape::Node(node) => node_asked(node, held, ask),
        Shape::Edge(edge) => edge_asked(edge, held, ask),
        Shape::Path(path) => {
            path.nodes.iter().try_for_each(|node| node_asked(node, held, ask))?;
            path.edges.iter().try_for_each(|edge| edge_asked(edge, held, ask))
        }
        Shape::List(items) => items.iter().try_for_each(|item| asked(item, held, ask)),
        Shape::Null | Shape::Properties(_) | Shape::Json(_) => Ok(()),
    }
}

fn node_asked(node: &Node, held: &Held, ask: &mut Ask<'_>) -> Done {
    if !node.is_registered() || held.node(&node.identity).is_some() {
        return Ok(());
    }
    ask(false, Unnumbered { identity: &node.identity, kind: node.label()?, properties: node.properties()? })
}

fn edge_asked(edge: &Edge, held: &Held, ask: &mut Ask<'_>) -> Done {
    node_asked(&edge.start, held, ask)?;
    node_asked(&edge.end, held, ask)?;
    if held.edge(&edge.identity).is_some() {
        return Ok(());
    }
    ask(true, Unnumbered { identity: &edge.identity, kind: edge.kind()?, properties: edge.properties()? })
}

fn shape(out: &mut Vec<u8>, shape: &Shape, held: &Held, form: Form) -> Done {
    match shape {
        Shape::Null => pack::null(out),
        Shape::Node(of) => node(out, of, held, form)?,
        Shape::Edge(of) => edge(out, of, held, form)?,
        Shape::Path(of) => path(out, of, held, form)?,
        Shape::List(items) => {
            pack::list(out, items.len());
            items.iter().try_for_each(|item| self::shape(out, item, held, form))?;
        }
        Shape::Properties(of) => properties(out, *of)?,
        Shape::Json(of) => json_value(out, of, 0)?,
    }
    Ok(())
}

/// A node's number. One of an identity no node is registered by has none, which Python refuses.
fn number_of(node: &Node, held: &Held) -> Result<i64, Unwritten> {
    held.node(&node.identity).ok_or(Unwritten::Python)
}

fn node(out: &mut Vec<u8>, node: &Node, held: &Held, form: Form) -> Done {
    let number = number_of(node, held)?;
    pack::open_node(out, form, number);
    pack::labels(out, utf8(node.label()?)?);
    properties(out, node.properties()?)?;
    pack::close_node(out, form, number);
    Ok(())
}

fn edge(out: &mut Vec<u8>, edge: &Edge, held: &Held, form: Form) -> Done {
    let number = held.edge(&edge.identity).ok_or(Unwritten::Python)?;
    let of = Ends { number, start: number_of(&edge.start, held)?, end: number_of(&edge.end, held)? };
    pack::open_edge(out, form, of);
    string(out, edge.kind()?)?;
    properties(out, edge.properties()?)?;
    pack::close_edge(out, form, of);
    Ok(())
}

fn path(out: &mut Vec<u8>, path: &Path, held: &Held, form: Form) -> Done {
    if path.edges.len() > path.nodes.len() {
        return Err(Unwritten::Python);
    }
    pack::path(out);
    pack::list(out, path.nodes.len());
    path.nodes.iter().try_for_each(|of| node(out, of, held, form))?;
    pack::list(out, path.edges.len());
    for edge in &path.edges {
        let number = held.edge(&edge.identity).ok_or(Unwritten::Python)?;
        pack::open_unbound(out, form, number);
        string(out, edge.kind()?)?;
        properties(out, edge.properties()?)?;
        pack::close_unbound(out, form, number);
    }
    // One identity has one number, so two nodes of one identity are one node.
    pack::steps(out, path.edges.iter().zip(&path.nodes).map(|(edge, from)| edge.start.identity == from.identity));
    Ok(())
}

fn properties(out: &mut Vec<u8>, of: Properties) -> Done {
    if of.held().any(|(name, _)| name == b"nodes") && of.held().any(|(name, _)| name == b"edges") {
        return Err(Unwritten::Python);
    }
    pack::map(out, of.held().count());
    for (name, value) in of.held() {
        string(out, name)?;
        json_value(out, value, 0)?;
    }
    Ok(())
}

/// The ids a column holds, each its node's number (`node_numbers.numbered`).
fn numbers(out: &mut Vec<u8>, p: &P, held: &Held) -> Done {
    match p {
        P::None => pack::null(out),
        P::Int(i) => whole(out, *i)?,
        P::Str(s) => match numbered(s)? {
            Numbered::Of(identity) => pack::int(out, held.node(identity).ok_or(Unwritten::Python)?),
            Numbered::TextOf(identity) => pack::text(out, held.node(identity).ok_or(Unwritten::Python)?.to_string().as_bytes()),
            Numbered::Text(text) => string(out, text)?,
        },
        P::List(items) => {
            pack::list(out, items.len());
            items.iter().try_for_each(|item| numbers(out, item, held))?;
        }
        _ => return Err(Unwritten::Python),
    }
    Ok(())
}

/// A string's UTF-8; one with half of a character has none, which Python refuses.
fn utf8(s: &[u8]) -> Result<&[u8], Unwritten> {
    if json::has_surrogate(s) { Err(Unwritten::Python) } else { Ok(s) }
}

fn string(out: &mut Vec<u8>, s: &[u8]) -> Done {
    pack::text(out, utf8(s)?);
    Ok(())
}

/// A whole number; one past 64 bits has no form, which Python refuses.
fn whole(out: &mut Vec<u8>, i: i128) -> Done {
    pack::int(out, i64::try_from(i).map_err(|_| Unwritten::Python)?);
    Ok(())
}

/// A map Python takes for no node, relationship or path, and with no value of its own reading.
fn plain(held: &Dict) -> Done {
    let made = held.iter().any(|(name, value)| **name == *b"virtual" && matches!(value, P::Bool(true)));
    if made || (shapes::has(held, "nodes") && shapes::has(held, "edges")) {
        return Err(Unwritten::Python);
    }
    shapes::plain(held)
}

/// A value read from JSON (`json.loads`).
fn json_value(out: &mut Vec<u8>, p: &P, depth: usize) -> Done {
    if depth > shapes::MAX_DEPTH {
        return Err(Unwritten::Python);
    }
    match p {
        P::None => pack::null(out),
        P::Bool(b) => pack::boolean(out, *b),
        P::Int(i) => whole(out, *i)?,
        P::JNum(digits) => pack::float(out, digits.parse().map_err(|_| Unwritten::Python)?),
        P::Str(s) => string(out, s)?,
        P::List(items) => {
            pack::list(out, items.len());
            items.iter().try_for_each(|item| json_value(out, item, depth + 1))?;
        }
        P::Dict(held) => {
            plain(held)?;
            pack::map(out, held.len());
            for (name, value) in held {
                string(out, name)?;
                json_value(out, value, depth + 1)?;
            }
        }
        _ => return Err(Unwritten::Python),
    }
    Ok(())
}

/// A value of no graph kind, as its row's Python value is packed.
fn value(out: &mut Vec<u8>, p: &P, money: bool, form: Form, depth: usize) -> Done {
    match p {
        P::None => pack::null(out),
        P::Bool(b) => pack::boolean(out, *b),
        P::Int(i) => whole(out, *i)?,
        P::Float(f) => pack::float(out, *f),
        // A real is the number its own shortest digits say (REQ-2171).
        P::Float4(f) if f.is_finite() => pack::float(out, f.to_string().parse().expect("a number's digits")),
        P::Float4(f) => pack::float(out, (*f).into()),
        P::Str(s) => string(out, s)?,
        P::Bytes(b) => pack::bytes(out, b),
        P::Dec(d) => {
            let mut digits = Vec::new();
            text::decimal_f(&mut digits, d);
            if money {
                cents(&mut digits);
            }
            pack::text(out, &digits);
        }
        P::Uuid(_) | P::Td(_) | P::Iv(..) => said(out, |text| pywrite::py_str(text, p)),
        P::Date(days) if DAYS.contains(days) => pack::date(out, *days),
        // A date and a date time past Python's calendar, and the day's end, are their texts in a row.
        P::Date(days) => said(out, |text| text::date_json(text, *days)),
        P::InfDate(sign) => pack::date(out, if *sign > 0 { *DAYS.end() } else { *DAYS.start() }),
        P::Time(us) if (0..DAY_US).contains(us) => pack::time(out, *us, None),
        P::Time(DAY_US) => pack::text(out, b"24:00:00"),
        P::TimeTz(us, offset) => pack::time(out, *us, Some(i64::from(*offset))),
        P::Dt(at) if DAYS.contains(&text::split_days(at.local_us).0) => date_time(out, at, form)?,
        P::Dt(at) => said(out, |text| text::dt_json(text, at)),
        P::InfDt(sign, aware) => date_time(out, &text::inf_dt(*sign, *aware), form)?,
        P::List(items) if depth < shapes::MAX_DEPTH => {
            pack::list(out, items.len());
            items.iter().try_for_each(|item| value(out, item, money, form, depth + 1))?;
        }
        P::Dict(held) if depth < shapes::MAX_DEPTH => {
            plain(held)?;
            pack::map(out, held.len());
            for (name, item) in held {
                string(out, name)?;
                value(out, item, money, form, depth + 1)?;
            }
        }
        _ => return Err(Unwritten::Python),
    }
    Ok(())
}

/// The text `write` writes.
fn said(out: &mut Vec<u8>, write: impl FnOnce(&mut Vec<u8>)) {
    let mut text = Vec::new();
    write(&mut text);
    pack::text(out, &text);
}

/// Money's digits: two decimals, and more only where it holds more (`money_typing._money_digits`).
fn cents(digits: &mut Vec<u8>) {
    let point = digits.iter().position(|b| *b == b'.').unwrap_or_else(|| {
        digits.push(b'.');
        digits.len() - 1
    });
    while digits.last() == Some(&b'0') && digits.len() > point + 3 {
        digits.pop();
    }
    digits.resize(digits.len().max(point + 3), b'0');
}

fn date_time(out: &mut Vec<u8>, at: &Dt, form: Form) -> Done {
    let local = i64::try_from(at.local_us).map_err(|_| Unwritten::Python)?;
    if !DAYS.contains(&local.div_euclid(DAY_US)) {
        return Err(Unwritten::Python);
    }
    let offset = i64::from(at.offset.unwrap_or(0)) * 1_000_000;
    let zone = match at.tz {
        Tz::Naive => pack::Zone::Local,
        Tz::Py(_) => pack::Zone::Offset(offset),
        Tz::ZoneUtc => pack::Zone::Named("UTC", offset),
        Tz::Named(name) => pack::Zone::Named(name, offset),
    };
    pack::date_time(out, form, local, zone);
    Ok(())
}

/// A value from its parts.
fn parts(out: &mut Vec<u8>, p: &P, holds: Holds, form: Form) -> Done {
    let P::List(items) = p else { return Err(Unwritten::Python) };
    match (holds, &items[..]) {
        (Holds::Duration, _) => duration(out, items),
        (Holds::Durations, _) => {
            pack::list(out, items.len());
            items.iter().try_for_each(|item| if let P::List(item) = item { duration(out, item) } else { Err(Unwritten::Python) })
        }
        (Holds::Zoned, [instant, P::Str(zone)]) => {
            let zone = std::str::from_utf8(zone).map_err(|_| Unwritten::Python)?;
            zoned(out, whole_of(instant)?, zone, form)
        }
        (Holds::Point, [srid, coordinates @ ..]) => {
            let coordinate = |p: &P| match p {
                P::Float(f) => Ok(*f),
                P::Int(i) => Ok(*i as f64),
                _ => Err(Unwritten::Python),
            };
            let srid = coordinate(srid)?;
            let coordinates = coordinates.iter().map(coordinate).collect::<Result<Vec<_>, _>>()?;
            if srid.fract() != 0.0 || srid.abs() > 1e15 || !pack::point(out, srid as i64, &coordinates) {
                return Err(Unwritten::Python);
            }
            Ok(())
        }
        _ => Err(Unwritten::Python),
    }
}

fn whole_of(p: &P) -> Result<i64, Unwritten> {
    match p {
        P::Int(i) => i64::try_from(*i).ok(),
        P::Str(s) => std::str::from_utf8(s).ok().and_then(|s| s.parse().ok()),
        _ => None,
    }
    .ok_or(Unwritten::Python)
}

/// A duration; one whose parts are null is null.
fn duration(out: &mut Vec<u8>, parts: &[P]) -> Done {
    match parts {
        [P::None, ..] => pack::null(out),
        [months, days, micros] => pack::duration(out, whole_of(months)?, whole_of(days)?, whole_of(micros)?),
        _ => return Err(Unwritten::Python),
    }
    Ok(())
}

/// An instant in a zone, the zone as the statement names it: `Z`, an offset or a region
/// (`temporal.zoned_value`).
fn zoned(out: &mut Vec<u8>, instant: i64, name: &str, form: Form) -> Done {
    let (offset, tz) = match name {
        "Z" => (0, Tz::Py(0)),
        "UTC" => (0, Tz::ZoneUtc),
        _ => Zone::parse(name).map_err(|_| Unwritten::Python)?.offset_at(instant.into()),
    };
    let local_us = i128::from(instant) + i128::from(offset) * 1_000_000;
    date_time(out, &Dt { local_us, offset: Some(offset), tz }, form)
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;

    use super::*;

    const A: &str = r#"{"id":"A|1","label":"D:A","tableLabel":"T","properties":{"n":1.50,"none":null}}"#;
    const B: &str = r#"{"id":"B|2","label":"B","tableLabel":"T","properties":{}}"#;
    const A_5: &[u8] = b"\xB4N\x07\x92\x81A\x81D\xA1\x81n\xC1\x3F\xF8\0\0\0\0\0\0\x817";
    const B_5: &[u8] = b"\xB4N\x08\x91\x81B\xA0\x818";

    fn edge_of(start: &str, end: &str) -> String {
        format!(r#"{{"identity":"R:1-2","start":"A|1","end":"B|2","type":"R","properties":{{}},"startNode":{start},"endNode":{end}}}"#)
    }

    fn held(all: &[(&str, i64)]) -> Held {
        let of = |edge| -> HashMap<String, i64> {
            all.iter().filter(|(name, _)| name.contains(':') == edge).map(|(name, number)| (name.to_string(), *number)).collect()
        };
        Held::of(of(false), of(true))
    }

    fn one_of(holds: Holds, cell: P<'static>, form: Form) -> Result<Vec<u8>, Unwritten> {
        let (mut out, mut ends) = (Vec::new(), Vec::new());
        let numbers = held(&[("A|1", 7), ("B|2", 8), ("R:1-2", 9)]);
        Records::of([("x".to_string(), holds)], None).write(&mut out, &mut ends, &vec![vec![cell]], &numbers, form)?;
        assert_eq!(ends, [out.len()]);
        let body = &out[2..out.len() - 2];
        assert_eq!((usize::from(out[1]), &out[out.len() - 2..]), (body.len(), &[0, 0][..]));
        Ok(body.strip_prefix(b"\xB1\x71\x91").expect("a row of one value").to_vec())
    }

    fn drawn(holds: Holds, json: &str) -> Result<Vec<u8>, Unwritten> {
        one_of(holds, P::owned_str(json.into()), Form::V5)
    }

    #[test]
    fn a_node_is_written_by_its_number_with_the_properties_that_hold_a_value() {
        assert_eq!(drawn(Holds::Node, A).unwrap(), A_5);
        assert_eq!(drawn(Holds::Either, A).unwrap(), A_5);
        assert_eq!(drawn(Holds::Node, r#"{"id":null,"label":"A"}"#).unwrap(), b"\xC0");
        let list = format!(r#"[{A},null,{{"id":null}},[{B}]]"#);
        assert_eq!(drawn(Holds::Node, &list).unwrap(), [b"\x92", A_5, b"\x91", B_5].concat());
        let texts = P::List(vec![P::owned_str(A.into()), P::None]);
        assert_eq!(one_of(Holds::Node, texts, Form::V5).unwrap(), [b"\x91", A_5].concat());
    }

    #[test]
    fn a_relationship_names_its_ends_and_a_path_holds_them_once() {
        assert_eq!(drawn(Holds::Edge, &edge_of(A, B)).unwrap(), b"\xB8R\x09\x07\x08\x81R\xA0\x819\x817\x818");
        assert_eq!(drawn(Holds::Edge, &edge_of(A, r#"{"id":null}"#)).unwrap(), b"\xC0");
        let path = |nodes: &str| format!(r#"{{"nodes":[{nodes}],"edges":[{}]}}"#, edge_of(A, B));
        let unbound = b"\x91\xB4r\x09\x81R\xA0\x819";
        let forward = drawn(Holds::Path, &path(&format!("{A},{B}"))).unwrap();
        assert_eq!(forward, [b"\xB3P\x92", A_5, B_5, unbound, b"\x92\x01\x01"].concat());
        let back = drawn(Holds::Path, &path(&format!("{B},{A}"))).unwrap();
        assert_eq!(back, [b"\xB3P\x92", B_5, A_5, unbound, b"\x92\xFF\x01"].concat());
    }

    #[test]
    fn bolt_4_has_its_own_form_of_each() {
        let old = |holds, json: &str| one_of(holds, P::owned_str(json.into()), Form::V4).unwrap();
        assert_eq!(old(Holds::Node, B), b"\xB3N\x08\x91\x81B\xA0");
        assert_eq!(old(Holds::Edge, &edge_of(A, B)), b"\xB5R\x09\x07\x08\x81R\xA0");
        let path = format!(r#"{{"nodes":[{B},{B}],"edges":[{}]}}"#, edge_of(B, B));
        assert_eq!(old(Holds::Path, &path), b"\xB3P\x92\xB3N\x08\x91\x81B\xA0\xB3N\x08\x91\x81B\xA0\x91\xB3r\x09\x81R\xA0\x92\x01\x01");
    }

    #[test]
    fn what_has_no_number_is_asked_for_with_what_it_is_registered_by() {
        let rows = vec![vec![P::owned_str(edge_of(A, B)), P::None, P::owned_str(edge_of(A, B))]];
        let records = Records::of([("r".to_string(), Holds::Edge)], None);
        let mut found = Vec::new();
        let mut ask = |edge, of: Unnumbered| {
            found.push((edge, of.identity.to_string(), of.kind.to_vec(), of.properties.held().count()));
            Ok(())
        };
        records.unnumbered(&rows, &held(&[("B|2", 8)]), &mut ask).unwrap();
        let of_row = [(false, "A|1".to_string(), b"D:A".to_vec(), 1), (true, "R:1-2".to_string(), b"R".to_vec(), 0)];
        assert_eq!(found, [of_row.clone(), of_row].concat());
        let mut none = |_, _: Unnumbered| panic!("each has a number");
        records.unnumbered(&rows, &held(&[("A|1", 7), ("B|2", 8), ("R:1-2", 9)]), &mut none).unwrap();
    }

    #[test]
    fn a_value_is_written_as_its_row_s_python_value_is_packed() {
        let written = |p| one_of(Holds::Value { money: false }, p, Form::V5).unwrap();
        let dec = |coef: &'static str, exp| P::Dec(encoder_cells::pyval::Dec { neg: false, coef: coef.into(), exp });
        assert_eq!(written(P::Float4(1.1)), written(P::Float(1.1)));
        assert_eq!(written(dec("1500", -3)), b"\x851.500");
        for (coef, exp, digits) in [("15000", -4, "1.50"), ("12345", -4, "1.2345"), ("15", 0, "15.00"), ("0", 0, "0.00")] {
            let money = one_of(Holds::Value { money: true }, dec(coef, exp), Form::V5).unwrap();
            assert_eq!(&money[1..], digits.as_bytes());
        }
        assert_eq!(written(P::Bytes(b"ab"[..].into())), b"\xCC\x02ab");
        assert_eq!(written(P::Td(5_000_000)), b"\x870:00:05");
        assert_eq!(written(P::Date(-1)), b"\xB1D\xFF");
        assert_eq!(written(P::InfDate(1)), written(P::Date(2_932_896)));
        assert_eq!(written(P::Date(2_932_897)), b"\x8B10000-01-01");
        assert_eq!(written(P::Time(1)), b"\xB1t\xC9\x03\xE8");
        assert_eq!(written(P::Time(DAY_US)), b"\x8824:00:00");
        assert_eq!(written(P::TimeTz(1, -7200)), b"\xB2T\xC9\x03\xE8\xC9\xE3\xE0");
        let past = Dt { local_us: i128::from(DAY_US) * 2_932_897, offset: Some(3600), tz: Tz::Py(3600) };
        assert_eq!(written(P::Dt(past)), b"\xD0\x199999-12-31T23:00:00+00:00");
        assert_eq!(written(P::List(vec![P::Int(1), P::None])), b"\x92\x01\xC0");
        assert_eq!(drawn(Holds::Json, r#"{"a":[1,null,"NaN"]}"#).unwrap(), b"\xA1\x81a\x93\x01\xC0\x83NaN");
    }

    #[test]
    fn a_value_of_parts_is_the_value() {
        let parts = |holds, items| one_of(holds, P::List(items), Form::V5);
        let of = [P::Int(14), P::Int(3), P::Int(-1)];
        let written = b"\xB4E\x0E\x03\xFF\xCA\x3B\x9A\xC6\x18";
        assert_eq!(parts(Holds::Duration, of.to_vec()).unwrap(), written);
        let nothing = P::List(vec![P::None, P::None, P::None]);
        assert_eq!(parts(Holds::Durations, vec![P::List(of.to_vec()), nothing]).unwrap(), [b"\x92", &written[..], b"\xC0"].concat());
        let point = parts(Holds::Point, vec![P::Float(4326.0), P::Float(0.0), P::Float(0.0)]).unwrap();
        assert_eq!(point[..5], *b"\xB3X\xC9\x10\xE6");
        let zoned = |name| parts(Holds::Zoned, vec![P::str("0"), P::str(name)]);
        assert_eq!(zoned("Z").unwrap(), b"\xB3I\0\0\0");
        assert_eq!(zoned("UTC").unwrap(), b"\xB3i\0\0\x83UTC");
        assert_eq!(zoned("-01:00").unwrap(), b"\xB3I\0\0\xC9\xF1\xF0");
        assert_eq!(zoned("Asia/Tokyo").unwrap(), b"\xB3i\0\0\x8AAsia/Tokyo");
        assert_eq!(zoned("Nowhere"), Err(Unwritten::Python));
    }

    #[test]
    fn a_marked_identity_is_its_node_s_number() {
        let list = P::List(vec![P::str("provisa:node-number:A|1"), P::str("provisa:node-number-text:B|2"), P::None, P::str("x")]);
        assert_eq!(one_of(Holds::Numbers, list, Form::V5).unwrap(), b"\x94\x07\x818\xC0\x81x");
    }

    #[test]
    fn what_python_alone_writes_is_python_s() {
        for (holds, json) in [
            (Holds::Node, r#"{"id":"A|9","label":"A","properties":{}}"#),
            (Holds::Node, r#"{"id":"5","label":"A","properties":{}}"#),
            (Holds::Node, r#"{"id":"A|1","label":"A","properties":{"p":"\ud800"}}"#),
            (Holds::Node, r#"{"id":"A|1","label":"A","properties":{"p":9223372036854775808}}"#),
            (Holds::Node, r#"{"id":"A|1","label":"A","properties":{"nodes":[],"edges":[]}}"#),
            (Holds::Node, r#"{"id":"A|1","label":"A","labels":["A"],"virtual":true,"properties":{}}"#),
            (Holds::Json, r#"{"nodes":[],"edges":[]}"#),
            (Holds::Json, r#"{"provisa:date":"2020-01-01"}"#),
            (Holds::Json, r#"[{"id":1,"label":"A","properties":{}}]"#),
            (Holds::Path, r#"{"start":"A|1","end":"B|2","length":1}"#),
        ] {
            assert_eq!(drawn(holds, json), Err(Unwritten::Python), "{json}");
        }
        let value = |p| one_of(Holds::Value { money: false }, p, Form::V5);
        for p in [P::Time(DAY_US + 1), P::Int(1 << 63), P::Tuple(vec![]), P::Mdn(1, 2, 3)] {
            assert_eq!(value(p.clone()), Err(Unwritten::Python), "{p:?}");
        }
        assert_eq!(one_of(Holds::Numbers, P::str("provisa:node-number:A|9"), Form::V5), Err(Unwritten::Python));
    }

    #[test]
    fn the_column_that_says_a_walk_was_cut_and_a_list_that_may_be_are_no_answer_s() {
        let value = Holds::Value { money: false };
        let write = |cut, list_limit| {
            let records = Records::of([("n".to_string(), value), ("__CUT".to_string(), value)], list_limit);
            let mut out = Vec::new();
            let rows = vec![vec![P::List(vec![P::Int(1)])], vec![P::Bool(cut)]];
            records.write(&mut out, &mut Vec::new(), &rows, &Held::default(), Form::V5).map(|()| out)
        };
        assert_eq!(write(false, None).unwrap(), b"\0\x05\xB1\x71\x91\x91\x01\0\0");
        assert_eq!(write(true, None), Err(Unwritten::Python));
        assert_eq!(write(false, Some(1)), Err(Unwritten::Python));
    }
}
