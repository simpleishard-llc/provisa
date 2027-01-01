// Sending OTLP requests to a collector, over gRPC (HTTP/2) or HTTP/1.1.
//
// Each exporter has one serving thread of the runtime's, started by the first request it is given
// and ended by its shutdown, so a collector that does not answer holds up nothing else: not the
// batches' taker, not another collector. What is given is sent once `Settings::most` spans are
// waiting or `Settings::delay` has passed since the first of them, and tried again as the
// OpenTelemetry SDK's exporters do: up to six times within the timeout, waiting twice as long each
// time or as long as the collector asks.

use std::collections::hash_map::RandomState;
use std::hash::BuildHasher;
use std::io;
use std::net::ToSocketAddrs;
use std::pin::Pin;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc::{sync_channel, SyncSender};
use std::sync::{Arc, Mutex, MutexGuard};
use std::task::{Context, Poll};
use std::time::Duration;

use base64::engine::general_purpose::{GeneralPurpose, GeneralPurposeConfig};
use base64::engine::DecodePaddingMode;
use base64::Engine;
use http_body_util::{BodyExt, Full};
use hyper::body::{Bytes, Incoming};
use hyper::client::conn::{http1, http2};
use hyper::header::{HeaderMap, HeaderName, HeaderValue, CONTENT_TYPE, HOST, RETRY_AFTER, TE};
use hyper::{Request, Response, StatusCode, Uri};
use tokio::io::{AsyncRead, AsyncWrite, ReadBuf};
use tokio::net::TcpStream;
use tokio::sync::mpsc::{unbounded_channel, UnboundedReceiver, UnboundedSender};
use tokio::sync::Notify;
use tokio::time::{sleep, timeout_at, Instant};
use tokio_rustls::rustls::pki_types::ServerName;
use tokio_rustls::TlsConnector;

use crate::otlp;
pub use crate::tls::Trust;

