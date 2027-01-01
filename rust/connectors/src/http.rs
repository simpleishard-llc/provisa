// The API's calls, over HTTP/1.1 on hyper: one connection at a time, kept for the call's next
// request, each operation of a socket (a connect, a read, a write) given as long as httpx gives it,
// an answer's body decoded, and each failure named as httpx names it.

use std::io;
use std::net::{IpAddr, SocketAddr};
use std::pin::Pin;
use std::sync::{Arc, Mutex, OnceLock};
use std::task::{ready, Context, Poll};
use std::time::{Duration, Instant};

use http_body_util::{BodyExt, Full};
use hyper::body::Bytes;
use hyper::client::conn::http1;
use hyper::header::{HeaderMap, HeaderName, HeaderValue};
use tokio::io::{AsyncRead, AsyncWrite, ReadBuf};
use tokio::net::TcpStream;
use tokio::task::{AbortHandle, JoinSet};
use tokio::time::Sleep;
use tokio_rustls::rustls::pki_types::pem::PemObject;
use tokio_rustls::rustls::pki_types::{CertificateDer, ServerName};
use tokio_rustls::rustls::{crypto::aws_lc_rs, ClientConfig, RootCertStore};
use tokio_rustls::TlsConnector;

use crate::body;
use crate::python::{self, Raised};
use crate::url::Url;

/// How long httpx keeps a connection no request is using.
const KEPT: Duration = Duration::from_secs(5);
/// How long an address of a host is tried alone before the next is tried beside it.
const APART: Duration = Duration::from_millis(250);
/// How much of an answer is remembered, to quote the line that is not HTTP.
const REMEMBERED: usize = 64 * 1024;
const MOST_HEADERS: usize = 1024;
/// The file of the certificates an https address is trusted by.
pub const CERTIFICATES_ENV: &str = "PROVISA_CERTIFICATES";

/// The headers a request is given, as a Python dict holds them: by the name as it is written.
#[derive(Clone, Debug, Default)]
pub struct Headers(pub Vec<(String, String)>);

impl Headers {
    pub fn set(&mut self, name: impl Into<String>, value: impl Into<String>) {
        let (name, value) = (name.into(), value.into());
        match self.0.iter_mut().find(|(n, _)| *n == name) {
            Some(held) => held.1 = value,
            None => self.0.push((name, value)),
        }
    }

    pub fn update(&mut self, others: &Headers) {
        for (name, value) in &others.0 {
            self.set(name.clone(), value.clone());
        }
    }

    /// What of these a request to another server than the source's carries: those that say no
    /// secret.
    pub fn without_secrets(&self) -> Self {
        let kept = |name: &str| {
            ["accept", "accept-encoding", "content-type", "user-agent"]
                .contains(&name.to_ascii_lowercase().as_str())
        };
        Self(self.0.iter().filter(|(n, _)| kept(n)).cloned().collect())
    }

    pub fn has(&self, name: &str) -> bool {
        self.0.iter().any(|(n, _)| n.eq_ignore_ascii_case(name))
    }
}

/// What the refusal `status` of a request to `address` adds when `without_secrets` kept `headers`'s
/// credential from it: that it was withheld, why, and what to set (provisa/security/next_address.py's
/// `withheld`). None when none was, or the status does not ask for one.
pub fn withheld(source: &Url, address: &Url, headers: &Headers, status: u16) -> Option<String> {
    if !matches!(status, 401 | 403) || source.same_server(address) {
        return None;
    }
    let sent = headers.without_secrets();
    let kept: Vec<&str> = headers
        .0
        .iter()
        .map(|(name, _)| name.as_str())
        .filter(|name| !sent.has(name))
        .collect();
    if kept.is_empty() {
        return None;
    }
    let own = source.server();
    Some(format!(
        "the credential ({}) was withheld from this request: {} is not {own}, the configured \
         address. If both are the same service, set the configured address to the one its answers \
         name, or have the service (behind a proxy, its forwarded host and scheme settings) name \
         {own}",
        kept.join(", "),
        address.server()
    ))
}

