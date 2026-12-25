// The compiled load generator of the restricted, scaling and nested tables (REQ-2396): one blocking
// thread a connection, each sending HTTP/1.1 requests one after another on its own keep-alive
// connection: one request again and again, or the next of a sequence all the connections share. Standard library only: `rustc --edition 2021 -O loadgen.rs` builds it (loadgen.py).
//
// stdin: `address HOST:PORT`, `connections N`, `warmup_ms N`, `window_ms N`, `limit_ms N`,
// `grace_ms N`, `samples 0|1`, `keep_bytes N`,
// `requests K`, then K times `expect_bytes N` (0: any length, the first answer's from then on),
// `marker N` with the N bytes whose occurrences in an answer are its rows (0: not counted), and
// `request N` with the N bytes of the request as they are sent. The warm-up takes the sequence's
// first requests and the window goes on from there; past its end it begins again.
// An answer's length, here and below, is that before its closing `extensions` member.
// stdout: `open` once every connection is, `measure` when the window begins, `end` when it ends
// (the caller reads the product's CPU at these), then one JSON line. An answer counts when it
// finished inside the window with status 200, no `"errors"` and the expected length. A request with
// no whole answer `limit_ms` after it was sent is one of `timeouts`. One still open when the window
// ends counts as nothing and is given up `grace_ms` later. With
// `samples 1`, one line `REQUEST NANOSECONDS BYTES ROWS` follows for each answer that counts
// (REQUEST its number in the sequence). With `keep_bytes N` over 0, the JSON line's `differing` says
// how many answers of another length than their request's checked one are kept, and right after that
// line stand, for each, `request REQUEST`, `checked N` with N bytes, `answered N` with N bytes: the
// two answers, each up to its first `keep_bytes`. Nothing is copied where it is 0.

use std::io::{BufRead, BufReader, ErrorKind, Read, Write};
use std::net::TcpStream;
use std::sync::atomic::{AtomicI64, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Barrier, OnceLock};
use std::thread;
use std::time::{Duration, Instant};

const SCAN: usize = 4096;
const SAMPLES: usize = 3;
/// What a request that had no whole answer within the limit is said to be.
const LATE: &str = "no answer within the limit";

#[repr(C)]
struct Timespec {
    sec: i64,
    nsec: i64,
}

extern "C" {
    fn clock_gettime(clock: i32, at: *mut Timespec) -> i32;
}

#[cfg(target_os = "linux")]
const PROCESS_CPU: i32 = 2;
#[cfg(target_os = "macos")]
const PROCESS_CPU: i32 = 12;

fn cpu_seconds() -> f64 {
    let mut at = Timespec { sec: 0, nsec: 0 };
    // SAFETY: the clock is one the system has and `at` is written by the call.
    assert_eq!(unsafe { clock_gettime(PROCESS_CPU, &mut at) }, 0, "no process CPU clock");
    at.sec as f64 + at.nsec as f64 / 1e9
}

struct Request {
    expect: AtomicUsize,
    marker: Vec<u8>,
    /// The rows of its answers; -1 until one is counted.
    rows: AtomicI64,
    /// Its first good answer, up to `keep_bytes`: what the length of every later one is checked by.
    checked: OnceLock<Vec<u8>>,
    bytes: Vec<u8>,
}

struct Spec {
    address: String,
    connections: usize,
    warmup: Duration,
    window: Duration,
    /// How long a request may take; one with no whole answer by then has timed out.
    limit: Duration,
    /// How long after the window a request sent in it is still waited for: it does not count.
    grace: Duration,
    samples: bool,
    keep_bytes: usize,
    requests: Vec<Request>,
    next: AtomicU64,
}

fn word(input: &mut impl BufRead, name: &str) -> String {
    let mut line = String::new();
    input.read_line(&mut line).expect("stdin");
    let (key, value) = line.trim_end().split_once(' ').expect("a name and a value");
    assert_eq!(key, name);
    value.to_string()
}

fn number(input: &mut impl BufRead, name: &str) -> usize {
    word(input, name).parse().expect("a number")
}

fn bytes(input: &mut impl BufRead, name: &str) -> Vec<u8> {
    let mut held = vec![0; number(input, name)];
    input.read_exact(&mut held).expect("the bytes");
    held
}

fn spec() -> Spec {
    let mut input = BufReader::new(std::io::stdin().lock());
    let address = word(&mut input, "address");
    let connections = number(&mut input, "connections");
    let warmup = Duration::from_millis(number(&mut input, "warmup_ms") as u64);
    let window = Duration::from_millis(number(&mut input, "window_ms") as u64);
    let limit = Duration::from_millis(number(&mut input, "limit_ms") as u64);
    let grace = Duration::from_millis(number(&mut input, "grace_ms") as u64);
    let samples = number(&mut input, "samples") == 1;
    let keep_bytes = number(&mut input, "keep_bytes");
    let requests: Vec<_> = (0..number(&mut input, "requests"))
        .map(|_| Request {
            expect: AtomicUsize::new(number(&mut input, "expect_bytes")),
            marker: bytes(&mut input, "marker"),
            rows: AtomicI64::new(-1),
            checked: OnceLock::new(),
            bytes: bytes(&mut input, "request"),
        })
        .collect();
    assert!(!requests.is_empty(), "no request");
    Spec { address, connections, warmup, window, limit, grace, samples, keep_bytes, requests, next: AtomicU64::new(0) }
}

