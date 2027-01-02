//! REQ-2194: the JSON encoders, provisa._encoders.json: GraphQL, the REST (OpenAPI) table endpoint
//! (JSON and CSV), JSON:API and OData, one submodule each. Each takes a read in the form it has,
//! its Arrow batches (zero-copy, the GIL released) or a row result's rows (`RowBatches`, read as
//! they are by pyrows.rs, REQ-2195), and the plan its router compiled, and writes the response body:
//! the nesting (one-to-many and many-to-one), the values on REQ-1867's exact-values contract
//! (a DECIMAL as a string of its digits, `infinity`, JSON only from json/jsonb columns, integers
//! by engine type, JSON numbers with their digits) and the surface's envelope. They share one value
//! model (`pyval`), conversion (`convert`) and writer (`pywrite`); the model, its readers and the
//! graph shapes are the cells crate's (rust/encoders/cells), which the PackStream encoder reads too.

mod convert;
mod field;
pub mod graph;
pub mod kept;
mod nest;
mod odata;
pub mod rdf;
mod rdf_writer;
pub mod sparql;
mod surfaces;
mod triples;
mod value;

use std::collections::HashMap;
use std::sync::Arc;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyModule};

use convert::{JsonPaths, Mode};
use encoder_cells::python::{py_err, EncodeError, ODataRefused, ResponseRefused, ValueRefused};
use encoder_cells::source::{RowBatches, Source};
use encoder_cells::{fmt, given, json, myraw, pgraw, pyrows, pyval, pywrite, rows, text};
use nest::Col;
use pyval::Res;

/// One column: `(field_name, nested_in, cardinality, is_agg, json, json_text, integer, number,
/// row_id, exact_decimals, json_decimals, built)`; `built` is None for a value that is parsed, else
/// whether JSON the engine built is checked before its bytes are written (`Mode::Built`).
type ColumnTuple = (String, Option<String>, Option<String>, bool, bool, Vec<String>, bool, bool, Option<RowIdName>, bool, Vec<String>, Option<bool>);

/// `ColumnRef.row_id`: `"number"` or `"row"`.
struct RowIdName(nest::RowId);

impl<'py> FromPyObject<'py> for RowIdName {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        match ob.extract::<String>()?.as_str() {
            "number" => Ok(RowIdName(nest::RowId::Number)),
            "row" => Ok(RowIdName(nest::RowId::Row)),
            other => Err(EncodeError::new_err(format!("a column's row_id is 'number' or 'row', not {other:?}"))),
        }
    }
}

fn spec_of(columns: Vec<ColumnTuple>) -> Vec<Col> {
    columns
        .into_iter()
        .map(|(field, nested_in, card, is_agg, json, json_text, integer, number, row_id, exact, json_decimals, built)| Col {
            row_id: row_id.map(|r| r.0),
            field,
            nested_in,
            one_to_many: card.as_deref() == Some("one-to-many"),
            is_agg,
            mode: if json {
                let paths = Arc::new(JsonPaths {
                    text: json_text.into_iter().map(String::into_bytes).collect(),
                    decimals: json_decimals.into_iter().map(String::into_bytes).collect(),
                    exact,
                });
                match built {
                    Some(checked) => Mode::Built { paths, checked },
                    None => Mode::Json(paths),
                }
            } else if integer {
                Mode::Integer
            } else if number {
                Mode::Number
            } else if exact {
                Mode::Convert
            } else {
                Mode::Digits
            },
        })
        .collect()
}

fn run<'py>(py: Python<'py>, f: impl FnOnce() -> Res<Vec<u8>> + Send) -> PyResult<Bound<'py, PyBytes>> {
    match py.allow_threads(f) {
        Ok(b) => Ok(PyBytes::new(py, &b)),
        Err(e) => Err(py_err(e)),
    }
}

/// The cells of a source's batches, as the surfaces read them.
fn prepare(source: Source, spec: &[Col]) -> Res<Vec<nest::Batch>> {
    match source {
        Source::Arrow(batches) => nest::prepare(&batches, spec),
        Source::Pg(read) => {
            let mut kept = Vec::new();
            for (columns, arena) in read.columns()? {
                let mut batches = prepare(Source::Rows(vec![columns]), spec)?;
                if let Some(b) = batches.first_mut() {
                    b.keep = arena.into_vec();
                }
                kept.append(&mut batches);
            }
            Ok(kept)
        }
        Source::My(read) => prepare(Source::Rows(read.columns()?), spec),
        Source::Rows(batches) => {
            let mut kept = Vec::with_capacity(batches.len());
            for mut columns in batches {
                // The plan's columns are the statement's first (as `nest::prepare` reads a batch).
                if columns.len() < spec.len() {
                    return pyval::err(format!("the row has {} columns, the plan {}", columns.len(), spec.len()));
                }
                columns.truncate(spec.len());
                kept.push(columns);
            }
            nest::prepare_rows(kept, spec)
        }
    }
}

