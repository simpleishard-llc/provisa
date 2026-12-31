// A kept statement bound and run by whatever runs it, its rows written by the encoder its front gave
// as they arrive (docs/arch/compiled-operations.md, sections 4, 5 and 8).
//
// An engine or a source is one `Statements`, and gives rows (`Rows`) that name no front. A front is
// one `Encoder`, and names no engine (docs/arch/bolt-adapter-design.md, section 3).

use std::future::{ready, Future};
use std::pin::Pin;
use std::sync::Arc;
use std::time::Instant;

use ops_bind::{Bind, Binder, Bound, Inputs, Template};
use ops_pgexec::libpq::libpq;
use ops_pgexec::{After, Cancelled, Failure, RawResult, Session};
use ops_sqliteexec::Cell;
use tokio::sync::mpsc;
use tokio::time::sleep_until;

use crate::core::out::{Frame, Out};
use crate::core::run::{cut_off, on_the_pool, Client, Limits};
use crate::core::why::Why;

/// An answer written of more rows at once is written off the event loop.
const MANY: u64 = 1024;

/// A source's connection for one exchange. Dropped, it is given back fit for nothing.
pub struct Connection {
    pub session: Arc<Session>,
    give_back: Option<Box<dyn FnOnce(After) + Send>>,
}

impl Connection {
    pub fn new(session: Arc<Session>, give_back: Box<dyn FnOnce(After) + Send>) -> Self {
        Self { session, give_back: Some(give_back) }
    }

    pub fn give_back(mut self, after: After) {
        if let Some(give) = self.give_back.take() {
            give(after);
        }
    }
}

impl Drop for Connection {
    fn drop(&mut self) {
        if let Some(give) = self.give_back.take() {
            give(After::Discard);
        }
    }
}

/// Waits its turn for a connection; why none is lent when one could not be opened, or the pool is closed.
pub type Lending = Pin<Box<dyn Future<Output = Result<Connection, Stopped>>>>;

/// One pool's connections, as its one lender lends them.
pub trait Connections: Send + Sync {
    fn lend(self: Arc<Self>) -> Lending;
    /// Whether it lends no more: its source was opened again, or closed.
    fn closed(&self) -> bool;
}

/// What a statement's rows said, once all are written.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Said {
    /// What the request's audit record counts: the rows written. An aggregate counts none.
    pub rows: u64,
    /// What the answer must warn of, each as its `extensions.warnings` holds it.
    pub warnings: Vec<Arc<str>>,
    /// How many rows of each relationship were written, by its name in the answer.
    pub joined: Vec<(String, u64)>,
}

/// Why rows were not written.
#[derive(Debug, PartialEq, Eq)]
pub enum Unwritten {
    /// They are not as the plan's own were: none of them is written.
    Python,
    /// Python refuses them too, in these words.
    Refused(String),
}

/// Some of a statement's rows, as what ran it gives them.
pub enum Rows {
    /// PostgreSQL's, as libpq holds them.
    Pg(Arc<RawResult>),
    /// A SQLite file's (REQ-2444): each column's cells.
    Cells(Vec<Vec<Cell>>),
}

impl Rows {
    pub fn count(&self) -> u64 {
        match self {
            Self::Pg(rows) => libpq().map_or(0, |l| rows.rows(l) as u64),
            Self::Cells(columns) => columns.first().map_or(0, Vec::len) as u64,
        }
    }
}

/// How a statement's rows become its place in the document. Its front gives it.
pub trait Encoder: Send + Sync {
    /// The most rows taken from the source at a time.
    fn rows_at_a_time(&self) -> i32;
    /// An answer begun. `zone`: the results' session's (`Facts::zone`).
    fn open(&self, zone: Option<&str>) -> Box<dyn Writing>;
    /// What ends its place in the document when its rows failed, `written` when some of it is
    /// there: a list ends with the rows it has. A JSON document's.
    fn cut_short(&self, written: bool) -> &'static [u8] {
        match (self.is_list(), written) {
            (true, true) => b"]",
            (true, false) => b"[]",
            (false, _) => b"null",
        }
    }
    /// Whether the statement's answer is a list of rows, not one value (an aggregate's map, a
    /// `_by_pk` row).
    fn is_list(&self) -> bool;
}

