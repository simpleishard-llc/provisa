//! REQ-2404: a GraphQL root field's answer written for a caller with no Python, the compiled HTTP
//! adapter (rust/ops/http_graphql): what `graphql.open_field` and `graphql.encode_aggregate`
//! write, from the results the compiled execute takes as they arrive. A list is written as its
//! rows come and none of them is held past its root object (REQ-2399).

use std::ffi::c_int;
use std::sync::Arc;

use encoder_cells::shapes::holds_list_of;
pub use encoder_cells::shapes::Unwritten;
use ops_pgexec::libpq::libpq;
use ops_pgexec::RawResult;
use pyo3::prelude::*;

use crate::convert::{JsonPaths, Mode};
use crate::field::{self, FieldWriter};
use crate::graph;
use crate::nest::{Batch, Col};
use crate::pgraw::PgRead;
pub use crate::pyval::P as Plain;
pub use crate::rows::Kind;
use crate::{prepare, sparql, spec_of, surfaces, ColumnTuple, Document, Source, Writes};

/// The rows taken from the source at a time. A row with a list PostgreSQL wrote as JSON has no
/// bound of its own, so few of those are.
const ROWS: c_int = 1024;
const ROWS_WITH_JSON: c_int = 32;
/// Rows of more cells than this, or more bytes of JSON, are written off the event loop; and so is
/// what is written of all the rows at once, of so many cells or bytes of any kind.
const LONG_CELLS: usize = 20_000;
const LONG_BYTES: usize = 128 * 1024;
/// The types the JSON of a SPARQL read's terms comes in: text, json, jsonb.
const SPARQL_JSON: [i64; 3] = [25, 114, 3802];

/// What the field answers.
enum Shape {
    /// Its rows, at most so many, each at this nesting level.
    Rows(Option<usize>, usize),
    /// The one row a primary key names, or null.
    One,
    /// An aggregate under this name.
    Aggregate(String),
    /// A REST read's aggregate: the object under this name alone.
    RestAggregate(String),
    /// A whole document of a JSON:API or OData read (`crate::Document`), and whether it is of one row,
    /// which Python answers otherwise when there is none.
    Document(Arc<Writes>, bool),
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
    /// The entries at which a list its rows nest may have been cut (compiler/list_cap.py): Python
    /// says so. A graph's rows know their own.
    list_limit: Option<usize>,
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

/// The columns of a data route's statement, as `KeptField::of_statement` is given them.
pub fn statement_columns(columns: Vec<(String, bool, bool)>, exact: bool) -> Vec<Col> {
    let paths = Arc::new(JsonPaths { exact, ..JsonPaths::default() });
    let column = |(field, integer, json)| Col {
        field,
        nested_in: None,
        one_to_many: false,
        is_agg: false,
        mode: if json { Mode::Json(paths.clone()) } else { Mode::Response { integer, exact } },
        row_id: None,
    };
    columns.into_iter().map(column).collect()
}

impl KeptField {
    /// The rows of a data route's statement (`/data/sql`), each column by its name, whether its values
    /// are written as integers, whether as the JSON their text holds (REQ-1965), and the form of its
    /// decimals: as `json_response.dumps` writes them.
    pub fn of_statement(columns: Vec<(String, bool, bool)>, exact: bool, read: Vec<(u32, Kind)>) -> Self {
        Self::over(statement_columns(columns, exact), Shape::Rows(None, field::DEPTH), read)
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
        Some(Self { spec: Vec::new(), shape: Shape::Graph(rows, numbers), columns: read, json, list_limit: None })
    }

    /// A SPARQL SELECT's or ASK's answer; None when a column of a term is not of a type JSON comes
    /// in, or the one that says a walk was cut is not a boolean.
    pub fn of_sparql(results: sparql::Results, read: Vec<(u32, Kind)>) -> Option<Self> {
        let json: Vec<c_int> = results.json_columns().map(|j| j as c_int).collect();
        let of = |j: usize, oids: &[i64]| matches!(read.get(j), Some((_, Kind::Type(kind))) if oids.contains(&kind.abs()));
        if !json.iter().all(|j| of(*j as usize, &SPARQL_JSON)) || results.cut_column().is_some_and(|j| !of(j, &[16])) {
            return None;
        }
        Some(Self { spec: Vec::new(), shape: Shape::Sparql(results), columns: read, json, list_limit: None })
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
            ("rows", None) => Shape::Rows(limit, field::DEPTH),
            ("one", None) => Shape::One,
            ("aggregate", Some(alias)) => Shape::Aggregate(alias),
            _ => return Err(pyo3::exceptions::PyValueError::new_err(format!("not a root field's shape: {kind:?}"))),
        };
        Self::shaped(columns, shape, read)
    }

