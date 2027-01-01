//! `serialize_rows` and `serialize_aggregate`: flat JOIN rows nested into GraphQL objects, kept as
//! a tree of Python-like dicts and lists until it is written.

use std::borrow::Cow;
use std::collections::HashMap;
use std::hash::BuildHasher;

use arrow::array::RecordBatch;

use crate::convert::{column_value, Mode};
use crate::fmt;
use crate::pyval::{err, Error, Reader, Res, P};
use crate::pywrite::{self, Keyer, MAX_DEPTH};

// ---------------------------------------------------------------- the selection plan

/// A column saying which row its object is built of (REQ-2405, `ColumnRef.row_id`): carried by the
/// statement, never in the answer. Null where the object has no row.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum RowId {
    /// The row's own number: the statement's rows may repeat the object, equal numbers are one.
    Number,
    /// No row of the object is repeated: each of the statement's rows is another object.
    Row,
}

/// One column of the compiled query: `ColumnRef`'s field_name, nested_in, cardinality, is_agg,
/// and how its value is written (json / json_text, integer).
#[derive(Clone)]
pub struct Col {
    pub field: String,
    pub nested_in: Option<String>,
    pub one_to_many: bool,
    pub is_agg: bool,
    pub mode: Mode,
    pub row_id: Option<RowId>,
}

/// A dict built from columns, `{col.field_name: value ...}`: each distinct name at its first
/// column's position, holding its last column's value.
type Fields = Vec<(u32, usize)>;

pub struct Path {
    /// The path as the columns name it (`nested_in`).
    pub name: String,
    /// The path's own names relative to its parent's object, its leaf last.
    pub parts: Vec<u32>,
    /// The nearest enclosing path (index into `paths`), None for the root object.
    pub parent: Option<usize>,
    pub cols: Vec<usize>,
    pub fields: Fields,
    pub one_to_many: bool,
    /// The column naming the row an element is built of.
    pub row_id: Option<(usize, RowId)>,
    /// The full path split on dots (the flat path walks it from the root).
    pub full_parts: Vec<u32>,
}

pub struct Plan {
    pub names: Interner,
    pub root_cols: Vec<usize>,
    /// The column numbering the root rows; None when the statement's rows repeat no root.
    pub root_id: Option<usize>,
    /// In first-appearance order (`_group_columns`).
    pub paths: Vec<Path>,
    /// `paths` indices in sorted path order (`_serialize_with_one_to_many`).
    pub sorted: Vec<usize>,
    pub with_one_to_many: bool,
    /// Each column's field name.
    pub col_name: Vec<u32>,
}

/// Object keys: each name's JSON bytes, `"name":`.
#[derive(Clone, Default)]
pub struct Interner {
    ids: HashMap<Vec<u8>, u32>,
    pub raw: Vec<Vec<u8>>,
    pub names: Vec<Vec<u8>>,
    pub bad: Vec<bool>,
}

impl Interner {
    pub fn id(&mut self, s: &str) -> u32 {
        self.id_bytes(s.as_bytes())
    }
    pub fn id_bytes(&mut self, s: &[u8]) -> u32 {
        if let Some(&i) = self.ids.get(s) {
            return i;
        }
        let mut k = Vec::new();
        fmt::write_str(&mut k, s);
        k.push(b':');
        self.names.push(k);
        self.raw.push(s.to_vec());
        self.bad.push(crate::json::has_surrogate(s));
        self.ids.insert(s.to_vec(), self.names.len() as u32 - 1);
        self.names.len() as u32 - 1
    }
    pub fn get(&self, s: &[u8]) -> Option<u32> {
        self.ids.get(s).copied()
    }
}

fn fields_of(cols: &[usize], spec: &[Col], it: &mut Interner) -> Fields {
    let mut f: Fields = Vec::new();
    for &c in cols {
        let id = it.id(&spec[c].field);
        match f.iter_mut().find(|e| e.0 == id) {
            Some(e) => e.1 = c,
            None => f.push((id, c)),
        }
    }
    f
}

pub fn plan(spec: &[Col]) -> Plan {
    let mut it = Interner::default();
    let mut root_cols = Vec::new();
    let mut root_id = None;
    let mut order: Vec<String> = Vec::new();
    let mut groups: HashMap<String, Vec<usize>> = HashMap::new();
    for (i, c) in spec.iter().enumerate() {
        match &c.nested_in {
            None if c.row_id.is_some() => root_id = Some(i),
            None => root_cols.push(i),
            Some(p) => {
                if !groups.contains_key(p) {
                    order.push(p.clone());
                }
                groups.entry(p.clone()).or_default().push(i);
            }
        }
    }
    let index: HashMap<&str, usize> = order.iter().enumerate().map(|(i, p)| (p.as_str(), i)).collect();
    let mut paths = Vec::new();
    for p in &order {
        let (ids, cols): (Vec<usize>, Vec<usize>) = groups[p].iter().partition(|&&c| spec[c].row_id.is_some());
        let row_id = ids.first().and_then(|&c| spec[c].row_id.map(|id| (c, id)));
        // _parent_path: every path is placed in every row, in sorted order, and a dotted prefix
        // sorts before its extensions, so the parent is the longest dotted prefix that is a path.
        let segs: Vec<&str> = p.split('.').collect();
        let mut parent = None;
        for n in (1..segs.len()).rev() {
            if let Some(&pi) = index.get(segs[..n].join(".").as_str()) {
                parent = Some((pi, n));
                break;
            }
        }
        let rel = match parent {
            Some((_, n)) => &segs[n..],
            None => &segs[..],
        };
        paths.push(Path {
            name: p.clone(),
            parts: rel.iter().map(|s| it.id(s)).collect(),
            parent: parent.map(|(pi, _)| pi),
            fields: fields_of(&cols, spec, &mut it),
            one_to_many: groups[p].iter().any(|&c| spec[c].one_to_many),
            row_id,
            cols,
            full_parts: segs.iter().map(|s| it.id(s)).collect(),
        });
    }
    let mut sorted: Vec<usize> = (0..order.len()).collect();
    sorted.sort_by(|&a, &b| order[a].as_bytes().cmp(order[b].as_bytes()));
    let with_one_to_many = paths.iter().any(|p| p.one_to_many);
    let col_name = spec.iter().map(|c| it.id(&c.field)).collect();
    Plan { names: it, root_cols, root_id, paths, sorted, with_one_to_many, col_name }
}