/// One statement's answer, written as its rows arrive.
pub trait Writing: Send {
    /// Writes to `out` what `rows` complete.
    fn push(&mut self, rows: Rows, out: &mut Vec<u8>) -> Result<(), Unwritten>;
    /// Writes the rest, once every row has been pushed.
    fn finish(&mut self, out: &mut Vec<u8>) -> Result<Said, Unwritten>;
    /// Whether `rows` are better written off the event loop.
    fn is_long(&self, rows: &Rows) -> bool;
    /// Whether the rest is better written off the event loop, however few the rows were.
    fn ends_long(&self) -> bool;
}

/// The encoder of a statement whose own text is the answer's (`Part::Text`): it is given no rows.
pub struct Texts {
    pub list: bool,
}

impl Encoder for Texts {
    fn rows_at_a_time(&self) -> i32 {
        1
    }

    fn open(&self, _zone: Option<&str>) -> Box<dyn Writing> {
        Box::new(NoRows)
    }

    fn is_list(&self) -> bool {
        self.list
    }
}

struct NoRows;

impl Writing for NoRows {
    fn push(&mut self, _rows: Rows, _out: &mut Vec<u8>) -> Result<(), Unwritten> {
        Err(Unwritten::Python)
    }

    fn finish(&mut self, _out: &mut Vec<u8>) -> Result<Said, Unwritten> {
        Err(Unwritten::Python)
    }

    fn is_long(&self, _rows: &Rows) -> bool {
        false
    }

    fn ends_long(&self) -> bool {
        false
    }
}

/// What a statement is run by, and what writes its rows.
pub struct Run {
    pub statements: Arc<dyn Statements>,
    pub encoder: Arc<dyn Encoder>,
}

impl Run {
    /// Whether it runs nothing more: its source was opened again, or closed.
    pub fn closed(&self) -> bool {
        self.statements.closed()
    }

    pub fn is_list(&self) -> bool {
        self.encoder.is_list()
    }

    /// As `Encoder::cut_short`.
    pub fn cut_short(&self, written: bool) -> &'static [u8] {
        self.encoder.cut_short(written)
    }
}

/// What a statement being run gives, in order.
pub enum Part {
    /// Some of its rows, with more to come.
    Rows(Rows),
    /// Its last rows, which may be none.
    Last(Rows),
    /// More of the statement's text, and how many rows the source has given so far: from a source
    /// whose rows only Python reads.
    Text(Vec<u8>, u64),
    /// The end of the statement's text. `read`: the rows the source gave; `rows`: those written;
    /// `warnings`: what the answer must warn of, each as its `extensions.warnings` holds it;
    /// `joined`: as `Said::joined`.
    Done { text: Vec<u8>, read: u64, rows: u64, warnings: Vec<Arc<str>>, joined: Vec<(String, u64)> },
    /// Its time ran out, by the clock or the server stopping.
    Deadline,
    /// Python's encoder refuses the rows, in these words, as it refuses them on Python's own path.
    Refused(String),
    /// SQLite failed the statement.
    File(ops_sqliteexec::Failure),
    /// Python's driver or encoder raised: what it said, and the exception itself.
    Raised { said: String, error: Thrown },
}

/// The exception Python's driver or encoder raised, held for the request that raises it again: the
/// core names no Python binding, so it is opaque here.
pub type Thrown = Box<dyn std::any::Any + Send>;

/// What a statement is begun with.
pub struct Asking<'a> {
    /// By when it must end.
    pub until: Instant,
    /// The most rows its encoder takes at a time.
    pub rows: i32,
    /// The connection the request's last statement gave back (`Reading::over`), for one that runs
    /// on it: a request's statements are all of one source.
    pub held: &'a mut Option<Connection>,
}

