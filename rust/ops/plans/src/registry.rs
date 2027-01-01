// The one implementation of keeping and finding plans.
//
// A plan is kept with everything it was made under (`V`) and answers only a lookup made under the
// same. Several requests that miss on one key under one `V` at once are one compile: the first
// claims a `Ticket` and the others wait on its `Flight`.
//
// `V` and `P` may hold Python objects, whose drop can run Python and so switch threads. Nothing is
// dropped while the lock is held: what a call removes it carries out of the lock first.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::SystemTime;

use crate::{Epochs, Kept, KeptPlans, Key, Miss};

/// What a registry holds at most. Past either, the least recently used goes.
#[derive(Clone, Copy, Debug)]
pub struct Room {
    pub entries: usize,
    pub bytes: usize,
}

struct Entry<V, P> {
    under: Arc<V>,
    /// None: the statement was compiled and is not one to keep, so its next compiles do not wait
    /// for one another.
    plan: Option<Arc<P>>,
    bytes: usize,
    used: u64,
}

struct Flying<V, P> {
    under: Arc<V>,
    flight: Arc<Flight<P>>,
}

struct Inner<V, P> {
    plans: HashMap<Key, Entry<V, P>>,
    bytes: usize,
    /// Counts uses, which orders the entries by recency.
    uses: u64,
    flights: HashMap<Key, Vec<Flying<V, P>>>,
    /// The versions last published. None before the first and from a `close` on.
    in_force: Option<Arc<V>>,
}

pub struct Registry<V, P> {
    inner: Mutex<Inner<V, P>>,
    bound: Room,
}

/// What a lookup that may compile is told.
pub enum Claim<V: PartialEq, P> {
    /// The plan is kept: another request kept it since this one looked.
    Found(Arc<P>),
    /// This request compiles it; the others wait for the ticket.
    Compile(Ticket<V, P>),
    /// Another request is compiling it under the same versions.
    Wait(Arc<Flight<P>>),
    /// The statement is known not to be kept: each request compiles its own.
    Own,
}

/// How a compile ended, for the requests that waited for it.
pub enum Answer<P> {
    Plan(Arc<P>),
    /// Compiled, and not one to share: each request compiles its own.
    NotKept,
    /// The compile failed or was cancelled: one of the waiting requests compiles next.
    Failed,
}

impl<P> Clone for Answer<P> {
    fn clone(&self) -> Self {
        match self {
            Self::Plan(plan) => Self::Plan(Arc::clone(plan)),
            Self::NotKept => Self::NotKept,
            Self::Failed => Self::Failed,
        }
    }
}

type Waker = Box<dyn FnOnce() + Send>;

struct Landing<P> {
    answer: Option<Answer<P>>,
    waiting: HashMap<u64, Waker>,
    next: u64,
}

/// One compile under way.
pub struct Flight<P>(Mutex<Landing<P>>);

/// A poisoned lock guards counters and maps that every step leaves whole.
fn locked<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

impl<P> Flight<P> {
    fn new() -> Self {
        Self(Mutex::new(Landing {
            answer: None,
            waiting: HashMap::new(),
            next: 0,
        }))
    }

    /// One that gave `plan` before it was asked.
    pub fn landed(plan: Arc<P>) -> Self {
        let flight = Self::new();
        flight.end(Answer::Plan(plan));
        flight
    }

    pub fn answer(&self) -> Option<Answer<P>> {
        locked(&self.0).answer.clone()
    }

    /// Calls `wake` once when the compile ends. None, and `wake` is never called, when it has.
    pub fn on_end(&self, wake: Waker) -> Option<u64> {
        let mut landing = locked(&self.0);
        if landing.answer.is_some() {
            drop(landing);
            return None;
        }
        let waiter = landing.next;
        landing.next += 1;
        landing.waiting.insert(waiter, wake);
        Some(waiter)
    }

    /// The request given `waiter` no longer waits.
    pub fn forget(&self, waiter: u64) {
        let gone = locked(&self.0).waiting.remove(&waiter);
        drop(gone);
    }

    fn end(&self, answer: Answer<P>) {
        let waiting = {
            let mut landing = locked(&self.0);
            landing.answer = Some(answer);
            std::mem::take(&mut landing.waiting)
        };
        for wake in waiting.into_values() {
            wake();
        }
    }
}

