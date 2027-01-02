// PageRank, ArticleRank and eigenvector centrality as Neo4j scores them. A node adds up what the
// nodes that lead to it send, in their order, so a sum is rounded alike whatever the cores.

use crate::led::{degrees, Led};
use crate::run::{Run, Stopped};

/// Each node's score, and the run that reached them: one that does not converge within its most
/// iterations answers the scores it has.
#[derive(Debug, PartialEq)]
pub struct Ranked {
    pub scores: Vec<f64>,
    pub iterations: u64,
    pub converged: bool,
}

/// What a graph of no node is answered.
const OF_NONE: Ranked = Ranked {
    scores: Vec::new(),
    iterations: 0,
    converged: true,
};

/// What each node is sent: of each node of `from` (those that lead to it), what `sent` holds, once
/// for each relationship.
fn received(from: &Led, sent: &[f64], node: usize) -> f64 {
    from.counted(node)
        .map(|(other, times)| times as f64 * sent[other])
        .sum()
}

/// PageRank: `(1 - d) + d * sum(score / out-degree)` over the nodes that lead to a node. Every
/// node starts with `1 - d` and sends it. A node adds `d` times what it is sent to its score, and
/// sends that change on when it is above `tolerance`; one that leads nowhere sends to none. A
/// change is shared over the node's relationships or, for ArticleRank (`article`), over their
/// number and the average number, so that a node with few passes less of it to each.
pub fn page_rank(
    led: &Led,
    run: &Run,
    damping: f64,
    most: u64,
    tolerance: f64,
    article: bool,
) -> Result<Ranked, Stopped> {
    let count = led.count();
    if count == 0 {
        return Ok(OF_NONE);
    }
    let from = led.turned();
    let mut shared = degrees(led, true, false);
    if article {
        let average = shared.iter().sum::<f64>() / count as f64;
        shared.iter_mut().for_each(|shared| *shared += average);
    }
    let share: Vec<f64> = shared
        .iter()
        .map(|shared| if *shared == 0.0 { 0.0 } else { 1.0 / shared })
        .collect();
    let mut scores = vec![1.0 - damping; count];
    let mut change = scores.clone();
    let mut sent = vec![0.0; count];
    // The first iteration is the one every node's first score is sent in.
    for iteration in 1..most {
        let passed = |i: usize| {
            let on = iteration == 1 || change[i] > tolerance;
            if on {
                change[i] * share[i]
            } else {
                0.0
            }
        };
        run.fill(&mut sent, passed)?;
        run.fill(&mut change, |i| damping * received(&from, &sent, i))?;
        scores
            .iter_mut()
            .zip(&change)
            .for_each(|(score, change)| *score += change);
        if !change.iter().any(|change| *change > tolerance) {
            return Ok(Ranked {
                scores,
                iterations: iteration,
                converged: true,
            });
        }
    }
    Ok(Ranked {
        scores,
        iterations: most,
        converged: false,
    })
}

/// The power iteration, scores of length 1 after each step. As in Neo4j a step adds what a node is
/// sent to the score it has, and what is sent is the score before it was brought to length 1:
/// `held` is the score's share beside it, which falls as the scores grow.
pub fn eigenvector(led: &Led, run: &Run, most: u64, tolerance: f64) -> Result<Ranked, Stopped> {
    let count = led.count();
    if count == 0 {
        return Ok(OF_NONE);
    }
    let from = led.turned();
    let mut held = (count as f64).sqrt();
    let mut scores = vec![1.0 / held; count];
    let mut next = scores.clone();
    for iteration in 1..most {
        run.fill(&mut next, |i| held * scores[i] + received(&from, &scores, i))?;
        let length = run.sum(count, |i| next[i] * next[i])?.sqrt();
        next.iter_mut().for_each(|score| *score /= length);
        held /= length;
        std::mem::swap(&mut scores, &mut next);
        if scores
            .iter()
            .zip(&next)
            .all(|(score, last)| (score - last).abs() <= tolerance)
        {
            return Ok(Ranked {
                scores,
                iterations: iteration,
                converged: true,
            });
        }
    }
    Ok(Ranked {
        scores,
        iterations: most,
        converged: false,
    })
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::AtomicBool;

    use super::*;
    use crate::led::tests::{drawn, led};

    #[test]
    fn each_relationship_counts_and_a_node_that_leads_nowhere_sends_to_none() {
        let never = AtomicBool::new(false);
        let held = led(3, &[(0, 1), (0, 1), (0, 2)]);
        let found = page_rank(&held, &Run::on(2, &never), 0.85, 100, 1e-9, false).unwrap();
        let first = 1.0 - 0.85;
        let expected = [first, first + 0.85 * first * 2.0 / 3.0, first + 0.85 * first / 3.0];
        assert!(found.scores.iter().zip(expected).all(|(a, b)| (a - b).abs() < 1e-15));
        assert_eq!((found.iterations, found.converged), (2, true));
    }

    #[test]
    fn the_scores_are_the_same_to_the_last_bit_whatever_the_cores() {
        let never = AtomicBool::new(false);
        let held = led(20_000, &drawn(20_000, 100_000, false));
        for article in [false, true] {
            let on = |cores| page_rank(&held, &Run::on(cores, &never), 0.85, 20, 1e-7, article);
            assert_eq!(on(1), on(4));
        }
        let on = |cores| eigenvector(&held, &Run::on(cores, &never), 20, 1e-7).unwrap();
        assert_eq!(on(1), on(4));
    }

    #[test]
    fn a_stopped_run_answers_none() {
        let stop = AtomicBool::new(true);
        let held = led(2, &[(0, 1)]);
        let run = Run::on(1, &stop);
        assert_eq!(page_rank(&held, &run, 0.85, u64::MAX, 0.0, false), Err(Stopped));
        assert_eq!(eigenvector(&held, &run, u64::MAX, 0.0), Err(Stopped));
    }
}
