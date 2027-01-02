// Searches and shortest paths, in the order Neo4j visits nodes: a node's neighbours in the order of
// their positions. Each relationship costs 1, a projection holding no weight. A search from one
// node is in an order, each step depending on the last, and runs on one core.

use std::collections::VecDeque;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};

use crate::led::Led;
use crate::run::{Run, Spare, Stopped};
use crate::Lists;

/// The nodes in the order they are visited from `source`, to the first of `targets` reached and no
/// further than `most` relationships away (None: however far). Depth first, a node goes on from the
/// neighbour it met last.
pub fn visited(
    led: &Led,
    run: &Run,
    source: u32,
    targets: &[u32],
    most: Option<u64>,
    depth_first: bool,
) -> Result<Vec<u32>, Stopped> {
    let mut ends = vec![false; led.count()];
    targets.iter().for_each(|target| ends[*target as usize] = true);
    let mut met = vec![false; led.count()];
    met[source as usize] = true;
    let mut waiting = VecDeque::from([(source, 0u64)]);
    let mut order = Vec::new();
    while let Some((node, depth)) = if depth_first {
        waiting.pop_back()
    } else {
        waiting.pop_front()
    } {
        run.go_on_at(order.len())?;
        order.push(node);
        if ends[node as usize] {
            break;
        }
        if most == Some(depth) {
            continue;
        }
        for to in led.to(node as usize) {
            if !std::mem::replace(&mut met[*to as usize], true) {
                waiting.push_back((*to, depth + 1));
            }
        }
    }
    Ok(order)
}

/// A node that is not reached, where the node before it is told.
pub const NOT_REACHED: u32 = u32::MAX;

/// Of each node `source` reaches, the node before it on a shortest path to it (`source` its own):
/// a spanning tree, and since every relationship costs the same a least and a greatest one. The
/// search ends once it has come by `enough` nodes that `wanted` is so of, each told in turn.
fn before(
    led: &Led,
    run: &Run,
    source: u32,
    mut wanted: impl FnMut(u32) -> bool,
    mut enough: usize,
) -> Result<Vec<u32>, Stopped> {
    let mut before = vec![NOT_REACHED; led.count()];
    before[source as usize] = source;
    let mut waiting = VecDeque::from([source]);
    let mut steps = 0;
    while let Some(node) = waiting.pop_front() {
        run.go_on_at(steps)?;
        steps += 1;
        if wanted(node) {
            enough -= 1;
            if enough == 0 {
                break;
            }
        }
        for to in led.to(node as usize) {
            if before[*to as usize] == NOT_REACHED {
                before[*to as usize] = node;
                waiting.push_back(*to);
            }
        }
    }
    Ok(before)
}

/// The node before each in a spanning tree of the nodes `source` reaches.
pub fn spanning_tree(led: &Led, run: &Run, source: u32) -> Result<Vec<u32>, Stopped> {
    before(led, run, source, |_| false, 0)
}

/// A shortest path to each of `targets` that `source` reaches, the nearest first.
pub fn shortest(led: &Led, run: &Run, source: u32, targets: &[u32]) -> Result<Lists<u32>, Stopped> {
    let mut wanted = vec![false; led.count()];
    targets.iter().for_each(|target| wanted[*target as usize] = true);
    let asked = wanted.iter().filter(|wanted| **wanted).count();
    let mut found = Vec::new();
    let is_wanted = |node: u32| {
        let wanted = wanted[node as usize];
        if wanted {
            found.push(node);
        }
        wanted
    };
    let before = before(led, run, source, is_wanted, asked)?;
    let mut paths = Lists {
        ends: Vec::new(),
        items: Vec::new(),
    };
    for target in found {
        let begins = paths.items.len();
        let mut node = target;
        paths.items.push(node);
        while node != source {
            node = before[node as usize];
            paths.items.push(node);
        }
        paths.items[begins..].reverse();
        paths.ends.push(paths.items.len() as u64);
    }
    Ok(paths)
}

/// Every two nodes one of which reaches the other, and how many relationships away.
#[derive(Debug, Default, PartialEq)]
pub struct Pairs {
    pub sources: Vec<u32>,
    pub targets: Vec<u32>,
    pub distances: Vec<u32>,
}

