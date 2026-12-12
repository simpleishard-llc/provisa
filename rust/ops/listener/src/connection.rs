// One client connection, from accept to close.

use std::io;
use std::net::SocketAddr;
use std::os::fd::OwnedFd;
use std::rc::Rc;
use std::time::Duration;

use socket2::SockRef;
use tokio::io::{AsyncRead, AsyncWrite, AsyncWriteExt};
use tokio::net::{TcpStream, UnixStream};
use tokio::time::{sleep, timeout};
use tokio_rustls::TlsAcceptor;

use crate::desk::{whose, Owner};
use crate::relay::{carry, first_bytes, Scratch};
use crate::server::{Arrival, Counter};

/// asyncio's own bounds on a TLS client that does not finish its hello or its goodbye.
const HANDSHAKE: Duration = Duration::from_secs(60);
const GOODBYE: Duration = Duration::from_secs(30);
/// How long a connection waits before it asks again for descriptors the process has run out of.
const NO_DESCRIPTORS: Duration = Duration::from_millis(100);
/// What the kernel may hold each way between this thread and Python. macOS gives 8 KiB, which
/// wakes both sides for every 8 KiB of an answer.
const PAIR_BUFFER: usize = 128 * 1024;

/// What every connection of the listener uses.
pub struct Shop {
    pub counter: Counter,
    pub tls: Option<TlsAcceptor>,
    pub scratch: Scratch,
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

async fn converse<C>(mut client: C, peer: SocketAddr, local: SocketAddr, shop: &Shop)
where
    C: AsyncRead + AsyncWrite + Unpin,
{
    // A connection that has sent nothing is this thread's alone, and ends when the server stops.
    let first = tokio::select! {
        biased;
        () = shop.counter.closed() => return,
        first = first_bytes(&mut client, &shop.scratch) => first,
    };
    let Some(first) = first else { return };
    match whose(&first) {
        Owner::Python => {
            let Some(mut python) = hand_over(peer, local, shop).await else {
                return;
            };
            carry(&mut client, &mut python, first, &shop.scratch).await;
        }
    }
    // The client has everything that was written; what is left is TLS's goodbye. A client that is
    // gone, or does not take it in time, gets none.
    let _ = timeout(GOODBYE, client.shutdown()).await;
}

/// Gives Python one end of a new socket pair; None when the server has stopped taking connections.
async fn hand_over(client: SocketAddr, server: SocketAddr, shop: &Shop) -> Option<UnixStream> {
    let mut told = false;
    loop {
        match pair() {
            Ok((mine, theirs)) => {
                let arrival = Arrival {
                    socket: theirs,
                    client,
                    server,
                };
                return shop.counter.hand(arrival).then_some(mine);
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
