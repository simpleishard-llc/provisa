// provisa._encoders.graph: projected graphs for provisa/graph_analytics. Arrays go in as buffers of
// 64-bit numbers and come out as bytearrays numpy reads in place; what is worked out of them is
// worked out without the GIL.

use std::sync::Mutex;

use pyo3::buffer::PyBuffer;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyByteArray, PyBytes};

use crate::build::{self, Building, End, Orientation};
use crate::kept::Kept;
use crate::view::View;
use crate::{form, Column, Graph, Lists, Values, VALUE};

fn refused(why: String) -> PyErr {
    PyValueError::new_err(why)
}

fn whole(py: Python<'_>, buffer: &PyBuffer<i64>) -> PyResult<Vec<i64>> {
    buffer.to_vec(py)
}

/// The kinds of column, as Python names them.
const KINDS: [&str; 5] = ["whole", "real", "wholes", "reals", "json"];

/// A column as Python gives it: its kind, `ABSENT`, `NULL` or `VALUE` for each (or none, where each
/// holds a value), and its values; of lists, where each ends and their items.
#[derive(FromPyObject)]
struct Given {
    kind: String,
    held: Option<PyBuffer<u8>>,
    values: Option<PyObject>,
    ends: Option<PyBuffer<i64>>,
}

impl Given {
    fn column(&self, py: Python<'_>) -> PyResult<Column> {
        let held = self.held.as_ref().map_or(Ok(Vec::new()), |held| held.to_vec(py))?;
        let none = || refused("a column of no values".to_string());
        let values = self.values.as_ref().ok_or_else(none)?.bind(py);
        let ends = || -> PyResult<Vec<u64>> {
            let ends = whole(py, self.ends.as_ref().ok_or_else(none)?)?;
            Ok(ends.into_iter().map(|end| end as u64).collect())
        };
        let values = match self.kind.as_str() {
            "whole" => Values::Whole(PyBuffer::<i64>::get(values)?.to_vec(py)?),
            "real" => Values::Real(PyBuffer::<f64>::get(values)?.to_vec(py)?),
            "wholes" => Values::Wholes(lists(ends()?, PyBuffer::<i64>::get(values)?.to_vec(py)?)?),
            "reals" => Values::Reals(lists(ends()?, PyBuffer::<f64>::get(values)?.to_vec(py)?)?),
            "json" => Values::Json(lists(ends()?, PyBuffer::<u8>::get(values)?.to_vec(py)?)?),
            other => return Err(refused(format!("no kind of column is {other:?}"))),
        };
        let column = Column { values, held };
        if !(column.held.is_empty() || column.held.len() == column.len())
            || column.held.iter().any(|state| *state > VALUE)
        {
            return Err(refused("a column whose values are not told from its nulls".to_string()));
        }
        Ok(column)
    }
}

fn lists<T>(ends: Vec<u64>, items: Vec<T>) -> PyResult<Lists<T>> {
    if ends.windows(2).any(|w| w[0] > w[1]) || ends.last().copied().unwrap_or(0) != items.len() as u64 {
        return Err(refused("lists that do not end where the next begins".to_string()));
    }
    Ok(Lists { ends, items })
}

/// Numbers as numpy reads them.
fn array<'py, T: Copy>(py: Python<'py>, values: &[T]) -> Bound<'py, PyByteArray> {
    // SAFETY: `T` is one of the plain numbers this module's arrays are of, with no padding.
    let bytes = unsafe {
        std::slice::from_raw_parts(values.as_ptr().cast::<u8>(), std::mem::size_of_val(values))
    };
    PyByteArray::new(py, bytes)
}

type Told<'py> = (
    &'static str,
    Option<Bound<'py, PyByteArray>>,
    Bound<'py, PyByteArray>,
    Option<Bound<'py, PyByteArray>>,
);

/// A column as Python is given it: as `Given`, in that order.
fn told<'py>(py: Python<'py>, column: &Column) -> Told<'py> {
    let held = (!column.held.is_empty()).then(|| array(py, &column.held));
    let (kind, values, ends) = match &column.values {
        Values::Whole(v) => (0, array(py, v), None),
        Values::Real(v) => (1, array(py, v), None),
        Values::Wholes(v) => (2, array(py, &v.items), Some(array(py, &v.ends))),
        Values::Reals(v) => (3, array(py, &v.items), Some(array(py, &v.ends))),
        Values::Json(v) => (4, array(py, &v.items), Some(array(py, &v.ends))),
    };
    (KINDS[kind], held, values, ends)
}