/// The distance from each node to each other node it reaches, by source and the nearest first;
/// None where they are more than `most`.
pub fn distances(led: &Led, run: &Run, most: usize) -> Result<Option<Pairs>, Stopped> {
    const AT_ONCE: usize = 64;
    let count = led.count();
    let size = AtomicUsize::new(0);
    let searches = Spare::default();
    let parts = run.each(count.div_ceil(AT_ONCE), |piece| {
        let mut part = Pairs::default();
        let sources = piece * AT_ONCE..count.min((piece + 1) * AT_ONCE);
        // By node, the last source (and 1) that reached it.
        searches.with(
            || (vec![0u32; count], Vec::new()),
            |(met, order)| {
                for source in sources {
                    run.go_on()?;
                    if size.load(Relaxed) > most {
                        return Ok(());
                    }
                    let mark = source as u32 + 1;
                    met[source] = mark;
                    order.clear();
                    order.push((source as u32, 0u32));
                    let mut read = 0;
                    while let Some((node, distance)) = order.get(read).copied() {
                        read += 1;
                        for to in led.to(node as usize) {
                            if std::mem::replace(&mut met[*to as usize], mark) != mark {
                                order.push((*to, distance + 1));
                            }
                        }
                    }
                    size.fetch_add(order.len() - 1, Relaxed);
                    part.sources.extend(std::iter::repeat_n(source as u32, order.len() - 1));
                    part.targets.extend(order[1..].iter().map(|(node, _)| *node));
                    part.distances.extend(order[1..].iter().map(|(_, distance)| *distance));
                }
                Ok(())
            },
        )?;
        Ok(part)
    })?;
    if size.into_inner() > most {
        return Ok(None);
    }
    let mut pairs = Pairs::default();
    for part in parts {
        pairs.sources.extend(part.sources);
        pairs.targets.extend(part.targets);
        pairs.distances.extend(part.distances);
    }
    Ok(Some(pairs))
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::AtomicBool;

    use super::*;
    use crate::led::tests::{drawn, led};

    fn paths(lists: &Lists<u32>) -> Vec<&[u32]> {
        (0..lists.ends.len()).map(|i| lists.get(i)).collect()
    }

    #[test]
    fn a_search_visits_in_the_order_of_the_positions() {
        let never = AtomicBool::new(false);
        let run = Run::on(1, &never);
        let held = led(6, &[(0, 2), (0, 1), (1, 3), (2, 4), (4, 5)]);
        let go = |targets: &[u32], most, depth| visited(&held, &run, 0, targets, most, depth).unwrap();
        assert_eq!(go(&[], None, false), [0, 1, 2, 3, 4, 5]);
        assert_eq!(go(&[], None, true), [0, 2, 4, 5, 1, 3]);
        assert_eq!(go(&[], Some(1), false), [0, 1, 2]);
        assert_eq!(go(&[], Some(0), true), [0]);
        assert_eq!(go(&[3, 4], None, false), [0, 1, 2, 3]);
    }

    #[test]
    fn a_shortest_path_to_each_target_reached() {
        let never = AtomicBool::new(false);
        let run = Run::on(1, &never);
        let held = led(6, &[(0, 1), (0, 2), (1, 3), (2, 3), (3, 4), (5, 0)]);
        let found = shortest(&held, &run, 0, &[4, 5, 0, 2, 4]).unwrap();
        assert_eq!(paths(&found), [&[0][..], &[0, 2], &[0, 1, 3, 4]]);
        assert_eq!(shortest(&held, &run, 4, &[0]).unwrap().ends, [0u64; 0]);
        let tree = spanning_tree(&held, &run, 1).unwrap();
        assert_eq!(tree, [NOT_REACHED, 1, NOT_REACHED, 1, 3, NOT_REACHED]);
    }

    #[test]
    fn distances_are_the_same_whatever_the_cores_and_no_more_than_asked() {
        let never = AtomicBool::new(false);
        let held = led(400, &drawn(400, 900, false));
        let on = |cores, most| distances(&held, &Run::on(cores, &never), most).unwrap();
        let all = on(1, usize::MAX).unwrap();
        let size = all.sources.len();
        assert_eq!(on(4, size).unwrap(), all);
        assert_eq!(on(4, size - 1), None);
    }

    #[test]
    fn a_stopped_search_answers_none() {
        let stop = AtomicBool::new(true);
        let run = Run::on(1, &stop);
        let held = led(2, &[(0, 1)]);
        assert_eq!(visited(&held, &run, 0, &[], None, true), Err(Stopped));
        assert_eq!(spanning_tree(&held, &run, 0), Err(Stopped));
        assert_eq!(distances(&held, &run, 9), Err(Stopped));
    }
}
