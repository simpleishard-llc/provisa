//! REQ-2135, REQ-2194: `provisa._encoders.json.sparql`, a SPARQL answer written from a read's batches as
//! they come.

use std::collections::HashMap;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::given::{Cells, Given};
use crate::kept::Unwritten;
use crate::rdf::{Session, Term, Terms};
use crate::sparql::{self, Results};
use crate::triples::{self, Graph, Triples};
use encoder_cells::python::{py_err, EncodeError};
use encoder_cells::source::Source;

/// `({graph id: iri}, {label: (domain, table)})`: the names of a graph session's nodes.
type Names = (HashMap<String, String>, HashMap<String, (String, String)>);

fn terms(base: String, session: Option<Names>) -> Terms {
    Terms::new(base, session.map(|(iris, models)| Session { iris, models }))
}

fn refused(why: Unwritten) -> PyErr {
    EncodeError::new_err(match why {
        Unwritten::Refused(said) => said,
        Unwritten::Python => "a cell of the answer is not one its column's type has".to_string(),
    })
}

/// `read` given the batches of `source`, in turn.
fn each(source: Source, width: usize, mut read: impl FnMut(&Given) -> Result<(), Unwritten>) -> PyResult<()> {
    let mut one = |batch: &Given| {
        if batch.width() != width {
            return Err(PyValueError::new_err(format!("the rows have {} columns, not {width}", batch.width())));
        }
        read(batch).map_err(refused)
    };
    match source {
        Source::Arrow(batches) => batches.iter().try_for_each(|batch| one(&Given::arrow(batch).map_err(py_err)?)),
        Source::Rows(batches) => batches.into_iter().try_for_each(|cells| one(&Given::Cells(cells, Vec::new()))),
        Source::Pg(read) => {
            let batches = read.columns().map_err(py_err)?;
            batches.into_iter().try_for_each(|(cells, arena)| one(&Given::Cells(cells, arena.into_vec())))
        }
        Source::My(read) => read.columns().map_err(py_err)?.into_iter().try_for_each(|cells| one(&Given::Cells(cells, Vec::new()))),
    }
}

enum Body {
    Results(Results),
    Graph(Box<Graph>),
}

/// An answer being written: `push(batches) -> bytes` writes the rows of a read's next batches, `finish()
/// -> bytes` what follows the last; the pushes and the finish, one after another, are the answer.
#[pyclass(module = "provisa._encoders.json.sparql")]
struct Writer {
    body: Body,
    width: usize,
    begun: bool,
    /// The rows read.
    #[pyo3(get)]
    rows: u64,
    /// Whether one of them says a walk with no upper bound was cut.
    #[pyo3(get)]
    cut: bool,
}

impl Writer {
    fn new(body: Body, width: usize) -> Self {
        Self { body, width, begun: false, rows: 0, cut: false }
    }

    fn open(&mut self, out: &mut Vec<u8>) -> PyResult<()> {
        if !std::mem::replace(&mut self.begun, true) {
            match &self.body {
                Body::Results(results) => results.open(out),
                Body::Graph(graph) => graph.triples.open(out).map_err(refused)?,
            }
        }
        Ok(())
    }
}

#[pymethods]
impl Writer {
    fn push<'py>(&mut self, py: Python<'py>, batches: Source) -> PyResult<Bound<'py, PyBytes>> {
        let out = py.allow_threads(|| {
            let mut out = Vec::new();
            self.open(&mut out)?;
            let Self { body, rows, cut, width, .. } = self;
            each(batches, *width, |batch| {
                *cut |= match body {
                    Body::Results(results) => results.rows(&mut out, batch, batch.rows(), *rows)?,
                    Body::Graph(graph) => graph.rows(&mut out, batch)?,
                };
                *rows += batch.rows() as u64;
                Ok(())
            })?;
            Ok::<_, PyErr>(out)
        })?;
        Ok(PyBytes::new(py, &out))
    }

    /// `state([(s, p, o)]) -> bytes`: writes triples of IRIs and blank nodes (`_:` and a label).
    fn state<'py>(&mut self, py: Python<'py>, stated: Vec<(String, String, String)>) -> PyResult<Bound<'py, PyBytes>> {
        let mut out = Vec::new();
        self.open(&mut out)?;
        let Body::Graph(graph) = &mut self.body else { return Err(PyValueError::new_err("only a graph states triples")) };
        for (s, p, o) in &stated {
            graph.triples.push(&mut out, &Term::named(s), &Term::named(p), &Term::named(o)).map_err(refused)?;
        }
        Ok(PyBytes::new(py, &out))
    }

    /// `read(columns)`: the rows pushed after this are of another statement's `columns`.
    fn read(&mut self, columns: Vec<String>) -> PyResult<()> {
        let Body::Graph(graph) = &mut self.body else { return Err(PyValueError::new_err("only a graph is of several statements")) };
        graph.read(&columns);
        self.width = columns.len();
        Ok(())
    }

    fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let mut out = Vec::new();
        self.open(&mut out)?;
        match &self.body {
            Body::Results(results) => results.close(&mut out, self.rows),
            Body::Graph(graph) => graph.triples.close(&mut out),
        }
        Ok(PyBytes::new(py, &out))
    }

    /// The triples given, one repeated counted again.
    #[getter]
    fn triples(&self) -> u64 {
        match &self.body {
            Body::Results(_) => 0,
            Body::Graph(graph) => graph.triples.count,
        }
    }
}

