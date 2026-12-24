//! REQ-2404: the rows of a Cypher read as `POST /data/cypher` answers them, written from the results
//! the compiled execute takes: a node, a relationship, a path or a list of them from the JSON the
//! statement built of it (gql/assembler.py, `assemble_rows` and `to_serializable`), each under the
//! number it is registered by (REQ-394), and any other value as openCypher writes it
//! (gql/temporal.py, `cypher_text`).
//!
//! What this does not write in Python's words, byte for byte, it does not write: the whole answer is
//! Python's then (`Unwritten::Python`), a refusal and its wording with it. None of it has been sent.

use std::borrow::Cow;
use std::collections::HashMap;
use std::sync::{PoisonError, RwLock};

use crate::convert::{convert, number};
use crate::fmt;
use crate::json::{self, Floats};
use crate::kept::Unwritten;
use crate::pyval::{Dt, Tz, P};
use crate::pywrite;
use crate::rows::Kind;
use crate::text;

/// What marks an identity the statement returns as one to answer as its node's number, and as that
/// number's text (graph_analytics/node_numbers.py).
const MARK: &[u8] = b"provisa:node-number:";
const TEXT_MARK: &[u8] = b"provisa:node-number-text:";
/// The column that says a walk with no upper bound was cut (gql/translator_types.py).
const CUT_COLUMN: &str = "__cut";
/// Deeper than this a value is Python's, which refuses one past its own limit.
const MAX_DEPTH: usize = 200;

/// The types whose values are written here, by oid: bool, bytea, int8, int2, int4, text, float4,
/// float8, money, bpchar, varchar, date, time, timestamp, timestamptz, interval, numeric, uuid.
const WRITTEN: [i64; 18] = [16, 17, 20, 21, 23, 25, 700, 701, 790, 1042, 1043, 1082, 1083, 1114, 1184, 1186, 1700, 2950];
/// Those a node, a relationship or a path comes in: JSON, or its text.
const JSON: [i64; 3] = [25, 114, 3802];
/// Those whose NaN and infinities come as their text: money, numeric.
const DECIMAL: [i64; 2] = [790, 1700];

type Dict<'a> = [(Cow<'a, [u8]>, P<'a>)];
type Done = Result<(), Unwritten>;

/// The numbers nodes and relationships are registered by, each by its identity in the statement's
/// words. An identity has one number for good (REQ-394), so what is held is never out of date; one
/// not held is Python's to register.
#[derive(Default)]
pub struct Numbers(RwLock<Held>);

#[derive(Default)]
struct Held {
    nodes: HashMap<Box<str>, i64>,
    edges: HashMap<Box<str>, i64>,
}

/// The most of each held. Past it they are learned again.
const MOST: usize = 100_000;

impl Numbers {
    pub fn learn(&self, nodes: HashMap<String, i64>, edges: HashMap<String, i64>) {
        let mut held = self.0.write().unwrap_or_else(PoisonError::into_inner);
        for (all, new) in [(0, nodes), (1, edges)] {
            let held = if all == 0 { &mut held.nodes } else { &mut held.edges };
            if new.len() > MOST {
                continue;
            }
            if held.len() + new.len() > MOST {
                held.clear();
            }
            held.extend(new.into_iter().map(|(identity, number)| (identity.into(), number)));
        }
    }
}

/// What a column of the rows holds.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Holds {
    /// A value; money is the number of its digits whatever form a decimal has.
    Value { money: bool },
    /// Nodes' numbers, each as the identity it is of.
    Numbers,
    Node,
    Edge,
    Path,
    /// A node or a relationship, as its JSON says.
    Either,
    /// A value read from its JSON: a list's or a map's.
    Json,
    /// The properties that hold a value, of a node or a relationship.
    Properties,
}

impl Holds {
    pub fn named(name: &str) -> Option<Self> {
        Some(match name {
            "value" => Self::Value { money: false },
            "money" => Self::Value { money: true },
            "numbers" => Self::Numbers,
            "node" => Self::Node,
            "edge" => Self::Edge,
            "path" => Self::Path,
            "either" => Self::Either,
            "json" => Self::Json,
            "properties" => Self::Properties,
            _ => return None,
        })
    }