/// How many spans may wait for a collector that is not taking them. More are not kept, which the
/// exporter says (`Exporter::outcomes`): a collector that is down must not fill the memory.
pub const MOST_WAITING: usize = 65_536;
const TRIES: u32 = 6;
const GRPC_PATH: &str = "/opentelemetry.proto.collector.trace.v1.TraceService/Export";

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Protocol {
    Grpc,
    Http,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Compression {
    None,
    Gzip,
    Deflate,
}

/// Where and how an exporter sends.
pub struct Settings {
    /// The collector's URL; over HTTP, its traces path included.
    pub endpoint: String,
    pub protocol: Protocol,
    pub headers: Vec<(String, String)>,
    pub timeout: Duration,
    pub compression: Compression,
    /// What an https endpoint is trusted with.
    pub trust: Option<Trust>,
    /// The gRPC statuses an export is tried again after.
    pub retried: Vec<i32>,
    pub most: usize,
    pub delay: Duration,
}

/// The settings as each request uses them.
struct Target {
    protocol: Protocol,
    uri: Uri,
    host: String,
    port: u16,
    tls: Option<(TlsConnector, ServerName<'static>)>,
    headers: HeaderMap,
    compression: Compression,
    timeout: Duration,
    retried: Vec<i32>,
    most: usize,
    delay: Duration,
}

impl Target {
    fn new(settings: Settings) -> Result<Self, String> {
        let given: Uri = settings.endpoint.parse().map_err(|e| format!("the endpoint: {e}"))?;
        let secure = match given.scheme_str() {
            Some("https") => true,
            Some("http") => false,
            _ => return Err("the endpoint is neither http nor https".into()),
        };
        let grpc = settings.protocol == Protocol::Grpc;
        let bracketed = given.host().ok_or("the endpoint names no host")?;
        let host = bracketed.trim_start_matches('[').trim_end_matches(']').to_owned();
        // gRPC's own default port is 443, whichever the scheme.
        let port = given.port_u16().unwrap_or(if secure || grpc { 443 } else { 80 });
        let tls = match (secure, &settings.trust) {
            (false, _) => None,
            (true, None) => return Err("an https endpoint with nothing to trust".into()),
            (true, Some(trust)) => {
                let alpn: &[u8] = if grpc { b"h2" } else { b"http/1.1" };
                let name = ServerName::try_from(host.clone()).map_err(|e| format!("the endpoint's host: {e}"))?;
                Some((crate::tls::connector(trust, alpn)?, name))
            }
        };
        let mut headers = HeaderMap::new();
        for (name, value) in &settings.headers {
            headers.append(
                HeaderName::try_from(name.as_str()).map_err(|e| format!("header {name:?}: {e}"))?,
                HeaderValue::try_from(value.as_str()).map_err(|e| format!("header {name:?}: {e}"))?,
            );
        }
        let authority = match given.port_u16() {
            Some(port) => format!("{bracketed}:{port}"),
            None => bracketed.to_owned(),
        };
        let uri = if grpc {
            if settings.compression == Compression::Deflate {
                return Err("deflate over gRPC".into());
            }
            headers.insert(CONTENT_TYPE, HeaderValue::from_static("application/grpc"));
            headers.insert(TE, HeaderValue::from_static("trailers"));
            if settings.compression == Compression::Gzip {
                headers.insert("grpc-encoding", HeaderValue::from_static("gzip"));
            }
            let scheme = if secure { "https" } else { "http" };
            format!("{scheme}://{authority}{GRPC_PATH}")
        } else {
            let host = HeaderValue::try_from(authority.as_str()).map_err(|e| format!("the endpoint: {e}"))?;
            headers.entry(HOST).or_insert(host);
            given.path_and_query().map_or("/", |p| p.as_str()).to_owned()
        };
        Ok(Self {
            protocol: settings.protocol,
            uri: uri.parse().map_err(|e| format!("the endpoint: {e}"))?,
            host,
            port,
            tls,
            headers,
            compression: settings.compression,
            timeout: settings.timeout,
            retried: settings.retried,
            most: settings.most,
            delay: settings.delay,
        })
    }

    /// `message` as the body of a request.
    fn body(&self, message: Vec<u8>) -> io::Result<Bytes> {
        use flate2::write::{GzEncoder, ZlibEncoder};
        use std::io::Write;
        let level = flate2::Compression::default();
        let packed = match self.compression {
            Compression::None => message,
            Compression::Gzip => {
                let mut out = GzEncoder::new(Vec::new(), level);
                out.write_all(&message)?;
                out.finish()?
            }
            Compression::Deflate => {
                let mut out = ZlibEncoder::new(Vec::new(), level);
                out.write_all(&message)?;
                out.finish()?
            }
        };
        if self.protocol == Protocol::Http {
            return Ok(packed.into());
        }
        // gRPC's frame: whether it is compressed, and its length.
        let length = u32::try_from(packed.len()).map_err(io::Error::other)?;
        let mut framed = Vec::with_capacity(packed.len() + 5);
        framed.push(u8::from(self.compression != Compression::None));
        framed.extend_from_slice(&length.to_be_bytes());
        framed.extend_from_slice(&packed);
        Ok(framed.into())
    }
}

/// A socket as hyper reads and writes one.
struct Io<S>(S);

impl<S: AsyncRead + Unpin> hyper::rt::Read for Io<S> {
    fn poll_read(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        mut buf: hyper::rt::ReadBufCursor<'_>,
    ) -> Poll<io::Result<()>> {
        let mut read = [0u8; 4096];
        let room = buf.remaining().min(read.len());
        let mut read = ReadBuf::new(&mut read[..room]);
        std::task::ready!(Pin::new(&mut self.0).poll_read(cx, &mut read))?;
        buf.put_slice(read.filled());
        Poll::Ready(Ok(()))
    }
}

impl<S: AsyncWrite + Unpin> hyper::rt::Write for Io<S> {
    fn poll_write(mut self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &[u8]) -> Poll<io::Result<usize>> {
        Pin::new(&mut self.0).poll_write(cx, buf)
    }

    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.0).poll_flush(cx)
    }

    fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.0).poll_shutdown(cx)
    }
}

/// HTTP/2's own tasks, on the exporter's thread.
#[derive(Clone)]
struct OnThisThread;

impl<F> hyper::rt::Executor<F> for OnThisThread
where
    F: std::future::Future + Send + 'static,
    F::Output: Send + 'static,
{
    fn execute(&self, task: F) {
        tokio::spawn(task);
    }
}

enum Connection {
    Http(http1::SendRequest<Full<Bytes>>),
    Grpc(http2::SendRequest<Full<Bytes>>),
}

fn why(error: impl std::error::Error) -> String {
    let mut said = error.to_string();
    let mut source = error.source();
    while let Some(cause) = source {
        let cause_said = cause.to_string();
        if !said.contains(&cause_said) {
            said = format!("{said}: {cause_said}");
        }
        source = cause.source();
    }
    said
}

