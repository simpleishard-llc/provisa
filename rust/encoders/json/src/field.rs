//! REQ-2399: a GraphQL root field written in steps, rows in and bytes out. `open` takes the field's
//! plan; each `push` takes the next rows and answers the bytes of the roots they closed; `finish`
//! answers the rest and what the rows said (`encode_field`'s facts). The rows arrive ordered by
//! the root row's number (the read's SQL numbers and orders every read whose rows can repeat a
//! root), so a root is complete when the number changes: it is written then and forgotten. No set of seen keys and no
//! tree of written roots is held, only the open root, and the pushes concatenated are
//! `encode_field`'s answer to the same rows byte for byte (its masking, nesting and per-row rules
//! are the same code, `nest::Encoder`'s row steps).

use std::collections::BTreeSet;

use crate::nest::{self, Batch, Col, Encoder, FlatRow, Merge, Plan, Tree};
use crate::pyval::{err, Res};
use crate::surfaces::{count_joined, relationship_keys, Written};

/// The nesting level `encode_field` writes a root object at.
pub const DEPTH: usize = 4;

/// The rows written so far and what they matched.
struct Tally {
    limit: Option<usize>,
    /// The nesting level its root objects are written at.
    depth: usize,
    keys: Vec<u32>,
    counts: Vec<u64>,
    written: usize,
}

impl Tally {
    /// Root object `o` of `t` written, up to the limit.
    fn write(&mut self, t: &Tree, o: u32, out: &mut Vec<u8>) -> Res<()> {
        if self.limit.is_some_and(|l| self.written >= l) {
            return Ok(());
        }
        if self.written > 0 {
            out.push(b',');
        }
        t.write_obj(o, out, self.depth)?;
        count_joined(t, o, &self.keys, &mut self.counts);
        self.written += 1;
        Ok(())
    }
}

/// The root being written: its key and what its first row built.
enum Open {
    None,
    /// A numbered flat root, already written: its first row's verdict and to-one objects.
    Flat(Vec<u8>, FlatRow),
    /// A root merging its rows' relationships: its object and its place.
    Merging(Vec<u8>, u32, u64),
}

pub struct FieldWriter {
    plan: Plan,
    spec: Vec<Col>,
    tally: Tally,
    tree: Tree,
    merge: Merge,
    open: Open,
    truncated: BTreeSet<usize>,
    started: bool,
    finished: bool,
}

impl FieldWriter {
    /// `encode_field(_, spec, limit)` written in steps.
    pub fn open(spec: Vec<Col>, limit: Option<usize>) -> Self {
        Self::open_at(spec, limit, DEPTH)
    }

    /// As `open`, its root objects at the nesting level `depth`.
    pub fn open_at(spec: Vec<Col>, limit: Option<usize>, depth: usize) -> Self {
        let plan = nest::plan(&spec);
        let keys = relationship_keys(&plan);
        let tree = Tree::new(&plan.names);
        let merge = Merge::new(plan.paths.len());
        FieldWriter {
            tally: Tally { limit, depth, counts: vec![0; keys.len()], keys, written: 0 },
            plan,
            spec,
            tree,
            merge,
            open: Open::None,
            truncated: BTreeSet::new(),
            started: false,
            finished: false,
        }
    }

    pub fn spec(&self) -> &[Col] {
        &self.spec
    }

    fn begin(&mut self, out: &mut Vec<u8>) -> Res<()> {
        if self.finished {
            return err("the field writer is finished: it takes no more rows".to_string());
        }
        if !self.started {
            out.push(b'[');
            self.started = true;
        }
        Ok(())
    }

    /// The next rows: the bytes of every root they complete.
    pub fn push(&mut self, batches: &[Batch]) -> Res<Vec<u8>> {
        let mut out = Vec::new();
        self.begin(&mut out)?;
        let mut e = Encoder::new(&self.plan);
        e.check()?;
        for b in batches {
            for r in 0..b.rows {
                let Some(id) = self.plan.root_id else {
                    let root = e.flat_row(&mut self.tree, b, r)?;
                    self.tally.write(&self.tree, root, &mut out)?;
                    self.tree.clear();
                    continue;
                };
                e.root_key(b, r, id)?;
                if self.plan.with_one_to_many {
                    let (root, place) = match &self.open {
                        Open::Merging(key, root, place) if key.as_slice() == e.key() => (*root, *place),
                        _ => {
                            if let Open::Merging(_, root, _) = self.open {
                                self.tally.write(&self.tree, root, &mut out)?;
                                self.tree.clear();
                                self.merge.clear();
                            }
                            let key = e.key().to_vec();
                            let root = e.new_root(&mut self.tree, b, r)?;
                            let place = self.merge.place();
                            self.open = Open::Merging(key, root, place);
                            (root, place)
                        }
                    };
                    e.merge_row(&mut self.tree, &mut self.merge, b, r, root, place)?;
                } else {
                    if let Open::Flat(key, first) = &self.open {
                        if key.as_slice() == e.key() {
                            e.flat_repeat(b, r, first, &mut self.truncated)?;
                            continue;
                        }
                    }
                    let key = e.key().to_vec();
                    let row = e.flat_first(&mut self.tree, b, r)?;
                    self.tally.write(&self.tree, row.root, &mut out)?;
                    self.tree.clear();
                    self.open = Open::Flat(key, row);
                }
            }
        }
        Ok(out)
    }