/// `(rows, row count, {relationship: matched rows}, [truncated to-one path])`.
type FieldAnswer<'py> = (Bound<'py, PyBytes>, usize, HashMap<String, u64>, Vec<String>);

/// `graphql.encode_field(batches, columns, result_limit=None)`: a root field's rows, the JSON
/// array its answer holds (`{"data": {root_field: rows}}`), with what the rows said: how many,
/// each relationship's matched rows, and the to-one paths that matched several rows for a parent.
#[pyfunction]
#[pyo3(signature = (batches, columns, result_limit=None))]
fn encode_field<'py>(
    py: Python<'py>,
    batches: Source,
    columns: Vec<ColumnTuple>,
    result_limit: Option<usize>,
) -> PyResult<FieldAnswer<'py>> {
    let spec = spec_of(columns);
    let r = py.allow_threads(|| {
        let b = prepare(batches, &spec)?;
        surfaces::graphql_field(&b, &spec, result_limit)
    });
    let (body, w) = r.map_err(py_err)?;
    Ok((PyBytes::new(py, &body), w.rows, w.joined.into_iter().collect(), w.truncated))
}

/// `graphql.open_field(columns, result_limit=None) -> FieldWriter` (REQ-2399): `encode_field`
/// written in steps over rows ordered by the root key. `push(batches) -> bytes` answers the roots
/// the rows completed, `finish()` the rest and `encode_field`'s facts, `(rows, count, joined,
/// truncated)`; the pushes and the finish, concatenated, are `encode_field`'s rows byte for byte.
/// `held` is what the writer keeps between pushes (its open root), in entries and bytes.
#[pyclass(module = "provisa._encoders.json.graphql")]
struct FieldWriter {
    inner: field::FieldWriter,
}

#[pymethods]
impl FieldWriter {
    fn push<'py>(&mut self, py: Python<'py>, batches: Source) -> PyResult<Bound<'py, PyBytes>> {
        let inner = &mut self.inner;
        run(py, || {
            let b = prepare(batches, inner.spec())?;
            inner.push(&b)
        })
    }

    fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<FieldAnswer<'py>> {
        let inner = &mut self.inner;
        let (body, w) = py.allow_threads(|| inner.finish()).map_err(py_err)?;
        Ok((PyBytes::new(py, &body), w.rows, w.joined.into_iter().collect(), w.truncated))
    }

    #[getter]
    fn held(&self) -> usize {
        self.inner.held()
    }
}

#[pyfunction]
#[pyo3(signature = (columns, result_limit=None))]
fn open_field(columns: Vec<ColumnTuple>, result_limit: Option<usize>) -> FieldWriter {
    FieldWriter { inner: field::FieldWriter::open(spec_of(columns), result_limit) }
}

/// `graphql.open_statement(columns, exact) -> FieldWriter` (REQ-2404): the rows of a data route's
/// statement written in steps, each column by its name, whether its values are written as integers and
/// whether as the JSON their text holds, as `json_response.dumps` writes them (`kept::statement_columns`).
#[pyfunction]
fn open_statement(columns: Vec<(String, bool, bool)>, exact: bool) -> FieldWriter {
    FieldWriter { inner: field::FieldWriter::open(kept::statement_columns(columns, exact), None) }
}

/// `graphql.encode_aggregate(batches, columns, aggregate_alias) -> bytes`: an aggregate root
/// field's answer, `{aggregate_alias: {...}, "nodes": [...]}`.
#[pyfunction]
fn encode_aggregate<'py>(
    py: Python<'py>,
    batches: Source,
    columns: Vec<ColumnTuple>,
    aggregate_alias: String,
) -> PyResult<Bound<'py, PyBytes>> {
    let spec = spec_of(columns);
    run(py, || {
        let b = prepare(batches, &spec)?;
        surfaces::graphql_aggregate(&b, &spec, &aggregate_alias)
    })
}

