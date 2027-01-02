// The queue: one lock, held only to move a record in or a batch out. Nothing of Python's is read,
// made or dropped under it, so a caller holding the GIL never waits on a thread that wants it.

use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use crate::{Dropped, Event, Haste, Limits, Progress, Queue, Record, Refused};

#[derive(Clone, Copy, PartialEq, Eq)]
enum Phase {
    /// Made, with no thread reading it yet.
    New,
    Open,
    /// For good: the writer is stopping or its thread has ended.
    Closed,
}

struct State<C> {
    records: VecDeque<Record<C>>,
    phase: Phase,
    progress: Progress,
    /// The number of records the writer sleeps until; None while it is not sleeping. A caller
    /// wakes it at that number alone, so a batch costs two wake-ups whatever its size, and one of
    /// `Haste::None` at a whole batch alone.
    wanted: Option<usize>,
    /// Callers held by a full queue.
    held: usize,
    /// Records requests keep room for (`Bounded::hold`), not handed over yet.
    holds: u64,
}

/// What was dropped, by the plan's constant part (its address: the `Arc` is held), the caller and
/// whether it was served. As many entries as plans and callers, however many records.
type Tally<C> = HashMap<(usize, Arc<str>, bool), Dropped<C>>;

pub struct Bounded<C> {
    limits: Limits,
    dropped: Mutex<Tally<C>>,
    state: Mutex<State<C>>,
    /// The writer: the records it sleeps for have come, or the queue has closed.
    arrived: Condvar,
    /// Held callers: there is room, or the queue has closed.
    room: Condvar,
    /// `flush`: more records are settled.
    settled: Condvar,
}

/// Waits on `on` until `until`.
fn wait<'a, T>(on: &Condvar, state: MutexGuard<'a, T>, until: Instant) -> MutexGuard<'a, T> {
    let left = until.saturating_duration_since(Instant::now());
    on.wait_timeout(state, left).unwrap_or_else(PoisonError::into_inner).0
}

impl<C> Bounded<C> {
    /// A queue no thread reads yet: it refuses every record until `open`.
    pub fn new(limits: Limits) -> Self {
        Self {
            limits,
            dropped: Mutex::default(),
            state: Mutex::new(State {
                records: VecDeque::new(),
                phase: Phase::New,
                progress: Progress::default(),
                wanted: None,
                held: 0,
                holds: 0,
            }),
            arrived: Condvar::new(),
            room: Condvar::new(),
            settled: Condvar::new(),
        }
    }

    pub fn limits(&self) -> Limits {
        self.limits
    }

    fn lock(&self) -> MutexGuard<'_, State<C>> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Accepts records from now on. Called by the thread that drains them, so that a queue is open
    /// only while one does. False when the queue was closed first.
    pub fn open(&self) -> bool {
        let mut state = self.lock();
        if state.phase == Phase::New {
            state.phase = Phase::Open;
        }
        state.phase == Phase::Open
    }

    pub fn is_open(&self) -> bool {
        self.lock().phase == Phase::Open
    }

    /// Whether the writer sleeps until records come. Read under the lock it gives up only by
    /// sleeping, so a record accepted after a true answer finds it asleep.
    pub fn is_waiting(&self) -> bool {
        self.lock().wanted.is_some()
    }

    /// Accepts the record, waiting for room no later than `until`; else gives it back.
    pub fn offer(&self, record: Record<C>, haste: Haste, until: Instant) -> Result<(), Box<(Record<C>, Refused)>> {
        let mut waited_from = None;
        let mut state = self.lock();
        loop {
            if state.phase != Phase::Open {
                return Err(Box::new((record, Refused::NotRunning)));
            }
            if state.records.len() < self.limits.capacity {
                break;
            }
            // Read only for a queue that is full: the rest pay no clock.
            let now = Instant::now();
            let from = *waited_from.get_or_insert(now);
            if now >= until {
                let refused = Refused::Full {
                    capacity: self.limits.capacity,
                    waited: now - from,
                };
                return Err(Box::new((record, refused)));
            }
            state.held += 1;
            state = wait(&self.room, state, until);
            state.held -= 1;
        }
        state.progress.accepted += 1;
        self.queued(state, record, haste);
        Ok(())
    }

