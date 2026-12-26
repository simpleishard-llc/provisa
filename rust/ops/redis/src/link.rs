// One connection's bytes, as Redis's protocol writes them (RESP2, and RESP3's null).

use std::io::{Error, ErrorKind, Result};

use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};

/// The least asked of the socket at a time for anything but an element's own bytes.
const READ: usize = 16 * 1024;
/// Longer than any status, error or count.
const MAX_LINE: usize = 4096;

pub trait Stream: AsyncRead + AsyncWrite + Send + Unpin {}
impl<T: AsyncRead + AsyncWrite + Send + Unpin> Stream for T {}

/// A connection. Any error, or a call dropped before it ends, leaves it fit for nothing more.
pub struct Link {
    stream: Box<dyn Stream>,
    /// What was read and not yet taken, from `at` on.
    held: Vec<u8>,
    at: usize,
    /// How much of the element being read is still to come.
    left: u64,
}

fn unexpected(what: &str, line: &[u8]) -> Error {
    let said = String::from_utf8_lossy(&line[..line.len().min(200)]).into_owned();
    Error::new(ErrorKind::InvalidData, format!("Redis answered {what} with {said:?}"))
}

fn command(out: &mut Vec<u8>, words: &[&[u8]]) {
    out.extend_from_slice(format!("*{}\r\n", words.len()).as_bytes());
    for word in words {
        out.extend_from_slice(format!("${}\r\n", word.len()).as_bytes());
        out.extend_from_slice(word);
        out.extend_from_slice(b"\r\n");
    }
}

impl Link {
    pub fn new(stream: Box<dyn Stream>) -> Self {
        Self { stream, held: Vec::new(), at: 0, left: 0 }
    }

    /// Signs in and selects the database, when there is anything to say.
    pub(crate) async fn begin(&mut self, commands: &[Vec<&[u8]>]) -> Result<()> {
        let mut out = Vec::new();
        for words in commands {
            command(&mut out, words);
        }
        self.stream.write_all(&out).await?;
        self.stream.flush().await?;
        for words in commands {
            self.status(&String::from_utf8_lossy(words[0]), "OK").await?;
        }
        Ok(())
    }

    /// The values of `keys`, read at one instant: None for one it does not hold.
    pub async fn values(&mut self, keys: &[&str]) -> Result<Vec<Option<Vec<u8>>>> {
        let mut words = vec![&b"MGET"[..]];
        words.extend(keys.iter().map(|key| key.as_bytes()));
        let mut out = Vec::new();
        command(&mut out, &words);
        self.stream.write_all(&out).await?;
        self.stream.flush().await?;
        if self.count("MGET").await? != keys.len() as u64 {
            return Err(Error::new(ErrorKind::InvalidData, "Redis answered MGET with another number of values"));
        }
        let mut values = Vec::with_capacity(keys.len());
        for _ in keys {
            values.push(self.value().await?);
        }
        Ok(values)
    }

    /// The values of `key` and of `field` of the hash `hash`, read at one instant while `held` is
    /// there. None for one it does not hold, and for both without `held`.
    pub async fn beside(
        &mut self,
        held: &str,
        key: &str,
        (hash, field): (&str, &str),
    ) -> Result<(Option<Vec<u8>>, Option<Vec<u8>>)> {
        let mut out = Vec::new();
        command(&mut out, &[b"MULTI"]);
        command(&mut out, &[b"EXISTS", held.as_bytes()]);
        command(&mut out, &[b"GET", key.as_bytes()]);
        command(&mut out, &[b"HGET", hash.as_bytes(), field.as_bytes()]);
        command(&mut out, &[b"EXEC"]);
        self.stream.write_all(&out).await?;
        self.stream.flush().await?;
        self.status("MULTI", "OK").await?;
        for _ in 0..3 {
            self.status("a queued command", "QUEUED").await?;
        }
        self.count("EXEC").await?;
        let there = match &*self.line().await? {
            b":1" => true,
            b":0" => false,
            line => return Err(unexpected("EXISTS", line)),
        };
        let values = (self.value().await?, self.value().await?);
        Ok(if there { values } else { (None, None) })
    }

    async fn value(&mut self) -> Result<Option<Vec<u8>>> {
        let Some(length) = self.element().await? else { return Ok(None) };
        let mut value = Vec::with_capacity(usize::try_from(length).map_err(Error::other)?);
        while self.some(usize::MAX, &mut value).await? {}
        Ok(Some(value))
    }