// ---------------------------------------------------------------- the response tree

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum LeafKind {
    Str,
    Int,
    Bool,
    /// A number in its own digits (a decimal's, REQ-2171), never read through a float.
    Num,
    /// JSON text an engine built (`Mode::Built`), an object or a list, as it wrote it.
    Built,
}

#[derive(Clone, Copy, Debug)]
pub enum V {
    Null,
    /// A scalar's JSON bytes in `Tree::buf`.
    Leaf { start: u64, len: u32, kind: LeafKind },
    Float(f64),
    /// A real, written at its own width (REQ-2171).
    Float4(f32),
    Obj(u32),
    Arr(u32),
    /// A value held as Python holds it (`Tree::jv`): a dict or list becomes an `Obj` or `Arr` the
    /// moment the serializer reaches into it.
    Json(u32),
}

/// Python dicts and lists as the serializer builds them: insertion-ordered objects.
pub struct Tree {
    pub buf: Vec<u8>,
    scratch: Vec<u8>,
    pub objs: Vec<Vec<(u32, V)>>,
    pub arrs: Vec<Vec<V>>,
    pub jv: Vec<P<'static>>,
    pub names: Interner,
    /// Cleared objects' and arrays' storage, reused by `obj` and `arr`.
    spare_objs: Vec<Vec<(u32, V)>>,
    spare_arrs: Vec<Vec<V>>,
}

impl Tree {
    pub fn new(names: &Interner) -> Self {
        Tree { buf: Vec::new(), scratch: Vec::new(), objs: Vec::new(), arrs: Vec::new(), jv: Vec::new(), names: names.clone(), spare_objs: Vec::new(), spare_arrs: Vec::new() }
    }
    /// Empties the tree, keeping its objects' and arrays' storage for the next rows (a streamed
    /// flat answer clears it after every row).
    pub fn clear(&mut self) {
        self.buf.clear();
        self.spare_objs.extend(self.objs.drain(..).map(|mut o| {
            o.clear();
            o
        }));
        self.spare_arrs.extend(self.arrs.drain(..).map(|mut a| {
            a.clear();
            a
        }));
        self.jv.clear();
    }
    /// A new empty object, on storage a cleared one left when there is some.
    pub fn obj(&mut self) -> u32 {
        let o = self.spare_objs.pop().unwrap_or_default();
        self.objs.push(o);
        self.objs.len() as u32 - 1
    }
    /// A new empty array, on storage a cleared one left when there is some.
    pub fn arr(&mut self) -> u32 {
        let a = self.spare_arrs.pop().unwrap_or_default();
        self.arrs.push(a);
        self.arrs.len() as u32 - 1
    }
    pub fn json(&mut self, j: P<'static>) -> V {
        self.jv.push(j);
        V::Json(self.jv.len() as u32 - 1)
    }
    /// A V for a value of `p`'s kind (a scalar's JSON bytes, a container held as it is).
    pub fn value(&mut self, p: P<'_>) -> Res<V> {
        Ok(match p {
            P::None => V::Null,
            P::Float(f) => V::Float(f),
            P::Float4(f) => V::Float4(f),
            P::Str(s) => self.leaf(LeafKind::Str, |b| pywrite::write_text(b, &s))?,
            P::Int(i) => self.leaf(LeafKind::Int, |b| {
                fmt::write_int(b, i);
                Ok(())
            })?,
            P::JNum(s) => self.leaf(LeafKind::Num, |b| {
                b.extend_from_slice(s.as_bytes());
                Ok(())
            })?,
            P::Bool(x) => self.leaf(LeafKind::Bool, |b| {
                b.extend_from_slice(if x { b"true" } else { b"false" });
                Ok(())
            })?,
            other => self.json(other.into_owned()),
        })
    }
    fn leaf(&mut self, kind: LeafKind, f: impl FnOnce(&mut Vec<u8>) -> Res<()>) -> Res<V> {
        let start = self.buf.len();
        f(&mut self.buf)?;
        Ok(V::Leaf { start: start as u64, len: (self.buf.len() - start) as u32, kind })
    }
    /// `d.get(k)`, a dict or list held there made a node first (it is the same object).
    pub fn get(&mut self, o: u32, k: u32) -> Option<V> {
        let pos = self.objs[o as usize].iter().position(|e| e.0 == k)?;
        let v = self.objs[o as usize][pos].1;
        let v = self.live(v);
        self.objs[o as usize][pos].1 = v;
        Some(v)
    }
    /// A held dict or list as a node.
    pub fn live(&mut self, v: V) -> V {
        if let V::Json(i) = v {
            if matches!(self.jv[i as usize], P::Dict(_) | P::List(_)) {
                let j = std::mem::replace(&mut self.jv[i as usize], P::None);
                return self.node(j);
            }
        }
        v
    }
    fn node(&mut self, j: P<'static>) -> V {
        match j {
            P::Dict(entries) => {
                let o = self.obj();
                for (k, v) in entries {
                    let id = self.names.id_bytes(&k);
                    let v = self.json(v);
                    self.objs[o as usize].push((id, v));
                }
                V::Obj(o)
            }
            P::List(items) => {
                let a = self.arr();
                for v in items {
                    let v = self.json(v);
                    self.arrs[a as usize].push(v);
                }
                V::Arr(a)
            }
            j => self.json(j),
        }
    }
    /// `d[k] = v`: a key already there keeps its position.
    pub fn set(&mut self, o: u32, k: u32, v: V) {
        let entries = &mut self.objs[o as usize];
        match entries.iter_mut().find(|e| e.0 == k) {
            Some(e) => e.1 = v,
            None => entries.push((k, v)),
        }
    }
    pub fn cell(&mut self, c: &Cell, row: usize, k: &mut Keyer) -> Res<V> {
        let _ = k;
        if let Some(text) = c.built(row)? {
            return self.leaf(LeafKind::Built, |b| {
                b.extend_from_slice(&text);
                Ok(())
            });
        }
        let mut scratch = std::mem::take(&mut self.scratch);
        let fast = c.fast(row, &mut scratch);
        let v = match fast {
            Some(f) => match f? {
                Fast::Null => V::Null,
                Fast::Float(x) => V::Float(x),
                Fast::Float4(x) => V::Float4(x),
                Fast::Int(i) => self.leaf(LeafKind::Int, |b| {
                    fmt::write_int(b, i);
                    Ok(())
                })?,
                Fast::Bool(x) => self.leaf(LeafKind::Bool, |b| {
                    b.extend_from_slice(if x { b"true" } else { b"false" });
                    Ok(())
                })?,
                Fast::Text(t) => self.leaf(LeafKind::Str, |b| pywrite::write_text(b, t))?,
                Fast::Scratch => self.leaf(LeafKind::Str, |b| pywrite::write_text(b, &scratch))?,
                Fast::Digits => self.leaf(LeafKind::Num, |b| {
                    b.extend_from_slice(&scratch);
                    Ok(())
                })?,
            },
            None => {
                let p = c.value(row)?;
                self.value(p)?
            }
        };
        self.scratch = scratch;
        Ok(v)
    }