/// A request's body and the type it is sent as.
#[derive(Clone, Debug)]
pub struct Body {
    pub content_type: String,
    pub bytes: Bytes,
}

/// What came back: the status and its reason, the headers, and the body decoded.
#[derive(Debug)]
pub struct Answer {
    pub method: String,
    pub url: Url,
    pub status: u16,
    pub reason: String,
    headers: Vec<(String, String)>,
    pub body: Vec<u8>,
}

impl Answer {
    /// The values of the header `name`, as one.
    pub fn header(&self, name: &str) -> Option<String> {
        let found: Vec<&str> = self
            .headers
            .iter()
            .filter(|(n, _)| n.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
            .collect();
        (!found.is_empty()).then(|| found.join(", "))
    }

    /// The body as text, in the charset its type names.
    pub fn text(&self) -> String {
        body::text(&self.body, self.header("content-type").as_deref())
    }

    /// `raise_for_status`.
    pub fn succeeded(&self) -> Result<(), Raised> {
        if self.status / 100 == 2 {
            return Ok(());
        }
        let kind = match self.status / 100 {
            1 => "Informational response",
            3 => "Redirect response",
            4 => "Client error",
            5 => "Server error",
            _ => "Invalid status code",
        };
        let moved = matches!(self.status, 301 | 302 | 303 | 307 | 308);
        let location = self.header("location").filter(|_| moved);
        let location = location.map_or(String::new(), |l| format!("\nRedirect location: '{l}'"));
        Err(Raised::new(
            "HTTPStatusError",
            format!(
                "{kind} '{} {}' for url '{}'{location}\nFor more information check: \
                 https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/{}",
                self.status, self.reason, self.url, self.status
            ),
        ))
    }
}

/// How a client's failures are worded: as httpx's async client words them, or its blocking one,
/// which a token is asked for with.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Wording {
    Async,
    Blocking,
}

pub struct Client {
    limit: Duration,
    wording: Wording,
    user_agent: String,
    kept: Option<Kept>,
}

struct Kept {
    origin: (String, String, u16),
    sender: http1::SendRequest<Full<Bytes>>,
    seen: Arc<Mutex<Seen>>,
    since: Instant,
    _driven: Driven,
}

/// The task that drives a connection, ended with it.
struct Driven(AbortHandle);

impl Drop for Driven {
    fn drop(&mut self) {
        self.0.abort();
    }
}

fn timeout(kind: &'static str, wording: Wording) -> Raised {
    Raised::new(
        kind,
        if wording == Wording::Blocking {
            "timed out"
        } else {
            ""
        },
    )
}

impl Client {
    pub fn new(limit: Duration, wording: Wording, user_agent: &str) -> Self {
        Self {
            limit,
            wording,
            user_agent: user_agent.to_owned(),
            kept: None,
        }
    }

