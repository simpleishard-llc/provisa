// One statement on one connection, waited for on the listener's event loop.

use std::future::Future;
use std::os::fd::{AsRawFd, RawFd};
use std::pin::Pin;
use std::time::{Duration, Instant};

use ops_pgexec::stop::{GRACE, LAST_ROWS};
use ops_pgexec::{socket, After, Cancelled, Exchange, Failure, RawResult, Step, Stop, Wait};
use tokio::io::unix::AsyncFd;
use tokio::io::Interest;
use tokio::sync::oneshot;
use tokio::time::{sleep_until, timeout};

/// The client a request came from, for as long as it is owed the answer.
pub trait Client {
    /// Ready when it stops sending. Dropped and called again, it loses nothing the client sent.
    fn left(&mut self) -> impl Future<Output = ()>;
    /// Sends `bytes`, waiting for the client to take them; false when it has left. Dropped
    /// unfinished, the answer cannot go on.
    fn send(&mut self, bytes: &[u8]) -> impl Future<Output = bool>;
}

/// When a request must end: at `until`, or earlier when its client has left or the server is
/// stopping.
pub struct Limits<'a, C> {
    pub until: Instant,
    pub client: &'a mut C,
    pub stopping: Pin<&'a mut (dyn Future<Output = ()> + 'a)>,
    /// One of the two has been seen.
    pub over: bool,
}

impl<C: Client> Limits<'_, C> {
    /// Why the request must end before its time; called once at most after it has said so.
    pub async fn ended(&mut self) -> Cancelled {
        let why = tokio::select! {
            () = self.client.left() => Cancelled::ClientGone,
            () = self.stopping.as_mut() => Cancelled::Deadline,
        };
        self.over = true;
        why
    }

    /// Sends `bytes` to the client, which may take its time about them, but not the request's.
    pub async fn send(&mut self, bytes: &[u8]) -> Result<(), Cancelled> {
        tokio::select! {
            biased;
            sent = self.client.send(bytes) => if sent { Ok(()) } else { Err(Cancelled::ClientGone) },
            () = self.stopping.as_mut(), if !self.over => Err(Cancelled::Deadline),
            () = sleep_until(self.until.into()) => Err(Cancelled::Deadline),
        }
    }
}

/// libpq's socket, which libpq closes.
struct Socket(RawFd);

impl AsRawFd for Socket {
    fn as_raw_fd(&self) -> RawFd {
        self.0
    }
}

/// What `work` gives, run on the module's shared pool (REQ-2445) while the event loop serves its
/// other connections. None when it panicked, or no thread could take it.
pub(crate) async fn on_the_pool<T: Send + 'static>(work: impl FnOnce() -> T + Send + 'static) -> Option<T> {
    let (done, given) = oneshot::channel();
    ops_runtime::submit(move || {
        // All that `work` held is let go before its answer is given.
        let answer = work();
        // A request that has ended takes no answer.
        let _ = done.send(answer);
    })
    .ok()?;
    given.await.ok()
}

pub(crate) fn cut_off(why: Cancelled) -> Failure {
    match why {
        Cancelled::Deadline => Failure::Deadline,
        Cancelled::ClientGone => Failure::ClientGone,
    }
}

/// What a statement gives next.
pub enum Given {
    /// Some of its rows, of a statement read in chunks.
    Rows(RawResult),
    /// Its last result.
    Last(RawResult),
}

/// One statement being run.
pub struct Running {
    /// Dropped before the exchange lets its connection go.
    waited: Option<AsyncFd<Socket>>,
    exchange: Exchange,
    stop: Stop,
}

impl Running {
    /// `stop` is the exchange's.
    pub fn new(exchange: Exchange, stop: Stop) -> Self {
        Self { waited: None, exchange, stop }
    }

