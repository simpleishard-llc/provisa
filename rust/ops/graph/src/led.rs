// The relationships an algorithm walks: of each node, by its position in the view, the nodes it
// leads to, each once with the number of relationships that lead there, in the order of their
// positions. An answer that depends on the order nodes are met in is so the same on every worker.

use crate::run::{Run, Stopped};

#[derive(Debug, PartialEq)]
pub struct Led {
    /// Those of node `i` are `to[starts[i]..starts[i + 1]]`.
    starts: Vec<u32>,
    to: Vec<u32>,
    times: Vec<u32>,
}

impl Led {
    /// Of `count` nodes, each leading where `targets` puts for it, as often as it is put.
    pub fn of(count: usize, run: &Run, targets: impl Fn(usize, &mut Vec<u32>) + Sync) -> Result<Led, Stopped> {
        let parts = run.over(count, |nodes| {
            let mut part = Led {
                starts: Vec::with_capacity(nodes.len()),
                to: vec![],
                times: vec![],
            };
            let mut some = Vec::new();
            for node in nodes {
                some.clear();
                targets(node, &mut some);
                some.sort_unstable();
                for same in some.chunk_by(|a, b| a == b) {
                    part.to.push(same[0]);
                    part.times.push(same.len() as u32);
                }
                part.starts.push(part.to.len() as u32); // where it ends, in this part
            }
            part
        })?;
        let size = parts.iter().map(|part| part.to.len()).sum();
        let mut led = Led {
            starts: Vec::with_capacity(count + 1),
            to: Vec::with_capacity(size),
            times: Vec::with_capacity(size),
        };
        led.starts.push(0);
        for part in parts {
            let before = led.to.len() as u32;
            led.starts.extend(part.starts.iter().map(|end| before + end));
            led.to.extend(part.to);
            led.times.extend(part.times);
        }
        Ok(led)
    }

    /// The same relationships turned round: of each node, the nodes that lead to it.
    pub fn turned(&self) -> Led {
        let mut starts = vec![0u32; self.starts.len()];
        for to in &self.to {
            starts[*to as usize + 1] += 1;
        }
        for i in 1..starts.len() {
            starts[i] += starts[i - 1];
        }
        let mut next = starts.clone();
        let mut led = Led {
            starts,
            to: vec![0; self.to.len()],
            times: vec![0; self.to.len()],
        };
        for from in 0..self.count() {
            for (to, times) in self.counted(from) {
                let at = &mut next[to];
                led.to[*at as usize] = from as u32;
                led.times[*at as usize] = times;
                *at += 1;
            }
        }
        led
    }

    /// How many nodes there are.
    pub fn count(&self) -> usize {
        self.starts.len() - 1
    }

    fn places(&self, node: usize) -> std::ops::Range<usize> {
        self.starts[node] as usize..self.starts[node + 1] as usize
    }

    pub fn to(&self, node: usize) -> &[u32] {
        &self.to[self.places(node)]
    }

    /// Each node `node` leads to, and how many relationships lead there.
    pub fn counted(&self, node: usize) -> impl Iterator<Item = (usize, u32)> + '_ {
        let places = self.places(node);
        let to = self.to[places.clone()].iter().map(|to| *to as usize);
        to.zip(self.times[places].iter().copied())
    }

    /// How many relationships leave `node`.
    pub fn leaving(&self, node: usize) -> u64 {
        self.times[self.places(node)].iter().map(|times| *times as u64).sum()
    }
}

/// Each node's relationships: those that leave it, those that lead to it, or both.
pub fn degrees(led: &Led, leaving: bool, leading: bool) -> Vec<f64> {
    let mut found = vec![0u64; led.count()];
    for node in 0..led.count() {
        if leaving {
            found[node] += led.leaving(node);
        }
        if leading {
            for (to, times) in led.counted(node) {
                found[to] += times as u64;
            }
        }
    }
    found.into_iter().map(|degree| degree as f64).collect()
}

#[cfg(test)]
pub mod tests {
    use std::sync::atomic::AtomicBool;

    use super::*;

    /// The relationships `pairs` between `count` nodes.
    pub fn led(count: usize, pairs: &[(u32, u32)]) -> Led {
        let mut targets = vec![Vec::new(); count];
        for (from, to) in pairs {
            targets[*from as usize].push(*to);
        }
        let never = AtomicBool::new(false);
        Led::of(count, &Run::on(4, &never), |node, some| some.extend(&targets[node])).unwrap()
    }

    /// Relationships drawn between `count` nodes, some nodes far busier than others, some
    /// relationships parallel or from a node to itself.
    pub fn drawn(count: usize, size: usize, both_ways: bool) -> Vec<(u32, u32)> {
        let mut state = 7u64;
        let mut draw = |below: usize| {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            (state % below as u64) as usize
        };
        let mut pairs = Vec::new();
        for _ in 0..size {
            let busy = draw(count) + 1;
            let (from, to) = (draw(busy) as u32, draw(count) as u32);
            pairs.push((from, to));
            if both_ways {
                pairs.push((to, from));
            }
        }
        pairs
    }

    #[test]
    fn each_node_led_to_is_there_once_with_its_number() {
        let held = led(4, &[(0, 2), (0, 1), (0, 2), (2, 2), (3, 0)]);
        assert_eq!(held.counted(0).collect::<Vec<_>>(), [(1, 1), (2, 2)]);
        assert_eq!((held.to(1), held.to(2), held.to(3)), (&[][..], &[2][..], &[0][..]));
        assert_eq!(degrees(&held, true, false), [3.0, 0.0, 1.0, 1.0]);
        assert_eq!(degrees(&held, false, true), [1.0, 1.0, 3.0, 0.0]);
        assert_eq!(degrees(&held, true, true), [4.0, 1.0, 4.0, 1.0]);
        let turned = held.turned();
        assert_eq!(turned.counted(2).collect::<Vec<_>>(), [(0, 2), (2, 1)]);
        assert_eq!(turned.turned(), held);
    }

    #[test]
    fn it_is_the_same_whatever_the_cores() {
        let pairs = drawn(10_000, 50_000, false);
        let never = AtomicBool::new(false);
        let on = |cores| {
            let held = led(10_000, &pairs);
            Led::of(10_000, &Run::on(cores, &never), |n, some| some.extend(held.to(n))).unwrap()
        };
        assert_eq!(on(1), on(4));
    }
}
