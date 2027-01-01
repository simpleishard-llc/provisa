// A graph made from the columns of a read: nodes first, then the relationships between them.

use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};
use std::sync::Arc;

use crate::{Column, Graph, Links, Lists, Nodes, Values, ABSENT};

/// Node ids are numbers the product gave, one after another: a multiplication spreads them.
#[derive(Default)]
pub struct OfIds(u64);

impl Hasher for OfIds {
    fn finish(&self) -> u64 {
        self.0
    }
    fn write(&mut self, bytes: &[u8]) {
        for byte in bytes {
            self.write_u64(u64::from(*byte));
        }
    }
    fn write_i64(&mut self, id: i64) {
        self.write_u64(id as u64);
    }
    fn write_u64(&mut self, id: u64) {
        let spread = (self.0 ^ id).wrapping_mul(0x9E37_79B9_7F4A_7C15);
        self.0 = spread ^ (spread >> 32);
    }
}

type Positions = HashMap<i64, u32, BuildHasherDefault<OfIds>>;

/// The position of each of `ids` in `nodes`; the first that is no node of it is the error.
pub fn positions(nodes: &Nodes, ids: &[i64]) -> Result<Vec<u32>, i64> {
    let mut at = Positions::with_capacity_and_hasher(nodes.ids.len(), Default::default());
    at.extend(nodes.ids.iter().enumerate().map(|(i, id)| (*id, i as u32)));
    ids.iter().map(|id| at.get(id).copied().ok_or(*id)).collect()
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Orientation {
    Natural,
    Reverse,
    Undirected,
}

/// Which end of a relationship is no node of the projection.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum End {
    Source,
    Target,
}

/// The number of `name` in `names`, put there if it is not.
fn numbered(names: &mut Vec<String>, name: &str) -> u32 {
    match names.iter().position(|held| held == name) {
        Some(at) => at as u32,
        None => {
            names.push(name.to_string());
            names.len() as u32 - 1
        }
    }
}

#[derive(Default)]
pub struct Building {
    at: Positions,
    ids: Vec<i64>,
    labels: Vec<String>,
    sets: Vec<Vec<u32>>,
    numbers: HashMap<Vec<u32>, u32>,
    set_of: Vec<u32>,
    sources: Vec<u32>,
    targets: Vec<u32>,
    types: Vec<String>,
    type_of: Vec<u32>,
}

/// Nodes and relationships are numbered in 32 bits.
const MOST: usize = u32::MAX as usize - 1;

impl Building {
    fn set(&mut self, set: Vec<u32>) -> u32 {
        if let Some(number) = self.numbers.get(&set) {
            return *number;
        }
        let number = self.sets.len() as u32;
        self.sets.push(set.clone());
        self.numbers.insert(set, number);
        number
    }

    /// Each of `ids` a node carrying `label` too, after the labels it has.
    pub fn label(&mut self, ids: &[i64], label: &str) -> Result<(), String> {
        let label = numbered(&mut self.labels, label);
        // What each set becomes with the label, worked out once.
        let mut with: HashMap<u32, u32> = HashMap::new();
        let alone = self.set(vec![label]);
        for id in ids {
            if let Some(&at) = self.at.get(id) {
                let had = self.set_of[at as usize];
                let has = match with.get(&had) {
                    Some(has) => *has,
                    None => {
                        let mut set = self.sets[had as usize].clone();
                        if !set.contains(&label) {
                            set.push(label);
                        }
                        let has = self.set(set);
                        with.insert(had, has);
                        has
                    }
                };
                self.set_of[at as usize] = has;
            } else {
                self.node(*id, alone)?;
            }
        }
        Ok(())
    }

    fn node(&mut self, id: i64, set: u32) -> Result<(), String> {
        if self.ids.len() >= MOST {
            return Err(format!("a projection holds at most {MOST} nodes"));
        }
        self.at.insert(id, self.ids.len() as u32);
        self.ids.push(id);
        self.set_of.push(set);
        Ok(())
    }

