// The searches of APOC's path procedures, over the steps they read from the caller's own graph: a
// step is one relationship as it is walked, from a node to a node, and a path is answered as the
// numbers of its steps. Each search goes one path at a time, in APOC's order, on one core.

use std::cmp::Reverse;
use std::collections::BinaryHeap;

use crate::run::{Run, Stopped};
use crate::Lists;

/// The steps read, and by each node (its number) those that leave it, in the order given.
pub struct Steps {
    ends: Vec<u32>,
    leaving: Vec<Vec<u32>>,
    leading: Vec<Vec<u32>>,
    begins: Vec<u32>,
}

/// A cost, ordered.
#[derive(Clone, Copy, PartialEq)]
struct Cost(f64);

impl Eq for Cost {}

impl PartialOrd for Cost {
    fn partial_cmp(&self, other: &Cost) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Cost {
    fn cmp(&self, other: &Cost) -> std::cmp::Ordering {
        self.0.total_cmp(&other.0)
    }
}

/// Paths begun, each one step on from another: they share what they have in common.
struct Begun {
    node: u32,
    /// The path this goes on from and the step it goes on by; None at a start.
    on: Option<(u32, u32)>,
    length: u32,
}

/// The steps of path `at`, in their order.
fn walked(begun: &[Begun], mut at: u32, into: &mut Lists<u32>) {
    let begins = into.items.len();
    while let Some((before, step)) = begun[at as usize].on {
        into.items.push(step);
        at = before;
    }
    into.items[begins..].reverse();
    into.ends.push(into.items.len() as u64);
}

/// Whether path `at` passes `node`.
fn passes(begun: &[Begun], mut at: u32, node: u32) -> bool {
    loop {
        let path = &begun[at as usize];
        if path.node == node {
            return true;
        }
        match path.on {
            Some((before, _)) => at = before,
            None => return false,
        }
    }
}

fn none() -> Lists<u32> {
    Lists {
        ends: Vec::new(),
        items: Vec::new(),
    }
}

/// What a walk does at a node: whether the path to it is answered, and whether the walk goes on.
#[derive(Clone, Copy)]
pub struct Verdict {
    pub answered: bool,
    pub goes_on: bool,
}

/// How a walk to each node once goes.
pub struct Walk {
    /// Of each node, the verdict where the walk starts from it, and where it comes to it.
    pub at_start: Vec<Verdict>,
    pub met: Vec<Verdict>,
    /// The most steps of a path, and the most paths; None: however many.
    pub most: Option<u32>,
    pub limit: Option<usize>,
    pub depth_first: bool,
}

impl Steps {
    /// Step `i` goes from `begins[i]` to `ends[i]`, each the number of one of `nodes` nodes.
    pub fn of(nodes: usize, begins: Vec<u32>, ends: Vec<u32>) -> Result<Steps, String> {
        if begins.len() != ends.len() || begins.iter().chain(&ends).any(|n| *n as usize >= nodes) {
            return Err("a step between nodes that were not read".to_string());
        }
        let by = |of: &[u32]| {
            let mut steps = vec![Vec::new(); nodes];
            of.iter()
                .enumerate()
                .for_each(|(step, node)| steps[*node as usize].push(step as u32));
            steps
        };
        Ok(Steps {
            leaving: by(&begins),
            leading: by(&ends),
            begins,
            ends,
        })
    }

    pub fn nodes(&self) -> usize {
        self.leaving.len()
    }

    pub fn count(&self) -> usize {
        self.ends.len()
    }

    /// The path to each node the walk answers, each node walked to once, and the start each is
    /// from.
    pub fn tree(&self, run: &Run, starts: &[u32], walk: &Walk) -> Result<(Vec<u32>, Lists<u32>), Stopped> {
        let mut begun: Vec<Begun> = Vec::new();
        let mut from: Vec<u32> = Vec::new(); // the start of each path begun
                                             // Depth first, the last is taken first: what goes on from a path, its first step first.
        let mut waiting = std::collections::VecDeque::new();
        for start in starts {
            waiting.push_back(begun.len() as u32);
            begun.push(Begun {
                node: *start,
                on: None,
                length: 0,
            });
            from.push(*start);
        }
        if walk.depth_first {
            waiting.make_contiguous().reverse();
        }
        let mut reached = vec![false; self.nodes()];
        let (mut found_from, mut found) = (Vec::new(), none());
        let mut turns = 0;
        while walk.limit.is_none_or(|limit| found.ends.len() < limit) {
            let taken = if walk.depth_first {
                waiting.pop_back()
            } else {
                waiting.pop_front()
            };
            let Some(at) = taken else { break };
            run.go_on_at(turns)?;
            turns += 1;
            let (node, length) = (begun[at as usize].node, begun[at as usize].length);
            if std::mem::replace(&mut reached[node as usize], true) {
                continue;
            }
            let verdicts = if length == 0 { &walk.at_start } else { &walk.met };
            let verdict = verdicts[node as usize];
            if verdict.answered {
                found_from.push(from[at as usize]);
                walked(&begun, at, &mut found);
            }
            if verdict.goes_on && walk.most.is_none_or(|most| length < most) {
                let first = waiting.len();
                for step in &self.leaving[node as usize] {
                    let to = self.ends[*step as usize];
                    if !reached[to as usize] {
                        waiting.push_back(begun.len() as u32);
                        begun.push(Begun {
                            node: to,
                            on: Some((at, *step)),
                            length: length + 1,
                        });
                        from.push(from[at as usize]);
                    }
                }
                if walk.depth_first {
                    waiting.make_contiguous()[first..].reverse();
                }
            }
        }
        Ok((found_from, found))
    }

