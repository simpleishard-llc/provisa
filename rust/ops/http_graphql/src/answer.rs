// A kept read answered: the order of docs/arch/compiled-operations.md, section 7.

use std::mem;
use std::net::SocketAddr;
use std::pin::pin;
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use ops_bind::{Inputs, Value};
use ops_pgexec::Failure;
use ops_plans::Kept;
use ops_token::{Moment, Principal, PrincipalKey, Serving};

use crate::core::{bind, judged, pending, record, Client, Fault, Hold, Judged, Limits, Owing, Pending, Ready, Short, Source, Why};
use crate::front::{Adapter, CachedTimes, Front, LogLine, Reads, Seen, Served, Tracer, RATE_WINDOW_S};
use crate::http::{Ask, Headers};
use crate::json;
use crate::rate;
use crate::sending::{warned, Http, Sending};
use crate::sql::Values;
use crate::stats::{provisa_stats, Ran};

const BEARER: &str = "bearer ";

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
    /// Its request's own record, with the document's bytes sent so far.
    owing: Owing,
    /// The document's bytes in `bytes`, the rest of which is its frames.
    rest: u64,
    line: Option<LogLine>,
    /// Who is told of the request once it is answered, and what.
    trace: Option<(Arc<dyn Tracer>, Seen)>,
    started: Instant,
}

impl Answer {
    /// Its client left with the first `written` of `bytes`: how many of them are the document's is
    /// known to within its frames, and no more are counted than are sure to be.
    pub fn cut(mut self, written: usize) {
        let frames = self.bytes.len() as u64 - self.rest;
        self.owing.bytes += (written as u64).saturating_sub(frames);
    }
}

#[allow(clippy::large_enum_variant)] // moved once, to the connection that sends it
pub enum Outcome {
    Answer(Answer),
    /// Python answers the request, as it was sent.
    Python,
    /// Python raises the failure named by this header line, which the request is given first.
    /// `left`: the failure is that its client left.
    Failed { header: String, left: bool },
}

