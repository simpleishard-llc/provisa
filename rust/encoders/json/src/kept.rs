//! REQ-2404: a GraphQL root field's answer written for a caller with no Python, the compiled HTTP
//! adapter (rust/ops/http_graphql): what `graphql.open_field` and `graphql.encode_aggregate`
//! write, from the results the compiled execute takes as they arrive. A list is written as its
//! rows come and none of them is held past its root object (REQ-2399).

use std::ffi::c_int;
use std::sync::Arc;

use ops_pgexec::libpq::libpq;
use ops_pgexec::RawResult;
use pyo3::prelude::*;

use crate::convert::Mode;
use crate::field::FieldWriter;
use crate::graph;
use crate::nest::{Batch, Col};
use crate::pgraw::PgRead;
use crate::pyval::Error;
pub use crate::pyval::P as Plain;
pub use crate::rows::Kind;
use crate::{sparql, spec_of, surfaces, ColumnTuple, Source};

/// The rows taken from the source at a time. A row with a list PostgreSQL wrote as JSON has no
/// bound of its own, so few of those are.
const ROWS: c_int = 1024;
const ROWS_WITH_JSON: c_int = 32;
/// Rows of more cells than this, or more bytes of JSON, are written off the event loop.
const LONG_CELLS: usize = 20_000;
const LONG_JSON: usize = 128 * 1024;
/// The types the JSON of a SPARQL read's terms comes in: text, json, jsonb.
const SPARQL_JSON: [i64; 3] = [25, 114, 3802];

/// What the field answers.
enum Shape {
    /// Its rows, at most so many.
    Rows(Option<usize>),
    /// The one row a primary key names, or null.
    One,
    /// An aggregate under this name.
    Aggregate(String),
    /// A Cypher read's rows (graph.rs), with the numbers its nodes and relationships have.
    Graph(graph::Rows, Arc<graph::Numbers>),
    /// A SPARQL SELECT's or ASK's answer, the whole document (sparql.rs).
    Sparql(sparql::Results),
}

/// A root field as its plan was compiled.
pub struct KeptField {
    spec: Vec<Col>,
    shape: Shape,
    /// Each column's type oid and its kind for the reader, as the plan's own read had them.
    columns: Vec<(u32, Kind)>,
    /// The columns whose text is JSON.
    json: Vec<c_int>,
}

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

/// What a field's rows said.
#[derive(Debug, Default)]
pub struct KeptRows {
    /// The rows written; None for an aggregate.
    pub rows: Option<u64>,
    /// The to-one paths that matched several rows, whose answer says so.
    pub truncated: Vec<String>,
    /// How many rows of each relationship were written, by its root key (`surfaces::Written`).
    pub joined: Vec<(String, u64)>,
}

impl KeptField {
    /// The rows of a data route's statement (`/data/sql`), each column by its name, whether its values
    /// are written as integers, and the form of its decimals: as `json_response.dumps` writes them.
    pub fn of_statement(columns: Vec<(String, bool)>, exact: bool, read: Vec<(u32, Kind)>) -> Self {
        let column = |(field, integer)| Col {
            field,
            nested_in: None,
            one_to_many: false,
            is_agg: false,
            mode: Mode::Response { integer, exact },
            row_id: None,
        };
        Self { spec: columns.into_iter().map(column).collect(), shape: Shape::Rows(None), columns: read, json: Vec::new() }
    }

    /// The rows of a Cypher read, each column by its name and what it holds; None when one is of a
    /// type whose values are not written here.
    pub fn of_graph(
        columns: Vec<(String, graph::Holds)>,
        exact: bool,
        read: Vec<(u32, Kind)>,
        numbers: Arc<graph::Numbers>,
        list_limit: Option<usize>,
    ) -> Option<Self> {
        let json = (0..).zip(&columns).filter(|(_, (_, holds))| holds.is_json()).map(|(j, _)| j).collect();
        let rows = graph::Rows::new(columns, exact, &read, list_limit)?;
        Some(Self { spec: Vec::new(), shape: Shape::Graph(rows, numbers), columns: read, json })
    }

    /// A SPARQL SELECT's or ASK's answer; None when a column of a term is not of a type JSON comes
    /// in, or the one that says a walk was cut is not a boolean.
    pub fn of_sparql(results: sparql::Results, read: Vec<(u32, Kind)>) -> Option<Self> {
        let json: Vec<c_int> = results.json_columns().map(|j| j as c_int).collect();
        let of = |j: usize, oids: &[i64]| matches!(read.get(j), Some((_, Kind::Type(kind))) if oids.contains(&kind.abs()));
        if !json.iter().all(|j| of(*j as usize, &SPARQL_JSON)) || results.cut_column().is_some_and(|j| !of(j, &[16])) {
            return None;
        }
        Some(Self { spec: Vec::new(), shape: Shape::Sparql(results), columns: read, json })
    }