    /// What a REST read answers under `data`: its rows, or the aggregate named `alias`. `columns` as
    /// `new`'s.
    pub fn of_rest(columns: &Bound<'_, PyAny>, alias: Option<String>, read: Vec<(u32, Kind)>) -> PyResult<Self> {
        let shape = alias.map_or(Shape::Rows(None, surfaces::REST_DEPTH), Shape::RestAggregate);
        Self::shaped(columns, shape, read)
    }

    /// The document of a JSON:API or OData read.
    pub fn of_document(document: &Document, read: Vec<(u32, Kind)>) -> Self {
        Self::over(document.spec.clone(), Shape::Document(document.writes.clone(), document.of_one), read)
    }

    fn shaped(columns: &Bound<'_, PyAny>, shape: Shape, read: Vec<(u32, Kind)>) -> PyResult<Self> {
        Ok(Self::over(spec_of(columns.extract::<Vec<ColumnTuple>>()?), shape, read))
    }

    fn over(spec: Vec<Col>, shape: Shape, read: Vec<(u32, Kind)>) -> Self {
        let json = (0..).zip(&spec).filter(|(_, c)| matches!(c.mode, Mode::Json(_) | Mode::Built { .. })).map(|(j, _)| j).collect();
        Self { spec, shape, columns: read, json, list_limit: None }
    }

    /// It, the lists its rows nest being bounded at `limit` entries.
    pub fn with_lists_of(self, limit: Option<usize>) -> Self {
        Self { list_limit: limit, ..self }
    }

    /// The most rows a result given to `KeptWriter::push` may hold.
    pub fn rows_at_a_time(&self) -> c_int {
        if self.json.is_empty() { ROWS } else { ROWS_WITH_JSON }
    }

    /// Whether the answer is a list of rows.
    pub fn is_list(&self) -> bool {
        matches!(self.shape, Shape::Rows(..) | Shape::Graph(..) | Shape::Sparql(_))
    }

    /// Its next answer, begun. A timestamptz is read in `zone` (`Facts::zone`).
    pub fn open(self: Arc<Self>, zone: Option<&str>) -> KeptWriter {
        let state = match &self.shape {
            Shape::Rows(limit, depth) => State::Rows(Box::new(FieldWriter::open_at(self.spec.clone(), *limit, *depth))),
            Shape::One => State::One(Box::new(FieldWriter::open(self.spec.clone(), None)), Vec::new()),
            Shape::Aggregate(_) | Shape::RestAggregate(_) | Shape::Document(..) => State::Whole(Vec::new()),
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
    /// Written from every row at once.
    Whole(Vec<Arc<RawResult>>),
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
    /// The rows given as values of what is written from all of them (`push_values`).
    values: Vec<Vec<Vec<Plain<'static>>>>,
}

impl KeptWriter {
    /// How many rows `rows` holds.
    pub fn count(&self, rows: &RawResult) -> u64 {
        libpq().map_or(0, |l| rows.rows(l) as u64)
    }

    /// Whether `rows` are better written off the event loop.
    pub fn is_long(&self, rows: &RawResult) -> bool {
        self.field.are_long(&[rows], &self.field.json)
    }

    /// Whether what is left (`finish`) is better written off the event loop: all the rows, when
    /// they are written at once.
    pub fn ends_long(&self) -> bool {
        let State::Whole(held) = &self.state else { return false };
        let every: Vec<c_int> = (0..self.field.columns.len() as c_int).collect();
        self.field.are_long(&held.iter().map(|rows| &**rows).collect::<Vec<_>>(), &every)
    }

    /// Writes the next rows to `out`, at least those of every root object they complete.
    pub fn push(&mut self, rows: &Arc<RawResult>, out: &mut Vec<u8>) -> Result<(), Unwritten> {
        let count = self.field.fits(rows)?;
        if count == 0 {
            return Ok(());
        }
        if self.field.may_be_cut(rows, self.zone.as_deref())? {
            return Err(Unwritten::Python);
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
            State::Whole(held) => held.push(rows.clone()),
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
                    // What cannot be written is refused in Python, which also warns of a walk that was cut.
                    if results.rows(out, cells, count, *done).map_err(|_| Unwritten::Python)? {
                        return Err(Unwritten::Python);
                    }
                }
                *done += count as u64;
            }
        }
        Ok(())
    }

