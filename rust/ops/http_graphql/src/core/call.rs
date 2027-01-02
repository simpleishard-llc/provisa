// A kept read asked for by a thread that waits for it: the call pgwire and Bolt make, whose
// connections each have a thread of Python's (docs/arch/bolt-adapter-design.md, sections 3 to 6).
//
// The statement runs on one event loop of the worker's own, which only moves its rows. The thread
// that asked encodes them, so one long answer holds up no other. Nothing here takes the GIL: its
// caller lets go of it first.
//
// `Call::answer` gives the answer once its first rows are encoded; `Answering::take` gives them a
// few at a time and says whether more are left. While rows are left the statement's connection
// stays lent, and what the thread does not take holds back the source. The connection is given back
// when the last row was read, the answer is dropped, it is told to stop, or its time is over,
// whether or not its thread asks for more.

use std::future::{ready, Future};
use std::mem;
use std::pin::Pin;
use std::sync::{Arc, Mutex};
use std::time::{Instant, SystemTime};

use ops_bind::{Inputs, Template};
use ops_pgexec::{After, Cancelled, Failure};
use tokio::runtime::Builder;
use tokio::sync::mpsc::{self, Receiver, Sender, UnboundedReceiver, UnboundedSender};
use tokio::sync::watch;
use tokio::task::{spawn_local, LocalSet};
use tokio::time::sleep_until;

use super::org::{locked, Caller};
use super::record::{pending, Hold, Pending, Recorder};
use super::replicas::{judged, Judged, Replica};
use super::run::cut_off;
use super::source::{bind, Asking, Part, Reading, Ready, Rows, Short, Statements, Stopped, Unwritten};
use super::why::Why;

/// Ends one call from another thread, whatever runs its statement: the request's deadline passed,
/// or its client left or asked for it. Told before the call, it ends that too.
#[derive(Clone)]
pub struct Stop(Arc<watch::Sender<Option<Cancelled>>>);

impl Default for Stop {
    fn default() -> Self {
        Self(Arc::new(watch::Sender::new(None)))
    }
}

impl Stop {
    /// Returns at once. The first reason given is the one that counts.
    pub fn cancel(&self, why: Cancelled) {
        self.0.send_if_modified(|asked| {
            let first = asked.is_none();
            if first {
                *asked = Some(why);
            }
            first
        });
    }

    pub fn asked(&self) -> Option<Cancelled> {
        *self.0.borrow()
    }

    async fn told(&self) -> Cancelled {
        let mut asked = self.0.subscribe();
        let why = *asked.wait_for(Option::is_some).await.expect("its sender is held here");
        why.expect("waited for")
    }
}

/// How a front that hands its client rows by number writes them.
pub trait RowEncoder: Send + Sync {
    /// The most rows taken from the source at a time.
    fn rows_at_a_time(&self) -> i32;
    /// An answer begun. `zone`: the results' session's (`Facts::zone`).
    fn open(&self, zone: Option<&str>) -> Box<dyn RowWriting>;
}

/// One answer, written as its rows arrive, by the thread that asked for it.
pub trait RowWriting: Send {
    /// Appends each of `rows` to `out`, and where it ends there to `ends`. On the thread that asked,
    /// which may take the GIL here for what only Python knows. `Unwritten::Python` hands the read to
    /// Python only while its client has no rows: after that it fails the answer.
    fn push(&mut self, rows: Rows, out: &mut Vec<u8>, ends: &mut Vec<usize>) -> Result<(), Unwritten>;
}

/// The row limit that bounds a read whose own LIMIT does not (REQ-1949).
pub struct RowLimit {
    /// The rows its client may have. **The statement asks for one more**, which is never given:
    /// that it came says the limit left rows out.
    pub rows: u64,
    /// Takes the record of an answer cut there, whose constant part says that it was. None when
    /// the read owes no record.
    pub recorder: Option<Arc<dyn Recorder>>,
}

