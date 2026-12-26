// A kept statement bound and run on its source, its rows written by the encoder its front gave as
// they arrive (docs/arch/compiled-operations.md, sections 4, 5 and 8).

use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;
use std::time::Instant;

use ops_bind::{postgres, Bind, Binder, Inputs, Template, Value};
use ops_pgexec::{After, Cancelled, Exchange, Failure, Format, RawResult, Session, Statement, Stop, Values};
use tokio::sync::mpsc;
use tokio::time::{sleep_until, timeout_at};

use crate::core::out::{Frame, Out};
use crate::core::run::{cut_off, on_the_pool, Client, Given, Limits, Running};
use crate::core::why::Why;

/// An aggregate of more rows is computed off the event loop.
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

/// How a statement's rows become its place in the document. Its front gives it.
pub trait Encoder: Send + Sync {
    /// The most rows taken from the source at a time.
    fn rows_at_a_time(&self) -> i32;
    /// An answer begun. `zone`: the results' session's (`Facts::zone`).
    fn open(&self, zone: Option<&str>) -> Box<dyn Writing>;
    /// What ends its place in the document when its rows failed, `written` when some of it is
    /// there: a list ends with the rows it has.
    fn cut_short(&self, written: bool) -> &'static [u8];
    /// Whether the statement's answer is a list of rows, not one value.
    fn is_list(&self) -> bool;
}

/// One statement's answer, written as its rows arrive.
pub trait Writing: Send {
    /// Writes to `out` what `rows` complete.
    fn push(&mut self, rows: &Arc<RawResult>, out: &mut Vec<u8>) -> Result<(), Unwritten>;
    /// Writes the rest, once every row has been pushed.
    fn finish(&mut self, out: &mut Vec<u8>) -> Result<Said, Unwritten>;
    /// Whether `rows` are better written off the event loop.
    fn is_long(&self, rows: &RawResult) -> bool;
    /// How many rows `rows` holds.
    fn count(&self, rows: &RawResult) -> u64;
}

/// What a statement is run by.
pub enum Run {
    /// A PostgreSQL connection the adapter drives itself, its rows written by `encoder`.
    Pg { connections: Arc<dyn Connections>, encoder: Arc<dyn Encoder> },
    /// What writes the statement's text itself: the source's own Python driver and pool (REQ-2404),
    /// or the adapter's driver of a SQLite file (REQ-2444, file.rs).
    Python { statements: Arc<dyn Statements>, list: bool },
}

impl Run {
    /// Whether it runs nothing more: its source was opened again, or closed.
    pub fn closed(&self) -> bool {
        match self {
            Self::Pg { connections, .. } => connections.closed(),
            Self::Python { statements, .. } => statements.closed(),
        }
    }

    /// Whether the statement's answer is a list of rows, not one value (an aggregate's map, a
    /// `_by_pk` row).
    pub fn is_list(&self) -> bool {
        match self {
            Self::Pg { encoder, .. } => encoder.is_list(),
            Self::Python { list, .. } => *list,
        }
    }

    /// What ends the statement's place in the document when its rows failed, `written` when some
    /// of it is there: a list ends with the rows it has.
    pub fn cut_short(&self, written: bool) -> &'static [u8] {
        match self {
            Self::Pg { encoder, .. } => encoder.cut_short(written),
            Self::Python { list: true, .. } if written => b"]",
            Self::Python { list: true, .. } => b"[]",
            Self::Python { list: false, .. } => b"null",
        }
    }
}

/// What a statement run by Python gives, in order.
#[derive(Debug)]
pub enum Part {
    /// More of the statement's text, and how many rows the source has given so far.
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

/// A run that has been asked for.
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
}

