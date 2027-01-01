// The declared secrets, read from Provisa's services through the worker's egress proxy at each
// call, and the references a text may hold.

use std::time::Duration;

use crate::http;
use crate::python::{self, Raised};
use crate::url::quote_all;

/// Where Provisa's services are, under the worker's token, and the proxy that answers them.
const SERVICES_ENV: &str = "PROVISA_SERVICES";
const PROXY_ENV: &str = "PROVISA_SERVICES_PROXY";
const LIMIT: Duration = Duration::from_secs(300);

/// The call a secret is read for.
pub struct Asked {
    pub call: u64,
    pub traceparent: Option<String>,
}

fn refused(text: String) -> Raised {
    Raised::new("ServiceError", format!("secrets: {text}"))
}

fn named(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|value| !value.is_empty())
}

/// The declared secret `name`, as it is now. Its value is in no message.
pub async fn get(name: &str, asked: &Asked) -> Result<String, Raised> {
    let base = named(SERVICES_ENV).ok_or_else(|| {
        refused(
            "Provisa's services are reached only from a Provisa code source's worker ($PROVISA_SERVICES is not set)"
                .into(),
        )
    })?;
    let proxy = named(PROXY_ENV).ok_or_else(|| {
        refused(
            "Provisa's services are reached only through a worker's egress proxy ($PROVISA_SERVICES_PROXY is not set)"
                .into(),
        )
    })?;
    let proxy = proxy.strip_prefix("http://").ok_or_else(|| {
        refused(format!(
            "$PROVISA_SERVICES_PROXY is not an http:// address: {}",
            python::repr_text(proxy.as_bytes())
        ))
    })?;
    let host = base
        .split("//")
        .nth(1)
        .and_then(|rest| rest.split('/').next())
        .unwrap_or_default();
    let mut headers = vec![
        ("Host".to_owned(), host.to_owned()),
        ("X-Provisa-Call".to_owned(), asked.call.to_string()),
        ("Connection".to_owned(), "close".to_owned()),
    ];
    if let Some(traceparent) = &asked.traceparent {
        headers.push(("traceparent".to_owned(), traceparent.clone()));
    }
    let target = format!("{base}/secrets/{}", quote_all(name));
    let (status, body) =
        http::through(proxy.trim_end_matches('/'), &target, &headers, LIMIT).await?;
    if status != 200 {
        return Err(refused(String::from_utf8_lossy(&body).into_owned()));
    }
    python::decode_utf8(&body, false)?;
    Ok(String::from_utf8(body).expect("decoded just now"))
}

/// `text` with each `${provider:reference}` it holds resolved in this process, as
/// `resolve_secrets` resolves one here: the environment is the worker's own, which holds nothing
/// of Provisa's.
pub fn resolved(text: &str) -> Result<String, Raised> {
    let mut out = String::new();
    let mut rest = text;
    while let Some(open) = rest.find("${") {
        let inside = &rest[open + 2..];
        let word = inside
            .find(|c: char| !(c.is_alphanumeric() || c == '_'))
            .unwrap_or(inside.len());
        let reference = inside[word..]
            .strip_prefix(':')
            .and_then(|r| r.split_once('}'));
        out.push_str(&rest[..open]);
        match reference.filter(|(reference, _)| word > 0 && !reference.is_empty()) {
            Some((reference, after)) => {
                out.push_str(&provided(&inside[..word], reference)?);
                rest = after;
            }
            None => {
                out.push_str("${");
                rest = inside;
            }
        }
    }
    out.push_str(rest);
    Ok(out)
}

fn provided(provider: &str, reference: &str) -> Result<String, Raised> {
    if provider != "env" {
        return Err(Raised::value(format!(
            "Unknown secrets provider: {provider}"
        )));
    }
    let (name, usual) = reference
        .split_once(":-")
        .map_or((reference, None), |(n, d)| (n, Some(d)));
    match (std::env::var(name), usual) {
        (Ok(value), _) => Ok(value),
        (Err(_), Some(usual)) => Ok(usual.to_owned()),
        (Err(_), None) => Err(Raised::key(&format!(
            "Environment variable not set: {reference}"
        ))),
    }
}

/// What parts a multipart body: sixteen random bytes, in hex.
pub fn boundary() -> Result<String, Raised> {
    let mut bytes = [0u8; 16];
    tokio_rustls::rustls::crypto::aws_lc_rs::default_provider()
        .secure_random
        .fill(&mut bytes)
        .map_err(|_| Raised::new("OSError", "the system gives no random bytes"))?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}
