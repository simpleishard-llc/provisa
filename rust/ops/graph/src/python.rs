// provisa._encoders.graph: projected graphs for provisa/graph_analytics. Arrays go in as buffers of
// 64-bit numbers and come out as bytearrays numpy reads in place; what is worked out of them is
// worked out without the GIL.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;

use pyo3::buffer::PyBuffer;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyByteArray, PyBytes};

use crate::build::{self, Building, End, Orientation};
use crate::kept::Kept;
use crate::led::{degrees, Led};
use crate::rank::Ranked;
use crate::run::{Run, Stopped};
use crate::steps::{Steps, Verdict, Walk};
use crate::view::View;
use crate::{components, form, near, rank, triangles, walk, Column, Graph, Lists, Values, VALUE};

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
    let bytes = unsafe { std::slice::from_raw_parts(values.as_ptr().cast::<u8>(), std::mem::size_of_val(values)) };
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
        carried
            .iter()
            .map(|label| self.0.nodes.labels[*label as usize].as_str())
            .collect()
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
    fn with_property(&self, py: Python<'_>, name: &str, ids: PyBuffer<i64>, column: Given) -> PyResult<Self> {
        let (ids, column) = (whole(py, &ids)?, column.column(py)?);
        py.allow_threads(|| build::given(&self.0, name, &ids, &column))
            .map(Self)
            .map_err(refused)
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
            let at =
                |ids: &[i64]| build::positions(&self.0.nodes, ids).map_err(|id| format!("no node has the id {id}"));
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
            let sources: Vec<i64> = ends
                .flat_map(|(w, id)| std::iter::repeat_n(*id, (w[1] - w[0]) as usize))
                .collect();
            let targets: Vec<i64> = links.targets.iter().map(|t| nodes.ids[*t as usize]).collect();
            (sources, targets)
        });
        let held = links
            .values
            .iter()
            .map(|(name, column)| (name.as_str(), told(py, column)));
        (
            array(py, &sources),
            array(py, &targets),
            array(py, &links.type_of),
            held.collect(),
        )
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
        let view = View::of(self.0.clone(), labels.as_deref(), types.as_deref());
        PyView {
            view,
            stop: AtomicBool::new(false),
        }
    }
}

/// A call's work, without the GIL, until `stop` is set.
fn worked<T: Send>(
    py: Python<'_>,
    stop: &AtomicBool,
    work: impl FnOnce(&Run) -> Result<T, Stopped> + Send,
) -> PyResult<T> {
    py.allow_threads(|| work(&Run::of(stop)))
        .map_err(|Stopped| PyRuntimeError::new_err("the call was stopped"))
}

/// What a call runs over, and whether it was told to stop.
#[pyclass(name = "View", module = "provisa._encoders.graph", frozen)]
struct PyView {
    view: View,
    stop: AtomicBool,
}

impl PyView {
    /// What `work` answers over the view's relationships.
    fn run<T: Send>(&self, py: Python<'_>, work: impl FnOnce(&Led, &Run) -> Result<T, Stopped> + Send) -> PyResult<T> {
        worked(py, &self.stop, |run| work(&self.view.led(run)?, run))
    }
}

/// The scores (64-bit floats), the iterations run, and whether they converged.
type Scored<'py> = (Bound<'py, PyByteArray>, u64, bool);

fn ranked<'py>(py: Python<'py>, found: Ranked) -> Scored<'py> {
    (array(py, &found.scores), found.iterations, found.converged)
}

/// Lists of 32-bit numbers: where each ends (64 bits), and their items.
type Listed<'py> = (Bound<'py, PyByteArray>, Bound<'py, PyByteArray>);

fn listed<'py>(py: Python<'py>, lists: &Lists<u32>) -> Listed<'py> {
    (array(py, &lists.ends), array(py, &lists.items))
}

