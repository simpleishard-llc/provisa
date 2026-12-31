//! REQ-2404, REQ-2194: the graph shapes a Cypher read's cells hold, read for every encoder that
//! writes them: a node, a relationship, a path or a list of them from the JSON the statement built
//! of it (gql/assembler.py, `assemble_rows` and `to_serializable`), each under the number it is
//! registered by (REQ-394). The JSON encoder (json/graph.rs) and the PackStream encoder
//! (packstream) each write what is read here in their own form.
//!
//! What is not certain to be read as Python reads it is not read: the answer is Python's then
//! (`Unwritten::Python`), a refusal and its wording with it.

use std::borrow::Cow;
use std::collections::HashMap;
use std::sync::{PoisonError, RwLock, RwLockReadGuard};

use crate::json::{self, Floats};
use crate::pyval::{Error, P};
use crate::rows::Kind;

/// What marks an identity the statement returns as one to answer as its node's number, and as that
/// number's text (graph_analytics/node_numbers.py).
const MARK: &[u8] = b"provisa:node-number:";
const TEXT_MARK: &[u8] = b"provisa:node-number-text:";
/// What a key of a map the client gave starts with, one that says how its value is read
/// (gql/given_maps.py).
const GIVEN: &[u8] = b"provisa:";
/// Deeper than this a value is Python's, which refuses one past its own limit.
pub const MAX_DEPTH: usize = 200;

/// The types whose values are read here, by oid: bool, bytea, int8, int2, int4, text, float4,
/// float8, money, bpchar, varchar, date, time, timestamp, timestamptz, interval, numeric, uuid.
const VALUES: [i64; 18] = [16, 17, 20, 21, 23, 25, 700, 701, 790, 1042, 1043, 1082, 1083, 1114, 1184, 1186, 1700, 2950];
/// Those a node, a relationship or a path comes in: JSON, or its text.
const JSON: [i64; 3] = [25, 114, 3802];

pub type Dict<'a> = [(Cow<'a, [u8]>, P<'a>)];

/// Why rows were not written.
#[derive(Debug, PartialEq, Eq)]
pub enum Unwritten {
    /// The result is not as the plan's own was: nothing of these rows is written.
    Python,
    /// Python refuses them too, in these words.
    Refused(String),
}

impl From<Error> for Unwritten {
    fn from(e: Error) -> Self {
        Self::Refused(match e {
            Error::Value(said) | Error::ResponseRefused(said) | Error::ValueRefused(_, said) => said,
            Error::ODataRefused(_, _, said) => said,
        })
    }
}

/// The numbers nodes and relationships are registered by, each by its identity in the statement's
/// words. An identity has one number for good (REQ-394), so what is held is never out of date; one
/// not held is Python's to register.
#[derive(Default)]
pub struct Numbers(RwLock<Held>);

#[derive(Default)]
pub struct Held {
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

    /// Those held now, for as long as rows are written by them.
    pub fn held(&self) -> RwLockReadGuard<'_, Held> {
        self.0.read().unwrap_or_else(PoisonError::into_inner)
    }
}

impl Held {
    /// These numbers and no others, however many: one answer's.
    pub fn of(nodes: HashMap<String, i64>, edges: HashMap<String, i64>) -> Self {
        let boxed = |all: HashMap<String, i64>| all.into_iter().map(|(identity, number)| (identity.into(), number)).collect();
        Self { nodes: boxed(nodes), edges: boxed(edges) }
    }

    pub fn node(&self, identity: &str) -> Option<i64> {
        self.nodes.get(identity).copied()
    }

    pub fn edge(&self, identity: &str) -> Option<i64> {
        self.edges.get(identity).copied()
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
    /// A node, a relationship or a path, as its JSON says.
    Either,
    /// A value read from its JSON: a list's or a map's.
    Json,
    /// The properties that hold a value, of a node or a relationship.
    Properties,
    /// A duration, as its months, days and microseconds.
    Duration,
    /// A list of durations.
    Durations,
    /// A date time in a zone, as its microseconds of UTC and the zone.
    Zoned,
    /// A point, as its reference system and coordinates.
    Point,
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
            "duration" => Self::Duration,
            "durations" => Self::Durations,
            "zoned" => Self::Zoned,
            "point" => Self::Point,
            _ => return None,
        })
    }

    pub fn is_json(self) -> bool {
        !matches!(self, Self::Value { .. } | Self::Numbers) && !self.is_parts()
    }

    /// Whether it is the parts of a value only Bolt has a form for.
    pub fn is_parts(self) -> bool {
        matches!(self, Self::Duration | Self::Durations | Self::Zoned | Self::Point)
    }

    /// Whether a column that holds this is read here when it is of the type `kind`.
    pub fn is_read_of(self, kind: &Kind) -> bool {
        let Kind::Type(kind) = kind else { return false };
        let of = if self.is_json() { &JSON[..] } else { &VALUES[..] };
        of.contains(&kind.abs())
    }
}

