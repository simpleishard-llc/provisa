// The one place a source's connections are lent: to the Python driver, to the raw passthrough and
// to the compiled listener, so the pool's size bounds them together. psycopg's pool opens,
// configures, ages and closes connections; this holds the ones it has handed over while no request
// uses them, and lends them in the order they are asked for.

use std::collections::VecDeque;
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::task::{Context, Poll, Waker};
use std::time::{Duration, Instant};

use crate::{After, Lent};

/// What a borrower gets.
#[derive(Debug)]
pub enum Grant<O> {
    Lent(Lent<O>),
    /// The right to take one from psycopg's pool, which has or can open one. The borrower then
    /// holds a place: it ends with `returned`, whether or not it got a connection.
    Open,
}

/// Why there is no connection.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refused {
    /// Every connection stayed out for as long as the borrower could wait.
    NoConnection,
    Closed,
}

struct Waiter<O> {
    grant: Mutex<Option<Result<Grant<O>, Refused>>>,
    given: Condvar,
    /// Whom to wake instead, when an event loop waits.
    waker: Mutex<Option<Waker>>,
}

impl<O> Waiter<O> {
    fn new() -> Arc<Self> {
        Arc::new(Self { grant: Mutex::new(None), given: Condvar::new(), waker: Mutex::new(None) })
    }
}

/// An event loop's place among the waiters. It ends with `Lender::leave`.
pub struct Place<O>(Arc<Waiter<O>>);

struct Idle<O> {
    lent: Lent<O>,
    since: Instant,
}

struct State<O> {
    /// The one returned last at the end: it is lent first, so the ones a quiet source does not
    /// need stay idle and go back to psycopg's pool.
    idle: Vec<Idle<O>>,
    waiting: VecDeque<Arc<Waiter<O>>>,
    /// Connections checked out of psycopg's pool, idle here or lent, and places to take one.
    held: usize,
    closed: bool,
}

pub struct Lender<O> {
    max: usize,
    min: usize,
    state: Mutex<State<O>>,
}

fn locked<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

impl<O> Lender<O> {
    /// For a psycopg pool of `min` to `max` connections.
    pub fn new(min: usize, max: usize) -> Self {
        let state = State { idle: Vec::new(), waiting: VecDeque::new(), held: 0, closed: false };
        Self { max, min, state: Mutex::new(state) }
    }

    /// A connection, or the right to take one, at once; None when every one is out.
    pub fn lend(&self) -> Result<Option<Grant<O>>, Refused> {
        Self::at_once(&mut locked(&self.state), self.max)
    }

    fn at_once(state: &mut State<O>, max: usize) -> Result<Option<Grant<O>>, Refused> {
        if state.closed {
            return Err(Refused::Closed);
        }
        if let Some(idle) = state.idle.pop() {
            return Ok(Some(Grant::Lent(idle.lent)));
        }
        if state.held < max {
            state.held += 1;
            return Ok(Some(Grant::Open));
        }
        Ok(None)
    }

    /// As `lend`, waiting at most `timeout` in arrival order.
    pub fn wait(&self, timeout: Duration) -> Result<Grant<O>, Refused> {
        let until = Instant::now() + timeout;
        let waiter = {
            let mut state = locked(&self.state);
            if let Some(grant) = Self::at_once(&mut state, self.max)? {
                return Ok(grant);
            }
            let waiter = Waiter::new();
            state.waiting.push_back(waiter.clone());
            waiter
        };
        let mut grant = locked(&waiter.grant);
        loop {
            if let Some(grant) = grant.take() {
                return grant;
            }
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() {
                break;
            }
            grant = waiter.given.wait_timeout(grant, left).unwrap_or_else(PoisonError::into_inner).0;
        }
        drop(grant);
        // Whoever grants takes the waiter off the queue first, so it is there or it has its grant.
        let mut state = locked(&self.state);
        match state.waiting.iter().position(|w| Arc::ptr_eq(w, &waiter)) {
            Some(at) => {
                state.waiting.remove(at);
                Err(Refused::NoConnection)
            }
            None => {
                let given = locked(&waiter.grant).take();
                given.unwrap_or(Err(Refused::NoConnection))
            }
        }
    }

    /// Whether it lends no more.
    pub fn closed(&self) -> bool {
        locked(&self.state).closed
    }

