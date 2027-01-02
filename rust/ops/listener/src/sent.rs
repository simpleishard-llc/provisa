// What a client has been sent of what Python wrote for it: Python counts an answer by it (REQ-1174).

use std::sync::{Mutex, MutexGuard, PoisonError};

#[derive(Default)]
struct Tally {
    bytes: u64,
    /// Nothing more will be sent.
    over: bool,
    /// Python is to be told once this many bytes are, or none will be any more.
    ask: Option<u64>,
}

/// One connection's tally: the listener's thread adds to it, Python's reads it.
pub struct Sent {
    /// The connection's, among those of its listener.
    pub number: u64,
    tally: Mutex<Tally>,
}

impl Sent {
    pub fn new(number: u64) -> Self {
        Self { number, tally: Mutex::default() }
    }

    fn tally(&self) -> MutexGuard<'_, Tally> {
        // Nothing that holds the lock can stop half way through a change.
        self.tally.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The client's socket has `n` bytes more; whether Python is to be told.
    #[must_use]
    pub fn add(&self, n: u64) -> bool {
        let mut tally = self.tally();
        tally.bytes += n;
        let bytes = tally.bytes;
        tally.ask.take_if(|ask| *ask <= bytes).is_some()
    }

    /// The connection is over; whether Python is to be told.
    #[must_use]
    pub fn end(&self) -> bool {
        let mut tally = self.tally();
        tally.over = true;
        tally.ask.take().is_some()
    }

    /// The bytes sent so far, and whether no more will be. Python is told later when it is fewer
    /// than `until`; of several asked for, at the fewest.
    pub fn ask(&self, until: u64) -> (u64, bool) {
        let mut tally = self.tally();
        if !tally.over && tally.bytes < until {
            tally.ask = Some(tally.ask.map_or(until, |ask| ask.min(until)));
        }
        (tally.bytes, tally.over)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_is_told_once_when_what_it_asked_for_is_sent() {
        let sent = Sent::new(1);
        assert!(!sent.add(5));
        assert_eq!(sent.ask(5), (5, false));
        assert!(!sent.add(1), "what was there already is not told again");
        assert_eq!(sent.ask(20), (6, false));
        assert_eq!(sent.ask(10), (6, false));
        assert!(!sent.add(3));
        assert!(sent.add(1));
        assert!(!sent.add(50));
        assert!(!sent.end());
    }

    #[test]
    fn python_is_told_when_it_will_not_be_sent() {
        let sent = Sent::new(1);
        sent.ask(10);
        assert!(!sent.add(9));
        assert!(sent.end());
        assert_eq!(sent.ask(10), (9, true));
        assert!(!sent.end());
    }
}
