// What one call runs over: the nodes carrying some labels and the relationships of some types
// between them. It is the graph itself and which label sets and types are chosen: no array of the
// graph is copied to choose.

use crate::led::Led;
use crate::run::{Run, Stopped};
use crate::Graph;

#[derive(Clone, Debug)]
pub struct View {
    pub graph: Graph,
    /// Of each set of labels, whether its nodes are chosen; `None`: every node.
    sets: Option<Vec<bool>>,
    /// Of each type, whether its relationships are; `None`: every one.
    types: Option<Vec<bool>>,
}

/// The relationships of a view by the node each leaves, those between the same two nodes one with
/// their number. A node is its position among the view's.
#[derive(Debug, PartialEq)]
pub struct Joined {
    pub starts: Vec<i32>,
    pub targets: Vec<i32>,
    pub counts: Vec<f64>,
}

const LEFT_OUT: u32 = u32::MAX;

impl View {
    /// `labels`, `types`: those chosen, by name; `None`: every one.
    pub fn of(graph: Graph, labels: Option<&[String]>, types: Option<&[String]>) -> View {
        let sets = labels.map(|names| {
            let held = &graph.nodes.labels;
            let numbers: Vec<u32> = (0..held.len() as u32)
                .filter(|i| names.contains(&held[*i as usize]))
                .collect();
            graph.carrying(&numbers)
        });
        let types = types.map(|names| graph.links.types.iter().map(|t| names.contains(t)).collect());
        View { graph, sets, types }
    }

    fn holds(&self, node: usize) -> bool {
        self.sets
            .as_ref()
            .is_none_or(|sets| sets[self.graph.nodes.set_of[node] as usize])
    }

    /// The position in the graph of each of the view's nodes.
    pub fn nodes(&self) -> impl Iterator<Item = usize> + '_ {
        (0..self.graph.nodes.ids.len()).filter(|i| self.holds(*i))
    }

    pub fn ids(&self) -> Vec<i64> {
        self.nodes().map(|i| self.graph.nodes.ids[i]).collect()
    }

    /// Its relationships: of each node, in the order it first led to each other
    /// (`crate::Links`), or, `by_position`, in the order of the nodes led to.
    pub fn joined(&self, by_position: bool) -> Result<Joined, String> {
        let links = &self.graph.links;
        let count = self.graph.nodes.ids.len();
        // Each node's position among those chosen; none is worked out where all are.
        let mut chosen = 0u32;
        let at: Option<Vec<u32>> = self.sets.is_some().then(|| {
            (0..count)
                .map(|i| {
                    if !self.holds(i) {
                        return LEFT_OUT;
                    }
                    chosen += 1;
                    chosen - 1
                })
                .collect()
        });
        let position = |i: usize| at.as_ref().map_or(i as u32, |at| at[i]);
        if at.as_ref().map_or(count, |_| chosen as usize) > i32::MAX as usize {
            return Err(format!("an algorithm runs over at most {} nodes", i32::MAX));
        }
        let mut out = Joined {
            starts: vec![0],
            targets: Vec::new(),
            counts: Vec::new(),
        };
        if self.sets.is_none() && self.types.is_none() {
            out.targets.reserve(links.targets.len());
            out.counts.reserve(links.targets.len());
        }
        let mut some: Vec<(i32, f64)> = Vec::new();
        for node in 0..count {
            if position(node) == LEFT_OUT {
                continue;
            }
            some.clear();
            for link in links.starts[node] as usize..links.starts[node + 1] as usize {
                if self.types.as_ref().is_some_and(|t| !t[links.type_of[link] as usize]) {
                    continue;
                }
                let target = position(links.targets[link] as usize);
                if target == LEFT_OUT {
                    continue;
                }
                // Those to the same node are together.
                match some.last_mut() {
                    Some((last, times)) if *last == target as i32 => *times += 1.0,
                    _ => some.push((target as i32, 1.0)),
                }
            }
            if by_position {
                some.sort_unstable_by_key(|(target, _)| *target);
            }
            out.targets.extend(some.iter().map(|(target, _)| *target));
            out.counts.extend(some.iter().map(|(_, times)| *times));
            let end = i32::try_from(out.targets.len());
            out.starts
                .push(end.map_err(|_| format!("an algorithm runs over at most {} pairs of joined nodes", i32::MAX))?);
        }
        Ok(out)
    }

    /// Its relationships as the algorithms walk them, in the order of the nodes led to.
    pub fn led(&self, run: &Run) -> Result<Led, Stopped> {
        let links = &self.graph.links;
        let nodes: Vec<u32> = self.nodes().map(|i| i as u32).collect();
        let mut at = vec![LEFT_OUT; self.graph.nodes.ids.len()];
        for (position, node) in nodes.iter().enumerate() {
            at[*node as usize] = position as u32;
        }
        Led::of(nodes.len(), run, |position, some| {
            let node = nodes[position] as usize;
            for link in links.starts[node] as usize..links.starts[node + 1] as usize {
                let chosen = self.types.as_ref().is_none_or(|t| t[links.type_of[link] as usize]);
                let target = at[links.targets[link] as usize];
                if chosen && target != LEFT_OUT {
                    some.push(target);
                }
            }
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::build::{Building, Orientation};

    fn graph() -> Graph {
        let mut b = Building::default();
        b.label(&[10, 11, 12, 13], "A").unwrap();
        b.label(&[11, 13, 14], "B").unwrap();
        let kinds = ["R".to_string(), "S".to_string()];
        let from = [10, 10, 10, 10, 11, 13, 14];
        let to = [13, 11, 13, 13, 11, 14, 10];
        b.relate(&from, &to, &kinds, &[0, 0, 1, 0, 0, 1, 0], Orientation::Natural)
            .unwrap();
        b.finish(vec![]).unwrap()
    }

    fn names(some: &[&str]) -> Vec<String> {
        some.iter().map(|n| n.to_string()).collect()
    }

    #[test]
    fn every_node_and_relationship() {
        let all = View::of(graph(), None, None);
        assert_eq!(all.ids(), [10, 11, 12, 13, 14]);
        let first = all.joined(false).unwrap();
        assert_eq!(first.starts, [0, 2, 3, 3, 4, 5]);
        assert_eq!(first.targets, [3, 1, 1, 4, 0]);
        assert_eq!(first.counts, [3.0, 1.0, 1.0, 1.0, 1.0]);
        assert_eq!(all.joined(true).unwrap().targets, [1, 3, 1, 4, 0]);
        assert_eq!(all.joined(true).unwrap().counts, [1.0, 3.0, 1.0, 1.0, 1.0]);
    }

    #[test]
    fn some_labels_and_types() {
        let b = View::of(graph(), Some(&names(&["B"])), None);
        assert_eq!(b.ids(), [11, 13, 14]);
        let joined = b.joined(false).unwrap();
        assert_eq!((joined.starts, joined.targets), (vec![0, 1, 2, 2], vec![0, 2]));
        let r = View::of(graph(), None, Some(&names(&["R"]))).joined(false).unwrap();
        assert_eq!((r.targets, r.counts), (vec![3, 1, 1, 0], vec![2.0, 1.0, 1.0, 1.0]));
        let none = View::of(graph(), Some(&[]), Some(&[]));
        assert_eq!(none.ids(), Vec::<i64>::new());
        assert_eq!(none.joined(true).unwrap().starts, [0]);
    }
}