    /// The JSON of `v`; `depth` is the nesting level of the container holding it.
    pub fn write_value(&self, v: V, out: &mut Vec<u8>, depth: usize) -> Res<()> {
        match v {
            V::Null => out.extend_from_slice(b"null"),
            V::Leaf { start, len, .. } => out.extend_from_slice(&self.buf[start as usize..start as usize + len as usize]),
            V::Float(f) => fmt::write_f64(out, f),
            V::Float4(f) => fmt::write_f32(out, f),
            V::Json(i) => pywrite::write(out, &self.jv[i as usize], depth)?,
            V::Obj(o) => self.write_obj(o, out, depth + 1)?,
            V::Arr(a) => {
                if depth + 1 > MAX_DEPTH && !self.arrs[a as usize].is_empty() {
                    return Err(pywrite::recursion());
                }
                out.push(b'[');
                for (i, &e) in self.arrs[a as usize].iter().enumerate() {
                    if i > 0 {
                        out.push(b',');
                    }
                    self.write_value(e, out, depth + 1)?;
                }
                out.push(b']');
            }
        }
        Ok(())
    }

    /// An object at nesting level `depth`.
    pub fn write_obj(&self, o: u32, out: &mut Vec<u8>, depth: usize) -> Res<()> {
        self.write_entries(&self.objs[o as usize], out, depth)
    }

    pub fn write_entries(&self, entries: &[(u32, V)], out: &mut Vec<u8>, depth: usize) -> Res<()> {
        if depth > MAX_DEPTH && !entries.is_empty() {
            return Err(pywrite::recursion());
        }
        out.push(b'{');
        for (i, &(k, v)) in entries.iter().enumerate() {
            if i > 0 {
                out.push(b',');
            }
            if self.names.bad[k as usize] {
                return Err(pywrite::surrogate());
            }
            out.extend_from_slice(&self.names.names[k as usize]);
            self.write_value(v, out, depth)?;
        }
        out.push(b'}');
        Ok(())
    }

    /// `str(v)`.
    pub fn py_str(&self, v: V, out: &mut Vec<u8>) {
        match v {
            V::Null => out.extend_from_slice(b"None"),
            V::Leaf { start, len, kind } => {
                let b = &self.buf[start as usize..start as usize + len as usize];
                match kind {
                    LeafKind::Int | LeafKind::Num => out.extend_from_slice(b),
                    LeafKind::Bool => out.extend_from_slice(if b == b"true" { b"True" } else { b"False" }),
                    LeafKind::Str => unescape(b, out),
                    LeafKind::Built => pywrite::py_repr(out, &self.to_p(v)),
                }
            }
            V::Float(f) => crate::text::float_str(out, f, false),
            V::Float4(f) => crate::text::float_str(out, f as f64, true),
            V::Json(i) => pywrite::py_str(out, &self.jv[i as usize]),
            V::Obj(_) | V::Arr(_) => pywrite::py_repr(out, &self.to_p(v)),
        }
    }

    /// The Python value a node holds (for its repr).
    pub fn to_p(&self, v: V) -> P<'static> {
        match v {
            V::Null => P::None,
            V::Leaf { start, len, kind } => {
                let b = &self.buf[start as usize..start as usize + len as usize];
                match kind {
                    LeafKind::Int => P::Int(std::str::from_utf8(b).unwrap().parse().unwrap()),
                    LeafKind::Bool => P::Bool(b == b"true"),
                    LeafKind::Num => P::JNum(String::from_utf8(b.to_vec()).expect("digits are ASCII").into()),
                    LeafKind::Str => {
                        let mut t = Vec::new();
                        unescape(b, &mut t);
                        P::Str(t.into())
                    }
                    LeafKind::Built => crate::json::parse_column_text(b, "").expect("an engine's JSON").into_owned(),
                }
            }
            V::Float(f) => P::Float(f),
            V::Float4(f) => P::Float4(f),
            V::Json(i) => self.jv[i as usize].clone(),
            V::Obj(o) => P::Dict(self.objs[o as usize].iter().map(|&(k, x)| (self.names.raw[k as usize].clone().into(), self.to_p(x))).collect()),
            V::Arr(a) => P::List(self.arrs[a as usize].iter().map(|&x| self.to_p(x)).collect()),
        }
    }
}

/// A JSON string literal's text (orjson's escapes).
pub fn unescape(b: &[u8], out: &mut Vec<u8>) {
    let s = &b[1..b.len() - 1];
    let mut i = 0;
    while i < s.len() {
        if s[i] == b'\\' {
            match s[i + 1] {
                b'"' => out.push(b'"'),
                b'\\' => out.push(b'\\'),
                b'b' => out.push(8),
                b'f' => out.push(12),
                b'n' => out.push(b'\n'),
                b'r' => out.push(b'\r'),
                b't' => out.push(b'\t'),
                b'u' => {
                    let h = std::str::from_utf8(&s[i + 2..i + 6]).unwrap();
                    out.push(u8::from_str_radix(h, 16).unwrap());
                    i += 4;
                }
                c => out.push(c),
            }
            i += 2;
        } else {
            out.push(s[i]);
            i += 1;
        }
    }
}

