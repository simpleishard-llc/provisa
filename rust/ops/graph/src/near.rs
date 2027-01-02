// Closeness and harmonic centrality: what the distances to a node from each other node that reaches
// it add up to. A search goes out from `SOURCES` nodes at once, a bit for each (the multi-source
// search of Then and others, "The More the Merrier", VLDB 2014), so that a relationship is read
// once for all of those that come by it at the same distance.

use crate::led::Led;
use crate::run::{Run, Spare, Stopped};

const WORDS: usize = 4;
/// The nodes one search goes out from.
const SOURCES: usize = 64 * WORDS;

type Bits = [u64; WORDS];
const NONE: Bits = [0; WORDS];

/// 1 as `Reached::near` counts it. A count of whole numbers adds up the same in any order, and up
/// to 2^31 nodes' `1 / distance` fit beside 96 bits of fraction.
const ONE: u128 = 1 << 96;

/// Of each node, what reaches it.
pub struct Reached {
    /// How many other nodes do.
    pub others: Vec<u64>,
    /// The sum of their distances.
    far: Vec<u64>,
    /// The sum of `1 / distance`, in units of `1 / ONE`.
    near: Vec<u128>,
}

/// One thread's search, and what its searches found.
struct Search {
    found: Reached,
    /// By node, the sources that have reached it, those that did at the last distance, and those
    /// that do at the next.
    seen: Vec<Bits>,
    last: Vec<Bits>,
    next: Vec<Bits>,
    /// The nodes `last` holds a source for, and those `next` does.
    at: Vec<u32>,
    then: Vec<u32>,
}

impl Search {
    fn over(count: usize) -> Search {
        Search {
            found: Reached {
                others: vec![0; count],
                far: vec![0; count],
                near: vec![0; count],
            },
            seen: vec![NONE; count],
            last: vec![NONE; count],
            next: vec![NONE; count],
            at: Vec::new(),
            then: Vec::new(),
        }
    }

    fn from(&mut self, led: &Led, run: &Run, sources: std::ops::Range<usize>) -> Result<(), Stopped> {
        self.seen.fill(NONE);
        self.at.clear();
        for (bit, source) in sources.enumerate() {
            self.seen[source][bit / 64] |= 1 << (bit % 64);
            self.last[source] = self.seen[source];
            self.at.push(source as u32);
        }
        let mut distance = 0;
        while !self.at.is_empty() {
            run.go_on()?;
            distance += 1;
            for node in self.at.drain(..) {
                let come = std::mem::replace(&mut self.last[node as usize], NONE);
                for to in led.to(node as usize) {
                    let next = &mut self.next[*to as usize];
                    if *next == NONE {
                        self.then.push(*to);
                    }
                    for (next, come) in next.iter_mut().zip(come) {
                        *next |= come;
                    }
                }
            }
            for node in self.then.drain(..) {
                let at = node as usize;
                let come = std::mem::replace(&mut self.next[at], NONE);
                let mut new = NONE;
                let mut count = 0;
                for word in 0..WORDS {
                    new[word] = come[word] & !self.seen[at][word];
                    self.seen[at][word] |= new[word];
                    count += new[word].count_ones() as u64;
                }
                if count > 0 {
                    self.found.others[at] += count;
                    self.found.far[at] += count * distance;
                    self.found.near[at] += count as u128 * (ONE / distance as u128);
                    self.last[at] = new;
                    self.at.push(node);
                }
            }
        }
        Ok(())
    }
}

/// What reaches each node.
pub fn reached(led: &Led, run: &Run) -> Result<Reached, Stopped> {
    let count = led.count();
    let searches = Spare::default();
    run.each(count.div_ceil(SOURCES), |piece| {
        let sources = piece * SOURCES..count.min((piece + 1) * SOURCES);
        searches.with(|| Search::over(count), |search| search.from(led, run, sources))
    })?;
    let mut found = Search::over(0).found;
    for search in searches.all() {
        let part = search.found;
        if found.others.is_empty() {
            found = part;
            continue;
        }
        found
            .others
            .iter_mut()
            .zip(part.others)
            .for_each(|(sum, more)| *sum += more);
        found.far.iter_mut().zip(part.far).for_each(|(sum, more)| *sum += more);
        found
            .near
            .iter_mut()
            .zip(part.near)
            .for_each(|(sum, more)| *sum += more);
    }
    Ok(found)
}

impl Reached {
    /// The nodes that reach a node over the sum of their distances to it; `by_share`, times the
    /// share of the graph's other nodes that they are (Wasserman and Faust).
    pub fn closeness(&self, by_share: bool) -> Vec<f64> {
        let rest = self.others.len().saturating_sub(1) as f64;
        let score = |(others, far): (&u64, &u64)| {
            if *far == 0 {
                return 0.0;
            }
            let score = *others as f64 / *far as f64;
            if by_share {
                score * *others as f64 / rest
            } else {
                score
            }
        };
        self.others.iter().zip(&self.far).map(score).collect()
    }

    /// The sum of `1 / distance` from each node that reaches a node, over the number of the
    /// graph's other nodes.
    pub fn harmonic(&self) -> Vec<f64> {
        let rest = self.near.len().saturating_sub(1).max(1) as f64;
        self.near.iter().map(|near| *near as f64 / ONE as f64 / rest).collect()
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::AtomicBool;

    use super::*;
    use crate::led::tests::{drawn, led};
    use crate::walk;

    #[test]
    fn distances_add_up_to_those_of_a_search_from_each_node() {
        let never = AtomicBool::new(false);
        let count = 700; // three searches' sources
        for size in [0, 500, 900, 4000] {
            let held = led(count, &drawn(count, size, false));
            let (mut far, mut near) = (vec![0u64; count], vec![0f64; count]);
            let run = Run::on(1, &never);
            let pairs = walk::distances(&held, &run, usize::MAX).unwrap().unwrap();
            for (to, distance) in pairs.targets.iter().zip(&pairs.distances) {
                far[*to as usize] += *distance as u64;
                near[*to as usize] += 1.0 / *distance as f64;
            }
            for cores in [1, 4] {
                let found = reached(&held, &Run::on(cores, &never)).unwrap();
                assert_eq!(found.far, far);
                for (score, near) in found.harmonic().iter().zip(&near) {
                    assert!((score - near / 699.0).abs() < 1e-14);
                }
            }
        }
    }

    #[test]
    fn a_stop_ends_a_search_between_two_distances() {
        let stop = AtomicBool::new(true);
        let held = led(2, &[(0, 1)]);
        let ended = Search::over(2).from(&held, &Run::on(1, &stop), 0..2);
        assert_eq!(ended, Err(Stopped));
    }
}