/// How many times `marker` stands in `body`.
fn occurrences(body: &[u8], marker: &[u8]) -> i64 {
    let Some(&first) = marker.first() else { return 0 };
    let (mut found, mut at) = (0, 0);
    while let Some(next) = body[at..].iter().position(|&b| b == first) {
        at += next;
        if body[at..].starts_with(marker) {
            found += 1;
            at += marker.len();
        } else {
            at += 1;
        }
    }
    found
}

struct Connection(BufReader<TcpStream>);

fn connect(address: &str) -> std::io::Result<Connection> {
    let stream = TcpStream::connect(address)?;
    stream.set_nodelay(true)?;
    Ok(Connection(BufReader::with_capacity(64 * 1024, stream)))
}

fn bad(what: &str) -> std::io::Error {
    std::io::Error::other(what.to_string())
}

impl Connection {
    fn line(&mut self, line: &mut String) -> std::io::Result<()> {
        line.clear();
        if self.0.read_line(line)? == 0 {
            return Err(bad("the server closed the connection"));
        }
        line.truncate(line.trim_end().len());
        Ok(())
    }

    /// One request and its answer's status, the body in `body`.
    fn ask(&mut self, request: &[u8], body: &mut Vec<u8>, within: Duration) -> std::io::Result<u16> {
        self.0.get_mut().set_read_timeout(Some(within))?;
        self.0.get_mut().write_all(request)?;
        let mut line = String::new();
        self.line(&mut line)?;
        let status = line.split(' ').nth(1).and_then(|s| s.parse().ok()).ok_or_else(|| bad("no status"))?;
        let (mut length, mut chunked) = (None, false);
        loop {
            self.line(&mut line)?;
            if line.is_empty() {
                break;
            }
            let (name, value) = line.split_once(':').ok_or_else(|| bad("not a header"))?;
            if name.eq_ignore_ascii_case("content-length") {
                length = Some(value.trim().parse::<usize>().map_err(|_| bad("not a length"))?);
            } else if name.eq_ignore_ascii_case("transfer-encoding") {
                chunked = value.trim().eq_ignore_ascii_case("chunked");
            }
        }
        body.clear();
        if chunked {
            loop {
                self.line(&mut line)?;
                let size = line.split(';').next().unwrap_or_default();
                let size = usize::from_str_radix(size, 16).map_err(|_| bad("not a chunk size"))?;
                self.fill(body, size)?;
                self.line(&mut line)?; // the chunk's line end, or the last one's empty trailer
                if size == 0 {
                    return Ok(status);
                }
            }
        }
        let length = length.ok_or_else(|| bad("neither a length nor chunks"))?;
        self.fill(body, length)?;
        Ok(status)
    }

    fn fill(&mut self, body: &mut Vec<u8>, more: usize) -> std::io::Result<()> {
        let at = body.len();
        body.resize(at + more, 0);
        self.0.read_exact(&mut body[at..])
    }
}

/// The bytes of an answer before its closing `extensions` member, all of them when it has none:
/// Provisa's holds the request's own timings (REQ-2441), which change in width.
fn sized(body: &[u8]) -> usize {
    let mark = b",\"extensions\":";
    let from = body.len().saturating_sub(SCAN);
    body[from..].windows(mark.len()).rposition(|w| w == mark).map_or(body.len(), |at| from + at)
}

fn failure(status: u16, body: &[u8], expect: usize) -> Option<String> {
    let has = |part: &[u8]| part.windows(8).any(|w| w == b"\"errors\"");
    if status != 200 {
        return Some(format!("HTTP {status}"));
    }
    if has(&body[..body.len().min(SCAN)]) || has(&body[body.len().saturating_sub(SCAN)..]) {
        return Some("GraphQL errors".into());
    }
    (expect != 0 && sized(body) != expect).then(|| format!("answer of {} bytes, the checked one was {expect}", sized(body)))
}

/// An answer of another length than its request's checked one: the request's number, and the answer.
type Differing = (usize, Vec<u8>);

/// A request's number and the nanoseconds its answer took.
type Answered = (usize, u64);

fn percentile(sorted: &[u64], q: f64) -> String {
    if sorted.is_empty() {
        return "null".into();
    }
    let at = ((q / 100.0 * sorted.len() as f64).ceil() as usize).max(1) - 1;
    format!("{:.6}", sorted[at] as f64 / 1e6)
}