    /// Asks for `lists` whole, as they all stand at one instant, and gives the length of each.
    /// Redis holds what it answers from then on: nothing that happens to a list meanwhile is seen.
    /// Their elements follow, list after list: `list`, then `element` and `some` for each.
    pub async fn lists(&mut self, lists: &[&str]) -> Result<Vec<u64>> {
        let mut out = Vec::new();
        command(&mut out, &[b"MULTI"]);
        for key in lists {
            command(&mut out, &[b"LLEN", key.as_bytes()]);
        }
        for key in lists {
            command(&mut out, &[b"LRANGE", key.as_bytes(), b"0", b"-1"]);
        }
        command(&mut out, &[b"EXEC"]);
        self.stream.write_all(&out).await?;
        self.stream.flush().await?;
        self.status("MULTI", "OK").await?;
        for _ in 0..lists.len() * 2 {
            self.status("a queued command", "QUEUED").await?;
        }
        self.count("EXEC").await?;
        let mut lengths = Vec::with_capacity(lists.len());
        for _ in lists {
            let line = self.line().await?;
            let length = line.strip_prefix(b":").and_then(number).ok_or_else(|| unexpected("LLEN", &line))?;
            lengths.push(length);
        }
        Ok(lengths)
    }

    /// How many elements the next list has.
    pub async fn list(&mut self) -> Result<u64> {
        self.count("LRANGE").await
    }

    /// The length of the next element, whose bytes `some` gives; None for a null.
    pub async fn element(&mut self) -> Result<Option<u64>> {
        let line = self.line().await?;
        match line.first() {
            Some(b'$') if line == b"$-1" => Ok(None),
            Some(b'_') => Ok(None),
            Some(b'$') => {
                self.left = number(&line[1..]).ok_or_else(|| unexpected("an element", &line))?;
                if self.left == 0 {
                    self.end().await?;
                }
                Ok(Some(self.left))
            }
            _ => Err(unexpected("an element", &line)),
        }
    }

    /// Adds to `out` what has arrived of the element, at most `most` bytes of it. False when there
    /// is no more of it.
    pub async fn some(&mut self, most: usize, out: &mut Vec<u8>) -> Result<bool> {
        if self.left == 0 {
            return Ok(false);
        }
        let most = usize::try_from(self.left).unwrap_or(usize::MAX).min(most);
        let held = self.held.len() - self.at;
        let took = if held > 0 {
            let took = held.min(most);
            out.extend_from_slice(&self.held[self.at..self.at + took]);
            self.at += took;
            took
        } else {
            // Straight into `out`: an element may be megabytes.
            let before = out.len();
            let took = (&mut self.stream).take(most as u64).read_buf(out).await?;
            debug_assert_eq!(out.len(), before + took);
            took
        };
        if took == 0 {
            return Err(ErrorKind::UnexpectedEof.into());
        }
        self.left -= took as u64;
        if self.left == 0 {
            self.end().await?;
        }
        Ok(true)
    }

    /// Whether everything asked for has been read.
    pub(crate) fn idle(&self) -> bool {
        self.left == 0 && self.at == self.held.len()
    }

    /// What follows an element's last byte.
    async fn end(&mut self) -> Result<()> {
        let line = self.line().await?;
        line.is_empty().then_some(()).ok_or_else(|| unexpected("an element's end", &line))
    }

    async fn status(&mut self, what: &str, expected: &str) -> Result<()> {
        let line = self.line().await?;
        (line.strip_prefix(b"+") == Some(expected.as_bytes())).then_some(()).ok_or_else(|| unexpected(what, &line))
    }

    async fn count(&mut self, what: &str) -> Result<u64> {
        let line = self.line().await?;
        line.strip_prefix(b"*").and_then(number).ok_or_else(|| unexpected(what, &line))
    }

    async fn line(&mut self) -> Result<Vec<u8>> {
        let mut looked = 0;
        loop {
            let held = &self.held[self.at..];
            if let Some(end) = held[looked..].windows(2).position(|w| w == b"\r\n") {
                let line = held[..looked + end].to_vec();
                self.at += line.len() + 2;
                return Ok(line);
            }
            if held.len() > MAX_LINE {
                return Err(unexpected("a line", held));
            }
            looked = held.len().saturating_sub(1);
            self.held.drain(..self.at);
            self.at = 0;
            self.held.reserve(READ);
            if self.stream.read_buf(&mut self.held).await? == 0 {
                return Err(ErrorKind::UnexpectedEof.into());
            }
        }
    }
}