/// A kept read, and all one request asks of it.
pub struct Call<'a, S> {
    pub template: &'a Template,
    pub statements: &'a Arc<dyn Statements>,
    pub encoder: Arc<dyn RowEncoder>,
    pub limit: Option<&'a RowLimit>,
    pub replicas: &'a [Replica],
    /// Takes the record of an answer that no limit cut; None when the read owes none.
    pub recorder: Option<&'a Arc<dyn Recorder>>,
    pub caller: &'a Caller<S>,
    /// The text the request was sent, when the read was kept for another (`Pending::query_text`).
    pub query_text: Option<Box<str>>,
    /// When the request began, and by when its last row must have been taken.
    pub begun: Instant,
    pub until: Instant,
    pub stop: Stop,
}

impl<S> Call<'_, S> {
    /// Runs the statement and waits for its first rows, encoded. Never called on an event loop.
    ///
    /// Its failure has given the client nothing, and leaves no record: Python answers the request,
    /// or words the failure and records it as its own.
    pub fn answer(self, inputs: &impl Inputs) -> Result<Answering, Short> {
        let Judged { read, warnings } =
            judged(self.replicas, SystemTime::now()).ok_or(Short::Python(Why::Copy))?;
        let ready = bind(self.template, self.statements, inputs).ok_or(Short::Python(Why::Value))?;
        // Rows are given before the record is: it is owed whatever becomes of the queue meanwhile.
        let hold = |recorder: &Arc<dyn Recorder>| recorder.hold().ok_or(Short::Python(Why::Unrecorded));
        let whole = self.recorder.map(hold).transpose()?;
        let cut = self.limit.and_then(|limit| limit.recorder.as_ref()).map(hold).transpose()?;
        let (give, batches) = mpsc::channel(1);
        let (most, until, stop) = (self.encoder.rows_at_a_time(), self.until, self.stop.clone());
        on_the_loop(Box::new(move || Box::pin(run(ready, most, until, stop, give)))).map_err(Short::Python)?;
        let mut answer = Answering {
            batches,
            encoder: self.encoder,
            writer: None,
            held: Held::default(),
            read: 0,
            given: 0,
            sent: 0,
            limit: self.limit.map(|limit| limit.rows),
            cut: false,
            ended: false,
            failed: None,
            until: self.until,
            stop: self.stop,
            warnings,
            begun: false,
            owed: None,
        };
        answer.advance().map_err(|stopped| stopped.short(0))?;
        let record = Pending { replicas: read, query_text: self.query_text, ..pending(self.caller, self.begun, 200, None) };
        answer.owed = Some(Owed { record, begun: self.begun, whole, cut });
        Ok(answer)
    }
}

/// The record an answer owes, by whether its limit cut it: one of the two is used.
struct Owed {
    record: Pending,
    begun: Instant,
    whole: Option<Box<dyn Hold>>,
    cut: Option<Box<dyn Hold>>,
}

/// Encoded rows not given yet.
#[derive(Default)]
struct Held {
    text: Vec<u8>,
    /// Where each row ends in `text`.
    ends: Vec<usize>,
    /// How many of them were given.
    given: usize,
}

impl Held {
    fn left(&self) -> usize {
        self.ends.len() - self.given
    }

    /// Where the first `rows` of them end.
    fn end(&self, rows: usize) -> usize {
        rows.checked_sub(1).map_or(0, |last| self.ends[last])
    }

    /// The next `rows` rows, which it holds.
    fn take(&mut self, rows: usize) -> Vec<u8> {
        let from = self.end(self.given);
        self.given += rows;
        if from == 0 && self.left() == 0 {
            return mem::take(&mut self.text);
        }
        self.text[from..self.end(self.given)].to_vec()
    }
}