    /// Queues `record`, already counted as accepted, and wakes the writer when it sleeps for it.
    fn queued(&self, mut state: MutexGuard<'_, State<C>>, record: Record<C>, haste: Haste) {
        state.records.push_back(record);
        let enough = |wanted: usize| match haste {
            Haste::Wake => wanted,
            Haste::None => self.limits.batch.min(self.limits.capacity),
        };
        let wake = state.wanted.is_some_and(|wanted| state.records.len() >= enough(wanted));
        if wake {
            state.wanted = None;
        }
        drop(state);
        if wake {
            self.arrived.notify_one();
        }
    }

    /// Room for one record a request will hand over once some of its answer has been sent:
    /// `Held::record` takes it as `accept_or_drop` would, but after a close too. Until then the
    /// record is counted in `pending`, so a writer that is let go does not end before it comes, and
    /// one that stops keeps it as missing. None when the queue is not open: nothing would drain it.
    pub fn hold(self: &Arc<Self>) -> Option<Held<C>> {
        let mut state = self.lock();
        if state.phase != Phase::Open {
            return None;
        }
        state.holds += 1;
        Some(Held { queue: Some(Arc::clone(self)) })
    }

    /// The records accepted and not yet settled, with those requests keep room for.
    pub fn pending(&self) -> u64 {
        let state = self.lock();
        state.progress.pending() + state.holds
    }

    /// Counts `event`, dropped at a full queue, with the others of its plan and caller.
    fn drop_counted(&self, constant: Arc<C>, event: Event) {
        let key = (
            Arc::as_ptr(&constant) as usize,
            event.user_id.clone(),
            event.status < 400,
        );
        let mut tally = self.dropped.lock().unwrap_or_else(PoisonError::into_inner);
        let entry = tally.entry(key).or_insert_with(|| Dropped {
            constant,
            user_id: event.user_id,
            served: event.status < 400,
            count: 0,
            first: event.logged_at,
            last: event.logged_at,
        });
        entry.count += 1;
        entry.first = entry.first.min(event.logged_at);
        entry.last = entry.last.max(event.logged_at);
    }

    /// Waits until `target` records are settled; false at `until`.
    pub fn settled_to(&self, target: u64, until: Instant) -> bool {
        let mut state = self.lock();
        while state.progress.settled < target {
            if Instant::now() >= until {
                return false;
            }
            state = wait(&self.settled, state, until);
        }
        true
    }

    /// Sleeps until `wanted` records are queued, the queue closes, or `until`.
    fn await_records<'a>(
        &'a self,
        mut state: MutexGuard<'a, State<C>>,
        wanted: usize,
        until: Instant,
    ) -> MutexGuard<'a, State<C>> {
        while state.phase != Phase::Closed && state.records.len() < wanted && Instant::now() < until {
            state.wanted = Some(wanted);
            state = wait(&self.arrived, state, until);
        }
        state.wanted = None;
        state
    }
}

/// A record's room in the queue (`Bounded::hold`). Let go unused, it is settled: nothing is owed.
pub struct Held<C> {
    queue: Option<Arc<Bounded<C>>>,
}

impl<C> Held<C> {
    /// Hands over the record it kept room for: accepted, or dropped and counted when the queue is
    /// open and full (REQ-2410, Best effort); accepted once the queue has closed, for the writer
    /// still drains it.
    pub fn record(mut self, constant: Arc<C>, event: Event, haste: Haste) {
        let queue = self.queue.take().expect("a hold is used once");
        let mut state = queue.lock();
        state.holds -= 1;
        if state.phase == Phase::Open && state.records.len() >= queue.limits.capacity {
            drop(state);
            queue.drop_counted(constant, event);
            return;
        }
        state.progress.accepted += 1;
        queue.queued(state, Record::Parts(constant, event), haste);
    }
}

impl<C> Drop for Held<C> {
    fn drop(&mut self) {
        if let Some(queue) = self.queue.take() {
            queue.lock().holds -= 1;
        }
    }
}