/// Whether `cell` holds a list of exactly `n` entries, at any depth (`list_cap.at_ceiling`).
pub fn holds_list_of(cell: &P, n: usize) -> bool {
    match cell {
        P::Str(s) => matches!(s.first(), Some(b'[' | b'{')) && s.len() > 2 * n && json::holds_list_of(s, n),
        P::List(items) => items.len() == n || items.iter().any(|item| holds_list_of(item, n)),
        _ => false,
    }
}

/// An id a column of `Holds::Numbers` holds.
pub enum Numbered<'p> {
    /// Its node's identity, for the node's number.
    Of(&'p str),
    /// Its node's identity, for the text of the node's number.
    TextOf(&'p str),
    /// A text that names no node.
    Text(&'p [u8]),
}

/// What the text of a column of `Holds::Numbers` says (`node_numbers.numbered`).
pub fn numbered(text: &[u8]) -> Result<Numbered<'_>, Unwritten> {
    let identity = |of| std::str::from_utf8(of).map_err(|_| Unwritten::Python);
    Ok(match (text.strip_prefix(MARK), text.strip_prefix(TEXT_MARK)) {
        (Some(of), _) => Numbered::Of(identity(of)?),
        (_, Some(of)) => Numbered::TextOf(identity(of)?),
        _ => Numbered::Text(text),
    })
}

/// The value of a cell of a column that holds JSON (`Holds::is_json`), read from its text; a list
/// the source gave as a list of values, each its text or read, with each of those read.
pub fn opened<'p>(cell: &'p P<'p>, holds: Holds) -> Result<Cow<'p, P<'p>>, Unwritten> {
    let elements = matches!(holds, Holds::Node | Holds::Edge);
    let read = match cell {
        P::Str(text) => Cow::Owned(parsed(text)?),
        list @ P::List(_) if elements => Cow::Borrowed(list),
        _ => return Err(Unwritten::Python),
    };
    if !elements {
        return Ok(read);
    }
    Ok(match read {
        Cow::Owned(P::List(items)) => Cow::Owned(P::List(texts_read(items, 0)?)),
        Cow::Borrowed(P::List(items)) => Cow::Owned(P::List(texts_read(items.clone(), 0)?)),
        read => read,
    })
}

fn texts_read(items: Vec<P<'_>>, depth: usize) -> Result<Vec<P<'_>>, Unwritten> {
    if depth > MAX_DEPTH {
        return Err(Unwritten::Python);
    }
    let read = |item| {
        let item = if let P::Str(text) = &item { parsed(text)?.into_owned() } else { item };
        Ok(if let P::List(items) = item { P::List(texts_read(items, depth + 1)?) } else { item })
    };
    items.into_iter().map(read).collect()
}

fn parsed(text: &[u8]) -> Result<P<'_>, Unwritten> {
    json::parse(text, Floats::JsonNumber).map_err(|_| Unwritten::Python)
}

fn get<'p, 'a>(data: &'p Dict<'a>, name: &str) -> Option<&'p P<'a>> {
    data.iter().find(|(held, _)| **held == *name.as_bytes()).map(|(_, value)| value)
}

