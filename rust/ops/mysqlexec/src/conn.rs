// One connection: open and signed in with the session the Python driver sets, then one statement
// at a time by the text protocol (COM_QUERY), its rows read as many at a time as the caller asks,
// so a large answer is held one batch at a time and a reader that stops taking rows stops the
// server (it waits on the socket).

use std::net::{TcpStream, ToSocketAddrs};
use std::sync::Arc;
use std::time::Instant;

use crate::auth::{handshake, sign_in};
use crate::result::{Column, RawResult};
use crate::wire::{lenenc, Wire};
use crate::{cr, Error, Opts, Result};

const COM_QUERY: u8 = 0x03;
const COM_QUIT: u8 = 0x01;
const COM_PING: u8 = 0x0E;
/// SERVER_STATUS_IN_TRANS.
const IN_TRANSACTION: u16 = 0x0001;
/// SERVER_STATUS_AUTOCOMMIT.
const AUTOCOMMIT: u16 = 0x0002;
/// SERVER_MORE_RESULTS_EXISTS.
const MORE_RESULTS: u16 = 0x0008;
/// SERVER_STATUS_NO_BACKSLASH_ESCAPES.
const NO_BACKSLASH_ESCAPES: u16 = 0x0200;

/// A statement that changed rows, or answered none: what its OK said.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Done {
    pub affected: u64,
    pub insert_id: u64,
}

/// What a statement began with: its columns, whose rows follow, or its end.
#[derive(Debug)]
pub enum Started {
    Rows(Arc<[Column]>),
    Done(Done),
}

#[derive(Debug, PartialEq, Eq)]
enum State {
    Idle,
    /// A result's rows are still arriving.
    Rows,
    /// Its protocol state is unknown: it is closed, never lent again.
    Broken,
}

pub struct Conn {
    wire: Wire,
    pub thread_id: u32,
    pub server_version: String,
    status: u16,
    state: State,
    columns: Option<Arc<[Column]>>,
    pub born: Instant,
    pub used: Instant,
}

/// A server's error packet as pymysql.err.raise_mysql_exception reads it.
pub fn server_error(data: &[u8]) -> Error {
    if data.len() < 3 {
        return Error::malformed("a short error packet");
    }
    let code = i16::from_le_bytes([data[1], data[2]]);
    let (sqlstate, text) = if data.get(3) == Some(&b'#') && data.len() >= 9 {
        (Some(String::from_utf8_lossy(&data[4..9]).into_owned()), &data[9..])
    } else {
        (None, &data[3.min(data.len())..])
    };
    Error::Server { code, sqlstate, message: String::from_utf8_lossy(text).into_owned() }
}

fn is_eof(packet: &[u8]) -> bool {
    packet.first() == Some(&0xFE) && packet.len() < 9
}

impl Conn {
    /// Open, sign in and set the session (`opts.session`, then autocommit on, as PyMySQL's
    /// `autocommit=True` does when the server's status says it is off).
    pub fn connect(opts: &Opts) -> Result<Conn> {
        let socket = open(opts)?;
        let mut wire = Wire::new(socket);
        let hs = handshake(&wire.read()?)?;
        let status = sign_in(&mut wire, opts, &hs)?;
        let now = Instant::now();
        let mut conn = Conn {
            wire,
            thread_id: hs.thread_id,
            server_version: hs.version,
            status: if status != 0 { status } else { hs.status },
            state: State::Idle,
            columns: None,
            born: now,
            used: now,
        };
        for statement in &opts.session {
            conn.run(statement.as_bytes())?;
        }
        if conn.status & AUTOCOMMIT == 0 {
            conn.run(b"SET AUTOCOMMIT = 1")?;
        }
        Ok(conn)
    }

    /// Whether the server reads a backslash in a string as itself (sql_mode
    /// NO_BACKSLASH_ESCAPES): how a value is written into a statement for it.
    pub fn no_backslash_escapes(&self) -> bool {
        self.status & NO_BACKSLASH_ESCAPES != 0
    }

    /// Whether it can serve the next statement: not broken, no result left unread, and not inside
    /// a transaction, in which another caller's write would be answered and never committed.
    pub fn reusable(&self) -> bool {
        self.state == State::Idle && !self.in_transaction()
    }

    /// Whether the server last said a transaction is open. An error says nothing of one: `ping`
    /// asks.
    pub fn in_transaction(&self) -> bool {
        self.status & IN_TRANSACTION != 0
    }

    /// Whether the server last said each statement commits by itself.
    pub fn autocommit(&self) -> bool {
        self.status & AUTOCOMMIT != 0
    }