/// `rest.encode(batches, columns, aggregate_alias=None) -> (bytes, [truncated path])`: the REST
/// table endpoint's `{"data": rows}` (a read or a group-by), or `{"data": aggregate}`.
#[pyfunction]
#[pyo3(signature = (batches, columns, aggregate_alias=None))]
fn encode_rest<'py>(
    py: Python<'py>,
    batches: Source,
    columns: Vec<ColumnTuple>,
    aggregate_alias: Option<String>,
) -> PyResult<(Bound<'py, PyBytes>, Vec<String>)> {
    let spec = spec_of(columns);
    let r = py.allow_threads(|| {
        let b = prepare(batches, &spec)?;
        surfaces::rest(&b, &spec, aggregate_alias.as_deref())
    });
    let (body, w) = r.map_err(py_err)?;
    Ok((PyBytes::new(py, &body), w.truncated))
}

/// `rest.encode_csv(batches, columns) -> (bytes, [truncated path])`: the REST table endpoint's
/// `text/csv` answer.
#[pyfunction]
fn encode_rest_csv<'py>(
    py: Python<'py>,
    batches: Source,
    columns: Vec<ColumnTuple>,
) -> PyResult<(Bound<'py, PyBytes>, Vec<String>)> {
    let spec = spec_of(columns);
    let r = py.allow_threads(|| {
        let b = prepare(batches, &spec)?;
        surfaces::rest_csv(&b, &spec)
    });
    let (body, truncated) = r.map_err(py_err)?;
    Ok((PyBytes::new(py, &body), truncated))
}

/// What a document's rows make of it, and the to-one paths that matched several rows.
pub(crate) type Writes = dyn Fn(&[nest::Batch], &[Col]) -> Res<(Vec<u8>, Vec<String>)> + Send + Sync;

/// A document as its router planned it, all but the rows: written from a read's batches here, and
/// from a kept read's by the compiled HTTP adapter (`kept::KeptField::of_document`, REQ-2404).
#[pyclass(frozen, module = "provisa._encoders.json")]
pub struct Document {
    pub(crate) spec: Vec<Col>,
    pub(crate) writes: Arc<Writes>,
    /// Whether it is of one row, which its router answers otherwise when there is none.
    pub(crate) of_one: bool,
}

#[pymethods]
impl Document {
    /// `write(batches) -> (bytes, [truncated path])`.
    fn write<'py>(&self, py: Python<'py>, batches: Source) -> PyResult<(Bound<'py, PyBytes>, Vec<String>)> {
        let written = py.allow_threads(|| (self.writes)(&prepare(batches, &self.spec)?, &self.spec));
        let (body, truncated) = written.map_err(py_err)?;
        Ok((PyBytes::new(py, &body), truncated))
    }
}

/// `jsonapi.document(...) -> Document`: a JSON:API table read's compound document; `truncation` is
/// `(code, message)` of the warning a truncated to-one path raises, `{path}` in the message where
/// its path goes.
#[pyfunction]
#[pyo3(signature = (
    columns, *, resource_type, page_size, page_number, probe, total, id_columns,
    scalar_names, rel_names, rel_links, asked, rel_scalar_names, includes, include_keys, base_path,
    link_params, truncation, warnings=None, include_fields=None, include_names=None, single=false
))]
#[allow(clippy::too_many_arguments)]
fn jsonapi_document(
    columns: Vec<ColumnTuple>,
    resource_type: String,
    page_size: usize,
    page_number: usize,
    probe: bool,
    total: Option<i64>,
    id_columns: Vec<String>,
    scalar_names: HashMap<String, String>,
    rel_names: Vec<(String, String)>,
    rel_links: Vec<(String, String)>,
    asked: Vec<String>,
    rel_scalar_names: HashMap<String, HashMap<String, String>>,
    includes: Vec<String>,
    include_keys: HashMap<String, Vec<String>>,
    base_path: String,
    link_params: Vec<(String, String)>,
    truncation: (String, String),
    warnings: Option<Vec<u8>>,
    include_fields: Option<HashMap<String, Vec<String>>>,
    include_names: Option<HashMap<String, surfaces::IncludeNames>>,
    single: bool,
) -> Document {
    let a = surfaces::JsonApi {
        single,
        include_fields: include_fields.unwrap_or_default(),
        include_names: include_names.unwrap_or_default(),
        resource_type,
        page_size,
        page_number,
        probe,
        total,
        id_columns,
        scalar_names,
        rel_names,
        rel_links,
        asked,
        rel_scalar_names,
        includes,
        include_keys,
        base_path,
        link_params,
        warnings,
        truncation,
    };
    Document { spec: spec_of(columns), writes: Arc::new(move |batches, spec| surfaces::jsonapi(batches, spec, &a)), of_one: single }
}

