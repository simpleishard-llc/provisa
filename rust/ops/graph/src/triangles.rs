// The triangles each node is in, and the share of its neighbours that are neighbours. A projection
// is UNDIRECTED for these (the procedures refuse any other): each relationship is held both ways,
// so the nodes a node leads to are its neighbours.

use std::sync::atomic::{AtomicU64, Ordering::Relaxed};

use crate::led::Led;
use crate::run::{Run, Spare, Stopped};

/// The nodes a piece of the count is from: a busy node's part is long.
const AT_ONCE: usize = 64;

/// Which triangles are counted.
pub struct Counted {
    /// A node of more relationships is left out, with its triangles, and answers -1.
    pub most: u64,
    /// Of each node, the labels asked for that it carries, a bit each. A triangle counts where
    /// each is carried by a node of its own.
    pub carries: Vec<u8>,
    /// How many labels are asked for: up to 3.
    pub labels: usize,
}

/// Whether each of `labels` is carried by a node of its own among three that carry `held`.
fn shown(held: [u8; 3], labels: usize) -> bool {
    const ORDERS: [[usize; 3]; 6] = [[0, 1, 2], [0, 2, 1], [1, 0, 2], [1, 2, 0], [2, 0, 1], [2, 1, 0]];
    ORDERS
        .iter()
        .any(|order| (0..labels).all(|label| held[order[label]] & (1 << label) != 0))
}

pub fn count(led: &Led, run: &Run, counted: &Counted) -> Result<Vec<i64>, Stopped> {
    let size = led.count();
    let mut left_out = vec![false; size];
    run.fill(&mut left_out, |node| led.leaving(node) > counted.most)?;
    // Each triangle is met once, from its node of the fewest neighbours: a busy node, which most
    // triangles are at, is led to and leads on to few.
    let before = |a: usize, b: usize| (led.to(a).len(), a) < (led.to(b).len(), b);
    let after = Led::of(size, run, |node, some| {
        if !left_out[node] {
            let to = led.to(node).iter();
            some.extend(to.filter(|to| !left_out[**to as usize] && before(node, **to as usize)));
        }
    })?;
    let counts: Vec<AtomicU64> = (0..size).map(|_| AtomicU64::new(0)).collect();
    // By node, the last one (and 1) that it is a neighbour after.
    let marks = Spare::default();
    run.each(size.div_ceil(AT_ONCE), |piece| {
        let nodes = piece * AT_ONCE..size.min((piece + 1) * AT_ONCE);
        marks.with(
            || vec![0u32; size],
            |marks| {
                for first in nodes {
                    run.go_on()?;
                    let mark = first as u32 + 1;
                    after.to(first).iter().for_each(|to| marks[*to as usize] = mark);
                    for second in after.to(first) {
                        let second = *second as usize;
                        for third in after.to(second) {
                            let third = *third as usize;
                            let three = [first, second, third];
                            if marks[third] == mark && shown(three.map(|node| counted.carries[node]), counted.labels) {
                                three.iter().for_each(|node| {
                                    counts[*node].fetch_add(1, Relaxed);
                                });
                            }
                        }
                    }
                }
                Ok(())
            },
        )
    })?;
    let count = |(count, out): (AtomicU64, bool)| if out { -1 } else { count.into_inner() as i64 };
    Ok(counts.into_iter().zip(left_out).map(count).collect())
}

/// The share of the pairs of a node's neighbours that are neighbours, of the `triangles` it is in:
/// each neighbour is one, however many relationships lead to it.
pub fn clustering(led: &Led, triangles: &[i64]) -> Vec<f64> {
    let share = |(node, count): (usize, &i64)| {
        let to = led.to(node);
        let neighbours = to.len() - to.binary_search(&(node as u32)).is_ok() as usize;
        if neighbours < 2 {
            return 0.0;
        }
        2.0 * *count as f64 / (neighbours as f64 * (neighbours - 1) as f64)
    };
    triangles.iter().enumerate().map(share).collect()
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::AtomicBool;

    use super::*;
    use crate::led::tests::{drawn, led};

    fn every(led: &Led) -> Counted {
        Counted {
            most: u64::MAX,
            carries: vec![0; led.count()],
            labels: 0,
        }
    }

    #[test]
    fn triangles_are_those_of_their_definition() {
        let never = AtomicBool::new(false);
        let size = 60;
        let held = led(size, &drawn(size, 400, true));
        let joined = |a: usize, b: usize| held.to(a).contains(&(b as u32));
        let most = 20;
        let kept = |node: usize| held.leaving(node) <= most;
        let carries: Vec<u8> = (0..size).map(|node| (node % 4) as u8).collect();
        let (mut all, mut some) = (vec![0i64; size], vec![0i64; size]);
        for a in 0..size {
            for b in 0..a {
                for c in 0..b {
                    if joined(a, b) && joined(b, c) && joined(a, c) {
                        [a, b, c].iter().for_each(|n| all[*n] += 1);
                        let held = [carries[a], carries[b], carries[c]];
                        // Two labels, each carried by a node of its own.
                        let two = (0..3).any(|i| held[i] & 1 != 0 && (0..3).any(|j| j != i && held[j] & 2 != 0));
                        if two && kept(a) && kept(b) && kept(c) {
                            [a, b, c].iter().for_each(|n| some[*n] += 1);
                        }
                    }
                }
            }
        }
        (0..size).filter(|n| !kept(*n)).for_each(|n| some[n] = -1);
        assert!(some.contains(&-1) && some.iter().any(|n| *n > 0));
        for cores in [1, 4] {
            let run = Run::on(cores, &never);
            assert_eq!(count(&held, &run, &every(&held)).unwrap(), all);
            let asked = Counted {
                most,
                carries: carries.clone(),
                labels: 2,
            };
            assert_eq!(count(&held, &run, &asked).unwrap(), some);
        }
    }

    #[test]
    fn a_count_over_few_busy_nodes_stops() {
        // Every two of 1,000 nodes are neighbours: 166 million triangles, seconds of this build.
        let count_of = 1000;
        let stop = AtomicBool::new(false);
        let never = AtomicBool::new(false);
        let others = |node: usize, some: &mut Vec<u32>| some.extend((0..count_of).filter(|to| *to != node as u32));
        let held = Led::of(count_of as usize, &Run::on(4, &never), others).unwrap();
        std::thread::scope(|scope| {
            let counting = scope.spawn(|| count(&held, &Run::on(2, &stop), &every(&held)));
            std::thread::sleep(std::time::Duration::from_millis(1000));
            let told = std::time::Instant::now();
            stop.store(true, Relaxed);
            assert_eq!(counting.join().unwrap(), Err(Stopped));
            assert!(told.elapsed() < std::time::Duration::from_secs(1));
        });
    }

    #[test]
    fn a_neighbour_is_one_and_a_node_is_not_its_own() {
        let both = |pairs: &[(u32, u32)]| -> Vec<(u32, u32)> {
            pairs.iter().flat_map(|(a, b)| [(*a, *b), (*b, *a)]).collect()
        };
        let held = led(4, &both(&[(0, 1), (0, 1), (1, 2), (2, 0), (0, 0), (0, 3)]));
        let never = AtomicBool::new(false);
        let triangles = count(&held, &Run::on(1, &never), &every(&held)).unwrap();
        assert_eq!(triangles, [1, 1, 1, 0]);
        assert_eq!(clustering(&held, &triangles), [1.0 / 3.0, 1.0, 1.0, 0.0]);
    }
}