    /// A node for each row: its id, and its labels by their number in `sets`. A node of several
    /// rows stands where its first is and is what its last says: answers each node's last row.
    pub fn rows(
        &mut self,
        ids: &[i64],
        sets: &[Vec<String>],
        set_of: &[u32],
    ) -> Result<Vec<u32>, String> {
        let mut known = Vec::with_capacity(sets.len());
        for set in sets {
            let set = set
                .iter()
                .map(|label| numbered(&mut self.labels, label))
                .collect();
            known.push(self.set(set));
        }
        let mut last = Vec::with_capacity(ids.len());
        for (row, (id, set)) in ids.iter().zip(set_of).enumerate() {
            let set = *known.get(*set as usize).ok_or("a row of no label set")?;
            if let Some(&at) = self.at.get(id) {
                self.set_of[at as usize] = set;
                last[at as usize] = row as u32;
            } else {
                self.node(*id, set)?;
                last.push(row as u32);
            }
        }
        Ok(last)
    }

    /// The first row one of whose ends is no node, and which end.
    pub fn first_missing(&self, sources: &[i64], targets: &[i64]) -> Option<(usize, End)> {
        sources.iter().zip(targets).enumerate().find_map(|(row, (s, t))| {
            if !self.at.contains_key(s) {
                Some((row, End::Source))
            } else if !self.at.contains_key(t) {
                Some((row, End::Target))
            } else {
                None
            }
        })
    }

    /// A relationship for each row whose ends are both nodes, of the type `type_of` numbers in
    /// `types` (the first, where it is empty). An undirected one is held both ways.
    pub fn relate(
        &mut self,
        sources: &[i64],
        targets: &[i64],
        types: &[String],
        type_of: &[u32],
        orientation: Orientation,
    ) -> Result<(), String> {
        if sources.len() != targets.len() || !(type_of.is_empty() || type_of.len() == sources.len())
        {
            return Err("columns of different lengths".to_string());
        }
        // A type is the projection's once a relationship of it is.
        let mut known: Vec<Option<u32>> = vec![None; types.len()];
        for (row, (s, t)) in sources.iter().zip(targets).enumerate() {
            let (Some(&s), Some(&t)) = (self.at.get(s), self.at.get(t)) else {
                continue;
            };
            let given = if type_of.is_empty() { 0 } else { type_of[row] as usize };
            let name = types.get(given).ok_or("a row of no type")?;
            let kind = *known[given].get_or_insert_with(|| numbered(&mut self.types, name));
            let (s, t) = if orientation == Orientation::Reverse { (t, s) } else { (s, t) };
            self.sources.push(s);
            self.targets.push(t);
            self.type_of.push(kind);
            if orientation == Orientation::Undirected {
                self.sources.push(t);
                self.targets.push(s);
                self.type_of.push(kind);
            }
        }
        if self.targets.len() > MOST {
            return Err(format!("a projection holds at most {MOST} relationships"));
        }
        Ok(())
    }

    pub fn finish(self, properties: Vec<(String, Column)>) -> Result<Graph, String> {
        let nodes = Nodes {
            ids: self.ids,
            labels: self.labels,
            sets: self.sets,
            set_of: self.set_of,
        };
        let links = linked(
            nodes.ids.len(),
            &self.sources,
            self.targets,
            self.types,
            self.type_of,
            Vec::new(),
        );
        let mut made = Graph {
            nodes: Arc::new(nodes),
            properties: Vec::with_capacity(properties.len()),
            links: Arc::new(links),
        };
        for (name, column) in properties {
            made = made.with_property(&name, column)?;
        }
        Ok(made)
    }
}

