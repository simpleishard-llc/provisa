// REQ-2404, REQ-369: a role's requests a second, counted in this worker's memory by every path that
// serves a request (Python's middleware and the adapter alike: one count) and saved in the
// background to the store the workers share, whose total comes back to each.
//
// The limit may be approximate (REQ-2404, amended 2026-12-14): what another worker admitted is
// known as of the last save, so a role may pass its limit across workers by what they admit within
// one interval. Within one worker it is exact, whichever path serves the request.

use std::collections::{HashMap, VecDeque};
use std::sync::{Mutex, MutexGuard, OnceLock, PoisonError};
use std::time::{Instant, SystemTime, SystemTimeError, UNIX_EPOCH};

/// One request this worker admitted: when, and its number, which names it in the shared store
/// whatever save carries it (a save that failed sends it again under the same name).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Stamp {
    pub at: f64,
    pub id: u64,
}

/// One bucket: an org's role (or a platform role), with the window it is counted over.
struct Bucket {
    window: f64,
    /// The requests this worker admitted within the window, oldest first.
    own: VecDeque<Stamp>,
    /// Those of them the shared store has not confirmed it holds. A save that failed leaves them
    /// here, to be sent again.
    unsaved: Vec<Stamp>,
    /// Requests the store may hold that were not served here after all (`refund`): taken out of
    /// the store at the next save. Until the store confirms it, each is in its total.
    withdrawn: Vec<Stamp>,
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

impl Bucket {
    /// Forgets what is out of the window ending at `at`: the store has let it go too.
    fn prune(&mut self, at: f64) {
        let gone = at - self.window;
        while self.own.front().is_some_and(|stamp| stamp.at <= gone) {
            self.own.pop_front();
        }
        self.unsaved.retain(|stamp| stamp.at > gone);
        self.withdrawn.retain(|stamp| stamp.at > gone);
    }
}

/// What a save gives the shared store of one bucket, and takes out of it. Nothing of it is
/// forgotten until `settle` says the store has it.
pub struct Unsaved {
    pub key: String,
    pub window: f64,
    pub stamps: Vec<Stamp>,
    pub withdrawn: Vec<Stamp>,
}

/// Every bucket a worker counts in.
#[derive(Default)]
pub struct Rates {
    held: Mutex<Held>,
}

#[derive(Default)]
struct Held {
    buckets: HashMap<Box<str>, Bucket>,
    /// The next request's number.
    next: u64,
}

/// The system clock reads before 1970: there is no time to count a request at.
#[derive(Debug)]
pub struct ClockBefore1970(pub SystemTimeError);

impl std::fmt::Display for ClockBefore1970 {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "the system clock reads before 1970 ({}): requests a second cannot be counted", self.0)
    }
}

/// Seconds since 1970, as the shared store holds them: the system clock read once, carried on by
/// the monotonic clock, so a step of the system clock (NTP) moves no window: a stamp is never
/// later than the one after it.
pub fn now() -> Result<f64, ClockBefore1970> {
    static START: OnceLock<Result<(f64, Instant), SystemTimeError>> = OnceLock::new();
    let start = START.get_or_init(|| {
        let since = SystemTime::now().duration_since(UNIX_EPOCH)?;
        Ok((since.as_secs_f64(), Instant::now()))
    });
    match start {
        Ok((wall, then)) => Ok(wall + then.elapsed().as_secs_f64()),
        Err(error) => Err(ClockBefore1970(error.clone())),
    }
}