    pub async fn request(
        &mut self,
        method: &str,
        url: Url,
        headers: &Headers,
        body: Option<&Body>,
    ) -> Result<Answer, Raised> {
        let headers = self.sent_headers(method, &url, headers, body)?;
        match url.scheme.as_str() {
            "http" | "https" => {}
            "" => {
                let text = "Request URL is missing an 'http://' or 'https://' protocol.";
                return Err(Raised::new("UnsupportedProtocol", text));
            }
            other => {
                let text = format!("Request URL has an unsupported protocol '{other}://'.");
                return Err(Raised::new("UnsupportedProtocol", text));
            }
        }
        let origin = (url.scheme.clone(), url.host.clone(), url.reached_port());
        let bytes = body.map(|b| b.bytes.clone()).unwrap_or_default();
        let reused = self
            .kept
            .take()
            .filter(|k| k.origin == origin && k.since.elapsed() < KEPT);
        let mut kept = match reused {
            Some(mut kept) => match kept.sender.ready().await {
                Ok(()) => kept,
                Err(_) => self.connected(origin.clone()).await?,
            },
            None => self.connected(origin.clone()).await?,
        };
        let mut request = hyper::Request::new(Full::new(bytes));
        *request.method_mut() = method
            .parse()
            .map_err(|_| Raised::new("LocalProtocolError", format!("Illegal method {method}")))?;
        *request.uri_mut() = url
            .target()
            .parse()
            .map_err(|_| Raised::new("LocalProtocolError", "Illegal target characters"))?;
        *request.headers_mut() = checked(&headers)?;
        kept.seen.lock().expect("no reader panics").begin();
        let answered = match kept.sender.try_send_request(request).await {
            Ok(answered) => answered,
            Err(mut refused) => match refused.take_message() {
                // The server closed the kept connection before the request was written to it.
                Some(request) => {
                    kept = self.connected(origin).await?;
                    kept.sender
                        .send_request(request)
                        .await
                        .map_err(|e| self.failed(&e, &kept, None))?
                }
                None => return Err(self.failed(refused.error(), &kept, None)),
            },
        };
        let (head, mut incoming) = answered.into_parts();
        let mut raw = Vec::new();
        while let Some(frame) = incoming.frame().await {
            let stage = Some((&head.headers, raw.len()));
            let frame = frame.map_err(|e| self.failed(&e, &kept, stage))?;
            if let Ok(data) = frame.into_data() {
                raw.extend_from_slice(&data);
            }
        }
        let reason = match head.extensions.get::<hyper::ext::ReasonPhrase>() {
            Some(reason) => String::from_utf8_lossy(reason.as_bytes()).into_owned(),
            None => head
                .status
                .canonical_reason()
                .unwrap_or_default()
                .to_owned(),
        };
        let headers = read_headers(&head.headers);
        kept.since = Instant::now();
        self.kept = Some(kept);
        let mut answer = Answer {
            method: method.to_owned(),
            url,
            status: head.status.as_u16(),
            reason,
            headers,
            body: Vec::new(),
        };
        answer.body = body::decoded(raw, answer.header("content-encoding").as_deref())?;
        Ok(answer)
    }

    /// The headers a request goes with: httpx's own under the ones given, a login in the address
    /// over both, and what the body needs.
    fn sent_headers(
        &self,
        method: &str,
        url: &Url,
        given: &Headers,
        body: Option<&Body>,
    ) -> Result<Vec<(String, String)>, Raised> {
        let mut sent = Vec::with_capacity(given.0.len() + 7);
        let mut own = |name: &str, value: String| {
            if !given.has(name) {
                sent.push((name.to_owned(), value));
            }
        };
        own("Host", url.netloc());
        own("Accept", "*/*".into());
        own("Accept-Encoding", "gzip, deflate, zstd".into());
        own("Connection", "keep-alive".into());
        own("User-Agent", self.user_agent.clone());
        match body {
            Some(body) => {
                own("Content-Length", body.bytes.len().to_string());
                own("Content-Type", body.content_type.clone());
            }
            None if matches!(method, "POST" | "PUT" | "PATCH") => own("Content-Length", "0".into()),
            None => {}
        }
        for (name, value) in &given.0 {
            python::ascii(name.as_bytes())?;
            python::ascii(value.as_bytes())?;
            sent.push((name.clone(), value.clone()));
        }
        if let Some((user, password)) = url.login() {
            sent.retain(|(name, _)| !name.eq_ignore_ascii_case("authorization"));
            sent.push(("Authorization".into(), body::basic(&user, &password)));
        }
        Ok(sent)
    }