    /// Ask the server for its status (COM_PING), which runs no statement.
    pub fn ping(&mut self) -> Result<()> {
        if self.state != State::Idle {
            return Err(Error::client(cr::MALFORMED_PACKET, "a ping sent before the last statement's rows were read"));
        }
        self.wire.reset();
        let answered = self.wire.write(&[COM_PING]).and_then(|()| self.result());
        match answered {
            Ok(_) => Ok(()),
            Err(e) => self.broken(e),
        }
    }

    /// Whether a result's rows are still arriving.
    pub fn in_rows(&self) -> bool {
        self.state == State::Rows
    }

    fn broken<T>(&mut self, e: Error) -> Result<T> {
        if !e.keeps_connection() {
            self.state = State::Broken;
        }
        Err(e)
    }

    /// Send `sql` and read to its first result: its columns, or its end.
    pub fn start(&mut self, sql: &[u8]) -> Result<Started> {
        if self.state != State::Idle {
            return Err(Error::client(cr::MALFORMED_PACKET, "a statement sent before the last one's rows were read"));
        }
        self.used = Instant::now();
        let sent = self.send(sql);
        match sent.and_then(|()| self.result()) {
            Ok(s) => Ok(s),
            Err(e) => self.broken(e),
        }
    }

    fn send(&mut self, sql: &[u8]) -> Result<()> {
        self.wire.reset();
        let mut packet = Vec::with_capacity(sql.len() + 1);
        packet.push(COM_QUERY);
        packet.extend_from_slice(sql);
        self.wire.write(&packet)
    }

    /// The next result's head.
    fn result(&mut self) -> Result<Started> {
        let first = self.wire.read()?;
        match first.first() {
            Some(0x00) => {
                let done = self.ok(&first)?;
                self.more()?;
                Ok(Started::Done(done))
            }
            Some(0xFF) => Err(server_error(&first)),
            Some(0xFB) => {
                // LOCAL INFILE, which the client never offers (CLIENT.LOCAL_FILES unset).
                self.state = State::Broken;
                Err(Error::malformed("a LOCAL INFILE request the client did not offer"))
            }
            Some(_) => {
                let (count, _) = lenenc(&first, 0)?;
                let count = count.ok_or_else(|| Error::malformed("a NULL column count"))? as usize;
                let mut columns = Vec::with_capacity(count);
                for _ in 0..count {
                    columns.push(Column::parse(&self.wire.read()?)?);
                }
                let eof = self.wire.read()?;
                if !is_eof(&eof) {
                    return Err(Error::malformed("expected EOF after the column definitions"));
                }
                let columns: Arc<[Column]> = columns.into();
                self.columns = Some(columns.clone());
                self.state = State::Rows;
                Ok(Started::Rows(columns))
            }
            None => Err(Error::malformed("an empty packet")),
        }
    }

    fn ok(&mut self, packet: &[u8]) -> Result<Done> {
        let (affected, a) = lenenc(packet, 1)?;
        let (insert_id, b) = lenenc(packet, 1 + a)?;
        let at = 1 + a + b;
        if let Some(s) = packet.get(at..at + 2) {
            self.status = u16::from_le_bytes([s[0], s[1]]);
        }
        Ok(Done { affected: affected.unwrap_or(0), insert_id: insert_id.unwrap_or(0) })
    }

    /// Results after the first (a procedure's), read and dropped as PyMySQL's cursor drops them
    /// when it closes, so the connection is ready for the next statement.
    fn more(&mut self) -> Result<()> {
        while self.status & MORE_RESULTS != 0 {
            self.status &= !MORE_RESULTS;
            if let Started::Rows(columns) = self.result()? {
                let mut sink = RawResult::new(columns);
                while self.state == State::Rows {
                    sink = RawResult::new(sink.columns().clone());
                    self.read_rows(&mut sink, 1024)?;
                }
            }
        }
        self.state = State::Idle;
        Ok(())
    }

    /// Up to `most` more rows of the result being read; fewer, or none, once it has ended.
    pub fn next_rows(&mut self, most: usize) -> Result<RawResult> {
        let columns = match (&self.state, &self.columns) {
            (State::Rows, Some(c)) => c.clone(),
            (State::Idle, Some(c)) => return Ok(RawResult::new(c.clone())),
            _ => return Err(Error::client(cr::MALFORMED_PACKET, "no result is being read")),
        };
        let mut out = RawResult::new(columns);
        match self.read_rows(&mut out, most) {
            Ok(()) => Ok(out),
            Err(e) => self.broken(e),
        }
    }

