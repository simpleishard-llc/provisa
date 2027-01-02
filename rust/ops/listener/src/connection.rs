// One client connection, from accept to close.

use std::io;
use std::net::SocketAddr;
use std::os::fd::OwnedFd;
use std::rc::Rc;
use std::sync::Arc;
use std::time::{Duration, Instant};

use ops_http_graphql::{next, Adapter, Next, Outcome};
use socket2::SockRef;
use tokio::io::{AsyncRead, AsyncWrite, AsyncWriteExt};
use tokio::net::{TcpStream, UnixStream};
use tokio::time::{sleep, timeout};
use tokio_rustls::TlsAcceptor;

use crate::relay::{carry, exchange, read_more, Owed, Scratch};
use crate::server::{Arrival, Counter, Line};

/// asyncio's own bounds on a TLS client that does not finish its hello or its goodbye.
const HANDSHAKE: Duration = Duration::from_secs(60);
const GOODBYE: Duration = Duration::from_secs(30);
/// How long a connection waits before it asks again for descriptors the process has run out of.
const NO_DESCRIPTORS: Duration = Duration::from_millis(100);
/// What the kernel may hold each way between this thread and Python. macOS gives 8 KiB, which
/// wakes both sides for every 8 KiB of an answer.
const PAIR_BUFFER: usize = 128 * 1024;

/// What rustls may hold of what was written, not yet on the socket (its default limit).
const TLS_HOLDS: usize = 64 * 1024;

/// What every connection of the listener uses.
pub struct Shop {
    pub counter: Counter,
    pub tls: Option<TlsAcceptor>,
    pub scratch: Scratch,
    /// None: every request is Python's.
    pub adapter: Option<Arc<Adapter>>,
    /// How long a connection that was answered is kept for another request (uvicorn's
    /// `timeout_keep_alive`).
    pub keep_alive: Duration,
}

pub async fn serve(socket: TcpStream, peer: SocketAddr, shop: Rc<Shop>) {
    // Either fails only on a connection that is already gone.
    let (Ok(()), Ok(local)) = (socket.set_nodelay(true), socket.local_addr()) else {
        return;
    };
    let Some(tls) = &shop.tls else {
        return converse(socket, peer, local, &shop).await;
    };
    let hello = tokio::select! {
        biased;
        () = shop.counter.closed() => return,
        hello = timeout(HANDSHAKE, tls.accept(socket)) => hello,
    };
    // No client to answer: it spoke no TLS, none this server takes, or stopped half way.
    if let Ok(Ok(stream)) = hello {
        converse(stream, peer, local, &shop).await;
    }
}

/// Python's end of the pair, between two of its answers.
struct Python<'a> {
    socket: UnixStream,
    line: Line<'a>,
    answered: Instant,
}

async fn converse<C>(mut client: C, peer: SocketAddr, local: SocketAddr, shop: &Shop)
where
    C: AsyncRead + AsyncWrite + Unpin,
{
    requests(&mut client, peer, local, shop).await;
    // The client has everything that was written; what is left is TLS's goodbye. A client that is
    // gone, or does not take it in time, gets none.
    let _ = timeout(GOODBYE, client.shutdown()).await;
}

/// Each request in its turn, until the connection ends.
async fn requests<C>(client: &mut C, peer: SocketAddr, local: SocketAddr, shop: &Shop)
where
    C: AsyncRead + AsyncWrite + Unpin,
{
    let mut held = Vec::new();
    let mut python: Option<Python<'_>> = None;
    // None until the first answer: uvicorn waits for a first request without a limit.
    let mut idle = None;
    loop {
        let Some(request) = request(client, &mut held, idle, shop).await else { return };
        let (mut length, head_only, close, ask) = match request {
            Next::Request { length, head_only, close, ask } => (length, head_only, close, ask),
            Next::More | Next::Forever => {
                let (mut socket, line) = match python.and_then(|p| p.fit(shop)) {
                    Some(open) => open,
                    None => match hand_over(peer, local, shop).await {
                        Some(open) => open,
                        None => return,
                    },
                };
                return carry(client, &mut socket, held, Some(&line), &shop.scratch).await;
            }
        };
        let mut told = false;
        if let (true, Some(adapter)) = (ask, &shop.adapter) {
            let Ok(size) = usize::try_from(length) else { return };
            while held.len() < size {
                if !read_more(client, &mut held, &shop.scratch).await {
                    return;
                }
            }
            let mut next = held.split_off(size);
            let mut owed = Owed::new(client, &mut next, &shop.scratch);
            let scheme = if shop.tls.is_some() { "https" } else { "http" };
            let outcome = adapter.answer(&held, (peer, local, scheme), close, &mut owed).await;
            match outcome {
                Outcome::Answer(answer) => {
                    let written = write(client, &answer.bytes).await;
                    let flushed = client.flush().await;
                    if written < answer.bytes.len() || flushed.is_err() {
                        let held = if shop.tls.is_some() { TLS_HOLDS } else { 0 };
                        return answer.cut(written.saturating_sub(held));
                    }
                    let close = close || !answer.whole;
                    adapter.sent(answer);
                    if close {
                        return;
                    }
                    held = next;
                    idle = Some(shop.keep_alive);
                    continue;
                }
                Outcome::Python => {}
                Outcome::Failed { header, left } => {
                    told = left;
                    // After the request's first line, which a head always has.
                    let at = held.windows(2).position(|w| w == b"\r\n").map_or(0, |at| at + 2);
                    held.splice(at..at, header.into_bytes());
                    length = held.len() as u64;
                }
            }
            held.append(&mut next);
        }
        let (mut socket, line) = match python.take().and_then(|p| p.fit(shop)) {
            Some(open) => open,
            None => match hand_over(peer, local, shop).await {
                Some(open) => open,
                None => return,
            },
        };
        let asked = (length, head_only);
        if !exchange(client, &mut socket, &mut held, asked, told, Some(&line), &shop.scratch).await {
            return;
        }
        python = Some(Python { socket, line, answered: Instant::now() });
        idle = Some(shop.keep_alive);
    }
}