fn number(digits: &[u8]) -> Option<u64> {
    std::str::from_utf8(digits).ok()?.parse().ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{duplex, DuplexStream};

    fn run<F: std::future::Future>(f: F) -> F::Output {
        tokio::runtime::Builder::new_current_thread().enable_all().build().unwrap().block_on(f)
    }

    /// A link whose other end has answered `answer`, a few bytes at a time.
    fn answered(answer: &'static [u8]) -> (Link, DuplexStream) {
        let (mine, theirs) = duplex(1 << 16);
        let (slow, mut feeding) = duplex(3);
        let (read, _) = tokio::io::split(slow);
        let (_, write) = tokio::io::split(mine);
        tokio::spawn(async move {
            // Dropped early by a test that read enough.
            let _ = feeding.write_all(answer).await;
        });
        (Link::new(Box::new(tokio::io::join(read, write))), theirs)
    }

    #[test]
    fn values_are_read_with_those_it_does_not_hold() {
        run(async {
            let (mut link, mut theirs) = answered(b"*3\r\n$4\r\na\r\nb\r\n$-1\r\n$0\r\n\r\n+rest\r\n");
            let values = link.values(&["k", "gone", "empty"]).await.unwrap();
            assert_eq!(values, [Some(b"a\r\nb".to_vec()), None, Some(Vec::new())]);
            let mut asked = vec![0; 42];
            theirs.read_exact(&mut asked).await.unwrap();
            assert_eq!(asked, b"*4\r\n$4\r\nMGET\r\n$1\r\nk\r\n$4\r\ngone\r\n$5\r\nempty\r\n");
        });
    }

    #[test]
    fn lists_are_read_as_they_stood_at_one_instant() {
        run(async {
            let answer = b"+OK\r\n+QUEUED\r\n+QUEUED\r\n+QUEUED\r\n+QUEUED\r\n\
                *4\r\n:2\r\n:0\r\n*2\r\n$12\r\nfirst of two\r\n$1\r\n2\r\n*0\r\n";
            let (mut link, _theirs) = answered(answer);
            assert_eq!(link.lists(&["a", "b"]).await.unwrap(), [2, 0]);
            assert_eq!(link.list().await.unwrap(), 2);
            let mut read = Vec::new();
            for expected in [&b"first of two"[..], b"2"] {
                assert_eq!(link.element().await.unwrap(), Some(expected.len() as u64));
                read.clear();
                while link.some(5, &mut read).await.unwrap() {}
                assert_eq!(read, expected);
            }
            assert!(!link.idle());
            assert_eq!(link.list().await.unwrap(), 0);
            assert!(link.idle());
        });
    }

    #[test]
    fn what_is_kept_beside_an_entry_is_read_while_the_entry_is_there() {
        run(async {
            const SAID: &str = "+OK\r\n+QUEUED\r\n+QUEUED\r\n+QUEUED\r\n*3\r\n";
            let held = |name: &str| Some(name.as_bytes().to_vec());
            for (rest, read) in [
                (":1\r\n$1\r\nm\r\n$2\r\nv1\r\n", (held("m"), held("v1"))),
                (":1\r\n$1\r\nm\r\n$-1\r\n", (held("m"), None)),
                (":0\r\n$1\r\nm\r\n$2\r\nv1\r\n", (None, None)),
            ] {
                let answer = Box::leak(format!("{SAID}{rest}").into_boxed_str());
                let (mut link, mut theirs) = answered(answer.as_bytes());
                assert_eq!(link.beside("e", "e:meta", ("e:enc", "f")).await.unwrap(), read);
                assert!(link.idle());
                let expected = b"*1\r\n$5\r\nMULTI\r\n*2\r\n$6\r\nEXISTS\r\n$1\r\ne\r\n\
                    *2\r\n$3\r\nGET\r\n$6\r\ne:meta\r\n\
                    *3\r\n$4\r\nHGET\r\n$5\r\ne:enc\r\n$1\r\nf\r\n*1\r\n$4\r\nEXEC\r\n";
                let mut asked = vec![0; expected.len()];
                theirs.read_exact(&mut asked).await.unwrap();
                assert_eq!(asked, expected);
            }
        });
    }

    #[test]
    fn what_is_not_the_answer_is_an_error() {
        run(async {
            for (answer, said) in [
                (&b"-NOAUTH Authentication required.\r\n"[..], "NOAUTH"),
                (b"*1\r\n$1\r\na\r\n", "another number"),
                (b"*2\r\n$1\r\na", "end of file"),
                (b"*2\r\n$1\r\nab\r\n", "element's end"),
            ] {
                let (mut link, _theirs) = answered(answer);
                let error = link.values(&["a", "b"]).await.unwrap_err().to_string();
                assert!(error.contains(said), "{error}");
            }
        });
    }
}