/// A statement bound, its values as its source is sent them, to be begun once. None when it runs
/// no more.
pub type Ready = Box<dyn FnOnce(Asking<'_>) -> Option<Box<dyn Reading>> + Send>;

pub type Later<'a, T> = Pin<Box<dyn Future<Output = T> + 'a>>;

/// A source's or an engine's statements: all a front knows of what runs them.
pub trait Statements: Send + Sync {
    /// `bound`, a statement of it with a request's values. None when it holds one only Python
    /// binds: every statement of a request is bound before any is begun.
    fn ready(self: Arc<Self>, bound: Bound) -> Option<Ready>;
    /// Whether it runs nothing more: its source was opened again, or closed.
    fn closed(&self) -> bool;
}

/// One statement being run.
pub trait Reading {
    /// What it gives next. It ends by itself at its time. Dropped unfinished and called again, it
    /// has lost nothing.
    fn next(&mut self) -> Later<'_, Result<Part, Stopped>>;
    /// The results' session's zone, once it has given rows (`Facts::zone`).
    fn zone(&self) -> Option<&str> {
        None
    }
    /// The request ends before the statement has: the statement is cancelled at its source, and
    /// `next` says how it ended.
    fn cancel(&mut self, why: Cancelled);
    /// No more of it is read, though it has not said its last. Dropped unfinished and called
    /// again, it goes on.
    fn end(&mut self) -> Later<'_, ()> {
        Box::pin(ready(()))
    }
    /// It is over: the connection it gives the request's next statement, when it has one.
    fn over(self: Box<Self>) -> Later<'static, Option<Connection>> {
        Box::pin(ready(None))
    }
}

/// A run that has been asked for, on threads that are not the listener's.
pub struct Started {
    pub parts: mpsc::Receiver<Part>,
    pub run: Box<dyn Cancel>,
    /// By when a thread of Python's must have taken it: as long as the source's pool has a
    /// borrower wait for a connection, or the request's deadline if sooner (REQ-2404).
    pub taken_by: Instant,
}

/// Ends a run the request no longer waits for.
pub trait Cancel: Send {
    /// Its statement is cancelled through its driver, as Python cancels one whose client left.
    fn cancel(&self, why: Cancelled);
    /// When no thread of Python's has taken it, none ever will: it is told, as its last part, the
    /// exception the source's pool raises at a borrower that waited as long for a connection.
    /// False once taken, or when a thread of the line is free to take it now (its wait ended at a
    /// deadline that came first): Python's own wait for a connection bounds the rest. Python is
    /// not called here.
    fn untaken(&self) -> bool;
    /// Whether its parts end at once when it is cancelled, whatever it read from let go by then.
    fn lets_go(&self) -> bool {
        false
    }
}

impl Started {
    /// It, as the request reads it.
    pub fn reading(self) -> Box<dyn Reading> {
        Box::new(Elsewhere { started: self, waiting: true, more: false, over: None })
    }
}

/// A run on other threads, as the request reads it.
struct Elsewhere {
    started: Started,
    /// Whether it may still be told that no thread took it.
    waiting: bool,
    /// Whether what it gave last was not its end.
    more: bool,
    over: Option<Cancelled>,
}

impl Reading for Elsewhere {
    fn next(&mut self) -> Later<'_, Result<Part, Stopped>> {
        Box::pin(async move {
            // Its statement is cancelled through its driver; nothing more is read.
            if let Some(why) = self.over {
                return Err(Stopped::Source(cut_off(why)));
            }
            let Started { parts, run, taken_by } = &mut self.started;
            let part = loop {
                tokio::select! {
                    biased;
                    part = parts.recv() => break part,
                    // It waited for a connection as long as Python's pool has a borrower wait: it is
                    // answered as Python's own path answers that borrower.
                    // Untaken, it is told so as its last part.
                    () = sleep_until((*taken_by).into()), if self.waiting => {
                        self.waiting = false;
                        run.untaken();
                    }
                    // Taken, it is not ended here at its deadline: Python runs it under that deadline
                    // (its statement cancelled, its thread raised in) and says how it ended, as its own
                    // path does. A pool wait the deadline bounds then says no connection was returned,
                    // which is the read's failure, not the timeout (`_timed_out`).
                }
            };
            self.more = matches!(part, Some(Part::Rows(_) | Part::Text(..)));
            match part {
                Some(Part::Deadline) => Err(Stopped::Source(Failure::Deadline)),
                Some(Part::Refused(said)) => Err(Stopped::Refused(said)),
                Some(Part::File(failure)) => Err(Stopped::File(failure)),
                Some(Part::Raised { said, error }) => Err(Stopped::Raised(said, error)),
                Some(part) => Ok(part),
                // No thread of Python's took it: the source was opened again, or closed.
                None => Err(Stopped::Python(Why::Closed)),
            }
        })
    }

    fn cancel(&mut self, why: Cancelled) {
        self.over = Some(why);
        self.started.run.cancel(why);
    }

    fn end(&mut self) -> Later<'_, ()> {
        Box::pin(async move {
            // One that said its last has let go already, and one no thread has begun is not waited for.
            if self.more && self.over.is_none() && self.started.run.lets_go() {
                self.started.run.cancel(Cancelled::Deadline);
                while self.started.parts.recv().await.is_some() {}
            }
        })
    }
}

