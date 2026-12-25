// The TLS an https collector is reached with: rustls on aws-lc, as the other operations have it,
// trusting the authorities it is given (the operator's certificate, or the Python exporter's own).

use std::sync::Arc;

use tokio_rustls::rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use tokio_rustls::rustls::client::{verify_server_name, WebPkiServerVerifier};
use tokio_rustls::rustls::crypto::aws_lc_rs;
use tokio_rustls::rustls::pki_types::pem::PemObject;
use tokio_rustls::rustls::pki_types::{CertificateDer, PrivateKeyDer, ServerName, UnixTime};
use tokio_rustls::rustls::server::ParsedCertificate;
use tokio_rustls::rustls::{
    CertificateError, ClientConfig, DigitallySignedStruct, Error, RootCertStore, SignatureScheme,
};
use tokio_rustls::TlsConnector;

/// What an https endpoint is trusted and answered with, each as PEM.
pub struct Trust {
    pub authorities: Vec<u8>,
    /// The client's certificate chain and its key, for a collector that asks for them.
    pub client: Option<(Vec<u8>, Vec<u8>)>,
}

/// As webpki checks a chain, and one case more: a certificate that is itself among the ones the
/// operator named. A self-signed server certificate made by `openssl req -x509` says it is an
/// authority, which webpki refuses at the end of a chain and OpenSSL, the Python exporters' check,
/// accepts when it is the certificate trusted.
#[derive(Debug)]
struct Named {
    chain: Arc<WebPkiServerVerifier>,
    trusted: Vec<CertificateDer<'static>>,
}

fn is_authority(error: &Error) -> bool {
    match error {
        Error::InvalidCertificate(CertificateError::Other(e)) => {
            matches!(
                e.0.downcast_ref::<webpki::Error>(),
                Some(webpki::Error::CaUsedAsEndEntity)
            )
        }
        _ => false,
    }
}

impl ServerCertVerifier for Named {
    fn verify_server_cert(
        &self,
        leaf: &CertificateDer<'_>,
        intermediates: &[CertificateDer<'_>],
        name: &ServerName<'_>,
        ocsp: &[u8],
        now: UnixTime,
    ) -> Result<ServerCertVerified, Error> {
        match self.chain.verify_server_cert(leaf, intermediates, name, ocsp, now) {
            // webpki has checked the certificate's dates before it says this; its name is left.
            Err(e) if is_authority(&e) && self.trusted.iter().any(|t| t == leaf) => {
                verify_server_name(&ParsedCertificate::try_from(leaf)?, name)?;
                Ok(ServerCertVerified::assertion())
            }
            verdict => verdict,
        }
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, Error> {
        self.chain.verify_tls12_signature(message, cert, dss)
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, Error> {
        self.chain.verify_tls13_signature(message, cert, dss)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.chain.supported_verify_schemes()
    }
}

fn certificates(pem: &[u8], what: &str) -> Result<Vec<CertificateDer<'static>>, String> {
    let found: Vec<_> = CertificateDer::pem_slice_iter(pem)
        .collect::<Result<_, _>>()
        .map_err(|e| format!("{what}: {e}"))?;
    if found.is_empty() {
        return Err(format!("{what} holds no certificate"));
    }
    Ok(found)
}

/// The connector for `trust`, offering `alpn` alone.
pub fn connector(trust: &Trust, alpn: &[u8]) -> Result<TlsConnector, String> {
    let provider = Arc::new(aws_lc_rs::default_provider());
    let trusted = certificates(&trust.authorities, "the trusted certificates")?;
    let mut roots = RootCertStore::empty();
    // An authority rustls cannot read is one no chain is checked against; the rest are used, as
    // OpenSSL uses the rest of its store.
    roots.add_parsable_certificates(trusted.iter().cloned());
    let chain = WebPkiServerVerifier::builder_with_provider(Arc::new(roots), provider.clone())
        .build()
        .map_err(|e| format!("the trusted certificates: {e}"))?;
    let config = ClientConfig::builder_with_provider(provider)
        .with_safe_default_protocol_versions()
        .map_err(|e| e.to_string())?
        .dangerous()
        .with_custom_certificate_verifier(Arc::new(Named { chain, trusted }));
    let mut config = match &trust.client {
        None => config.with_no_client_auth(),
        Some((chain, key)) => config
            .with_client_auth_cert(
                certificates(chain, "the client certificate")?,
                PrivateKeyDer::from_pem_slice(key).map_err(|e| format!("the client key: {e}"))?,
            )
            .map_err(|e| format!("the client certificate: {e}"))?,
    };
    config.alpn_protocols = vec![alpn.to_vec()];
    Ok(TlsConnector::from(Arc::new(config)))
}
