// A kept read answered: the order of docs/arch/compiled-operations.md, section 7.

use std::cell::Cell;
use std::future::Future;
use std::net::SocketAddr;
use std::pin::pin;
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use ops_bind::{postgres, Bind, Binder, Inputs, Value};
use ops_pgexec::{After, Cancelled, Exchange, Failure, Statement, Stop};
use ops_plans::{Kept, KeptPlans};
use ops_token::{Planes, Principal, PrincipalKey, Serving};
use tokio::time::{sleep, timeout_at};

use crate::front::{
    Adapter, Connection, Connections, Encoded, Field, Front, LogLine, Org, Pending, Recorder, Seen, Served, Tracer,
};
use crate::http::Ask;
use crate::json;
use crate::run::{run, Limits};

const BEARER: &str = "bearer ";
/// How soon a full audit queue is asked again.
const RECORD_AGAIN: Duration = Duration::from_millis(2);

/// An answer as it is written to the client.
pub struct Answer {
    pub bytes: Vec<u8>,
    org: Arc<str>,
    /// Its JSON's length, which is what is metered.
    document: u64,
    line: Option<LogLine>,
    /// Who is told of the request once it is answered, and what.
    trace: Option<(Arc<dyn Tracer>, Seen)>,
    started: Instant,
}

#[allow(clippy::large_enum_variant)] // moved once, to the connection that sends it
pub enum Outcome {
    Answer(Answer),
    /// Python answers the request, as it was sent.
    Python,
    /// Python raises the failure named by this header line, which the request is given first.
    Failed(String),
}

/// Why a kept read gave no answer.
enum Short {
    Python,
    /// The root field so numbered failed.
    Failed(usize, Failure),
}

impl Short {
    fn of(field: usize, failure: Failure) -> Self {
        match failure {
            // Python's server sees the same: the request ends there as it ends for any client
            // that leaves.
            Failure::ClientGone => Self::Python,
            failure => Self::Failed(field, failure),
        }
    }
}

struct Variables<'a, 'b>(&'a json::Body<'b>);

impl Inputs for Variables<'_, '_> {
    fn variable(&self, name: &str, path: &[Box<str>]) -> Option<Value> {
        if !path.is_empty() {
            return None;
        }
        json::bindable(self.0.variable(name)?)
    }

    fn session(&self, _name: &str) -> Option<Box<str>> {
        // No plan that reads one is kept (provisa/api/http_graphql.py).
        None
    }
}

impl Adapter {
    /// Answers `request`, head and body, when its plan is kept. `dialled` is the address `client`
    /// reached, and `gone` is ready when it stops sending.
    pub async fn answer(
        &self,
        request: &[u8],
        (client, dialled): (SocketAddr, SocketAddr),
        close: bool,
        gone: impl Future<Output = ()>,
    ) -> Outcome {
        let (started, at) = (Instant::now(), SystemTime::now());
        let Some(front) = self.front() else { return Outcome::Python };
        let Some(ask) = Ask::read(request) else { return Outcome::Python };
        let stopping = self.stopping.notified();
        let ended = async {
            tokio::select! {
                () = gone => Cancelled::ClientGone,
                () = stopping => Cancelled::Deadline,
            }
        };
        let mut limits = Limits { until: started + front.timeout, ended: pin!(ended), over: false };
        match self.read(&front, &ask, started, &mut limits).await {
            Ok(Read { org, body, reads, tracer }) => Outcome::Answer(Answer {
                bytes: written(&front, &body, ask.origin, close),
                org,
                document: body.len() as u64,
                line: front.access_log.then_some(LogLine { client, status: 200 }),
                trace: tracer.map(|tracer| {
                    let (host, agent) = (ask.host.map(Into::into), ask.agent.map(Into::into));
                    (tracer, Seen { client, dialled, host, agent, at, took: Duration::ZERO, reads })
                }),
                started,
            }),
            Err(Short::Python) => Outcome::Python,
            Err(Short::Failed(field, failure)) => Outcome::Failed(self.fail(field, failure)),
        }
    }

    /// The client has been sent `answer`.
    pub fn sent(&self, answer: Answer) {
        self.count(&answer.org, answer.document, answer.line);
        if let Some((tracer, seen)) = answer.trace {
            tracer.answered(Seen { took: answer.started.elapsed(), ..seen });
        }
    }

