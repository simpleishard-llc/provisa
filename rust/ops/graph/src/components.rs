// The weakly and the strongly connected components. A component is known by the position of its
// first node.

use std::sync::atomic::{AtomicU32, Ordering::Relaxed};

use crate::led::Led;
use crate::run::{Run, Stopped};

/// Each node's first node met going up from `node`, each step made shorter for the next to go.
fn first_of(above: &[AtomicU32], mut node: u32) -> u32 {
    loop {
        let next = above[node as usize].load(Relaxed);
        if next == node {
            return node;
        }
        let after = above[next as usize].load(Relaxed);
        if after != next {
            // Another thread may have set a lower one: then it stays.
            let _ = above[node as usize].compare_exchange(next, after, Relaxed, Relaxed);
        }
        node = after;
    }
}

/// Each node's component, its relationships read in either direction. A node is only ever put below
/// one before it, by whichever thread, so the last one above is the component's first node.
pub fn weak(led: &Led, run: &Run) -> Result<Vec<u32>, Stopped> {
    let above: Vec<AtomicU32> = (0..led.count() as u32).map(AtomicU32::new).collect();
    run.over(led.count(), |nodes| {
        for node in nodes {
            for to in led.to(node) {
                loop {
                    let (a, b) = (first_of(&above, node as u32), first_of(&above, *to));
                    let (first, later) = (a.min(b), a.max(b));
                    let put = || above[later as usize].compare_exchange(later, first, Relaxed, Relaxed);
                    if a == b || put().is_ok() {
                        break;
                    }
                }
            }
        }
    })?;
    let mut found = vec![0; led.count()];
    run.fill(&mut found, |node| first_of(&above, node as u32))?;
    Ok(found)
}

const UNSEEN: u32 = u32::MAX;

/// Each node's component: the nodes it reaches that reach it. Tarjan's search, which goes from node
/// to node and so runs on one core; it holds its own stack, a chain being as long as the graph.
pub fn strong(led: &Led, run: &Run) -> Result<Vec<u32>, Stopped> {
    let count = led.count();
    let mut found = vec![UNSEEN; count];
    // When each node was met, and the first met of those it is known to reach that are open.
    let mut met = vec![UNSEEN; count];
    let mut low = vec![0u32; count];
    let mut open: Vec<u32> = Vec::new();
    let mut path: Vec<(u32, u32)> = Vec::new(); // a node, and how many of its `to` are read
    let mut next = 0;
    let mut steps = 0;
    for root in 0..count {
        if met[root] != UNSEEN {
            continue;
        }
        path.push((root as u32, 0));
        while let Some((node, read)) = path.last_mut() {
            run.go_on_at(steps)?;
            steps += 1;
            let at = *node as usize;
            if met[at] == UNSEEN {
                (met[at], low[at]) = (next, next);
                next += 1;
                open.push(*node);
            }
            if let Some(to) = led.to(at).get(*read as usize) {
                *read += 1;
                let other = *to as usize;
                if met[other] == UNSEEN {
                    path.push((*to, 0));
                } else if found[other] == UNSEEN {
                    low[at] = low[at].min(met[other]);
                }
                continue;
            }
            path.pop();
            if let Some((before, _)) = path.last() {
                low[*before as usize] = low[*before as usize].min(low[at]);
            }
            if low[at] == met[at] {
                let begins = open.iter().rposition(|n| *n as usize == at).expect("it is open");
                let first = *open[begins..].iter().min().expect("it holds the node");
                open.drain(begins..).for_each(|n| found[n as usize] = first);
            }
        }
    }
    Ok(found)
}

/// Components known by their rank among them (0, 1, 2, ...) in place of their first node.
pub fn ranked(found: &mut [u32]) {
    let mut ranks = vec![0; found.len()];
    let mut next = 0;
    for node in 0..found.len() {
        let first = found[node] as usize;
        if first == node {
            ranks[node] = next;
            next += 1;
        }
        found[node] = ranks[first]; // the first node comes before the others
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::AtomicBool;

    use super::*;
    use crate::led::tests::{drawn, led};

    /// The components by their definition: `reach` from each node, by a search.
    fn defined(led: &Led, strong: bool) -> Vec<u32> {
        let turned = led.turned();
        let reached = |from: usize, ways: &[&Led]| {
            let mut seen = vec![false; led.count()];
            seen[from] = true;
            let mut waiting = vec![from];
            while let Some(node) = waiting.pop() {
                for to in ways.iter().flat_map(|led| led.to(node)) {
                    if !std::mem::replace(&mut seen[*to as usize], true) {
                        waiting.push(*to as usize);
                    }
                }
            }
            seen
        };
        let first = |node| {
            if !strong {
                return reached(node, &[led, &turned]).iter().position(|r| *r);
            }
            let (out, into) = (reached(node, &[led]), reached(node, &[&turned]));
            (0..led.count()).find(|n| out[*n] && into[*n])
        };
        (0..led.count()).map(|node| first(node).unwrap() as u32).collect()
    }

    #[test]
    fn components_are_those_of_their_definition() {
        let never = AtomicBool::new(false);
        for size in [0, 150, 300, 400, 900] {
            let held = led(300, &drawn(300, size, false));
            for cores in [1, 4] {
                let run = Run::on(cores, &never);
                assert_eq!(weak(&held, &run).unwrap(), defined(&held, false), "{size}");
                assert_eq!(strong(&held, &run).unwrap(), defined(&held, true), "{size}");
            }
        }
    }

    #[test]
    fn many_threads_find_one_answer() {
        let never = AtomicBool::new(false);
        let held = led(100_000, &drawn(100_000, 120_000, false));
        let one = weak(&held, &Run::on(1, &never)).unwrap();
        for _ in 0..5 {
            assert_eq!(weak(&held, &Run::on(8, &never)).unwrap(), one);
        }
    }

    #[test]
    fn a_chain_as_long_as_the_graph_overflows_no_stack() {
        let never = AtomicBool::new(false);
        let count = 500_000;
        let mut pairs: Vec<(u32, u32)> = (1..count).map(|n| (n - 1, n)).collect();
        let chain = strong(&led(count as usize, &pairs), &Run::on(1, &never)).unwrap();
        assert!(chain.iter().enumerate().all(|(n, c)| n == *c as usize));
        pairs.push((count - 1, 0));
        let ring = strong(&led(count as usize, &pairs), &Run::on(1, &never)).unwrap();
        assert!(ring.iter().all(|c| *c == 0));
    }

    #[test]
    fn a_rank_is_by_the_first_node() {
        let mut found = vec![0, 1, 0, 3, 1, 3];
        ranked(&mut found);
        assert_eq!(found, [0, 1, 0, 2, 1, 2]);
    }
}