    /// `columns` as `graphql.encode_field` takes them, `kind` `"rows"`, `"one"` or `"aggregate"`.
    pub fn new(
        columns: &Bound<'_, PyAny>,
        kind: &str,
        limit: Option<usize>,
        alias: Option<String>,
        read: Vec<(u32, Kind)>,
    ) -> PyResult<Self> {
        let shape = match (kind, alias) {
            ("rows", None) => Shape::Rows(limit),
            ("one", None) => Shape::One,
            ("aggregate", Some(alias)) => Shape::Aggregate(alias),
            _ => return Err(pyo3::exceptions::PyValueError::new_err(format!("not a root field's shape: {kind:?}"))),
        };
        let spec = spec_of(columns.extract::<Vec<ColumnTuple>>()?);
        let json = (0..).zip(&spec).filter(|(_, c)| matches!(c.mode, Mode::Json(_) | Mode::Built { .. })).map(|(j, _)| j).collect();
        Ok(Self { spec, shape, columns: read, json })
    }

    /// The most rows a result given to `KeptWriter::push` may hold.
    pub fn rows_at_a_time(&self) -> c_int {
        if self.json.is_empty() { ROWS } else { ROWS_WITH_JSON }
    }

    /// Whether the answer is a list of rows.
    pub fn is_list(&self) -> bool {
        matches!(self.shape, Shape::Rows(_) | Shape::Graph(..) | Shape::Sparql(_))
    }

    /// Its next answer, begun. A timestamptz is read in `zone` (`Facts::zone`).
    pub fn open(self: Arc<Self>, zone: Option<&str>) -> KeptWriter {
        let state = match &self.shape {
            Shape::Rows(limit) => State::Rows(Box::new(FieldWriter::open(self.spec.clone(), *limit))),
            Shape::One => State::One(Box::new(FieldWriter::open(self.spec.clone(), None)), Vec::new()),
            Shape::Aggregate(_) => State::Aggregate(Vec::new()),
            Shape::Graph(..) => State::Graph(0),
            Shape::Sparql(_) => State::Sparql(None),
        };
        KeptWriter { field: self, zone: zone.map(Into::into), state, values: Vec::new() }
    }
}

enum State {
    Rows(Box<FieldWriter>),
    /// One object, written once it is known to be the only one.
    One(Box<FieldWriter>, Vec<u8>),
    /// Computed from every row at once.
    Aggregate(Vec<Arc<RawResult>>),
    /// How many rows are written.
    Graph(u64),
    /// How many rows are written, once the document is begun.
    Sparql(Option<u64>),
}

/// One answer being written.
pub struct KeptWriter {
    field: Arc<KeptField>,
    zone: Option<Box<str>>,
    state: State,
    /// An aggregate's rows given as values (`push_values`).
    values: Vec<Vec<Vec<Plain<'static>>>>,
}

impl KeptWriter {
    /// How many rows `rows` holds.
    pub fn count(&self, rows: &RawResult) -> u64 {
        libpq().map_or(0, |l| rows.rows(l) as u64)
    }

    /// Whether `rows` are better written off the event loop.
    pub fn is_long(&self, rows: &RawResult) -> bool {
        let Ok(l) = libpq() else { return false };
        let (at, count) = (rows.as_ptr(), rows.rows(l));
        if count * self.field.columns.len() > LONG_CELLS {
            return true;
        }
        let long = |j: &c_int| -> usize {
            // SAFETY: a live PGresult, read within its rows; a column it does not have is length 0.
            (0..count as c_int).map(|i| unsafe { (l.getlength)(at, i, *j) } as usize).sum()
        };
        !self.field.json.is_empty() && self.field.json.iter().map(long).sum::<usize>() > LONG_JSON
    }

    /// Writes the next rows to `out`, at least those of every root object they complete.
    pub fn push(&mut self, rows: &Arc<RawResult>, out: &mut Vec<u8>) -> Result<(), Unwritten> {
        let count = self.field.fits(rows)?;
        if count == 0 {
            return Ok(());
        }
        match &mut self.state {
            State::Rows(writer) => {
                let batches = self.field.read(std::slice::from_ref(rows), self.zone.as_deref())?;
                out.append(&mut writer.push(&batches)?);
            }
            State::One(writer, held) => {
                let batches = self.field.read(std::slice::from_ref(rows), self.zone.as_deref())?;
                held.append(&mut writer.push(&batches)?);
            }
            State::Aggregate(held) => held.push(rows.clone()),
            State::Graph(written) => {
                let Shape::Graph(columns, numbers) = &self.field.shape else { unreachable!("a graph's state") };
                if *written == 0 {
                    out.push(b'[');
                }
                let read = self.field.raw(std::slice::from_ref(rows), self.zone.as_deref())?;
                // The buffer some cells borrow lives as long as they are read.
                for (cells, _borrowed) in &read.columns().map_err(|_| Unwritten::Python)? {
                    columns.write(out, cells, count, *written > 0, numbers)?;
                }
                *written += count as u64;
            }
            State::Sparql(written) => {
                let Shape::Sparql(results) = &self.field.shape else { unreachable!("a SPARQL answer's state") };
                let done = written.get_or_insert_with(|| {
                    results.open(out);
                    0
                });
                let read = self.field.raw(std::slice::from_ref(rows), self.zone.as_deref())?;
                for (cells, _borrowed) in &read.columns().map_err(|_| Unwritten::Python)? {
                    results.rows(out, cells, count, *done)?;
                }
                *done += count as u64;
            }
        }
        Ok(())
    }

