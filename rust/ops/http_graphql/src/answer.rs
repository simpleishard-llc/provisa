// A kept read answered: the order of docs/arch/compiled-operations.md, section 7.

use std::mem;
use std::net::SocketAddr;
use std::pin::pin;
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use ops_bind::{postgres, Bind, Binder, Inputs, Value};
use ops_pgexec::{After, Cancelled, Exchange, Failure, RawResult, Statement, Stop, Values};
use ops_plans::Kept;
use ops_token::{Moment, Principal, PrincipalKey, Serving};
use tokio::time::{sleep, sleep_until, timeout_at};

use crate::front::{
    Adapter, CachedTimes, Connection, Connections, Fault, Field, Front, LogLine, Org, Part, Pending, Reads, Recorder,
    Run, Said, Seen, Served, Started, Statements, Thrown, Tracer, Unwritten, Writing,
};
use crate::http::Ask;
use crate::json;
use crate::run::{Client, Given, Limits, Running};
use crate::sending::Sending;

const BEARER: &str = "bearer ";
/// How soon a full audit queue is asked again.
const RECORD_AGAIN: Duration = Duration::from_millis(2);
/// An aggregate of more rows is computed off the event loop.
const MANY: u64 = 1024;

/// An answer as it is written to the client.
pub struct Answer {
    /// What is left to send of it.
    pub bytes: Vec<u8>,
    /// False when it ended before its document did, as Python ends one whose request is over: the
    /// connection closes there.
    pub whole: bool,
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
pub(crate) enum Short {
    Python,
    /// The read so numbered failed, from 0 in the order Python's own path begins them.
    Failed(usize, Fault),
}

/// Why a root field's rows ended early.
enum Stopped {
    /// Something of it is Python's.
    Python,
    Source(Failure),
    /// The encoder refuses them, as Python's would.
    Refused(String),
    /// Python's driver or encoder raised this exception, in these words.
    Raised(String, Thrown),
}

impl Stopped {
    /// Of the root field so numbered, with nothing of the answer sent.
    fn short(self, field: usize) -> Short {
        match self {
            // Python's server sees the same: the request ends there as it ends for any client
            // that leaves.
            Self::Python | Self::Refused(_) | Self::Source(Failure::ClientGone) => Short::Python,
            Self::Source(failure) => Short::Failed(field, Fault::Statement(failure)),
            Self::Raised(_, error) => Short::Failed(field, Fault::Raised(error)),
        }
    }

    /// Whether it is the field's own failure, which Python's own path answers in the answer's
    /// errors once the field's first batch of rows is read (cache/parts.py, `_guarded`); any other
    /// ends the request.
    fn is_fields(&self) -> bool {
        matches!(self, Self::Refused(_) | Self::Raised(..) | Self::Source(Failure::Server(_) | Failure::Lost(_)))
    }