/// A read's answer, its rows not all given. Dropped, no more of them is read, and what was given
/// is recorded.
pub struct Answering {
    batches: Receiver<Result<Batch, Stopped>>,
    encoder: Arc<dyn RowEncoder>,
    writer: Option<Box<dyn RowWriting>>,
    held: Held,
    /// The rows the source gave, and those the front was given.
    read: u64,
    given: u64,
    /// The bytes of those given.
    sent: u64,
    limit: Option<u64>,
    /// Whether `limit` left rows out.
    cut: bool,
    /// The source gives no more.
    ended: bool,
    /// Why no more rows come, once those before it were given.
    failed: Option<Stopped>,
    until: Instant,
    stop: Stop,
    warnings: Vec<Arc<str>>,
    /// Whether its client was told that it has begun (`Answering::begun`).
    begun: bool,
    /// None until its first rows are encoded, and once it is recorded.
    owed: Option<Owed>,
}

/// Some of an answer's rows.
pub struct Taken {
    /// Their messages, whole.
    pub bytes: Vec<u8>,
    pub rows: u64,
    /// What is left of the answer: at least one row, or why no more come. None when these were
    /// its last, and its record is with the queue.
    pub rest: Option<Answering>,
    /// Whether the row limit left rows out: known, and said, with the last rows.
    pub cut: bool,
}

impl Answering {
    /// What the answer warns of, known before its first row: each as `extensions.warnings` holds it.
    pub fn warnings(&self) -> &[Arc<str>] {
        &self.warnings
    }

    /// How many rows it has in all; None while more may come.
    pub fn rows(&self) -> Option<u64> {
        let given = self.limit.map_or(self.read, |limit| self.read.min(limit));
        (self.ended && self.failed.is_none()).then_some(given)
    }

    /// Its client was told that the answer has begun, before any of its rows: Python can answer the
    /// request no more, so every failure from now on is recorded here.
    pub fn begun(mut self) -> Self {
        self.begun = true;
        self
    }

    /// At most `most` of its rows: fewer when no more are encoded, so a front that owes its client
    /// more takes again. After the last rows encoded it waits for the next, to say whether there
    /// are any.
    ///
    /// Its failure ends the answer, and is recorded here with the rows given before it. One that
    /// is Python's (`Stopped::Python`) before any row was given leaves no record: Python may
    /// answer the request whole, unless its client was told that it has begun.
    pub fn take(self, most: u64) -> Result<Taken, Stopped> {
        self.next(most, true)
    }

    /// As `take`, of rows its client wants none of: they are read, and its record counts none.
    pub fn skip(self, most: u64) -> Result<Taken, Stopped> {
        self.next(most, false)
    }

    fn next(mut self, most: u64, given: bool) -> Result<Taken, Stopped> {
        let late = || (Instant::now() >= self.until).then_some(Cancelled::Deadline);
        if let Some(why) = self.stop.asked().or_else(late) {
            return Err(self.fail(Stopped::Source(cut_off(why))));
        }
        if self.held.left() == 0 {
            if let Some(why) = self.failed.take() {
                return Err(self.fail(why));
            }
        }
        let rows = usize::try_from(most).map_or(self.held.left(), |most| most.min(self.held.left()));
        let bytes = self.held.take(rows);
        if given {
            self.given += rows as u64;
            self.sent += bytes.len() as u64;
        }
        if self.held.left() == 0 && !self.ended && self.failed.is_none() {
            self.failed = self.advance().err();
        }
        let (rows, more) = (rows as u64, self.held.left() > 0 || self.failed.is_some());
        if more {
            return Ok(Taken { bytes, rows, rest: Some(self), cut: false });
        }
        self.record(200);
        Ok(Taken { bytes, rows, rest: None, cut: self.cut })
    }

    /// Reads what is left of it now, encoded and held here until it is taken: its connection is given
    /// back when this returns, for the thread that is about to ask for another. What ended it part
    /// way is said once the rows before it were given.
    pub fn read_whole(&mut self) {
        while !self.ended && self.failed.is_none() {
            self.failed = self.receive().err();
        }
    }

    /// Waits for the next rows and encodes them, all it held being given.
    fn advance(&mut self) -> Result<(), Stopped> {
        while self.held.left() == 0 && !self.ended {
            self.held = Held::default();
            self.receive()?;
        }
        Ok(())
    }