    /// The least cost from each node that reaches `end` to it; infinite where one does not.
    fn to_end(&self, run: &Run, end: u32, costs: impl Fn(usize) -> f64) -> Result<Vec<Option<f64>>, Stopped> {
        let mut least = vec![None; self.nodes()];
        let mut waiting = BinaryHeap::from([Reverse((Cost(0.0), end))]);
        let mut turns = 0;
        while let Some(Reverse((Cost(spent), node))) = waiting.pop() {
            run.go_on_at(turns)?;
            turns += 1;
            if least[node as usize].is_some() {
                continue;
            }
            least[node as usize] = Some(spent);
            for step in &self.leading[node as usize] {
                let before = self.begins[*step as usize];
                if least[before as usize].is_none() {
                    waiting.push(Reverse((Cost(spent + costs(*step as usize)), before)));
                }
            }
        }
        Ok(least)
    }

    /// The `count` paths of least cost from `start` to `end`, no node in one twice, and the cost
    /// of each; `costs`: each step's. A path begun is taken up in the order of what it costs at the
    /// least once it reaches `end`, of two alike the one begun last.
    pub fn cheapest(
        &self,
        run: &Run,
        costs: &[f64],
        (start, end): (u32, u32),
        count: usize,
    ) -> Result<(Vec<f64>, Lists<u32>), Stopped> {
        let (mut spents, mut found) = (Vec::new(), none());
        let least = self.to_end(run, end, |step| costs[step])?;
        let Some(first) = least[start as usize] else {
            return Ok((spents, found));
        };
        let mut begun = vec![Begun {
            node: start,
            on: None,
            length: 0,
        }];
        // What the path costs at the least, when it was begun, and what it cost so far.
        let mut waiting = BinaryHeap::from([(Reverse(Cost(first)), 0u32, Cost(0.0))]);
        let mut turns = 0;
        while let Some((_, at, Cost(spent))) = waiting.pop() {
            run.go_on_at(turns)?;
            turns += 1;
            let node = begun[at as usize].node;
            if node == end {
                spents.push(spent);
                walked(&begun, at, &mut found);
                if spents.len() == count {
                    break;
                }
                continue;
            }
            for step in &self.leaving[node as usize] {
                let to = self.ends[*step as usize];
                let Some(rest) = least[to as usize] else { continue };
                if !passes(&begun, at, to) {
                    let spent = spent + costs[*step as usize];
                    waiting.push((Reverse(Cost(spent + rest)), begun.len() as u32, Cost(spent)));
                    begun.push(Begun {
                        node: to,
                        on: Some((at, *step)),
                        length: 0,
                    });
                }
            }
        }
        Ok((spents, found))
    }