/// A failure handed to Python: a PostgreSQL statement's, or the exception Python's driver raised.
#[derive(Debug)]
pub enum Fault {
    Statement(Failure),
    /// The exception, given back to Python with the request that raises it.
    Raised(Thrown),
}

/// Why a kept read gave no answer.
pub enum Short {
    Python(Why),
    /// The statement so numbered failed, from 0 in the order its front begins them.
    Failed(usize, Fault),
}

/// Why a statement's rows ended early.
pub enum Stopped {
    /// Something of it is Python's.
    Python(Why),
    Source(Failure),
    /// The encoder refuses them, as Python's would.
    Refused(String),
    /// SQLite failed it.
    File(ops_sqliteexec::Failure),
    /// Python's driver or encoder raised this exception, in these words.
    Raised(String, Thrown),
}

/// A source's own words for a failure. Only Python says what of them is told
/// (`security.source_errors`, REQ-2087).
#[derive(Debug, PartialEq, Eq)]
pub enum Untold {
    Pg(Failure),
    File(ops_sqliteexec::Failure),
}

/// Has Python say what is told of a failure that no exception of Python's stands for.
pub trait Teller: Send + Sync {
    /// Takes the GIL: called on the shared pool alone. None when Python could not say.
    fn told(&self, failure: Untold) -> Option<String>;
}

/// What the answer says of a statement that failed part way.
#[derive(Debug, PartialEq, Eq)]
pub enum Saying {
    /// Python's own words, or words told already.
    Told(String),
    Untold(Untold),
}

impl Saying {
    /// Its words; None when Python could not say them.
    pub async fn words(self, teller: &Arc<dyn Teller>) -> Option<String> {
        match self {
            Self::Told(said) => Some(said),
            Self::Untold(failure) => {
                let teller = teller.clone();
                on_the_pool(move || teller.told(failure)).await.flatten()
            }
        }
    }
}

impl Stopped {
    /// Of the statement so numbered, with nothing of the answer sent.
    pub fn short(self, at: usize) -> Short {
        match self {
            Self::Python(why) => Short::Python(why),
            Self::Refused(_) | Self::File(_) => Short::Python(Why::Rows),
            Self::Source(failure) => Short::Failed(at, Fault::Statement(failure)),
            Self::Raised(_, error) => Short::Failed(at, Fault::Raised(error)),
        }
    }

    /// Whether it is the statement's own failure, which Python's own path answers in the answer's
    /// errors once the statement's first batch of rows is read (cache/parts.py, `_guarded`); any
    /// other ends the request.
    fn is_statements(&self) -> bool {
        matches!(
            self,
            Self::Refused(_) | Self::File(_) | Self::Raised(..) | Self::Source(Failure::Server(_) | Failure::Lost(_))
        )
    }

    /// What the answer says of the statement; None when the request itself is over.
    pub fn said(self) -> Option<Saying> {
        match self {
            Self::Refused(said) | Self::Raised(said, _) => Some(Saying::Told(said)),
            Self::File(failure) => Some(Saying::Untold(Untold::File(failure))),
            Self::Source(failure @ (Failure::Server(_) | Failure::Lost(_))) => Some(Saying::Untold(Untold::Pg(failure))),
            Self::Python(_) | Self::Source(_) => None,
        }
    }
}