    /// Waits for the next batch and encodes it, after those it holds.
    fn receive(&mut self) -> Result<(), Stopped> {
        // Nothing is said only when the read itself broke.
        let lost = || Stopped::Source(Failure::Lost("the read ended without a word".into()));
        let Batch { rows, zone, last } = self.batches.blocking_recv().ok_or_else(lost)??;
        let writer = self.writer.get_or_insert_with(|| self.encoder.open(zone.as_deref()));
        let Held { text, ends, .. } = &mut self.held;
        let (rows_before, text_before) = (ends.len(), text.len());
        if let Err(why) = writer.push(rows, text, ends) {
            // Of a batch that fails part way, none is given.
            ends.truncate(rows_before);
            text.truncate(text_before);
            return Err(why.into());
        }
        self.read += (ends.len() - rows_before) as u64;
        self.ended = last;
        let past = self.limit.map_or(0, |limit| self.read.saturating_sub(limit));
        if past > 0 {
            let kept = ends.len().saturating_sub(past as usize);
            ends.truncate(kept);
            text.truncate(ends.last().copied().unwrap_or(0));
            // The statement has no row after that one: it is let end, so its connection is kept.
            while !last && matches!(self.batches.blocking_recv(), Some(Ok(Batch { last: false, .. }))) {}
            (self.cut, self.ended) = (true, true);
        }
        Ok(())
    }

    /// Its deadline passed while its client held it: it ends, and its record says so.
    pub fn expired(mut self) {
        self.fail(Stopped::Source(cut_off(Cancelled::Deadline)));
    }

    fn fail(&mut self, why: Stopped) -> Stopped {
        if self.given == 0 && !self.begun && matches!(why, Stopped::Python(_)) {
            self.owed = None;
        }
        self.record(500);
        why
    }

    /// Hands over the record it owes, once: the rows given, over the time they took.
    fn record(&mut self, status: u16) {
        let Some(Owed { record, begun, whole, cut }) = self.owed.take() else { return };
        // That the limit cut it is known to a client that was given its last row.
        if let Some(room) = if self.cut && self.held.left() == 0 { cut } else { whole } {
            let (duration, at) = (begun.elapsed(), SystemTime::now());
            // REQ-1174: one that failed has no answer, whatever was given of it before it did.
            let bytes = (status < 400).then_some(self.sent);
            room.record(Pending { duration, at, status, rows: Some(self.given), bytes, ..record });
        }
    }
}

impl Drop for Answering {
    /// As Python records a stream its client does not read to its end.
    fn drop(&mut self) {
        self.record(200);
    }
}

/// Some rows as the loop gives them to the thread that asked.
struct Batch {
    rows: Rows,
    zone: Option<Box<str>>,
    last: bool,
}

/// Why a statement ends before its last row was given.
enum Over {
    Failed(Stopped),
    Stopped(Cancelled),
    /// Its answer was dropped.
    Dropped,
}

/// Runs one statement on the loop, its rows given to `give` as they are taken from it. What it
/// ran on is let go before its last word is given: the thread's next read finds it free.
async fn run(ready: Ready, most: i32, until: Instant, stop: Stop, give: Sender<Result<Batch, Stopped>>) {
    let Some(mut reading) = ready(Asking { until, rows: most, held: &mut None }) else {
        // Its thread may be gone; then nobody is owed this.
        let _ = give.send(Err(Stopped::Python(Why::Closed))).await;
        return;
    };
    let word = match batches(&mut *reading, until, &stop, &give).await {
        Ok(last) => Some(Ok(last)),
        Err((over, running)) => {
            // One that has ended is not cancelled: the request would outlive it, and take its
            // connection with it.
            match over {
                _ if !running => {}
                // Cancelled, it says how it ended, after what was on its way.
                Over::Stopped(why) => {
                    reading.cancel(why);
                    while let Ok(Part::Rows(_)) = reading.next().await {}
                }
                Over::Failed(_) | Over::Dropped => reading.end().await,
            }
            match over {
                Over::Failed(stopped) => Some(Err(stopped)),
                Over::Stopped(why) => Some(Err(Stopped::Source(cut_off(why)))),
                Over::Dropped => None,
            }
        }
    };
    if let Some(connection) = reading.over().await {
        connection.give_back(After::Keep);
    }
    if let Some(word) = word {
        let _ = give.send(word).await;
    }
}

