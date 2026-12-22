// REQ-2404, REQ-369: a role's requests a second, counted in this worker's memory by every path that
// serves a request (Python's middleware and the adapter alike: one count) and saved in the
// background to the store the workers share, whose total comes back to each.
//
// The limit may be approximate (REQ-2404, amended 2026-12-14): what another worker admitted is
// known as of the last save, so a role may pass its limit across workers by what they admit within
// one interval. Within one worker it is exact, whichever path serves the request.

use std::collections::{HashMap, VecDeque};
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::{SystemTime, UNIX_EPOCH};

/// One bucket: an org's role (or a platform role), with the window it is counted over.
struct Bucket {
    window: f64,
    /// When each request this worker admitted within the window was, oldest first.
    own: VecDeque<f64>,
    /// Those of them the shared store has not been given yet.
    unsaved: Vec<f64>,
    /// What the other workers had admitted within the window, as of the last save.
    others: usize,
    /// The oldest request any worker had admitted within the window, as of the last save.
    oldest: Option<f64>,
    /// When the last save brought them back. Older than the window, they say nothing: what the
    /// others admitted then is out of it, and this worker limits on its own count until a save
    /// answers again (REQ-2404: the shared store out of reach).
    settled: f64,
    /// When it was last asked of.
    used: f64,
}

/// What a save gives the shared store of one bucket.
pub struct Unsaved {
    pub key: String,
    pub window: f64,
    pub stamps: Vec<f64>,
}

/// Every bucket a worker counts in.
#[derive(Default)]
pub struct Rates {
    buckets: Mutex<HashMap<Box<str>, Bucket>>,
}

/// Seconds since 1970, as the shared store holds them.
pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |since| since.as_secs_f64())
}

impl Rates {
    fn held(&self) -> MutexGuard<'_, HashMap<Box<str>, Bucket>> {
        self.buckets.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Admits one request of `key` at `at` when fewer than `limit` were admitted within `window`
    /// seconds before it: its time, to give back with `refund`. Refused: the seconds until one of
    /// them is out of the window.
    pub fn allow(&self, key: &str, limit: u32, window: f64, at: f64) -> Result<f64, f64> {
        let mut buckets = self.held();
        if !buckets.contains_key(key) {
            let bucket = Bucket {
                window,
                own: VecDeque::new(),
                unsaved: Vec::new(),
                others: 0,
                oldest: None,
                settled: at,
                used: at,
            };
            buckets.insert(key.into(), bucket);
        }
        let bucket = buckets.get_mut(key).expect("inserted above");
        bucket.window = window;
        bucket.used = at;
        while bucket.own.front().is_some_and(|&stamp| stamp <= at - window) {
            bucket.own.pop_front();
        }
        if at - bucket.settled >= window {
            (bucket.others, bucket.oldest) = (0, None);
        }
        if bucket.own.len() + bucket.others >= limit as usize {
            let first = match (bucket.own.front(), bucket.oldest) {
                (Some(&own), Some(oldest)) => own.min(oldest),
                (Some(&own), None) => own,
                (None, Some(oldest)) => oldest,
                (None, None) => at,
            };
            return Err((first + window - at).max(0.0));
        }
        bucket.own.push_back(at);
        // Unsaved past its window, a request is nothing to the store: with no save, the bucket
        // holds no more than its window's.
        let past = bucket.unsaved.partition_point(|&stamp| stamp <= at - window);
        bucket.unsaved.drain(..past);
        bucket.unsaved.push(at);
        Ok(at)
    }

    /// A request admitted at `at` was not served on this path after all: the path that serves it
    /// counts it.
    pub fn refund(&self, key: &str, at: f64) {
        let mut buckets = self.held();
        let Some(bucket) = buckets.get_mut(key) else { return };
        if let Some(place) = bucket.own.iter().rposition(|&stamp| stamp == at) {
            bucket.own.remove(place);
        }
        // One already saved stays in the store until it is out of the window.
        if let Some(place) = bucket.unsaved.iter().rposition(|&stamp| stamp == at) {
            bucket.unsaved.remove(place);
        }
    }