/// The relationships in the order `Links` holds them in, from any.
fn linked(
    nodes: usize,
    sources: &[u32],
    targets: Vec<u32>,
    types: Vec<String>,
    type_of: Vec<u32>,
    values: Vec<(String, Column)>,
) -> Links {
    let mut starts = vec![0u32; nodes + 1];
    for s in sources {
        starts[*s as usize + 1] += 1;
    }
    for i in 0..nodes {
        starts[i + 1] += starts[i];
    }
    // By source, those of one source as they came.
    let mut next = starts.clone();
    let mut order = vec![0u32; sources.len()];
    for (row, s) in sources.iter().enumerate() {
        let at = &mut next[*s as usize];
        order[*at as usize] = row as u32;
        *at += 1;
    }
    drop(next);
    // Then, of each source, those to one node together: a node's rank is when it was first led to.
    let mut rank_of = vec![0u32; nodes];
    let mut met_by = vec![u32::MAX; nodes];
    let mut ends: Vec<u32> = Vec::new();
    let mut placed: Vec<u32> = Vec::new();
    for source in 0..nodes {
        let some = &mut order[starts[source] as usize..starts[source + 1] as usize];
        ends.clear();
        for row in some.iter() {
            let target = targets[*row as usize] as usize;
            if met_by[target] != source as u32 {
                met_by[target] = source as u32;
                rank_of[target] = ends.len() as u32;
                ends.push(0);
            }
            ends[rank_of[target] as usize] += 1;
        }
        if ends.len() == some.len() {
            continue; // each leads to a node of its own
        }
        let mut before = 0;
        for end in ends.iter_mut() {
            (*end, before) = (before, before + *end);
        }
        placed.clear();
        placed.resize(some.len(), 0);
        for row in some.iter() {
            let at = &mut ends[rank_of[targets[*row as usize] as usize] as usize];
            placed[*at as usize] = *row;
            *at += 1;
        }
        some.copy_from_slice(&placed);
    }
    Links {
        starts,
        targets: order.iter().map(|row| targets[*row as usize]).collect(),
        types,
        type_of: order.iter().map(|row| type_of[*row as usize]).collect(),
        values: values
            .into_iter()
            .map(|(name, column)| (name, taken(&column, &order)))
            .collect(),
    }
}

/// In an order `taken` takes, one that holds no value.
pub const NONE: u32 = u32::MAX;

/// `column`'s values at `order`; a node at `NONE` holds none.
pub fn taken(column: &Column, order: &[u32]) -> Column {
    fn lists<T: Clone>(held: &Lists<T>, order: &[u32]) -> Lists<T> {
        let mut items = Vec::new();
        let ends = order
            .iter()
            .map(|at| {
                if *at != NONE {
                    items.extend_from_slice(held.get(*at as usize));
                }
                items.len() as u64
            })
            .collect();
        Lists { ends, items }
    }
    fn each<T: Copy + Default>(held: &[T], order: &[u32]) -> Vec<T> {
        let at = |at: &u32| if *at == NONE { T::default() } else { held[*at as usize] };
        order.iter().map(at).collect()
    }
    let values = match &column.values {
        Values::Whole(v) => Values::Whole(each(v, order)),
        Values::Real(v) => Values::Real(each(v, order)),
        Values::Wholes(v) => Values::Wholes(lists(v, order)),
        Values::Reals(v) => Values::Reals(lists(v, order)),
        Values::Json(v) => Values::Json(lists(v, order)),
    };
    let held = if column.held.is_empty() && !order.contains(&NONE) {
        Vec::new()
    } else {
        let state = |at: &u32| if *at == NONE { ABSENT } else { column.state(*at as usize) };
        order.iter().map(state).collect()
    };
    Column { values, held }
}

/// `graph` with `column` as node property `name`: a value for each of the nodes `ids`.
pub fn given(graph: &Graph, name: &str, ids: &[i64], column: &Column) -> Result<Graph, String> {
    if column.len() != ids.len() {
        return Err(format!("{} values for {} nodes", column.len(), ids.len()));
    }
    let at = positions(&graph.nodes, ids).map_err(|id| format!("no node has the id {id}"))?;
    let mut order = vec![NONE; graph.nodes.ids.len()];
    for (value, node) in at.iter().enumerate() {
        order[*node as usize] = value as u32;
    }
    graph.with_property(name, taken(column, &order))
}