    /// Every path from `start` to `end` of at most `most` steps, no node in one twice, the
    /// shortest first.
    pub fn simple(&self, run: &Run, start: u32, end: u32, most: usize) -> Result<Lists<u32>, Stopped> {
        if start == end {
            return Ok(Lists {
                ends: vec![0],
                items: Vec::new(),
            });
        }
        let hops = self.to_end(run, end, |_| 1.0)?;
        let mut passed = vec![false; self.nodes()];
        passed[start as usize] = true;
        let mut path: Vec<u32> = Vec::new();
        let mut read = vec![0usize]; // of each node of the path, how many of its steps are taken
        let mut by_length: Vec<Vec<u32>> = Vec::new();
        let mut turns = 0;
        while let Some(taken) = read.last_mut() {
            run.go_on_at(turns)?;
            turns += 1;
            let node = path.last().map_or(start, |step| self.ends[*step as usize]);
            let Some(step) = self.leaving[node as usize].get(*taken) else {
                read.pop();
                if let Some(step) = path.pop() {
                    passed[self.ends[step as usize] as usize] = false;
                }
                continue;
            };
            *taken += 1;
            let to = self.ends[*step as usize] as usize;
            let length = path.len() + 1;
            let in_reach = hops[to].is_some_and(|hops| length as f64 + hops <= most as f64);
            if !in_reach || passed[to] {
                continue;
            }
            path.push(*step);
            if to == end as usize {
                if by_length.len() < length {
                    by_length.resize_with(length, Vec::new);
                }
                by_length[length - 1].extend(&path);
                path.pop();
                continue;
            }
            passed[to] = true;
            read.push(0);
        }
        let mut found = none();
        for (i, paths) in by_length.iter().enumerate() {
            for path in paths.chunks(i + 1) {
                found.items.extend(path);
                found.ends.push(found.items.len() as u64);
            }
        }
        Ok(found)
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::AtomicBool;

    use super::*;

    fn steps(nodes: usize, pairs: &[(u32, u32)]) -> Steps {
        Steps::of(
            nodes,
            pairs.iter().map(|p| p.0).collect(),
            pairs.iter().map(|p| p.1).collect(),
        )
        .unwrap()
    }

    fn paths(lists: &Lists<u32>) -> Vec<Vec<u32>> {
        (0..lists.ends.len()).map(|i| lists.get(i).to_vec()).collect()
    }

    //  0 -> 1 -> 3, 0 -> 2 -> 3, 1 -> 2, 3 -> 0, 3 -> 4
    const PAIRS: [(u32, u32); 7] = [(0, 1), (0, 2), (1, 3), (2, 3), (1, 2), (3, 0), (3, 4)];

    #[test]
    fn the_cheapest_paths_come_in_the_order_of_their_cost() {
        let never = AtomicBool::new(false);
        let run = Run::on(1, &never);
        let held = steps(6, &PAIRS);
        let costs = [1.0, 5.0, 1.0, 0.5, 1.0, 1.0, 1.0];
        let (spent, found) = held.cheapest(&run, &costs, (0, 3), 9).unwrap();
        assert_eq!(spent, [2.0, 2.5, 5.5]);
        assert_eq!(paths(&found), [vec![0, 2], vec![0, 4, 3], vec![1, 3]]);
        assert_eq!(held.cheapest(&run, &costs, (0, 3), 1).unwrap().0, [2.0]);
        // Of two paths alike, the one begun last.
        let (_, alike) = held.cheapest(&run, &[1.0; 7], (0, 3), 2).unwrap();
        assert_eq!(paths(&alike), [vec![1, 3], vec![0, 2]]);
        assert!(held.cheapest(&run, &costs, (0, 5), 1).unwrap().0.is_empty());
        assert_eq!(held.cheapest(&run, &costs, (3, 3), 2).unwrap().0, [0.0]);
    }

    #[test]
    fn every_simple_path_comes_once_the_shortest_first() {
        let never = AtomicBool::new(false);
        let run = Run::on(1, &never);
        let held = steps(6, &PAIRS);
        let go = |from, to, most| paths(&held.simple(&run, from, to, most).unwrap());
        assert_eq!(go(0, 4, 9), [vec![0, 2, 6], vec![1, 3, 6], vec![0, 4, 3, 6]]);
        assert_eq!(go(0, 4, 3), [vec![0, 2, 6], vec![1, 3, 6]]);
        assert_eq!(go(0, 0, 0), [Vec::<u32>::new()]);
        assert!(go(4, 0, 9).is_empty() && go(0, 4, 2).is_empty());
    }

    #[test]
    fn a_tree_walks_to_each_node_once() {
        let never = AtomicBool::new(false);
        let run = Run::on(1, &never);
        let held = steps(6, &PAIRS);
        let all = vec![
            Verdict {
                answered: true,
                goes_on: true
            };
            6
        ];
        let walk = |depth_first, most, limit| Walk {
            at_start: all.clone(),
            met: all.clone(),
            most,
            limit,
            depth_first,
        };
        let go = |walk: Walk| held.tree(&run, &[0, 5], &walk).unwrap();
        let (from, found) = go(walk(false, None, None));
        assert_eq!(from, [0, 5, 0, 0, 0, 0]);
        assert_eq!(
            paths(&found),
            [vec![], vec![], vec![0], vec![1], vec![0, 2], vec![0, 2, 6]]
        );
        let (from, found) = go(walk(true, None, None));
        assert_eq!(from, [0, 0, 0, 0, 0, 5]);
        assert_eq!(
            paths(&found),
            [vec![], vec![0], vec![0, 2], vec![0, 2, 6], vec![0, 4], vec![]]
        );
        assert_eq!(go(walk(false, Some(1), None)).0.len(), 4);
        assert_eq!(go(walk(true, None, Some(2))).0.len(), 2);
        assert_eq!(go(walk(true, None, Some(0))).0.len(), 0);
    }

    #[test]
    fn a_search_through_more_paths_than_can_be_walked_stops() {
        let stop = AtomicBool::new(false);
        // 40 pairs of steps one after another: 2^40 paths.
        let pairs: Vec<(u32, u32)> = (0..40).flat_map(|n| [(n, n + 1); 2]).collect();
        let held = steps(41, &pairs);
        std::thread::scope(|scope| {
            let search = scope.spawn(|| held.simple(&Run::on(1, &stop), 0, 40, 40).map(|_| ()));
            std::thread::sleep(std::time::Duration::from_millis(50));
            stop.store(true, std::sync::atomic::Ordering::Relaxed);
            assert_eq!(search.join().unwrap(), Err(Stopped));
        });
    }
}