    /// Writes the next rows to `out`, given as each column's values (REQ-2444: a source with no
    /// libpq result). A field is given all its rows one way or the other.
    pub fn push_values(&mut self, columns: Vec<Vec<Plain<'static>>>, out: &mut Vec<u8>) -> Result<(), Unwritten> {
        let batches = |columns| Source::Rows(vec![columns]).prepare(&self.field.spec);
        match &mut self.state {
            State::Rows(writer) => out.append(&mut writer.push(&batches(columns)?)?),
            State::One(writer, held) => held.append(&mut writer.push(&batches(columns)?)?),
            State::Aggregate(_) => self.values.push(columns),
            State::Graph(..) | State::Sparql(_) => unreachable!("a graph is read from libpq alone"),
        }
        Ok(())
    }

    /// Writes what is left, once every row has been pushed.
    pub fn finish(&mut self, out: &mut Vec<u8>) -> Result<KeptRows, Unwritten> {
        match &mut self.state {
            State::Rows(writer) => {
                let (mut tail, written) = writer.finish()?;
                out.append(&mut tail);
                Ok(KeptRows { rows: Some(written.rows as u64), truncated: written.truncated, joined: written.joined })
            }
            State::One(writer, held) => {
                let (mut tail, written) = writer.finish()?;
                held.append(&mut tail);
                match written.rows {
                    0 => out.extend_from_slice(b"null"),
                    1 => out.extend_from_slice(&held[1..held.len() - 1]),
                    n => return Err(Unwritten::Refused(format!("a primary key named {n} rows; a key names at most one"))),
                }
                Ok(KeptRows { rows: Some(written.rows as u64), truncated: written.truncated, joined: written.joined })
            }
            State::Aggregate(held) => {
                let Shape::Aggregate(alias) = &self.field.shape else { unreachable!("an aggregate's state") };
                let batches = if held.is_empty() {
                    Source::Rows(std::mem::take(&mut self.values)).prepare(&self.field.spec)?
                } else {
                    self.field.read(held, self.zone.as_deref())?
                };
                out.append(&mut surfaces::graphql_aggregate(&batches, &self.field.spec, alias)?);
                Ok(KeptRows::default())
            }
            State::Graph(written) => {
                out.extend_from_slice(if *written == 0 { b"[]" } else { b"]" });
                Ok(KeptRows { rows: Some(*written), ..KeptRows::default() })
            }
            State::Sparql(written) => {
                let Shape::Sparql(results) = &self.field.shape else { unreachable!("a SPARQL answer's state") };
                let written = *written.get_or_insert_with(|| {
                    results.open(out);
                    0
                });
                results.close(out, written);
                Ok(KeptRows { rows: Some(written), ..KeptRows::default() })
            }
        }
    }
}

impl KeptField {
    /// How many rows `rows` holds, its columns being the plan's.
    fn fits(&self, rows: &RawResult) -> Result<usize, Unwritten> {
        let l = libpq().map_err(|_| Unwritten::Python)?;
        let at = rows.as_ptr();
        // SAFETY: a live PGresult, its columns read within PQnfields.
        let same = unsafe {
            (l.nfields)(at) as usize == self.columns.len()
                && (0..).zip(&self.columns).all(|(j, (oid, _))| (l.ftype)(at, j) == *oid)
        };
        if same { Ok(rows.rows(l)) } else { Err(Unwritten::Python) }
    }

    /// The cells of `rows`, which hold them for as long as the batches are used.
    fn read(&self, rows: &[Arc<RawResult>], zone: Option<&str>) -> Result<Vec<Batch>, Unwritten> {
        Ok(Source::Pg(self.raw(rows, zone)?).prepare(&self.spec)?)
    }

    fn raw(&self, rows: &[Arc<RawResult>], zone: Option<&str>) -> Result<PgRead, Unwritten> {
        let kinds = self.columns.iter().map(|(_, kind)| kind.clone()).collect();
        PgRead::of(rows.iter().map(|r| &**r), zone, kinds).map_err(|_| Unwritten::Python)
    }
}