/// The relationships of a graph (`PyGraph::relationships`), a column each.
type Relationships<'a> = (
    Bound<'a, PyByteArray>,
    Bound<'a, PyByteArray>,
    Bound<'a, PyByteArray>,
    Vec<(&'a str, Told<'a>)>,
);

/// A graph being made: its nodes, then its relationships, each a column at a time.
#[pyclass(name = "Builder", module = "provisa._encoders.graph", frozen)]
struct PyBuilder(Mutex<Option<Building>>);

impl PyBuilder {
    fn with<T: Send>(
        &self,
        py: Python<'_>,
        work: impl FnOnce(&mut Building) -> Result<T, String> + Send,
    ) -> PyResult<T> {
        py.allow_threads(|| {
            let mut held = self.0.lock().map_err(|e| e.to_string())?;
            work(held.as_mut().ok_or("the graph is made")?)
        })
        .map_err(refused)
    }
}

#[pymethods]
impl PyBuilder {
    #[new]
    fn new() -> Self {
        Self(Mutex::new(Some(Building::default())))
    }

    /// Each of `ids` a node carrying `label`, after the labels it has.
    fn label(&self, py: Python<'_>, ids: PyBuffer<i64>, label: &str) -> PyResult<()> {
        let ids = whole(py, &ids)?;
        self.with(py, |b| b.label(&ids, label))
    }

    /// A node for each row, its labels those of `sets` that `set_of` numbers. A node of several rows
    /// stands where its first does and is its last: answers each node's last row.
    fn rows<'py>(
        &self,
        py: Python<'py>,
        ids: PyBuffer<i64>,
        sets: Vec<Vec<String>>,
        set_of: PyBuffer<u32>,
    ) -> PyResult<Bound<'py, PyByteArray>> {
        let (ids, set_of) = (whole(py, &ids)?, set_of.to_vec(py)?);
        if ids.len() != set_of.len() {
            return Err(refused("columns of different lengths".to_string()));
        }
        let last = self.with(py, |b| b.rows(&ids, &sets, &set_of))?;
        Ok(array(py, &last))
    }

    /// The first row one of whose ends is no node of the graph, and which: "source" or "target".
    fn first_missing(
        &self,
        py: Python<'_>,
        sources: PyBuffer<i64>,
        targets: PyBuffer<i64>,
    ) -> PyResult<Option<(usize, &'static str)>> {
        let (sources, targets) = (whole(py, &sources)?, whole(py, &targets)?);
        let missing = self.with(py, |b| Ok(b.first_missing(&sources, &targets)))?;
        Ok(missing.map(|(row, end)| match end {
            End::Source => (row, "source"),
            End::Target => (row, "target"),
        }))
    }

    /// A relationship for each row whose ends are both nodes, of the type of `types` that `type_of`
    /// numbers (the one type, where it is None), as `orientation` keeps it.
    #[pyo3(signature = (sources, targets, types, type_of, orientation))]
    fn relate(
        &self,
        py: Python<'_>,
        sources: PyBuffer<i64>,
        targets: PyBuffer<i64>,
        types: Vec<String>,
        type_of: Option<PyBuffer<u32>>,
        orientation: &str,
    ) -> PyResult<()> {
        let orientation = match orientation {
            "NATURAL" => Orientation::Natural,
            "REVERSE" => Orientation::Reverse,
            "UNDIRECTED" => Orientation::Undirected,
            other => return Err(refused(format!("no orientation is {other:?}"))),
        };
        let (sources, targets) = (whole(py, &sources)?, whole(py, &targets)?);
        let type_of = type_of.map_or(Ok(Vec::new()), |of| of.to_vec(py))?;
        self.with(py, |b| b.relate(&sources, &targets, &types, &type_of, orientation))
    }

    /// The graph, with each of `properties` a value for each node. No more can be added.
    fn finish(&self, py: Python<'_>, properties: Vec<(String, Given)>) -> PyResult<PyGraph> {
        let columns = properties
            .iter()
            .map(|(name, given)| Ok((name.clone(), given.column(py)?)))
            .collect::<PyResult<Vec<_>>>()?;
        py.allow_threads(|| {
            let mut held = self.0.lock().map_err(|e| e.to_string())?;
            held.take().ok_or("the graph is made")?.finish(columns)
        })
        .map(PyGraph)
        .map_err(refused)
    }
}

/// A projected graph. It is never changed: what adds to it answers another, which shares its arrays.
#[pyclass(name = "Graph", module = "provisa._encoders.graph", frozen)]
struct PyGraph(Graph);