/// The algorithms (`crate`): a node is known by its position in the view, an answer by position too.
#[pymethods]
impl PyView {
    /// Ends the view's algorithm, and any begun after: it raises RuntimeError.
    fn stop(&self) {
        self.stop.store(true, Ordering::Relaxed);
    }

    /// The relationships that leave each node, that lead to it, or both.
    fn degrees<'py>(&self, py: Python<'py>, leaving: bool, leading: bool) -> PyResult<Bound<'py, PyByteArray>> {
        let found = self.run(py, |led, _| Ok(degrees(led, leaving, leading)))?;
        Ok(array(py, &found))
    }

    fn page_rank<'py>(
        &self,
        py: Python<'py>,
        damping: f64,
        iterations: u64,
        tolerance: f64,
        article: bool,
    ) -> PyResult<Scored<'py>> {
        let found = self.run(py, |led, run| {
            rank::page_rank(led, run, damping, iterations, tolerance, article)
        })?;
        Ok(ranked(py, found))
    }

    fn eigenvector<'py>(&self, py: Python<'py>, iterations: u64, tolerance: f64) -> PyResult<Scored<'py>> {
        let found = self.run(py, |led, run| rank::eigenvector(led, run, iterations, tolerance))?;
        Ok(ranked(py, found))
    }

    fn closeness<'py>(&self, py: Python<'py>, by_share: bool) -> PyResult<Bound<'py, PyByteArray>> {
        let found = self.run(py, |led, run| Ok(near::reached(led, run)?.closeness(by_share)))?;
        Ok(array(py, &found))
    }

    fn harmonic<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyByteArray>> {
        let found = self.run(py, |led, run| Ok(near::reached(led, run)?.harmonic()))?;
        Ok(array(py, &found))
    }

    /// Each node's component (64 bits): the position of its first node or, `consecutive`, its rank.
    fn components<'py>(&self, py: Python<'py>, strong: bool, consecutive: bool) -> PyResult<Bound<'py, PyByteArray>> {
        let found = self.run(py, |led, run| {
            let of = if strong { components::strong } else { components::weak };
            let mut found = of(led, run)?;
            if consecutive {
                components::ranked(&mut found);
            }
            Ok(found.into_iter().map(i64::from).collect::<Vec<_>>())
        })?;
        Ok(array(py, &found))
    }

    /// The triangles each node is in (64 bits), -1 for one of more than `most` relationships;
    /// `labels`: up to 3, each carried by a node of its own in those that count.
    fn triangles<'py>(&self, py: Python<'py>, most: u64, labels: Vec<String>) -> PyResult<Bound<'py, PyByteArray>> {
        if labels.len() > 3 {
            return Err(refused("a triangle has three nodes".to_string()));
        }
        let nodes = &self.view.graph.nodes;
        let found = self.run(py, |led, run| {
            let of_set = |set: &Vec<u32>| {
                let carries = |label: &String| set.iter().any(|l| nodes.labels[*l as usize] == *label);
                let bit = |(i, label)| (carries(label) as u8) << i;
                labels.iter().enumerate().map(bit).sum()
            };
            let of_sets: Vec<u8> = nodes.sets.iter().map(of_set).collect();
            let carries = self.view.nodes().map(|i| of_sets[nodes.set_of[i] as usize]).collect();
            triangles::count(
                led,
                run,
                &triangles::Counted {
                    most,
                    carries,
                    labels: labels.len(),
                },
            )
        })?;
        Ok(array(py, &found))
    }

    /// The local clustering coefficient of each node, of the triangles each is in.
    fn clustering<'py>(&self, py: Python<'py>, triangles: PyBuffer<i64>) -> PyResult<Bound<'py, PyByteArray>> {
        let triangles = whole(py, &triangles)?;
        let found = self.run(py, |led, _| {
            let held = triangles.len() == led.count();
            Ok(held.then(|| triangles::clustering(led, &triangles)))
        })?;
        let found = found.ok_or_else(|| refused("a triangle count for each node".to_string()))?;
        Ok(array(py, &found))
    }

    /// The nodes (32 bits) in the order they are visited from `source`, to the first of `targets`
    /// and at most `most` relationships away.
    #[pyo3(signature = (source, targets, most, depth_first))]
    fn visited<'py>(
        &self,
        py: Python<'py>,
        source: u32,
        targets: Vec<u32>,
        most: Option<u64>,
        depth_first: bool,
    ) -> PyResult<Bound<'py, PyByteArray>> {
        let found = self.run(py, |led, run| {
            walk::visited(led, run, source, &targets, most, depth_first)
        })?;
        Ok(array(py, &found))
    }

    /// A shortest path to each of `targets` that `source` reaches, the nearest first.
    fn shortest<'py>(&self, py: Python<'py>, source: u32, targets: Vec<u32>) -> PyResult<Listed<'py>> {
        let found = self.run(py, |led, run| walk::shortest(led, run, source, &targets))?;
        Ok(listed(py, &found))
    }

    /// The node before each (64 bits) in a spanning tree from `source`, its own before it; -1 for
    /// one it does not reach.
    fn spanning_tree<'py>(&self, py: Python<'py>, source: u32) -> PyResult<Bound<'py, PyByteArray>> {
        let found = self.run(py, |led, run| {
            let before = walk::spanning_tree(led, run, source)?;
            let told = |node| if node == walk::NOT_REACHED { -1 } else { node as i64 };
            Ok(before.into_iter().map(told).collect::<Vec<_>>())
        })?;
        Ok(array(py, &found))
    }

    /// The source, the target and the distance (32 bits each) of every two nodes of which the
    /// first reaches the second; None where they are more than `most`.
    fn distances<'py>(&self, py: Python<'py>, most: usize) -> PyResult<Option<[Bound<'py, PyByteArray>; 3]>> {
        let found = self.run(py, |led, run| walk::distances(led, run, most))?;
        Ok(found.map(|p| [array(py, &p.sources), array(py, &p.targets), array(py, &p.distances)]))
    }

    /// The id of each node, 64 bits each.
    fn ids<'py>(&self, py: Python<'py>) -> Bound<'py, PyByteArray> {
        let ids = py.allow_threads(|| self.view.ids());
        array(py, &ids)
    }

    /// Its relationships by the node each leaves (`view::Joined`): where those of each node begin,
    /// the node each leads to (32 bits each) and how many there are between the two (a float).
    fn joined<'py>(&self, py: Python<'py>, by_position: bool) -> PyResult<[Bound<'py, PyByteArray>; 3]> {
        let j = py.allow_threads(|| self.view.joined(by_position)).map_err(refused)?;
        Ok([array(py, &j.starts), array(py, &j.targets), array(py, &j.counts)])
    }

    /// The sets of labels its nodes carry, and each node's (32 bits each).
    fn label_sets<'py>(&self, py: Python<'py>) -> (Vec<Vec<&str>>, Bound<'py, PyByteArray>) {
        let nodes = &self.view.graph.nodes;
        let of: Vec<u32> = py.allow_threads(|| self.view.nodes().map(|i| nodes.set_of[i]).collect());
        let named = |set: &Vec<u32>| set.iter().map(|l| nodes.labels[*l as usize].as_str()).collect();
        (nodes.sets.iter().map(named).collect(), array(py, &of))
    }

    /// The value of property `name` of each node; None where no node of the graph holds one.
    fn property<'py>(&self, py: Python<'py>, name: &str) -> Option<Told<'py>> {
        let column = self.view.graph.property(name)?;
        let taken = py.allow_threads(|| {
            let order: Vec<u32> = self.view.nodes().map(|i| i as u32).collect();
            build::taken(column, &order)
        });
        Some(told(py, &taken))
    }
}