    /// The last root and the array's close, and what the rows said.
    pub fn finish(&mut self) -> Res<(Vec<u8>, Written)> {
        let mut out = Vec::new();
        self.begin(&mut out)?;
        self.finished = true;
        if let Open::Merging(_, root, _) = self.open {
            self.tally.write(&self.tree, root, &mut out)?;
        }
        self.open = Open::None;
        self.tree.clear();
        self.merge.clear();
        out.push(b']');
        let joined = self
            .tally
            .keys
            .iter()
            .zip(&self.tally.counts)
            .map(|(k, c)| (String::from_utf8_lossy(&self.plan.names.raw[*k as usize]).into_owned(), *c))
            .collect();
        let truncated = Encoder::new(&self.plan).truncated_names(std::mem::take(&mut self.truncated));
        Ok((out, Written { rows: self.tally.written, joined, truncated }))
    }

    /// What the writer holds between pushes, in entries and bytes: the open root's tree, its
    /// merge places, its key and to-one objects.
    pub fn held(&self) -> usize {
        let t = &self.tree;
        let open = match &self.open {
            Open::None => 0,
            Open::Flat(k, row) => k.len() + row.objects.len(),
            Open::Merging(k, _, _) => k.len(),
        };
        t.buf.len() + t.objs.iter().map(Vec::len).sum::<usize>() + t.arrs.iter().map(Vec::len).sum::<usize>() + t.jv.len() + self.merge.held() + open + self.truncated.len()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::convert::Mode;
    use crate::nest::RowId;
    use crate::pyval::P;
    use crate::surfaces::graphql_field;

    fn col(field: &str, nested_in: Option<&str>, one_to_many: bool) -> Col {
        Col { field: field.into(), nested_in: nested_in.map(Into::into), one_to_many, is_agg: false, mode: Mode::Convert, row_id: None }
    }

    fn id(nested_in: Option<&str>, of: RowId) -> Col {
        Col { row_id: Some(of), ..col("row", nested_in, nested_in.is_some()) }
    }

    /// Rows (each its cells) as batches of `size` rows.
    fn batches(rows: &[Vec<P<'static>>], spec: &[Col], size: usize) -> Vec<Batch> {
        let mut out = Vec::new();
        for chunk in rows.chunks(size) {
            let columns = (0..spec.len()).map(|c| chunk.iter().map(|r| r[c].clone()).collect()).collect();
            out.extend(nest::prepare_rows(vec![columns], spec).unwrap());
        }
        out
    }

    /// Three orders, the first two's values equal: (order row, id, item row, item, customer).
    fn orders(spec: &[Col]) -> Vec<Vec<P<'static>>> {
        let rows = [(1, 1, Some(1), 10, 7), (1, 1, Some(2), 10, 7), (1, 1, Some(1), 10, 8), (2, 1, None, 0, 0), (3, 3, Some(1), 30, 9), (3, 3, Some(2), 31, 9)];
        let pick = |c: &Col, (order, id, item, sku, cust): (i128, i128, Option<i128>, i128, i128)| match (c.field.as_str(), &c.nested_in) {
            ("row", None) => P::Int(order),
            ("row", Some(_)) => item.map_or(P::None, P::Int),
            ("id", _) => P::Int(id),
            ("status", _) => P::str("new").into_owned(),
            ("item_id", _) => item.map_or(P::None, |_| P::Int(sku)),
            ("cust", _) => item.map_or(P::None, |_| P::Int(cust)),
            other => unreachable!("{other:?}"),
        };
        rows.iter().map(|&r| spec.iter().map(|c| pick(c, r)).collect()).collect()
    }

    fn plans() -> Vec<Vec<Col>> {
        let root = || id(None, RowId::Number);
        vec![
            vec![col("id", None, false), col("status", None, false)],
            vec![col("id", None, false), col("status", None, false), col("item_id", Some("items"), true), col("cust", Some("items.cust"), false), root(), id(Some("items"), RowId::Number)],
            vec![col("id", None, false), col("item_id", Some("item"), false), col("cust", Some("item.cust"), false), root()],
            vec![col("item_id", Some("items"), true), root(), id(Some("items"), RowId::Row)],
        ]
    }

    fn whole(spec: &[Col], limit: Option<usize>) -> (Vec<u8>, usize, Vec<(String, u64)>, Vec<String>) {
        let (body, w) = graphql_field(&batches(&orders(spec), spec, 100), spec, limit).unwrap();
        (body, w.rows, w.joined, w.truncated)
    }

    fn stepped(spec: &[Col], limit: Option<usize>, size: usize) -> (Vec<u8>, usize, Vec<(String, u64)>, Vec<String>) {
        let mut w = FieldWriter::open(spec.to_vec(), limit);
        let mut out = Vec::new();
        for b in batches(&orders(spec), spec, size) {
            out.extend(w.push(std::slice::from_ref(&b)).unwrap());
        }
        let (tail, facts) = w.finish().unwrap();
        out.extend(tail);
        (out, facts.rows, facts.joined, facts.truncated)
    }

    #[test]
    fn pushes_concatenated_are_encode_field() {
        for spec in plans() {
            for limit in [None, Some(0), Some(1), Some(2)] {
                let want = whole(&spec, limit);
                for size in [1, 2, 4, 100] {
                    assert_eq!(stepped(&spec, limit, size), want, "{:?} limit {limit:?} size {size}", String::from_utf8_lossy(&want.0));
                }
            }
        }
    }

    #[test]
    fn equal_rows_are_every_row() {
        let text = |i: usize| String::from_utf8(whole(&plans()[i], None).0).unwrap();
        assert_eq!(text(0).matches("{\"id\":1,\"status\":\"new\"}").count(), 4);
        // Orders 1 and 2 are equal and stay two; so do order 1's two items of one sku.
        assert_eq!(
            text(1),
            concat!(
                r#"[{"id":1,"status":"new","items":[{"item_id":10,"cust":{"cust":8}},{"item_id":10,"cust":{"cust":7}}]},"#,
                r#"{"id":1,"status":"new","items":[]},"#,
                r#"{"id":3,"status":"new","items":[{"item_id":30,"cust":{"cust":9}},{"item_id":31,"cust":{"cust":9}}]}]"#
            )
        );
        assert_eq!(whole(&plans()[2], None).3, ["item", "item.cust"]);
        assert_eq!(text(3), r#"[{"items":[{"item_id":10},{"item_id":10},{"item_id":10}]},{"items":[]},{"items":[{"item_id":30},{"item_id":31}]}]"#);
    }

    #[test]
    fn a_to_many_whose_rows_are_not_identified_is_refused() {
        for drop in [4, 5] {
            let mut spec = plans()[1].clone();
            spec.remove(drop);
            assert!(graphql_field(&batches(&orders(&spec), &spec, 100), &spec, None).is_err());
            let mut w = FieldWriter::open(spec.clone(), None);
            assert!(w.push(&batches(&orders(&spec), &spec, 100)).is_err());
        }
    }

    #[test]
    fn a_root_is_written_when_its_row_changes() {
        let spec = &plans()[1];
        let mut w = FieldWriter::open(spec.clone(), None);
        let bs = batches(&orders(spec), spec, 1);
        // Root 1's three rows: nothing is complete yet.
        let mut out = Vec::new();
        for b in &bs[..3] {
            out.extend(w.push(std::slice::from_ref(b)).unwrap());
        }
        assert_eq!(out, b"[");
        // Root 2's row closes root 1.
        let closed = w.push(std::slice::from_ref(&bs[3])).unwrap();
        assert!(closed.starts_with(b"{\"id\":1,"), "{}", String::from_utf8_lossy(&closed));
    }

    #[test]
    fn held_does_not_grow_with_rows() {
        let spec = plans()[1].clone();
        let rows: Vec<Vec<P<'static>>> = (0..20_000i128).map(|i| vec![P::Int(i / 4), P::None, P::Int(i % 4), P::Int(i % 3), P::Int(i / 4), P::Int(i % 4)]).collect();
        let mut w = FieldWriter::open(spec.clone(), None);
        let mut held = Vec::new();
        for b in batches(&rows, &spec, 16) {
            w.push(std::slice::from_ref(&b)).unwrap();
            held.push(w.held());
        }
        assert_eq!(held.len(), 1250);
        // The open root only: its values' digits grow, the entries do not.
        let first = *held[..10].iter().max().unwrap();
        assert!(*held.iter().max().unwrap() <= 2 * first, "{first} then {:?}", held.iter().max());
    }

    #[test]
    fn a_finished_writer_takes_no_rows() {
        let spec = plans()[0].clone();
        let mut w = FieldWriter::open(spec, None);
        assert_eq!(w.finish().unwrap().0, b"[]");
        assert!(w.push(&[]).is_err());
        assert!(w.finish().is_err());
    }
}