    pub fn is_json(self) -> bool {
        !matches!(self, Self::Value { .. } | Self::Numbers)
    }
}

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
            let Kind::Type(kind) = kind else { return None };
            let of = if holds.is_json() { &JSON[..] } else { &WRITTEN[..] };
            if !of.contains(&kind.abs()) {
                return None;
            }
            let mut open = Vec::new();
            fmt::write_str(&mut open, name.as_bytes());
            open.push(b':');
            let open = (!name.eq_ignore_ascii_case(CUT_COLUMN)).then(|| open.into());
            Some(Column { open, holds, decimal: DECIMAL.contains(&kind.abs()) })
        };
        Some(Self { columns: columns.into_iter().zip(read).map(column).collect::<Option<_>>()?, exact, list_limit })
    }

    /// Writes the `count` rows of `cells`, each column's, after a comma each when `more`.
    pub(crate) fn write(&self, out: &mut Vec<u8>, cells: &[Vec<P>], count: usize, mut more: bool, numbers: &Numbers) -> Done {
        let held = numbers.0.read().unwrap_or_else(PoisonError::into_inner);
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
                let read;
                let data = match cell {
                    P::Str(text) => {
                        read = parsed(text)?;
                        &read
                    }
                    list @ P::List(_) if matches!(holds, Holds::Node | Holds::Edge) => list,
                    _ => return Err(Unwritten::Python),
                };
                let drawn = match (holds, data) {
                    (Holds::Json, value) => return json_value(out, value, 0),
                    (Holds::Properties, P::Dict(held)) => return properties(out, held),
                    (Holds::Node | Holds::Edge, P::List(items)) => return elements(out, items, holds, held, 0),
                    (Holds::Node, P::Dict(data)) => node(out, data, held)?,
                    (Holds::Edge, P::Dict(data)) => edge(out, data, held)?,
                    (Holds::Path, P::Dict(data)) => path(out, data, held)?,
                    (Holds::Either, P::Dict(data)) => {
                        let is_edge = has(data, "type") && ["identity", "startNode", "start_node"].iter().any(|k| has(data, k));
                        if is_edge { edge(out, data, held)? } else { node(out, data, held)? }
                    }
                    _ => return Err(Unwritten::Python),
                };
                if !drawn {
                    out.extend_from_slice(b"null");
                }
                Ok(())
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

/// Whether `cell` holds a list of exactly `n` entries, at any depth (`list_cap.at_ceiling`).
fn holds_list_of(cell: &P, n: usize) -> bool {
    match cell {
        P::Str(s) => matches!(s.first(), Some(b'[' | b'{')) && s.len() > 2 * n && json::holds_list_of(s, n),
        P::List(items) => items.len() == n || items.iter().any(|item| holds_list_of(item, n)),
        _ => false,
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
        (Some(0), Tz::Py(0)) => out.push(b'Z'),
        _ => return Err(Unwritten::Python),
    }
    out.push(b'"');
    Ok(())
}

/// The ids a column holds, each its node's number (`node_numbers.numbered`).
fn numbers(out: &mut Vec<u8>, p: &P, held: &Held) -> Done {
    let number = |identity: &[u8]| {
        let identity = std::str::from_utf8(identity).map_err(|_| Unwritten::Python)?;
        held.nodes.get(identity).copied().ok_or(Unwritten::Python)
    };
    match p {
        P::None => out.extend_from_slice(b"null"),
        P::Int(i) => fmt::write_int(out, *i),
        P::Str(s) => match (s.strip_prefix(MARK), s.strip_prefix(TEXT_MARK)) {
            (Some(identity), _) => fmt::write_int(out, number(identity)?.into()),
            (_, Some(identity)) => out.extend_from_slice(format!("\"{}\"", number(identity)?).as_bytes()),
            _ => string(out, s)?,
        },
        P::List(items) => {
            out.push(b'[');
            for (at, item) in items.iter().enumerate() {
                if at > 0 {
                    out.push(b',');
                }
                numbers(out, item, held)?;
            }
            out.push(b']');
        }
        _ => return Err(Unwritten::Python),
    }
    Ok(())
}

fn parsed(text: &[u8]) -> Result<P<'_>, Unwritten> {
    json::parse(text, Floats::JsonNumber).map_err(|_| Unwritten::Python)
}

fn get<'p, 'a>(data: &'p Dict<'a>, name: &str) -> Option<&'p P<'a>> {
    data.iter().find(|(held, _)| **held == *name.as_bytes()).map(|(_, value)| value)
}

fn has(data: &Dict, name: &str) -> bool {
    get(data, name).is_some()
}