impl From<Unwritten> for Stopped {
    fn from(why: Unwritten) -> Self {
        match why {
            Unwritten::Python => Self::Python(Why::Rows),
            Unwritten::Refused(said) => Self::Refused(said),
        }
    }
}

/// `template` with the request's values, for what runs it; None when the binder leaves one to
/// Python.
pub fn bind(template: &Template, statements: &Arc<dyn Statements>, inputs: &impl Inputs) -> Option<Ready> {
    statements.clone().ready(Binder.bind(template, inputs).ok()?)
}

/// How a statement's answer ends, its rows all given.
enum Ending {
    /// Written by its front's encoder.
    Rows(Box<dyn Writing>),
    /// The rest of its own text.
    Text(Vec<u8>, Said),
}

/// What a request's statements are read through, one after another.
pub struct Source {
    /// Kept from one statement to the next, which are all of one source
    /// (provisa/api/http_graphql.py): an answer already begun does not wait for another.
    connection: Option<Connection>,
    batch_rows: u64,
    /// The rows of the statement being read that were given and written.
    read: u64,
    /// Nothing is sent before the last row is read.
    holds: bool,
}

impl Source {
    /// `batch_rows`: the rows Python reads of a statement before it answers. `holds`: whether a
    /// row limit may cut the answer, which is then said in its head, so nothing is sent before
    /// every row is read.
    pub fn new(batch_rows: u64, holds: bool) -> Self {
        Self { connection: None, batch_rows, read: 0, holds }
    }

    /// Sets whether nothing is sent before the last row is read, and gives what it was.
    pub fn hold(&mut self, holds: bool) -> bool {
        std::mem::replace(&mut self.holds, holds)
    }

    /// One statement: run, and its rows written to `out`, with how many the source gave.
    /// `cut_at`: the row limit that bounds it, when the statement's own LIMIT does not.
    pub async fn statement<C: Client, F: Frame>(
        &mut self,
        run: &Run,
        ready: Ready,
        cut_at: Option<u64>,
        limits: &mut Limits<'_, C>,
        out: &mut Out<F>,
    ) -> Result<(Said, u64), Stopped> {
        self.read = 0;
        let asking = Asking { until: limits.until, rows: run.encoder.rows_at_a_time(), held: &mut self.connection };
        let Some(mut reading) = ready(asking) else {
            return Err(Stopped::Python(Why::Closed));
        };
        let given = self.rows(&mut *reading, &*run.encoder, limits, out).await;
        if given.is_err() {
            loop {
                let over = limits.over;
                tokio::select! {
                    biased;
                    () = reading.end() => break,
                    why = limits.ended(), if !over => reading.cancel(why),
                }
            }
        }
        if let Some(connection) = reading.over().await {
            self.connection = Some(connection);
        }
        let (ending, read) = given?;
        // Python looks for the row after the last one, and says so when there is one (REQ-1949).
        if cut_at.is_some_and(|limit| read >= limit) {
            return Err(Stopped::Python(Why::Cut));
        }
        let said = match ending {
            Ending::Rows(writer) => finish(writer, read, out).await?,
            Ending::Text(text, said) => {
                out.text.extend_from_slice(&text);
                said
            }
        };
        // What it warns of is said in the answer's head too.
        if !said.warnings.is_empty() && !out.begun {
            return Err(Stopped::Python(Why::Warned));
        }
        Ok((said, read))
    }

