// The connections to one Redis, opened as they are needed and used again.

use std::io::{Error, Result};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use tokio::net::TcpStream;
use tokio::sync::{OwnedSemaphorePermit, Semaphore};
use tokio_rustls::rustls::crypto::aws_lc_rs;
use tokio_rustls::rustls::pki_types::{CertificateDer, ServerName};
use tokio_rustls::rustls::{ClientConfig, RootCertStore};
use tokio_rustls::TlsConnector;

use crate::link::{Link, Stream};

pub struct Address {
    pub host: String,
    pub port: u16,
    /// The certificates (DER) its own is checked against; None: it is spoken to in the clear.
    pub trusted: Option<Vec<Vec<u8>>>,
}

#[derive(Default)]
pub struct Login {
    pub username: Option<String>,
    pub password: Option<String>,
    pub database: u32,
}

pub struct Store {
    host: String,
    port: u16,
    tls: Option<(TlsConnector, ServerName<'static>)>,
    login: Login,
    idle: Mutex<Vec<Link>>,
    turns: Arc<Semaphore>,
}

impl Store {
    /// `most`: how many connections there may be at once. Past it a request waits its turn.
    pub fn new(address: Address, login: Login, most: usize) -> Result<Self> {
        let Address { host, port, trusted } = address;
        let tls = match trusted {
            None => None,
            Some(trusted) => {
                let mut roots = RootCertStore::empty();
                for certificate in trusted {
                    roots.add(CertificateDer::from(certificate)).map_err(Error::other)?;
                }
                let config = ClientConfig::builder_with_provider(Arc::new(aws_lc_rs::default_provider()))
                    .with_safe_default_protocol_versions()
                    .map_err(Error::other)?
                    .with_root_certificates(roots)
                    .with_no_client_auth();
                let name = ServerName::try_from(host.clone()).map_err(Error::other)?;
                Some((TlsConnector::from(Arc::new(config)), name))
            }
        };
        Ok(Self { host, port, tls, login, idle: Mutex::default(), turns: Arc::new(Semaphore::new(most)) })
    }

    fn idle(&self) -> MutexGuard<'_, Vec<Link>> {
        self.idle.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// A connection in its turn. Dropped before everything asked of it is read, it is closed.
    pub async fn lend(self: &Arc<Self>) -> Result<Lent> {
        let turn = self.turns.clone().acquire_owned().await.map_err(Error::other)?;
        let held = self.idle().pop();
        let link = match held {
            Some(link) => link,
            None => self.open().await?,
        };
        Ok(Lent { store: self.clone(), link: Some(link), _turn: turn })
    }

    async fn open(&self) -> Result<Link> {
        let socket = TcpStream::connect((&*self.host, self.port)).await?;
        socket.set_nodelay(true)?;
        let stream: Box<dyn Stream> = match &self.tls {
            None => Box::new(socket),
            Some((tls, name)) => Box::new(tls.connect(name.clone(), socket).await?),
        };
        let mut link = Link::new(stream);
        let Login { username, password, database } = &self.login;
        let database = database.to_string();
        let mut commands = Vec::new();
        if let Some(password) = password {
            let mut words = vec![&b"AUTH"[..]];
            words.extend(username.as_ref().map(|name| name.as_bytes()));
            words.push(password.as_bytes());
            commands.push(words);
        }
        if database != "0" {
            commands.push(vec![b"SELECT", database.as_bytes()]);
        }
        if !commands.is_empty() {
            link.begin(&commands).await?;
        }
        Ok(link)
    }
}

/// A store's connection, for one request.
pub struct Lent {
    store: Arc<Store>,
    link: Option<Link>,
    _turn: OwnedSemaphorePermit,
}

impl Lent {
    /// None once it has been given back.
    pub fn link(&mut self) -> Option<&mut Link> {
        self.link.as_mut()
    }

    /// For another request, when nothing is owed on it.
    pub fn give_back(mut self) {
        if let Some(link) = self.link.take().filter(Link::idle) {
            self.store.idle().push(link);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    #[test]
    fn a_connection_signs_in_once_and_is_used_again_when_nothing_is_owed_on_it() {
        let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build().unwrap();
        runtime.block_on(async {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let address = Address { host: "127.0.0.1".into(), port: listener.local_addr().unwrap().port(), trusted: None };
            let login = Login { username: Some("u".into()), password: Some("p w".into()), database: 2 };
            let store = Arc::new(Store::new(address, login, 1).unwrap());
            let server = tokio::spawn(async move {
                let hello = b"*3\r\n$4\r\nAUTH\r\n$1\r\nu\r\n$3\r\np w\r\n*2\r\n$6\r\nSELECT\r\n$1\r\n2\r\n";
                let asked = b"*2\r\n$4\r\nMGET\r\n$1\r\nk\r\n";
                for uses in [2, 1] {
                    let (mut socket, _) = listener.accept().await.unwrap();
                    let mut got = vec![0; hello.len()];
                    socket.read_exact(&mut got).await.unwrap();
                    assert_eq!(got, hello);
                    socket.write_all(b"+OK\r\n+OK\r\n").await.unwrap();
                    for _ in 0..uses {
                        let mut got = vec![0; asked.len()];
                        socket.read_exact(&mut got).await.unwrap();
                        assert_eq!(got, asked);
                        socket.write_all(b"*1\r\n$1\r\nv\r\n").await.unwrap();
                    }
                }
            });
            for spent in [false, true, false] {
                let mut lent = store.lend().await.unwrap();
                let held = lent.link().unwrap().values(&["k"]).await.unwrap();
                assert_eq!(held, [Some(b"v".to_vec())]);
                if spent {
                    drop(lent);
                } else {
                    lent.give_back();
                }
            }
            server.await.unwrap();
        });
    }
}