/// The steps an APOC procedure read (`steps::Steps`), each known by its number, and each node too.
#[pyclass(name = "Steps", module = "provisa._encoders.graph", frozen)]
struct PySteps {
    steps: Steps,
    stop: AtomicBool,
}

impl PySteps {
    fn held(&self, nodes: &[u32]) -> PyResult<()> {
        match nodes.iter().find(|node| **node as usize >= self.steps.nodes()) {
            Some(node) => Err(refused(format!("no node has the number {node}"))),
            None => Ok(()),
        }
    }
}

#[pymethods]
impl PySteps {
    /// Step `i` goes from node `begins[i]` to node `ends[i]` (32 bits each), of `nodes` nodes.
    #[new]
    fn new(py: Python<'_>, nodes: usize, begins: PyBuffer<u32>, ends: PyBuffer<u32>) -> PyResult<Self> {
        let (begins, ends) = (begins.to_vec(py)?, ends.to_vec(py)?);
        let steps = py.allow_threads(|| Steps::of(nodes, begins, ends)).map_err(refused)?;
        Ok(Self {
            steps,
            stop: AtomicBool::new(false),
        })
    }

    /// Ends the search, and any begun after: it raises RuntimeError.
    fn stop(&self) {
        self.stop.store(true, Ordering::Relaxed);
    }