    async fn read<G: Future<Output = Cancelled>>(
        &self,
        front: &Front,
        ask: &Ask<'_>,
        started: Instant,
        limits: &mut Limits<'_, G>,
    ) -> Result<Read, Short> {
        let caller = self.caller(front, ask, limits).await.ok_or(Short::Python)?;
        let key = caller.org.key(ask, &caller.role).ok_or(Short::Python)?;
        let plan: Arc<Kept<Served>> = caller.org.plans.find(&key, SystemTime::now()).map_err(|_| Short::Python)?;
        if plan.served.tracer.as_ref().is_some_and(|t| !t.ready()) {
            return Err(Short::Python);
        }
        // The role's own, in place of the transport's (REQ-1980).
        if let Some(ms) = plan.role_limit_ms {
            limits.until = started + Duration::from_millis(ms);
        }
        let mut body = b"{\"data\":{".to_vec();
        let mut rows = 0;
        let mut reads = Vec::with_capacity(plan.served.fields.len());
        // Handed over once every field has its answer: Python records a request it answers itself.
        let mut owed = Vec::with_capacity(plan.served.fields.len() + 1);
        for (at, field) in plan.served.fields.iter().enumerate() {
            let begun = Instant::now();
            let encoded = answered(at, field, ask, limits).await?;
            let read = pending(&caller, begun, encoded.read);
            reads.push(read.duration);
            owed.push((field.recorder.as_deref(), read));
            rows += encoded.rows.unwrap_or(0);
            if at > 0 {
                body.push(b',');
            }
            body.extend_from_slice(&field.open);
            body.extend_from_slice(&encoded.body);
        }
        body.extend_from_slice(b"}}");
        owed.push((plan.served.recorder.as_deref(), pending(&caller, started, rows)));
        for (recorder, pending) in owed {
            if let Some(recorder) = recorder {
                record(recorder, pending, limits.until).await?;
            }
        }
        Ok(Read { org: caller.org.id.clone(), body, reads, tracer: plan.served.tracer.clone() })
    }

    async fn caller<G: Future<Output = Cancelled>>(
        &self,
        front: &Front,
        ask: &Ask<'_>,
        limits: &mut Limits<'_, G>,
    ) -> Option<Caller> {
        let Some(secured) = &front.secured else {
            let (org, _) = front.orgs.get(&front.home)?;
            return Some(Caller {
                org: org.clone(),
                user_id: front.anonymous.clone(),
                // As it was sent: what Python makes of it is the plan's.
                role: ask.roles.unwrap_or_default().into(),
            });
        };
        let header = ask.authorization?;
        let credential = header
            .get(..BEARER.len())
            .filter(|scheme| scheme.eq_ignore_ascii_case(BEARER))
            .map(|_| &header[BEARER.len()..])?;
        let org = self.named_org(ask)?;
        let found = secured.principals.find(&PrincipalKey::new(credential, org.as_deref(), ask.roles, None))?;
        let (org, model) = front.orgs.get(found.org_id()?)?;
        let connection = lent(&secured.connections, limits).await?;
        let stop = Stop::new();
        let exchange = found.planes().exchange(connection.session.clone(), stop.clone())?;
        let (read, after) = run(exchange, &stop, limits).await;
        connection.give_back(after);
        let reading = Planes::reading(&read.ok()?).ok()?;
        let now = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs().try_into().ok()?;
        let serving = Serving { rules: secured.rules, model: *model };
        let principal: Arc<Principal> = secured.principals.settle(found, reading, serving, now)?;
        Some(Caller { org: org.clone(), user_id: principal.user_id.clone(), role: principal.role_id.clone() })
    }
}

struct Read {
    org: Arc<str>,
    body: Vec<u8>,
    reads: Vec<Duration>,
    tracer: Option<Arc<dyn Tracer>>,
}

struct Caller {
    org: Arc<Org>,
    user_id: Arc<str>,
    role: Arc<str>,
}

/// A connection in its turn; None when the request ended first, or Python is to open one.
async fn lent<G: Future<Output = Cancelled>>(connections: &Arc<dyn Connections>, limits: &mut Limits<'_, G>) -> Option<Connection> {
    tokio::select! {
        biased;
        lent = timeout_at(limits.until.into(), connections.clone().lend()) => lent.ok().flatten(),
        _ = limits.ended.as_mut(), if !limits.over => {
            limits.over = true;
            None
        }
    }
}

/// One root field: its values bound, its statement run and its rows written.
async fn answered<G: Future<Output = Cancelled>>(
    at: usize,
    field: &Field,
    ask: &Ask<'_>,
    limits: &mut Limits<'_, G>,
) -> Result<Encoded, Short> {
    let bound = Binder.bind(&field.template, &Variables(&ask.body)).map_err(|_| Short::Python)?;
    let (values, types) = postgres::wire(&bound.values).map_err(|_| Short::Python)?;
    let text = std::ffi::CString::new(&*bound.text).map_err(|_| Short::Python)?;
    let statement = Statement { text: text.into(), types, zone: None };
    let Some(connection) = lent(&field.connections, limits).await else {
        // Its time went waiting its turn: Python's would go again.
        let late = Instant::now() >= limits.until;
        return Err(if late { Short::Failed(at, Failure::Deadline) } else { Short::Python });
    };
    // The encoder reads no other session's text, and the values were written for UTF-8.
    if !connection.session.facts.raw_readable {
        connection.give_back(After::Keep);
        return Err(Short::Python);
    }
    if !connection.session.begin() {
        return Err(Short::Python);
    }
    let facts = connection.session.facts.clone();
    let stop = Stop::new();
    let exchange = Exchange::new(connection.session.clone(), stop.clone(), &statement, values);
    let (result, after) = run(exchange, &stop, limits).await;
    connection.give_back(after);
    let result = result.map_err(|failure| Short::of(at, failure))?;
    let encoded = if field.encoder.is_long(&result) {
        let encoder = field.encoder.clone();
        let facts = facts.clone();
        tokio::task::spawn_blocking(move || encoder.encode(result, facts.zone.as_deref())).await.map_err(|_| Short::Python)?
    } else {
        field.encoder.encode(result, facts.zone.as_deref())
    };
    let encoded = encoded.map_err(|_| Short::Python)?;
    // Python looks for the row after the last one, and says so when there is one (REQ-1949).
    if field.cut_at.is_some_and(|limit| encoded.read >= limit) {
        return Err(Short::Python);
    }
    Ok(encoded)
}

