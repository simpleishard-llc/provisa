//! `provisa._encoders.packstream`: Python's own values and rows written as Bolt's, read where they
//! are, and a read's batches given to `records` with the GIL released.

use std::borrow::Cow;
use std::collections::HashMap;

use pyo3::exceptions::{PyAssertionError, PyIndexError, PyOverflowError, PyRecursionError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::GILOnceCell;
use pyo3::types::{
    PyBool, PyBytes, PyDate, PyDateAccess, PyDateTime, PyDelta, PyDeltaAccess, PyDict, PyFloat, PyInt, PyList, PyModule,
    PyString, PyTime, PyTimeAccess, PyTuple, PyType, PyTzInfoAccess,
};

use encoder_cells::pyval::{clock_us, days, Dt, Reader, Tz, DAY_US, P};
use encoder_cells::rows::Kind;
use encoder_cells::shapes::{Held, Holds, Unwritten};
use encoder_cells::source::Source;

use crate::pack::{self, Ends, Form, Zone};
use crate::records::{Batch, Cells, Records};

/// Values nest no deeper than this: Python's own limit for a function that calls itself.
const MAX_DEPTH: usize = 1_000;

/// The classes a value is told by, looked up once in a process (REQ-2403).
struct Classes {
    decimal: Py<PyType>,
    duration: Py<PyType>,
    point: Py<PyType>,
    zoneinfo: Py<PyType>,
}

static CLASSES: GILOnceCell<Classes> = GILOnceCell::new();

impl Classes {
    fn get(py: Python<'_>) -> PyResult<&'static Self> {
        CLASSES.get_or_try_init(py, || {
            let class = |module: &str, name: &str| -> PyResult<Py<PyType>> {
                Ok(py.import(module)?.getattr(name)?.downcast_into::<PyType>()?.unbind())
            };
            Ok(Classes {
                decimal: class("decimal", "Decimal")?,
                duration: class("provisa.gql.temporal", "Duration")?,
                point: class("provisa.gql.spatial", "Point")?,
                zoneinfo: class("zoneinfo", "ZoneInfo")?,
            })
        })
    }
}

/// Load the classes now: the worker calls this before it reports ready, so the first answer does not
/// pay for the imports.
#[pyfunction]
fn prepare(py: Python<'_>) -> PyResult<()> {
    Classes::get(py).map(|_| ())
}

fn form_of(version: (u8, u8)) -> PyResult<Form> {
    Form::of(version.0).ok_or_else(|| PyValueError::new_err(format!("Bolt {}.{} is not spoken here", version.0, version.1)))
}

/// Writes Python's values.
struct Values<'py> {
    py: Python<'py>,
    classes: &'static Classes,
    form: Form,
}

impl<'py> Values<'py> {
    fn new(py: Python<'py>, form: Form) -> PyResult<Self> {
        Ok(Self { py, classes: Classes::get(py)?, form })
    }

    fn value(&self, out: &mut Vec<u8>, v: &Bound<'py, PyAny>, depth: usize) -> PyResult<()> {
        if v.is_none() {
            pack::null(out);
        } else if let Ok(s) = v.downcast::<PyString>() {
            pack::text(out, s.to_str()?.as_bytes());
        } else if let Ok(b) = v.downcast::<PyBool>() {
            pack::boolean(out, b.is_true());
        } else if v.is_instance_of::<PyInt>() {
            pack::int(out, whole(v)?);
        } else if let Ok(f) = v.downcast::<PyFloat>() {
            pack::float(out, f.value());
        } else if let Ok(d) = v.downcast::<PyDict>() {
            self.dict(out, d, depth)?;
        } else if let Ok(items) = v.downcast::<PyList>() {
            deeper(depth)?;
            pack::list(out, items.len());
            for item in items.iter() {
                self.value(out, &item, depth + 1)?;
            }
        } else if v.is_instance(self.classes.decimal.bind(self.py))? {
            // REQ-1961: Bolt has no exact decimal; it is the string of its exact digits.
            let digits = v.call_method1(intern!(self.py, "__format__"), (intern!(self.py, "f"),))?;
            pack::text(out, digits.downcast::<PyString>()?.to_str()?.as_bytes());
        } else if let Ok(b) = v.downcast::<PyBytes>() {
            pack::bytes(out, b.as_bytes());
        } else if !self.temporal_or_spatial(out, v)? {
            // Of no type Bolt has: its text.
            pack::text(out, v.str()?.to_str()?.as_bytes());
        }
        Ok(())
    }

    /// A temporal or spatial value as its structure (REQ-2173); false, and nothing written, for any
    /// other.
    fn temporal_or_spatial(&self, out: &mut Vec<u8>, v: &Bound<'py, PyAny>) -> PyResult<bool> {
        let py = self.py;
        if let Ok(at) = v.downcast::<PyDateTime>() {
            let day = days(at.get_year().into(), at.get_month(), at.get_day());
            let local = day * DAY_US + clock_us(at.get_hour(), at.get_minute(), at.get_second(), at.get_microsecond());
            let name;
            let zone = match at.get_tzinfo() {
                None => Zone::Local,
                Some(tz) => {
                    let offset = offset_of(v)?;
                    if tz.is_instance(self.classes.zoneinfo.bind(py))? {
                        name = tz.getattr(intern!(py, "key"))?;
                        // A zone read from a file has no name, and Bolt no form for it.
                        Zone::Named(name.downcast::<PyString>()?.to_str()?, offset)
                    } else {
                        Zone::Offset(offset)
                    }
                }
            };
            pack::date_time(out, self.form, local, zone);
        } else if let Ok(d) = v.downcast::<PyDate>() {
            pack::date(out, days(d.get_year().into(), d.get_month(), d.get_day()));
        } else if let Ok(t) = v.downcast::<PyTime>() {
            let us = clock_us(t.get_hour(), t.get_minute(), t.get_second(), t.get_microsecond());
            let offset = t.get_tzinfo().map(|_| offset_of(v)).transpose()?;
            pack::time(out, us, offset.map(|us| us / 1_000_000));
        } else if v.is_instance(self.classes.duration.bind(py))? {
            let part = |name| whole(&v.getattr(name)?);
            pack::duration(out, part(intern!(py, "months"))?, part(intern!(py, "days"))?, part(intern!(py, "micros"))?);
        } else if v.is_instance(self.classes.point.bind(py))? {
            let coordinates: Vec<f64> = v.getattr(intern!(py, "coordinates"))?.extract()?;
            if !pack::point(out, whole(&v.getattr(intern!(py, "srid"))?)?, &coordinates) {
                return Err(PyValueError::new_err("a point has two coordinates or three"));
            }
        } else {
            return Ok(false);
        }
        Ok(true)
    }

    fn dict(&self, out: &mut Vec<u8>, d: &Bound<'py, PyDict>, depth: usize) -> PyResult<()> {
        deeper(depth)?;
        let py = self.py;
        let has = |name| d.contains(name);
        // A node, a relationship and a path as `gql.assembler.to_serializable` gives them.
        let starts = has(intern!(py, "startNode"))?;
        if !starts && has(intern!(py, "id"))? && has(intern!(py, "label"))? && has(intern!(py, "properties"))? {
            return self.node(out, d, depth);
        }
        if starts && has(intern!(py, "endNode"))? && has(intern!(py, "identity"))? && has(intern!(py, "type"))? {
            return self.edge(out, d, depth);
        }
        if has(intern!(py, "nodes"))? && has(intern!(py, "edges"))? {
            return self.path(out, d, depth);
        }
        pack::map(out, d.len());
        for (name, value) in d.iter() {
            self.value(out, &name, depth + 1)?;
            self.value(out, &value, depth + 1)?;
        }
        Ok(())
    }

    fn node(&self, out: &mut Vec<u8>, d: &Bound<'py, PyDict>, depth: usize) -> PyResult<()> {
        let py = self.py;
        let number = element_number(&asked(d, intern!(py, "id"))?)?;
        pack::open_node(out, self.form, number);
        // A graph session's node names every label it carries (REQ-2176, ephemeral.seam.answered).
        match d.get_item(intern!(py, "labels"))? {
            Some(labels) if labels.is_instance_of::<PyList>() => self.value(out, &labels, depth + 1)?,
            _ => {
                let label = asked(d, intern!(py, "label"))?;
                pack::labels(out, label.downcast::<PyString>()?.to_str()?.as_bytes());
            }
        }
        self.properties(out, d, depth)?;
        pack::close_node(out, self.form, number);
        Ok(())
    }

    fn edge(&self, out: &mut Vec<u8>, d: &Bound<'py, PyDict>, depth: usize) -> PyResult<()> {
        let py = self.py;
        let id_of = |end: &Bound<'py, PyString>| element_number(&asked(d, end)?.get_item(intern!(py, "id"))?);
        let of = Ends {
            number: element_number(&asked(d, intern!(py, "identity"))?)?,
            start: id_of(intern!(py, "startNode"))?,
            end: id_of(intern!(py, "endNode"))?,
        };
        pack::open_edge(out, self.form, of);
        self.kind(out, d, depth)?;
        self.properties(out, d, depth)?;
        pack::close_edge(out, self.form, of);
        Ok(())
    }

    fn path(&self, out: &mut Vec<u8>, d: &Bound<'py, PyDict>, depth: usize) -> PyResult<()> {
        let py = self.py;
        let list = |name| Ok::<_, PyErr>(asked(d, name)?.downcast_into::<PyList>()?);
        let (nodes, edges) = (list(intern!(py, "nodes"))?, list(intern!(py, "edges"))?);
        pack::path(out);
        pack::list(out, nodes.len());
        for node in nodes.iter() {
            self.value(out, &node, depth + 1)?;
        }
        pack::list(out, edges.len());
        let mut forward = Vec::with_capacity(edges.len());
        for (at, edge) in edges.iter().enumerate() {
            let edge = edge.downcast_into::<PyDict>()?;
            let id = intern!(py, "id");
            let from = nodes.get_item(at).map_err(|_| PyIndexError::new_err("a path has a relationship from no node"))?;
            forward.push(asked(&edge, intern!(py, "startNode"))?.get_item(id)?.eq(from.get_item(id)?)?);
            let number = element_number(&asked(&edge, intern!(py, "identity"))?)?;
            pack::open_unbound(out, self.form, number);
            self.kind(out, &edge, depth)?;
            self.properties(out, &edge, depth)?;
            pack::close_unbound(out, self.form, number);
        }
        pack::steps(out, forward.into_iter());
        Ok(())
    }

    /// A relationship's type.
    fn kind(&self, out: &mut Vec<u8>, d: &Bound<'py, PyDict>, depth: usize) -> PyResult<()> {
        match d.get_item(intern!(self.py, "type"))? {
            Some(kind) => self.value(out, &kind, depth + 1),
            None => {
                pack::text(out, b"");
                Ok(())
            }
        }
    }

    /// The properties of an element that hold a value.
    fn properties(&self, out: &mut Vec<u8>, d: &Bound<'py, PyDict>, depth: usize) -> PyResult<()> {
        let held = match d.get_item(intern!(self.py, "properties"))? {
            Some(held) if held.is_truthy()? => held.downcast_into::<PyDict>()?,
            _ => {
                pack::map(out, 0);
                return Ok(());
            }
        };
        if held.values().iter().all(|value| !value.is_none()) {
            return self.dict(out, &held, depth + 1);
        }
        let of = PyDict::new(self.py);
        for (name, value) in held.iter().filter(|(_, value)| !value.is_none()) {
            of.set_item(name, value)?;
        }
        self.dict(out, &of, depth + 1)
    }
}

fn deeper(depth: usize) -> PyResult<()> {
    if depth < MAX_DEPTH {
        return Ok(());
    }
    Err(PyRecursionError::new_err("a value nests deeper than a Bolt message is written"))
}

/// A whole number; one past 64 bits is refused with `struct.error`, which `struct.pack` raised.
fn whole(v: &Bound<'_, PyAny>) -> PyResult<i64> {
    let py = v.py();
    v.extract().or_else(|e| {
        if !e.is_instance_of::<PyOverflowError>(py) {
            return Err(e);
        }
        let error = py.import(intern!(py, "struct"))?.getattr(intern!(py, "error"))?;
        Err(PyErr::from_value(error.call1(("a whole number past 64 bits has no form in Bolt",))?))
    })
}

fn asked<'py>(d: &Bound<'py, PyDict>, name: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyAny>> {
    d.as_any().get_item(name)
}

/// The number a node or a relationship was answered with (`ephemeral.seam.identified`): its
/// registered one (REQ-394), or a graph session's own. One still named by its identity is refused:
/// a number made of its text would differ on each worker, and could be another's.
fn element_number(v: &Bound<'_, PyAny>) -> PyResult<i64> {
    if v.is_instance_of::<PyInt>() && !v.is_instance_of::<PyBool>() {
        return whole(v);
    }
    Err(PyValueError::new_err(format!("a node or relationship of the answer has no number: {}", v.repr()?.to_str()?)))
}

/// The offset from UTC of a time or a date time with a zone, in microseconds.
fn offset_of(v: &Bound<'_, PyAny>) -> PyResult<i64> {
    let offset = v.call_method0(intern!(v.py(), "utcoffset"))?;
    if offset.is_none() {
        return Err(PyAssertionError::new_err("a time in a zone that has no offset without its date"));
    }
    let offset = offset.downcast::<PyDelta>()?;
    Ok(i64::from(offset.get_days()) * DAY_US + i64::from(offset.get_seconds()) * 1_000_000 + i64::from(offset.get_microseconds()))
}

/// `pack(value, version) -> bytes`: a value as Bolt `version` has it.
#[pyfunction]
#[pyo3(name = "pack")]
fn pack_value<'py>(value: &Bound<'py, PyAny>, version: (u8, u8)) -> PyResult<Bound<'py, PyBytes>> {
    let mut out = Vec::new();
    Values::new(value.py(), form_of(version)?)?.value(&mut out, value, 0)?;
    Ok(PyBytes::new(value.py(), &out))
}

