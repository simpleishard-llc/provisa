// TLS with the certificate and key the Python server is given.

use std::io;
use std::path::PathBuf;
use std::sync::Arc;

use tokio_rustls::rustls::crypto::aws_lc_rs;
use tokio_rustls::rustls::pki_types::pem::PemObject;
use tokio_rustls::rustls::pki_types::{CertificateDer, PrivateKeyDer};
use tokio_rustls::rustls::{version, ServerConfig};
use tokio_rustls::TlsAcceptor;

/// The files the Python server's TLS is made from, and the oldest protocol it takes.
#[derive(Clone, Debug)]
pub struct Certificate {
    /// PEM: the server's certificate, then the chain.
    pub chain: PathBuf,
    /// PEM, unencrypted.
    pub key: PathBuf,
    /// TLS 1.3 alone; otherwise 1.2 and 1.3.
    pub only_1_3: bool,
}

impl Certificate {
    /// No protocol is offered in ALPN, as the Python server offers none: it speaks HTTP/1.1.
    pub fn acceptor(&self) -> io::Result<TlsAcceptor> {
        let unreadable = |path: &PathBuf, e: &dyn std::fmt::Display| {
            io::Error::new(io::ErrorKind::InvalidData, format!("{}: {e}", path.display()))
        };
        let chain = CertificateDer::pem_file_iter(&self.chain)
            .and_then(Iterator::collect::<Result<Vec<_>, _>>)
            .map_err(|e| unreadable(&self.chain, &e))?;
        let key = PrivateKeyDer::from_pem_file(&self.key).map_err(|e| unreadable(&self.key, &e))?;
        let versions: &[_] = if self.only_1_3 {
            &[&version::TLS13]
        } else {
            &[&version::TLS13, &version::TLS12]
        };
        let provider = Arc::new(aws_lc_rs::default_provider());
        let mut config = ServerConfig::builder_with_provider(provider)
            .with_protocol_versions(versions)
            .map_err(io::Error::other)?
            .with_no_client_auth()
            .with_single_cert(chain, key)
            .map_err(|e| unreadable(&self.chain, &e))?;
        // A client resumes its session with a ticket, as it does on the Python server.
        config.ticketer = aws_lc_rs::Ticketer::new().map_err(io::Error::other)?;
        Ok(TlsAcceptor::from(Arc::new(config)))
    }
}
