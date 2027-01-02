// REQ-2448: a projected graph held as arrays: its node ids, their labels and properties, and its
// relationships by the node each leaves (their other ends, types and values). Nothing in it is a
// Python object, so no garbage collection walks it and no call copies it.
//
// `build` makes one from the columns a governed read answers, `form` is the binary form the control
// plane keeps it in, `view` what one call runs over, and `kept` the copies a worker keeps.
//
// The algorithms answer what Neo4j answers, by the position of each node in the view: `rank`
// (PageRank and its kin), `near` (closeness), `components`, `triangles` and `walk` (searches and
// shortest paths) over the view's relationships as `led` gives them, and `steps` over the part of
// the model's own graph an APOC procedure read. Each runs under a `run::Run`: the cores it may
// take, and the word to stop. An answer is the same to its last bit whatever the cores.

pub mod build;
pub mod components;
pub mod form;
pub mod kept;
pub mod led;
pub mod near;
#[cfg(feature = "python")]
pub mod python;
pub mod rank;
pub mod run;
pub mod steps;
pub mod triangles;
pub mod view;
pub mod walk;

use std::sync::Arc;

/// What a node or relationship holds of a property: nothing, null, or a value.
pub const ABSENT: u8 = 0;
pub const NULL: u8 = 1;
pub const VALUE: u8 = 2;

/// Lists end to end: list `i` is `items[ends[i - 1]..ends[i]]`.
#[derive(Clone, Debug, PartialEq)]
pub struct Lists<T> {
    pub ends: Vec<u64>,
    pub items: Vec<T>,
}

impl<T> Lists<T> {
    pub fn get(&self, at: usize) -> &[T] {
        let start = if at == 0 { 0 } else { self.ends[at - 1] as usize };
        &self.items[start..self.ends[at] as usize]
    }
}

#[derive(Clone, Debug, PartialEq)]
pub enum Values {
    Whole(Vec<i64>),
    Real(Vec<f64>),
    Wholes(Lists<i64>),
    Reals(Lists<f64>),
    /// Each value's JSON: of a property that holds texts, or values of several types.
    Json(Lists<u8>),
}

/// One property, a value for each node (or relationship).
#[derive(Clone, Debug, PartialEq)]
pub struct Column {
    pub values: Values,
    /// `ABSENT`, `NULL` or `VALUE` for each; empty when each holds a value.
    pub held: Vec<u8>,
}

impl Column {
    pub fn len(&self) -> usize {
        match &self.values {
            Values::Whole(v) => v.len(),
            Values::Real(v) => v.len(),
            Values::Wholes(v) => v.ends.len(),
            Values::Reals(v) => v.ends.len(),
            Values::Json(v) => v.ends.len(),
        }
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn state(&self, at: usize) -> u8 {
        if self.held.is_empty() { VALUE } else { self.held[at] }
    }

    fn bytes(&self) -> usize {
        self.held.len()
            + match &self.values {
                Values::Whole(v) => 8 * v.len(),
                Values::Real(v) => 8 * v.len(),
                Values::Wholes(v) => 8 * (v.ends.len() + v.items.len()),
                Values::Reals(v) => 8 * (v.ends.len() + v.items.len()),
                Values::Json(v) => 8 * v.ends.len() + v.items.len(),
            }
    }
}

#[derive(Debug, PartialEq)]
pub struct Nodes {
    /// Each node's id; a node is known elsewhere by its position here.
    pub ids: Vec<i64>,
    pub labels: Vec<String>,
    /// The sets of labels the nodes carry, each in its order, by their number in `labels`.
    pub sets: Vec<Vec<u32>>,
    /// Each node's set.
    pub set_of: Vec<u32>,
}

/// The relationships, by the node each leaves; of one node, those to the same node together, the
/// nodes in the order it first led to them. What visits them in order answers the same on every
/// worker.
#[derive(Debug, PartialEq)]
pub struct Links {
    /// The relationships of node `i` are those from `starts[i]` to `starts[i + 1]`.
    pub starts: Vec<u32>,
    pub targets: Vec<u32>,
    pub types: Vec<String>,
    /// Each relationship's type, by its number in `types`.
    pub type_of: Vec<u32>,
    pub values: Vec<(String, Column)>,
}

/// A projected graph. Its parts are shared by what is made from it: a graph given a property is
/// this one's arrays and one more.
#[derive(Clone, Debug, PartialEq)]
pub struct Graph {
    pub nodes: Arc<Nodes>,
    pub properties: Vec<(String, Arc<Column>)>,
    pub links: Arc<Links>,
}

impl Graph {
    pub fn property(&self, name: &str) -> Option<&Column> {
        self.properties
            .iter()
            .find(|(held, _)| held == name)
            .map(|(_, column)| &**column)
    }

    /// The bytes its arrays take.
    pub fn bytes(&self) -> usize {
        let n = &self.nodes;
        let l = &self.links;
        8 * n.ids.len()
            + 4 * (n.set_of.len() + l.starts.len() + l.targets.len() + l.type_of.len())
            + self.properties.iter().map(|(_, c)| c.bytes()).sum::<usize>()
            + l.values.iter().map(|(_, c)| c.bytes()).sum::<usize>()
    }

    /// This graph with `column` as node property `name`.
    pub fn with_property(&self, name: &str, column: Column) -> Result<Graph, String> {
        if column.len() != self.nodes.ids.len() {
            return Err(format!(
                "{} values for {} nodes",
                column.len(),
                self.nodes.ids.len()
            ));
        }
        let mut made = self.clone();
        made.properties.push((name.to_string(), Arc::new(column)));
        Ok(made)
    }

    /// The labels its nodes carry, in the order they were first met.
    pub fn labels(&self) -> Vec<u32> {
        let mut used = vec![false; self.nodes.sets.len()];
        for set in &self.nodes.set_of {
            used[*set as usize] = true;
        }
        let carried = |label: &u32| {
            self.nodes.sets.iter().zip(&used).any(|(set, used)| *used && set.contains(label))
        };
        (0..self.nodes.labels.len() as u32).filter(carried).collect()
    }

    /// The last node carrying `label` that holds `column`, if any.
    pub fn last_holding(&self, label: usize, column: &Column) -> Option<usize> {
        let carries = self.carrying(&[label as u32]);
        (0..self.nodes.ids.len())
            .rev()
            .find(|&i| carries[self.nodes.set_of[i] as usize] && column.state(i) != ABSENT)
    }

    /// Of each set of labels, whether it has one of `labels`.
    pub fn carrying(&self, labels: &[u32]) -> Vec<bool> {
        self.nodes
            .sets
            .iter()
            .map(|set| set.iter().any(|held| labels.contains(held)))
            .collect()
    }
}