/// `message(signature, fields, version) -> bytes`: a message, not yet in chunks.
#[pyfunction]
fn message<'py>(signature: u8, fields: &Bound<'py, PyTuple>, version: (u8, u8)) -> PyResult<Bound<'py, PyBytes>> {
    let count = u8::try_from(fields.len()).ok().filter(|n| *n < 16);
    let count = count.ok_or_else(|| PyTypeError::new_err("a message has at most 15 fields"))?;
    let values = Values::new(fields.py(), form_of(version)?)?;
    let mut out = Vec::new();
    pack::message(&mut out, signature, count);
    for field in fields.iter() {
        values.value(&mut out, &field, 0)?;
    }
    Ok(PyBytes::new(fields.py(), &out))
}

/// `records(rows, start, count, version) -> (bytes, rows written)`: the RECORD messages, in their
/// chunks, of at most `count` of `rows` from the one at `start`. A row that cannot be written ends
/// them before it; when it is the first, its refusal is raised.
#[pyfunction]
fn records<'py>(rows: &Bound<'py, PyList>, start: usize, count: usize, version: (u8, u8)) -> PyResult<(Bound<'py, PyBytes>, usize)> {
    let py = rows.py();
    let values = Values::new(py, form_of(version)?)?;
    let mut out = Vec::new();
    let mut written = 0;
    while written < count && start + written < rows.len() {
        let from = pack::frame(&mut out);
        pack::message(&mut out, pack::RECORD, 1);
        match values.value(&mut out, &rows.get_item(start + written)?, 0) {
            Ok(()) => pack::framed(&mut out, from),
            Err(refused) if written == 0 => return Err(refused),
            Err(_) => {
                out.truncate(from);
                break;
            }
        }
        written += 1;
    }
    Ok((PyBytes::new(py, &out), written))
}