impl Rates {
    fn held(&self) -> MutexGuard<'_, Held> {
        self.held.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Admits one request of `key` at `at` when fewer than `limit` were admitted within `window`
    /// seconds before it: the request, to give back with `refund`. Refused: the seconds until one
    /// of them is out of the window.
    pub fn allow(&self, key: &str, limit: u32, window: f64, at: f64) -> Result<Stamp, f64> {
        let mut held = self.held();
        let id = held.next;
        if !held.buckets.contains_key(key) {
            let bucket = Bucket {
                window,
                own: VecDeque::new(),
                unsaved: Vec::new(),
                withdrawn: Vec::new(),
                others: 0,
                oldest: None,
                settled: at,
                used: at,
            };
            held.buckets.insert(key.into(), bucket);
        }
        let bucket = held.buckets.get_mut(key).expect("inserted above");
        bucket.window = window;
        bucket.used = at;
        bucket.prune(at);
        if at - bucket.settled >= window {
            (bucket.others, bucket.oldest) = (0, None);
        }
        if bucket.own.len() + bucket.others >= limit as usize {
            let first = match (bucket.own.front(), bucket.oldest) {
                (Some(own), Some(oldest)) => own.at.min(oldest),
                (Some(own), None) => own.at,
                (None, Some(oldest)) => oldest,
                (None, None) => at,
            };
            return Err((first + window - at).max(0.0));
        }
        let stamp = Stamp { at, id };
        bucket.own.push_back(stamp);
        bucket.unsaved.push(stamp);
        held.next += 1;
        Ok(stamp)
    }

    /// A request admitted as `stamp` was not served on this path after all: the path that serves
    /// it counts it. A save may have given it to the store already, or be giving it now: the next
    /// save takes it out again.
    pub fn refund(&self, key: &str, stamp: Stamp) {
        let mut held = self.held();
        let Some(bucket) = held.buckets.get_mut(key) else { return };
        bucket.own.retain(|own| own.id != stamp.id);
        bucket.unsaved.retain(|unsaved| unsaved.id != stamp.id);
        bucket.withdrawn.push(stamp);
    }

    /// What the shared store has not confirmed, of each bucket asked of within its window before
    /// `at`: every such bucket, so that each learns what the other workers admitted. The rest are
    /// forgotten. Nothing is given up here: `settle` does, once the store has it.
    pub fn take(&self, at: f64) -> Vec<Unsaved> {
        let mut held = self.held();
        for bucket in held.buckets.values_mut() {
            bucket.prune(at);
        }
        held.buckets.retain(|_, bucket| {
            at - bucket.used < bucket.window || !bucket.unsaved.is_empty() || !bucket.withdrawn.is_empty()
        });
        held.buckets
            .iter()
            .map(|(key, bucket)| Unsaved {
                key: key.to_string(),
                window: bucket.window,
                stamps: bucket.unsaved.clone(),
                withdrawn: bucket.withdrawn.clone(),
            })
            .collect()
    }