    async fn connected(&self, origin: (String, String, u16)) -> Result<Kept, Raised> {
        let (scheme, host, port) = (&origin.0, &origin.1, origin.2);
        let reached = tokio::time::timeout(self.limit, reached(host, port, self.wording)).await;
        let stream = reached.map_err(|_| timeout("ConnectTimeout", self.wording))??;
        let io: Box<dyn Stream> = if scheme == "https" {
            let failed = |e: String| Raised::new("ConnectError", e);
            let name = ServerName::try_from(host.clone()).map_err(|e| failed(e.to_string()))?;
            let shaken = tokio::time::timeout(self.limit, connector()?.connect(name, stream)).await;
            Box::new(
                shaken
                    .map_err(|_| timeout("ConnectTimeout", self.wording))?
                    .map_err(|e| failed(e.to_string()))?,
            )
        } else {
            Box::new(stream)
        };
        self.over(io, origin).await
    }

    async fn over(
        &self,
        stream: Box<dyn Stream>,
        origin: (String, String, u16),
    ) -> Result<Kept, Raised> {
        let seen = Arc::new(Mutex::new(Seen::default()));
        let io = Watched {
            stream,
            seen: seen.clone(),
            limit: self.limit,
            timer: Box::pin(tokio::time::sleep(self.limit)),
        };
        let (sender, connection) = http1::Builder::new()
            .title_case_headers(true)
            .max_headers(MOST_HEADERS)
            .handshake(io)
            .await
            .map_err(|e| Raised::new("ConnectError", e.to_string()))?;
        let driven = Driven(tokio::spawn(async move { drop(connection.await) }).abort_handle());
        Ok(Kept {
            origin,
            sender,
            seen,
            since: Instant::now(),
            _driven: driven,
        })
    }

    /// The failure of a request on `kept`; `body`: the headers of an answer whose body was being
    /// read, and how much of it had come.
    fn failed(
        &self,
        error: &hyper::Error,
        kept: &Kept,
        body: Option<(&HeaderMap, usize)>,
    ) -> Raised {
        let seen = kept.seen.lock().expect("no reader panics");
        match seen.failed {
            Some(Failed::Slow) => return timeout("ReadTimeout", self.wording),
            Some(Failed::SlowWrite) => return timeout("WriteTimeout", self.wording),
            Some(Failed::Broken) => return Raised::new("ReadError", ""),
            None => {}
        }
        let protocol = |text: String| Raised::new("RemoteProtocolError", text);
        let Some((headers, came)) = body else {
            if error.is_parse() {
                if let Some(line) = not_http(&seen.bytes) {
                    return protocol(line);
                }
                return protocol(error.to_string());
            }
            return protocol("Server disconnected without sending a response.".into());
        };
        if let Some(line) = not_a_chunk(&seen.bytes) {
            return protocol(line);
        }
        let ended = "peer closed connection without sending complete message body";
        protocol(
            match headers.get("content-length").and_then(|v| v.to_str().ok()) {
                Some(expected) => format!("{ended} (received {came} bytes, expected {expected})"),
                None => format!("{ended} (incomplete chunked read)"),
            },
        )
    }
}

/// A GET of `target` in full through the proxy at `proxy` (`host:port`), as urllib makes one: the
/// status and the body.
pub async fn through(
    proxy: &str,
    target: &str,
    headers: &[(String, String)],
    limit: Duration,
) -> Result<(u16, Vec<u8>), Raised> {
    let refused = |e: String| Raised::new("URLError", format!("<urlopen error {e}>"));
    let client = Client::new(limit, Wording::Blocking, "");
    let stream = TcpStream::connect(proxy)
        .await
        .map_err(|e| refused(errno(&e)))?;
    let mut kept = client
        .over(Box::new(stream), (String::new(), String::new(), 0))
        .await?;
    let mut request = hyper::Request::new(Full::new(Bytes::new()));
    *request.uri_mut() = target.parse().map_err(|e| refused(format!("{e}")))?;
    *request.headers_mut() = checked(headers)?;
    let answered = kept
        .sender
        .send_request(request)
        .await
        .map_err(|e| client.failed(&e, &kept, None))?;
    let status = answered.status().as_u16();
    let body = answered
        .into_body()
        .collect()
        .await
        .map_err(|e| client.failed(&e, &kept, None))?;
    Ok((status, body.to_bytes().to_vec()))
}