type Kinds<'py> = Bound<'py, PyDict>;

/// `Read(batches, columns, list_limit=None, offsets=False)`: a read's batches as an engine gave them (its Arrow
/// batches, or a PgBatches, a MyBatches or a RowBatches), `columns` each one's name and what it holds
/// (`Holds::named`), `list_limit` the entries at which a list may have been cut, `offsets` whether an
/// instant in a named zone is told by its offset there, as the PostgreSQL engine's rows hold one.
///
/// What only Python writes is None from either method: the answer is then Python's, whole.
#[pyclass(frozen, module = "provisa._encoders.packstream")]
struct Read {
    records: Records,
    batches: Vec<Given>,
    /// Whether Bolt's form of every cell can be told from the cell.
    told: bool,
    /// What the cells borrow from. Dropped after them.
    _of: Py<PyAny>,
}

enum Given {
    Arrow(Batch),
    /// The cells, and the buffer some of them borrow.
    Cells(Vec<Vec<P<'static>>>, #[allow(dead_code)] Vec<u8>),
}

impl Cells for Given {
    fn rows(&self) -> usize {
        match self {
            Given::Arrow(batch) => batch.rows(),
            Given::Cells(cells, _) => cells.rows(),
        }
    }

    fn cell(&self, column: usize, row: usize) -> Result<Cow<'_, P<'_>>, Unwritten> {
        match self {
            Given::Arrow(batch) => batch.cell(column, row),
            Given::Cells(cells, _) => cells.cell(column, row),
        }
    }
}

impl Given {
    /// The cells read of a result that is not Arrow.
    fn cells(&mut self) -> Option<&mut Vec<Vec<P<'static>>>> {
        match self {
            Given::Arrow(_) => None,
            Given::Cells(cells, _) => Some(cells),
        }
    }
}