impl Connection {
    async fn open(target: &Target) -> Result<Self, String> {
        // Looked up on this thread, which has nothing else to do: tokio's own lookup would start
        // a thread for it.
        let addresses = (target.host.as_str(), target.port)
            .to_socket_addrs()
            .map_err(|e| format!("{} was not looked up: {e}", target.host))?;
        let mut refused = format!("{} has no address", target.host);
        for address in addresses {
            match TcpStream::connect(address).await {
                Err(e) => refused = format!("{address}: {e}"),
                Ok(socket) => {
                    socket.set_nodelay(true).map_err(why)?;
                    return match &target.tls {
                        None => Self::over(target.protocol, socket).await,
                        Some((tls, name)) => {
                            let secured = tls.connect(name.clone(), socket).await.map_err(why)?;
                            Self::over(target.protocol, secured).await
                        }
                    };
                }
            }
        }
        Err(refused)
    }

    async fn over<S>(protocol: Protocol, stream: S) -> Result<Self, String>
    where
        S: AsyncRead + AsyncWrite + Unpin + Send + 'static,
    {
        // How a connection ends is told to the request on it, or to the next one.
        match protocol {
            Protocol::Http => {
                let (send, connection) = http1::handshake(Io(stream)).await.map_err(why)?;
                tokio::spawn(connection);
                Ok(Self::Http(send))
            }
            Protocol::Grpc => {
                let (send, connection) = http2::handshake(OnThisThread, Io(stream)).await.map_err(why)?;
                tokio::spawn(connection);
                Ok(Self::Grpc(send))
            }
        }
    }

    async fn send(&mut self, target: &Target, body: Bytes) -> Result<Response<Incoming>, String> {
        let mut request = Request::post(target.uri.clone()).body(Full::new(body)).map_err(why)?;
        *request.headers_mut() = target.headers.clone();
        match self {
            Self::Http(send) => {
                send.ready().await.map_err(why)?;
                send.send_request(request).await.map_err(why)
            }
            Self::Grpc(send) => {
                send.ready().await.map_err(why)?;
                send.send_request(request).await.map_err(why)
            }
        }
    }
}

/// Why a request was not taken, whether it is worth sending again, and how long the collector asks
/// it to wait.
struct Refused {
    why: String,
    again: bool,
    wait: Option<Duration>,
}

const UNKNOWN: i32 = 2;
const UNAVAILABLE: i32 = 14;

/// A gRPC status for an HTTP one, of a peer that answered with no gRPC status.
fn grpc_status(http: StatusCode) -> i32 {
    match http.as_u16() {
        400 => 13,
        401 => 16,
        403 => 7,
        404 => 12,
        429 | 502 | 503 | 504 => UNAVAILABLE,
        _ => UNKNOWN,
    }
}

/// The delay of a google.rpc.RetryInfo: field 1, a Duration of seconds (1) and nanoseconds (2).
fn retry_info(encoded: &[u8]) -> Option<Duration> {
    const EITHER: GeneralPurpose = GeneralPurpose::new(
        &base64::alphabet::STANDARD,
        GeneralPurposeConfig::new().with_decode_padding_mode(DecodePaddingMode::Indifferent),
    );
    fn varint(from: &mut &[u8]) -> Option<u64> {
        let mut v = 0u64;
        for shift in (0..64).step_by(7) {
            let (first, rest) = from.split_first()?;
            *from = rest;
            v |= u64::from(first & 0x7f) << shift;
            if first & 0x80 == 0 {
                return Some(v);
            }
        }
        None
    }
    let info = EITHER.decode(encoded).ok()?;
    let mut info = info.strip_prefix(&[0x0a])?;
    let length = usize::try_from(varint(&mut info)?).ok()?;
    let mut delay = info.get(..length)?;
    let (mut seconds, mut nanos) = (0, 0);
    while !delay.is_empty() {
        match varint(&mut delay)? {
            0x08 => seconds = varint(&mut delay)?,
            0x10 => nanos = varint(&mut delay)?,
            _ => return None,
        }
    }
    Some(Duration::new(
        seconds,
        u32::try_from(nanos).ok().filter(|n| *n < 1_000_000_000)?,
    ))
}