pub fn has(data: &Dict, name: &str) -> bool {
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
/// and of any such Python writes them. One a statement made (gql/virtual.py) is Python's.
fn properties_of<'p, 'a>(data: &'p Dict<'a>, own: &[&[u8]]) -> Result<Properties<'p, 'a>, Unwritten> {
    if matches!(get(data, "virtual"), Some(P::Bool(true))) {
        return Err(Unwritten::Python);
    }
    match get(data, "properties") {
        Some(P::Dict(held)) => properties(held),
        None | Some(P::None) if data.iter().all(|(name, _)| own.contains(&&**name)) => Ok(Properties(&[])),
        _ => Err(Unwritten::Python),
    }
}

/// A node's or a relationship's properties.
#[derive(Clone, Copy)]
pub struct Properties<'p, 'a>(&'p Dict<'a>);

impl<'p, 'a> Properties<'p, 'a> {
    /// Those that hold a value.
    pub fn held(self) -> impl Iterator<Item = (&'p [u8], &'p P<'a>)> + Clone {
        self.0.iter().filter(|(_, value)| !value.is_none()).map(|(name, value)| (&**name, value))
    }
}

/// The properties a map holds; refused as `plain` refuses one.
pub fn properties<'p, 'a>(held: &'p Dict<'a>) -> Result<Properties<'p, 'a>, Unwritten> {
    plain(held)?;
    Ok(Properties(held))
}

/// Refuses a map Python would take for a node or a relationship of the answer, and register, and
/// one with a value the client gave marked with how it is read.
pub fn plain(held: &Dict) -> Result<(), Unwritten> {
    let all = |names: &[&str]| names.iter().all(|name| has(held, name));
    let given = held.iter().any(|(name, _)| name.starts_with(GIVEN));
    if given || all(&["id", "label", "properties"]) || all(&["identity", "type"]) {
        return Err(Unwritten::Python);
    }
    Ok(())
}

/// A node with an identity.
pub struct Node<'p, 'a> {
    pub identity: Cow<'p, str>,
    data: &'p Dict<'a>,
}

impl<'p, 'a> Node<'p, 'a> {
    /// None for one whose key is null: an OPTIONAL MATCH that matched nothing.
    pub fn of(data: &'p Dict<'a>) -> Result<Option<Self>, Unwritten> {
        match get(data, "id") {
            None | Some(P::None) => Ok(None),
            Some(id) => Ok(Some(Self { identity: identity(id)?, data })),
        }
    }

    /// Whether its identity is one a node is registered by.
    pub fn is_registered(&self) -> bool {
        self.identity.contains('|')
    }

    pub fn label(&self) -> Result<&'p [u8], Unwritten> {
        said(self.data, "label")
    }

    pub fn table_label(&self) -> Result<&'p [u8], Unwritten> {
        said(self.data, "tableLabel")
    }

    pub fn properties(&self) -> Result<Properties<'p, 'a>, Unwritten> {
        properties_of(self.data, &OF_NODE)
    }
}

/// One end of a relationship: its node, None for a null one.
fn end<'p, 'a>(data: &'p Dict<'a>, name: &str, id: &str) -> Result<Option<Node<'p, 'a>>, Unwritten> {
    match (get(data, name), get(data, id)) {
        (Some(P::Dict(node)), _) if !node.is_empty() => Node::of(node),
        (None | Some(P::None), None | Some(P::None)) => Ok(None),
        _ => Err(Unwritten::Python),
    }
}

/// A relationship between two nodes.
pub struct Edge<'p, 'a> {
    pub identity: Cow<'p, str>,
    pub start: Node<'p, 'a>,
    pub end: Node<'p, 'a>,
    data: &'p Dict<'a>,
}

impl<'p, 'a> Edge<'p, 'a> {
    /// None for one with a null end.
    pub fn of(data: &'p Dict<'a>) -> Result<Option<Self>, Unwritten> {
        // An end named the other way is Python's to read.
        if has(data, "start_node") || has(data, "end_node") {
            return Err(Unwritten::Python);
        }
        let (start, end) = (end(data, "startNode", "start")?, end(data, "endNode", "end")?);
        let (Some(start), Some(end)) = (start, end) else { return Ok(None) };
        // One of an untyped hop is identified by its `id` (gql/translator_union.py).
        let own = identity(get(data, "identity").or_else(|| get(data, "id")).ok_or(Unwritten::Python)?)?;
        Ok(Some(Self { identity: own, start, end, data }))
    }

    /// Its type.
    pub fn kind(&self) -> Result<&'p [u8], Unwritten> {
        said(self.data, "type")
    }

    pub fn properties(&self) -> Result<Properties<'p, 'a>, Unwritten> {
        properties_of(self.data, &OF_EDGE)
    }

    /// The junction table its properties were read from.
    pub fn junction_table(&self) -> Result<Option<&'p [u8]>, Unwritten> {
        match get(self.data, "junctionTable") {
            None | Some(P::None) => Ok(None),
            Some(_) => said(self.data, "junctionTable").map(Some),
        }
    }
}