/// `change` made of the value of a cell, or of each in a list.
fn each(cell: &mut P<'static>, change: &mut impl FnMut(&mut P<'static>)) {
    match cell {
        P::List(items) => items.iter_mut().for_each(|item| each(item, change)),
        value => change(value),
    }
}

fn at_offset(p: &mut P<'static>) {
    if let P::Dt(Dt { offset: Some(offset), tz, .. }) = p {
        *tz = Tz::Py(*offset);
    }
}

/// PostgreSQL's types inet and cidr, by oid.
const ADDRESS: i64 = 869;
const NETWORK: i64 = 650;

/// An address or a network as the text of the `ipaddress` value a row holds: PostgreSQL's, but for
/// an IPv4 address at the end of an IPv6 one that is not mapped to it (`::ffff:`), which is two more
/// groups, and for a network inside an array, whose length the cell leaves off when it is whole.
fn address(p: &mut P<'static>, network: bool) {
    let P::Str(text) = p else { return };
    let text = std::str::from_utf8(text).expect("PostgreSQL's text of an address is ASCII");
    let (at, length) = text.split_once('/').map_or((text, None), |(at, length)| (at, Some(length)));
    let sixth = at.contains(':');
    let mut said = if sixth && at.contains('.') { at.parse::<std::net::Ipv6Addr>().expect("an IPv6 address").to_string() } else { at.to_string() };
    if let Some(length) = length.or(network.then_some(if sixth { "128" } else { "32" })) {
        said.push('/');
        said.push_str(length);
    }
    *p = P::owned_str(said);
}