/// An identity as Python's `str()` of it.
fn identity<'p>(p: &'p P) -> Result<Cow<'p, str>, Unwritten> {
    match p {
        P::Str(s) => Ok(Cow::Borrowed(std::str::from_utf8(s).map_err(|_| Unwritten::Python)?)),
        P::Int(i) => Ok(Cow::Owned(i.to_string())),
        _ => Err(Unwritten::Python),
    }
}

/// A text of a node or a relationship; one it does not have is empty.
fn said<'p>(data: &'p Dict, name: &str) -> Result<&'p [u8], Unwritten> {
    match get(data, name) {
        None => Ok(b""),
        Some(P::Str(s)) => Ok(s),
        Some(_) => Err(Unwritten::Python),
    }
}

/// What a node and a relationship are of beside their properties.
const OF_NODE: [&[u8]; 4] = [b"id", b"label", b"tableLabel", b"properties"];
const OF_EDGE: [&[u8]; 9] =
    [b"id", b"identity", b"type", b"start", b"end", b"startNode", b"endNode", b"properties", b"junctionTable"];

/// The properties of a node or a relationship; one that says none has those it holds beside `own`,
/// and of any such Python writes them.
fn properties_of<'p, 'a>(data: &'p Dict<'a>, own: &[&[u8]]) -> Result<&'p Dict<'a>, Unwritten> {
    match get(data, "properties") {
        Some(P::Dict(held)) => Ok(held),
        None | Some(P::None) if data.iter().all(|(name, _)| own.contains(&&**name)) => Ok(&[]),
        _ => Err(Unwritten::Python),
    }
}

struct Node<'p, 'a> {
    identity: Cow<'p, str>,
    data: &'p Dict<'a>,
}

impl<'p, 'a> Node<'p, 'a> {
    /// None for one whose key is null: an OPTIONAL MATCH that matched nothing.
    fn of(data: &'p Dict<'a>) -> Result<Option<Self>, Unwritten> {
        match get(data, "id") {
            None | Some(P::None) => Ok(None),
            Some(id) => Ok(Some(Self { identity: identity(id)?, data })),
        }
    }

    /// Its number, or its identity where that names no registered node.
    fn id(&self, out: &mut Vec<u8>, held: &Held) -> Done {
        if !self.identity.contains('|') {
            return string(out, self.identity.as_bytes());
        }
        fmt::write_int(out, held.nodes.get(&*self.identity).copied().ok_or(Unwritten::Python)?.into());
        Ok(())
    }

    fn write(&self, out: &mut Vec<u8>, held: &Held) -> Done {
        out.extend_from_slice(b"{\"id\":");
        self.id(out, held)?;
        out.extend_from_slice(b",\"label\":");
        string(out, said(self.data, "label")?)?;
        out.extend_from_slice(b",\"tableLabel\":");
        string(out, said(self.data, "tableLabel")?)?;
        out.extend_from_slice(b",\"properties\":");
        properties(out, properties_of(self.data, &OF_NODE)?)?;
        out.push(b'}');
        Ok(())
    }
}

/// Writes a node, or nothing for a null one: whether it wrote one.
fn node(out: &mut Vec<u8>, data: &Dict, held: &Held) -> Result<bool, Unwritten> {
    let Some(node) = Node::of(data)? else { return Ok(false) };
    node.write(out, held)?;
    Ok(true)
}

/// One end of a relationship: its node, None for a null one.
fn end<'p, 'a>(data: &'p Dict<'a>, name: &str, id: &str) -> Result<Option<Node<'p, 'a>>, Unwritten> {
    match (get(data, name), get(data, id)) {
        (Some(P::Dict(node)), _) if !node.is_empty() => Node::of(node),
        (None | Some(P::None), None | Some(P::None)) => Ok(None),
        _ => Err(Unwritten::Python),
    }
}

