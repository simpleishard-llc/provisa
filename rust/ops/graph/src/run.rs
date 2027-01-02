// How a call's algorithm runs: on at most `CORES` cores, in pieces, and only until it is told to
// stop. The pieces are the same whatever the cores, and what is added up over them is added in
// their order, so an answer does not depend on how many there were.

use std::ops::Range;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;

/// The most cores one call takes, which is Neo4j's own default `concurrency`; on a machine of fewer
/// than twice as many, half of them. The rest serve the other calls.
pub const CORES: usize = 4;

/// The nodes one piece of work is over.
const PIECE: usize = 4096;

/// The call was cancelled, or its time is over.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Stopped;

pub struct Run<'a> {
    cores: usize,
    stop: &'a AtomicBool,
}

impl<'a> Run<'a> {
    /// A call's run, which ends soon after `stop` is set.
    pub fn of(stop: &'a AtomicBool) -> Run<'a> {
        // A machine that does not say how many it has is taken to have one.
        let machine = std::thread::available_parallelism().map_or(1, |n| n.get());
        Run::on((machine / 2).clamp(1, CORES), stop)
    }

    pub fn on(cores: usize, stop: &'a AtomicBool) -> Run<'a> {
        Run { cores, stop }
    }

    /// Asked wherever work goes on for long.
    pub fn go_on(&self) -> Result<(), Stopped> {
        if self.stop.load(Ordering::Relaxed) {
            Err(Stopped)
        } else {
            Ok(())
        }
    }

    /// `go_on`, asked at some of the steps of a loop too short to ask at each.
    pub fn go_on_at(&self, step: usize) -> Result<(), Stopped> {
        if step.is_multiple_of(PIECE) {
            self.go_on()
        } else {
            Ok(())
        }
    }

    /// What `work` answers for each of `pieces`, in their order.
    pub fn each<T: Send>(
        &self,
        pieces: usize,
        work: impl Fn(usize) -> Result<T, Stopped> + Sync,
    ) -> Result<Vec<T>, Stopped> {
        let run = |piece| self.go_on().and_then(|()| work(piece));
        ops_runtime::across(self.cores, pieces, run).into_iter().collect()
    }

    /// What `work` answers for some of `count` nodes at a time, in their order.
    pub fn over<T: Send>(&self, count: usize, work: impl Fn(Range<usize>) -> T + Sync) -> Result<Vec<T>, Stopped> {
        self.each(count.div_ceil(PIECE), |piece| {
            Ok(work(piece * PIECE..count.min((piece + 1) * PIECE)))
        })
    }

    /// Each of `out` made what `of` says for its place.
    pub fn fill<T: Send>(&self, out: &mut [T], of: impl Fn(usize) -> T + Sync) -> Result<(), Stopped> {
        let pieces: Vec<Mutex<&mut [T]>> = out.chunks_mut(PIECE).map(Mutex::new).collect();
        self.each(pieces.len(), |piece| {
            // Each is one thread's alone: nobody waits for it.
            let mut held = pieces[piece].lock().unwrap_or_else(|e| e.into_inner());
            for (i, value) in held.iter_mut().enumerate() {
                *value = of(piece * PIECE + i);
            }
            Ok(())
        })?;
        Ok(())
    }

    /// The sum of what `of` says for each of `count` places, added in their order.
    pub fn sum(&self, count: usize, of: impl Fn(usize) -> f64 + Sync) -> Result<f64, Stopped> {
        Ok(self.over(count, |some| some.map(&of).sum::<f64>())?.into_iter().sum())
    }
}

/// Memory a piece of work needs, kept for the next one: no more of it than threads at work.
pub struct Spare<T>(Mutex<Vec<T>>);

impl<T> Default for Spare<T> {
    fn default() -> Spare<T> {
        Spare(Mutex::default())
    }
}

impl<T> Spare<T> {
    fn held(&self) -> std::sync::MutexGuard<'_, Vec<T>> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// `work` with one that is free, or one `make` makes.
    pub fn with<R>(&self, make: impl FnOnce() -> T, work: impl FnOnce(&mut T) -> R) -> R {
        let free = self.held().pop();
        let mut one = free.unwrap_or_else(make);
        let answer = work(&mut one);
        self.held().push(one);
        answer
    }

    pub fn all(self) -> Vec<T> {
        self.0.into_inner().unwrap_or_else(|e| e.into_inner())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_run_told_to_stop_does_no_further_piece() {
        let stop = AtomicBool::new(false);
        let run = Run::on(3, &stop);
        let done = Mutex::new(0);
        let ended = run.each(1000, |piece| {
            *done.lock().unwrap() += 1;
            if piece == 10 {
                stop.store(true, Ordering::Relaxed);
            }
            Ok(())
        });
        assert_eq!(ended, Err(Stopped));
        // Each thread may have begun one piece more.
        assert!(*done.lock().unwrap() < 100);
        assert_eq!(run.go_on(), Err(Stopped));
    }

    #[test]
    fn a_call_takes_no_more_than_half_of_the_machine() {
        let stop = AtomicBool::new(false);
        let machine = std::thread::available_parallelism().unwrap().get();
        let cores = Run::of(&stop).cores;
        assert!(cores <= CORES && (cores == 1 || cores * 2 <= machine));
    }

    #[test]
    fn places_are_filled_and_summed_in_their_order() {
        let stop = AtomicBool::new(false);
        let count = 3 * PIECE + 5;
        let sum = |cores| Run::on(cores, &stop).sum(count, |i| 1.0 / (i + 1) as f64).unwrap();
        assert_eq!(sum(1).to_bits(), sum(4).to_bits());
        let mut out = vec![0; count];
        Run::on(4, &stop).fill(&mut out, |i| i * 3).unwrap();
        assert!(out.iter().enumerate().all(|(i, v)| *v == i * 3));
    }
}