/// The flat path's row keys and each one's result row: the keys laid end to end in one buffer
/// (no allocation per row), found by hash.
#[derive(Default)]
struct Seen {
    bytes: Vec<u8>,
    table: hashbrown::HashTable<(usize, usize, u32)>,
    hasher: hashbrown::DefaultHashBuilder,
}

impl Seen {
    fn get(&self, key: &[u8]) -> Option<u32> {
        let h = self.hasher.hash_one(key);
        self.table.find(h, |&(s, n, _)| &self.bytes[s..s + n] == key).map(|e| e.2)
    }

    fn insert(&mut self, key: &[u8], v: u32) {
        let h = self.hasher.hash_one(key);
        let start = self.bytes.len();
        self.bytes.extend_from_slice(key);
        let (bytes, hasher) = (&self.bytes, &self.hasher);
        self.table.insert_unique(h, (start, key.len(), v), |&(s, n, _)| hasher.hash_one(&bytes[s..s + n]));
    }
}

fn nesting_error(what: &str) -> Error {
    Error::Value(format!("nesting failed: {what}"))
}

// ---------------------------------------------------------------- a result column

/// A result column: its reader and how its values are written.
pub struct Cell {
    pub r: Reader,
    pub mode: Mode,
    pub field: String,
    scratch: std::cell::RefCell<Vec<u8>>,
    /// The last JSON text keyed and its key atom: equal text, equal parse, equal key.
    last: std::cell::RefCell<(Vec<u8>, Vec<u8>)>,
}

impl Cell {
    pub fn new(r: Reader, mode: Mode, field: String) -> Cell {
        Cell { r, mode, field, scratch: Default::default(), last: Default::default() }
    }
    pub fn is_null(&self, row: usize) -> bool {
        self.r.is_null(row)
    }
    /// `column_value(row[idx], col)`.
    pub fn value(&self, row: usize) -> Res<P<'_>> {
        column_value(self.r.get(row)?, &self.mode, &self.field)
    }
    /// The text of a `Mode::Built` column's value, to be written as it is; None for any other value.
    pub fn built(&self, row: usize) -> Res<Option<Cow<'_, [u8]>>> {
        let Mode::Built { checked, .. } = self.mode else { return Ok(None) };
        let P::Str(text) = self.r.get(row)? else { return Ok(None) };
        if text.is_empty() || (checked && crate::json::suspect(&text)) {
            crate::json::parse_column_text(&text, &self.field)?;
        }
        Ok(Some(text))
    }
    /// A scalar of a common column type converted without building its Python value (text in
    /// `scratch` for `Fast::Scratch`); None for any other column.
    pub fn fast<'s>(&'s self, row: usize, scratch: &mut Vec<u8>) -> Option<Res<Fast<'s>>> {
        if matches!(self.mode, Mode::Json(_) | Mode::Built { .. }) {
            return None;
        }
        let convert = matches!(self.mode, Mode::Convert | Mode::Digits | Mode::Response { integer: false, .. });
        let digits = matches!(self.mode, Mode::Digits | Mode::Response { exact: false, .. });
        if self.r.is_null(row) {
            return Some(Ok(Fast::Null));
        }
        if let Mode::Response { integer, .. } = self.mode {
            let text = match &self.r {
                Reader::Rows(cells) => matches!(cells[row], P::Str(_)),
                Reader::Utf8(_) | Reader::LUtf8(_) | Reader::VUtf8(_) => true,
                _ => false,
            };
            if integer && text {
                return None; // it may be a numeric's NaN, which no integer is (convert)
            }
            let float = match &self.r {
                Reader::Float(a) => Some((a.value(row), false)),
                Reader::Float4(a) => Some((a.value(row) as f64, true)),
                Reader::Rows(cells) => match &cells[row] {
                    P::Float(f) => Some((*f, false)),
                    P::Float4(f) => Some((*f as f64, true)),
                    _ => None,
                },
                _ => None,
            };
            if let Some((f, real)) = float {
                return Some(Ok(match fmt::response_float(f, real) {
                    Some(text) => {
                        *scratch = text;
                        Fast::Digits
                    }
                    None => Fast::Text(crate::text::float_special(f)?),
                }));
            }
        }
        Some(Ok(match &self.r {
            Reader::Int(a) => Fast::Int(a.value(row) as i128),
            Reader::UInt(a) => Fast::Int(a.value(row) as i128),
            Reader::Bool(a) => Fast::Bool(a.value(row)),
            Reader::Float(a) => Fast::Float(a.value(row)),
            Reader::Float4(a) => Fast::Float4(a.value(row)),
            Reader::Utf8(a) => Fast::Text(a.value(row).as_bytes()),
            Reader::LUtf8(a) => Fast::Text(a.value(row).as_bytes()),
            Reader::VUtf8(a) => Fast::Text(a.value(row).as_bytes()),
            Reader::Dec128(a, sc) if convert => {
                let c = a.value(row);
                scratch.clear();
                let mut b = itoa::Buffer::new();
                let d = crate::pyval::Dec { neg: c < 0, coef: std::borrow::Cow::Borrowed(b.format(c.unsigned_abs())), exp: -*sc };
                crate::text::decimal_f(scratch, &d);
                if digits {
                    Fast::Digits
                } else {
                    Fast::Scratch
                }
            }
            // A row result's cell (pyrows, pgraw) of a scalar kind: `column_value` passes these
            // through, or (`_convert_value`) writes a Decimal or a date/time as its text.
            Reader::Rows(cells) => match &cells[row] {
                P::Int(i) => Fast::Int(*i),
                P::Bool(b) => Fast::Bool(*b),
                P::Float(x) => Fast::Float(*x),
                P::Float4(x) => Fast::Float4(*x),
                P::Str(s) => Fast::Text(s),
                P::Dec(d) if convert => {
                    scratch.clear();
                    crate::text::decimal_f(scratch, d);
                    if digits {
                        Fast::Digits
                    } else {
                        Fast::Scratch
                    }
                }
                p @ (P::Date(_) | P::Dt(_) | P::Time(_) | P::TimeTz(..) | P::InfDate(_) | P::InfDt(..)) if convert => {
                    scratch.clear();
                    pywrite::temporal_text(scratch, p);
                    Fast::Scratch
                }
                _ => return None,
            },
            Reader::Date32(..) | Reader::Ts(_, crate::pyval::Unit::S | crate::pyval::Unit::Ms | crate::pyval::Unit::Us, _) if convert => {
                let p = match self.r.get(row) {
                    Ok(p) => p,
                    Err(e) => return Some(Err(e)),
                };
                scratch.clear();
                pywrite::temporal_text(scratch, &p);
                Fast::Scratch
            }
            _ => return None,
        }))
    }

    /// `_to_hashable(column_value(...))`, appended to `key`.
    pub fn key(&self, row: usize, key: &mut Vec<u8>, k: &mut Keyer) -> Res<()> {
        let mut scratch = std::mem::take(&mut *self.scratch.borrow_mut());
        let fast = self.fast(row, &mut scratch);
        if let Some(f) = fast {
            match f? {
                Fast::Null => key.push(pywrite::K_NULL),
                Fast::Int(i) => k.int_atom(key, i),
                Fast::Bool(b) => k.bool_atom(key, b),
                Fast::Float(x) => k.float_atom(key, x),
                Fast::Float4(x) => k.float_atom(key, x as f64),
                Fast::Text(t) => k.str_atom(key, t),
                Fast::Scratch => k.str_atom(key, &scratch),
                Fast::Digits => k.number_atom(key, &scratch),
            }
            *self.scratch.borrow_mut() = scratch;
            return Ok(());
        }
        *self.scratch.borrow_mut() = scratch;
        if let Some(text) = self.built(row)? {
            // Equal rows are told by the text: one engine writes one value one way.
            k.str_atom(key, &text);
            return Ok(());
        }
        if let Mode::Json(_) = self.mode {
            if let P::Str(s) = self.r.get(row)? {
                let mut last = self.last.borrow_mut();
                if last.1.is_empty() || last.0 != *s {
                    let mut atom = Vec::new();
                    let v = column_value(P::Str(s.clone()), &self.mode, &self.field)?;
                    k.atom(&mut atom, &v);
                    last.0.clear();
                    last.0.extend_from_slice(&s);
                    last.1 = atom;
                }
                key.extend_from_slice(&last.1);
                return Ok(());
            }
        }
        let v = self.value(row)?;
        k.atom(key, &v);
        Ok(())
    }
}