/// The headers as they are written, refused as h11 refuses them.
fn checked(headers: &[(String, String)]) -> Result<HeaderMap, Raised> {
    let mut map = HeaderMap::with_capacity(headers.len());
    for (name, value) in headers {
        let illegal = |what: &str, text: &str| {
            Raised::new(
                "LocalProtocolError",
                format!(
                    "Illegal header {what} {}",
                    python::repr_bytes(text.as_bytes())
                ),
            )
        };
        let written = HeaderName::from_bytes(name.as_bytes()).map_err(|_| illegal("name", name))?;
        let padded = value.starts_with(char::is_whitespace) || value.ends_with(char::is_whitespace);
        let held = HeaderValue::from_str(value)
            .ok()
            .filter(|_| !padded)
            .ok_or_else(|| illegal("value", value))?;
        map.append(written, held);
    }
    Ok(map)
}

/// An answer's headers as text: UTF-8 where all of them are, else Latin-1.
fn read_headers(headers: &HeaderMap) -> Vec<(String, String)> {
    let utf8 = headers
        .values()
        .all(|v| std::str::from_utf8(v.as_bytes()).is_ok());
    let read = |v: &HeaderValue| match std::str::from_utf8(v.as_bytes()) {
        Ok(text) if utf8 => text.to_owned(),
        _ => v.as_bytes().iter().map(|b| *b as char).collect(),
    };
    headers
        .iter()
        .map(|(name, value)| (name.as_str().to_owned(), read(value)))
        .collect()
}

// -- reaching a host ------------------------------------------------------------------------------------

/// An operating system's error as Python writes one.
fn errno(error: &io::Error) -> String {
    let said = error.to_string();
    match error.raw_os_error() {
        Some(code) => format!(
            "[Errno {code}] {}",
            said.split(" (os error").next().unwrap_or(&said)
        ),
        None => said,
    }
}

/// A name's failure to resolve as Python writes one: the resolver's code, found by its text.
fn unresolved(error: &io::Error) -> String {
    let said = error.to_string();
    let text = said
        .rsplit_once(": ")
        .map_or(said.as_str(), |(_, text)| text);
    let code = (-20..=20).find(|code| {
        // SAFETY: gai_strerror answers any code with a static, NUL-terminated text.
        let known = unsafe { std::ffi::CStr::from_ptr(libc::gai_strerror(*code)) };
        *code != 0 && known.to_bytes() == text.as_bytes()
    });
    code.map_or_else(|| errno(error), |code| format!("[Errno {code}] {text}"))
}

async fn reached(host: &str, port: u16, wording: Wording) -> Result<TcpStream, Raised> {
    let failed = |text: String| Raised::new("ConnectError", text);
    let mut addresses: Vec<SocketAddr> = match host.parse::<IpAddr>() {
        Ok(ip) => vec![SocketAddr::new(ip, port)],
        Err(_) => tokio::net::lookup_host((host, port))
            .await
            .map_err(|e| failed(unresolved(&e)))?
            .collect(),
    };
    if wording == Wording::Blocking {
        let mut last = String::from("getaddrinfo returns an empty list");
        for address in addresses {
            match TcpStream::connect(address).await {
                Ok(stream) => return Ok(prompt(stream)),
                Err(e) => last = errno(&e),
            }
        }
        return Err(failed(last));
    }
    // One address of each family first, IPv6 before IPv4.
    if let Some(four) = addresses.iter().position(SocketAddr::is_ipv4) {
        let four = addresses.remove(four);
        addresses.insert(0, four);
    }
    if let Some(six) = addresses.iter().position(SocketAddr::is_ipv6) {
        let six = addresses.remove(six);
        addresses.insert(0, six);
    }
    let mut waiting = addresses.into_iter();
    let mut tried = JoinSet::new();
    loop {
        let next = waiting.next();
        let more = next.is_some();
        if let Some(address) = next {
            tried.spawn(TcpStream::connect(address));
        } else if tried.is_empty() {
            return Err(failed("All connection attempts failed".into()));
        }
        tokio::select! {
            Some(done) = tried.join_next() => {
                if let Ok(Ok(stream)) = done {
                    return Ok(prompt(stream));
                }
            }
            () = tokio::time::sleep(APART), if more => {}
        }
    }
}