impl<C: Send + Sync> Queue<C> for Bounded<C> {
    fn enqueue(&self, record: Record<C>, haste: Haste, deadline: Option<Instant>) -> Result<(), Refused> {
        let until = deadline.unwrap_or_else(|| Instant::now() + self.limits.no_deadline_wait);
        self.offer(record, haste, until).map_err(|refused| refused.1)
    }

    fn try_enqueue(&self, record: Record<C>, haste: Haste) -> Result<(), Box<(Record<C>, Refused)>> {
        self.offer(record, haste, Instant::now())
    }

    fn accept_or_drop(&self, constant: &Arc<C>, event: Event, haste: Haste) -> Result<(), Refused> {
        let Err(refused) = self.try_enqueue(Record::Parts(constant.clone(), event), haste) else {
            return Ok(());
        };
        let (Record::Parts(constant, event), Refused::Full { .. }) = *refused else {
            return Err(Refused::NotRunning);
        };
        self.drop_counted(constant, event);
        Ok(())
    }

    fn take_dropped(&self) -> Vec<Dropped<C>> {
        let taken = std::mem::take(&mut *self.dropped.lock().unwrap_or_else(PoisonError::into_inner));
        taken.into_values().collect()
    }

    fn dropped(&self) -> u64 {
        let tally = self.dropped.lock().unwrap_or_else(PoisonError::into_inner);
        tally.values().map(|entry| entry.count).sum()
    }

    fn drain(&self, most: usize, idle: Duration) -> Vec<Record<C>> {
        let most = most.min(self.limits.batch);
        let mut state = self.lock();
        if state.records.is_empty() {
            state = self.await_records(state, 1, Instant::now() + idle);
            if state.records.is_empty() {
                return Vec::new();
            }
        }
        // The batch's window opens at its first record. A full queue ends it: callers are held.
        let full = most.min(self.limits.capacity);
        state = self.await_records(state, full, Instant::now() + self.limits.batch_wait);
        let taken = state.records.len().min(most);
        let batch: Vec<_> = state.records.drain(..taken).collect();
        let held = state.held > 0;
        drop(state);
        if held {
            self.room.notify_all();
        }
        batch
    }

    fn settle(&self, n: u64) {
        self.lock().progress.settled += n;
        self.settled.notify_all();
    }

    fn progress(&self) -> Progress {
        self.lock().progress
    }

    fn flush(&self, until: Instant) -> bool {
        let target = self.lock().progress.accepted;
        self.settled_to(target, until)
    }