/// Writes a relationship, or nothing for one with a null end: whether it wrote one.
fn edge(out: &mut Vec<u8>, data: &Dict, held: &Held) -> Result<bool, Unwritten> {
    // An end named the other way is Python's to read.
    if has(data, "start_node") || has(data, "end_node") {
        return Err(Unwritten::Python);
    }
    let (start, end) = (end(data, "startNode", "start")?, end(data, "endNode", "end")?);
    let (Some(start), Some(end)) = (start, end) else { return Ok(false) };
    // One of an untyped hop is identified by its `id` (gql/translator_union.py).
    let own = identity(get(data, "identity").or_else(|| get(data, "id")).ok_or(Unwritten::Python)?)?;
    out.extend_from_slice(b"{\"identity\":");
    fmt::write_int(out, held.edges.get(&*own).copied().ok_or(Unwritten::Python)?.into());
    out.extend_from_slice(b",\"start\":");
    start.id(out, held)?;
    out.extend_from_slice(b",\"end\":");
    end.id(out, held)?;
    out.extend_from_slice(b",\"type\":");
    string(out, said(data, "type")?)?;
    out.extend_from_slice(b",\"properties\":");
    properties(out, properties_of(data, &OF_EDGE)?)?;
    out.extend_from_slice(b",\"startNode\":");
    start.write(out, held)?;
    out.extend_from_slice(b",\"endNode\":");
    end.write(out, held)?;
    if !matches!(get(data, "junctionTable"), None | Some(P::None)) {
        out.extend_from_slice(b",\"junctionTable\":");
        string(out, said(data, "junctionTable")?)?;
    }
    out.push(b'}');
    Ok(true)
}

/// Writes a path, or nothing for one through a null node or relationship: whether it wrote one.
fn path(out: &mut Vec<u8>, data: &Dict, held: &Held) -> Result<bool, Unwritten> {
    let from = out.len();
    let (Some(P::List(nodes)), Some(P::List(edges))) = (get(data, "nodes"), get(data, "edges")) else {
        return Err(Unwritten::Python);
    };
    let mut drawn = true;
    out.extend_from_slice(b"{\"nodes\":[");
    for (at, item) in nodes.iter().enumerate() {
        if at > 0 {
            out.push(b',');
        }
        let P::Dict(item) = item else { return Err(Unwritten::Python) };
        drawn &= node(out, item, held)?;
    }
    out.extend_from_slice(b"],\"edges\":[");
    for (at, item) in edges.iter().enumerate() {
        if at > 0 {
            out.push(b',');
        }
        let P::Dict(item) = item else { return Err(Unwritten::Python) };
        drawn &= edge(out, item, held)?;
    }
    out.extend_from_slice(b"]}");
    if !drawn {
        out.truncate(from);
    }
    Ok(drawn)
}

/// A list of nodes or of relationships, each its JSON, read or its text: a null one left out, and a
/// list in it a list of them in turn (`assembler._elements`).
fn elements(out: &mut Vec<u8>, items: &[P], holds: Holds, held: &Held, depth: usize) -> Done {
    if depth > MAX_DEPTH {
        return Err(Unwritten::Python);
    }
    out.push(b'[');
    let mut first = true;
    for item in items {
        let read;
        let item = match item {
            P::Str(text) => {
                read = parsed(text)?;
                &read
            }
            item => item,
        };
        let from = out.len();
        if !first {
            out.push(b',');
        }
        let drawn = match item {
            P::List(items) => {
                elements(out, items, holds, held, depth + 1)?;
                true
            }
            P::Dict(data) if holds == Holds::Node => node(out, data, held)?,
            P::Dict(data) => edge(out, data, held)?,
            _ => false,
        };
        if drawn {
            first = false;
        } else {
            out.truncate(from);
        }
    }
    out.push(b']');
    Ok(())
}

/// The properties that hold a value.
fn properties(out: &mut Vec<u8>, held: &Dict) -> Done {
    registered(held)?;
    out.push(b'{');
    let mut first = true;
    for (name, value) in held.iter().filter(|(_, value)| !value.is_none()) {
        if !first {
            out.push(b',');
        }
        first = false;
        string(out, name)?;
        out.push(b':');
        json_value(out, value, 0)?;
    }
    out.push(b'}');
    Ok(())
}

/// Refuses a map Python would take for a node or a relationship of the answer, and register.
fn registered(held: &Dict) -> Done {
    let all = |names: &[&str]| names.iter().all(|name| has(held, name));
    if all(&["id", "label", "properties"]) || all(&["identity", "type"]) {
        return Err(Unwritten::Python);
    }
    Ok(())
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
            for (at, item) in items.iter().enumerate() {
                if at > 0 {
                    out.push(b',');
                }
                json_value(out, item, depth + 1)?;
            }
            out.push(b']');
        }
        P::Dict(held) => {
            registered(held)?;
            out.push(b'{');
            for (at, (name, value)) in held.iter().enumerate() {
                if at > 0 {
                    out.push(b',');
                }
                string(out, name)?;
                out.push(b':');
                json_value(out, value, depth + 1)?;
            }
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