pub struct Path<'p, 'a> {
    pub nodes: Vec<Node<'p, 'a>>,
    pub edges: Vec<Edge<'p, 'a>>,
}

impl<'p, 'a> Path<'p, 'a> {
    /// None for one through a null node or relationship.
    pub fn of(data: &'p Dict<'a>) -> Result<Option<Self>, Unwritten> {
        let (Some(P::List(nodes)), Some(P::List(edges))) = (get(data, "nodes"), get(data, "edges")) else {
            return Err(Unwritten::Python);
        };
        let nodes: Option<Vec<_>> = all(nodes, Node::of)?;
        let edges: Option<Vec<_>> = all(edges, Edge::of)?;
        Ok(nodes.zip(edges).map(|(nodes, edges)| Self { nodes, edges }))
    }
}

/// Each of `items` read by `of`; None when one of them is null.
fn all<'p, 'a, T>(
    items: &'p [P<'a>],
    of: impl Fn(&'p Dict<'a>) -> Result<Option<T>, Unwritten>,
) -> Result<Option<Vec<T>>, Unwritten> {
    let read = |item: &'p P<'a>| if let P::Dict(item) = item { of(item) } else { Err(Unwritten::Python) };
    items.iter().map(read).collect::<Result<Vec<_>, _>>().map(|read| read.into_iter().collect())
}

/// What a cell of a column that holds JSON is.
pub enum Shape<'p, 'a> {
    /// A node, a relationship or a path that is null.
    Null,
    Node(Node<'p, 'a>),
    Edge(Edge<'p, 'a>),
    Path(Path<'p, 'a>),
    /// Nodes or relationships, or lists of them, none of them null.
    List(Vec<Shape<'p, 'a>>),
    Properties(Properties<'p, 'a>),
    Json(&'p P<'a>),
}

impl<'p, 'a> Shape<'p, 'a> {
    /// The shape of `data`, a cell `opened`.
    pub fn of(holds: Holds, data: &'p P<'a>) -> Result<Self, Unwritten> {
        Ok(match (holds, data) {
            (Holds::Json, value) => Self::Json(value),
            (Holds::Properties, P::Dict(held)) => Self::Properties(properties(held)?),
            (Holds::Node | Holds::Edge, P::List(items)) => Self::elements(items, holds)?,
            (Holds::Node, P::Dict(data)) => Self::node(data)?,
            (Holds::Edge, P::Dict(data)) => Self::edge(data)?,
            (Holds::Path, P::Dict(data)) => Path::of(data)?.map_or(Self::Null, Self::Path),
            (Holds::Either, P::Dict(data)) => {
                if has(data, "type") && ["identity", "startNode", "start_node"].iter().any(|k| has(data, k)) {
                    Self::edge(data)?
                } else if !has(data, "label") && (has(data, "nodes") || has(data, "start")) {
                    Path::of(data)?.map_or(Self::Null, Self::Path)
                } else {
                    Self::node(data)?
                }
            }
            _ => return Err(Unwritten::Python),
        })
    }

    fn node(data: &'p Dict<'a>) -> Result<Self, Unwritten> {
        Ok(Node::of(data)?.map_or(Self::Null, Self::Node))
    }

    fn edge(data: &'p Dict<'a>) -> Result<Self, Unwritten> {
        Ok(Edge::of(data)?.map_or(Self::Null, Self::Edge))
    }

    /// A list of nodes or of relationships: a null one left out, as anything that is neither, and a
    /// list in it a list of them in turn (`assembler._elements`).
    fn elements(items: &'p [P<'a>], holds: Holds) -> Result<Self, Unwritten> {
        let mut read = Vec::with_capacity(items.len());
        for item in items {
            match item {
                P::List(items) => read.push(Self::elements(items, holds)?),
                P::Dict(data) => {
                    let element = if holds == Holds::Node { Self::node(data)? } else { Self::edge(data)? };
                    if !matches!(element, Self::Null) {
                        read.push(element);
                    }
                }
                _ => {}
            }
        }
        Ok(Self::List(read))
    }
}