/// What a read begun at `begun` and finished now is recorded with.
fn pending(caller: &Caller, begun: Instant, rows: u64) -> Pending {
    Pending { user_id: caller.user_id.clone(), duration: begun.elapsed(), at: SystemTime::now(), rows }
}

/// Hands a finished read's record to the audit queue, waiting for room until the request's time
/// is up. Python then reads again, and raises what it raises for a queue it cannot use.
async fn record(recorder: &dyn Recorder, mut pending: Pending, until: Instant) -> Result<(), Short> {
    loop {
        match recorder.record(pending) {
            Ok(()) => return Ok(()),
            Err(Some(back)) if Instant::now() < until => pending = back,
            Err(_) => return Err(Short::Python),
        }
        sleep(RECORD_AGAIN).await;
    }
}

/// The answer as uvicorn writes it: one chunk, since Python sends the same document in chunks.
fn written(front: &Front, body: &[u8], origin: Option<&str>, close: bool) -> Vec<u8> {
    let mut out = Vec::with_capacity(body.len() + 512);
    out.extend_from_slice(b"HTTP/1.1 200 OK\r\n");
    if front.dated {
        out.extend_from_slice(b"date: ");
        out.extend_from_slice(&date());
        out.extend_from_slice(b"\r\n");
    }
    match origin {
        None => out.extend_from_slice(&front.headers),
        Some(origin) => {
            let (before, after) = &front.origin_headers;
            out.extend_from_slice(before);
            out.extend_from_slice(origin.as_bytes());
            out.extend_from_slice(after);
        }
    }
    if close {
        out.extend_from_slice(b"connection: close\r\n");
    }
    out.extend_from_slice(format!("transfer-encoding: chunked\r\n\r\n{:x}\r\n", body.len()).as_bytes());
    out.extend_from_slice(body);
    out.extend_from_slice(b"\r\n0\r\n\r\n");
    out
}

/// Now, as a Date header has it, written once a second.
fn date() -> [u8; 29] {
    thread_local!(static WRITTEN: Cell<(u64, [u8; 29])> = const { Cell::new((u64::MAX, [0; 29])) });
    let now = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs());
    WRITTEN.with(|held| {
        if held.get().0 != now {
            held.set((now, date_of(now)));
        }
        held.get().1
    })
}

fn date_of(seconds: u64) -> [u8; 29] {
    const DAYS: [&str; 7] = ["Thu", "Fri", "Sat", "Sun", "Mon", "Tue", "Wed"];
    const MONTHS: [&str; 12] = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    let (days, clock) = (seconds / 86_400, seconds % 86_400);
    // The civil date of a day number, by years that begin in March (Howard Hinnant's algorithm).
    let z = days + 719_468;
    let (era, of_era) = (z / 146_097, z % 146_097);
    let year_of_era = (of_era - of_era / 1460 + of_era / 36_524 - of_era / 146_096) / 365;
    let day_of_year = of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let m = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * m + 2) / 5 + 1;
    let month = (m + 2) % 12;
    let year = year_of_era + era * 400 + u64::from(month < 2);
    let text = format!(
        "{}, {day:02} {} {year:04} {:02}:{:02}:{:02} GMT",
        DAYS[(days % 7) as usize],
        MONTHS[month as usize],
        clock / 3600,
        clock / 60 % 60,
        clock % 60
    );
    text.as_bytes().try_into().expect("a date is 29 bytes")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_date_is_written_as_http_has_it() {
        for (at, text) in [
            (0, "Thu, 01 Jan 1970 00:00:00 GMT"),
            (784_111_777, "Sun, 06 Nov 1994 08:49:37 GMT"),
            (1_709_210_096, "Thu, 29 Feb 2024 12:34:56 GMT"),
            (1_798_761_599, "Thu, 31 Dec 2026 23:59:59 GMT"),
        ] {
            assert_eq!(std::str::from_utf8(&date_of(at)).unwrap(), text);
        }
    }
}