    fn close(&self) {
        self.lock().phase = Phase::Closed;
        self.arrived.notify_all();
        self.room.notify_all();
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Arc;
    use std::thread;
    use std::time::SystemTime;

    use super::*;
    use crate::Event;

    const SOON: Duration = Duration::from_millis(20);
    const LONG: Duration = Duration::from_secs(20);

    fn queue(capacity: usize, batch: usize, batch_wait: Duration) -> Arc<Bounded<usize>> {
        let queue = Bounded::new(Limits {
            capacity,
            batch,
            batch_wait,
            no_deadline_wait: SOON,
        });
        assert!(queue.open());
        Arc::new(queue)
    }

    fn event(rows: u64) -> Event {
        Event {
            user_id: "alice".into(),
            status: 200,
            duration_ms: 1,
            logged_at: SystemTime::UNIX_EPOCH,
            trace_id: None,
            rows: Some(rows),
            bytes: None,
            region: None,
            cache_age: None,
            cache_reads: None,
            replicas: Vec::new(),
            query_text: None,
        }
    }

    /// What each record was numbered, whichever kind it is.
    fn numbers(batch: &[Record<usize>]) -> Vec<usize> {
        let number = |record: &Record<usize>| match record {
            Record::Whole(n) => *n,
            Record::Parts(_, event) => event.rows.unwrap() as usize,
        };
        batch.iter().map(number).collect()
    }

    #[test]
    fn both_kinds_leave_in_the_order_they_came_a_batch_at_a_time() {
        let queue = queue(10, 3, Duration::ZERO);
        let constant = Arc::new(99);
        for n in 0..5 {
            let record = if n % 2 == 0 {
                Record::Whole(n)
            } else {
                Record::Parts(Arc::clone(&constant), event(n as u64))
            };
            queue.try_enqueue(record, Haste::Wake).unwrap();
        }
        assert_eq!(numbers(&queue.drain(2, SOON)), [0, 1]);
        assert_eq!(numbers(&queue.drain(10, SOON)), [2, 3, 4]); // no more than a batch
        assert!(queue.drain(10, SOON).is_empty());
        assert_eq!(Arc::strong_count(&constant), 1);
    }

    #[test]
    fn a_full_queue_drops_and_counts_what_must_not_wait() {
        let queue = queue(1, 1, SOON);
        let (one, other) = (Arc::new(1), Arc::new(2));
        let at = |seconds: u64, status: u16| Event {
            status,
            logged_at: SystemTime::UNIX_EPOCH + Duration::from_secs(seconds),
            ..event(0)
        };
        let from = Instant::now();
        queue.accept_or_drop(&one, at(1, 200), Haste::Wake).unwrap(); // there is room
        for second in [5, 3, 4] {
            queue.accept_or_drop(&one, at(second, 200), Haste::Wake).unwrap();
        }
        queue.accept_or_drop(&one, at(9, 500), Haste::Wake).unwrap();
        queue.accept_or_drop(&other, at(6, 200), Haste::Wake).unwrap();
        assert!(from.elapsed() < LONG);
        assert_eq!(queue.progress().accepted, 1);
        assert_eq!(queue.dropped(), 5);
        assert_eq!(queue.dropped(), 5); // read, not taken
        let mut dropped = queue.take_dropped();
        dropped.sort_by_key(|entry| entry.last);
        let seconds = |at: SystemTime| at.duration_since(SystemTime::UNIX_EPOCH).unwrap().as_secs();
        let said: Vec<_> = dropped
            .iter()
            .map(|d| (*d.constant, d.served, d.count, seconds(d.first), seconds(d.last)))
            .collect();
        assert_eq!(said, [(1, true, 3, 3, 5), (2, true, 1, 6, 6), (1, false, 1, 9, 9)]);
        assert!(queue.take_dropped().is_empty());
        assert_eq!(queue.dropped(), 0);
        queue.close();
        assert_eq!(
            queue.accept_or_drop(&one, at(1, 200), Haste::Wake),
            Err(Refused::NotRunning)
        );
        assert!(queue.take_dropped().is_empty());
    }

    #[test]
    fn a_queue_accepts_only_between_open_and_close() {
        let queue = Bounded::new(queue(1, 1, SOON).limits());
        assert_eq!(
            queue.enqueue(Record::Whole(1), Haste::Wake, None),
            Err(Refused::NotRunning)
        );
        assert!(queue.open() && queue.is_open());
        queue.enqueue(Record::Whole(2), Haste::Wake, None).unwrap();
        queue.close();
        let (back, refused) = *queue.try_enqueue(Record::Whole(3), Haste::Wake).unwrap_err();
        assert_eq!((numbers(&[back]), refused), (vec![3], Refused::NotRunning));
        assert!(!queue.open());
        assert_eq!(numbers(&queue.drain(1, LONG)), [2]);
        assert_eq!(queue.progress().accepted, 1);
    }

    #[test]
    fn a_held_record_is_taken_after_the_queue_closes_and_counted_pending_until_then() {
        let queue = queue(2, 10, Duration::ZERO);
        let constant = Arc::new(7);
        let held = queue.hold().expect("an open queue keeps room");
        // Pending, so a writer that is let go waits for it, but not accepted: a flush does not.
        assert_eq!(queue.pending(), 1);
        assert_eq!(queue.progress().accepted, 0);
        assert!(queue.flush(Instant::now()));
        queue.try_enqueue(Record::Whole(1), Haste::Wake).unwrap();
        queue.close();
        assert!(queue.hold().is_none(), "a closed queue keeps no more room");
        let refused = queue.try_enqueue(Record::Whole(2), Haste::Wake).unwrap_err();
        assert!(matches!(refused.1, Refused::NotRunning));
        held.record(Arc::clone(&constant), event(3), Haste::Wake);
        assert_eq!(numbers(&queue.drain(10, SOON)), [1, 3]);
        assert_eq!(queue.progress().accepted, 2);
        assert_eq!(queue.pending(), 2);
        queue.settle(2);
        assert_eq!(queue.pending(), 0);
        assert_eq!(queue.dropped(), 0);
    }

    #[test]
    fn a_held_record_finding_the_open_queue_full_is_dropped_and_counted() {
        let queue = queue(1, 10, Duration::ZERO);
        let constant = Arc::new(7);
        let held = queue.hold().expect("an open queue keeps room");
        queue.try_enqueue(Record::Whole(1), Haste::Wake).unwrap();
        held.record(Arc::clone(&constant), event(3), Haste::Wake);
        assert_eq!(queue.dropped(), 1);
        assert_eq!(queue.pending(), 1);
        assert_eq!(numbers(&queue.drain(10, SOON)), [1]);
    }

    #[test]
    fn a_hold_let_go_unused_leaves_nothing_owed() {
        let queue = queue(10, 10, Duration::ZERO);
        queue.try_enqueue(Record::Whole(1), Haste::Wake).unwrap();
        drop(queue.hold().expect("an open queue keeps room"));
        assert_eq!(queue.pending(), 1);
        // The record accepted before it is still waited for.
        assert!(!queue.flush(Instant::now()));
        assert_eq!(numbers(&queue.drain(10, Duration::ZERO)), [1]);
    }

    #[test]
    fn a_queue_not_yet_open_keeps_no_room() {
        let queue = Arc::new(Bounded::<usize>::new(Limits {
            capacity: 1,
            batch: 1,
            batch_wait: SOON,
            no_deadline_wait: SOON,
        }));
        assert!(queue.hold().is_none());
    }

    #[test]
    fn a_full_queue_holds_its_caller_and_then_gives_the_record_back() {
        let queue = queue(1, 1, SOON);
        queue.try_enqueue(Record::Whole(1), Haste::Wake).unwrap();
        let (back, refused) = *queue.try_enqueue(Record::Whole(2), Haste::Wake).unwrap_err();
        assert_eq!(numbers(&[back]), [2]);
        assert!(matches!(refused, Refused::Full { capacity: 1, .. }));
        let from = Instant::now();
        assert!(matches!(
            queue.enqueue(Record::Whole(2), Haste::Wake, None),
            Err(Refused::Full { capacity: 1, waited }) if waited >= SOON
        ));
        assert!(from.elapsed() >= SOON);
        assert_eq!(queue.progress().pending(), 1);
    }

    #[test]
    fn a_held_caller_is_let_in_by_a_drain_and_refused_by_a_close() {
        let queue = queue(1, 1, SOON);
        queue.try_enqueue(Record::Whole(1), Haste::Wake).unwrap();
        let hold = |n| {
            let queue = Arc::clone(&queue);
            thread::spawn(move || queue.enqueue(Record::Whole(n), Haste::Wake, Some(Instant::now() + LONG)))
        };
        let first = hold(2);
        while queue.lock().held == 0 {
            thread::yield_now();
        }
        assert_eq!(numbers(&queue.drain(1, LONG)), [1]);
        first.join().unwrap().unwrap();
        let second = hold(3);
        while queue.lock().held == 0 {
            thread::yield_now();
        }
        queue.close();
        assert_eq!(second.join().unwrap(), Err(Refused::NotRunning));
        assert_eq!(numbers(&queue.drain(1, LONG)), [2]);
    }

    #[test]
    fn a_batch_ends_when_it_is_full_when_the_queue_is_and_when_it_closes() {
        for (capacity, batch) in [(10, 3), (3, 10)] {
            let queue = queue(capacity, batch, LONG);
            let drained = {
                let queue = Arc::clone(&queue);
                thread::spawn(move || queue.drain(100, LONG))
            };
            for n in 0..3 {
                queue.try_enqueue(Record::Whole(n), Haste::Wake).unwrap();
            }
            assert_eq!(numbers(&drained.join().unwrap()), [0, 1, 2]);
        }
        let queue = queue(10, 10, LONG);
        queue.try_enqueue(Record::Whole(7), Haste::Wake).unwrap();
        let drained = {
            let queue = Arc::clone(&queue);
            thread::spawn(move || queue.drain(100, LONG))
        };
        while !queue.is_waiting() {
            thread::yield_now();
        }
        queue.close();
        assert_eq!(numbers(&drained.join().unwrap()), [7]);
    }

    #[test]
    fn a_record_in_no_haste_leaves_the_writer_asleep() {
        let queue = queue(10, 3, Duration::ZERO);
        let draining = || {
            let drained = {
                let queue = Arc::clone(&queue);
                thread::spawn(move || queue.drain(100, LONG))
            };
            while !queue.is_waiting() {
                thread::yield_now();
            }
            drained
        };
        // It leaves with the next that wakes the writer.
        let drained = draining();
        queue.try_enqueue(Record::Whole(1), Haste::None).unwrap();
        assert_eq!(queue.lock().wanted, Some(1));
        queue.try_enqueue(Record::Whole(2), Haste::Wake).unwrap();
        assert_eq!(numbers(&drained.join().unwrap()), [1, 2]);
        // A batch of them does not wait.
        let drained = draining();
        for n in 3..6 {
            queue.try_enqueue(Record::Whole(n), Haste::None).unwrap();
        }
        assert_eq!(numbers(&drained.join().unwrap()), [3, 4, 5]);
        // Nor does one wait longer than the writer sleeps.
        queue.try_enqueue(Record::Whole(6), Haste::None).unwrap();
        assert_eq!(numbers(&queue.drain(100, SOON)), [6]);
    }

    #[test]
    fn flush_waits_for_what_was_accepted_before_it() {
        let queue = queue(10, 10, Duration::ZERO);
        assert!(queue.flush(Instant::now()));
        queue.try_enqueue(Record::Whole(1), Haste::Wake).unwrap();
        assert!(!queue.flush(Instant::now() + SOON));
        let writer = {
            let queue = Arc::clone(&queue);
            thread::spawn(move || queue.settle(queue.drain(10, LONG).len() as u64))
        };
        assert!(queue.flush(Instant::now() + LONG));
        writer.join().unwrap();
        assert_eq!(queue.progress().pending(), 0);
    }

    /// Callers on many threads, a queue that is often full, and a close in the middle: each record
    /// accepted is drained once, each caller's in its order, and each one refused is not drained.
    #[test]
    fn concurrent_callers_lose_nothing_and_repeat_nothing() {
        const CALLERS: usize = 8;
        const EACH: usize = 5_000;
        let queue = queue(64, 32, Duration::from_micros(50));
        let accepted = Arc::new(AtomicUsize::new(0));
        let callers: Vec<_> = (0..CALLERS)
            .map(|caller| {
                let (queue, accepted) = (Arc::clone(&queue), Arc::clone(&accepted));
                thread::spawn(move || {
                    for n in 0..EACH {
                        match queue.enqueue(
                            Record::Whole(caller * EACH + n),
                            Haste::Wake,
                            Some(Instant::now() + LONG),
                        ) {
                            Ok(()) => accepted.fetch_add(1, Ordering::Relaxed),
                            Err(refused) => {
                                assert_eq!(refused, Refused::NotRunning);
                                return n;
                            }
                        };
                    }
                    EACH
                })
            })
            .collect();
        let mut drained = Vec::new();
        while drained.len() < CALLERS * EACH / 2 {
            drained.extend(numbers(&queue.drain(100, LONG)));
        }
        queue.close();
        loop {
            let rest = queue.drain(100, LONG);
            if rest.is_empty() {
                break;
            }
            drained.extend(numbers(&rest));
        }
        for (caller, thread) in callers.into_iter().enumerate() {
            let own: Vec<_> = drained
                .iter()
                .filter(|n| **n / EACH == caller)
                .map(|n| n % EACH)
                .collect();
            assert_eq!(own, (0..thread.join().unwrap()).collect::<Vec<_>>());
        }
        assert_eq!(drained.len(), accepted.load(Ordering::Relaxed));
        assert_eq!(queue.progress().accepted, drained.len() as u64);
    }
}