#[pymethods]
impl PyGraph {
    /// The graph `data`, as `packed` made it, holds; ValueError when it holds none.
    #[staticmethod]
    fn unpacked(py: Python<'_>, data: &Bound<'_, PyBytes>) -> PyResult<Self> {
        let data = data.as_bytes();
        py.allow_threads(|| form::unpacked(data)).map(Self).map_err(refused)
    }

    fn packed<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        let data = py.allow_threads(|| form::packed(&self.0));
        PyBytes::new(py, &data)
    }

    #[getter]
    fn node_count(&self) -> usize {
        self.0.nodes.ids.len()
    }

    #[getter]
    fn relationship_count(&self) -> usize {
        self.0.links.targets.len()
    }

    /// The bytes its arrays take.
    #[getter]
    fn bytes(&self) -> usize {
        self.0.bytes()
    }

    /// The labels its nodes carry.
    fn labels(&self, py: Python<'_>) -> Vec<&str> {
        let carried = py.allow_threads(|| self.0.labels());
        carried.iter().map(|label| self.0.nodes.labels[*label as usize].as_str()).collect()
    }

    /// The types of its relationships.
    fn types(&self) -> Vec<&str> {
        self.0.links.types.iter().map(String::as_str).collect()
    }

    /// Whether a node of it holds a property `name`.
    fn has_property(&self, name: &str) -> bool {
        self.0.property(name).is_some()
    }

    /// This graph, each of the nodes `ids` given the value of `column` as property `name`.
    fn with_property(
        &self,
        py: Python<'_>,
        name: &str,
        ids: PyBuffer<i64>,
        column: Given,
    ) -> PyResult<Self> {
        let (ids, column) = (whole(py, &ids)?, column.column(py)?);
        py.allow_threads(|| build::given(&self.0, name, &ids, &column)).map(Self).map_err(refused)
    }

    /// This graph with a relationship of type `kind` from each of `sources` to each of `targets`
    /// (ids), holding `values` as its property `name` where they are given.
    #[pyo3(signature = (sources, targets, kind, name, values))]
    fn with_relationships(
        &self,
        py: Python<'_>,
        sources: PyBuffer<i64>,
        targets: PyBuffer<i64>,
        kind: &str,
        name: Option<&str>,
        values: Option<PyBuffer<f64>>,
    ) -> PyResult<Self> {
        let (sources, targets) = (whole(py, &sources)?, whole(py, &targets)?);
        let values = values.map(|v| v.to_vec(py)).transpose()?;
        py.allow_threads(|| {
            let at = |ids: &[i64]| {
                build::positions(&self.0.nodes, ids).map_err(|id| format!("no node has the id {id}"))
            };
            let value = name.zip(values.as_deref());
            build::related(&self.0, &at(&sources)?, &at(&targets)?, kind, value)
        })
        .map(Self)
        .map_err(refused)
    }

    /// Its relationships, in their order: the id of each one's source and of its target (64 bits
    /// each), its type by its number in `types` (32 bits), and each property they hold.
    fn relationships<'py>(&'py self, py: Python<'py>) -> Relationships<'py> {
        let (nodes, links) = (&self.0.nodes, &self.0.links);
        let (sources, targets) = py.allow_threads(|| {
            let ends = links.starts.windows(2).zip(&nodes.ids);
            let sources: Vec<i64> =
                ends.flat_map(|(w, id)| std::iter::repeat_n(*id, (w[1] - w[0]) as usize)).collect();
            let targets: Vec<i64> = links.targets.iter().map(|t| nodes.ids[*t as usize]).collect();
            (sources, targets)
        });
        let held = links.values.iter().map(|(name, column)| (name.as_str(), told(py, column)));
        (array(py, &sources), array(py, &targets), array(py, &links.type_of), held.collect())
    }

    /// Of each label its nodes carry, each property one of them holds and the last value of it, a
    /// column of one.
    fn node_schema<'py>(&self, py: Python<'py>) -> Vec<(&str, Vec<(&str, Told<'py>)>)> {
        let found: Vec<(u32, Vec<(usize, Column)>)> = py.allow_threads(|| {
            let of = |label: u32| {
                let last = |(i, (_, column)): (usize, &(String, std::sync::Arc<Column>))| {
                    let at = self.0.last_holding(label as usize, column)?;
                    Some((i, build::taken(column, &[at as u32])))
                };
                (label, self.0.properties.iter().enumerate().filter_map(last).collect())
            };
            self.0.labels().into_iter().map(of).collect()
        });
        found
            .iter()
            .map(|(label, held)| {
                let held = held
                    .iter()
                    .map(|(i, column)| (self.0.properties[*i].0.as_str(), told(py, column)))
                    .collect();
                (self.0.nodes.labels[*label as usize].as_str(), held)
            })
            .collect()
    }

    /// Each relationship type and property a relationship of that type holds.
    fn relationship_schema(&self, py: Python<'_>) -> Vec<(&str, &str)> {
        let links = &self.0.links;
        py.allow_threads(|| {
            let mut found = Vec::new();
            for (name, column) in &links.values {
                let mut held = vec![false; links.types.len()];
                for (row, kind) in links.type_of.iter().enumerate() {
                    held[*kind as usize] |= column.state(row) == VALUE;
                }
                let of = links.types.iter().zip(held).filter(|(_, held)| *held);
                found.extend(of.map(|(kind, _)| (kind.as_str(), name.as_str())));
            }
            found
        })
    }

    /// What a call runs over: the nodes carrying one of `labels` and the relationships of one of
    /// `types` between them (None: every one).
    #[pyo3(signature = (labels, types))]
    fn view(&self, labels: Option<Vec<String>>, types: Option<Vec<String>>) -> PyView {
        PyView(View::of(self.0.clone(), labels.as_deref(), types.as_deref()))
    }
}