fn main() {
    let spec = Arc::new(spec());
    let open = Arc::new(Barrier::new(spec.connections + 1));
    let go = Arc::new(Barrier::new(spec.connections + 1));
    let threads: Vec<_> = (0..spec.connections)
        .map(|_| {
            let (spec, open, go) = (spec.clone(), open.clone(), go.clone());
            let run = move || {
                let mut connection = Some(connect(&spec.address).expect("a connection"));
                open.wait();
                go.wait();
                let from = Instant::now() + spec.warmup;
                let until = from + spec.window;
                let (mut took, mut errors, mut body) = (Vec::<Answered>::new(), Vec::<String>::new(), Vec::new());
                let (mut failed, mut late, mut differing) = (0u64, 0u64, Vec::<Differing>::new());
                let kept = |body: &[u8]| body[..body.len().min(spec.keep_bytes)].to_vec();
                while Instant::now() < until {
                    let number = spec.next.fetch_add(1, Ordering::Relaxed) as usize % spec.requests.len();
                    let request = &spec.requests[number];
                    let sent = Instant::now();
                    let mut other_length = false;
                    let said = match &mut connection {
                        Some(c) => match c.ask(&request.bytes, &mut body, spec.limit.min(until + spec.grace - sent)) {
                            Ok(_) if sent.elapsed() > spec.limit => Some(LATE.into()),
                            Ok(status) => {
                                let expect = request.expect.load(Ordering::Relaxed);
                                let said = failure(status, &body, expect);
                                other_length = said.is_some() && failure(status, &body, 0).is_none();
                                said
                            }
                            Err(e) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {
                                connection = None;
                                Some(LATE.into())
                            }
                            Err(e) => {
                                connection = None;
                                Some(format!("connection: {e}"))
                            }
                        },
                        None => {
                            connection = connect(&spec.address).ok();
                            if connection.is_some() {
                                continue;
                            }
                            thread::sleep(Duration::from_millis(5));
                            Some("connection: refused".into())
                        }
                    };
                    let done = Instant::now();
                    // The first answer alone: two connections may each have it as their first.
                    if said.is_none() && request.checked.get().is_none() && request.checked.set(kept(&body)).is_ok() {
                        request.expect.store(sized(&body), Ordering::Relaxed);
                        request.rows.store(occurrences(&body, &request.marker), Ordering::Relaxed);
                    }
                    if done < from || done > until {
                        continue;
                    }
                    match said {
                        None => took.push((number, (done - sent).as_nanos() as u64)),
                        Some(said) if said == LATE => late += 1,
                        Some(said) => {
                            failed += 1;
                            if other_length && spec.keep_bytes > 0 && differing.len() < SAMPLES {
                                differing.push((number, kept(&body)));
                            }
                            if errors.len() < SAMPLES && !errors.contains(&said) {
                                errors.push(said);
                            }
                        }
                    }
                }
                (took, failed, late, errors, differing)
            };
            thread::Builder::new().stack_size(256 * 1024).spawn(run).expect("a thread")
        })
        .collect();
    open.wait();
    println!("open");
    go.wait();
    thread::sleep(spec.warmup);
    println!("measure");
    let (cpu, began) = (cpu_seconds(), Instant::now());
    thread::sleep(spec.window);
    let (cpu, window) = (cpu_seconds() - cpu, began.elapsed().as_secs_f64());
    println!("end");
    let (mut took, mut failed, mut late, mut errors) = (Vec::new(), 0, 0, Vec::<String>::new());
    let mut differing = Vec::<Differing>::new();
    for t in threads {
        let (t, f, l, e, d) = t.join().expect("a load thread");
        took.extend(t);
        failed += f;
        late += l;
        differing.extend(d);
        differing.truncate(SAMPLES);
        for said in e {
            if errors.len() < SAMPLES && !errors.contains(&said) {
                errors.push(said);
            }
        }
    }
    let answered: Vec<Answered> = took;
    let mut took: Vec<u64> = answered.iter().map(|&(_, ns)| ns).collect();
    took.sort_unstable();
    let samples: Vec<_> = errors.iter().map(|e| format!("{:?}", e)).collect();
    println!(
        "{{\"requests\": {}, \"errors\": {failed}, \"timeouts\": {late}, \"error_samples\": [{}], \"window_s\": {window:.6}, \
         \"cpu_s\": {cpu:.6}, \"p50_ms\": {}, \"p95_ms\": {}, \"p99_ms\": {}, \"differing\": {}}}",
        took.len(),
        samples.join(", "),
        percentile(&took, 50.0),
        percentile(&took, 95.0),
        percentile(&took, 99.0),
        differing.len(),
    );
    let mut out = std::io::BufWriter::new(std::io::stdout().lock());
    for (number, answered) in &differing {
        // None where the caller stated the length and no answer had it.
        let checked = spec.requests[*number].checked.get().map_or(&[][..], |held| held);
        writeln!(out, "request {number}").expect("stdout");
        for (name, body) in [("checked", checked), ("answered", answered)] {
            writeln!(out, "{name} {}", body.len()).expect("stdout");
            out.write_all(body).expect("stdout");
        }
    }
    if spec.samples {
        for (number, ns) in answered {
            let request = &spec.requests[number];
            let (bytes, rows) = (request.expect.load(Ordering::Relaxed), request.rows.load(Ordering::Relaxed));
            writeln!(out, "{number} {ns} {bytes} {rows}").expect("stdout");
        }
    }
}