/// `jsonapi.group_by_document(...) -> Document`: JSON:API `?groupBy=`.
#[pyfunction]
#[pyo3(signature = (columns, *, resource_type, scalar_names, rel_names, rel_scalar_names))]
fn jsonapi_group_by_document(
    columns: Vec<ColumnTuple>,
    resource_type: String,
    scalar_names: HashMap<String, String>,
    rel_names: Vec<(String, String)>,
    rel_scalar_names: HashMap<String, HashMap<String, String>>,
) -> Document {
    let writes = move |batches: &[nest::Batch], spec: &[Col]| {
        let body = surfaces::jsonapi_group_by(batches, spec, &resource_type, &scalar_names, &rel_names, &rel_scalar_names)?;
        Ok((body, Vec::new()))
    };
    Document { spec: spec_of(columns), writes: Arc::new(writes), of_one: false }
}

/// `jsonapi.aggregate_document(columns, aggregate_alias) -> Document`: JSON:API `?aggregate`.
#[pyfunction]
fn jsonapi_aggregate_document(columns: Vec<ColumnTuple>, aggregate_alias: String) -> Document {
    let writes = move |batches: &[nest::Batch], spec: &[Col]| Ok((surfaces::jsonapi_aggregate(batches, spec, &aggregate_alias)?, Vec::new()));
    Document { spec: spec_of(columns), writes: Arc::new(writes), of_one: false }
}

/// An OData entity level: `(set name, {property: edm name}, fields, [navigation])`; a
/// navigation: `(name, collection, page, parent_key, link_query, target entity)`.
fn entity_of(t: &Bound<'_, PyAny>) -> PyResult<odata::Entity> {
    let (name, types, fields, plans): (String, HashMap<String, String>, Vec<String>, Vec<Bound<'_, PyAny>>) = t.extract()?;
    let mut tm = HashMap::new();
    for (k, v) in types {
        tm.insert(k, odata::Edm::parse(&v).map_err(py_err)?);
    }
    let mut navs = Vec::new();
    for p in plans {
        let (n, collection, page, parent_key, link_query, target): (String, bool, usize, Vec<String>, String, Bound<'_, PyAny>) = p.extract()?;
        navs.push(odata::Nav { name: n, collection, page, parent_key, link_query, target: entity_of(&target)? });
    }
    Ok(odata::Entity::new(name, tm, fields, navs))
}

/// Each of `names` as an OData read's row has it: converted, nested in nothing.
fn plain_columns(names: &[String]) -> Vec<Col> {
    let column = |n: &String| Col { field: n.clone(), nested_in: None, one_to_many: false, is_agg: false, mode: Mode::Convert, row_id: None };
    names.iter().map(column).collect()
}

/// `odata.document(names, entity, *, context, count, page, next_link, root, warnings=None) ->
/// Document`: an entity set read's.
#[pyfunction]
#[pyo3(signature = (names, entity, *, context, count, page, next_link, root, warnings=None))]
#[allow(clippy::too_many_arguments)]
fn odata_document(
    names: Vec<String>,
    entity: Bound<'_, PyAny>,
    context: String,
    count: Option<i64>,
    page: usize,
    next_link: String,
    root: String,
    warnings: Option<Vec<u8>>,
) -> PyResult<Document> {
    let r = odata::Read { context, count, warnings, page, next_link, root, entity: entity_of(&entity)? };
    let spec = plain_columns(&names);
    Ok(Document { spec, writes: Arc::new(move |batches, _| Ok((odata::read(batches, &names, &r)?, Vec::new()))), of_one: false })
}

/// `odata.navigation_document(names, entity, *, context, name, root, warnings=None) -> Document`: a
/// navigation read's, the first row's `name` list as its value.
#[pyfunction]
#[pyo3(signature = (names, entity, *, context, name, root, warnings=None))]
fn odata_navigation_document(
    names: Vec<String>,
    entity: Bound<'_, PyAny>,
    context: String,
    name: String,
    root: String,
    warnings: Option<Vec<u8>>,
) -> PyResult<Document> {
    let n = odata::Navigate { context, warnings, root, entity: entity_of(&entity)?, name };
    let spec = plain_columns(&names);
    Ok(Document { spec, writes: Arc::new(move |batches, _| Ok((odata::navigation(batches, &names, &n)?, Vec::new()))), of_one: true })
}

/// `f` in `m` as `name`.
fn add_as<'py>(m: &Bound<'py, PyModule>, f: Bound<'py, pyo3::types::PyCFunction>, name: &str) -> PyResult<()> {
    m.add(name, f)
}

/// `holds_list_of(text, n) -> bool`: whether JSON text holds a list of exactly `n` entries, at any
/// depth (`json::holds_list_of`).
#[pyfunction]
fn holds_list_of(text: &str, n: usize) -> bool {
    json::holds_list_of(text.as_bytes(), n)
}

/// `sparql.written(form, format, base, variables, columns, rows) -> bytes | None`: the answer of a
/// SELECT or an ASK to `variables` of `rows` (each a list of cells by column, the JSON text of an RDF
/// term or None) as the compiled adapter writes it (`sparql::written`); None where Python writes it.
#[pyfunction]
fn sparql_written<'py>(
    py: Python<'py>,
    form: &str,
    format: &str,
    base: String,
    variables: Vec<String>,
    columns: Vec<String>,
    rows: Vec<Vec<Option<String>>>,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    let form = sparql::Form::named(form).ok_or_else(|| PyValueError::new_err(format!("no form {form:?}")))?;
    let format = sparql::Format::named(format).ok_or_else(|| PyValueError::new_err(format!("no format {format:?}")))?;
    Ok(sparql::written(form, format, base, variables, columns, rows).map(|out| PyBytes::new(py, &out)))
}

