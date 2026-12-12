//! REQ-2404: a GraphQL root field's answer written for a caller with no Python, the compiled HTTP
//! adapter (rust/ops/http_graphql): what `graphql.encode_field` and `graphql.encode_aggregate`
//! write, from the result the compiled execute made.

use ops_pgexec::libpq::libpq;
use ops_pgexec::RawResult;
use pyo3::prelude::*;

use crate::nest::{Batch, Col};
use crate::pgraw::{without_python, PgRead};
use crate::{spec_of, surfaces, ColumnTuple, Source};

/// What the field answers.
enum Shape {
    /// Its rows, at most so many.
    Rows(Option<usize>),
    /// The one row a primary key names, or null.
    One,
    /// An aggregate under this name.
    Aggregate(String),
}

/// A root field as its plan was compiled.
pub struct KeptField {
    spec: Vec<Col>,
    shape: Shape,
    /// Each column's type oid and its kind for the reader, as the plan's own read had them.
    columns: Vec<(u32, i64)>,
    zone: Option<String>,
}

pub struct KeptAnswer {
    pub body: Vec<u8>,
    /// The rows written; None for an aggregate.
    pub rows: Option<u64>,
    /// The rows the source gave.
    pub read: u64,
}

impl KeptField {
    /// `columns` as `graphql.encode_field` takes them, `kind` `"rows"`, `"one"` or `"aggregate"`.
    pub fn new(
        columns: &Bound<'_, PyAny>,
        kind: &str,
        limit: Option<usize>,
        alias: Option<String>,
        read: Vec<(u32, i64)>,
        zone: Option<String>,
    ) -> PyResult<Self> {
        let shape = match (kind, alias) {
            ("rows", None) => Shape::Rows(limit),
            ("one", None) => Shape::One,
            ("aggregate", Some(alias)) => Shape::Aggregate(alias),
            _ => return Err(pyo3::exceptions::PyValueError::new_err(format!("not a root field's shape: {kind:?}"))),
        };
        Ok(Self { spec: spec_of(columns.extract::<Vec<ColumnTuple>>()?), shape, columns: read, zone })
    }

    /// How many cells `result` holds.
    pub fn cells(&self, result: &RawResult) -> usize {
        let Ok(l) = libpq() else { return 0 };
        // SAFETY: a live PGresult.
        unsafe { (l.ntuples)(result.as_ptr()) as usize * self.columns.len() }
    }

    /// The answer; None when the result is not as the plan's own was, holds a value only Python
    /// reads, or says something the answer must warn of (a to-one that matched several rows).
    pub fn encode(&self, result: RawResult) -> Option<KeptAnswer> {
        let l = libpq().ok()?;
        let at = result.as_ptr();
        // SAFETY: a live PGresult, its columns read within PQnfields.
        let read = unsafe {
            if (l.nfields)(at) as usize != self.columns.len()
                || (0..).zip(&self.columns).any(|(j, (oid, _))| (l.ftype)(at, j) != *oid)
            {
                return None;
            }
            (l.ntuples)(at) as u64
        };
        let results: &[RawResult] = if read == 0 { &[] } else { std::slice::from_ref(&result) };
        let kinds = self.columns.iter().map(|(_, kind)| *kind).collect();
        let source = Source::Pg(PgRead::of(results, self.zone.as_deref(), kinds).ok()?);
        let (body, rows) = without_python(|| {
            let batches = source.prepare(&self.spec).ok()?;
            self.written(&batches)
        })?;
        Some(KeptAnswer { body, rows, read })
    }

    fn written(&self, batches: &[Batch]) -> Option<(Vec<u8>, Option<u64>)> {
        let limit = match &self.shape {
            Shape::Aggregate(alias) => {
                return Some((surfaces::graphql_aggregate(batches, &self.spec, alias).ok()?, None));
            }
            Shape::Rows(limit) => *limit,
            Shape::One => None,
        };
        let (mut body, written) = surfaces::graphql_field(batches, &self.spec, limit).ok()?;
        if !written.truncated.is_empty() {
            return None;
        }
        if matches!(self.shape, Shape::One) {
            body = match written.rows {
                0 => b"null".to_vec(),
                1 => body[1..body.len() - 1].to_vec(),
                _ => return None, // Python refuses it
            };
        }
        Some((body, Some(written.rows as u64)))
    }
}
