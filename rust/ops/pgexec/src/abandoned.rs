// Statements given up on while the server still runs them (REQ-1905).
//
// A cancel request names a session, and the server drops one that finds the session between
// statements: one that got there before the statement did ended nothing. The request is answered
// at the grace all the same and its connection is closed, which a server that waits on a lock or
// computes does not see: the statement would go on, holding the source's connection. So the server
// is asked again, less and less often, until it has closed the connection. No other statement can
// be ended by it: the connection is never lent again (`After::Discard`).

use std::io::{self, ErrorKind, Read};
use std::net::{Shutdown, TcpStream};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use crate::stop::{CancelKey, GRACE};

/// The longest between two requests for one statement.
const LONGEST: Duration = Duration::from_secs(5);
/// Between two looks at the connections.
const LOOK: Duration = Duration::from_millis(50);
/// The most read off one connection in one look, so that no one of them keeps the others waiting.
const MOST_READ: usize = 8 << 20;

struct Abandoned {
    key: Arc<CancelKey>,
    /// A handle of its own on the connection's socket: psycopg closing the connection leaves it
    /// open, and it ends when the server closes its side.
    socket: Arc<TcpStream>,
    ask_at: Instant,
    wait: Duration,
    /// A request is on its way.
    asking: Arc<AtomicBool>,
}

struct Watched {
    /// The process whose thread watches them; a fork has neither the thread nor the statements.
    pid: u32,
    watching: bool,
    all: Vec<Abandoned>,
}

static WATCHED: Mutex<Watched> = Mutex::new(Watched { pid: 0, watching: false, all: Vec::new() });

fn watched() -> MutexGuard<'static, Watched> {
    // Every state it can be left in is whole.
    WATCHED.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Asks the server to end what the session of `key` runs until it has closed the connection, whose
/// socket is `socket`. The connection is open, and no one reads it or sends on it any more.
pub fn end(key: Arc<CancelKey>, socket: i64) -> io::Result<()> {
    let abandoned = Abandoned {
        key,
        socket: Arc::new(handle(socket)?),
        ask_at: Instant::now(),
        wait: GRACE,
        asking: Arc::default(),
    };
    let pid = std::process::id();
    let mut watched = watched();
    if watched.pid != pid {
        *watched = Watched { pid, watching: false, all: Vec::new() };
    }
    watched.all.push(abandoned);
    if !watched.watching {
        // On the runtime's own thread (REQ-2445): it outlasts any one job of the shared pool.
        ops_runtime::serve("provisa-abandoned", watch)?;
        watched.watching = true;
    }
    Ok(())
}

/// Until no statement is left.
fn watch() {
    loop {
        let mut all = {
            let mut watched = watched();
            if watched.all.is_empty() {
                watched.watching = false;
                return;
            }
            std::mem::take(&mut watched.all)
        };
        all.retain_mut(|one| !one.ended());
        watched().all.append(&mut all);
        std::thread::sleep(LOOK);
    }
}

impl Abandoned {
    /// Whether the server has closed the connection; asks it to when that is due.
    fn ended(&mut self) -> bool {
        if closed(&self.socket) {
            return true;
        }
        if Instant::now() >= self.ask_at && !self.asking.swap(true, Ordering::AcqRel) {
            self.ask_at = Instant::now() + self.wait;
            self.wait = (self.wait * 2).min(LONGEST);
            let (key, socket, asking) = (self.key.clone(), self.socket.clone(), self.asking.clone());
            let sent = ops_runtime::submit(move || {
                key.send();
                // Nothing more is sent on the connection: once the statement has ended, the server
                // reads its end and closes it. Refused once the server has closed it already.
                let _ = socket.shutdown(Shutdown::Write);
                asking.store(false, Ordering::Release);
            });
            if sent.is_err() {
                self.asking.store(false, Ordering::Release); // no thread to send it on: when next due
            }
        }
        false
    }
}

/// Drops what has arrived: a server that waits to send its rows looks at no cancel. True at the
/// connection's end.
fn closed(mut socket: &TcpStream) -> bool {
    let mut dropped = [0; 1 << 16];
    let mut read = 0;
    while read < MOST_READ {
        match socket.read(&mut dropped) {
            Ok(0) => return true,
            Ok(n) => read += n,
            Err(e) if e.kind() == ErrorKind::Interrupted => {}
            Err(e) => return e.kind() != ErrorKind::WouldBlock,
        }
    }
    false
}

/// A second handle on the open socket `socket`, which libpq made non-blocking.
#[cfg(unix)]
fn handle(socket: i64) -> io::Result<TcpStream> {
    use std::os::fd::{BorrowedFd, RawFd};
    // SAFETY: the connection is open for the length of this call, and its socket with it.
    let socket = unsafe { BorrowedFd::borrow_raw(socket as RawFd) };
    Ok(socket.try_clone_to_owned()?.into())
}

#[cfg(windows)]
fn handle(socket: i64) -> io::Result<TcpStream> {
    use std::os::windows::io::{BorrowedSocket, RawSocket};
    // SAFETY: as above.
    let socket = unsafe { BorrowedSocket::borrow_raw(socket as RawSocket) };
    Ok(socket.try_clone_to_owned()?.into())
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use crate::libpq::{unloaded, Libpq, Opaque};
    use std::ffi::{c_char, c_int};
    use std::io::Write;
    use std::net::TcpListener;
    use std::os::fd::AsRawFd;
    use std::sync::atomic::AtomicUsize;

    static ASKED: AtomicUsize = AtomicUsize::new(0);

    unsafe extern "C" fn cancel(_key: Opaque, _error: *mut c_char, _len: c_int) -> c_int {
        ASKED.fetch_add(1, Ordering::SeqCst);
        1
    }

    unsafe extern "C" fn free_cancel(_key: Opaque) {}

    fn until(holds: impl Fn() -> bool) {
        let deadline = Instant::now() + Duration::from_secs(20);
        while !holds() {
            assert!(Instant::now() < deadline);
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    #[test]
    fn a_statement_is_asked_to_end_until_its_server_has_closed_the_connection() {
        let pq: &'static Libpq = Box::leak(Box::new(Libpq { cancel, free_cancel, ..unloaded() }));
        let server = TcpListener::bind("127.0.0.1:0").unwrap();
        let client = TcpStream::connect(server.local_addr().unwrap()).unwrap();
        client.set_nonblocking(true).unwrap(); // as libpq's are
        let (mut session, _) = server.accept().unwrap();
        end(Arc::new(CancelKey::of_none(pq)), i64::from(client.as_raw_fd())).unwrap();
        drop(client); // psycopg closes the connection
        // More than the sockets hold: a server that waits to send looks at no cancel.
        session.write_all(&vec![0; 32 << 20]).unwrap();
        until(|| ASKED.load(Ordering::SeqCst) >= 3);
        drop(session);
        until(|| !watched().watching);
        let asked = ASKED.load(Ordering::SeqCst);
        std::thread::sleep(Duration::from_millis(1500));
        assert_eq!(ASKED.load(Ordering::SeqCst), asked);
    }
}
