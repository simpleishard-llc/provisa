//! REQ-2399: a GraphQL root field written in steps, rows in and bytes out. `open` takes the field's
//! plan; each `push` takes the next rows and answers the bytes of the roots they closed; `finish`
//! answers the rest and what the rows said (`encode_field`'s facts). The rows arrive ordered by
//! the root key (the read's SQL orders every read whose rows can repeat a root), so a root is
//! complete when the key changes: it is written then and forgotten. No set of seen keys and no
//! tree of written roots is held, only the open root, and the pushes concatenated are
//! `encode_field`'s answer to the same rows byte for byte (its masking, nesting and per-row rules
//! are the same code, `nest::Encoder`'s row steps).

use std::collections::BTreeSet;

use crate::nest::{self, Batch, Col, Encoder, FlatRow, Merge, Plan, Tree};
use crate::pyval::{err, Res};
use crate::surfaces::{count_joined, relationship_keys, Written};

/// The nesting level `encode_field` writes a root object at.
const DEPTH: usize = 4;

/// The rows written so far and what they matched.
struct Tally {
    limit: Option<usize>,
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
        t.write_obj(o, out, DEPTH)?;
        count_joined(t, o, &self.keys, &mut self.counts);
        self.written += 1;
        Ok(())
    }
}

/// The root being written: its key and what its first row built.
enum Open {
    None,
    /// A flat root, already written: its first row's verdict and to-one objects.
    Flat(Vec<u8>, FlatRow),
    /// A root merging its rows' relationships: its object and its place.
    Merging(Vec<u8>, u32, u64),
}

pub struct FieldWriter {
    plan: Plan,
    spec: Vec<Col>,
    /// The columns a flat root is keyed by.
    flat_key: Vec<usize>,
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
        let plan = nest::plan(&spec);
        let keys = relationship_keys(&plan);
        let flat_key = Encoder::new(&plan, &spec).flat_key_cols();
        let tree = Tree::new(&plan.names);
        let merge = Merge::new(plan.paths.len());
        FieldWriter {
            tally: Tally { limit, counts: vec![0; keys.len()], keys, written: 0 },
            plan,
            spec,
            flat_key,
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
        let mut e = Encoder::new(&self.plan, &self.spec);
        for b in batches {
            for r in 0..b.rows {
                if self.plan.with_one_to_many {
                    e.key_of(b, r, &self.plan.root_cols)?;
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
                    e.key_of(b, r, &self.flat_key)?;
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
        let truncated = Encoder::new(&self.plan, &self.spec).truncated_names(std::mem::take(&mut self.truncated));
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
    use crate::pyval::P;
    use crate::surfaces::graphql_field;

    fn col(field: &str, nested_in: Option<&str>, one_to_many: bool) -> Col {
        Col { field: field.into(), nested_in: nested_in.map(Into::into), one_to_many, is_agg: false, mode: Mode::Convert }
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

    fn orders() -> Vec<Vec<P<'static>>> {
        let s = |x: &str| P::str(x).into_owned();
        vec![
            vec![P::Int(1), s("new"), P::Int(10), P::Int(7)],
            vec![P::Int(1), s("new"), P::Int(11), P::Int(7)],
            vec![P::Int(1), s("new"), P::Int(10), P::Int(8)],
            vec![P::Int(2), s("paid"), P::None, P::None],
            vec![P::Int(3), P::None, P::Int(30), P::Int(9)],
            vec![P::Int(3), P::None, P::Int(31), P::Int(9)],
        ]
    }

    fn plans() -> Vec<Vec<Col>> {
        vec![
            vec![col("id", None, false), col("status", None, false)],
            vec![col("id", None, false), col("status", None, false), col("item_id", Some("items"), true), col("cust", Some("items.cust"), false)],
            vec![col("id", None, false), col("item_id", Some("item"), false), col("cust", Some("item.cust"), false)],
            vec![col("item_id", Some("items"), true), col("cust", Some("cust"), false)],
        ]
    }

    fn whole(spec: &[Col], limit: Option<usize>) -> (Vec<u8>, usize, Vec<(String, u64)>, Vec<String>) {
        let (body, w) = graphql_field(&batches(&orders(), spec, 100), spec, limit).unwrap();
        (body, w.rows, w.joined, w.truncated)
    }

    fn stepped(spec: &[Col], limit: Option<usize>, size: usize) -> (Vec<u8>, usize, Vec<(String, u64)>, Vec<String>) {
        let mut w = FieldWriter::open(spec.to_vec(), limit);
        let mut out = Vec::new();
        for b in batches(&orders(), spec, size) {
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
    fn a_root_is_written_when_its_key_changes() {
        let spec = &plans()[1];
        let mut w = FieldWriter::open(spec.clone(), None);
        let bs = batches(&orders(), spec, 1);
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
        let rows: Vec<Vec<P<'static>>> = (0..20_000i128).map(|i| vec![P::Int(i / 4), P::None, P::Int(i % 4), P::Int(i % 3)]).collect();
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