fn prompt(stream: TcpStream) -> TcpStream {
    // A socket that takes no such option is used as it is: it is only slower.
    let _ = stream.set_nodelay(true);
    stream
}

/// The TLS every https address is reached with, its trusted certificates read once.
fn connector() -> Result<TlsConnector, Raised> {
    static CONNECTOR: OnceLock<Result<TlsConnector, Raised>> = OnceLock::new();
    CONNECTOR
        .get_or_init(|| {
            let failed = |text: String| Raised::new("ConnectError", text);
            let path = std::env::var(CERTIFICATES_ENV)
                .map_err(|_| failed(format!("${CERTIFICATES_ENV} is not set")))?;
            let pem = std::fs::read(&path).map_err(|e| failed(format!("{path}: {}", errno(&e))))?;
            let mut roots = RootCertStore::empty();
            for certificate in CertificateDer::pem_slice_iter(&pem) {
                let certificate = certificate.map_err(|e| failed(format!("{path}: {e}")))?;
                roots
                    .add(certificate)
                    .map_err(|e| failed(format!("{path}: {e}")))?;
            }
            let mut config =
                ClientConfig::builder_with_provider(Arc::new(aws_lc_rs::default_provider()))
                    .with_safe_default_protocol_versions()
                    .map_err(|e| failed(e.to_string()))?
                    .with_root_certificates(roots)
                    .with_no_client_auth();
            config.alpn_protocols = vec![b"http/1.1".to_vec()];
            Ok(TlsConnector::from(Arc::new(config)))
        })
        .clone()
}

// -- a connection watched --------------------------------------------------------------------------------

trait Stream: AsyncRead + AsyncWrite + Send + Unpin {}
impl<S: AsyncRead + AsyncWrite + Send + Unpin> Stream for S {}

#[derive(Clone, Copy)]
enum Failed {
    Slow,
    SlowWrite,
    Broken,
}

/// What a connection has read for the request it serves, and how its socket failed.
#[derive(Default)]
struct Seen {
    bytes: Vec<u8>,
    failed: Option<Failed>,
}

impl Seen {
    fn begin(&mut self) {
        self.bytes.clear();
    }
}

/// A socket each of whose reads and writes ends within `limit`.
struct Watched {
    stream: Box<dyn Stream>,
    seen: Arc<Mutex<Seen>>,
    limit: Duration,
    /// When the operation now waited for has taken too long; set again by each that ends.
    timer: Pin<Box<Sleep>>,
}

impl Watched {
    fn moved(&mut self) {
        let limit = self.limit;
        self.timer
            .as_mut()
            .reset(tokio::time::Instant::now() + limit);
    }

    fn failed(&self, failed: Failed) -> io::Error {
        self.seen.lock().expect("no reader panics").failed = Some(failed);
        io::Error::other("the connection failed")
    }
}