    /// Writes the next rows to `out`, given as each column's values (REQ-2444: a source with no
    /// libpq result). A field is given all its rows one way or the other.
    pub fn push_values(&mut self, columns: Vec<Vec<Plain<'static>>>, out: &mut Vec<u8>) -> Result<(), Unwritten> {
        let batches = |columns| prepare(Source::Rows(vec![columns]), &self.field.spec);
        match &mut self.state {
            State::Rows(writer) => out.append(&mut writer.push(&batches(columns)?)?),
            State::One(writer, held) => held.append(&mut writer.push(&batches(columns)?)?),
            State::Whole(_) => self.values.push(columns),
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
            State::Whole(held) => {
                // Freed where they are written.
                let held = std::mem::take(held);
                let batches = if held.is_empty() {
                    prepare(Source::Rows(std::mem::take(&mut self.values)), &self.field.spec)?
                } else {
                    self.field.read(&held, self.zone.as_deref())?
                };
                let spec = &self.field.spec;
                match &self.field.shape {
                    Shape::Aggregate(alias) => out.append(&mut surfaces::graphql_aggregate(&batches, spec, alias)?),
                    Shape::RestAggregate(alias) => surfaces::rest_aggregate(&batches, spec, alias, out)?,
                    Shape::Document(_, true) if batches.iter().all(|b| b.rows == 0) => return Err(Unwritten::Python),
                    Shape::Document(writes, _) => {
                        let (mut body, truncated) = writes(&batches, spec)?;
                        out.append(&mut body);
                        return Ok(KeptRows { truncated, ..KeptRows::default() });
                    }
                    _ => unreachable!("written as its rows come"),
                }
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
    /// Whether `results` hold more, between them, than is written on the event loop: cells, or bytes
    /// in `columns`.
    fn are_long(&self, results: &[&RawResult], columns: &[c_int]) -> bool {
        let Ok(l) = libpq() else { return false };
        let cells = results.iter().map(|rows| rows.rows(l) * self.columns.len()).sum::<usize>();
        let bytes = |rows: &&RawResult| -> usize {
            let (at, count) = (rows.as_ptr(), rows.rows(l) as c_int);
            // SAFETY: a live PGresult, read within its rows; a column it does not have is length 0.
            let long = |j: &c_int| (0..count).map(|i| unsafe { (l.getlength)(at, i, *j) } as usize).sum::<usize>();
            columns.iter().map(long).sum()
        };
        cells > LONG_CELLS || results.iter().map(bytes).sum::<usize>() > LONG_BYTES
    }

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

    /// Whether a list `rows` nest is as long as one may be (`list_cap.at_ceiling`).
    fn may_be_cut(&self, rows: &Arc<RawResult>, zone: Option<&str>) -> Result<bool, Unwritten> {
        let Some(limit) = self.list_limit else { return Ok(false) };
        let read = self.raw(std::slice::from_ref(rows), zone)?;
        let columns = read.columns().map_err(|_| Unwritten::Python)?;
        Ok(columns.iter().flat_map(|(cells, _borrowed)| cells).flatten().any(|cell| holds_list_of(cell, limit)))
    }

    /// The cells of `rows`, which hold them for as long as the batches are used.
    fn read(&self, rows: &[Arc<RawResult>], zone: Option<&str>) -> Result<Vec<Batch>, Unwritten> {
        Ok(prepare(Source::Pg(self.raw(rows, zone)?), &self.spec)?)
    }

    fn raw(&self, rows: &[Arc<RawResult>], zone: Option<&str>) -> Result<PgRead, Unwritten> {
        let kinds = self.columns.iter().map(|(_, kind)| kind.clone()).collect();
        PgRead::of(rows.iter().map(|r| &**r), zone, kinds).map_err(|_| Unwritten::Python)
    }
}
