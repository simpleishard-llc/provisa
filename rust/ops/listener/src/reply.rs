// Where one answer of the Python server ends, so the connection's next request can be read here.

/// The most of a head, or of a chunk's size line, held while it is incomplete. Python writes no
/// longer one, so a longer one ends with the connection.
const MAX_HEAD: usize = 1024 * 1024;

#[derive(Debug, PartialEq, Eq)]
enum At {
    Head,
    /// This many bytes of the body are left.
    Body(u64),
    /// A chunk's size line.
    Size,
    /// This many bytes of the chunk, and its line's end, are left.
    Chunk(u64),
    /// The lines after the last chunk, up to the empty one.
    Trailer,
    /// The answer ends with the connection.
    Close,
    Done,
}

/// One answer, followed as its bytes pass.
pub struct Reply {
    at: At,
    /// A line or a head that has not ended.
    held: Vec<u8>,
    /// The request was a HEAD: its answer's head speaks of a body that is not sent.
    head_only: bool,
    close: bool,
}

impl Reply {
    pub fn new(head_only: bool) -> Self {
        Self { at: At::Head, held: Vec::new(), head_only, close: false }
    }

    /// Whether the connection can carry another request after this answer.
    pub fn leaves_open(&self) -> bool {
        self.at == At::Done && !self.close
    }

    /// Follows `bytes`; true once the answer has ended.
    pub fn follow(&mut self, mut bytes: &[u8]) -> bool {
        while !bytes.is_empty() {
            match self.at {
                At::Head => {
                    let Some(head) = self.until(&mut bytes, b"\r\n\r\n") else { continue };
                    self.at = self.after_head(&head);
                }
                At::Body(left) => {
                    let left = skip(&mut bytes, left);
                    self.at = if left == 0 { At::Done } else { At::Body(left) };
                }
                At::Size => {
                    let Some(line) = self.until(&mut bytes, b"\r\n") else { continue };
                    let size = std::str::from_utf8(&line).ok().and_then(|line| {
                        u64::from_str_radix(line.split(';').next()?.trim(), 16).ok()
                    });
                    self.at = match size {
                        Some(0) => At::Trailer,
                        Some(size) => At::Chunk(size.saturating_add(2)),
                        None => At::Close,
                    };
                }
                At::Chunk(left) => {
                    let left = skip(&mut bytes, left);
                    self.at = if left == 0 { At::Size } else { At::Chunk(left) };
                }
                At::Trailer => {
                    let Some(line) = self.until(&mut bytes, b"\r\n") else { continue };
                    if line.is_empty() {
                        self.at = At::Done;
                    }
                }
                At::Close => return false,
                // Nothing follows an answer Python was asked one request for.
                At::Done => {
                    self.close = true;
                    break;
                }
            }
        }
        self.at == At::Done
    }

    /// What comes before `end`, once it has all come; `bytes` is left after `end`.
    fn until(&mut self, bytes: &mut &[u8], end: &[u8]) -> Option<Vec<u8>> {
        let seen = self.held.len().saturating_sub(end.len() - 1);
        let had = self.held.len();
        self.held.extend_from_slice(bytes);
        let Some(at) = self.held[seen..].windows(end.len()).position(|w| w == end) else {
            *bytes = &[];
            if self.held.len() > MAX_HEAD {
                self.at = At::Close;
                self.held = Vec::new();
            }
            return None;
        };
        let at = seen + at;
        *bytes = &bytes[at + end.len() - had..];
        let mut whole = std::mem::take(&mut self.held);
        whole.truncate(at);
        Some(whole)
    }

    fn after_head(&mut self, head: &[u8]) -> At {
        let Ok(head) = std::str::from_utf8(head).or_else(|e| std::str::from_utf8(&head[..e.valid_up_to()])) else {
            return At::Close;
        };
        let mut lines = head.split("\r\n");
        let mut first = lines.next().unwrap_or_default().splitn(3, ' ');
        let version = first.next();
        let Some(status) = first.next().and_then(|s| s.parse::<u16>().ok()) else { return At::Close };
        let (mut length, mut chunked) = (None, false);
        for (name, value) in lines.filter_map(|line| line.split_once(':')) {
            let value = value.trim();
            if name.eq_ignore_ascii_case("content-length") {
                length = value.parse::<u64>().ok();
            } else if name.eq_ignore_ascii_case("transfer-encoding") {
                chunked = value.eq_ignore_ascii_case("chunked");
            } else if name.eq_ignore_ascii_case("connection") && value.eq_ignore_ascii_case("close") {
                self.close = true;
            }
        }
        match (status, length) {
            (101, _) => At::Close,
            // Said before the answer itself.
            (100..=199, _) => At::Head,
            _ if version != Some("HTTP/1.1") => At::Close,
            (204 | 304, _) => At::Done,
            _ if self.head_only => At::Done,
            _ if chunked => At::Size,
            (_, Some(0)) => At::Done,
            (_, Some(length)) => At::Body(length),
            (_, None) => At::Close,
        }
    }
}

fn skip(bytes: &mut &[u8], left: u64) -> u64 {
    let n = bytes.len().min(usize::try_from(left).unwrap_or(usize::MAX));
    *bytes = &bytes[n..];
    left - n as u64
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Whether the answer ended, and left the connection open, however it was cut.
    fn followed(answer: &str, head_only: bool) -> (bool, bool) {
        let whole = {
            let mut reply = Reply::new(head_only);
            (reply.follow(answer.as_bytes()), reply.leaves_open())
        };
        for size in 1..answer.len().min(9) {
            let mut reply = Reply::new(head_only);
            let mut ended = false;
            let mut pieces = answer.as_bytes().chunks(size).peekable();
            while let Some(piece) = pieces.next() {
                ended = reply.follow(piece);
                assert!(!ended || pieces.peek().is_none(), "ended early in pieces of {size}");
            }
            assert_eq!((ended, reply.leaves_open()), whole, "in pieces of {size}");
        }
        whole
    }

    #[test]
    fn an_answer_ends_where_its_framing_says() {
        for (answer, head_only) in [
            ("HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhello", false),
            ("HTTP/1.1 200 OK\r\ncontent-length: 0\r\n\r\n", false),
            ("HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n5\r\nhello\r\nb\r\n\r\n0\r\n\r\n1234\r\n0\r\n\r\n", false),
            ("HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n0\r\na: b\r\n\r\n", false),
            ("HTTP/1.1 204 No Content\r\n\r\n", false),
            ("HTTP/1.1 304 Not Modified\r\ncontent-length: 9\r\n\r\n", false),
            ("HTTP/1.1 200 OK\r\ncontent-length: 9\r\n\r\n", true),
            ("HTTP/1.1 103 Early Hints\r\na: b\r\n\r\nHTTP/1.1 200 OK\r\ncontent-length: 1\r\n\r\nx", false),
        ] {
            assert_eq!(followed(answer, head_only), (true, true), "{answer}");
        }
    }

    #[test]
    fn an_answer_that_closes_ends_the_connection() {
        let closing = "HTTP/1.1 200 OK\r\nconnection: close\r\ncontent-length: 1\r\n\r\nx";
        assert_eq!(followed(closing, false), (true, false));
        assert_eq!(followed("HTTP/1.1 200 OK\r\n\r\nuntil the end", false), (false, false));
        assert_eq!(followed("HTTP/1.1 101 Switching\r\n\r\nraw", false), (false, false));
    }
}