/// The right to compile one key's plan. Dropped unanswered, the compile failed.
pub struct Ticket<V: PartialEq, P> {
    registry: Arc<Registry<V, P>>,
    key: Key,
    under: Arc<V>,
    flight: Arc<Flight<P>>,
    ended: bool,
}

impl<V: PartialEq, P> Ticket<V, P> {
    /// The compile gave `plan`. The requests waiting for it are given it: each looked under the
    /// versions it was made under. It is kept for later ones only where `keep` says those versions
    /// are still in force.
    pub fn plan(self, plan: Arc<P>, bytes: usize, keep: bool) {
        let held = keep.then(|| (Some(Arc::clone(&plan)), bytes));
        self.end(Answer::Plan(plan), held);
    }

    /// The compile gave a plan no other request may use. `keep`: remember so under these versions.
    pub fn not_kept(self, keep: bool) {
        self.end(Answer::NotKept, keep.then_some((None, 0)));
    }

    fn end(mut self, answer: Answer<P>, held: Option<(Option<Arc<P>>, usize)>) {
        self.ended = true;
        self.registry.land(&self.key, &self.under, &self.flight, held);
        self.flight.end(answer);
    }
}

impl<V: PartialEq, P> Drop for Ticket<V, P> {
    fn drop(&mut self) {
        if !self.ended {
            self.registry.land(&self.key, &self.under, &self.flight, None);
            self.flight.end(Answer::Failed);
        }
    }
}

/// What a call took out of the registry, dropped once the lock is free.
type Removed<V, P> = Vec<Entry<V, P>>;

impl<V, P> Inner<V, P> {
    fn insert(&mut self, key: Key, under: Arc<V>, plan: Option<Arc<P>>, bytes: usize, bound: Room) -> Removed<V, P> {
        self.uses += 1;
        self.bytes += bytes;
        let entry = Entry {
            under,
            plan,
            bytes,
            used: self.uses,
        };
        let mut removed = Vec::new();
        if let Some(replaced) = self.plans.insert(key, entry) {
            self.bytes -= replaced.bytes;
            removed.push(replaced);
        }
        while self.plans.len() > bound.entries || self.bytes > bound.bytes {
            let oldest = self
                .plans
                .iter()
                .min_by_key(|(_, entry)| entry.used)
                .map(|(key, _)| key.clone());
            let Some(oldest) = oldest else { break };
            removed.extend(self.remove(&oldest));
        }
        removed
    }

    fn remove(&mut self, key: &Key) -> Option<Entry<V, P>> {
        let entry = self.plans.remove(key)?;
        self.bytes -= entry.bytes;
        Some(entry)
    }
}

impl<V: PartialEq, P> Registry<V, P> {
    pub fn new(bound: Room) -> Self {
        Self {
            inner: Mutex::new(Inner {
                plans: HashMap::new(),
                bytes: 0,
                uses: 0,
                flights: HashMap::new(),
                in_force: None,
            }),
            bound,
        }
    }

    /// The plan under `key` made under `under`. One made under other versions stays: a request that
    /// began before a change must not drop the plan made after it.
    pub fn find_under(&self, key: &Key, under: &V) -> Result<Arc<P>, Miss> {
        let mut inner = locked(&self.inner);
        inner.uses += 1;
        let uses = inner.uses;
        let entry = inner.plans.get_mut(key).ok_or(Miss::Absent)?;
        if *entry.under != *under {
            return Err(Miss::Ended);
        }
        let plan = entry.plan.as_ref().ok_or(Miss::Absent)?;
        let plan = Arc::clone(plan);
        entry.used = uses;
        Ok(plan)
    }