/// A submodule of `parent` named `name`, registered in sys.modules under its qualified name: the
/// only place the import system finds an extension's submodules.
fn submodule<'py>(parent: &Bound<'py, PyModule>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let py = parent.py();
    let qualified = format!("{}.{}", parent.name()?, name);
    let m = PyModule::new(py, name)?;
    m.setattr("__name__", &qualified)?;
    parent.add(name, &m)?;
    py.import("sys")?.getattr("modules")?.set_item(&qualified, &m)?;
    Ok(m)
}

/// provisa._encoders.json, built under `qualified` (its name in sys.modules), with its submodules
/// graphql, rest, jsonapi and odata; rust/encoders registers it.
pub fn module<'py>(py: Python<'py>, qualified: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, "json")?;
    m.setattr("__name__", qualified)?;
    m.add("EncodeError", py.get_type::<EncodeError>())?;
    m.add("ValueRefused", py.get_type::<ValueRefused>())?;
    m.add("ResponseRefused", py.get_type::<ResponseRefused>())?;
    m.add("ODataRefused", py.get_type::<ODataRefused>())?;
    m.add_class::<RowBatches>()?;
    m.add_class::<Document>()?;
    m.add_class::<value::ValueWriter>()?;
    m.add_function(wrap_pyfunction!(holds_list_of, &m)?)?;
    m.add_function(wrap_pyfunction!(pyrows::prepare, &m)?)?;
    m.add_class::<pgraw::PgBatches>()?;
    m.add_class::<myraw::MyBatches>()?;
    m.add_function(wrap_pyfunction!(pgraw::prepare_pg, &m)?)?;
    m.add_class::<rows::RowsShape>()?;
    m.add("PG_RAW_OIDS", pgraw::RAW_OIDS.to_vec())?;
    // Registered first, so each submodule's qualified name is the json module's.
    py.import("sys")?.getattr("modules")?.set_item(qualified, &m)?;
    let graphql = submodule(&m, "graphql")?;
    add_as(&graphql, wrap_pyfunction!(encode_field, &graphql)?, "encode_field")?;
    add_as(&graphql, wrap_pyfunction!(encode_aggregate, &graphql)?, "encode_aggregate")?;
    add_as(&graphql, wrap_pyfunction!(open_field, &graphql)?, "open_field")?;
    add_as(&graphql, wrap_pyfunction!(open_statement, &graphql)?, "open_statement")?;
    graphql.add_class::<FieldWriter>()?;
    let rest = submodule(&m, "rest")?;
    add_as(&rest, wrap_pyfunction!(encode_rest, &rest)?, "encode")?;
    add_as(&rest, wrap_pyfunction!(encode_rest_csv, &rest)?, "encode_csv")?;
    let jsonapi = submodule(&m, "jsonapi")?;
    add_as(&jsonapi, wrap_pyfunction!(jsonapi_document, &jsonapi)?, "document")?;
    add_as(&jsonapi, wrap_pyfunction!(jsonapi_group_by_document, &jsonapi)?, "group_by_document")?;
    add_as(&jsonapi, wrap_pyfunction!(jsonapi_aggregate_document, &jsonapi)?, "aggregate_document")?;
    let odata = submodule(&m, "odata")?;
    add_as(&odata, wrap_pyfunction!(odata_document, &odata)?, "document")?;
    add_as(&odata, wrap_pyfunction!(odata_navigation_document, &odata)?, "navigation_document")?;
    let sparql = submodule(&m, "sparql")?;
    add_as(&sparql, wrap_pyfunction!(sparql_written, &sparql)?, "written")?;
    rdf_writer::register(&sparql)?;
    Ok(m)
}