    /// As `lend`, or a place among the waiters when every one is out.
    pub fn line_up(&self) -> Result<Result<Grant<O>, Place<O>>, Refused> {
        let mut state = locked(&self.state);
        if let Some(grant) = Self::at_once(&mut state, self.max)? {
            return Ok(Ok(grant));
        }
        let waiter = Waiter::new();
        state.waiting.push_back(waiter.clone());
        Ok(Err(Place(waiter)))
    }

    /// What `place` was given, once.
    pub fn poll(&self, place: &Place<O>, cx: &mut Context<'_>) -> Poll<Result<Grant<O>, Refused>> {
        // The waker first: a grant made after it was looked for wakes it.
        *locked(&place.0.waker) = Some(cx.waker().clone());
        locked(&place.0.grant).take().map_or(Poll::Pending, Poll::Ready)
    }

    /// Gives up `place`. A grant it was given and did not take is the caller's to give back.
    pub fn leave(&self, place: &Place<O>) -> Option<Grant<O>> {
        locked(&self.state).waiting.retain(|w| !Arc::ptr_eq(w, &place.0));
        locked(&place.0.grant).take()?.ok()
    }

    fn give(waiter: &Waiter<O>, grant: Result<Grant<O>, Refused>) {
        *locked(&waiter.grant) = Some(grant);
        waiter.given.notify_one();
        if let Some(waker) = locked(&waiter.waker).take() {
            waker.wake();
        }
    }

    /// Takes back a connection after its exchange. One that may not be lent again (`Discard`, past
    /// its lifetime, or the lender closed) comes back: the caller gives it to psycopg's pool, which
    /// closes it, and then says so with `returned`.
    pub fn give_back(&self, lent: Lent<O>, after: After) -> Option<Lent<O>> {
        let now = Instant::now();
        let mut state = locked(&self.state);
        if state.closed || after == After::Discard || lent.expires <= now {
            return Some(lent);
        }
        match state.waiting.pop_front() {
            Some(waiter) => Self::give(&waiter, Ok(Grant::Lent(lent))),
            None => state.idle.push(Idle { lent, since: now }),
        }
        None
    }

    /// A connection went back to psycopg's pool, or none was got for an `Open`: its place is free.
    pub fn returned(&self) {
        let mut state = locked(&self.state);
        match state.waiting.pop_front() {
            Some(waiter) => Self::give(&waiter, Ok(Grant::Open)),
            None => state.held -= 1,
        }
    }

    /// The connections past the pool's smallest size that have been idle for `max_idle`: the
    /// caller gives each to psycopg's pool, which closes what it does not need, and says so with
    /// `returned`.
    pub fn surplus(&self, max_idle: Duration) -> Vec<Lent<O>> {
        let now = Instant::now();
        let mut state = locked(&self.state);
        let spare = state.held.saturating_sub(self.min);
        let old = state.idle.iter().take_while(|i| now.duration_since(i.since) >= max_idle).count();
        state.idle.drain(..spare.min(old)).map(|i| i.lent).collect()
    }

    /// Whether it holds more connections than the pool's smallest size.
    pub fn above_min(&self) -> bool {
        locked(&self.state).held > self.min
    }