/// A scalar converted without a Python value.
pub enum Fast<'a> {
    Null,
    Text(&'a [u8]),
    /// Text left in the caller's scratch buffer.
    Scratch,
    /// A decimal's digits left there, a JSON number.
    Digits,
    Int(i128),
    Bool(bool),
    Float(f64),
    Float4(f32),
}

pub struct Batch {
    pub cells: Vec<Cell>,
    pub rows: usize,
    /// What the cells borrow (a libpq read's arena, pgraw::Arena), dropped after them.
    pub keep: Vec<u8>,
}

/// The batches' cells, each column read as `column_values` reads it (its eager errors raised).
pub fn prepare(batches: &[RecordBatch], spec: &[Col]) -> Res<Vec<Batch>> {
    let mut prepared = Vec::with_capacity(batches.len());
    for rb in batches {
        // The plan's columns are the statement's first (a column the statement carries after
        // them, as the serializer read rows by position, is not the answer's).
        if rb.num_columns() < spec.len() {
            return err(format!("the batch has {} columns, the plan {}", rb.num_columns(), spec.len()));
        }
        if rb.num_rows() == 0 {
            continue;
        }
        let mut cells = Vec::with_capacity(spec.len());
        for ((f, a), c) in rb.schema().fields().iter().zip(rb.columns()).zip(spec) {
            let r = Reader::new(f, a)?;
            r.validate(rb.num_rows())?;
            cells.push(Cell::new(r, c.mode.clone(), c.field.clone()));
        }
        prepared.push(Batch { cells, rows: rb.num_rows(), keep: Vec::new() });
    }
    Ok(prepared)
}

/// A row result's batches (REQ-2195), each its columns' cells as pyrows read them: cells as
/// `prepare` makes of Arrow batches.
pub fn prepare_rows(batches: Vec<Vec<Vec<P<'static>>>>, spec: &[Col]) -> Res<Vec<Batch>> {
    let mut prepared = Vec::with_capacity(batches.len());
    for columns in batches {
        let rows = columns.first().map_or(0, Vec::len);
        if rows == 0 {
            continue;
        }
        let cells = columns
            .into_iter()
            .zip(spec)
            .map(|(cells, c)| Cell::new(Reader::Rows(cells), c.mode.clone(), c.field.clone()))
            .collect();
        prepared.push(Batch { cells, rows, keep: Vec::new() });
    }
    Ok(prepared)
}

// ---------------------------------------------------------------- serialize_rows

/// What `serialize_rows` built: the tree and its result rows, in order (all of them; the caller
/// applies a result limit). A streaming caller is handed each row as it completes instead.
pub struct Rows {
    pub tree: Tree,
    pub rows: Vec<u32>,
    /// The many-to-one paths that matched several rows for one parent, sorted: only the first
    /// row's object was answered (`to_one_truncated`, REQ-1350).
    pub truncated: Vec<String>,
}

/// Where completed rows go.
pub trait Sink {
    /// A row of the flat path, complete when it is built: `true` to keep the tree (the row is
    /// retained), `false` when the sink wrote it.
    fn flat_row(&mut self, t: &Tree, row: u32) -> Res<bool>;
}

/// Keeps every row.
pub struct Keep;
impl Sink for Keep {
    fn flat_row(&mut self, _: &Tree, _: u32) -> Res<bool> {
        Ok(true)
    }
}

pub struct Encoder<'p> {
    pub p: &'p Plan,
    pub k: Keyer,
    key: Vec<u8>,
    /// A to-one object's key (the row's own key stays in `key`).
    object: Vec<u8>,
    /// A repeated row's to-one objects as keys.
    repeat: Vec<u8>,
}

