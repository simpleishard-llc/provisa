// Bytes between a client and the Python server, both ways, as they come.

use std::cell::RefCell;
use std::future::poll_fn;
use std::io::ErrorKind;
use std::pin::Pin;
use std::task::{ready, Context, Poll};

use tokio::io::{AsyncRead, AsyncWrite, ReadBuf};

use ops_http_graphql::Client;

use crate::reply::Reply;
use crate::server::Line;

/// The most one read takes, and so the most either way of a connection ever holds: no more is
/// read from one side until the other has taken it.
pub const READ: usize = 64 * 1024;

/// One read's bytes. The thread runs one connection at a time, so all of them share it and an idle
/// connection holds no buffer.
pub type Scratch = RefCell<Box<[u8]>>;

pub fn scratch() -> Scratch {
    RefCell::new(vec![0; READ].into_boxed_slice())
}

#[derive(Debug, PartialEq, Eq)]
enum Broken {
    /// The side read from failed.
    Source,
    /// The side written to failed.
    Sink,
}

/// One way of a connection.
#[derive(Default)]
struct Way<'a> {
    /// What was read and not yet taken by the other side, from `sent` on.
    held: Vec<u8>,
    sent: usize,
    /// Written, and perhaps still in the writer (TLS records wait there).
    unflushed: bool,
    /// The source has sent its last byte, or the last that is this way's.
    ended: bool,
    /// How many more bytes of the source are this way's; None: all of them.
    left: Option<u64>,
    /// The answer this way carries: the way ends where it does.
    reply: Option<Reply>,
    /// Told of every byte the sink's socket has taken.
    tell: Option<&'a Line<'a>>,
    /// Written and not yet told of.
    untold: u64,
}

impl Way<'_> {
    fn holding(held: Vec<u8>) -> Self {
        Self {
            held,
            ..Self::default()
        }
    }

    /// Moves what can be moved without waiting. Ready when the source has ended and the sink has
    /// taken everything.
    fn pump<R, W>(
        &mut self,
        cx: &mut Context<'_>,
        source: &mut R,
        sink: &mut W,
        scratch: &mut [u8],
    ) -> Poll<Result<(), Broken>>
    where
        R: AsyncRead + Unpin,
        W: AsyncWrite + Unpin,
    {
        loop {
            while self.sent < self.held.len() {
                match ready!(Pin::new(&mut *sink).poll_write(cx, &self.held[self.sent..])) {
                    Ok(n) if n > 0 => {
                        self.sent += n;
                        self.untold += n as u64;
                    }
                    _ => return Poll::Ready(Err(Broken::Sink)),
                }
                self.unflushed = true;
            }
            if !self.held.is_empty() {
                self.held = Vec::new();
                self.sent = 0;
            }
            if self.unflushed {
                if ready!(Pin::new(&mut *sink).poll_flush(cx)).is_err() {
                    return Poll::Ready(Err(Broken::Sink));
                }
                self.unflushed = false;
                if let Some(line) = self.tell {
                    line.sent(std::mem::take(&mut self.untold));
                }
            }
            if self.ended {
                return Poll::Ready(Ok(()));
            }
            let most = self.left.map_or(scratch.len(), |left| {
                scratch.len().min(usize::try_from(left).unwrap_or(usize::MAX))
            });
            if most == 0 {
                self.ended = true;
                continue;
            }
            let Ok(n) = ready!(poll_read(cx, source, &mut scratch[..most])) else {
                return Poll::Ready(Err(Broken::Source));
            };
            if n == 0 {
                self.ended = true;
                continue;
            }
            if let Some(left) = &mut self.left {
                *left -= n as u64;
            }
            if let Some(reply) = &mut self.reply {
                self.ended = reply.follow(&scratch[..n]);
            }
            let written = match Pin::new(&mut *sink).poll_write(cx, &scratch[..n]) {
                Poll::Ready(Ok(written)) if written > 0 => written,
                Poll::Ready(_) => return Poll::Ready(Err(Broken::Sink)),
                Poll::Pending => 0,
            };
            self.unflushed = true;
            self.untold += written as u64;
            self.held.extend_from_slice(&scratch[written..n]);
        }
    }
}