fn given(source: Source) -> Result<Vec<Given>, encoder_cells::pyval::Error> {
    Ok(match source {
        Source::Arrow(batches) => {
            let read = |batch: arrow::array::RecordBatch| {
                let schema = batch.schema();
                let columns = schema.fields().iter().zip(batch.columns()).map(|(field, column)| Reader::new(field, column));
                Ok(Given::Arrow(Batch { columns: columns.collect::<Result<_, _>>()?, rows: batch.num_rows() }))
            };
            batches.into_iter().map(read).collect::<Result<_, _>>()?
        }
        Source::Rows(batches) => batches.into_iter().map(|cells| Given::Cells(cells, Vec::new())).collect(),
        Source::Pg(read) => {
            let batch = |(mut cells, arena): (Vec<Vec<P<'static>>>, encoder_cells::pgraw::Arena)| {
                for (column, kind) in cells.iter_mut().zip(read.kinds()) {
                    if let Kind::Type(kind) = kind {
                        if let ADDRESS | NETWORK = kind.abs() {
                            column.iter_mut().for_each(|cell| each(cell, &mut |p| address(p, kind.abs() == NETWORK)));
                        }
                    }
                }
                Given::Cells(cells, arena.into_vec())
            };
            read.columns()?.into_iter().map(batch).collect()
        }
        Source::My(read) => read.columns()?.into_iter().map(|cells| Given::Cells(cells, Vec::new())).collect(),
    })
}

fn width(batch: &Given) -> usize {
    match batch {
        Given::Arrow(batch) => batch.columns.len(),
        Given::Cells(cells, _) => cells.len(),
    }
}

#[pymethods]
impl Read {
    #[new]
    #[pyo3(signature = (batches, columns, list_limit=None, offsets=false))]
    fn new(batches: &Bound<'_, PyAny>, columns: Vec<(String, String)>, list_limit: Option<usize>, offsets: bool) -> PyResult<Self> {
        let holds = |(name, holds): (String, String)| match Holds::named(&holds) {
            Some(holds) => Ok((name, holds)),
            None => Err(PyValueError::new_err(format!("no column holds {holds:?}"))),
        };
        let records = Records::of(columns.into_iter().map(holds).collect::<PyResult<Vec<_>>>()?, list_limit);
        let (source, exact) = Source::read(batches, true)?;
        let told = exact && !matches!(&source, Source::Pg(read) if !records.reads(read.kinds()));
        let read = || {
            let mut read = given(source)?;
            if offsets {
                read.iter_mut().filter_map(Given::cells).flatten().flatten().for_each(|cell| each(cell, &mut at_offset));
            }
            Ok(read)
        };
        let read = batches.py().allow_threads(read).map_err(encoder_cells::python::py_err)?;
        if let Some(other) = read.iter().map(width).find(|width| *width != records.columns()) {
            return Err(PyValueError::new_err(format!("the rows have {other} columns, not {}", records.columns())));
        }
        Ok(Self { records, batches: read, told, _of: batches.clone().unbind() })
    }

