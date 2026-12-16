// REQ-2415: the MySQL driver in Rust (docs/arch/compiled-operations.md, "MySQL execute"). It owns
// its connections (connect, TLS, sign-in, pool, ageing), runs one statement up to the request
// deadline, cancels it with KILL QUERY from a second connection (REQ-1882), reads a large answer as
// it arrives (REQ-1190), and gives back the raw result the encoders read (rust/encoders/json
// myraw.rs), so no Python object is built for a value.
//
// The client speaks what PyMySQL speaks, so a statement's answer is the same bytes: the text
// protocol (COM_QUERY, values written into the statement by the caller), the same capability
// flags, utf8mb4, the session the Python driver sets (SET NAMES, its time zone, autocommit) and
// the same sign-in methods.

use std::fmt;
use std::io;

pub mod auth;
pub mod conn;
pub mod pool;
pub mod result;
pub mod value;
pub mod wire;

#[cfg(test)]
mod fake;

#[cfg(feature = "python")]
pub mod python;

pub use conn::{Conn, Done, Started};
pub use pool::Pool;
pub use result::{Column, RawResult, Rule};

/// PyMySQL's client error numbers (pymysql.constants.CR) this client raises the same way.
pub mod cr {
    /// Can't connect to MySQL server.
    pub const CONN_HOST_ERROR: u16 = 2003;
    /// Lost connection to MySQL server during query.
    pub const SERVER_LOST: u16 = 2013;
    /// SSL connection error.
    pub const SSL_CONNECTION_ERROR: u16 = 2026;
    /// Malformed packet.
    pub const MALFORMED_PACKET: u16 = 2027;
    /// Authentication plugin cannot be loaded.
    pub const AUTH_PLUGIN_CANNOT_LOAD: u16 = 2059;
}

/// Why a statement or a connection failed.
#[derive(Debug)]
pub enum Error {
    /// The server refused: its error packet, as PyMySQL raises it (`err.raise_mysql_exception`).
    Server { code: i16, sqlstate: Option<String>, message: String },
    /// The client gave up, with PyMySQL's own error number (`cr`); the connection is not kept.
    Client { code: u16, message: String },
    /// No connection was returned within the wait: the pool's name, the wait and its size.
    PoolTimeout(String),
    /// The pool was closed.
    Closed(String),
}

pub type Result<T> = std::result::Result<T, Error>;

impl Error {
    pub(crate) fn client(code: u16, message: impl Into<String>) -> Self {
        Error::Client { code, message: message.into() }
    }

    pub(crate) fn lost(e: &io::Error) -> Self {
        Error::client(cr::SERVER_LOST, format!("Lost connection to MySQL server during query ({e})"))
    }

    pub(crate) fn malformed(what: &str) -> Self {
        Error::client(cr::MALFORMED_PACKET, format!("Malformed packet: {what}"))
    }

    /// Whether the connection it happened on can serve another statement: only a server's refusal
    /// of the statement leaves it in a known state.
    pub fn keeps_connection(&self) -> bool {
        matches!(self, Error::Server { .. })
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Server { code, message, .. } => write!(f, "({code}, {message:?})"),
            Error::Client { code, message } => write!(f, "({code}, {message:?})"),
            Error::PoolTimeout(m) | Error::Closed(m) => f.write_str(m),
        }
    }
}

/// Where a source is and who signs in to it. `Debug` shows no password (rule 6).
#[derive(Clone)]
pub struct Opts {
    pub host: String,
    pub port: u16,
    pub user: String,
    pub password: Vec<u8>,
    pub database: Option<String>,
    /// The certificate authorities a server's certificate is checked against, each as DER; None
    /// for a connection without TLS. With TLS the server must offer it, and its certificate must
    /// name `host` (Python's `ssl.create_default_context()`).
    pub trusted: Option<Vec<Vec<u8>>>,
    /// The statements each new connection runs after it signs in, in order.
    pub session: Vec<String>,
    /// How long a connect waits for the server (PyMySQL's connect_timeout).
    pub connect_timeout: std::time::Duration,
}

impl fmt::Debug for Opts {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Opts")
            .field("host", &self.host)
            .field("port", &self.port)
            .field("user", &self.user)
            .field("password", &"hidden")
            .field("database", &self.database)
            .field("tls", &self.trusted.is_some())
            .field("session", &self.session)
            .finish()
    }
}

impl Opts {
    /// The pool's name, as the Python driver's pool is named.
    pub fn name(&self) -> String {
        format!("mysql:{}:{}/{}", self.host, self.port, self.database.as_deref().unwrap_or(""))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn opts_never_show_the_password() {
        let opts = Opts {
            host: "h".into(),
            port: 3306,
            user: "u".into(),
            password: b"not-shown-anywhere".to_vec(),
            database: Some("d".into()),
            trusted: None,
            session: vec![],
            connect_timeout: std::time::Duration::from_secs(1),
        };
        let shown = format!("{opts:?}");
        assert!(!shown.contains("not-shown-anywhere"), "{shown}");
        assert_eq!(opts.name(), "mysql:h:3306/d");
    }

    #[test]
    fn only_a_refusal_keeps_the_connection() {
        let refused = Error::Server { code: 1146, sqlstate: Some("42S02".into()), message: "x".into() };
        assert!(refused.keeps_connection());
        assert!(!Error::client(cr::SERVER_LOST, "x").keeps_connection());
    }
}