    /// What it gives next. The request's deadline, or its client's leaving, ends it.
    pub async fn next<C: Client>(&mut self, limits: &mut Limits<'_, C>) -> Result<Given, Failure> {
        loop {
            // Looked at here too: rows that keep arriving leave nothing to wait for.
            match self.stop.asked() {
                None if Instant::now() >= limits.until => self.stop.cancel(Cancelled::Deadline),
                Some((why, at)) if Instant::now() >= at + GRACE => return Err(cut_off(why)),
                _ => {}
            }
            let what = match self.exchange.step() {
                Step::Rows(rows) => return Ok(Given::Rows(rows)),
                Step::Done(result) => return Ok(Given::Last(result)),
                Step::Failed(failure) => return Err(failure),
                Step::Wait(what) => what,
            };
            let lost = |e: std::io::Error| Failure::Lost(e.to_string().into());
            let fd = match &self.waited {
                Some(fd) => fd,
                None => {
                    let both = Interest::READABLE | Interest::WRITABLE;
                    let socket = Socket(self.exchange.socket() as RawFd);
                    // SAFETY: the socket is the lent connection's, which nothing closes or opens
                    // again before it is given back, after this.
                    let fd = unsafe { AsyncFd::register_with_interest(socket, both) }.map_err(|e| lost(e.into()))?;
                    self.waited.insert(fd)
                }
            };
            let interest = match what {
                Wait::Read => Interest::READABLE,
                Wait::Write => Interest::WRITABLE,
                Wait::ReadOrWrite => Interest::READABLE | Interest::WRITABLE,
            };
            loop {
                let asked = self.stop.asked();
                let until = asked.map_or(limits.until, |(_, at)| at + GRACE);
                let over = limits.over;
                let mut guard = tokio::select! {
                    biased;
                    ready = fd.ready(interest) => ready.map_err(lost)?,
                    why = limits.ended(), if !over => {
                        self.stop.cancel(why);
                        continue;
                    }
                    () = sleep_until(until.into()) => match asked {
                        None => {
                            self.stop.cancel(Cancelled::Deadline);
                            continue;
                        }
                        // Not ended in time: its connection is closed.
                        Some((why, _)) => return Err(cut_off(why)),
                    },
                };
                // The event loop tells of a change alone, and libpq may leave bytes unread: the
                // socket itself says whether there is more.
                let ready = socket::wait(i64::from(fd.as_raw_fd()), what, Duration::ZERO).map_err(lost)?;
                if ready.read {
                    self.exchange.readable();
                }
                if ready.read || ready.write {
                    break;
                }
                guard.clear_ready();
            }
        }
    }

    /// Reads no more of it. One the server has ended ends by itself, since a cancel would outlive
    /// it and take the connection with it; any other is cancelled, and what it still sends is
    /// dropped.
    pub async fn abandon<C: Client>(&mut self, limits: &mut Limits<'_, C>) {
        if self.stop.asked().is_none() {
            let rest = async { while let Ok(Given::Rows(_)) = self.next(limits).await {} };
            if timeout(LAST_ROWS, rest).await.is_ok() {
                return;
            }
        }
        self.stop.cancel(Cancelled::Deadline);
        while let Ok(Given::Rows(_)) = self.next(limits).await {}
    }

    /// What its connection is fit for, now that it has ended.
    pub async fn over(self) -> After {
        let Self { waited, mut exchange, stop } = self;
        drop(waited);
        if stop.asked().is_none() {
            return exchange.after();
        }
        // It waits for the cancel request to have been sent, which the pool was given before this.
        on_the_pool(move || exchange.after()).await.unwrap_or(After::Discard)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn work_on_the_pool_lets_go_of_what_it_held_before_its_answer_is_given() {
        struct Slow(std::sync::Arc<std::sync::atomic::AtomicBool>);
        impl Drop for Slow {
            fn drop(&mut self) {
                std::thread::sleep(Duration::from_millis(50));
                self.0.store(true, std::sync::atomic::Ordering::SeqCst);
            }
        }
        let gone = std::sync::Arc::default();
        let mut held = Slow(std::sync::Arc::clone(&gone));
        let on = on_the_pool(move || {
            let _held = &mut held;
            std::thread::current().name().map(str::to_owned)
        });
        let on = on.await.flatten().expect("a named thread");
        assert!(on.starts_with("provisa-pool"), "{on}");
        assert!(gone.load(std::sync::atomic::Ordering::SeqCst), "still held");
    }

    #[tokio::test]
    async fn work_that_panics_gives_nothing() {
        assert_eq!(on_the_pool(|| -> u8 { panic!("the work's panic") }).await, None);
    }
}
