// The frames of an answer over HTTP/1.1, as uvicorn writes them: its head, and its document in
// chunks (REQ-2399), or whole behind its length when its headers state one. When each part goes is the core's (core/out.rs).

use std::cell::Cell;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use crate::core::replicas::civil;
use crate::core::Frame;
use crate::front::{Answers, Front, Piece};

/// An answer's frames.
pub struct Http<'a> {
    front: &'a Front,
    answers: &'a Answers,
    origin: Option<&'a str>,
    close: bool,
    /// How old the response cache's answer is, in seconds, when it gave this one.
    pub cache_age: Option<u64>,
    /// What the answer says of itself, as its header has it; None when it says nothing. The
    /// response cache's says nothing.
    pub warned: Option<String>,
}

impl<'a> Http<'a> {
    pub fn new(front: &'a Front, answers: &'a Answers, origin: Option<&'a str>, close: bool) -> Self {
        Self { front, answers, origin, close, cache_age: None, warned: None }
    }

    /// The headers this answer has, after its Date.
    fn headers(&self) -> &'a [Piece] {
        let answers = self.answers;
        let written = match (self.cache_age, &self.warned) {
            (Some(_), _) => answers.hit.as_ref().expect("a front that keeps cached answers has their headers"),
            (None, Some(_)) => &answers.warned,
            (None, None) => &answers.headers,
        };
        if self.origin.is_some() { &written.to_origin } else { &written.own }
    }

    /// Whether the document goes whole behind its length: nothing of it is sent before its end.
    fn is_whole(&self) -> bool {
        self.headers().contains(&Piece::Length)
    }

    /// The answer's head as uvicorn writes it, of a document of `length` bytes when it says so.
    fn write_head(&self, length: Option<usize>, out: &mut Vec<u8>) {
        out.extend_from_slice(b"HTTP/1.1 200 OK\r\n");
        if self.front.dated {
            out.extend_from_slice(b"date: ");
            out.extend_from_slice(&date());
            out.extend_from_slice(b"\r\n");
        }
        for piece in self.headers() {
            match piece {
                Piece::Text(text) => out.extend_from_slice(text),
                Piece::Length => out.extend_from_slice(length.unwrap_or_default().to_string().as_bytes()),
                Piece::Age => out.extend_from_slice(self.cache_age.unwrap_or_default().to_string().as_bytes()),
                Piece::Warned => out.extend_from_slice(self.warned.as_deref().unwrap_or_default().as_bytes()),
                Piece::Origin => out.extend_from_slice(self.origin.unwrap_or_default().as_bytes()),
            }
        }
        if self.close {
            out.extend_from_slice(b"connection: close\r\n");
        }
        if length.is_none() {
            out.extend_from_slice(b"transfer-encoding: chunked\r\n");
        }
        out.extend_from_slice(b"\r\n");
    }
}

/// An answer on its way to an HTTP client.
pub type Sending<'a> = crate::core::Out<Http<'a>>;

impl Frame for Http<'_> {
    fn part(&self, text: &[u8], out: &mut Vec<u8>) {
        if self.is_whole() {
            self.write_head(Some(text.len()), out);
            out.extend_from_slice(text);
            return;
        }
        out.extend_from_slice(format!("{:x}\r\n", text.len()).as_bytes());
        out.extend_from_slice(text);
        out.extend_from_slice(b"\r\n");
    }

    fn end(&self, out: &mut Vec<u8>) {
        if !self.is_whole() {
            out.extend_from_slice(b"0\r\n\r\n");
        }
    }

    /// Written with the document when that goes whole: only then is its length known.
    fn head(&self, out: &mut Vec<u8>) {
        if !self.is_whole() {
            self.write_head(None, out);
        }
    }
}

/// `warnings`, each as `extensions.warnings` holds it, as a header has them: one line of ASCII
/// (`statement_warnings.header_value`).
pub fn warned(warnings: &[Arc<str>]) -> Option<String> {
    if warnings.is_empty() {
        return None;
    }
    let mut value = String::from("[");
    for c in warnings.join(",").chars() {
        match c {
            ' '..='~' => value.push(c),
            _ => c.encode_utf16(&mut [0; 2]).iter().for_each(|unit| value.push_str(&format!("\\u{unit:04x}"))),
        }
    }
    value.push(']');
    Some(value)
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
    let (year, month, day) = civil(days);
    let text = format!(
        "{}, {day:02} {} {year:04} {:02}:{:02}:{:02} GMT",
        DAYS[(days % 7) as usize],
        MONTHS[month as usize - 1],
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

    #[test]
    fn a_header_holds_the_warnings_in_ascii() {
        assert_eq!(warned(&[]), None);
        let said = ["{\"table\":\"caf\u{e9} \u{1f600}\\n\"}".into(), "{}".into()];
        assert_eq!(warned(&said).unwrap(), r#"[{"table":"caf\u00e9 \ud83d\ude00\n"},{}]"#);
    }
}