/// Writes `bytes`; how many the client's socket took, fewer than all only when the client left.
async fn write<C: AsyncWrite + Unpin>(client: &mut C, bytes: &[u8]) -> usize {
    let mut written = 0;
    while written < bytes.len() {
        match client.write(&bytes[written..]).await {
            Ok(n) if n > 0 => written += n,
            _ => break,
        }
    }
    written
}

impl<'a> Python<'a> {
    /// The pair again, when uvicorn cannot be closing its end of it meanwhile for having been idle.
    fn fit(self, shop: &Shop) -> Option<(UnixStream, Line<'a>)> {
        (self.answered.elapsed() < shop.keep_alive / 2).then_some((self.socket, self.line))
    }
}

/// What the client sends next, once its head is whole; None when the connection ends first: the
/// client left, stayed idle for `idle`, or the server stopped.
async fn request<C>(client: &mut C, held: &mut Vec<u8>, idle: Option<Duration>, shop: &Shop) -> Option<Next>
where
    C: AsyncRead + AsyncWrite + Unpin,
{
    let until = idle.map(|idle| tokio::time::Instant::now() + idle);
    loop {
        // An empty line before a request is the last one's (RFC 9112, 2.2).
        while held.starts_with(b"\r\n") {
            held.drain(..2);
        }
        match next(held) {
            Next::More => {}
            request => return Some(request),
        }
        let quiet = async {
            match until {
                // Once a request has begun, it has the time it takes.
                Some(until) if held.is_empty() => tokio::time::sleep_until(until).await,
                _ => std::future::pending().await,
            }
        };
        let mut read = Vec::new();
        let more = tokio::select! {
            biased;
            // A connection Python owes nothing is this thread's alone.
            () = shop.counter.closed() => return None,
            more = read_more(client, &mut read, &shop.scratch) => more,
            () = quiet => return None,
        };
        if !more {
            return None;
        }
        held.append(&mut read);
    }
}

/// Gives Python one end of a new socket pair; None when the server has stopped taking connections.
async fn hand_over(client: SocketAddr, server: SocketAddr, shop: &Shop) -> Option<(UnixStream, Line<'_>)> {
    let mut told = false;
    loop {
        match pair() {
            Ok((mine, theirs)) => {
                let line = Line { tally: shop.counter.tally(), counter: &shop.counter };
                let sent = Arc::clone(&line.tally);
                let arrival = Arrival { socket: theirs, client, server, sent };
                return shop.counter.hand(arrival).then_some((mine, line));
            }
            // Out of descriptors: the client waits, as one not yet accepted does.
            Err(e) => {
                if !told {
                    shop.counter
                        .tell(format!("No socket pair for a client connection: {e}"));
                    told = true;
                }
            }
        }
        tokio::select! {
            biased;
            () = shop.counter.closed() => return None,
            () = sleep(NO_DESCRIPTORS) => {}
        }
    }
}

fn pair() -> io::Result<(UnixStream, OwnedFd)> {
    let (mine, theirs) = std::os::unix::net::UnixStream::pair()?;
    for end in [&mine, &theirs] {
        end.set_nonblocking(true)?;
        let end = SockRef::from(end);
        end.set_send_buffer_size(PAIR_BUFFER)?;
        end.set_recv_buffer_size(PAIR_BUFFER)?;
    }
    Ok((UnixStream::from_std(mine)?, theirs.into()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{duplex, AsyncReadExt};

    #[tokio::test(flavor = "current_thread")]
    async fn what_a_client_took_before_it_left_is_known() {
        let (mut client, mut end) = duplex(7);
        let reads = async move {
            client.read_exact(&mut [0; 10]).await.unwrap();
        };
        let (written, ()) = tokio::join!(write(&mut end, &[1; 1000]), reads);
        assert!((10..=17).contains(&written), "{written}");
    }
}