    /// What a request that found no plan does next.
    pub fn claim(self: &Arc<Self>, key: &Key, under: &Arc<V>) -> Claim<V, P> {
        let mut inner = locked(&self.inner);
        if let Some(entry) = inner.plans.get(key) {
            if *entry.under == **under {
                return match &entry.plan {
                    Some(plan) => Claim::Found(Arc::clone(plan)),
                    None => Claim::Own,
                };
            }
        }
        let flying = inner.flights.entry(key.clone()).or_default();
        if let Some(other) = flying.iter().find(|f| *f.under == **under) {
            return Claim::Wait(Arc::clone(&other.flight));
        }
        let flight = Arc::new(Flight::new());
        flying.push(Flying {
            under: Arc::clone(under),
            flight: Arc::clone(&flight),
        });
        Claim::Compile(Ticket {
            registry: Arc::clone(self),
            key: key.clone(),
            under: Arc::clone(under),
            flight,
            ended: false,
        })
    }

    /// Keeps `plan` as made under `under`, in place of any other under `key`.
    pub fn keep_under(&self, key: Key, under: Arc<V>, plan: Arc<P>, bytes: usize) {
        let removed = locked(&self.inner).insert(key, under, Some(plan), bytes, self.bound);
        drop(removed);
    }

    /// Ends `flight`, keeping what it gave in the same step: a claim made meanwhile finds one or
    /// the other.
    fn land(&self, key: &Key, under: &Arc<V>, flight: &Arc<Flight<P>>, held: Option<(Option<Arc<P>>, usize)>) {
        let mut landed = Vec::new();
        let mut inner = locked(&self.inner);
        if let Some(flying) = inner.flights.get_mut(key) {
            if let Some(at) = flying.iter().position(|f| Arc::ptr_eq(&f.flight, flight)) {
                landed.push(flying.swap_remove(at));
            }
            if flying.is_empty() {
                inner.flights.remove(key);
            }
        }
        let removed = match held {
            Some((plan, bytes)) => inner.insert(key.clone(), Arc::clone(under), plan, bytes, self.bound),
            None => Vec::new(),
        };
        drop(inner);
        drop((landed, removed));
    }

    /// How many plans are held, the statements known not to be kept aside.
    pub fn len(&self) -> usize {
        let inner = locked(&self.inner);
        inner.plans.values().filter(|e| e.plan.is_some()).count()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn clear(&self) {
        let mut inner = locked(&self.inner);
        inner.bytes = 0;
        let removed = std::mem::take(&mut inner.plans);
        drop(inner);
        drop(removed);
    }
}

impl<S> Registry<Epochs, Kept<S>> {
    /// Drops the plans run on one of `sources`: what decided them, and no plan of another source,
    /// has changed.
    pub fn end_sources(&self, sources: &[String]) {
        let mut inner = locked(&self.inner);
        let on_one = |plan: &Arc<Kept<S>>| sources.iter().any(|s| **s == *plan.destination.source_id);
        let ended: Vec<Key> = inner
            .plans
            .iter()
            .filter(|(_, entry)| entry.plan.as_ref().is_some_and(on_one))
            .map(|(key, _)| key.clone())
            .collect();
        let removed: Removed<Epochs, Kept<S>> = ended.iter().filter_map(|key| inner.remove(key)).collect();
        drop(inner);
        drop(removed);
    }
}

impl<S> Registry<Epochs, Kept<S>> {
    /// Drops the plans that read one of `tables`: the rows held hot of it for every read, and no
    /// plan of another table, have changed (REQ-2404).
    pub fn end_tables(&self, tables: &[i64]) {
        let mut inner = locked(&self.inner);
        let reads_one = |plan: &Arc<Kept<S>>| plan.tables.iter().any(|t| tables.contains(t));
        let ended: Vec<Key> = inner
            .plans
            .iter()
            .filter(|(_, entry)| entry.plan.as_ref().is_some_and(reads_one))
            .map(|(key, _)| key.clone())
            .collect();
        let removed: Removed<Epochs, Kept<S>> = ended.iter().filter_map(|key| inner.remove(key)).collect();
        drop(inner);
        drop(removed);
    }
}

impl<S: Send + Sync> KeptPlans<S> for Registry<Epochs, Kept<S>> {
    fn find(&self, key: &Key, now: SystemTime) -> Result<Arc<Kept<S>>, Miss> {
        let mut inner = locked(&self.inner);
        let Some(current) = inner.in_force.clone() else {
            return Err(Miss::Closed);
        };
        inner.uses += 1;
        let uses = inner.uses;
        let entry = inner.plans.get_mut(key).ok_or(Miss::Absent)?;
        let plan = Arc::clone(entry.plan.as_ref().ok_or(Miss::Absent)?);
        if plan.in_force(&current, now) {
            entry.used = uses;
            return Ok(plan);
        }
        let ended = inner.remove(key);
        drop(inner);
        drop(ended);
        Err(Miss::Ended)
    }