impl<'p> Encoder<'p> {
    pub fn new(p: &'p Plan) -> Self {
        Encoder { p, k: Keyer::new(), key: Vec::new(), object: Vec::new(), repeat: Vec::new() }
    }

    /// `serialize_rows`.
    pub fn rows(&mut self, batches: &[Batch], sink: &mut dyn Sink) -> Res<Rows> {
        if self.p.with_one_to_many {
            self.one_to_many(batches)
        } else {
            self.flat(batches, sink)
        }
    }

    /// Every object of the plan that the statement's rows repeat names its row (REQ-2405): a plan
    /// that does not is refused, never grouped by its values.
    pub fn check(&self) -> Res<()> {
        if !self.p.with_one_to_many {
            return Ok(());
        }
        if self.p.root_id.is_none() {
            return err("a to-many relationship is joined to a root whose rows are not numbered");
        }
        match self.p.paths.iter().find(|p| p.one_to_many && p.row_id.is_none()) {
            Some(p) => err(format!("the rows of the to-many relationship {} are not identified", p.name)),
            None => Ok(()),
        }
    }

    /// The number of the root row `r` is joined from, as a key left in `self.key`.
    pub fn root_key(&mut self, b: &Batch, r: usize, id: usize) -> Res<()> {
        self.key.clear();
        b.cells[id].key(r, &mut self.key, &mut self.k)
    }

    /// The key `root_key` computed last.
    pub fn key(&self) -> &[u8] {
        &self.key
    }

    /// A flat result row of row `r`, which no other row repeats: its object.
    pub fn flat_row(&mut self, t: &mut Tree, b: &Batch, r: usize) -> Res<u32> {
        let root = self.new_root(t, b, r)?;
        self.build_nested(t, root, b, r)?;
        Ok(root)
    }

    /// A flat result row of row `r` (its key new): its object, whether a repeat of it fails the
    /// walk, and its to-one objects as keys (empty without paths).
    pub fn flat_first(&mut self, t: &mut Tree, b: &Batch, r: usize) -> Res<FlatRow> {
        let p = self.p;
        let root = self.new_root(t, b, r)?;
        let skipped = self.build_nested(t, root, b, r)?;
        let fails = self.detect_fails(t, root);
        let mut objects = Vec::new();
        if !p.paths.is_empty() {
            for (pi, path) in p.paths.iter().enumerate() {
                if skipped[pi] {
                    // A parent this row had null: it built nothing here.
                    object_atom(&mut objects, &[pywrite::K_NULL]);
                } else {
                    self.object_key(b, r, path, &mut objects)?;
                }
            }
        }
        Ok(FlatRow { root, fails, objects })
    }

    /// `_detect_truncated_paths` on row `r`, a repeat of `first`'s key: this row's to-one objects
    /// (their values converted) against the first row's, by exact typed value; each path that
    /// differs goes into `truncated`.
    pub fn flat_repeat(&mut self, b: &Batch, r: usize, first: &FlatRow, truncated: &mut std::collections::BTreeSet<usize>) -> Res<()> {
        let p = self.p;
        let mut cur = std::mem::take(&mut self.repeat);
        cur.clear();
        for path in &p.paths {
            self.object_key(b, r, path, &mut cur)?;
        }
        if first.fails {
            return Err(nesting_error("a repeated row's relationship path is not an object"));
        }
        if !p.paths.is_empty() {
            for pi in differing(&first.objects, &cur) {
                truncated.insert(pi);
            }
        }
        self.repeat = cur;
        Ok(())
    }

    /// The truncated paths' names, sorted.
    pub fn truncated_names(&self, truncated: std::collections::BTreeSet<usize>) -> Vec<String> {
        let mut names: Vec<String> = truncated.into_iter().map(|pi| self.p.paths[pi].name.clone()).collect();
        names.sort();
        names
    }

    /// The flat answer: every row is a result row, built once and never changed, so a streaming
    /// sink writes it as soon as it is built. Where the statement numbers its root rows, a row
    /// repeating a root (a to-one that matched several rows) is that root.
    fn flat(&mut self, batches: &[Batch], sink: &mut dyn Sink) -> Res<Rows> {
        let Some(id) = self.p.root_id else { return self.flat_rows(batches, sink) };
        // root row's number -> the result row (for `_detect_truncated_paths` on a repeat)
        let mut seen: Seen = Seen::default();
        let mut t = Tree::new(&self.p.names);
        let mut kept: Vec<u32> = Vec::new();
        // each result row's walk verdict and to-one objects, by its number
        let mut firsts: Vec<FlatRow> = Vec::new();
        let mut truncated = std::collections::BTreeSet::new();
        for b in batches {
            for r in 0..b.rows {
                self.root_key(b, r, id)?;
                if let Some(at) = seen.get(&self.key) {
                    self.flat_repeat(b, r, &firsts[at as usize], &mut truncated)?;
                    continue;
                }
                let row = self.flat_first(&mut t, b, r)?;
                let root = row.root;
                firsts.push(row);
                seen.insert(&self.key, firsts.len() as u32 - 1);
                if sink.flat_row(&t, root)? {
                    kept.push(root);
                } else {
                    t.clear();
                }
            }
        }
        let names = self.truncated_names(truncated);
        Ok(Rows { tree: t, rows: kept, truncated: names })
    }

    /// The flat answer of a statement whose rows are the root's own: each is a result row, equal
    /// to another or not (REQ-2405).
    fn flat_rows(&mut self, batches: &[Batch], sink: &mut dyn Sink) -> Res<Rows> {
        let mut t = Tree::new(&self.p.names);
        let mut kept: Vec<u32> = Vec::new();
        for b in batches {
            for r in 0..b.rows {
                let root = self.flat_row(&mut t, b, r)?;
                if sink.flat_row(&t, root)? {
                    kept.push(root);
                } else {
                    t.clear();
                }
            }
        }
        Ok(Rows { tree: t, rows: kept, truncated: Vec::new() })
    }