/// One read; 0 is the end. A TLS client that closes its socket without saying so first has ended
/// too, as the Python server reads it.
fn poll_read<R: AsyncRead + Unpin>(
    cx: &mut Context<'_>,
    from: &mut R,
    into: &mut [u8],
) -> Poll<std::io::Result<usize>> {
    let mut buf = ReadBuf::new(into);
    match ready!(Pin::new(from).poll_read(cx, &mut buf)) {
        Ok(()) => Poll::Ready(Ok(buf.filled().len())),
        Err(e) if e.kind() == ErrorKind::UnexpectedEof => Poll::Ready(Ok(0)),
        Err(e) => Poll::Ready(Err(e)),
    }
}

/// Adds what a client sends next to `held`; false when it has stopped sending.
pub async fn read_more<C: AsyncRead + Unpin>(client: &mut C, held: &mut Vec<u8>, scratch: &Scratch) -> bool {
    poll_fn(|cx| {
        let mut scratch = scratch.borrow_mut();
        let read = ready!(poll_read(cx, client, &mut scratch));
        let Ok(n) = read else { return Poll::Ready(false) };
        held.extend_from_slice(&scratch[..n]);
        Poll::Ready(n > 0)
    })
    .await
}

/// A client that is owed an answer. What it sends meanwhile is added to `held`, at most `READ`
/// bytes: past that its leaving is not seen before the answer is written, as uvicorn does not see
/// it.
pub struct Owed<'a, C> {
    client: &'a mut C,
    held: &'a mut Vec<u8>,
    most: usize,
    scratch: &'a Scratch,
}

impl<'a, C: AsyncRead + AsyncWrite + Unpin> Owed<'a, C> {
    pub fn new(client: &'a mut C, held: &'a mut Vec<u8>, scratch: &'a Scratch) -> Self {
        let most = held.len() + READ;
        Self { client, held, most, scratch }
    }

    /// Ready when the client has stopped sending.
    fn poll_left(&mut self, cx: &mut Context<'_>) -> Poll<()> {
        let mut scratch = self.scratch.borrow_mut();
        while self.held.len() < self.most {
            match ready!(poll_read(cx, self.client, &mut scratch)) {
                Ok(n) if n > 0 => self.held.extend_from_slice(&scratch[..n]),
                _ => return Poll::Ready(()),
            }
        }
        Poll::Pending
    }
}

impl<C: AsyncRead + AsyncWrite + Unpin> Client for Owed<'_, C> {
    async fn left(&mut self) {
        poll_fn(|cx| self.poll_left(cx)).await
    }

    async fn send(&mut self, bytes: &[u8]) -> bool {
        let mut sent = 0;
        poll_fn(|cx| {
            while sent < bytes.len() {
                match Pin::new(&mut *self.client).poll_write(cx, &bytes[sent..]) {
                    Poll::Ready(Ok(n)) if n > 0 => sent += n,
                    Poll::Ready(_) => return Poll::Ready(false),
                    Poll::Pending => return self.poll_left(cx).map(|()| false),
                }
            }
            match Pin::new(&mut *self.client).poll_flush(cx) {
                Poll::Ready(flushed) => Poll::Ready(flushed.is_ok()),
                Poll::Pending => self.poll_left(cx).map(|()| false),
            }
        })
        .await
    }
}

/// Carries one request to `python` and its answer back. `held` begins with what has been read of
/// the request, `length` bytes long in all; what the client sends after it is left there. True
/// when both ends can carry another.
///
/// `told`: the request itself says its client left. Python's input is then left open until it has
/// answered: its end, right behind the request, could end the request before Python records it.
pub async fn exchange<C, P>(
    client: &mut C,
    python: &mut P,
    held: &mut Vec<u8>,
    (length, head_only): (u64, bool),
    told: bool,
    line: Option<&Line<'_>>,
    scratch: &Scratch,
) -> bool
where
    C: AsyncRead + AsyncWrite + Unpin,
    P: AsyncRead + AsyncWrite + Unpin,
{
    let whole = held.len().min(usize::try_from(length).unwrap_or(usize::MAX));
    let next = held.split_off(whole);
    let mut up = Some(Way {
        left: Some(length - whole as u64),
        ..Way::holding(std::mem::replace(held, next))
    });
    let mut down = Way { reply: Some(Reply::new(head_only)), tell: line, ..Way::default() };
    let (mut gone, mut answered) = (told, false);
    poll_fn(|cx| {
        let mut scratch = scratch.borrow_mut();
        if let Some(way) = &mut up {
            match way.pump(cx, client, python, &mut scratch) {
                Poll::Pending => {}
                Poll::Ready(Err(Broken::Source)) => return Poll::Ready(false),
                Poll::Ready(Err(Broken::Sink)) => {
                    up = None;
                    gone = true;
                }
                Poll::Ready(Ok(())) => {
                    if way.left != Some(0) {
                        let _ = Pin::new(&mut *python).poll_shutdown(cx);
                        gone = true;
                    }
                    up = None;
                }
            }
        }
        while up.is_none() && !gone && held.len() < READ {
            match poll_read(cx, client, &mut scratch) {
                Poll::Pending => break,
                Poll::Ready(Err(_)) => return Poll::Ready(false),
                // Python takes it for a client that left, as on a socket of its own.
                Poll::Ready(Ok(0)) => {
                    let _ = Pin::new(&mut *python).poll_shutdown(cx);
                    gone = true;
                }
                Poll::Ready(Ok(n)) => held.extend_from_slice(&scratch[..n]),
            }
        }
        if !answered {
            match ready!(down.pump(cx, python, client, &mut scratch)) {
                Err(_) => return Poll::Ready(false),
                Ok(()) => answered = true,
            }
        }
        let open = !gone && down.reply.as_ref().is_some_and(Reply::leaves_open);
        if open && up.is_some() {
            return Poll::Pending; // the rest of a body Python answered without
        }
        Poll::Ready(open)
    })
    .await
}

