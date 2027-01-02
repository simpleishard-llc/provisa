// The listener's thread, and what passes between it and Python.

use std::cell::Cell;
use std::future::{pending, poll_fn};
use std::io::{self, ErrorKind, Read, Write};
use std::mem;
use std::net::SocketAddr;
use std::os::fd::{AsRawFd, OwnedFd, RawFd};
use std::os::unix::net::UnixStream as Wire;
use std::rc::Rc;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::task::Poll;
use std::time::Duration;

use ops_http_graphql::Adapter;
use tokio::net::{TcpListener, TcpStream};
use tokio::runtime::{Builder, Runtime};
use tokio::sync::watch;
use tokio::task::{JoinError, JoinSet, LocalSet};
use tokio::time::sleep;

use crate::connection::{serve, Shop};
use crate::relay::scratch;
use crate::sent::Sent;
use crate::tls::Certificate;

/// How long accepting rests when the process is out of descriptors or memory (asyncio's delay).
const ACCEPT_AGAIN: Duration = Duration::from_secs(1);

/// A client connection Python is to serve.
pub struct Arrival {
    /// Python's end of the pair: non-blocking, closed on exec.
    pub socket: OwnedFd,
    pub client: SocketAddr,
    /// The address the client dialled.
    pub server: SocketAddr,
    /// What the client has been sent of what Python writes to `socket`.
    pub sent: Arc<Sent>,
}

/// What happened since Python last asked.
#[derive(Default)]
pub struct News {
    pub arrivals: Vec<Arrival>,
    /// The connections (`Sent::number`) whose client has been sent what Python asked to be told of,
    /// or will not be.
    pub sent: Vec<u64>,
    /// Failures for the server's log.
    pub troubles: Vec<String>,
    /// The thread has ended: every connection is closed.
    pub ended: bool,
}

#[derive(Default)]
struct Tray {
    news: News,
    /// Python takes no more connections.
    shut: bool,
}

fn open(tray: &Mutex<Tray>) -> MutexGuard<'_, Tray> {
    // Nothing that holds the lock can stop half way through a change.
    tray.lock().unwrap_or_else(PoisonError::into_inner)
}

/// The thread's side of what it shares with Python. Neither side waits for the other.
pub struct Counter {
    tray: Arc<Mutex<Tray>>,
    /// A byte here wakes Python's event loop; its end, when the thread ends, says so.
    bell: Wire,
    closing: watch::Receiver<bool>,
    /// How many connections Python was handed.
    connections: Cell<u64>,
}

/// A connection's tally, and the way to tell Python of it. Dropped, it is over.
pub struct Line<'a> {
    pub tally: Arc<Sent>,
    pub counter: &'a Counter,
}

impl Line<'_> {
    pub fn sent(&self, n: u64) {
        if self.tally.add(n) {
            self.tell();
        }
    }

    fn tell(&self) {
        self.counter.put(|tray| tray.news.sent.push(self.tally.number));
    }
}

impl Drop for Line<'_> {
    fn drop(&mut self) {
        if self.tally.end() {
            self.tell();
        }
    }
}

impl Counter {
    /// Puts a connection on the tray; false when Python takes no more.
    pub fn hand(&self, arrival: Arrival) -> bool {
        let mut taken = false;
        self.put(|tray| {
            taken = !tray.shut;
            if taken {
                tray.news.arrivals.push(arrival);
            }
        });
        taken
    }

    pub fn tell(&self, trouble: String) {
        self.put(|tray| tray.news.troubles.push(trouble));
    }

    fn put(&self, add: impl FnOnce(&mut Tray)) {
        let first = {
            let mut tray = open(&self.tray);
            let news = &tray.news;
            let first = news.arrivals.is_empty() && news.sent.is_empty() && news.troubles.is_empty();
            add(&mut tray);
            first
        };
        if first {
            // Full means a wake-up is already waiting; gone means Python is.
            let _ = (&self.bell).write(&[1]);
        }
    }

    /// A new connection's tally.
    pub fn tally(&self) -> Arc<Sent> {
        self.connections.set(self.connections.get() + 1);
        Arc::new(Sent::new(self.connections.get()))
    }

    /// Ready once the server has stopped taking connections.
    pub async fn closed(&self) {
        // An error is a `Listener` dropped without a stop, which is one.
        let _ = self.closing.clone().wait_for(|closing| *closing).await;
    }
}

/// Python's side: a running listener.
pub struct Listener {
    tray: Arc<Mutex<Tray>>,
    bell: Wire,
    closing: watch::Sender<bool>,
}