    /// A root object of row `r`'s root columns.
    pub fn new_root(&mut self, t: &mut Tree, b: &Batch, r: usize) -> Res<u32> {
        let root = t.obj();
        for &c in &self.p.root_cols {
            let v = t.cell(&b.cells[c], r, &mut self.k)?;
            t.set(root, self.p.col_name[c], v);
        }
        Ok(root)
    }

    /// The to-one object `path` builds of row `r`, as one length-prefixed key in `out`: null when
    /// its columns are all null, else `{field: value}` of its own fields.
    fn object_key(&mut self, b: &Batch, r: usize, path: &Path, out: &mut Vec<u8>) -> Res<()> {
        let mut key = std::mem::take(&mut self.object);
        key.clear();
        if path.cols.iter().all(|&c| b.cells[c].is_null(r)) {
            key.push(pywrite::K_NULL);
        } else {
            for &(name, c) in &path.fields {
                key.extend_from_slice(&name.to_le_bytes());
                b.cells[c].key(r, &mut key, &mut self.k)?;
            }
        }
        object_atom(out, &key);
        self.object = key;
        Ok(())
    }

    /// `_build_nested_obj`; for each path, whether a null parent skipped it.
    fn build_nested(&mut self, t: &mut Tree, root: u32, b: &Batch, r: usize) -> Res<Vec<bool>> {
        let mut skipped = vec![false; self.p.paths.len()];
        for (pi, path) in self.p.paths.iter().enumerate() {
            let all_none = path.cols.iter().all(|&c| b.cells[c].is_null(r));
            let mut target = root;
            let mut skip = false;
            let (leaf, inner) = path.full_parts.split_last().unwrap();
            for &part in inner {
                let next = match t.get(target, part) {
                    None => {
                        let o = t.obj();
                        t.set(target, part, V::Obj(o));
                        V::Obj(o)
                    }
                    Some(v) => v,
                };
                match next {
                    V::Obj(o) => target = o,
                    V::Null => {
                        skip = true;
                        break;
                    }
                    _ => return Err(nesting_error("a relationship path runs through a value")),
                }
            }
            if skip {
                skipped[pi] = true;
                continue;
            }
            if all_none {
                t.set(target, *leaf, V::Null);
            } else {
                let o = t.obj();
                for &c in &path.cols {
                    let v = t.cell(&b.cells[c], r, &mut self.k)?;
                    t.set(o, self.p.col_name[c], v);
                }
                t.set(target, *leaf, V::Obj(o));
            }
        }
        Ok(skipped)
    }

    /// Whether `_detect_truncated_paths` raises on a repeat of this row: it walks each path's
    /// parents with `[]`, stopping at a null, and reads its leaf with `.get`.
    fn detect_fails(&self, t: &mut Tree, root: u32) -> bool {
        for path in &self.p.paths {
            let (_, inner) = path.full_parts.split_last().unwrap();
            let mut target = Some(root);
            for &part in inner {
                let Some(o) = target else { break };
                match t.get(o, part) {
                    Some(V::Obj(n)) => target = Some(n),
                    Some(V::Null) => target = None,
                    _ => return true,
                }
            }
        }
        false
    }

    /// `_serialize_with_one_to_many`: rows merge into the result as they come, so the whole tree is
    /// kept and written at the end.
    fn one_to_many(&mut self, batches: &[Batch]) -> Res<Rows> {
        self.check()?;
        let p = self.p;
        let id = p.root_id.expect("checked");
        let mut t = Tree::new(&p.names);
        // root row's number -> (root object, its place)
        let mut seen: hashbrown::HashMap<Box<[u8]>, (u32, u64)> = hashbrown::HashMap::new();
        let mut rows: Vec<u32> = Vec::new();
        let mut m = Merge::new(p.paths.len());
        for b in batches {
            for r in 0..b.rows {
                self.root_key(b, r, id)?;
                let (root, root_place) = match seen.get(self.key.as_slice()) {
                    Some(&x) => x,
                    None => {
                        let o = self.new_root(&mut t, b, r)?;
                        let place = m.place();
                        seen.insert(self.key.as_slice().into(), (o, place));
                        rows.push(o);
                        (o, place)
                    }
                };
                self.merge_row(&mut t, &mut m, b, r, root, root_place)?;
            }
        }
        Ok(Rows { tree: t, rows, truncated: Vec::new() })
    }