    /// What the answer says of the field, in Python's words; None when the request itself is over.
    fn said(self) -> Option<String> {
        match self {
            Self::Refused(said) | Self::Raised(said, _) => Some(said),
            Self::Source(Failure::Server(e)) => Some(without_severity(&e.message).into()),
            Self::Source(Failure::Lost(said)) => Some(match said.split_once(" failed: ") {
                Some((step, said)) => format!("{step} failed: {}", without_severity(said)),
                None => said.into(),
            }),
            Self::Python | Self::Source(_) => None,
        }
    }
}

/// Adds to `warnings` each of `said` it does not hold yet.
fn heed(warnings: &mut Vec<Arc<str>>, said: Vec<Arc<str>>) {
    for warning in said {
        if !warnings.contains(&warning) {
            warnings.push(warning);
        }
    }
}

/// libpq's message as psycopg's exception has it.
fn without_severity(message: &str) -> &str {
    let said = match message.split_once(':') {
        Some((severity, said)) if said.starts_with("  ") && !severity.contains(char::is_whitespace) => said,
        _ => message,
    };
    said.trim()
}

impl From<Unwritten> for Stopped {
    fn from(why: Unwritten) -> Self {
        match why {
            Unwritten::Python => Self::Python,
            Unwritten::Refused(said) => Self::Refused(said),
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
    /// Answers `request`, head and body, when its plan is kept: an answer of few rows whole, to be
    /// sent, and one of many as they are read, all but its end sent to `client` here. `dialled` is
    /// the address the client at `from` reached.
    pub async fn answer<C: Client>(
        &self,
        request: &[u8],
        (from, dialled): (SocketAddr, SocketAddr),
        close: bool,
        client: &mut C,
    ) -> Outcome {
        let (started, at) = (Instant::now(), SystemTime::now());
        let Some(front) = self.front() else { return Outcome::Python };
        let Some(ask) = Ask::read(request) else { return Outcome::Python };
        let stopping = pin!(self.stopping.notified());
        let mut limits = Limits { until: started + front.timeout, client, stopping, over: false };
        let mut sending = Sending::new(&front, ask.origin, close);
        match self.read(&front, &ask, started, &mut limits, &mut sending).await {
            Ok(Read { org, whole, reads, rows, cached, tracer }) => Outcome::Answer(Answer {
                document: if whole { sending.document() } else { sending.sent() },
                bytes: if whole { sending.rest() } else { Vec::new() },
                whole,
                org,
                line: front.access_log.then_some(LogLine { client: from, status: 200 }),
                trace: tracer.map(|tracer| {
                    let (host, agent) = (ask.host.map(Into::into), ask.agent.map(Into::into));
                    (tracer, Seen { client: from, dialled, host, agent, at, took: Duration::ZERO, reads, rows, cached })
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

    async fn read<C: Client>(
        &self,
        front: &Front,
        ask: &Ask<'_>,
        started: Instant,
        limits: &mut Limits<'_, C>,
        sending: &mut Sending<'_>,
    ) -> Result<Read, Short> {
        let caller = self.caller(front, ask).ok_or(Short::Python)?;
        let plan: Arc<Kept<Served>> = caller.org.find(ask, &caller.role).ok_or(Short::Python)?;
        if plan.served.tracer.as_ref().is_some_and(|t| !t.ready()) {
            return Err(Short::Python);
        }
        // The role's own, in place of the transport's (REQ-1980).
        if let Some(ms) = plan.role_limit_ms {
            limits.until = started + Duration::from_millis(ms);
        }
        let fields = match &plan.served.reads {
            Reads::Fields(fields) => fields,
            Reads::Cached(cached) => return self.hit(cached, &plan.served, caller, started, limits, sending).await,
        };
        // Every field's, before any of the answer may be sent.
        let statements = fields.iter().map(|field| statement(field, ask)).collect::<Option<Vec<_>>>().ok_or(Short::Python)?;
        let mut source = Source {
            connection: None,
            batch_rows: front.batch_rows,
            read: 0,
            // Whether a row limit cut the answer is said in its head, once every row is read: one
            // that may be cut is held whole. Python keeps none whose rows may pass a batch.
            holds: fields.iter().any(|field| field.cut_at.is_some()),
        };
        // Python's own path reads every value root (an aggregate's map, a `_by_pk` row) before it
        // writes anything of the answer, in the document's order, and only then each list
        // (endpoint._answer_of_parts): a value root's failure is the request's, however many rows
        // of a list come before it in the document. Its reads are numbered in that order.
        let mut ready: Vec<Option<Ready>> = statements.into_iter().map(Some).collect();
        let mut values: Vec<Option<Vec<u8>>> = fields.iter().map(|_| None).collect();
        let mut reads: Vec<Option<Duration>> = fields.iter().map(|_| None).collect();
        // Handed over once every field has its answer: Python records a request it answers itself.
        let mut owed = Vec::with_capacity(fields.len() + 1);
        let (mut rows, mut errors, mut whole) = (0, Vec::new(), true);
        let mut warnings: Vec<Arc<str>> = Vec::new();
        let mut number = 0;
        let holds = mem::replace(&mut source.holds, true);
        for (at, field) in fields.iter().enumerate().filter(|(_, field)| !field.run.is_list()) {
            let begun = Instant::now();
            source.read = 0;
            let ready = ready[at].take().expect("each field is read once");
            let (said, read) = source.field(field, ready, limits, sending).await.map_err(|stopped| stopped.short(number))?;
            number += 1;
            rows += said.rows;
            heed(&mut warnings, said.warnings);
            values[at] = Some(mem::take(&mut sending.text));
            let read = pending(&caller, begun, 200, Some(read));
            reads[at] = Some(read.duration);
            owed.push((field.recorder.as_deref(), read));
        }
        source.holds = holds;
        sending.text.extend_from_slice(b"{\"data\":{");
        for (at, field) in fields.iter().enumerate() {
            if at > 0 {
                sending.text.push(b',');
            }
            sending.text.extend_from_slice(&field.open);
            if let Some(value) = values[at].take() {
                sending.text.extend_from_slice(&value);
                continue;
            }
            let begun = Instant::now();
            let from = sending.document();
            source.read = 0;
            let ready = ready[at].take().expect("each field is read once");
            let answered = source.field(field, ready, limits, sending).await;
            let (status, read) = match answered {
                Ok((said, read)) => {
                    rows += said.rows;
                    heed(&mut warnings, said.warnings);
                    (200, Some(read))
                }
                // Python's own path fails the request at a failure before the field's first
                // batch of rows is read whole (`Unanswered`), and answers one after it in the
                // answer's errors, sent or not.
                Err(stopped) if !(sending.begun || source.past_first(&stopped)) => return Err(stopped.short(number)),
                Err(stopped) => {
                    match stopped.said() {
                        Some(said) => {
                            // As Python ends a root whose rows fail part way (cache/parts.py).
                            sending.text.extend_from_slice(field.run.cut_short(sending.document() > from));
                            let name = &field.open[..field.open.len() - 1];
                            let quoted = json::quoted(&said);
                            errors.push([br#"{"message":"#, quoted.as_bytes(), br#","path":["#, name, b"]}"].concat());
                            self.cut_short(String::from_utf8_lossy(name).into(), said);
                        }
                        None => whole = false,
                    }
                    (500, None)
                }
            };
            number += 1;
            let read = pending(&caller, begun, status, read);
            reads[at] = Some(read.duration);
            owed.push((field.recorder.as_deref(), read));
            if !whole {
                break;
            }
        }
        // Each read's time, in the document's order, as Python's statements are named: up to the
        // first field not read, so each stays beside its own statement.
        let reads: Vec<Duration> = reads.into_iter().map_while(|read| read).collect();
        source.done();
        owed.push((plan.served.recorder.as_deref(), pending(&caller, started, 200, Some(rows))));
        for (recorder, pending) in owed {
            if let Some(recorder) = recorder {
                match record(recorder, pending, limits.until).await {
                    Ok(()) => {}
                    Err(Short::Python) if sending.begun => whole = false,
                    Err(short) => return Err(short),
                }
            }
        }
        sending.text.push(b'}');
        if !errors.is_empty() {
            sending.text.extend_from_slice(&[b",\"errors\":[", &*errors.join(&b","[..]), b"]"].concat());
        }
        if !warnings.is_empty() {
            let warnings = warnings.join(",");
            sending.text.extend_from_slice(&[b",\"extensions\":{\"warnings\":[", warnings.as_bytes(), b"]}"].concat());
        }
        sending.text.push(b'}');
        let tracer = plan.served.tracer.clone();
        Ok(Read { org: caller.org.id.clone(), whole, reads, rows, cached: None, tracer })
    }

    fn caller(&self, front: &Front, ask: &Ask<'_>) -> Option<Caller> {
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
        // None when the watcher has not read them in time: Python reads them, for this request and the next.
        let reading = secured.watch.current(found.planes(), Moment::now())?;
        let now = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs().try_into().ok()?;
        let serving = Serving { rules: secured.rules, model: *model };
        let principal: Arc<Principal> = secured.principals.settle(found, reading, serving, now)?;
        Some(Caller { org: org.clone(), user_id: principal.user_id.clone(), role: principal.role_id.clone() })
    }
}

pub(crate) struct Read {
    pub org: Arc<str>,
    pub whole: bool,
    pub reads: Vec<Duration>,
    pub rows: u64,
    pub cached: Option<CachedTimes>,
    pub tracer: Option<Arc<dyn Tracer>>,
}

pub(crate) struct Caller {
    pub org: Arc<Org>,
    pub user_id: Arc<str>,
    role: Arc<str>,
}

/// A connection in its turn; None when the request ended first, or Python is to open one.
async fn lent<C: Client>(connections: &Arc<dyn Connections>, limits: &mut Limits<'_, C>) -> Option<Connection> {
    let (until, over) = (limits.until, limits.over);
    tokio::select! {
        biased;
        lent = timeout_at(until.into(), connections.clone().lend()) => lent.ok().flatten(),
        _ = limits.ended(), if !over => None,
    }
}

/// A root field's statement, bound.
enum Ready {
    /// Written for PostgreSQL, with its values as they are sent.
    Pg(Statement, Values),
    /// Its values, `$1` first, for Python's driver to write the statement with.
    Python(Vec<Value>),
}

/// `field`'s statement with the request's values; None when the binder leaves one to Python.
fn statement(field: &Field, ask: &Ask<'_>) -> Option<Ready> {
    let bound = Binder.bind(&field.template, &Variables(&ask.body)).ok()?;
    if let Run::Python { .. } = field.run {
        return Some(Ready::Python(bound.values));
    }
    let (values, types) = postgres::wire(&bound.values).ok()?;
    let text = std::ffi::CString::new(&*bound.text).ok()?;
    Some(Ready::Pg(Statement { text: text.into(), types, zone: None }, values))
}

/// What a request's root fields are read through, one after another.
struct Source {
    /// Kept from one field to the next, which are all of one source (provisa/api/http_graphql.py):
    /// an answer already begun does not wait for another.
    connection: Option<Connection>,
    batch_rows: u64,
    /// The rows of the field being read that were given and written.
    read: u64,
    /// Nothing is sent before the last row is read.
    holds: bool,
}

impl Source {
    /// One root field, read by what runs it.
    async fn field<C: Client>(
        &mut self,
        field: &Field,
        ready: Ready,
        limits: &mut Limits<'_, C>,
        sending: &mut Sending<'_>,
    ) -> Result<(Said, u64), Stopped> {
        match (ready, &field.run) {
            (Ready::Pg(statement, values), Run::Pg { connections, encoder }) => {
                self.answered(field, connections, encoder, statement, values, limits, sending).await
            }
            (Ready::Python(values), Run::Python { statements, .. }) => {
                self.by_python(field, statements, values, limits, sending).await
            }
            _ => unreachable!("a field is bound for what runs it"),
        }
    }

    /// One root field: its statement run and its rows written, with how many the source gave.
    #[allow(clippy::too_many_arguments)]
    async fn answered<C: Client>(
        &mut self,
        field: &Field,
        connections: &Arc<dyn Connections>,
        encoder: &Arc<dyn crate::front::Encoder>,
        statement: Statement,
        values: Values,
        limits: &mut Limits<'_, C>,
        sending: &mut Sending<'_>,
    ) -> Result<(Said, u64), Stopped> {
        let connection = match self.connection.take() {
            Some(connection) => connection,
            None => match lent(connections, limits).await {
                Some(connection) => connection,
                // Its time went waiting its turn: Python's would go again.
                None if Instant::now() >= limits.until => return Err(Stopped::Source(Failure::Deadline)),
                None => return Err(Stopped::Python),
            },
        };
        // The encoder reads no other session's text, and the values were written for UTF-8.
        if !connection.session.facts.raw_readable {
            connection.give_back(After::Keep);
            return Err(Stopped::Python);
        }
        if !connection.session.begin() {
            return Err(Stopped::Python);
        }
        let writer = encoder.open(connection.session.facts.zone.as_deref());
        let stop = Stop::new();
        let exchange = Exchange::new(connection.session.clone(), stop.clone(), &statement, values);
        let mut running = Running::new(exchange.in_chunks(encoder.rows_at_a_time()), stop);
        let read = self.rows(&mut running, writer, limits, sending).await;
        if read.is_err() {
            running.abandon(limits).await;
        }
        match running.over().await {
            After::Keep => self.connection = Some(connection),
            After::Discard => connection.give_back(After::Discard),
        }
        let (writer, read) = read?;
        // Python looks for the row after the last one, and says so when there is one (REQ-1949).
        if field.cut_at.is_some_and(|limit| read >= limit) {
            return Err(Stopped::Python);
        }
        let said = finish(writer, read, sending).await?;
        // What it warns of is said in the answer's head too.
        if !said.warnings.is_empty() && !sending.begun {
            return Err(Stopped::Python);
        }
        Ok((said, read))
    }

    /// Writes the statement's rows as they arrive, sending what is written once the answer can no
    /// longer be taken back. How many there were.
    async fn rows<C: Client>(
        &mut self,
        running: &mut Running,
        mut writer: Box<dyn Writing>,
        limits: &mut Limits<'_, C>,
        sending: &mut Sending<'_>,
    ) -> Result<(Box<dyn Writing>, u64), Stopped> {
        let mut read = 0;
        loop {
            let (rows, last) = match running.next(limits).await.map_err(Stopped::Source)? {
                Given::Rows(rows) => (rows, false),
                Given::Last(rows) => (rows, true),
            };
            read += writer.count(&rows);
            writer = push(writer, Arc::new(rows), sending).await?;
            self.read = read;
            if last {
                return Ok((writer, read));
            }
            if !self.holds && sending.is_due(read > self.batch_rows) {
                sending.send(limits).await.map_err(|why| {
                    Stopped::Source(match why {
                        Cancelled::ClientGone => Failure::ClientGone,
                        Cancelled::Deadline => Failure::Deadline,
                    })
                })?;
            }
            // Rows that keep arriving leave nothing to wait for: the thread's other requests have
            // their turn here.
            tokio::task::yield_now().await;
        }
    }

    /// One root field whose statement Python's driver runs (REQ-2404): its text as Python writes
    /// it, sent as the source's own rows would be, with how many the source gave.
    async fn by_python<C: Client>(
        &mut self,
        field: &Field,
        statements: &Arc<dyn Statements>,
        values: Vec<Value>,
        limits: &mut Limits<'_, C>,
        sending: &mut Sending<'_>,
    ) -> Result<(Said, u64), Stopped> {
        let Some(Started { mut parts, run, taken_by }) = statements.start(values, limits.until) else {
            return Err(Stopped::Python);
        };
        let mut waiting = true;
        loop {
            let over = limits.over;
            let part = tokio::select! {
                biased;
                part = parts.recv() => part,
                why = limits.ended(), if !over => {
                    // Python's statement is cancelled through its driver; nothing more is read.
                    run.cancel(why);
                    return Err(Stopped::Source(match why {
                        Cancelled::ClientGone => Failure::ClientGone,
                        Cancelled::Deadline => Failure::Deadline,
                    }));
                }
                // It waited for a connection as long as Python's pool has a borrower wait: it is
                // answered as Python's own path answers that borrower.
                // Untaken, it is told so as its last part.
                () = sleep_until(taken_by.into()), if waiting => {
                    waiting = false;
                    run.untaken();
                    continue;
                }
                // Taken, it is not ended here at its deadline: Python runs it under that deadline
                // (its statement cancelled, its thread raised in) and says how it ended, as its own
                // path does. A pool wait the deadline bounds then says no connection was returned,
                // which is the read's failure, not the timeout (`_timed_out`).
            };
            match part {
                Some(Part::Text(text, read)) => {
                    self.read = read;
                    sending.text.extend_from_slice(&text);
                    if !self.holds && sending.is_due(read > self.batch_rows) {
                        sending.send(limits).await.map_err(|why| {
                            Stopped::Source(match why {
                                Cancelled::ClientGone => Failure::ClientGone,
                                Cancelled::Deadline => Failure::Deadline,
                            })
                        })?;
                    }
                }
                Some(Part::Done { text, read, rows, warnings }) => {
                    // Python looks for the row after the last one, and says so when there is one
                    // (REQ-1949).
                    if field.cut_at.is_some_and(|limit| read >= limit) {
                        return Err(Stopped::Python);
                    }
                    // What it warns of is said in the answer's head too.
                    if !warnings.is_empty() && !sending.begun {
                        return Err(Stopped::Python);
                    }
                    sending.text.extend_from_slice(&text);
                    return Ok((Said { rows, warnings }, read));
                }
                Some(Part::Deadline) => return Err(Stopped::Source(Failure::Deadline)),
                Some(Part::Refused(said)) => return Err(Stopped::Refused(said)),
                Some(Part::Raised { said, error }) => return Err(Stopped::Raised(said, error)),
                // No thread of Python's took it: the source was opened again, or closed.
                None => return Err(Stopped::Python),
            }
        }
    }

    /// Whether `stopped` is the field's own failure after its first batch of rows was read whole.
    fn past_first(&self, stopped: &Stopped) -> bool {
        self.read >= self.batch_rows && stopped.is_fields()
    }

    /// The request reads nothing more.
    fn done(&mut self) {
        if let Some(connection) = self.connection.take() {
            connection.give_back(After::Keep);
        }
    }
}

impl Drop for Source {
    fn drop(&mut self) {
        self.done();
    }
}

async fn push(
    mut writer: Box<dyn Writing>,
    rows: Arc<RawResult>,
    sending: &mut Sending<'_>,
) -> Result<Box<dyn Writing>, Stopped> {
    if !writer.is_long(&rows) {
        match writer.push(&rows, false, &mut sending.text) {
            Err(Unwritten::Python) if sending.begun => {}
            pushed => return Ok(pushed.map(|()| writer)?),
        }
    }
    let (writer, ()) = off_the_loop(writer, sending, move |writer, python, text| writer.push(&rows, python, text)).await?;
    Ok(writer)
}

/// The end of the answer, whose rows the source gave `read` of.
async fn finish(mut writer: Box<dyn Writing>, read: u64, sending: &mut Sending<'_>) -> Result<Said, Stopped> {
    if read <= MANY {
        match writer.finish(false, &mut sending.text) {
            Err(Unwritten::Python) if sending.begun => {}
            said => return Ok(said?),
        }
    }
    let (_, said) = off_the_loop(writer, sending, |writer, python, text| writer.finish(python, text)).await?;
    Ok(said)
}

/// `write` on a thread that may take as long as it needs. An answer already begun cannot be handed
/// to Python, so a value only it reads is read there.
async fn off_the_loop<T: Send + 'static>(
    mut writer: Box<dyn Writing>,
    sending: &mut Sending<'_>,
    write: impl FnOnce(&mut dyn Writing, bool, &mut Vec<u8>) -> Result<T, Unwritten> + Send + 'static,
) -> Result<(Box<dyn Writing>, T), Unwritten> {
    let python = sending.begun;
    let written = tokio::task::spawn_blocking(move || {
        let mut text = Vec::new();
        write(&mut *writer, python, &mut text).map(|said| (writer, said, text))
    });
    let (writer, said, mut text) = written.await.map_err(|_| Unwritten::Python)??;
    sending.text.append(&mut text);
    Ok((writer, said))
}

/// What a read begun at `begun` and finished now is recorded with.
pub(crate) fn pending(caller: &Caller, begun: Instant, status: u16, rows: Option<u64>) -> Pending {
    Pending {
        user_id: caller.user_id.clone(),
        duration: begun.elapsed(),
        at: SystemTime::now(),
        status,
        rows,
        cache_age: None,
        cache_reads: None,
    }
}

/// Hands a finished read's record to the audit queue, waiting for room until the request's time
/// is up. Python then reads again, and raises what it raises for a queue it cannot use.
pub(crate) async fn record(recorder: &dyn Recorder, mut pending: Pending, until: Instant) -> Result<(), Short> {
    loop {
        match recorder.record(pending) {
            Ok(()) => return Ok(()),
            Err(Some(back)) if Instant::now() < until => pending = back,
            Err(_) => return Err(Short::Python),
        }
        sleep(RECORD_AGAIN).await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ops_bind::{Coerce, Slot, Style, Template, Written};

    #[test]
    fn a_value_written_in_the_text_is_bound_as_its_own() {
        let written = Arc::new(Written::new(&["SELECT 1 WHERE id = $1"], &[], Style::Dollar, 1, None, None).unwrap());
        let slots: Arc<[Slot]> = [Slot::Variable { name: "0".into(), path: [].into(), coerce: Coerce::Int }].into();
        let template = Template::new(written, slots).unwrap();
        for value in [5, 7] {
            let sent = format!(r#"{{"query":"{{ a(where: {{id: {{_eq: {value}}}}}) {{ id }} }}"}}"#);
            let body = json::body(sent.as_bytes()).unwrap();
            let bound = Binder.bind(&template, &Variables(&body)).unwrap();
            assert_eq!(bound.values, [Value::Int(value.into())]);
        }
    }

    #[test]
    fn a_failure_is_worded_as_psycopg_words_it() {
        for (said, worded) in [
            ("ERROR:  division by zero\n", "division by zero"),
            ("FATAL:  the server is going down\nHINT: wait\n", "the server is going down\nHINT: wait"),
            ("no severity: here", "no severity: here"),
            ("a word: one space", "a word: one space"),
        ] {
            assert_eq!(without_severity(said), worded);
        }
        let lost = Stopped::Source(Failure::Lost("consuming input failed: FATAL:  gone\n".into()));
        assert_eq!(lost.said().as_deref(), Some("consuming input failed: gone"));
        assert_eq!(Stopped::Source(Failure::Deadline).said(), None);
    }
}