    /// The shared store was given the requests `saved`, had those `removed` taken out, and then
    /// held `total` requests of `key` within its window, the oldest at `oldest`. What is not this
    /// worker's is the others'.
    pub fn settle(&self, key: &str, saved: &[u64], removed: &[u64], total: usize, oldest: Option<f64>, at: f64) {
        let mut held = self.held();
        let Some(bucket) = held.buckets.get_mut(key) else { return };
        bucket.unsaved.retain(|stamp| !saved.contains(&stamp.id));
        bucket.withdrawn.retain(|stamp| !removed.contains(&stamp.id));
        bucket.prune(at);
        // In the store's total: this worker's requests it confirmed, and those it was given that
        // were refunded since and not taken out yet. Not in it: those admitted since the take,
        // and those of a save that failed.
        let ours = bucket.own.len() - bucket.unsaved.len() + bucket.withdrawn.len();
        // The store forgets a request at its window by its own reading of the time, this worker
        // by its: a request at the edge may be gone from the one and not yet from the other, which
        // leaves the total short of ours by those. Then the others admitted none that counts.
        bucket.others = total.saturating_sub(ours);
        bucket.oldest = oldest;
        bucket.settled = at;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ids(stamps: &[Stamp]) -> Vec<u64> {
        stamps.iter().map(|stamp| stamp.id).collect()
    }

    fn times(stamps: &[Stamp]) -> Vec<f64> {
        stamps.iter().map(|stamp| stamp.at).collect()
    }

    /// A save the store answered: what was taken is confirmed, and the store holds `total`.
    fn saved(rates: &Rates, taken: &Unsaved, total: usize, oldest: Option<f64>, at: f64) {
        rates.settle(&taken.key, &ids(&taken.stamps), &ids(&taken.withdrawn), total, oldest, at);
    }

    #[test]
    fn a_worker_admits_its_limit_within_the_window_and_says_when_there_is_room() {
        let rates = Rates::default();
        assert_eq!(rates.allow("r", 2, 1.0, 10.0).map(|s| s.at), Ok(10.0));
        assert_eq!(rates.allow("r", 2, 1.0, 10.25).map(|s| s.at), Ok(10.25));
        assert_eq!(rates.allow("r", 2, 1.0, 10.5), Err(0.5));
        // Another bucket has its own.
        assert!(rates.allow("s", 2, 1.0, 10.5).is_ok());
        // The first is out of the window: room for one.
        assert_eq!(rates.allow("r", 2, 1.0, 11.0).map(|s| s.at), Ok(11.0));
        assert!(rates.allow("r", 2, 1.0, 11.1).is_err());
    }

    #[test]
    fn a_request_refunded_before_any_save_is_not_counted() {
        let rates = Rates::default();
        let first = rates.allow("r", 1, 1.0, 10.0).unwrap();
        rates.refund("r", first);
        assert!(rates.allow("r", 1, 1.0, 10.1).is_ok());
        let taken = rates.take(10.2);
        assert_eq!(times(&taken[0].stamps), [10.1]);
        // Taking it out of the store, which never had it, takes nothing out.
        assert_eq!(ids(&taken[0].withdrawn), [first.id]);
    }

    #[test]
    fn what_the_other_workers_admitted_counts_once_it_is_saved() {
        let rates = Rates::default();
        rates.allow("r", 3, 1.0, 10.0).unwrap();
        let taken = rates.take(10.1);
        assert_eq!((taken.len(), &*taken[0].key, times(&taken[0].stamps)), (1, "r", vec![10.0]));
        // One more here before the store answers; the store holds this worker's first and two others'.
        rates.allow("r", 3, 1.0, 10.15).unwrap();
        saved(&rates, &taken[0], 3, Some(9.5), 10.2);
        let wait = rates.allow("r", 3, 1.0, 10.3).unwrap_err();
        assert!((wait - 0.2).abs() < 1e-9, "{wait}");
        // Only what the store has not confirmed is given again.
        let taken = rates.take(10.4);
        assert_eq!(times(&taken[0].stamps), [10.15]);
        saved(&rates, &taken[0], 2, Some(10.0), 10.6);
        assert!(rates.allow("r", 3, 1.0, 10.7).is_ok());
    }

    #[test]
    fn what_the_others_admitted_says_nothing_once_no_save_has_answered_for_a_window() {
        let rates = Rates::default();
        rates.allow("r", 3, 1.0, 10.0).unwrap();
        let taken = rates.take(10.1);
        saved(&rates, &taken[0], 5, Some(9.9), 10.2);
        assert!(rates.allow("r", 3, 1.0, 10.5).is_err());
        // No save has answered since: the worker limits on its own count.
        assert!(rates.allow("r", 3, 1.0, 11.25).is_ok());
    }

    #[test]
    fn a_bucket_not_asked_of_within_its_window_is_forgotten() {
        let rates = Rates::default();
        rates.allow("r", 1, 1.0, 10.0).unwrap();
        let taken = rates.take(10.5);
        assert_eq!(taken.len(), 1);
        saved(&rates, &taken[0], 1, Some(10.0), 10.5);
        assert_eq!(rates.take(11.5).len(), 0);
        assert!(rates.allow("r", 1, 1.0, 11.6).is_ok());
    }

    // --- review of perf/adapter-role-rate-limit, finding 1: a save that failed loses nothing ---

    #[test]
    fn a_save_that_failed_gives_the_same_requests_again_and_counts_none_as_saved() {
        let rates = Rates::default();
        let admitted: Vec<Stamp> = (0..3).map(|n| rates.allow("r", 4, 1.0, 10.0 + 0.01 * n as f64).unwrap()).collect();
        // The store did not answer: nothing is settled, and the next save gives the same three,
        // under the same names.
        let failed = rates.take(10.1);
        let again = rates.take(10.2);
        assert_eq!(again[0].stamps, admitted);
        assert_eq!(failed[0].stamps, again[0].stamps);
        // The store holds them and one of another worker's: that one is the others'.
        saved(&rates, &again[0], 4, Some(10.0), 10.3);
        let wait = rates.allow("r", 4, 1.0, 10.4).unwrap_err();
        assert!((wait - 0.6).abs() < 1e-9, "{wait}");
        assert!(rates.take(10.5)[0].stamps.is_empty());
    }

    #[test]
    fn requests_admitted_while_a_save_is_out_are_not_counted_as_saved() {
        let rates = Rates::default();
        rates.allow("r", 5, 1.0, 10.0).unwrap();
        let taken = rates.take(10.1);
        rates.allow("r", 5, 1.0, 10.15).unwrap();
        rates.allow("r", 5, 1.0, 10.16).unwrap();
        // The store holds the one it was given and two of another worker's.
        saved(&rates, &taken[0], 3, Some(9.9), 10.2);
        // Three here and two others': the limit.
        assert!(rates.allow("r", 5, 1.0, 10.3).is_err());
        assert_eq!(times(&rates.take(10.4)[0].stamps), [10.15, 10.16]);
    }

    #[test]
    fn one_buckets_failed_save_leaves_the_others_settled() {
        let rates = Rates::default();
        rates.allow("good", 2, 1.0, 10.0).unwrap();
        rates.allow("bad", 2, 1.0, 10.0).unwrap();
        let taken = rates.take(10.1);
        let good = taken.iter().find(|t| t.key == "good").unwrap();
        saved(&rates, good, 1, Some(10.0), 10.2);
        let again = rates.take(10.3);
        let stamps = |key: &str| times(&again.iter().find(|t| t.key == key).unwrap().stamps);
        assert_eq!((stamps("good"), stamps("bad")), (vec![], vec![10.0]));
    }

    // --- finding 2: a request handed back to Python after its save is counted once ---

    #[test]
    fn a_request_refunded_after_its_save_is_taken_out_of_the_store() {
        let rates = Rates::default();
        let stamp = rates.allow("r", 2, 1.0, 10.0).unwrap();
        let taken = rates.take(10.1);
        saved(&rates, &taken[0], 1, Some(10.0), 10.2);
        // Served by Python after all, which counts it again in the same count.
        rates.refund("r", stamp);
        rates.allow("r", 2, 1.0, 10.3).unwrap();
        rates.allow("r", 2, 1.0, 10.31).unwrap();
        let taken = rates.take(10.4);
        assert_eq!((ids(&taken[0].withdrawn), times(&taken[0].stamps)), (vec![stamp.id], vec![10.3, 10.31]));
        // The store took it out and holds this worker's two: none of them is another worker's.
        saved(&rates, &taken[0], 2, Some(10.3), 10.5);
        assert!(rates.take(10.6)[0].withdrawn.is_empty());
        let wait = rates.allow("r", 2, 1.0, 11.2).unwrap_err();
        assert!((wait - 0.1).abs() < 1e-9, "{wait}");
        assert!(rates.allow("r", 2, 1.0, 11.305).is_ok());
    }

    #[test]
    fn a_request_refunded_while_its_save_is_out_is_taken_out_at_the_next() {
        let rates = Rates::default();
        let stamp = rates.allow("r", 3, 1.0, 10.0).unwrap();
        let taken = rates.take(10.1);
        rates.refund("r", stamp);
        // The store was given it all the same: it holds it, and it is nobody else's.
        saved(&rates, &taken[0], 1, Some(10.0), 10.2);
        assert!([10.3, 10.31, 10.32].iter().all(|&at| rates.allow("r", 3, 1.0, at).is_ok()));
        assert!(rates.allow("r", 3, 1.0, 10.33).is_err());
        assert_eq!(ids(&rates.take(10.4)[0].withdrawn), [stamp.id]);
    }

    // --- finding 6: the clock ---

    #[test]
    fn the_clock_never_steps_back() {
        let mut last = now().expect("the clock reads after 1970");
        for _ in 0..1000 {
            let at = now().expect("the clock reads after 1970");
            assert!(at >= last, "{at} < {last}");
            last = at;
        }
        assert!(last > 1.7e9, "{last}");
    }

    #[test]
    fn a_clock_before_1970_is_named() {
        let error = UNIX_EPOCH.duration_since(UNIX_EPOCH + std::time::Duration::from_secs(1)).unwrap_err();
        assert!(ClockBefore1970(error).to_string().contains("before 1970"));
    }
}