/// `open_results(form, format, base, variables, columns, session=None) -> Writer`: a SELECT's or an
/// ASK's answer, in rdflib's name of its format. `columns`: the rows', a variable in none being unbound.
#[pyfunction]
#[pyo3(signature = (form, format, base, variables, columns, session=None))]
fn open_results(
    form: &str,
    format: &str,
    base: String,
    variables: Vec<String>,
    columns: Vec<String>,
    session: Option<Names>,
) -> PyResult<Writer> {
    let named = sparql::Form::named(form).zip(sparql::Format::named(format));
    let results = named.and_then(|(form, format)| Results::new(form, format, terms(base, session), variables, &columns));
    let results = results.ok_or_else(|| PyValueError::new_err(format!("no {form} of {columns:?} is written as {format:?}")))?;
    Ok(Writer::new(Body::Results(results), columns.len()))
}

/// `open_graph(format, base, prefixes, columns, session=None) -> Writer`: the triples of rows of `s`, `p`
/// and `o`, in rdflib's name of its format, under `prefixes`, each `(name, namespace)`.
#[pyfunction]
#[pyo3(signature = (format, base, prefixes, columns, session=None))]
fn open_graph(
    format: &str,
    base: String,
    prefixes: Vec<(String, String)>,
    columns: Vec<String>,
    session: Option<Names>,
) -> PyResult<Writer> {
    let format = triples::Format::named(format).ok_or_else(|| PyValueError::new_err(format!("no graph format {format:?}")))?;
    let graph = Graph::new(terms(base, session), &columns, Triples::new(format, &prefixes));
    Ok(Writer::new(Body::Graph(Box::new(graph)), columns.len()))
}

/// `pairs(batches, base, columns) -> [(s, o)]`: the IRIs the rows' `s` and `o` name, of each row that has
/// both.
#[pyfunction]
fn pairs(py: Python<'_>, batches: Source, base: String, columns: Vec<String>) -> PyResult<Vec<(String, String)>> {
    let at = |name: &str| sparql::column(&columns, name).ok_or_else(|| PyValueError::new_err(format!("the rows have no column {name:?}")));
    let (s, o) = (at("s")?, at("o")?);
    let terms = terms(base, None);
    let iri = |term: Option<Term<'static>>| match term {
        None => Ok(None),
        Some(Term::Iri(iri)) => Ok(Some(String::from_utf8(iri.into_owned()).expect("an IRI read is UTF-8"))),
        Some(_) => Err(Unwritten::Refused("a class, property or datatype of the ontology is not named by an IRI".into())),
    };
    py.allow_threads(|| {
        let mut out = Vec::new();
        each(batches, columns.len(), |batch| {
            for row in 0..batch.rows() {
                let (s, o) = (iri(terms.of(&*batch.cell(s, row)?)?)?, iri(terms.of(&*batch.cell(o, row)?)?)?);
                out.extend(s.zip(o));
            }
            Ok(())
        })?;
        Ok(out)
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Writer>()?;
    m.add_function(wrap_pyfunction!(open_results, m)?)?;
    m.add_function(wrap_pyfunction!(open_graph, m)?)?;
    m.add_function(wrap_pyfunction!(pairs, m)?)
}