/// A source's statements run by its Python driver, on threads of Python's, through its own pool; or
/// by the adapter's SQLite driver on the shared pool (`FileRead`).
pub trait Statements: Send + Sync {
    /// Asks for the statement with `values`, to end by `until`. None when it runs no more.
    fn start(&self, values: Vec<Value>, until: Instant) -> Option<Started>;
    fn closed(&self) -> bool;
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

/// A statement, bound.
pub enum Ready {
    /// Written for PostgreSQL, with its values as they are sent.
    Pg(Statement, Values),
    /// Its values, `$1` first, for Python's driver to write the statement with.
    Python(Vec<Value>),
}

/// `template` with the request's values, for what `run` is; None when the binder leaves one to
/// Python.
pub fn bind(template: &Template, run: &Run, inputs: &impl Inputs) -> Option<Ready> {
    let bound = Binder.bind(template, inputs).ok()?;
    if let Run::Python { .. } = run {
        return Some(Ready::Python(bound.values));
    }
    let (values, types) = postgres::wire(&bound.values).ok()?;
    let text = std::ffi::CString::new(&*bound.text).ok()?;
    Some(Ready::Pg(Statement { text: text.into(), types, zone: None, result: Format::Text }, values))
}

/// A connection in its turn; why there is none when the request ended first, or none could be opened.
async fn lent<C: Client>(connections: &Arc<dyn Connections>, limits: &mut Limits<'_, C>) -> Result<Connection, Stopped> {
    let (until, over) = (limits.until, limits.over);
    tokio::select! {
        biased;
        lent = timeout_at(until.into(), connections.clone().lend()) => match lent {
            Ok(lent) => lent,
            // Its time went waiting its turn: Python's would go again.
            Err(_) => Err(Stopped::Source(Failure::Deadline)),
        },
        why = limits.ended(), if !over => Err(match why {
            Cancelled::ClientGone => Stopped::Source(Failure::ClientGone),
            // The server is stopping, which ends Python's requests too.
            Cancelled::Deadline => Stopped::Python(Why::Unpublished),
        }),
    }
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
        match (ready, run) {
            (Ready::Pg(statement, values), Run::Pg { connections, encoder }) => {
                self.answered(cut_at, connections, encoder, statement, values, limits, out).await
            }
            (Ready::Python(values), Run::Python { statements, .. }) => {
                self.by_python(cut_at, statements, values, limits, out).await
            }
            _ => unreachable!("a statement is bound for what runs it"),
        }
    }

    /// Its statement run and its rows written, with how many the source gave.
    #[allow(clippy::too_many_arguments)]
    async fn answered<C: Client, F: Frame>(
        &mut self,
        cut_at: Option<u64>,
        connections: &Arc<dyn Connections>,
        encoder: &Arc<dyn Encoder>,
        statement: Statement,
        values: Values,
        limits: &mut Limits<'_, C>,
        out: &mut Out<F>,
    ) -> Result<(Said, u64), Stopped> {
        let connection = match self.connection.take() {
            Some(connection) => connection,
            None => lent(connections, limits).await?,
        };
        // The encoder reads no other session's text, and the values were written for UTF-8.
        if !connection.session.facts.raw_readable {
            connection.give_back(After::Keep);
            return Err(Stopped::Python(Why::Session));
        }
        if !connection.session.begin() {
            return Err(Stopped::Python(Why::Session));
        }
        let writer = encoder.open(connection.session.facts.zone.as_deref());
        let stop = Stop::new();
        let exchange = Exchange::new(connection.session.clone(), stop.clone(), &statement, values);
        let mut running = Running::new(exchange.in_chunks(encoder.rows_at_a_time()), stop);
        let read = self.rows(&mut running, writer, limits, out).await;
        if read.is_err() {
            running.abandon(limits).await;
        }
        match running.over().await {
            After::Keep => self.connection = Some(connection),
            After::Discard => connection.give_back(After::Discard),
        }
        let (writer, read) = read?;
        // Python looks for the row after the last one, and says so when there is one (REQ-1949).
        if cut_at.is_some_and(|limit| read >= limit) {
            return Err(Stopped::Python(Why::Cut));
        }
        let said = finish(writer, read, out).await?;
        // What it warns of is said in the answer's head too.
        if !said.warnings.is_empty() && !out.begun {
            return Err(Stopped::Python(Why::Warned));
        }
        Ok((said, read))
    }