/// Gives each batch but the last, which it answers. Why there is no last one, and whether the
/// statement is still running.
async fn batches(
    reading: &mut dyn Reading,
    until: Instant,
    stop: &Stop,
    give: &Sender<Result<Batch, Stopped>>,
) -> Result<Batch, (Over, bool)> {
    let mut ahead = None;
    loop {
        let part = match ahead.take() {
            Some(part) => part,
            None => tokio::select! {
                biased;
                why = stop.told() => return Err((Over::Stopped(why), true)),
                () = give.closed() => return Err((Over::Dropped, true)),
                part = reading.next() => part,
            },
        };
        let (rows, mut last) = match part.map_err(|stopped| (Over::Failed(stopped), true))? {
            Part::Rows(rows) => (rows, false),
            Part::Last(rows) => (rows, true),
            // Another front's text, from a source whose rows only Python reads.
            _ => return Err((Over::Failed(Stopped::Python(Why::Rows)), true)),
        };
        if !last {
            // The end of a short answer comes with its rows: both are given at once.
            ahead = tokio::select! {
                biased;
                part = reading.next() => Some(part),
                () = ready(()) => None,
            };
            last = matches!(&ahead, Some(Ok(Part::Last(rest))) if rest.count() == 0);
        }
        let batch = Batch { rows, zone: reading.zone().map(Into::into), last };
        if last {
            return Ok(batch);
        }
        let running = !matches!(ahead, Some(Ok(Part::Last(_)) | Err(_)));
        tokio::select! {
            biased;
            why = stop.told() => return Err((Over::Stopped(why), running)),
            room = give.reserve() => room.map_err(|_| (Over::Dropped, running))?.send(Ok(batch)),
            () = sleep_until(until.into()) => return Err((Over::Stopped(Cancelled::Deadline), running)),
        }
    }
}

type Job = Box<dyn FnOnce() -> Pin<Box<dyn Future<Output = ()>>> + Send>;

/// The worker's loop, in the process that started it.
struct Loop {
    pid: u32,
    jobs: UnboundedSender<Job>,
}

static LOOP: Mutex<Option<Loop>> = Mutex::new(None);

/// Runs `job` on the worker's one loop, started by its first.
fn on_the_loop(job: Job) -> Result<(), Why> {
    let pid = std::process::id();
    let mut held = locked(&LOOP);
    if held.as_ref().is_none_or(|on| on.pid != pid || on.jobs.is_closed()) {
        // The loop of the process this one was forked from has no thread here: it is never
        // dropped, as ops_runtime's pool is not.
        mem::forget(held.replace(start(pid).map_err(|_| Why::Unpublished)?));
    }
    held.as_ref().expect("started above").jobs.send(job).map_err(|_| Why::Unpublished)
}

fn start(pid: u32) -> std::io::Result<Loop> {
    let runtime = Builder::new_current_thread().enable_io().enable_time().build()?;
    let (jobs, asked) = mpsc::unbounded_channel();
    ops_runtime::serve("provisa-calls", move || LocalSet::new().block_on(&runtime, serve(asked)))?;
    Ok(Loop { pid, jobs })
}

/// A job that panics ends alone: its thread is told nothing more, and says so.
async fn serve(mut asked: UnboundedReceiver<Job>) {
    while let Some(job) = asked.recv().await {
        spawn_local(async move { job().await });
    }
}

#[cfg(test)]
pub(crate) mod testing;
#[cfg(test)]
mod tests;