/// An HTTP Retry-After: seconds, or the date to wait for.
fn retry_after(value: &str) -> Option<Duration> {
    let value = value.trim();
    match value.parse::<f64>() {
        Ok(seconds) => Duration::try_from_secs_f64(seconds.max(0.0)).ok(),
        Err(_) => {
            let at = chrono::DateTime::parse_from_rfc2822(value).ok()?;
            let now = std::time::SystemTime::now();
            Some(std::time::SystemTime::from(at).duration_since(now).unwrap_or_default())
        }
    }
}

/// A number between 0.8 and 1.2: exporters that failed together do not all come back together.
fn jitter() -> f64 {
    0.8 + 0.4 * (RandomState::new().hash_one(0u8) as f64 / u64::MAX as f64)
}

/// What an exporter's thread and those who ask of it share.
struct Shared {
    waiting: AtomicUsize,
    closing: AtomicBool,
    closed: Notify,
    outcomes: Mutex<Vec<Result<(), String>>>,
}

impl Shared {
    fn outcomes(&self) -> MutexGuard<'_, Vec<Result<(), String>>> {
        self.outcomes.lock().expect("no one panics while saying an outcome")
    }
}

struct Sending {
    target: Target,
    shared: Arc<Shared>,
    connection: Option<Connection>,
}

impl Sending {
    async fn answered(&self, response: Response<Incoming>) -> Result<(), Refused> {
        let (head, body) = response.into_parts();
        let body = body.collect().await.map_err(|e| self.lost(why(e)))?;
        match self.target.protocol {
            Protocol::Http => {
                let status = head.status.as_u16();
                // As the SDK's exporter reads one: a redirect is not followed and is no failure.
                if (200..400).contains(&status) {
                    return Ok(());
                }
                Err(Refused {
                    why: format!("the collector answered {}", head.status),
                    again: matches!(status, 429 | 502 | 503 | 504),
                    wait: head
                        .headers
                        .get(RETRY_AFTER)
                        .and_then(|v| retry_after(v.to_str().ok()?)),
                })
            }
            Protocol::Grpc => {
                // The status is in the trailers, or in the headers of an answer that is them alone.
                let of = |headers: &HeaderMap, name: &str| headers.get(name).cloned();
                let said = |name: &str| {
                    body.trailers()
                        .and_then(|t| of(t, name))
                        .or_else(|| of(&head.headers, name))
                };
                let status = said("grpc-status")
                    .and_then(|v| v.to_str().ok()?.parse::<i32>().ok())
                    .unwrap_or_else(|| grpc_status(head.status));
                if status == 0 {
                    return Ok(());
                }
                let message = said("grpc-message").map(|m| String::from_utf8_lossy(m.as_bytes()).into_owned());
                Err(Refused {
                    why: format!(
                        "the collector answered gRPC status {status}{}",
                        message.map(|m| format!(" ({m})")).unwrap_or_default()
                    ),
                    again: self.target.retried.contains(&status),
                    wait: said("google.rpc.retryinfo-bin").and_then(|v| retry_info(v.as_bytes())),
                })
            }
        }
    }

    /// A request the connection did not carry.
    fn lost(&self, why: String) -> Refused {
        Refused {
            why,
            again: self.target.protocol == Protocol::Http || self.target.retried.contains(&UNAVAILABLE),
            wait: None,
        }
    }

    /// One try. A connection kept from an earlier request may have been closed by the collector
    /// since: what it does not carry is sent once more, on a new one.
    async fn attempt(&mut self, body: Bytes) -> Result<(), Refused> {
        if let Some(mut kept) = self.connection.take() {
            if let Ok(response) = kept.send(&self.target, body.clone()).await {
                let answer = self.answered(response).await;
                self.connection = Some(kept);
                return answer;
            }
        }
        let mut opened = Connection::open(&self.target).await.map_err(|e| self.lost(e))?;
        let response = opened.send(&self.target, body).await.map_err(|e| self.lost(e))?;
        let answer = self.answered(response).await;
        self.connection = Some(opened);
        answer
    }