#[pyclass(name = "View", module = "provisa._encoders.graph", frozen)]
struct PyView(View);

#[pymethods]
impl PyView {
    /// The id of each node, 64 bits each.
    fn ids<'py>(&self, py: Python<'py>) -> Bound<'py, PyByteArray> {
        let ids = py.allow_threads(|| self.0.ids());
        array(py, &ids)
    }

    /// Its relationships by the node each leaves (`view::Joined`): where those of each node begin,
    /// the node each leads to (32 bits each) and how many there are between the two (a float).
    fn joined<'py>(&self, py: Python<'py>, by_position: bool) -> PyResult<[Bound<'py, PyByteArray>; 3]> {
        let j = py.allow_threads(|| self.0.joined(by_position)).map_err(refused)?;
        Ok([array(py, &j.starts), array(py, &j.targets), array(py, &j.counts)])
    }

    /// The sets of labels its nodes carry, and each node's (32 bits each).
    fn label_sets<'py>(&self, py: Python<'py>) -> (Vec<Vec<&str>>, Bound<'py, PyByteArray>) {
        let nodes = &self.0.graph.nodes;
        let of: Vec<u32> = py.allow_threads(|| self.0.nodes().map(|i| nodes.set_of[i]).collect());
        let named = |set: &Vec<u32>| set.iter().map(|l| nodes.labels[*l as usize].as_str()).collect();
        (nodes.sets.iter().map(named).collect(), array(py, &of))
    }

    /// The value of property `name` of each node; None where no node of the graph holds one.
    fn property<'py>(&self, py: Python<'py>, name: &str) -> Option<Told<'py>> {
        let column = self.0.graph.property(name)?;
        let taken = py.allow_threads(|| {
            let order: Vec<u32> = self.0.nodes().map(|i| i as u32).collect();
            build::taken(column, &order)
        });
        Some(told(py, &taken))
    }
}

/// The copies a worker keeps (`kept::Kept`).
#[pyclass(name = "Kept", module = "provisa._encoders.graph", frozen)]
struct PyKept(Kept);

#[pymethods]
impl PyKept {
    /// `limit`: the most bytes the copies take together.
    #[new]
    fn new(limit: usize) -> Self {
        Self(Kept::new(limit))
    }

    fn get(&self, py: Python<'_>, owner: &str, name: &str, version: &str) -> Option<PyGraph> {
        py.allow_threads(|| self.0.get(owner, name, version)).map(PyGraph)
    }

    fn put(&self, py: Python<'_>, owner: &str, name: &str, version: &str, graph: &PyGraph) {
        py.allow_threads(|| self.0.put(owner, name, version, graph.0.clone()))
    }

    /// Let go of `owner`'s copy of `name` (None: of each), unless it is as of `version`.
    #[pyo3(signature = (owner, name=None, version=None))]
    fn forget(&self, py: Python<'_>, owner: &str, name: Option<&str>, version: Option<&str>) {
        py.allow_threads(|| self.0.forget(owner, name, version))
    }

    /// How many copies are kept, and the bytes they take.
    fn size(&self) -> (usize, usize) {
        self.0.size()
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyBuilder>()?;
    m.add_class::<PyGraph>()?;
    m.add_class::<PyView>()?;
    m.add_class::<PyKept>()?;
    m.add("ABSENT", crate::ABSENT)?;
    m.add("NULL", crate::NULL)?;
    m.add("VALUE", VALUE)?;
    Ok(m)
}
