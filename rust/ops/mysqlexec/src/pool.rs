// The source's one pool of connections (REQ-1882): at most `most`, the last returned lent first,
// a caller waiting its turn in arrival order for at most the wait it is given (the Python driver
// gives min(10 s, the time its request has left), as BlockingPool waits). The pool ages its
// connections: one older than `lifetime` is closed instead of kept, and one idle past `idle` is
// closed while more than `least` are open, so a server's own idle timeout never closes one the
// pool still holds.

use std::collections::VecDeque;
use std::sync::{Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use crate::conn::Conn;
use crate::{Error, Opts, Result};

/// How long a connection is kept from its opening (psycopg's max_lifetime).
pub const LIFETIME: Duration = Duration::from_secs(3600);
/// How long one past the smallest size may stay idle (psycopg's max_idle).
pub const IDLE: Duration = Duration::from_secs(600);

struct Inner {
    idle: Vec<Conn>,
    /// Open or being opened: lent, idle, or a place granted to a caller that is connecting.
    open: usize,
    closed: bool,
    /// The callers waiting, in arrival order.
    queue: VecDeque<u64>,
    next: u64,
}

pub struct Pool {
    opts: Opts,
    least: usize,
    most: usize,
    lifetime: Duration,
    idle: Duration,
    inner: Mutex<Inner>,
    turn: Condvar,
}

impl Pool {
    /// A pool for `opts` with `least` connections opened now, so an unreachable source fails at
    /// registration, as the Python driver's does.
    pub fn new(opts: Opts, least: usize, most: usize) -> Result<Pool> {
        Self::with_ageing(opts, least, most, LIFETIME, IDLE)
    }

    pub fn with_ageing(opts: Opts, least: usize, most: usize, lifetime: Duration, idle: Duration) -> Result<Pool> {
        let most = most.max(1);
        let least = least.max(1).min(most);
        let mut opened = Vec::with_capacity(least);
        for _ in 0..least {
            opened.push(Conn::connect(&opts)?);
        }
        Ok(Pool {
            opts,
            least,
            most,
            lifetime,
            idle,
            inner: Mutex::new(Inner { open: opened.len(), idle: opened, closed: false, queue: VecDeque::new(), next: 0 }),
            turn: Condvar::new(),
        })
    }

    pub fn opts(&self) -> &Opts {
        &self.opts
    }

    pub fn most(&self) -> usize {
        self.most
    }

    fn inner(&self) -> MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// (open, idle).
    pub fn counts(&self) -> (usize, usize) {
        let inner = self.inner();
        (inner.open, inner.idle.len())
    }

    /// A connection, waiting at most `wait` for one. One that has aged out is closed on the way.
    pub fn lend(&self, wait: Duration) -> Result<Conn> {
        let until = Instant::now() + wait;
        let mut inner = self.inner();
        let ticket = inner.next;
        inner.next += 1;
        inner.queue.push_back(ticket);
        let mut aged = Vec::new();
        let outcome = loop {
            if inner.closed {
                break Err(Error::Closed(format!("{}: pool is closed", self.opts.name())));
            }
            if inner.queue.front() == Some(&ticket) {
                if let Some(conn) = self.take_idle(&mut inner, &mut aged) {
                    break Ok(Some(conn));
                }
                if inner.open < self.most {
                    inner.open += 1;
                    break Ok(None);
                }
            }
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() {
                break Err(Error::PoolTimeout(format!(
                    "{}: no connection returned within {:.1}s (all {} checked out)",
                    self.opts.name(),
                    wait.as_secs_f64(),
                    self.most
                )));
            }
            inner = self.turn.wait_timeout(inner, left).unwrap_or_else(PoisonError::into_inner).0;
        };
        inner.queue.retain(|t| *t != ticket);
        drop(inner);
        self.turn.notify_all();
        for conn in aged {
            conn.close();
        }
        match outcome? {
            Some(conn) => Ok(conn),
            None => Conn::connect(&self.opts).inspect_err(|_| self.freed()),
        }
    }

    /// The idle connection returned last that has not aged out; the aged ones go to `aged`.
    fn take_idle(&self, inner: &mut Inner, aged: &mut Vec<Conn>) -> Option<Conn> {
        while let Some(conn) = inner.idle.pop() {
            let old = conn.born.elapsed() >= self.lifetime;
            let stale = conn.used.elapsed() >= self.idle && inner.open > self.least;
            if old || stale {
                inner.open -= 1;
                aged.push(conn);
                continue;
            }
            return Some(conn);
        }
        None
    }

    fn freed(&self) {
        self.inner().open -= 1;
        self.turn.notify_all();
    }

    /// A connection back from its caller: kept when it can serve the next statement and has not
    /// aged out, else closed.
    pub fn give_back(&self, conn: Conn) {
        let mut inner = self.inner();
        if !inner.closed && conn.reusable() && conn.born.elapsed() < self.lifetime {
            inner.idle.push(conn);
            drop(inner);
            self.turn.notify_all();
            return;
        }
        inner.open -= 1;
        drop(inner);
        self.turn.notify_all();
        conn.close();
    }

    /// A connection whose state is unknown (its statement cancelled or cut off): closed.
    pub fn discard(&self, conn: Conn) {
        self.freed();
        conn.close();
    }

    /// End the statement running on server thread `thread_id`: `KILL QUERY` from a connection of
    /// its own, opened for it and closed after (REQ-1882: MySQL has no cancel in the protocol).
    pub fn kill(&self, thread_id: u32) -> Result<()> {
        let mut killer = Conn::connect(&Opts { session: Vec::new(), ..self.opts.clone() })?;
        let done = killer.run(format!("KILL QUERY {thread_id}").as_bytes());
        killer.close();
        done
    }

    /// Close every idle connection; one still lent is closed as it comes back.
    pub fn close(&self) {
        let mut inner = self.inner();
        inner.closed = true;
        let idle = std::mem::take(&mut inner.idle);
        inner.open -= idle.len();
        drop(inner);
        self.turn.notify_all();
        for conn in idle {
            conn.close();
        }
    }
}

impl Drop for Pool {
    fn drop(&mut self) {
        self.close();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::conn::Started;
    use crate::fake::{self, Rows, PASSWORD};
    use crate::result::field_type::{LONG, VAR_STRING};
    use crate::Error;
    use std::collections::HashMap;
    use std::sync::atomic::Ordering;
    use std::sync::Arc;
    use std::thread;

    fn opts(port: u16, password: &[u8]) -> Opts {
        Opts {
            host: "127.0.0.1".into(),
            port,
            user: "provisa".into(),
            password: password.to_vec(),
            database: Some("db".into()),
            trusted: None,
            session: vec!["SET NAMES utf8mb4".into(), "SET time_zone = '+00:00'".into()],
            connect_timeout: Duration::from_secs(5),
        }
    }

    fn numbers(n: usize) -> HashMap<String, Rows> {
        let rows = (0..n).map(|i| vec![Some(i.to_string().into_bytes()), if i % 2 == 0 { None } else { Some(b"odd".to_vec()) }]).collect();
        HashMap::from([("SELECT n, s FROM t".to_string(), Rows { columns: vec![("n", LONG, 63), ("s", VAR_STRING, 45)], rows })])
    }

    #[test]
    fn a_connection_sets_the_drivers_session_and_turns_autocommit_on() {
        let server = fake::start("mysql_native_password", HashMap::new());
        let pool = Pool::new(opts(server.port, PASSWORD), 1, 2).unwrap();
        let said: Vec<String> = server.log.lock().unwrap().iter().map(|(_, s)| s.clone()).collect();
        assert_eq!(said, ["SET NAMES utf8mb4", "SET time_zone = '+00:00'", "SET AUTOCOMMIT = 1"]);
        drop(pool);
    }

    #[test]
    fn a_wrong_password_is_the_servers_refusal() {
        let server = fake::start("mysql_native_password", HashMap::new());
        let Err(Error::Server { code, message, .. }) = Pool::new(opts(server.port, b"wrong"), 1, 1) else { panic!("signed in") };
        assert_eq!((code, message.as_str()), (1045, "Access denied for user"));
    }

    #[test]
    fn caching_sha2_signs_in_by_its_fast_path() {
        let server = fake::start("caching_sha2_password", numbers(1));
        let pool = Pool::new(opts(server.port, PASSWORD), 1, 1).unwrap();
        let mut conn = pool.lend(Duration::from_secs(1)).unwrap();
        assert_eq!(conn.query(b"SELECT n, s FROM t").unwrap().unwrap().rows(), 1);
        pool.give_back(conn);
    }

    #[test]
    fn rows_arrive_in_batches_and_the_connection_goes_back_after_the_last() {
        let server = fake::start("mysql_native_password", numbers(2500));
        let pool = Pool::new(opts(server.port, PASSWORD), 1, 1).unwrap();
        let mut conn = pool.lend(Duration::from_secs(1)).unwrap();
        let Started::Rows(columns) = conn.start(b"SELECT n, s FROM t").unwrap() else { panic!() };
        assert_eq!(columns.iter().map(|c| c.name.as_str()).collect::<Vec<_>>(), ["n", "s"]);
        let mut sizes = Vec::new();
        let mut last = None;
        while conn.in_rows() {
            let batch = conn.next_rows(1000).unwrap();
            sizes.push(batch.rows());
            if batch.rows() > 0 {
                last = Some((batch.cell(batch.rows() - 1, 0).unwrap().to_vec(), batch.cell(0, 1).map(<[u8]>::to_vec)));
            }
        }
        assert_eq!(sizes, [1000, 1000, 500]);
        assert_eq!(last, Some((b"2499".to_vec(), None)));
        assert!(conn.reusable());
        pool.give_back(conn);
        assert_eq!(pool.counts(), (1, 1));
    }

    #[test]
    fn a_refusal_keeps_the_connection_and_a_write_says_what_it_changed() {
        let server = fake::start("mysql_native_password", HashMap::new());
        let pool = Pool::new(opts(server.port, PASSWORD), 1, 1).unwrap();
        let mut conn = pool.lend(Duration::from_secs(1)).unwrap();
        let Err(Error::Server { code, sqlstate, .. }) = conn.query(b"SELECT * FROM missing") else { panic!() };
        assert_eq!((code, sqlstate.as_deref()), (1146, Some("42S02")));
        assert!(conn.reusable());
        let Err(done) = conn.query(b"INSERT INTO t VALUES (1), (2), (3)").unwrap() else { panic!() };
        assert_eq!((done.affected, done.insert_id), (3, 41));
        pool.give_back(conn);
    }

    #[test]
    fn a_connection_inside_a_transaction_is_closed_and_never_lent_again() {
        let server = fake::start("mysql_native_password", HashMap::new());
        let pool = Pool::new(opts(server.port, PASSWORD), 1, 1).unwrap();
        let mut conn = pool.lend(Duration::from_secs(1)).unwrap();
        let first = conn.thread_id;
        conn.run(b"CALL leaves()").unwrap();
        assert!(conn.in_transaction() && !conn.reusable());
        pool.give_back(conn);
        assert_eq!(pool.counts(), (0, 0));
        let mut conn = pool.lend(Duration::from_secs(1)).unwrap();
        assert_ne!(conn.thread_id, first);
        // One that ended its transaction is kept.
        conn.run(b"CALL leaves()").unwrap();
        conn.run(b"ROLLBACK").unwrap();
        pool.give_back(conn);
        assert_eq!(pool.counts(), (1, 1));
    }

    #[test]
    fn a_ping_tells_of_the_transaction_an_error_did_not() {
        let server = fake::start("mysql_native_password", HashMap::new());
        let pool = Pool::new(opts(server.port, PASSWORD), 1, 1).unwrap();
        let mut conn = pool.lend(Duration::from_secs(1)).unwrap();
        assert!(conn.query(b"CALL fails()").is_err());
        assert!(!conn.in_transaction());
        conn.ping().unwrap();
        assert!(conn.in_transaction() && conn.autocommit());
        conn.run(b"ROLLBACK").unwrap();
        conn.run(b"CALL manual()").unwrap();
        conn.ping().unwrap();
        assert!(!conn.in_transaction() && !conn.autocommit());
        pool.give_back(conn);
    }

    #[test]
    fn kill_ends_a_running_statement_from_a_second_connection() {
        let server = fake::start("mysql_native_password", HashMap::new());
        let pool = Arc::new(Pool::new(opts(server.port, PASSWORD), 1, 2).unwrap());
        let mut conn = pool.lend(Duration::from_secs(1)).unwrap();
        let victim = conn.thread_id;
        let killer = {
            let pool = pool.clone();
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(100));
                pool.kill(victim).unwrap();
            })
        };
        let Err(Error::Server { code, .. }) = conn.query(b"SELECT SLEEP(60)") else { panic!("not killed") };
        assert_eq!(code, 1317);
        killer.join().unwrap();
        let log = server.log.lock().unwrap();
        assert!(log.iter().any(|(id, s)| *id != victim && s == &format!("KILL QUERY {victim}")), "{log:?}");
        // The killer's connection runs no session statements and is not the pool's.
        drop(log);
        pool.discard(conn);
        assert_eq!(pool.counts(), (0, 0));
    }

    #[test]
    fn a_caller_waits_for_a_returned_connection_and_one_past_its_wait_is_told_so() {
        let server = fake::start("mysql_native_password", HashMap::new());
        let pool = Arc::new(Pool::new(opts(server.port, PASSWORD), 1, 1).unwrap());
        let held = pool.lend(Duration::from_secs(1)).unwrap();
        let Err(Error::PoolTimeout(m)) = pool.lend(Duration::from_millis(50)) else { panic!("lent past most") };
        assert_eq!(m, format!("mysql:127.0.0.1:{}/db: no connection returned within 0.1s (all 1 checked out)", server.port));
        let waiter = {
            let pool = pool.clone();
            thread::spawn(move || pool.lend(Duration::from_secs(5)).map(|c| c.thread_id))
        };
        thread::sleep(Duration::from_millis(50));
        let id = held.thread_id;
        pool.give_back(held);
        assert_eq!(waiter.join().unwrap().unwrap(), id);
        assert_eq!(server.opened.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn a_connection_past_its_lifetime_is_closed_and_another_opened() {
        let server = fake::start("mysql_native_password", HashMap::new());
        let pool = Pool::with_ageing(opts(server.port, PASSWORD), 1, 1, Duration::ZERO, IDLE).unwrap();
        let first = pool.lend(Duration::from_secs(1)).unwrap().thread_id;
        assert_eq!(pool.counts(), (1, 0));
        let conn = pool.lend(Duration::from_millis(10));
        assert!(matches!(conn, Err(Error::PoolTimeout(_))));
        let pool = Pool::with_ageing(opts(server.port, PASSWORD), 1, 1, Duration::ZERO, IDLE).unwrap();
        let c = pool.lend(Duration::from_secs(1)).unwrap();
        assert_ne!(c.thread_id, first);
        pool.give_back(c);
        // aged out on return: closed, its place free
        assert_eq!(pool.counts(), (0, 0));
    }

    #[test]
    fn an_idle_connection_past_the_smallest_size_is_closed() {
        let server = fake::start("mysql_native_password", HashMap::new());
        let pool = Pool::with_ageing(opts(server.port, PASSWORD), 1, 2, LIFETIME, Duration::ZERO).unwrap();
        let a = pool.lend(Duration::from_secs(1)).unwrap();
        let b = pool.lend(Duration::from_secs(1)).unwrap();
        pool.give_back(a);
        pool.give_back(b);
        assert_eq!(pool.counts(), (2, 2));
        let c = pool.lend(Duration::from_secs(1)).unwrap();
        // one was idle past `idle` while two were open: closed; the other, at the smallest size, kept
        assert_eq!(pool.counts(), (1, 0));
        pool.give_back(c);
    }

    fn tls_opts(port: u16, trusted: Vec<Vec<u8>>) -> Opts {
        Opts { host: "localhost".into(), trusted: Some(trusted), ..opts(port, PASSWORD) }
    }

    #[test]
    fn over_tls_the_certificate_is_checked_and_caching_sha2_signs_in_in_full() {
        let server = fake::start_tls(numbers(3));
        let pool = Pool::new(tls_opts(server.port, vec![fake::tls::CA.to_vec()]), 1, 1).unwrap();
        let mut conn = pool.lend(Duration::from_secs(1)).unwrap();
        assert_eq!(conn.query(b"SELECT n, s FROM t").unwrap().unwrap().rows(), 3);
        pool.give_back(conn);
    }

    #[test]
    fn a_certificate_no_trusted_authority_signed_is_refused() {
        let server = fake::start_tls(HashMap::new());
        let Err(Error::Client { code, .. }) = Pool::new(tls_opts(server.port, vec![]), 1, 1) else { panic!("trusted") };
        assert_eq!(code, crate::cr::SSL_CONNECTION_ERROR);
    }

    #[test]
    fn tls_from_a_server_that_offers_none_is_refused() {
        let server = fake::start("mysql_native_password", HashMap::new());
        let Err(Error::Client { code, message }) = Pool::new(tls_opts(server.port, vec![fake::tls::CA.to_vec()]), 1, 1)
        else {
            panic!("connected without TLS")
        };
        assert_eq!((code, message.as_str()), (crate::cr::SSL_CONNECTION_ERROR, "SSL is required but the server doesn't support it"));
    }
}