    fn keep(&self, key: Key, plan: Kept<S>) -> bool {
        let mut inner = locked(&self.inner);
        if inner.in_force.as_deref() != Some(&*plan.epochs) {
            return false;
        }
        let (under, bytes) = (Arc::clone(&plan.epochs), plan.bytes);
        let removed = inner.insert(key, under, Some(Arc::new(plan)), bytes, self.bound);
        drop(inner);
        drop(removed);
        true
    }

    fn publish(&self, epochs: Epochs) {
        let mut inner = locked(&self.inner);
        if inner.in_force.as_deref() == Some(&epochs) {
            return;
        }
        inner.in_force = Some(Arc::new(epochs));
        inner.bytes = 0;
        // Every plan held was made under what was in force until now.
        let removed = std::mem::take(&mut inner.plans);
        drop(inner);
        drop(removed);
    }

    fn close(&self) {
        let closed = locked(&self.inner).in_force.take();
        drop(closed);
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::mpsc;
    use std::thread;
    use std::time::Duration;

    use super::*;
    use crate::{Destination, ModelVersion, Stage};

    const ROOM: Room = Room { entries: 8, bytes: 100 };

    fn key(name: u8) -> Key {
        Key {
            stage: Stage::Sql,
            query: [name; 32],
            shape: [0; 32],
            role: "analyst".into(),
            entitlement: [0; 32],
            domains: [0; 32],
        }
    }

    fn registry() -> Arc<Registry<u32, &'static str>> {
        Arc::new(Registry::new(ROOM))
    }

    fn ticket<V: PartialEq, P>(claim: Claim<V, P>) -> Ticket<V, P> {
        match claim {
            Claim::Compile(ticket) => ticket,
            _ => panic!("not the first"),
        }
    }

    fn flight<V: PartialEq, P>(claim: Claim<V, P>) -> Arc<Flight<P>> {
        match claim {
            Claim::Wait(flight) => flight,
            _ => panic!("nobody compiles it"),
        }
    }

    #[test]
    fn a_plan_answers_only_the_versions_it_was_made_under() {
        let plans = registry();
        plans.keep_under(key(1), Arc::new(1), Arc::new("one"), 0);
        assert_eq!(*plans.find_under(&key(1), &1).unwrap(), "one");
        assert_eq!(plans.find_under(&key(1), &2), Err(Miss::Ended));
        assert_eq!(plans.find_under(&key(2), &1), Err(Miss::Absent));
        // A request of the version before does not drop what the version after kept.
        assert_eq!(*plans.find_under(&key(1), &1).unwrap(), "one");
        plans.keep_under(key(1), Arc::new(2), Arc::new("two"), 0);
        assert_eq!(plans.find_under(&key(1), &1), Err(Miss::Ended));
        assert_eq!(*plans.find_under(&key(1), &2).unwrap(), "two");
        assert_eq!(plans.len(), 1);
    }

    #[test]
    fn the_least_recently_used_goes_past_either_bound() {
        let plans = registry();
        for name in 0..8 {
            plans.keep_under(key(name), Arc::new(1), Arc::new("p"), 10);
        }
        plans.find_under(&key(0), &1).unwrap();
        plans.keep_under(key(8), Arc::new(1), Arc::new("p"), 10);
        assert!(plans.find_under(&key(1), &1).is_err());
        assert!(plans.find_under(&key(0), &1).is_ok());
        plans.keep_under(key(9), Arc::new(1), Arc::new("big"), 95);
        assert_eq!(plans.len(), 1);
        assert!(plans.find_under(&key(9), &1).is_ok());
        plans.clear();
        plans.keep_under(key(9), Arc::new(1), Arc::new("big"), 95);
        assert_eq!(plans.len(), 1);
    }