    async fn export(&mut self, message: Vec<u8>) -> Result<(), String> {
        let body = self.target.body(message).map_err(why)?;
        let deadline = Instant::now() + self.target.timeout;
        let mut tried = 0;
        let mut last: Option<String> = None;
        loop {
            let refused = match timeout_at(deadline, self.attempt(body.clone())).await {
                Ok(Ok(())) => return Ok(()),
                Ok(Err(refused)) => refused,
                // The deadline is the export's: there is no time left to try in. What an earlier
                // try was refused for is still the reason; this one was only cut short.
                Err(_) => {
                    let late = format!("no answer within {:?}", self.target.timeout);
                    return Err(last.map_or(late.clone(), |why| format!("{why}; tried again: {late}")));
                }
            };
            let wait = refused
                .wait
                .unwrap_or_else(|| Duration::from_secs(1 << tried).mul_f64(jitter()));
            tried += 1;
            let closing = self.shared.closing.load(Ordering::Acquire);
            if !refused.again || tried == TRIES || closing || wait > deadline.saturating_duration_since(Instant::now())
            {
                return Err(refused.why);
            }
            last = Some(refused.why);
            tokio::select! {
                _ = sleep(wait) => {}
                // Shutting down: what it was waiting to try is tried once more, and no more.
                _ = self.shared.closed.notified() => {}
            }
        }
    }
}

enum Asked {
    Send(otlp::Request),
    /// Everything given so far is sent (or has failed): said on the channel.
    Flush(SyncSender<()>),
}

/// The exporter's loop, until its `Exporter` is shut down and what it was given is sent.
async fn run(mut sending: Sending, mut asked: UnboundedReceiver<Asked>) {
    let (mut bytes, mut spans) = (Vec::new(), 0);
    let mut due = Instant::now();
    loop {
        let next = tokio::select! {
            biased;
            next = asked.recv() => Some(next),
            _ = tokio::time::sleep_until(due), if spans > 0 => None,
        };
        let ended = matches!(next, Some(None));
        let (more, flushed) = match next {
            Some(Some(Asked::Send(request))) => (Some(request), None),
            Some(Some(Asked::Flush(done))) => (None, Some(done)),
            // Its time has come, or nothing more will.
            None | Some(None) => (None, None),
        };
        let full = more.as_ref().is_some_and(|m| spans + m.spans > sending.target.most);
        if spans > 0 && (full || more.is_none()) {
            let outcome = sending.export(std::mem::take(&mut bytes)).await;
            sending.shared.waiting.fetch_sub(spans, Ordering::AcqRel);
            spans = 0;
            let gone = outcome.is_err() && sending.shared.closing.load(Ordering::Acquire);
            sending.shared.outcomes().push(outcome);
            if gone {
                // Shut down with a collector that takes nothing: what is left is not tried.
                return;
            }
        }
        if let Some(done) = flushed {
            // One who no longer waits is told nothing.
            let _ = done.send(());
        }
        if let Some(more) = more {
            if spans == 0 {
                due = Instant::now() + sending.target.delay;
            }
            spans += more.spans;
            bytes.extend_from_slice(&more.bytes);
            if spans >= sending.target.most {
                due = Instant::now();
            }
        } else if ended {
            return;
        }
    }
}

enum State {
    /// Not started: its thread starts with the first request.
    Made(Box<Target>),
    Started(UnboundedSender<Asked>),
    Shut,
}

/// Sends requests to one collector. It belongs to the process that made it: a forked one makes its
/// own, as the thread is not in it.
pub struct Exporter {
    pid: u32,
    shared: Arc<Shared>,
    state: Mutex<State>,
}

impl Exporter {
    /// An error says which of the settings this exporter cannot follow.
    pub fn new(settings: Settings) -> Result<Self, String> {
        Ok(Self {
            pid: std::process::id(),
            shared: Arc::new(Shared {
                waiting: AtomicUsize::new(0),
                closing: AtomicBool::new(false),
                closed: Notify::new(),
                outcomes: Mutex::default(),
            }),
            state: Mutex::new(State::Made(Box::new(Target::new(settings)?))),
        })
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().expect("no one panics while asking of an exporter")
    }