/// Adds to `held` each of `said` it does not hold yet.
fn heed<T: PartialEq>(held: &mut Vec<T>, said: impl IntoIterator<Item = T>) {
    for one in said {
        if !held.contains(&one) {
            held.push(one);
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
        // No GraphQL read that reads one is kept (provisa/api/http_graphql.py).
        None
    }
}

impl Adapter {
    /// Answers `request`, head and body, when its plan is kept: an answer of few rows whole, to be
    /// sent, and one of many as they are read, all but its end sent to `client` here. `dialled` is
    /// the address the client at `from` reached, over `scheme`.
    pub async fn answer<C: Client>(
        &self,
        request: &[u8],
        (from, dialled, scheme): (SocketAddr, SocketAddr, &str),
        close: bool,
        client: &mut C,
    ) -> Outcome {
        let (started, at) = (Instant::now(), SystemTime::now());
        let Some(front) = self.front() else { return self.pass(Why::Unpublished) };
        let Some(ask) = Ask::read(request).map(|ask| ask.over(scheme)) else { return self.pass(Why::Unread) };
        let answers = front.answers(&ask);
        let stopping = pin!(self.stopping.notified());
        let mut limits = Limits { until: started + answers.timeout, client, stopping, over: false };
        let mut sending = Sending::new(Http::new(&front, answers, ask.headers.origin, close));
        match self.read(&front, &ask, started, &mut limits, &mut sending).await {
            Ok(Read { org, whole, reads, rows, cached, tracer, owed }) => Outcome::Answer(Answer {
                document: if whole { sending.document() } else { sending.sent() },
                owing: Owing::new(owed, sending.sent()),
                rest: if whole { sending.text.len() as u64 } else { 0 },
                bytes: if whole { sending.rest() } else { Vec::new() },
                whole,
                org,
                line: front.access_log.then(|| LogLine {
                    client: from,
                    method: if ask.got { "GET" } else { "POST" },
                    target: ask.target.into(),
                    status: 200,
                }),
                trace: tracer.map(|tracer| {
                    let (host, agent) = (ask.headers.host.map(Into::into), ask.headers.agent.map(Into::into));
                    let string = ask.target.split_once('?').map(|(_, string)| string.into());
                    (tracer, Seen { client: from, dialled, host, agent, string, at, took: Duration::ZERO, reads, rows, cached })
                }),
                started,
            }),
            Err(Short::Python(why)) => self.pass(why),
            Err(Short::Failed(field, failure)) => {
                let left = matches!(failure, Fault::Statement(Failure::ClientGone));
                if left {
                    self.passes.count(Why::Left);
                }
                Outcome::Failed { header: self.fail(field, failure), left }
            }
        }
    }

    /// Python answers the request, for the reason counted.
    fn pass(&self, why: Why) -> Outcome {
        self.passes.count(why);
        Outcome::Python
    }

    /// The client has been sent `answer`.
    pub fn sent(&self, mut answer: Answer) {
        answer.owing.bytes = answer.document;
        drop(answer.owing);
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
        let caller = self.caller(front, &ask.headers).map_err(Short::Python)?;
        let plan: Arc<Kept<Served>> = caller.org.look(ask, &caller.role).map_err(Short::Python)?;
        if plan.served.tracer.as_ref().is_some_and(|t| !t.ready()) {
            return Err(Short::Python(Why::Traces));
        }
        if let Some((sessions, schema)) = &plan.served.sessions {
            // What its session holds is read with the model's: only Python reads it.
            if !sessions.is_empty(schema, &caller.user_id, SystemTime::now()) {
                return Err(Short::Python(Why::GraphSession));
            }
        }
        if ask.headers.stats() && !plan.served.shows_stats() {
            return Err(Short::Python(Why::Stats));
        }
        // Every root field's replicas, before anything of the request is counted, run or sent.
        let judged = match &plan.served.reads {
            Reads::Fields(fields) => {
                let at = SystemTime::now();
                let fields = fields.iter().map(|field| judged(&field.replicas, at));
                fields.collect::<Option<Vec<_>>>().ok_or(Short::Python(Why::Copy))?
            }
            Reads::Statement(statement) => {
                vec![judged(&statement.read.replicas, SystemTime::now()).ok_or(Short::Python(Why::Copy))?]
            }
            Reads::Cached(_) | Reads::Encoded(_) => Vec::new(),
            // No request the listener reads names one.
            Reads::Bolt(_) => return Err(Short::Python(Why::Unread)),
        };
        // REQ-369, REQ-2404: counted where Python's middleware counts its own requests. One over the
        // limit is Python's, which refuses it as it refuses its own; one not served here after all
        // is given back, for the path that serves it counts it. With the clock before 1970 nothing
        // can be counted: the request is Python's, whose count raises that by name.
        let admitted = match &plan.served.rate {
            Some(rate) => {
                let at = rate::now().map_err(|_| Short::Python(Why::Clock))?;
                let stamp = front.rates.allow(&rate.bucket, rate.limit, RATE_WINDOW_S, at);
                Some((rate, stamp.map_err(|_| Short::Python(Why::Rate))?))
            }
            None => None,
        };
        let read = self.serve(front, ask, started, limits, sending, caller, &plan, judged).await;
        if let (Err(_), Some((rate, at))) = (&read, admitted) {
            front.rates.refund(&rate.bucket, at);
        }
        read
    }

    #[allow(clippy::too_many_arguments)]
    async fn serve<C: Client>(
        &self,
        front: &Front,
        ask: &Ask<'_>,
        started: Instant,
        limits: &mut Limits<'_, C>,
        sending: &mut Sending<'_>,
        caller: Caller,
        plan: &Kept<Served>,
        mut judged: Vec<Judged>,
    ) -> Result<Read, Short> {
        // The role's own, in place of the transport's (REQ-1980).
        if let Some(ms) = plan.role_limit_ms {
            limits.until = started + Duration::from_millis(ms);
        }
        let fields = match &plan.served.reads {
            Reads::Fields(fields) => fields,
            Reads::Statement(statement) => {
                self.asked(&caller.org.id, &plan.destination.source_id);
                let values = Values { body: &ask.body, caller: &caller, constants: &statement.constants };
                let judged = judged.pop().expect("a statement's replicas are judged once");
                let (rows, took, owed) = self
                    .statement(statement, &values, judged, front.batch_rows, started, limits, sending)
                    .await?;
                let tracer = plan.served.tracer.clone();
                let org = caller.org.id.clone();
                return Ok(Read { org, whole: true, reads: vec![took], rows, cached: None, tracer, owed });
            }
            Reads::Cached(cached) => {
                let shown = ask.headers.stats();
                return self.hit(cached, &plan.served, caller, started, shown, limits, sending).await;
            }
            Reads::Encoded(kept) => return self.encoded(kept, &plan.served, caller, started, limits, sending).await,
            Reads::Bolt(_) => return Err(Short::Python(Why::Unread)),
        };
        // Its source is in use, and keeps what is known of its indexes (REQ-2404).
        self.asked(&caller.org.id, &plan.destination.source_id);
        // Every field's, before any of the answer may be sent.
        let variables = Variables(&ask.body);
        let statements = fields
            .iter()
            .map(|field| bind(&field.template, &field.run.statements, &variables))
            .collect::<Option<Vec<_>>>()
            .ok_or(Short::Python(Why::Value))?;
        // Whether a row limit cut the answer is said in its head, once every row is read: one that
        // may be cut is held whole. Python keeps none whose rows may pass a batch.
        let may_cut = fields.iter().any(|field| field.cut_at.is_some());
        let mut source = Source::new(front.batch_rows, may_cut);
        // Rows sent before the records are handed over are recorded whatever becomes of the audit
        // queue meanwhile: an answer a list may begin before its last row is read keeps room for
        // each of its records first, and is Python's when the queue keeps none (nothing is sent).
        // By field, then the request's.
        let mut rooms: Vec<Option<Box<dyn Hold>>> = Vec::new();
        if !may_cut && fields.iter().any(|field| field.run.is_list()) {
            let recorders = fields.iter().map(|field| field.recorder.as_deref()).chain([plan.served.recorder.as_deref()]);
            for recorder in recorders {
                rooms.push(match recorder {
                    Some(recorder) => Some(recorder.hold().ok_or(Short::Python(Why::Unrecorded))?),
                    None => None,
                });
            }
        }
        // Python's own path reads every value root (an aggregate's map, a `_by_pk` row) before it
        // writes anything of the answer, in the document's order, and only then each list
        // (endpoint._answer_of_parts): a value root's failure is the request's, however many rows
        // of a list come before it in the document. Its reads are numbered in that order.
        let mut ready: Vec<Option<Ready>> = statements.into_iter().map(Some).collect();
        let mut values: Vec<Option<Vec<u8>>> = fields.iter().map(|_| None).collect();
        let mut reads: Vec<Option<Duration>> = fields.iter().map(|_| None).collect();
        // Handed over once every field has its answer: Python records a request it answers itself.
        let mut owed = Vec::with_capacity(fields.len());
        let (mut rows, mut errors, mut whole) = (0, Vec::new(), true);
        let mut warnings: Vec<Arc<str>> = Vec::new();
        // What the replicas say is known before the first row: a head sent before the last says it.
        let mut said_first = Vec::new();
        heed(&mut said_first, judged.iter().flat_map(|field| field.warnings.iter().cloned()));
        sending.frame.warned = warned(&said_first);
        let mut replicas = Vec::new();
        // REQ-2441: what the query stats say of each field read, when the request asks for them.
        let mut ran: Vec<Ran> = Vec::new();
        let shown = ask.headers.stats();
        let mut number = 0;
        let holds = source.hold(true);
        for (at, field) in fields.iter().enumerate().filter(|(_, field)| !field.run.is_list()) {
            let (begun, sent) = (Instant::now(), sending.took);
            let Judged { read: from, warnings: old } = mem::take(&mut judged[at]);
            heed(&mut warnings, old);
            heed(&mut replicas, from.iter().cloned());
            let ready = ready[at].take().expect("each field is read once");
            let (said, read) = source
                .statement(&field.run, ready, field.cut_at, limits, sending)
                .await
                .map_err(|stopped| stopped.short(number))?;
            number += 1;
            rows += said.rows;
            heed(&mut warnings, said.warnings);
            values[at] = Some(mem::take(&mut sending.text));
            let read = Pending { replicas: from, ..pending(&caller, begun, 200, Some(read)) };
            if let (true, Some(stats)) = (shown, &field.stats) {
                let elapsed = read.duration.saturating_sub(sending.took.saturating_sub(sent));
                ran.push(Ran { stats, elapsed, rows: said.rows, joined: said.joined });
            }
            reads[at] = Some(read.duration);
            owed.push((at, field.recorder.as_deref(), read));
        }
        source.hold(holds);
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
            let (begun, sent) = (Instant::now(), sending.took);
            let Judged { read: from, warnings: old } = mem::take(&mut judged[at]);
            heed(&mut warnings, old);
            heed(&mut replicas, from.iter().cloned());
            let start = sending.document();
            let ready = ready[at].take().expect("each field is read once");
            let answered = source.statement(&field.run, ready, field.cut_at, limits, sending).await;
            // The rows it answered, its relationships' too, when it was read whole.
            let mut counted = None;
            let (status, read) = match answered {
                Ok((said, read)) => {
                    rows += said.rows;
                    heed(&mut warnings, said.warnings);
                    counted = Some((said.rows, said.joined));
                    (200, Some(read))
                }
                // Python's own path fails the request at a failure before the field's first
                // batch of rows is read whole (`Unanswered`), and answers one after it in the
                // answer's errors, sent or not.
                Err(stopped) if !(sending.begun || source.past_first(&stopped)) => return Err(stopped.short(number)),
                Err(stopped) => {
                    let said = match stopped.said() {
                        Some(said) => said.words(&self.teller).await,
                        None => None,
                    };
                    match said {
                        Some(said) => {
                            // As Python ends a root whose rows fail part way (cache/parts.py).
                            sending.text.extend_from_slice(field.run.cut_short(sending.document() > start));
                            let name = &field.open[..field.open.len() - 1];
                            let quoted = json::quoted(&said);
                            errors.push([br#"{"message":"#, quoted.as_bytes(), br#","path":["#, name, b"]}"].concat());
                            self.cut_short(String::from_utf8_lossy(name).into(), said);
                        }
                        // The request itself is over, or Python could not say what failed: the
                        // connection ends before the answer does.
                        None => whole = false,
                    }
                    (500, None)
                }
            };
            number += 1;
            let read = Pending { replicas: from, ..pending(&caller, begun, status, read) };
            if let (true, Some(stats), Some((rows, joined))) = (shown, &field.stats, counted) {
                let elapsed = read.duration.saturating_sub(sending.took.saturating_sub(sent));
                ran.push(Ran { stats, elapsed, rows, joined });
            }
            reads[at] = Some(read.duration);
            owed.push((at, field.recorder.as_deref(), read));
            if !whole {
                break;
            }
        }
        // Each read's time, in the document's order, as Python's statements are named: up to the
        // first field not read, so each stays beside its own statement.
        let reads: Vec<Duration> = reads.into_iter().map_while(|read| read).collect();
        source.done();
        let recorder = plan.served.recorder.as_deref();
        // A value written in the text is bound in the read kept for another text: the request's
        // record holds the text it was sent.
        let query_text = recorder.map(|_| ask.body.query.as_ref().into());
        let request = Pending { replicas, query_text, ..pending(&caller, started, 200, Some(rows)) };
        let recording = Instant::now();
        // The request's own record says how much of the document was sent, so it is handed over
        // after that; whether the queue takes it is known here, while Python can still answer.
        let room = match (rooms.pop().flatten(), recorder) {
            (Some(room), _) => Some(room),
            (None, Some(recorder)) => match recorder.hold() {
                Some(room) => Some(room),
                None if sending.begun => {
                    whole = false;
                    None
                }
                None => return Err(Short::Python(Why::Unrecorded)),
            },
            (None, None) => None,
        };
        for (at, recorder, pending) in owed {
            if let Some(held) = rooms.get_mut(at).and_then(Option::take) {
                held.record(pending);
            } else if let Some(recorder) = recorder {
                match record(recorder, pending) {
                    Ok(()) => {}
                    Err(Short::Python(_)) if sending.begun => whole = false,
                    Err(short) => return Err(short),
                }
            }
        }
        let audit = recording.elapsed();
        sending.text.push(b'}');
        if !errors.is_empty() {
            sending.text.extend_from_slice(&[b",\"errors\":[", &*errors.join(&b","[..]), b"]"].concat());
        }
        if !sending.begun {
            sending.frame.warned = warned(&warnings);
        }
        sending.text.extend_from_slice(b",\"extensions\":{");
        if !warnings.is_empty() {
            let warnings = warnings.join(",");
            sending.text.extend_from_slice(&[b"\"warnings\":[", warnings.as_bytes(), b"],"].concat());
        }
        let collecting = Instant::now();
        if shown {
            let total = started.elapsed().saturating_sub(sending.took);
            sending.text.extend_from_slice(provisa_stats(total, &ran).as_bytes());
            sending.text.push(b',');
        }
        let stats = collecting.elapsed();
        let read = reads.iter().sum();
        sending.text.extend_from_slice(timings(started, read, audit, stats, sending.took).as_bytes());
        sending.text.extend_from_slice(b"}}");
        let tracer = plan.served.tracer.clone();
        let owed = room.map(|room| (room, request));
        Ok(Read { org: caller.org.id.clone(), whole, reads, rows, cached: None, tracer, owed })
    }

    /// The caller `headers` name, as the core takes them: the anonymous one of an unsecured
    /// deployment, or the principal kept for a bearer credential whose access stamps were read in
    /// time.
    fn caller(&self, front: &Front, headers: &Headers<'_>) -> Result<Caller, Why> {
        let Some(secured) = &front.secured else {
            let (org, _) = front.orgs.get(&front.home).ok_or(Why::NotKept)?;
            return Ok(Caller {
                org: org.clone(),
                user_id: front.anonymous.clone(),
                // As it was sent: what Python makes of it is the plan's.
                role: headers.roles.unwrap_or_default().into(),
                // Python keeps no read of a session variable this caller's request binds.
                session: Arc::new([]),
            });
        };
        let header = headers.authorization.ok_or(Why::Caller)?;
        let credential = header
            .get(..BEARER.len())
            .filter(|scheme| scheme.eq_ignore_ascii_case(BEARER))
            .map(|_| &header[BEARER.len()..])
            .ok_or(Why::Caller)?;
        let org = self.named_org(headers).ok_or(Why::Caller)?;
        let key = PrincipalKey::new(credential, org.as_deref(), headers.roles, None);
        let found = secured.principals.find(&key).ok_or(Why::Caller)?;
        let (org, model) = found.org_id().and_then(|org| front.orgs.get(org)).ok_or(Why::NotKept)?;
        // None when the watcher has not read them in time: Python reads them, for this request and the next.
        let reading = secured.watch.current(found.planes(), Moment::now()).ok_or(Why::Access)?;
        let now = SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_| Why::Clock)?;
        let now = now.as_secs().try_into().map_err(|_| Why::Clock)?;
        let serving = Serving { rules: secured.rules, model: *model };
        let principal: Arc<Principal> = secured.principals.settle(found, reading, serving, now).ok_or(Why::Caller)?;
        Ok(Caller {
            org: org.clone(),
            user_id: principal.user_id.clone(),
            role: principal.role_id.clone(),
            session: principal.session.clone(),
        })
    }
}

/// The request's time in its phases (REQ-2441), as its document's `extensions.timings` names them,
/// in Python's order: prep is the adapter's time outside its reads and its records (finding the
/// caller and the read, binding it, writing the document around the rows), query its reads with
/// their rows written (`read`), audit the handing over of its records, stats the writing of the
/// query stats of a request that asks for them (stats.rs). The time the client takes to be sent the
/// answer (`sent`, within the reads) is in none of them.
pub(crate) fn timings(started: Instant, read: Duration, audit: Duration, stats: Duration, sent: Duration) -> String {
    let ms = |d: Duration| d.as_secs_f64() * 1000.0;
    let prep = started.elapsed().saturating_sub(read).saturating_sub(audit).saturating_sub(stats);
    let query = read.saturating_sub(sent);
    format!(
        r#""timings":{{"prep_ms":{:.3},"query_ms":{:.3},"audit_ms":{:.3},"stats_ms":{:.3}}}"#,
        ms(prep),
        ms(query),
        ms(audit),
        ms(stats)
    )
}

pub(crate) struct Read {
    pub org: Arc<str>,
    pub whole: bool,
    pub reads: Vec<Duration>,
    pub rows: u64,
    pub cached: Option<CachedTimes>,
    pub tracer: Option<Arc<dyn Tracer>>,
    /// The request's own record, and its room in the audit queue.
    pub owed: Option<(Box<dyn Hold>, Pending)>,
}

/// A caller, as the core takes it.
pub(crate) type Caller = crate::core::Caller<Served>;

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::Mutex;

    use ops_bind::{Bind, Binder, Bound, Coerce, Slot, Style, Template, Written};
    use ops_pgexec::Cancelled;
    use ops_plans::{Destination, Epochs, ModelVersion, Room};
    use tokio::sync::mpsc;

    use crate::core::{Cancel, Hold, Part, Recorder, Run, Started, Statements, Teller, Texts, Untold};
    use crate::front::{Answers, Field, Org, Written as Pieces};
    use crate::rate::Rates;

    /// The audit queue as a request sees it: closed once the client has been sent part of the
    /// answer, as when the writer is let go or stops while rows are on their way.
    #[derive(Default)]
    struct Audit {
        closed: AtomicBool,
        records: Mutex<Vec<Pending>>,
    }

    struct Recording(Arc<Audit>);

    impl Recorder for Recording {
        fn record(&self, record: Pending) -> bool {
            if self.0.closed.load(Ordering::SeqCst) {
                return false;
            }
            self.0.records.lock().unwrap().push(record);
            true
        }

        fn hold(&self) -> Option<Box<dyn Hold>> {
            let open = !self.0.closed.load(Ordering::SeqCst);
            open.then(|| Box::new(Recording(self.0.clone())) as Box<dyn Hold>)
        }
    }

    impl Hold for Recording {
        fn record(self: Box<Self>, record: Pending) {
            self.0.records.lock().unwrap().push(record);
        }
    }

    /// Two rows Python's driver gives, the first of them past a part of an answer.
    struct Rows;

    struct Ended;

    impl Cancel for Ended {
        fn cancel(&self, _why: Cancelled) {}

        fn untaken(&self) -> bool {
            false
        }
    }

    impl Statements for Rows {
        fn ready(self: Arc<Self>, _bound: Bound) -> Option<Ready> {
            let (give, parts) = mpsc::channel(2);
            let mut first = b"[".to_vec();
            first.resize(70_000, b' ');
            give.try_send(Part::Text(first, 2)).unwrap();
            let (warnings, joined) = (Vec::new(), Vec::new());
            give.try_send(Part::Done { text: b"1,2]".to_vec(), read: 2, rows: 2, warnings, joined }).unwrap();
            Some(Box::new(move |asking| Some(Started { parts, run: Box::new(Ended), taken_by: asking.until }.reading())))
        }

        fn closed(&self) -> bool {
            false
        }
    }

    /// Takes everything, and closes the audit queue at the first part it is sent.
    struct Closing(Arc<Audit>, Vec<u8>);

    impl Client for Closing {
        async fn left(&mut self) {
            std::future::pending::<()>().await;
        }

        async fn send(&mut self, bytes: &[u8]) -> bool {
            self.1.extend_from_slice(bytes);
            self.0.closed.store(true, Ordering::SeqCst);
            true
        }
    }

    struct Silent;

    impl Teller for Silent {
        fn told(&self, _failure: Untold) -> Option<String> {
            None
        }
    }

    fn epochs() -> Epochs {
        let model = ModelVersion { boot: "b".into(), schema: 1 };
        Epochs { model, governance: 1, replicas: 1, hot: 1, views: 1, sources: 1, engine: 1 }
    }

    /// A list's answer, part of it sent before the audit queue closes, and the adapter it is of.
    async fn answered() -> (Arc<Audit>, Adapter, Answer) {
        let audit = Arc::new(Audit::default());
        let recorder = || Some(Arc::new(Recording(audit.clone())) as Arc<dyn Recorder>);
        let written = Written::new(&["SELECT 1"], &[], Style::Dollar, 0, None, None).unwrap();
        let field = Field {
            open: (*b"\"a\":").into(),
            template: Template::new(Arc::new(written), Arc::new([])).unwrap(),
            run: Run { statements: Arc::new(Rows), encoder: Arc::new(Texts { list: true }) },
            cut_at: None,
            replicas: Vec::new(),
            recorder: recorder(),
            stats: None,
        };
        let plan = Kept {
            epochs: Arc::new(epochs()),
            valid_until: None,
            destination: Destination { source_id: "s".into(), pool: "s".into() },
            tables: [].into(),
            role_limit_ms: None,
            served: Served { reads: Reads::Fields(vec![field]), rate: None, recorder: recorder(), tracer: None, sessions: None },
            bytes: 0,
        };
        let body = r#"{"query":"{ a { id } }"}"#;
        let request = format!(
            "POST /data/graphql HTTP/1.1\r\nHost: a.example\r\nX-Provisa-Role: r\r\ncontent-length: {}\r\n\r\n{body}",
            body.len()
        );
        let org = Arc::new(Org::new("o".into(), Room { entries: 16, bytes: 1 << 20 }));
        org.publish(&epochs());
        assert!(org.keep(&Ask::read(request.as_bytes()).unwrap(), "r", Vec::new(), plan));
        let pieces = || Pieces { own: Arc::new([]), to_origin: Arc::new([]) };
        let answers = Answers { timeout: Duration::from_secs(5), headers: pieces(), hit: pieces(), warned: pieces() };
        let adapter = Adapter::new("s", Arc::new(Silent));
        adapter.publish(Some(Front {
            secured: None,
            home: "o".into(),
            orgs: HashMap::from([("o".into(), (org, 0))]),
            anonymous: "nobody".into(),
            answers: std::array::from_fn(|_| answers.clone()),
            dated: false,
            batch_rows: 1,
            access_log: false,
            rates: Arc::new(Rates::default()),
        }));

        let mut client = Closing(audit.clone(), Vec::new());
        let at: SocketAddr = "127.0.0.1:1".parse().unwrap();
        let Outcome::Answer(answer) = adapter.answer(request.as_bytes(), (at, at, "http"), false, &mut client).await else {
            panic!("the adapter answered");
        };
        assert!(!client.1.is_empty(), "part of the answer was sent first");
        assert!(answer.whole);
        (audit, adapter, answer)
    }

    /// The bytes of each record, in the order they were handed over.
    fn bytes(audit: &Audit) -> Vec<Option<u64>> {
        audit.records.lock().unwrap().iter().map(|record| record.bytes).collect()
    }

    #[tokio::test]
    async fn rows_sent_before_the_audit_queue_closes_are_recorded() {
        let (audit, adapter, answer) = answered().await;
        let document = answer.document;
        assert!(document > 70_000);
        // REQ-1174: the request's record has the document's bytes, once they are sent, and its
        // field's none.
        assert_eq!(bytes(&audit), [None]);
        adapter.sent(answer);
        assert_eq!(bytes(&audit), [None, Some(document)]);
        let records = audit.records.lock().unwrap();
        assert_eq!(records.iter().map(|record| record.rows).collect::<Vec<_>>(), [Some(2), Some(2)]);
        assert_eq!(records[1].query_text.as_deref(), Some("{ a { id } }"));
    }

    #[tokio::test]
    async fn an_answer_cut_by_its_client_s_leaving_is_recorded_with_what_was_sent() {
        let (audit, _, answer) = answered().await;
        let (before, frames) = (answer.owing.bytes, answer.bytes.len() as u64 - answer.rest);
        assert_eq!(before + answer.rest, answer.document);
        // Dropped with nothing more sent, as when its connection's task is; then with one more byte
        // of the document than its frames can account for; then with its frames alone.
        drop(answer);
        let (again, _, answer) = answered().await;
        answer.cut(frames as usize + 1);
        let (none, _, answer) = answered().await;
        answer.cut(1);
        for (audit, sent) in [(audit, before), (again, before + 1), (none, before)] {
            assert_eq!(bytes(&audit), [None, Some(sent)]);
        }
    }

    #[tokio::test]
    async fn a_part_its_client_did_not_take_is_not_counted() {
        struct Leaves(usize);
        impl Client for Leaves {
            async fn left(&mut self) {
                std::future::pending::<()>().await;
            }
            async fn send(&mut self, _bytes: &[u8]) -> bool {
                self.0 += 1;
                self.0 == 1
            }
        }
        struct Bare;
        impl crate::core::Frame for Bare {
            fn head(&self, _out: &mut Vec<u8>) {}
            fn part(&self, text: &[u8], out: &mut Vec<u8>) {
                out.extend_from_slice(text);
            }
            fn end(&self, _out: &mut Vec<u8>) {}
        }
        let (mut client, until) = (Leaves(0), Instant::now() + Duration::from_secs(5));
        let mut limits = Limits { until, client: &mut client, stopping: pin!(std::future::pending()), over: false };
        let mut out = crate::core::Out::new(Bare);
        out.text.extend_from_slice(b"first");
        assert!(out.send(&mut limits).await.is_ok());
        out.text.extend_from_slice(b"second");
        assert!(out.send(&mut limits).await.is_err());
        assert_eq!(out.sent(), 5);
    }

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
}