/// Carries `client` to `python` and back, `first` before anything else, until Python closes its
/// end or the client is gone.
///
/// A client that stops sending ends Python's input and no more: Python decides what that means, as
/// it does on a socket of its own (uvicorn takes it for a client that left, and the query is
/// cancelled). Python closing its end ends the connection once the client has been sent the rest.
pub async fn carry<C, P>(
    client: &mut C,
    python: &mut P,
    first: Vec<u8>,
    line: Option<&Line<'_>>,
    scratch: &Scratch,
) where
    C: AsyncRead + AsyncWrite + Unpin,
    P: AsyncRead + AsyncWrite + Unpin,
{
    let mut up = Some(Way::holding(first));
    let mut down = Way { tell: line, ..Way::default() };
    poll_fn(|cx| {
        let mut scratch = scratch.borrow_mut();
        if let Some(way) = &mut up {
            match way.pump(cx, client, python, &mut scratch) {
                Poll::Pending => {}
                Poll::Ready(Err(Broken::Source)) => return Poll::Ready(()),
                // Python closed its end. What it wrote before that is still the client's.
                Poll::Ready(Err(Broken::Sink)) => up = None,
                Poll::Ready(Ok(())) => {
                    // A socket pair's shutdown never waits; a failed one is a closed end, which
                    // the other way reads.
                    let _ = Pin::new(&mut *python).poll_shutdown(cx);
                    up = None;
                }
            }
        }
        down.pump(cx, python, client, &mut scratch).map(|_| ())
    })
    .await
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{duplex, AsyncReadExt, AsyncWriteExt};

    fn run<F: std::future::Future>(f: F) -> F::Output {
        tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap()
            .block_on(f)
    }

    #[test]
    fn both_ways_carry_every_byte_in_order_through_small_windows() {
        run(async {
            let (mut client, mut client_end) = duplex(7);
            let (mut python, mut python_end) = duplex(5);
            let asked: Vec<u8> = (0..100_000u32).map(|i| i as u8).collect();
            let answered: Vec<u8> = (0..150_000u32).map(|i| (i / 3) as u8).collect();
            let scratch = scratch();
            let (first, rest) = asked.split_at(10);
            let relay = async {
                carry(&mut client_end, &mut python_end, first.to_vec(), None, &scratch).await;
                drop((client_end, python_end));
            };
            let (client_read, python_read) = {
                let python_side = async {
                    let mut got = vec![0; asked.len()];
                    python.read_exact(&mut got).await.unwrap();
                    python.write_all(&answered).await.unwrap();
                    drop(python);
                    got
                };
                let client_side = async {
                    client.write_all(rest).await.unwrap();
                    let mut got = Vec::new();
                    client.read_to_end(&mut got).await.unwrap();
                    got
                };
                let (client_read, python_read, ()) = tokio::join!(client_side, python_side, relay);
                (client_read, python_read)
            };
            assert!(python_read == asked);
            assert!(client_read == answered);
        });
    }

    #[test]
    fn a_reader_that_stops_stops_the_writer() {
        run(async {
            let (_client, mut client_end) = duplex(1024);
            let (mut python, mut python_end) = duplex(1024);
            let scratch = scratch();
            let mut wrote = 0;
            let relay = carry(&mut client_end, &mut python_end, Vec::new(), None, &scratch);
            let writer = async {
                loop {
                    python.write_all(&[7; 512]).await.unwrap();
                    wrote += 512;
                }
            };
            let both = async { tokio::join!(relay, writer) };
            let stuck = tokio::time::timeout(std::time::Duration::from_millis(200), both).await;
            assert!(stuck.is_err());
            assert!(wrote <= 3 * 1024, "{wrote} bytes taken for a client that reads none");
        });
    }

    #[test]
    fn a_client_that_stops_sending_still_gets_the_answer() {
        run(async {
            let (mut client, mut client_end) = duplex(64);
            let (mut python, mut python_end) = duplex(64);
            let scratch = scratch();
            let relay = async {
                carry(&mut client_end, &mut python_end, b"ask".to_vec(), None, &scratch).await;
                drop((client_end, python_end));
            };
            let python_side = async {
                let mut asked = Vec::new();
                python.read_to_end(&mut asked).await.unwrap();
                assert_eq!(asked, b"ask");
                python.write_all(b"answer").await.unwrap();
                drop(python);
            };
            let client_side = async {
                client.shutdown().await.unwrap();
                let mut got = Vec::new();
                client.read_to_end(&mut got).await.unwrap();
                got
            };
            let (got, (), ()) = tokio::join!(client_side, python_side, relay);
            assert_eq!(got, b"answer");
        });
    }

    #[test]
    fn one_exchange_leaves_the_next_request_unread() {
        run(async {
            let (mut client, mut client_end) = duplex(16);
            let (mut python, mut python_end) = duplex(16);
            let scratch = scratch();
            let mut held = b"first ".to_vec();
            let relay = async {
                let open = exchange(&mut client_end, &mut python_end, &mut held, (12, false), false, None, &scratch).await;
                (open, held)
            };
            let python_side = async {
                let mut asked = [0; 12];
                python.read_exact(&mut asked).await.unwrap();
                assert_eq!(&asked, b"first second");
                python.write_all(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nhi").await.unwrap();
            };
            let client_side = async {
                client.write_all(b"second").await.unwrap();
                client.write_all(b"third").await.unwrap();
                let mut got = [0; 40];
                client.read_exact(&mut got).await.unwrap();
                assert!(got.ends_with(b"hi"));
            };
            let ((open, held), (), ()) = tokio::join!(relay, python_side, client_side);
            assert!(open);
            assert_eq!(held, b"third");
        });
    }

    #[test]
    fn an_exchange_whose_client_leaves_tells_python() {
        run(async {
            let (client, mut client_end) = duplex(64);
            let (mut python, mut python_end) = duplex(64);
            let scratch = scratch();
            let mut held = b"ask".to_vec();
            let relay = async {
                let open = exchange(&mut client_end, &mut python_end, &mut held, (3, false), false, None, &scratch).await;
                drop(python_end);
                open
            };
            let python_side = async {
                let mut asked = Vec::new();
                python.read_to_end(&mut asked).await.unwrap();
                assert_eq!(asked, b"ask");
                drop(python);
            };
            drop(client);
            let (open, ()) = tokio::join!(relay, python_side);
            assert!(!open);
        });
    }

    #[test]
    fn a_request_that_says_its_client_left_is_answered_before_pythons_input_ends() {
        run(async {
            let (client, mut client_end) = duplex(64);
            let (mut python, mut python_end) = duplex(64);
            let scratch = scratch();
            let mut held = b"ask".to_vec();
            let relay = async {
                let open = exchange(&mut client_end, &mut python_end, &mut held, (3, false), true, None, &scratch).await;
                drop(python_end);
                open
            };
            let python_side = async {
                let mut asked = [0; 3];
                python.read_exact(&mut asked).await.unwrap();
                assert_eq!(&asked, b"ask");
                let more = tokio::time::timeout(std::time::Duration::from_millis(50), python.read_u8());
                assert!(more.await.is_err(), "Python was told again, before it answered");
                python.write_all(b"HTTP/1.1 504 Gone\r\ncontent-length: 0\r\n\r\n").await.unwrap();
                assert!(python.read_u8().await.is_err());
            };
            drop(client);
            let (open, ()) = tokio::join!(relay, python_side);
            assert!(!open);
        });
    }
}