    /// Gives `requests` to the exporter's thread. Nothing waits for the collector.
    pub fn send(&self, requests: Vec<otlp::Request>) -> io::Result<()> {
        let mut state = self.state();
        if let State::Made(_) = *state {
            let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build()?;
            let (queue, asked) = unbounded_channel();
            let State::Made(target) = std::mem::replace(&mut *state, State::Started(queue)) else {
                unreachable!("matched above, under the lock");
            };
            let sending = Sending {
                target: *target,
                shared: self.shared.clone(),
                connection: None,
            };
            ops_runtime::serve("provisa-otlp", move || runtime.block_on(run(sending, asked)))?;
        }
        let State::Started(queue) = &*state else {
            return Err(io::Error::other("the exporter is shut down"));
        };
        let mut unkept = 0;
        for request in requests {
            let spans = request.spans;
            if self.shared.waiting.load(Ordering::Acquire) + spans > MOST_WAITING {
                unkept += spans;
                continue;
            }
            self.shared.waiting.fetch_add(spans, Ordering::AcqRel);
            queue.send(Asked::Send(request)).map_err(io::Error::other)?;
        }
        if unkept > 0 {
            let said = format!("{MOST_WAITING} spans are waiting for it already; {unkept} more are dropped");
            self.shared.outcomes().push(Err(said));
        }
        Ok(())
    }

    /// Waits until everything given so far is sent or has failed; whether it was within `timeout`.
    pub fn flush(&self, timeout: Duration) -> bool {
        let (done, flushed) = sync_channel(1);
        match &*self.state() {
            State::Started(queue) => {
                if queue.send(Asked::Flush(done)).is_err() {
                    return true; // its thread has ended: nothing is left to send
                }
            }
            State::Made(_) | State::Shut => return true,
        }
        flushed.recv_timeout(timeout).is_ok()
    }

    /// Sends what is left, trying nothing again, and ends the thread; whether all of it was sent
    /// or had failed within `timeout`.
    pub fn shutdown(&self, timeout: Duration) -> bool {
        self.shared.closing.store(true, Ordering::Release);
        self.shared.closed.notify_one();
        let done = self.flush(timeout);
        // The queue's end ends the loop.
        *self.state() = State::Shut;
        done
    }

    /// What became of each request since this was last asked, in order: sent, or why not.
    pub fn outcomes(&self) -> Vec<Result<(), String>> {
        std::mem::take(&mut *self.shared.outcomes())
    }
}

impl Drop for Exporter {
    fn drop(&mut self) {
        if self.pid != std::process::id() {
            // Its thread is the parent's. Dropping the queue would wake it, through what the fork
            // left behind (ops_runtime's Workers::run says why that is never done).
            if let Ok(state) = self.state.get_mut() {
                std::mem::forget(std::mem::replace(state, State::Shut));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_collectors_waits_are_read() {
        // RetryInfo { retry_delay: { seconds: 2, nanos: 500000000 } }, with and without padding.
        let info = base64::engine::general_purpose::STANDARD.encode([10, 8, 8, 2, 16, 128, 202, 181, 238, 1]);
        for encoded in [info.as_str(), info.trim_end_matches('=')] {
            assert_eq!(retry_info(encoded.as_bytes()), Some(Duration::from_millis(2500)));
        }
        assert_eq!(retry_info(b"not base64!"), None);
        // One below no time at all (seconds: -1) is longer than any deadline leaves.
        let negative = [10, 11, 8, 255, 255, 255, 255, 255, 255, 255, 255, 255, 1];
        let encoded = base64::engine::general_purpose::STANDARD.encode(negative);
        assert_eq!(retry_info(encoded.as_bytes()), Some(Duration::from_secs(u64::MAX)));
        assert_eq!(retry_after(" 1.5 "), Some(Duration::from_millis(1500)));
        assert_eq!(retry_after("Wed, 21 Oct 2015 07:28:00 GMT"), Some(Duration::ZERO));
        assert_eq!(retry_after("soon"), None);
        assert!((0.8..=1.2).contains(&jitter()));
    }

    #[test]
    fn a_setting_it_cannot_follow_is_said() {
        let settings = |endpoint: &str, protocol, headers| Settings {
            endpoint: endpoint.into(),
            protocol,
            headers,
            timeout: Duration::from_secs(1),
            compression: Compression::None,
            trust: None,
            retried: vec![],
            most: 512,
            delay: Duration::ZERO,
        };
        let refused = |s| Exporter::new(s).err().unwrap();
        assert!(refused(settings("unix:/run/otel", Protocol::Grpc, vec![])).contains("endpoint"));
        assert!(refused(settings("https://c:4317", Protocol::Grpc, vec![])).contains("trust"));
        let bad = vec![("a b".to_owned(), "x".to_owned())];
        assert!(refused(settings("http://c:4317", Protocol::Grpc, bad)).contains("header"));
        assert!(Exporter::new(settings("http://[::1]:4318/v1/traces", Protocol::Http, vec![])).is_ok());
    }
}
