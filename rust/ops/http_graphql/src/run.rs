// One statement on one connection, waited for on the listener's event loop.

use std::future::Future;
use std::os::fd::{AsRawFd, RawFd};
use std::pin::Pin;
use std::time::{Duration, Instant};

use ops_pgexec::stop::GRACE;
use ops_pgexec::{socket, After, Cancelled, Exchange, Failure, RawResult, Step, Stop, Wait};
use tokio::io::unix::AsyncFd;
use tokio::io::Interest;
use tokio::time::sleep_until;

/// libpq's socket, which libpq closes.
struct Socket(RawFd);

impl AsRawFd for Socket {
    fn as_raw_fd(&self) -> RawFd {
        self.0
    }
}

/// When a request must end: at `until`, or earlier when `ended` says why (its client has left,
/// or the server is stopping).
pub struct Limits<'a, G> {
    pub until: Instant,
    pub ended: Pin<&'a mut G>,
    /// `ended` has said so.
    pub over: bool,
}

/// Runs `exchange` to its end, which the request's deadline or its client's leaving brings on.
/// What it gave, and what its connection is fit for.
pub async fn run<G: Future<Output = Cancelled>>(
    mut exchange: Exchange,
    stop: &Stop,
    limits: &mut Limits<'_, G>,
) -> (Result<RawResult, Failure>, After) {
    let answer = turns(&mut exchange, stop, limits).await;
    if stop.asked().is_none() {
        let after = exchange.after();
        return (answer, after);
    }
    // It waits for the cancel request to have been sent.
    let after = tokio::task::spawn_blocking(move || exchange.after()).await;
    (answer, after.unwrap_or(After::Discard))
}

async fn turns<G: Future<Output = Cancelled>>(
    exchange: &mut Exchange,
    stop: &Stop,
    limits: &mut Limits<'_, G>,
) -> Result<RawResult, Failure> {
    let mut waited: Option<AsyncFd<Socket>> = None;
    loop {
        let what = match exchange.step() {
            Step::Done(result) => return Ok(result),
            Step::Failed(failure) => return Err(failure),
            Step::Wait(what) => what,
        };
        let lost = |e: std::io::Error| Failure::Lost(e.to_string().into());
        let fd = match &waited {
            Some(fd) => fd,
            None => {
                let both = Interest::READABLE | Interest::WRITABLE;
                let socket = Socket(exchange.socket() as RawFd);
                // SAFETY: the socket is the lent connection's, which nothing closes or opens again
                // before it is given back, after this.
                let fd = unsafe { AsyncFd::register_with_interest(socket, both) }.map_err(|e| lost(e.into()))?;
                waited.insert(fd)
            }
        };
        let interest = match what {
            Wait::Read => Interest::READABLE,
            Wait::Write => Interest::WRITABLE,
            Wait::ReadOrWrite => Interest::READABLE | Interest::WRITABLE,
        };
        loop {
            let asked = stop.asked();
            let until = asked.map_or(limits.until, |(_, at)| at + GRACE);
            let mut guard = tokio::select! {
                biased;
                ready = fd.ready(interest) => ready.map_err(lost)?,
                why = limits.ended.as_mut(), if !limits.over => {
                    limits.over = true;
                    stop.cancel(why);
                    continue;
                }
                () = sleep_until(until.into()) => match asked {
                    None => {
                        stop.cancel(Cancelled::Deadline);
                        continue;
                    }
                    // Not ended in time: its connection is closed.
                    Some((Cancelled::Deadline, _)) => return Err(Failure::Deadline),
                    Some((Cancelled::ClientGone, _)) => return Err(Failure::ClientGone),
                },
            };
            // The event loop tells of a change alone, and libpq may leave bytes unread: the socket
            // itself says whether there is more.
            let ready = socket::wait(i64::from(fd.as_raw_fd()), what, Duration::ZERO).map_err(lost)?;
            if ready.read {
                exchange.readable();
            }
            if ready.read || ready.write {
                break;
            }
            guard.clear_ready();
        }
    }
}