    /// A path to each node once, from one of `starts`: the start of each (32 bits), and its steps.
    /// `verdicts`: of each node, a byte: 1, a path that starts there is answered, 2, goes on, 4,
    /// one that comes there is answered, 8, goes on.
    #[pyo3(signature = (starts, verdicts, most, limit, depth_first))]
    fn tree<'py>(
        &self,
        py: Python<'py>,
        starts: Vec<u32>,
        verdicts: PyBuffer<u8>,
        most: Option<u32>,
        limit: Option<usize>,
        depth_first: bool,
    ) -> PyResult<(Bound<'py, PyByteArray>, Listed<'py>)> {
        self.held(&starts)?;
        let verdicts = verdicts.to_vec(py)?;
        if verdicts.len() != self.steps.nodes() {
            return Err(refused("a verdict for each node".to_string()));
        }
        let of = |answered: u8, goes_on: u8| {
            let verdict = |v: &u8| Verdict {
                answered: v & answered != 0,
                goes_on: v & goes_on != 0,
            };
            verdicts.iter().map(verdict).collect()
        };
        let walk = Walk {
            at_start: of(1, 2),
            met: of(4, 8),
            most,
            limit,
            depth_first,
        };
        let (from, found) = worked(py, &self.stop, |run| self.steps.tree(run, &starts, &walk))?;
        Ok((array(py, &from), listed(py, &found)))
    }

    /// The `count` paths of least cost from `start` to `end`: the cost of each, and its steps.
    fn cheapest<'py>(
        &self,
        py: Python<'py>,
        costs: PyBuffer<f64>,
        start: u32,
        end: u32,
        count: usize,
    ) -> PyResult<(Bound<'py, PyByteArray>, Listed<'py>)> {
        self.held(&[start, end])?;
        let costs = costs.to_vec(py)?;
        if costs.len() != self.steps.count() {
            return Err(refused("a cost for each step".to_string()));
        }
        let search = |run: &Run| self.steps.cheapest(run, &costs, (start, end), count);
        let (spent, found) = worked(py, &self.stop, search)?;
        Ok((array(py, &spent), listed(py, &found)))
    }

    /// Every path from `start` to `end` of at most `most` steps, the shortest first.
    fn simple<'py>(&self, py: Python<'py>, start: u32, end: u32, most: usize) -> PyResult<Listed<'py>> {
        self.held(&[start, end])?;
        let found = worked(py, &self.stop, |run| self.steps.simple(run, start, end, most))?;
        Ok(listed(py, &found))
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
    m.add_class::<PySteps>()?;
    m.add("ABSENT", crate::ABSENT)?;
    m.add("NULL", crate::NULL)?;
    m.add("VALUE", VALUE)?;
    Ok(m)
}