    /// Writes what the statement gives as it arrives, sending what is written once the answer can
    /// no longer be taken back. How it ends, and how many rows there were.
    async fn rows<C: Client, F: Frame>(
        &mut self,
        reading: &mut dyn Reading,
        encoder: &dyn Encoder,
        limits: &mut Limits<'_, C>,
        out: &mut Out<F>,
    ) -> Result<(Ending, u64), Stopped> {
        let mut writer = None;
        loop {
            let over = limits.over;
            let part = tokio::select! {
                biased;
                part = reading.next() => part?,
                why = limits.ended(), if !over => {
                    reading.cancel(why);
                    continue;
                }
            };
            match part {
                Part::Text(text, read) => {
                    self.read = read;
                    out.text.extend_from_slice(&text);
                }
                Part::Done { text, read, rows, warnings, joined } => {
                    return Ok((Ending::Text(text, Said { rows, warnings, joined }), read));
                }
                Part::Rows(rows) => {
                    writer = Some(self.written(writer, rows, reading, encoder, out).await?);
                }
                Part::Last(rows) => {
                    let writer = self.written(writer, rows, reading, encoder, out).await?;
                    return Ok((Ending::Rows(writer), self.read));
                }
                Part::Deadline | Part::Refused(_) | Part::File(_) | Part::Raised { .. } => {
                    unreachable!("a reading gives a failure as one")
                }
            }
            if !self.holds && out.is_due(self.read > self.batch_rows) {
                out.send(limits).await.map_err(|why| Stopped::Source(cut_off(why)))?;
            }
            // Rows that keep arriving leave nothing to wait for: the thread's other requests have
            // their turn here.
            tokio::task::yield_now().await;
        }
    }

    /// `rows` written by `writer`, or by one begun with them.
    async fn written<F: Frame>(
        &mut self,
        writer: Option<Box<dyn Writing>>,
        rows: Rows,
        reading: &dyn Reading,
        encoder: &dyn Encoder,
        out: &mut Out<F>,
    ) -> Result<Box<dyn Writing>, Stopped> {
        let writer = writer.unwrap_or_else(|| encoder.open(reading.zone()));
        let read = self.read + rows.count();
        let writer = push(writer, rows, out).await?;
        self.read = read;
        Ok(writer)
    }

    /// Whether `stopped` is the statement's own failure after its first batch of rows was read
    /// whole.
    pub fn past_first(&self, stopped: &Stopped) -> bool {
        self.read >= self.batch_rows && stopped.is_statements()
    }