    #[test]
    fn simultaneous_requests_compile_once() {
        let plans = registry();
        let compiled = AtomicUsize::new(0);
        thread::scope(|scope| {
            for _ in 0..50 {
                scope.spawn(|| {
                    let plan = loop {
                        match plans.claim(&key(1), &Arc::new(1)) {
                            Claim::Found(plan) => break plan,
                            Claim::Own => panic!("the plan is one to keep"),
                            Claim::Compile(ticket) => {
                                compiled.fetch_add(1, Ordering::SeqCst);
                                thread::sleep(Duration::from_millis(20));
                                ticket.plan(Arc::new("plan"), 0, true);
                            }
                            Claim::Wait(flight) => {
                                let (ended, end) = mpsc::channel();
                                if flight.on_end(Box::new(move || ended.send(()).unwrap())).is_some() {
                                    end.recv().unwrap();
                                }
                                if let Some(Answer::Plan(plan)) = flight.answer() {
                                    break plan;
                                }
                            }
                        }
                    };
                    assert_eq!(*plan, "plan");
                });
            }
        });
        assert_eq!(compiled.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn a_dropped_ticket_wakes_the_others_and_keeps_nothing() {
        let plans = registry();
        let under = Arc::new(1);
        let first = ticket(plans.claim(&key(1), &under));
        let waiting = flight(plans.claim(&key(1), &under));
        let woken = Arc::new(AtomicUsize::new(0));
        let wakes = |by: usize| -> Waker {
            let woken = Arc::clone(&woken);
            Box::new(move || {
                woken.fetch_add(by, Ordering::SeqCst);
            })
        };
        waiting.on_end(wakes(1)).unwrap();
        let left = waiting.on_end(wakes(10)).unwrap();
        waiting.forget(left);
        drop(first);
        assert_eq!(woken.load(Ordering::SeqCst), 1);
        assert!(matches!(waiting.answer(), Some(Answer::Failed)));
        assert!(waiting.on_end(wakes(100)).is_none());
        assert_eq!(plans.len(), 0);
        // One of those woken compiles next.
        ticket(plans.claim(&key(1), &under)).plan(Arc::new("again"), 0, true);
        assert_eq!(*plans.find_under(&key(1), &1).unwrap(), "again");
    }

    #[test]
    fn a_plan_whose_versions_moved_is_given_to_those_waiting_alone() {
        let plans = registry();
        let before = ticket(plans.claim(&key(1), &Arc::new(1)));
        let waiting = flight(plans.claim(&key(1), &Arc::new(1)));
        // A request after the change waits for no compile begun before it.
        let after = ticket(plans.claim(&key(1), &Arc::new(2)));
        before.plan(Arc::new("old"), 0, false);
        assert!(matches!(waiting.answer(), Some(Answer::Plan(plan)) if *plan == "old"));
        assert!(plans.find_under(&key(1), &1).is_err());
        after.plan(Arc::new("new"), 0, true);
        assert_eq!(*plans.find_under(&key(1), &2).unwrap(), "new");
    }

    #[test]
    fn a_statement_not_kept_is_waited_for_once() {
        let plans = registry();
        let under = Arc::new(1);
        let first = ticket(plans.claim(&key(1), &under));
        let waiting = flight(plans.claim(&key(1), &under));
        first.not_kept(true);
        assert!(matches!(waiting.answer(), Some(Answer::NotKept)));
        assert!(matches!(plans.claim(&key(1), &under), Claim::Own));
        assert_eq!(plans.len(), 0);
        // Of these versions only.
        drop(ticket(plans.claim(&key(1), &Arc::new(2))));
    }

    /// A plan whose drop uses the registry, as a Python object's may by letting another thread run.
    struct Reenters(Arc<Registry<u32, Reenters>>);

    impl Drop for Reenters {
        fn drop(&mut self) {
            self.0.len();
        }
    }

    #[test]
    fn nothing_is_dropped_while_the_lock_is_held() {
        let plans = Arc::new(Registry::new(Room { entries: 1, bytes: 0 }));
        for name in 0..3 {
            plans.keep_under(key(name), Arc::new(1), Arc::new(Reenters(Arc::clone(&plans))), 0);
        }
        plans.keep_under(key(2), Arc::new(2), Arc::new(Reenters(Arc::clone(&plans))), 0);
        plans.clear();
    }

    fn epochs(schema: u64) -> Epochs {
        Epochs {
            model: ModelVersion {
                boot: "b".into(),
                schema,
            },
            governance: 1,
            replicas: 1,
            hot: 1,
            views: 1,
            sources: 1,
            engine: 1,
        }
    }

    fn kept(schema: u64, valid_until: Option<SystemTime>) -> Kept<()> {
        Kept {
            epochs: Arc::new(epochs(schema)),
            valid_until,
            destination: Destination {
                source_id: "s".into(),
                pool: "s".into(),
            },
            tables: [].into(),
            role_limit_ms: None,
            served: (),
            bytes: 1,
        }
    }

    #[test]
    fn a_change_of_one_source_ends_its_plans_and_no_others() {
        let plans = Registry::new(ROOM);
        plans.publish(epochs(1));
        let on = |source: &str| Kept {
            destination: Destination { source_id: source.into(), pool: "p".into() },
            ..kept(1, None)
        };
        for (name, source) in [(1, "a"), (2, "b"), (3, "a"), (4, "c")] {
            assert!(plans.keep(key(name), on(source)));
        }
        plans.end_sources(&["a".into(), "c".into()]);
        let now = SystemTime::UNIX_EPOCH;
        for ended in [1, 3, 4] {
            assert_eq!(plans.find(&key(ended), now).unwrap_err(), Miss::Absent);
        }
        assert!(plans.find(&key(2), now).is_ok());
        assert_eq!(locked(&plans.inner).bytes, 1);
        // Its versions are still in force: the next read of it is kept.
        assert!(plans.keep(key(1), on("a")));
    }

    #[test]
    fn a_change_of_one_tables_hot_rows_ends_the_plans_that_read_it_and_no_others() {
        let plans = Registry::new(ROOM);
        plans.publish(epochs(1));
        let reading = |tables: &[i64]| Kept { tables: tables.into(), ..kept(1, None) };
        for (name, tables) in [(1, &[7][..]), (2, &[8]), (3, &[8, 7]), (4, &[]), (5, &[9])] {
            assert!(plans.keep(key(name), reading(tables)));
        }
        plans.end_tables(&[7, 9]);
        let now = SystemTime::UNIX_EPOCH;
        for ended in [1, 3, 5] {
            assert_eq!(plans.find(&key(ended), now).unwrap_err(), Miss::Absent);
        }
        for kept in [2, 4] {
            assert!(plans.find(&key(kept), now).is_ok());
        }
        assert_eq!(locked(&plans.inner).bytes, 2);
        // Its versions are still in force: the next read of it is kept.
        assert!(plans.keep(key(1), reading(&[7])));
    }

    #[test]
    fn published_versions_decide_what_is_served_and_kept() {
        let plans: Box<dyn KeptPlans<()>> = Box::new(Registry::new(ROOM));
        let now = SystemTime::UNIX_EPOCH;
        let miss = |plans: &dyn KeptPlans<()>, at| plans.find(&key(1), at).unwrap_err();
        assert_eq!(miss(&*plans, now), Miss::Closed);
        assert!(!plans.keep(key(1), kept(1, None)));
        plans.publish(epochs(1));
        assert_eq!(miss(&*plans, now), Miss::Absent);
        assert!(!plans.keep(key(1), kept(2, None)));
        assert!(plans.keep(key(1), kept(1, None)));
        assert!(plans.find(&key(1), now).is_ok());
        // Publishing what is in force already drops nothing.
        plans.publish(epochs(1));
        assert!(plans.find(&key(1), now).is_ok());
        plans.publish(epochs(2));
        assert_eq!(miss(&*plans, now), Miss::Absent);
        let end = now + Duration::from_secs(5);
        assert!(plans.keep(key(1), kept(2, Some(end))));
        assert!(plans.find(&key(1), now).is_ok());
        assert_eq!(miss(&*plans, end), Miss::Ended);
        assert_eq!(miss(&*plans, now), Miss::Absent);
        assert!(plans.keep(key(1), kept(2, None)));
        plans.close();
        assert_eq!(miss(&*plans, now), Miss::Closed);
        assert!(!plans.keep(key(1), kept(2, None)));
    }
}