    /// Writes the statement's rows as they arrive, sending what is written once the answer can no
    /// longer be taken back. How many there were.
    async fn rows<C: Client, F: Frame>(
        &mut self,
        running: &mut Running,
        mut writer: Box<dyn Writing>,
        limits: &mut Limits<'_, C>,
        out: &mut Out<F>,
    ) -> Result<(Box<dyn Writing>, u64), Stopped> {
        let mut read = 0;
        loop {
            let (rows, last) = match running.next(limits).await.map_err(Stopped::Source)? {
                Given::Rows(rows) => (rows, false),
                Given::Last(rows) => (rows, true),
            };
            read += writer.count(&rows);
            writer = push(writer, Arc::new(rows), out).await?;
            self.read = read;
            if last {
                return Ok((writer, read));
            }
            if !self.holds && out.is_due(read > self.batch_rows) {
                out.send(limits).await.map_err(|why| Stopped::Source(cut_off(why)))?;
            }
            // Rows that keep arriving leave nothing to wait for: the thread's other requests have
            // their turn here.
            tokio::task::yield_now().await;
        }
    }

    /// A statement Python's driver runs (REQ-2404): its text as Python writes it, sent as the
    /// source's own rows would be, with how many the source gave.
    async fn by_python<C: Client, F: Frame>(
        &mut self,
        cut_at: Option<u64>,
        statements: &Arc<dyn Statements>,
        values: Vec<Value>,
        limits: &mut Limits<'_, C>,
        out: &mut Out<F>,
    ) -> Result<(Said, u64), Stopped> {
        let Some(Started { mut parts, run, taken_by }) = statements.start(values, limits.until) else {
            return Err(Stopped::Python(Why::Closed));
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
                    return Err(Stopped::Source(cut_off(why)));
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
                    out.text.extend_from_slice(&text);
                    if !self.holds && out.is_due(read > self.batch_rows) {
                        out.send(limits).await.map_err(|why| Stopped::Source(cut_off(why)))?;
                    }
                }
                Some(Part::Done { text, read, rows, warnings, joined }) => {
                    // Python looks for the row after the last one, and says so when there is one
                    // (REQ-1949).
                    if cut_at.is_some_and(|limit| read >= limit) {
                        return Err(Stopped::Python(Why::Cut));
                    }
                    // What it warns of is said in the answer's head too.
                    if !warnings.is_empty() && !out.begun {
                        return Err(Stopped::Python(Why::Warned));
                    }
                    out.text.extend_from_slice(&text);
                    return Ok((Said { rows, warnings, joined }, read));
                }
                Some(Part::Deadline) => return Err(Stopped::Source(Failure::Deadline)),
                Some(Part::Refused(said)) => return Err(Stopped::Refused(said)),
                Some(Part::File(failure)) => return Err(Stopped::File(failure)),
                Some(Part::Raised { said, error }) => return Err(Stopped::Raised(said, error)),
                // No thread of Python's took it: the source was opened again, or closed.
                None => return Err(Stopped::Python(Why::Closed)),
            }
        }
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
    rows: Arc<RawResult>,
    out: &mut Out<F>,
) -> Result<Box<dyn Writing>, Stopped> {
    if !writer.is_long(&rows) {
        writer.push(&rows, &mut out.text)?;
        return Ok(writer);
    }
    let (writer, ()) = off_the_loop(writer, out, move |writer, text| writer.push(&rows, text)).await?;
    Ok(writer)
}

/// The end of the answer, whose rows the source gave `read` of.
async fn finish<F: Frame>(mut writer: Box<dyn Writing>, read: u64, out: &mut Out<F>) -> Result<Said, Stopped> {
    if read <= MANY {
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

    /// Writes the name of the thread it writes on.
    struct NamesItsThread;

    impl Writing for NamesItsThread {
        fn push(&mut self, _rows: &Arc<RawResult>, _out: &mut Vec<u8>) -> Result<(), Unwritten> {
            unreachable!("no rows are pushed here")
        }

        fn finish(&mut self, out: &mut Vec<u8>) -> Result<Said, Unwritten> {
            out.extend_from_slice(std::thread::current().name().expect("named").as_bytes());
            Ok(Said::default())
        }

        fn is_long(&self, _rows: &RawResult) -> bool {
            true
        }

        fn count(&self, _rows: &RawResult) -> u64 {
            0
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
        let mut out = Out::new(Bare);
        out.text.extend_from_slice(b"on ");
        assert!(finish(Box::new(NamesItsThread), MANY + 1, &mut out).await.is_ok());
        let text = String::from_utf8(out.text).unwrap();
        assert!(text.starts_with("on provisa-pool"), "{text}");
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
        let connections: Arc<dyn Connections> = Arc::new(NoneFree);
        let stopped = lent(&connections, &mut limits).await.err().expect("its client left");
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