    /// `unnumbered(nodes, edges) -> ({identity: (label, properties)}, {identity: (type, properties)})`:
    /// the nodes and relationships of the rows that have no number in `nodes` and `edges`, to be
    /// registered (`gql.assembler._register_ids`).
    fn unnumbered<'py>(
        &self,
        py: Python<'py>,
        nodes: HashMap<String, i64>,
        edges: HashMap<String, i64>,
    ) -> PyResult<Option<(Kinds<'py>, Kinds<'py>)>> {
        if !self.told {
            return Ok(None);
        }
        let held = Held::of(nodes, edges);
        let found = (PyDict::new(py), PyDict::new(py));
        let mut failed = None;
        let mut ask = |edge: bool, of: crate::records::Unnumbered<'_>| {
            let put = || {
                let properties = PyDict::new(py);
                for (name, value) in of.properties.held() {
                    properties.set_item(text_of(py, name)?, python_of(py, value)?)?;
                }
                let into = if edge { &found.1 } else { &found.0 };
                into.set_item(of.identity, (text_of(py, of.kind)?, properties))
            };
            put().map_err(|e| {
                failed = Some(e);
                Unwritten::Python
            })
        };
        let done = self.batches.iter().try_for_each(|batch| self.records.unnumbered(batch, &held, &mut ask));
        match (failed, done) {
            (Some(e), _) => Err(e),
            (None, Ok(())) => Ok(Some(found)),
            (None, Err(_)) => Ok(None),
        }
    }

    /// `records(nodes, edges, version) -> (bytes, ends)`: the RECORD messages of the rows in their
    /// chunks, and where each ends, the numbers of their nodes and relationships by identity.
    fn records<'py>(
        &self,
        py: Python<'py>,
        nodes: HashMap<String, i64>,
        edges: HashMap<String, i64>,
        version: (u8, u8),
    ) -> PyResult<Option<(Bound<'py, PyBytes>, Vec<usize>)>> {
        let form = form_of(version)?;
        if !self.told {
            return Ok(None);
        }
        let written = py.allow_threads(|| {
            let held = Held::of(nodes, edges);
            let (mut out, mut ends) = (Vec::new(), Vec::new());
            let write = |batch| self.records.write(&mut out, &mut ends, batch, &held, form);
            self.batches.iter().try_for_each(write).map(|()| (out, ends))
        });
        Ok(written.ok().map(|(out, ends)| (PyBytes::new(py, &out), ends)))
    }
}

fn text_of<'py>(py: Python<'py>, text: &[u8]) -> PyResult<Bound<'py, PyString>> {
    PyString::from_object(&PyBytes::new(py, text), "utf-8", "surrogatepass")
}

/// A value read from JSON as `json.loads` gives it.
fn python_of<'py>(py: Python<'py>, p: &P) -> PyResult<Bound<'py, PyAny>> {
    Ok(match p {
        P::None => py.None().into_bound(py),
        P::Bool(b) => PyBool::new(py, *b).to_owned().into_any(),
        P::Int(i) => i.into_pyobject(py)?.into_any(),
        P::BigInt(digits) => py.get_type::<PyInt>().call1((&**digits,))?,
        P::JNum(digits) => PyFloat::new(py, digits.parse()?).into_any(),
        P::Str(s) => text_of(py, s)?.into_any(),
        P::List(items) => {
            let list = PyList::empty(py);
            for item in items {
                list.append(python_of(py, item)?)?;
            }
            list.into_any()
        }
        P::Dict(held) => {
            let dict = PyDict::new(py);
            for (name, value) in held {
                dict.set_item(text_of(py, name)?, python_of(py, value)?)?;
            }
            dict.into_any()
        }
        _ => return Err(PyTypeError::new_err("not a value of JSON")),
    })
}

/// provisa._encoders.packstream, as `qualified`.
pub fn module<'py>(py: Python<'py>, qualified: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, qualified)?;
    m.add_function(wrap_pyfunction!(prepare, &m)?)?;
    m.add_function(wrap_pyfunction!(pack_value, &m)?)?;
    m.add_function(wrap_pyfunction!(message, &m)?)?;
    m.add_function(wrap_pyfunction!(records, &m)?)?;
    m.add_class::<Read>()?;
    Ok(m)
}