    /// What the shared store has not been given, of each bucket asked of within its window before
    /// `at`: every such bucket, so that each learns what the other workers admitted. The rest are
    /// forgotten.
    pub fn take(&self, at: f64) -> Vec<Unsaved> {
        let mut buckets = self.held();
        buckets.retain(|_, bucket| at - bucket.used < bucket.window || !bucket.unsaved.is_empty());
        buckets
            .iter_mut()
            .map(|(key, bucket)| Unsaved {
                key: key.to_string(),
                window: bucket.window,
                stamps: std::mem::take(&mut bucket.unsaved),
            })
            .collect()
    }

    /// The shared store holds `total` requests of `key` within its window, the oldest at `oldest`,
    /// once it was given this worker's: what is not this worker's is the others'.
    pub fn settle(&self, key: &str, total: usize, oldest: Option<f64>, at: f64) {
        let mut buckets = self.held();
        let Some(bucket) = buckets.get_mut(key) else { return };
        while bucket.own.front().is_some_and(|&stamp| stamp <= at - bucket.window) {
            bucket.own.pop_front();
        }
        // Admitted since the take, these are not in the store's total yet.
        let saved = bucket.own.len().saturating_sub(bucket.unsaved.len());
        bucket.others = total.saturating_sub(saved);
        bucket.oldest = oldest;
        bucket.settled = at;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_worker_admits_its_limit_within_the_window_and_says_when_there_is_room() {
        let rates = Rates::default();
        assert_eq!(rates.allow("r", 2, 1.0, 10.0), Ok(10.0));
        assert_eq!(rates.allow("r", 2, 1.0, 10.25), Ok(10.25));
        assert_eq!(rates.allow("r", 2, 1.0, 10.5), Err(0.5));
        // Another bucket has its own.
        assert!(rates.allow("s", 2, 1.0, 10.5).is_ok());
        // The first is out of the window: room for one.
        assert_eq!(rates.allow("r", 2, 1.0, 11.0), Ok(11.0));
        assert!(rates.allow("r", 2, 1.0, 11.1).is_err());
    }

    #[test]
    fn a_request_refunded_is_not_counted() {
        let rates = Rates::default();
        let at = rates.allow("r", 1, 1.0, 10.0).unwrap();
        rates.refund("r", at);
        assert!(rates.allow("r", 1, 1.0, 10.1).is_ok());
        let taken = rates.take(10.2);
        assert_eq!(taken[0].stamps, [10.1]);
    }

    #[test]
    fn what_the_other_workers_admitted_counts_once_it_is_saved() {
        let rates = Rates::default();
        rates.allow("r", 3, 1.0, 10.0).unwrap();
        let taken = rates.take(10.1);
        assert_eq!((taken.len(), &*taken[0].key, &*taken[0].stamps), (1, "r", &[10.0][..]));
        // One more here before the store answers; the store holds this worker's first and two others'.
        rates.allow("r", 3, 1.0, 10.15).unwrap();
        rates.settle("r", 3, Some(9.5), 10.2);
        let wait = rates.allow("r", 3, 1.0, 10.3).unwrap_err();
        assert!((wait - 0.2).abs() < 1e-9, "{wait}");
        // Nothing new to give, but the bucket is still asked of.
        let taken = rates.take(10.4);
        assert_eq!(&*taken[0].stamps, &[10.15][..]);
        rates.settle("r", 2, Some(10.0), 10.6);
        assert!(rates.allow("r", 3, 1.0, 10.7).is_ok());
    }

    #[test]
    fn what_the_others_admitted_says_nothing_once_no_save_has_answered_for_a_window() {
        let rates = Rates::default();
        rates.allow("r", 3, 1.0, 10.0).unwrap();
        rates.take(10.1);
        rates.settle("r", 5, Some(9.9), 10.2);
        assert!(rates.allow("r", 3, 1.0, 10.5).is_err());
        // No save has answered since: the worker limits on its own count.
        assert!(rates.allow("r", 3, 1.0, 11.25).is_ok());
    }

    #[test]
    fn a_bucket_not_asked_of_within_its_window_is_forgotten() {
        let rates = Rates::default();
        rates.allow("r", 1, 1.0, 10.0).unwrap();
        assert_eq!(rates.take(10.5).len(), 1);
        assert_eq!(rates.take(11.5).len(), 0);
        assert!(rates.allow("r", 1, 1.0, 11.6).is_ok());
    }
}