/// `graph` with a relationship of type `kind` for each of `sources` and `targets` (positions), its
/// value property and values `value` where it has one.
pub fn related(
    graph: &Graph,
    sources: &[u32],
    targets: &[u32],
    kind: &str,
    value: Option<(&str, &[f64])>,
) -> Result<Graph, String> {
    use crate::VALUE;

    let nodes = graph.nodes.ids.len();
    let held = &*graph.links;
    let before = held.targets.len();
    if sources.len() != targets.len() || value.is_some_and(|(_, v)| v.len() != sources.len()) {
        return Err("columns of different lengths".to_string());
    }
    if before + sources.len() > MOST {
        return Err(format!("a projection holds at most {MOST} relationships"));
    }
    if sources.iter().chain(targets).any(|at| *at as usize >= nodes) {
        return Err("a relationship of no node".to_string());
    }
    let mut from = Vec::with_capacity(before + sources.len());
    for source in 0..nodes {
        let count = held.starts[source + 1] - held.starts[source];
        from.extend(std::iter::repeat_n(source as u32, count as usize));
    }
    from.extend_from_slice(sources);
    let mut to = held.targets.clone();
    to.extend_from_slice(targets);
    let mut types = held.types.clone();
    let mut type_of = held.type_of.clone();
    if !sources.is_empty() {
        type_of.resize(to.len(), numbered(&mut types, kind));
    }
    // Every property has a value for each relationship: none, of those it is not a property of.
    let mut values = held.values.clone();
    for (_, column) in &mut values {
        let Values::Real(real) = &mut column.values else {
            return Err("a relationship's value is a number".to_string());
        };
        if column.held.is_empty() {
            column.held.resize(before, VALUE);
        }
        real.resize(to.len(), 0.0);
        column.held.resize(to.len(), ABSENT);
    }
    if let Some((name, given)) = value {
        let at = match values.iter().position(|(held, _)| held == name) {
            Some(at) => at,
            None => {
                let none = Column { values: Values::Real(vec![0.0; to.len()]), held: vec![ABSENT; to.len()] };
                values.push((name.to_string(), none));
                values.len() - 1
            }
        };
        let column = &mut values[at].1;
        if let Values::Real(real) = &mut column.values {
            real[before..].copy_from_slice(given);
        }
        column.held[before..].fill(VALUE);
    }
    Ok(Graph {
        nodes: graph.nodes.clone(),
        properties: graph.properties.clone(),
        links: Arc::new(linked(nodes, &from, to, types, type_of, values)),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn text(names: &[&str]) -> Vec<String> {
        names.iter().map(|n| n.to_string()).collect()
    }

    /// Each relationship's ends (ids) and type, in the order held.
    pub fn told(graph: &Graph) -> Vec<(i64, i64, &str)> {
        let (n, l) = (&graph.nodes, &graph.links);
        (0..n.ids.len())
            .flat_map(|s| (l.starts[s] as usize..l.starts[s + 1] as usize).map(move |r| (s, r)))
            .map(|(s, r)| {
                (n.ids[s], n.ids[l.targets[r] as usize], l.types[l.type_of[r] as usize].as_str())
            })
            .collect()
    }

    #[test]
    fn a_node_read_under_several_labels_is_held_once_with_each_in_order() {
        let mut b = Building::default();
        b.label(&[5, 3], "Pet").unwrap();
        b.label(&[3, 9, 3], "Dog").unwrap();
        b.label(&[5, 9], "Dog").unwrap();
        let g = b.finish(vec![]).unwrap();
        assert_eq!(g.nodes.ids, [5, 3, 9]);
        let sets: Vec<Vec<&str>> = g
            .nodes
            .set_of
            .iter()
            .map(|s| g.nodes.sets[*s as usize].iter().map(|l| g.nodes.labels[*l as usize].as_str()).collect())
            .collect();
        assert_eq!(sets, [vec!["Pet", "Dog"], vec!["Pet", "Dog"], vec!["Dog"]]);
    }

    #[test]
    fn a_node_of_several_rows_stands_at_its_first_and_is_its_last() {
        let mut b = Building::default();
        let last = b.rows(&[7, 8, 7], &[text(&["A"]), text(&["B"])], &[0, 1, 1]).unwrap();
        assert_eq!(last, [2, 1]);
        let g = b.finish(vec![]).unwrap();
        assert_eq!(g.nodes.ids, [7, 8]);
        assert_eq!(g.nodes.set_of[0], g.nodes.set_of[1]);
    }

    #[test]
    fn parallel_self_and_unprojected_relationships() {
        let mut b = Building::default();
        b.label(&[1, 2, 3, 4], "N").unwrap();
        let kinds = text(&["R", "S", "unused"]);
        // 1 leads to 2, then 3, then 2 again; 9 is no node.
        b.relate(&[1, 1, 2, 1, 9, 3], &[2, 3, 2, 2, 1, 9], &kinds, &[0, 0, 1, 1, 2, 2], Orientation::Natural)
            .unwrap();
        assert_eq!(b.first_missing(&[1, 9], &[2, 1]), Some((1, End::Source)));
        assert_eq!(b.first_missing(&[1, 1], &[2, 9]), Some((1, End::Target)));
        let g = b.finish(vec![]).unwrap();
        assert_eq!(told(&g), [(1, 2, "R"), (1, 2, "S"), (1, 3, "R"), (2, 2, "S")]);
        assert_eq!(g.links.starts, [0, 3, 4, 4, 4]);
        assert_eq!(g.links.types, ["R", "S"]);
    }

    #[test]
    fn an_orientation_turns_a_relationship_or_holds_it_both_ways() {
        for (orientation, held) in [
            (Orientation::Reverse, vec![(2, 1, "R"), (2, 2, "R")]),
            (Orientation::Undirected, vec![(1, 2, "R"), (2, 1, "R"), (2, 2, "R"), (2, 2, "R")]),
        ] {
            let mut b = Building::default();
            b.label(&[1, 2], "N").unwrap();
            b.relate(&[1, 2], &[2, 2], &text(&["R"]), &[], orientation).unwrap();
            assert_eq!(told(&b.finish(vec![]).unwrap()), held);
        }
    }

    #[test]
    fn a_relationship_added_comes_with_its_value_and_no_other_has_one() {
        let mut b = Building::default();
        b.label(&[1, 2, 3], "N").unwrap();
        b.relate(&[1, 1], &[2, 3], &text(&["R"]), &[], Orientation::Natural).unwrap();
        let g = b.finish(vec![]).unwrap();
        let g = related(&g, &[0, 2], &[1, 0], "LIKE", Some(("score", &[0.5, 0.25]))).unwrap();
        assert_eq!(told(&g), [(1, 2, "R"), (1, 2, "LIKE"), (1, 3, "R"), (3, 1, "LIKE")]);
        let (name, column) = &g.links.values[0];
        assert_eq!(name, "score");
        assert_eq!(column.held, [ABSENT, crate::VALUE, ABSENT, crate::VALUE]);
        assert_eq!(column.values, Values::Real(vec![0.0, 0.5, 0.0, 0.25]));
        // A second type, with no value, leaves the first's where they are.
        let g = related(&g, &[0], &[1], "NEXT", None).unwrap();
        assert_eq!(told(&g)[..3], [(1, 2, "R"), (1, 2, "LIKE"), (1, 2, "NEXT")]);
        assert_eq!(g.links.values[0].1.held, [0, 2, 0, 0, 2]);
        assert!(related(&g, &[9], &[0], "X", None).is_err());
    }

    #[test]
    fn a_property_is_of_the_nodes_given_it() {
        let mut b = Building::default();
        b.label(&[1, 2, 3], "N").unwrap();
        let g = b.finish(vec![]).unwrap();
        let some = Column { values: Values::Whole(vec![30, 10]), held: vec![] };
        let one = given(&g, "p", &[3, 1], &some).unwrap();
        let held = one.property("p").unwrap();
        assert_eq!(held.values, Values::Whole(vec![10, 0, 30]));
        assert_eq!(held.held, [crate::VALUE, ABSENT, crate::VALUE]);
        assert!(g.property("p").is_none(), "the graph it was given to is as it was");
        assert!(Arc::ptr_eq(&g.links, &one.links));
        let lists = Lists { ends: vec![2, 3], items: vec![7, 8, 9] };
        let lists = Column { values: Values::Wholes(lists), held: vec![crate::NULL, crate::VALUE] };
        let two = given(&one, "q", &[2, 1], &lists).unwrap();
        let held = two.property("q").unwrap();
        assert_eq!(held.held, [crate::VALUE, crate::NULL, ABSENT]);
        assert_eq!(held.values, Values::Wholes(Lists { ends: vec![1, 3, 3], items: vec![9, 7, 8] }));
        assert!(given(&g, "p", &[4, 1], &some).is_err());
        assert!(given(&g, "p", &[1], &some).is_err());
    }

    #[test]
    fn positions_name_the_first_id_that_is_no_node() {
        let mut b = Building::default();
        b.label(&[-4, 1 << 40], "N").unwrap();
        let g = b.finish(vec![]).unwrap();
        assert_eq!(positions(&g.nodes, &[1 << 40, -4]), Ok(vec![1, 0]));
        assert_eq!(positions(&g.nodes, &[1 << 40, 8, 9]), Err(8));
    }
}