impl Listener {
    /// Serves `sockets`, which are listening already, on a thread of its own.
    pub fn start(
        sockets: Vec<std::net::TcpListener>,
        certificate: Option<&Certificate>,
        adapter: Option<Arc<Adapter>>,
        keep_alive: Duration,
    ) -> io::Result<Self> {
        let tls = certificate.map(Certificate::acceptor).transpose()?;
        let runtime = Builder::new_current_thread().enable_io().enable_time().build()?;
        let sockets = {
            let _in = runtime.enter();
            sockets
                .into_iter()
                .map(|socket| {
                    socket.set_nonblocking(true)?;
                    TcpListener::from_std(socket)
                })
                .collect::<io::Result<Vec<_>>>()?
        };
        let (mine, bell) = Wire::pair()?;
        mine.set_nonblocking(true)?;
        bell.set_nonblocking(true)?;
        let tray = Arc::default();
        let (closing, closed) = watch::channel(false);
        let counter = Counter {
            tray: Arc::clone(&tray),
            bell: mine,
            closing: closed,
            connections: Cell::new(0),
        };
        // Never one of the pool's, which its requests' own jobs (a query's cancel) need (REQ-2445).
        ops_runtime::serve("provisa-http", move || {
            let shop = Shop { counter, tls, scratch: scratch(), adapter, keep_alive };
            run(&runtime, sockets, shop);
        })?;
        Ok(Self { tray, bell, closing })
    }

    /// Readable when there is news.
    pub fn bell(&self) -> RawFd {
        self.bell.as_raw_fd()
    }

    pub fn news(&self) -> News {
        let mut rung = [0; 64];
        // The bell first: what arrives after this rings it again.
        let ended = loop {
            match (&self.bell).read(&mut rung) {
                Ok(0) => break true,
                Ok(_) => {}
                Err(e) if e.kind() == ErrorKind::Interrupted => {}
                Err(_) => break false,
            }
        };
        News {
            ended,
            ..mem::take(&mut open(&self.tray).news)
        }
    }

    /// Closes the listening sockets and every connection that is owed no answer, and takes no more.
    /// The others go on until they have theirs; then the thread ends.
    pub fn stop(&self) {
        open(&self.tray).shut = true;
        self.closing.send_replace(true);
    }
}

impl Drop for Listener {
    fn drop(&mut self) {
        self.stop();
    }
}

fn run(runtime: &Runtime, sockets: Vec<TcpListener>, shop: Shop) {
    let shop = Rc::new(shop);
    LocalSet::new().block_on(runtime, async {
        let mut connections = JoinSet::new();
        accept(sockets, &shop, &mut connections).await;
        while let Some(ended) = connections.join_next().await {
            report(&shop, ended);
        }
    });
}

/// A connection ends by itself or by a fault of ours, which closed it.
fn report(shop: &Shop, ended: Result<(), JoinError>) {
    if let Err(fault) = ended {
        shop.counter.tell(format!("A client connection was dropped: {fault}"));
    }
}

/// Until the server stops; the sockets close as it returns.
async fn accept(sockets: Vec<TcpListener>, shop: &Rc<Shop>, connections: &mut JoinSet<()>) {
    let closed = shop.counter.closed();
    tokio::pin!(closed);
    loop {
        let accepted = tokio::select! {
            biased;
            () = &mut closed => return,
            Some(ended) = connections.join_next() => {
                report(shop, ended);
                continue;
            }
            accepted = next(&sockets) => accepted,
        };
        match accepted {
            Ok((socket, peer)) => {
                connections.spawn_local(serve(socket, peer, Rc::clone(shop)));
            }
            // That client is gone; the next one is not.
            Err(e) if matches!(e.kind(), ErrorKind::ConnectionAborted | ErrorKind::ConnectionReset) => {}
            Err(e) => {
                shop.counter.tell(format!("Accepting a client connection failed: {e}"));
                tokio::select! {
                    () = &mut closed => return,
                    () = sleep(ACCEPT_AGAIN) => {}
                }
            }
        }
    }
}

async fn next(sockets: &[TcpListener]) -> io::Result<(TcpStream, SocketAddr)> {
    if sockets.is_empty() {
        return pending().await;
    }
    poll_fn(|cx| {
        for socket in sockets {
            if let Poll::Ready(accepted) = socket.poll_accept(cx) {
                return Poll::Ready(accepted);
            }
        }
        Poll::Pending
    })
    .await
}
