// An answer on its way to the client: written whole at once when it is small, and otherwise in
// chunks as its rows are (REQ-2399).

use std::cell::Cell;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use ops_pgexec::Cancelled;

use crate::front::Front;
use crate::run::{Client, Limits};

/// What is held of an answer before it is sent, when its rows have not said so first: past it a
/// failure is the answer's, not the request's.
const HELD: usize = 64 * 1024 * 1024;
/// The least sent at a time of an answer on its way.
const CHUNK: usize = 64 * 1024;

/// An answer and how much of it the client has.
pub struct Sending<'a> {
    front: &'a Front,
    origin: Option<&'a str>,
    close: bool,
    /// What is written of the document and not yet sent.
    pub text: Vec<u8>,
    /// Whether the head and a part of the document have been sent.
    pub begun: bool,
    /// How old the response cache's answer is, in seconds, when it gave this one.
    pub cache_age: Option<u64>,
    /// How long the client has taken to be sent what it has.
    pub took: Duration,
    sent: u64,
}

impl<'a> Sending<'a> {
    pub fn new(front: &'a Front, origin: Option<&'a str>, close: bool) -> Self {
        Self { front, origin, close, text: Vec::new(), begun: false, cache_age: None, took: Duration::ZERO, sent: 0 }
    }

    /// The document's bytes the client has been sent.
    pub fn sent(&self) -> u64 {
        self.sent
    }

    /// The document's bytes, sent or not.
    pub fn document(&self) -> u64 {
        self.sent + self.text.len() as u64
    }

    /// `may_begin`: what is written can no longer be taken back.
    pub fn is_due(&self, may_begin: bool) -> bool {
        self.text.len() >= if self.begun || may_begin { CHUNK } else { HELD }
    }

    /// Sends what is written so far.
    pub async fn send<C: Client>(&mut self, limits: &mut Limits<'_, C>) -> Result<(), Cancelled> {
        let mut out = Vec::with_capacity(self.text.len() + if self.begun { 32 } else { 512 });
        if !self.begun {
            self.begun = true;
            self.head(&mut out);
        }
        out.extend_from_slice(format!("{:x}\r\n", self.text.len()).as_bytes());
        out.extend_from_slice(&self.text);
        out.extend_from_slice(b"\r\n");
        self.sent += self.text.len() as u64;
        self.text.clear();
        let begun = Instant::now();
        let sent = limits.send(&out).await;
        self.took += begun.elapsed();
        sent
    }

    /// What is left to send, which ends the answer. One chunk when it is all of it, since Python
    /// sends the same document in chunks.
    pub fn rest(self) -> Vec<u8> {
        let mut out = Vec::with_capacity(self.text.len() + 512);
        if !self.begun {
            self.head(&mut out);
        }
        if !self.text.is_empty() {
            out.extend_from_slice(format!("{:x}\r\n", self.text.len()).as_bytes());
            out.extend_from_slice(&self.text);
            out.extend_from_slice(b"\r\n");
        }
        out.extend_from_slice(b"0\r\n\r\n");
        out
    }

    /// The answer's head as uvicorn writes it.
    fn head(&self, out: &mut Vec<u8>) {
        let front = self.front;
        out.extend_from_slice(b"HTTP/1.1 200 OK\r\n");
        if front.dated {
            out.extend_from_slice(b"date: ");
            out.extend_from_slice(&date());
            out.extend_from_slice(b"\r\n");
        }
        let age = self.cache_age.map(|age| age.to_string());
        let headers: &[&[u8]] = match (self.origin, &age) {
            (None, None) => &[&front.headers],
            (Some(origin), None) => &[&front.origin_headers.0, origin.as_bytes(), &front.origin_headers.1],
            (None, Some(age)) => {
                let [before, after] = &front.hit_headers.own;
                &[before, age.as_bytes(), after]
            }
            (Some(origin), Some(age)) => {
                let [before, between, after] = &front.hit_headers.to_origin;
                &[before, age.as_bytes(), between, origin.as_bytes(), after]
            }
        };
        out.extend_from_slice(&headers.concat());
        if self.close {
            out.extend_from_slice(b"connection: close\r\n");
        }
        out.extend_from_slice(b"transfer-encoding: chunked\r\n\r\n");
    }
}

/// Now, as a Date header has it, written once a second.
fn date() -> [u8; 29] {
    thread_local!(static WRITTEN: Cell<(u64, [u8; 29])> = const { Cell::new((u64::MAX, [0; 29])) });
    let now = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs());
    WRITTEN.with(|held| {
        if held.get().0 != now {
            held.set((now, date_of(now)));
        }
        held.get().1
    })
}

fn date_of(seconds: u64) -> [u8; 29] {
    const DAYS: [&str; 7] = ["Thu", "Fri", "Sat", "Sun", "Mon", "Tue", "Wed"];
    const MONTHS: [&str; 12] = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    let (days, clock) = (seconds / 86_400, seconds % 86_400);
    // The civil date of a day number, by years that begin in March (Howard Hinnant's algorithm).
    let z = days + 719_468;
    let (era, of_era) = (z / 146_097, z % 146_097);
    let year_of_era = (of_era - of_era / 1460 + of_era / 36_524 - of_era / 146_096) / 365;
    let day_of_year = of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let m = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * m + 2) / 5 + 1;
    let month = (m + 2) % 12;
    let year = year_of_era + era * 400 + u64::from(month < 2);
    let text = format!(
        "{}, {day:02} {} {year:04} {:02}:{:02}:{:02} GMT",
        DAYS[(days % 7) as usize],
        MONTHS[month as usize],
        clock / 3600,
        clock / 60 % 60,
        clock % 60
    );
    text.as_bytes().try_into().expect("a date is 29 bytes")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_date_is_written_as_http_has_it() {
        for (at, text) in [
            (0, "Thu, 01 Jan 1970 00:00:00 GMT"),
            (784_111_777, "Sun, 06 Nov 1994 08:49:37 GMT"),
            (1_709_210_096, "Thu, 29 Feb 2024 12:34:56 GMT"),
            (1_798_761_599, "Thu, 31 Dec 2026 23:59:59 GMT"),
        ] {
            assert_eq!(std::str::from_utf8(&date_of(at)).unwrap(), text);
        }
    }
}