impl hyper::rt::Read for Watched {
    fn poll_read(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        mut cursor: hyper::rt::ReadBufCursor<'_>,
    ) -> Poll<io::Result<()>> {
        let this = &mut *self;
        // SAFETY: the bytes ReadBuf says are filled are the ones the stream has written.
        let mut buffer = ReadBuf::uninit(unsafe { cursor.as_mut() });
        match Pin::new(&mut this.stream).poll_read(cx, &mut buffer) {
            Poll::Pending => {
                ready!(this.timer.as_mut().poll(cx));
                Poll::Ready(Err(this.failed(Failed::Slow)))
            }
            // A TLS peer that closes without saying so has closed.
            Poll::Ready(Err(e)) if e.kind() == io::ErrorKind::UnexpectedEof => Poll::Ready(Ok(())),
            Poll::Ready(Err(_)) => Poll::Ready(Err(this.failed(Failed::Broken))),
            Poll::Ready(Ok(())) => {
                this.moved();
                let filled = buffer.filled();
                let read = filled.len();
                let mut seen = this.seen.lock().expect("no reader panics");
                let room = REMEMBERED.saturating_sub(seen.bytes.len());
                seen.bytes.extend_from_slice(&filled[..read.min(room)]);
                drop(seen);
                // SAFETY: the stream has written this many bytes at the cursor's start.
                unsafe { cursor.advance(read) };
                Poll::Ready(Ok(()))
            }
        }
    }
}

use std::future::Future;

impl hyper::rt::Write for Watched {
    fn poll_write(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        bytes: &[u8],
    ) -> Poll<io::Result<usize>> {
        let this = &mut *self;
        match Pin::new(&mut this.stream).poll_write(cx, bytes) {
            Poll::Pending => {
                ready!(this.timer.as_mut().poll(cx));
                Poll::Ready(Err(this.failed(Failed::SlowWrite)))
            }
            Poll::Ready(Ok(written)) => {
                this.moved();
                Poll::Ready(Ok(written))
            }
            Poll::Ready(Err(_)) => Poll::Ready(Err(this.failed(Failed::Broken))),
        }
    }

    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.stream).poll_flush(cx)
    }

    fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.stream).poll_shutdown(cx)
    }
}

// -- what is not HTTP ---------------------------------------------------------------------------------------

fn quoted(what: &str, line: &[u8]) -> String {
    format!("illegal {what}: bytearray({})", python::repr_bytes(line))
}

fn is_status_line(line: &[u8]) -> bool {
    let digit = |i: usize| line.get(i).is_some_and(u8::is_ascii_digit);
    line.starts_with(b"HTTP/")
        && digit(5)
        && line.get(6) == Some(&b'.')
        && digit(7)
        && line.get(8) == Some(&b' ')
        && (9..12).all(digit)
        && matches!(line.get(12), None | Some(b' '))
}

/// The line of an answer's head that is not HTTP, as h11 quotes it.
fn not_http(bytes: &[u8]) -> Option<String> {
    for (i, line) in bytes.split(|b| *b == b'\n').enumerate() {
        let line = line.strip_suffix(b"\r").unwrap_or(line);
        if i == 0 {
            if !is_status_line(line) {
                return Some(quoted("status line", line));
            }
        } else if line.is_empty() {
            return None;
        } else if !line.starts_with(b" ") && !line.starts_with(b"\t") {
            let name = line.split(|b| *b == b':').next().unwrap_or_default();
            if name.len() == line.len() || HeaderName::from_bytes(name).is_err() {
                return Some(quoted("header line", line));
            }
        }
    }
    None
}

/// The size line of an answer's chunk that is not one, as h11 quotes it.
fn not_a_chunk(bytes: &[u8]) -> Option<String> {
    let find = |from: usize, what: &[u8]| {
        bytes
            .get(from..)?
            .windows(what.len())
            .position(|w| w == what)
            .map(|at| from + at + what.len())
    };
    let mut at = find(0, b"\r\n\r\n")?;
    loop {
        let end = find(at, b"\n")?;
        let line = &bytes[at..end];
        let digits = line.iter().take_while(|b| b.is_ascii_hexdigit()).count();
        let rest = &line[digits..];
        let extension = rest.starts_with(b";") || rest.iter().all(u8::is_ascii_whitespace);
        let size = std::str::from_utf8(&line[..digits])
            .ok()
            .and_then(|d| usize::from_str_radix(d, 16).ok());
        let Some(size) = size.filter(|_| extension) else {
            return Some(quoted("chunk header", line));
        };
        if size == 0 {
            return None;
        }
        at = end.checked_add(size)?.checked_add(2)?;
    }
}