    /// Lends nothing more; every waiter is refused. Gives the idle connections for the caller to
    /// return to psycopg's pool; the lent ones come back through `give_back`.
    pub fn close(&self) -> Vec<Lent<O>> {
        let mut state = locked(&self.state);
        state.closed = true;
        for waiter in state.waiting.drain(..) {
            Self::give(&waiter, Err(Refused::Closed));
        }
        state.idle.drain(..).map(|i| i.lent).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::thread;

    fn lent(owner: u32) -> Lent<u32> {
        Lent { owner, expires: Instant::now() + Duration::from_secs(60) }
    }

    fn opened(lender: &Lender<u32>) -> bool {
        matches!(lender.lend(), Ok(Some(Grant::Open)))
    }

    fn got(grant: Result<Option<Grant<u32>>, Refused>) -> u32 {
        match grant {
            Ok(Some(Grant::Lent(l))) => l.owner,
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn the_pools_size_bounds_every_borrower() {
        let lender = Lender::new(1, 2);
        assert!(opened(&lender) && opened(&lender));
        assert!(matches!(lender.lend(), Ok(None)));
        assert!(matches!(lender.wait(Duration::from_millis(10)), Err(Refused::NoConnection)));
        assert!(lender.give_back(lent(1), After::Keep).is_none());
        assert_eq!(got(lender.lend()), 1);
    }

    #[test]
    fn waiters_are_served_in_the_order_they_came() {
        let lender = Arc::new(Lender::new(1, 1));
        assert!(opened(&lender));
        let (tx, rx) = std::sync::mpsc::channel();
        let mut threads = Vec::new();
        for n in 0..3 {
            let (l, tx) = (lender.clone(), tx.clone());
            threads.push(thread::spawn(move || {
                let Ok(Grant::Lent(got)) = l.wait(Duration::from_secs(10)) else { panic!() };
                tx.send(n).unwrap();
                assert!(l.give_back(got, After::Keep).is_none());
            }));
            while locked(&lender.state).waiting.len() <= n {
                thread::yield_now();
            }
        }
        assert!(lender.give_back(lent(7), After::Keep).is_none());
        threads.into_iter().for_each(|t| t.join().unwrap());
        assert_eq!(rx.try_iter().collect::<Vec<_>>(), [0, 1, 2]);
    }

    #[test]
    fn a_discarded_connections_place_goes_to_the_next_waiter() {
        let lender = Arc::new(Lender::new(1, 1));
        assert!(opened(&lender));
        let l = lender.clone();
        let waits = thread::spawn(move || matches!(l.wait(Duration::from_secs(10)), Ok(Grant::Open)));
        while locked(&lender.state).waiting.is_empty() {
            thread::yield_now();
        }
        assert!(lender.give_back(lent(1), After::Discard).is_some());
        assert!(!waits.is_finished());
        lender.returned();
        assert!(waits.join().unwrap());
    }

    #[test]
    fn a_connection_past_its_lifetime_is_not_lent_again() {
        let lender = Lender::new(1, 1);
        assert!(opened(&lender));
        let old = Lent { expires: Instant::now(), ..lent(1) };
        assert!(lender.give_back(old, After::Keep).is_some());
        lender.returned();
        assert!(opened(&lender));
    }

    #[test]
    fn what_stays_idle_past_the_smallest_size_goes_back() {
        let lender = Lender::new(1, 3);
        (0..3).for_each(|_| assert!(opened(&lender)));
        (0..3).for_each(|n| assert!(lender.give_back(lent(n), After::Keep).is_none()));
        assert!(lender.above_min());
        assert!(lender.surplus(Duration::from_secs(60)).is_empty());
        let spare: Vec<_> = lender.surplus(Duration::ZERO).into_iter().map(|l| l.owner).collect();
        assert_eq!(spare, [0, 1]);
        spare.iter().for_each(|_| lender.returned());
        assert!(!lender.above_min());
        assert_eq!(got(lender.lend()), 2);
    }

    #[test]
    fn a_closed_lender_refuses_its_waiters_and_takes_nothing_in() {
        let lender = Arc::new(Lender::new(1, 1));
        assert!(opened(&lender));
        let l = lender.clone();
        let waits = thread::spawn(move || matches!(l.wait(Duration::from_secs(10)), Err(Refused::Closed)));
        while locked(&lender.state).waiting.is_empty() {
            thread::yield_now();
        }
        assert!(lender.close().is_empty());
        assert!(waits.join().unwrap());
        assert!(lender.give_back(lent(1), After::Keep).is_some());
        assert_eq!(lender.lend().err(), Some(Refused::Closed));
    }

    #[test]
    fn an_event_loop_waits_in_the_same_line() {
        struct Woken(std::sync::atomic::AtomicBool);
        impl std::task::Wake for Woken {
            fn wake(self: Arc<Self>) {
                self.0.store(true, std::sync::atomic::Ordering::SeqCst);
            }
        }
        let woken = Arc::new(Woken(false.into()));
        let waker = Waker::from(woken.clone());
        let cx = &mut Context::from_waker(&waker);
        let lender = Lender::new(1, 1);
        assert!(opened(&lender));
        let (Ok(Err(first)), Ok(Err(second))) = (lender.line_up(), lender.line_up()) else {
            panic!("both wait");
        };
        assert!(lender.poll(&first, cx).is_pending());
        assert!(lender.give_back(lent(7), After::Keep).is_none());
        assert!(woken.0.load(std::sync::atomic::Ordering::SeqCst));
        // It left without taking what it was given, which goes to the next.
        let Some(Grant::Lent(unused)) = lender.leave(&first) else { panic!("a grant") };
        assert!(lender.give_back(unused, After::Keep).is_none());
        assert!(matches!(lender.poll(&second, cx), Poll::Ready(Ok(Grant::Lent(l))) if l.owner == 7));
        assert!(lender.leave(&second).is_none());
    }
}