    /// Row `r`'s relationships merged into its root object `root` (at `root_place`).
    pub fn merge_row(&mut self, t: &mut Tree, m: &mut Merge, b: &Batch, r: usize, root: u32, root_place: u64) -> Res<()> {
        let p = self.p;
        for &pi in &p.sorted {
            let path = &p.paths[pi];
            let holder = match path.parent {
                None => Some((root, root_place)),
                Some(pp) => m.placed[pp],
            };
            let Some((mut holder, parent_place)) = holder else {
                m.placed[pi] = None;
                continue;
            };
            let (&leaf, inner) = path.parts.split_last().unwrap();
            for &part in inner {
                // holder.setdefault(part, {}), then a dict method on what it returns
                match t.get(holder, part) {
                    None => {
                        let o = t.obj();
                        t.set(holder, part, V::Obj(o));
                        holder = o;
                    }
                    Some(V::Obj(o)) => holder = o,
                    Some(_) => return Err(nesting_error("a relationship path runs through a value")),
                }
            }
            if path.one_to_many {
                let (id, of) = path.row_id.expect("checked");
                let at = (parent_place, pi);
                let arr = t.get(holder, leaf);
                let known = m.lists.get(&at).copied();
                let current = match (known, arr) {
                    (Some((l, n)), Some(V::Arr(a))) if a == l => (l, n),
                    _ => {
                        let a = match arr {
                            Some(V::Arr(a)) => a,
                            _ => {
                                let a = t.arr();
                                t.set(holder, leaf, V::Arr(a));
                                a
                            }
                        };
                        let n = known.map_or(0, |k| k.1 + 1);
                        m.lists.insert(at, (a, n));
                        (a, n)
                    }
                };
                // No row joined: an element whose values are all null has one.
                if b.cells[id].is_null(r) {
                    m.placed[pi] = None;
                    continue;
                }
                let known = match of {
                    RowId::Row => None,
                    RowId::Number => {
                        self.key.clear();
                        self.key.extend_from_slice(&parent_place.to_le_bytes());
                        self.key.extend_from_slice(&(pi as u64).to_le_bytes());
                        self.key.extend_from_slice(&current.1.to_le_bytes());
                        b.cells[id].key(r, &mut self.key, &mut self.k)?;
                        m.elements.get(self.key.as_slice()).copied()
                    }
                };
                let el = match known {
                    Some(x) => x,
                    None => {
                        let o = t.obj();
                        for &c in &path.cols {
                            let v = t.cell(&b.cells[c], r, &mut self.k)?;
                            t.set(o, p.col_name[c], v);
                        }
                        let place = m.place();
                        if of == RowId::Number {
                            m.elements.insert(self.key.as_slice().into(), (o, place));
                        }
                        t.arrs[current.0 as usize].push(V::Obj(o));
                        (o, place)
                    }
                };
                m.placed[pi] = Some(el);
            } else {
                let current = t.get(holder, leaf);
                if path.cols.iter().all(|&c| b.cells[c].is_null(r)) {
                    if current.is_none() {
                        t.set(holder, leaf, V::Null);
                    }
                    m.placed[pi] = None;
                    continue;
                }
                let o = match current {
                    Some(V::Obj(o)) => o,
                    _ => {
                        let o = t.obj();
                        t.set(holder, leaf, V::Obj(o));
                        o
                    }
                };
                for &c in &path.cols {
                    let v = t.cell(&b.cells[c], r, &mut self.k)?;
                    t.set(o, p.col_name[c], v);
                }
                let place = match m.to_one.get(&(parent_place, pi)) {
                    Some(&x) => x,
                    None => {
                        let x = m.place();
                        m.to_one.insert((parent_place, pi), x);
                        x
                    }
                };
                m.placed[pi] = Some((o, place));
            }
        }
        Ok(())
    }
}

/// A flat result row's first row: its object, whether a repeat of it fails
/// `_detect_truncated_paths`' walk, and its to-one objects as keys.
pub struct FlatRow {
    pub root: u32,
    pub fails: bool,
    pub objects: Vec<u8>,
}

/// What merging rows into their roots keeps (`_serialize_with_one_to_many`): each to-many
/// element by its list's place and its row's number, each list and to-one object by its place, and where each
/// path of the row last placed its object.
pub struct Merge {
    elements: hashbrown::HashMap<Box<[u8]>, (u32, u64)>,
    // a list's place (its parent's place, its path) -> (the list, its number at that place)
    lists: HashMap<(u64, usize), (u32, u32)>,
    // a to-one object's place (its parent's place, its path)
    to_one: HashMap<(u64, usize), u64>,
    places: u64,
    placed: Vec<Option<(u32, u64)>>,
}

impl Merge {
    pub fn new(paths: usize) -> Self {
        Merge { elements: Default::default(), lists: HashMap::new(), to_one: HashMap::new(), places: 0, placed: vec![None; paths] }
    }
    /// A new place.
    pub fn place(&mut self) -> u64 {
        self.places += 1;
        self.places
    }
    /// Forget every place (the roots they were in are written).
    pub fn clear(&mut self) {
        self.elements.clear();
        self.lists.clear();
        self.to_one.clear();
        self.places = 0;
        self.placed.iter_mut().for_each(|x| *x = None);
    }
    /// The entries held.
    pub fn held(&self) -> usize {
        self.elements.len() + self.lists.len() + self.to_one.len()
    }
}

/// One object's key, length-prefixed, appended to a row's keys.
fn object_atom(out: &mut Vec<u8>, key: &[u8]) {
    out.extend_from_slice(&(key.len() as u32).to_le_bytes());
    out.extend_from_slice(key);
}

/// The paths (by index) whose object keys differ between two rows' keys.
fn differing(a: &[u8], b: &[u8]) -> Vec<usize> {
    fn split(mut s: &[u8]) -> Vec<&[u8]> {
        let mut v = Vec::new();
        while !s.is_empty() {
            let n = u32::from_le_bytes(s[..4].try_into().unwrap()) as usize;
            v.push(&s[4..4 + n]);
            s = &s[4 + n..];
        }
        v
    }
    split(a).into_iter().zip(split(b)).enumerate().filter(|(_, (x, y))| x != y).map(|(i, _)| i).collect()
}

// ---------------------------------------------------------------- serialize_aggregate

/// `serialize_aggregate`'s payload, `{agg_alias: {...}, nodes...}`, as one object of a tree.
pub fn aggregate(batches: &[Batch], spec: &[Col], agg_alias: &str) -> Res<(Tree, u32, u32)> {
    let mut t = Tree::new(&Interner::default());
    let alias = t.names.id(agg_alias);
    let inner = t.obj();
    let payload = t.obj();
    t.set(payload, alias, V::Obj(inner));
    let mut k = Keyer::new();
    // `agg_rows[0]`: the first row, which an empty first batch does not hold.
    if let Some(b) = batches.iter().find(|b| b.rows > 0) {
        let prefix = format!("{agg_alias}.");
        for (i, col) in spec.iter().enumerate() {
            let name = t.names.id(&col.field);
            if col.nested_in.is_none() && col.is_agg {
                let v = t.cell(&b.cells[i], 0, &mut k)?;
                t.set(payload, name, v);
                continue;
            }
            let path = col.nested_in.clone().unwrap_or_else(|| agg_alias.to_string());
            let sub: Vec<String> = if path == agg_alias {
                Vec::new()
            } else if let Some(rest) = path.strip_prefix(&prefix) {
                rest.split('.').map(str::to_string).collect()
            } else {
                path.split('.').map(str::to_string).collect()
            };
            let mut target = inner;
            for part in &sub {
                let id = t.names.id(part);
                target = match t.get(target, id) {
                    Some(V::Obj(o)) => o,
                    _ => {
                        let o = t.obj();
                        t.set(target, id, V::Obj(o));
                        o
                    }
                };
            }
            let v = t.cell(&b.cells[i], 0, &mut k)?;
            t.set(target, name, v);
        }
    }
    Ok((t, payload, inner))
}