    /// The request reads nothing more.
    pub fn done(&mut self) {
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

async fn push<F: Frame>(
    mut writer: Box<dyn Writing>,
    rows: Rows,
    out: &mut Out<F>,
) -> Result<Box<dyn Writing>, Stopped> {
    if !writer.is_long(&rows) {
        writer.push(rows, &mut out.text)?;
        return Ok(writer);
    }
    let (writer, ()) = off_the_loop(writer, out, move |writer, text| writer.push(rows, text)).await?;
    Ok(writer)
}

/// The end of the answer, whose rows the source gave `read` of.
async fn finish<F: Frame>(mut writer: Box<dyn Writing>, read: u64, out: &mut Out<F>) -> Result<Said, Stopped> {
    if read <= MANY && !writer.ends_long() {
        return Ok(writer.finish(&mut out.text)?);
    }
    let (_, said) = off_the_loop(writer, out, |writer, text| writer.finish(text)).await?;
    Ok(said)
}

/// `write` on a thread of the module's shared pool.
async fn off_the_loop<T: Send + 'static, F: Frame>(
    mut writer: Box<dyn Writing>,
    out: &mut Out<F>,
    write: impl FnOnce(&mut dyn Writing, &mut Vec<u8>) -> Result<T, Unwritten> + Send + 'static,
) -> Result<(Box<dyn Writing>, T), Unwritten> {
    let written = on_the_pool(move || {
        let mut text = Vec::new();
        write(&mut *writer, &mut text).map(|said| (writer, said, text))
    });
    let (writer, said, mut text) = written.await.ok_or(Unwritten::Python)??;
    out.text.append(&mut text);
    Ok((writer, said))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::pg::PgStatements;

    /// Writes the name of the thread it writes on; its end is long, or not.
    struct NamesItsThread(bool);

    impl Writing for NamesItsThread {
        fn push(&mut self, _rows: Rows, _out: &mut Vec<u8>) -> Result<(), Unwritten> {
            unreachable!("no rows are pushed here")
        }

        fn finish(&mut self, out: &mut Vec<u8>) -> Result<Said, Unwritten> {
            out.extend_from_slice(std::thread::current().name().expect("named").as_bytes());
            Ok(Said::default())
        }

        fn is_long(&self, _rows: &Rows) -> bool {
            true
        }

        fn ends_long(&self) -> bool {
            self.0
        }
    }

    struct Bare;

    impl Frame for Bare {
        fn head(&self, _out: &mut Vec<u8>) {}
        fn part(&self, _text: &[u8], _out: &mut Vec<u8>) {}
        fn end(&self, _out: &mut Vec<u8>) {}
    }

    #[tokio::test]
    async fn a_long_answers_end_is_written_on_the_modules_shared_pool() {
        for (long, read, pooled) in [(false, MANY + 1, true), (true, 1, true), (false, MANY, false)] {
            let mut out = Out::new(Bare);
            out.text.extend_from_slice(b"on ");
            assert!(finish(Box::new(NamesItsThread(long)), read, &mut out).await.is_ok());
            let text = String::from_utf8(out.text).unwrap();
            assert_eq!(text.starts_with("on provisa-pool"), pooled, "{text}");
        }
    }

    /// A source with no connection free.
    struct NoneFree;

    impl Connections for NoneFree {
        fn lend(self: Arc<Self>) -> Lending {
            Box::pin(std::future::pending())
        }

        fn closed(&self) -> bool {
            false
        }
    }

    struct Leaves;

    impl Client for Leaves {
        async fn left(&mut self) {}

        async fn send(&mut self, _bytes: &[u8]) -> bool {
            false
        }
    }

    /// Python begins no statement for a client that is gone: it is told which one had ended.
    #[tokio::test]
    async fn a_client_that_leaves_is_the_failure_of_the_statement_it_waited_for() {
        let stopping = std::pin::pin!(std::future::pending::<()>());
        let until = Instant::now() + std::time::Duration::from_secs(5);
        let mut limits = Limits { until, client: &mut Leaves, stopping, over: false };
        let run = Run { statements: Arc::new(PgStatements::new(Arc::new(NoneFree))), encoder: Arc::new(Texts { list: true }) };
        let bound = Bound { text: "SELECT 1".into(), values: Vec::new() };
        let ready = run.statements.clone().ready(bound).expect("bound");
        let answered = Source::new(1, false).statement(&run, ready, None, &mut limits, &mut Out::new(Bare)).await;
        let stopped = answered.err().expect("its client left");
        assert!(matches!(stopped.short(2), Short::Failed(2, Fault::Statement(Failure::ClientGone))));
    }

    /// Says which failure it was given, and on which thread.
    struct Names;

    impl Teller for Names {
        fn told(&self, failure: Untold) -> Option<String> {
            let on = std::thread::current().name().expect("named").to_owned();
            match failure {
                Untold::Pg(Failure::Server(e)) => Some(format!("{} by {on}", e.sqlstate)),
                Untold::Pg(_) => None,
                Untold::File(e) => Some(format!("{} by {on}", e.code)),
            }
        }
    }

    #[tokio::test]
    async fn a_sources_own_words_are_said_by_python_alone() {
        let teller: Arc<dyn Teller> = Arc::new(Names);
        let server = ops_pgexec::ServerError { sqlstate: "22012".into(), message: "its words".into(), fields: Vec::new() };
        let said = Stopped::Source(Failure::Server(server)).said().expect("said").words(&teller).await;
        assert!(said.as_deref().is_some_and(|said| said.starts_with("22012 by provisa-pool")), "{said:?}");
        let file = ops_sqliteexec::Failure { code: 1, said: "its words".into() };
        let said = Stopped::File(file).said().expect("said").words(&teller).await;
        assert!(said.as_deref().is_some_and(|said| said.starts_with("1 by provisa-pool")), "{said:?}");
        // What Python does not say is not said.
        let lost = Stopped::Source(Failure::Lost("its words".into())).said().expect("said");
        assert_eq!(lost.words(&teller).await, None);
        let refused = Stopped::Refused("the encoder's".into()).said().expect("said");
        assert_eq!(refused.words(&teller).await.as_deref(), Some("the encoder's"));
        assert_eq!(Stopped::Source(Failure::Deadline).said(), None);
    }
}