    fn read_rows(&mut self, out: &mut RawResult, most: usize) -> Result<()> {
        for _ in 0..most {
            let base = out.buf_mut().len();
            self.wire.read_into(out.buf_mut())?;
            let first = out.buf_mut()[base..].first().copied();
            let ended = match first {
                Some(0xFE) if out.buf_mut().len() - base < 9 => {
                    let tail = out.buf_mut().split_off(base);
                    if let Some(s) = tail.get(3..5) {
                        self.status = u16::from_le_bytes([s[0], s[1]]);
                    }
                    true
                }
                Some(0xFF) => {
                    let tail = out.buf_mut().split_off(base);
                    // An error ends the result (a statement killed mid-answer: 1317).
                    self.state = State::Idle;
                    return Err(server_error(&tail));
                }
                _ => {
                    out.index_row(base)?;
                    false
                }
            };
            if ended {
                self.state = State::Idle;
                return self.more();
            }
        }
        Ok(())
    }

    /// The whole of a statement's first result: its rows, or what its OK said.
    pub fn query(&mut self, sql: &[u8]) -> Result<std::result::Result<RawResult, Done>> {
        match self.start(sql)? {
            Started::Done(done) => Ok(Err(done)),
            Started::Rows(columns) => {
                let mut all = RawResult::new(columns);
                while self.state == State::Rows {
                    if let Err(e) = self.read_rows(&mut all, usize::MAX) {
                        return self.broken(e);
                    }
                }
                Ok(Ok(all))
            }
        }
    }

    /// A statement whose answer is not wanted (the session's settings).
    pub fn run(&mut self, sql: &[u8]) -> Result<()> {
        self.query(sql).map(|_| ())
    }

    /// Close: say goodbye when it is idle, then shut the socket.
    pub fn close(mut self) {
        if self.state == State::Idle {
            self.wire.reset();
            // A goodbye the socket cannot take changes nothing: the socket is shut next.
            let _goodbye_is_not_waited_for = self.wire.write(&[COM_QUIT]);
        }
        self.wire.shut();
    }
}

/// The socket, as PyMySQL's `socket.create_connection` opens it: each address the name resolves
/// to in turn, each within the connect timeout.
fn open(opts: &Opts) -> Result<TcpStream> {
    let failed = |e: &dyn std::fmt::Display| {
        Error::client(cr::CONN_HOST_ERROR, format!("Can't connect to MySQL server on '{}' ({e})", opts.host))
    };
    let addrs = (opts.host.as_str(), opts.port).to_socket_addrs().map_err(|e| failed(&e))?;
    let mut last: Option<std::io::Error> = None;
    for addr in addrs {
        match TcpStream::connect_timeout(&addr, opts.connect_timeout) {
            Ok(s) => {
                s.set_nodelay(true).map_err(|e| failed(&e))?;
                return Ok(s);
            }
            Err(e) => last = Some(e),
        }
    }
    Err(match last {
        Some(e) => failed(&e),
        None => failed(&"the name resolves to no address"),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_error_packet_reads_as_pymysql_reads_it() {
        let mut p = vec![0xFF];
        p.extend_from_slice(&1146u16.to_le_bytes());
        p.extend_from_slice(b"#42S02Table 'x' doesn't exist");
        let Error::Server { code, sqlstate, message } = server_error(&p) else { panic!() };
        assert_eq!((code, sqlstate.as_deref(), message.as_str()), (1146, Some("42S02"), "Table 'x' doesn't exist"));
        let mut q = vec![0xFF];
        q.extend_from_slice(&1040u16.to_le_bytes());
        q.extend_from_slice(b"Too many connections");
        let Error::Server { sqlstate, message, .. } = server_error(&q) else { panic!() };
        assert_eq!((sqlstate, message.as_str()), (None, "Too many connections"));
    }

    #[test]
    fn an_unreachable_server_is_pymysqls_2003() {
        // Bound for the whole test and never listening: a connect is refused, and no server of a
        // test running beside this one is given the port. SO_REUSEADDR stays off, or one could be.
        let held = socket2::Socket::new(socket2::Domain::IPV4, socket2::Type::STREAM, None).unwrap();
        held.bind(&std::net::SocketAddr::from(([127, 0, 0, 1], 0)).into()).unwrap();
        let port = held.local_addr().unwrap().as_socket().unwrap().port();
        let opts = Opts {
            host: "127.0.0.1".into(),
            port,
            user: "u".into(),
            password: vec![],
            database: None,
            trusted: None,
            session: vec![],
            connect_timeout: std::time::Duration::from_secs(2),
        };
        let taken = std::net::TcpListener::bind(("127.0.0.1", port)).map_err(|e| e.kind());
        assert!(matches!(taken, Err(std::io::ErrorKind::AddrInUse)), "another test's server was given the port: {taken:?}");
        let Err(Error::Client { code, message }) = Conn::connect(&opts) else { panic!("connected") };
        assert_eq!(code, cr::CONN_HOST_ERROR);
        assert!(message.starts_with("Can't connect to MySQL server on '127.0.0.1' ("), "{message}");
        drop(held);
    }
}
