// One statement on one connection, from its first byte sent to the server's last word on it.
//
// `Run` is the one implementation. It sends, in order, whatever the statement needs around it: the
// statement's preparation on a connection that has not seen it, the transaction that holds a
// session's zone, and the server's prepared statements dropped when psycopg would drop them. It
// blocks nowhere: `advance` says what the socket must be ready for. `drive` is the blocking loop a
// request thread runs, the GIL released; an event loop runs the same `Run` by `Exchange::step`.
//
// A result is taken by the caller (`Turn::Answer`), because who owns it differs: the native path
// takes it as a `RawResult`, and the Python driver has psycopg take it, so a refusal is psycopg's
// own exception and a row reader is psycopg's own loader. The results of the last borrower's wipe are
// no caller's: the run takes them itself, one for each of its statements, without Python.

use std::borrow::Cow;
use std::collections::VecDeque;
use std::ffi::{c_char, c_int, c_void, CStr, CString};
use std::ptr::{self, NonNull};
use std::sync::Arc;
use std::time::{Duration, Instant};

use crate::libpq::{status, Libpq, SQLSTATE};
use crate::session::{Sending, Session};
use crate::socket;
use crate::stop::{Stop, GRACE};
use crate::{abandoned, After, Cancelled, Failure, Format, RawResult, ServerError, Statement, Step, Wait};

/// The longest a blocking wait goes without a look at what else may end it (psycopg's own).
const SLICE: Duration = Duration::from_millis(100);

/// The longest a connection that leaves this crate waits for its wipe (`Exchange::settle`).
const SETTLES: Duration = Duration::from_secs(1);

/// A statement's values as they are sent, `$1` first.
#[derive(Debug, Default)]
pub struct Values {
    /// Each value's bytes and a NUL: libpq reads a text value up to it. None for NULL.
    cells: Vec<Option<Vec<u8>>>,
    /// 1 for a value in its type's binary form, 0 for its text.
    formats: Vec<c_int>,
}

impl Values {
    pub fn with_capacity(n: usize) -> Self {
        Self { cells: Vec::with_capacity(n), formats: Vec::with_capacity(n) }
    }

    pub fn push(&mut self, value: Option<&[u8]>, binary: bool) {
        self.cells.push(value.map(|v| {
            let mut cell = Vec::with_capacity(v.len() + 1);
            cell.extend_from_slice(v);
            cell.push(0);
            cell
        }));
        self.formats.push(c_int::from(binary));
    }

    /// Each value's bytes, and whether they are its type's binary form.
    pub fn iter(&self) -> impl Iterator<Item = (Option<&[u8]>, bool)> {
        let cells = self.cells.iter().map(|c| c.as_deref().map(|v| &v[..v.len() - 1]));
        cells.zip(self.formats.iter().map(|f| *f != 0))
    }

    fn pointers(&self) -> Vec<*const c_char> {
        let at = |c: &Option<Vec<u8>>| c.as_ref().map_or(ptr::null(), |v| v.as_ptr().cast());
        self.cells.iter().map(at).collect()
    }

    fn lengths(&self) -> Vec<c_int> {
        self.cells.iter().map(|c| c.as_ref().map_or(0, |v| v.len() as c_int - 1)).collect()
    }
}

/// What a statement is there for.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Part {
    /// The caller's statement, whose results are the caller's.
    Statement,
    Begin,
    Zone,
    Commit,
    Rollback,
    /// Keeping the server's prepared statements to the ones the session knows.
    Upkeep,
    /// What the connection's last borrower had sent as it gave it back (`Session::wipe`).
    Wipe,
}

struct Want {
    part: Part,
    text: Cow<'static, CStr>,
    types: Arc<[u32]>,
    values: Values,
    /// The form its result is asked for in.
    result: Format,
}

impl Want {
    fn plain(part: Part, text: &'static CStr) -> Self {
        Self { part, text: Cow::Borrowed(text), types: Arc::new([]), values: Values::default(), result: Format::Text }
    }
}

enum InFlight {
    /// The server is preparing it under this name; it is sent next.
    Preparing(Want, CString),
    Running(Part),
}

enum Todo {
    Send(Want),
    Close(CString),
}

impl Todo {
    /// Whether it begins or is the caller's statement, not what ends its transaction or keeps the
    /// session in order.
    fn is_the_callers(&self) -> bool {
        matches!(self, Self::Send(Want { part: Part::Begin | Part::Zone | Part::Statement, .. }))
    }
}

/// Where a run stands.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Turn {
    Wait(Wait),
    /// `PQgetResult` answers without blocking: the caller takes it and says what it got (`took`).
    Answer,
    Ended,
    /// The connection broke. The name of the step that found out, as psycopg words it.
    Lost(&'static str),
    /// Told to end, and not ended within `GRACE`; or told to end before its statement was sent.
    Stopped,
}

pub struct Run {
    session: Arc<Session>,
    stop: Stop,
    todo: VecDeque<Todo>,
    now: Option<InFlight>,
    flushing: bool,
    /// This run opened a transaction that has not ended.
    opened: bool,
    /// The statement in flight was refused.
    failed: bool,
    /// The server ended the statement because it was asked to (SQLSTATE 57014).
    cancelled: bool,
    /// A result dropped objects or rolled back: psycopg forgets every prepared statement then, as
    /// an object made again under the same name fails the server's lookups.
    forget: bool,
    lost: Option<&'static str>,
    /// A COPY holds the connection.
    stuck: bool,
    /// The server refused to undo what the connection's last borrower left.
    unwiped: bool,
    /// What it said of that (`refusal`).
    refusal: Option<ServerError>,
    /// The connection's borrower is done with it when this run ends.
    wipes: bool,
    refused: bool,
    after: Option<After>,
    /// The caller's statement's rows come so many to a result, as they arrive; None: in one.
    rows: Option<c_int>,
}

impl Run {
    /// Nothing is sent before the first `advance`. `session` has begun this run (`Session::begin`).
    pub fn new(
        session: Arc<Session>,
        stop: Stop,
        text: CString,
        types: Arc<[u32]>,
        values: Values,
        zone: Option<&str>,
        result: Format,
    ) -> Self {
        let statement = Want { part: Part::Statement, text: Cow::Owned(text), types, values, result };
        let mut todo = VecDeque::with_capacity(4);
        if let Some(zone) = zone {
            let mut value = Values::with_capacity(1);
            value.push(Some(zone.as_bytes()), false);
            todo.push_back(Todo::Send(Want::plain(Part::Begin, c"BEGIN")));
            // SET LOCAL: it ends with the transaction, so the connection goes back on its own zone.
            todo.push_back(Todo::Send(Want {
                part: Part::Zone,
                text: Cow::Borrowed(c"SELECT set_config('TimeZone', $1, true)"),
                types: Arc::new([0]),
                values: value,
                result: Format::Text,
            }));
            todo.push_back(Todo::Send(statement));
            todo.push_back(Todo::Send(Want::plain(Part::Commit, c"COMMIT")));
        } else {
            todo.push_back(Todo::Send(statement));
        }
        let refused = !stop.begin(session.key());
        Self {
            session,
            stop,
            todo,
            now: None,
            flushing: false,
            opened: false,
            failed: false,
            cancelled: false,
            forget: false,
            lost: None,
            stuck: false,
            unwiped: false,
            refusal: None,
            wipes: false,
            refused,
            after: None,
            rows: None,
        }
    }

    /// The statement's rows come at most `rows` to a result, each taken as it arrives, so libpq
    /// holds no more of them; its last result has none.
    pub fn in_chunks(mut self, rows: c_int) -> Self {
        self.rows = Some(rows);
        self
    }

    fn pq(&self) -> &'static Libpq {
        self.session.pq
    }

    fn conn(&self) -> *mut c_void {
        self.session.conn.0.as_ptr()
    }

    pub fn socket(&self) -> i64 {
        // SAFETY: the session's connection is open.
        i64::from(unsafe { (self.pq().socket)(self.conn()) })
    }

    /// Whether the result at hand is the caller's statement's own.
    pub fn answering(&self) -> bool {
        matches!(self.now, Some(InFlight::Running(Part::Statement)))
    }

    /// Whether `result` is some of the rows of a statement read in chunks (`in_chunks`).
    ///
    /// # Safety
    /// `result` is a live `PGresult` of this run's connection.
    pub unsafe fn is_rows(&self, result: *const c_void) -> bool {
        (self.pq().result_status)(result) == status::TUPLES_CHUNK
    }

    /// Does what can be done without blocking.
    pub fn advance(&mut self) -> Turn {
        loop {
            if self.refused {
                return Turn::Stopped;
            }
            if let Some(step) = self.lost {
                return Turn::Lost(step);
            }
            if self.now.is_none() {
                if self.session.take_wiping() {
                    self.now = Some(InFlight::Running(Part::Wipe));
                    self.flushing = true;
                    self.readable(); // most often they have all arrived
                    continue;
                }
                let Some(next) = self.todo.pop_front() else { return Turn::Ended };
                // The server was asked to end what ran before: a statement sent now would run on.
                if next.is_the_callers() && self.stop.asked().is_some() {
                    self.todo.push_front(next);
                    return Turn::Stopped;
                }
                self.send(next);
                continue;
            }
            if self.flushing {
                // SAFETY: the session's connection, which this run alone uses.
                match unsafe { (self.pq().flush)(self.conn()) } {
                    0 => self.flushing = false,
                    1 => return Turn::Wait(Wait::ReadOrWrite),
                    _ => self.lost = Some("flushing"),
                }
                continue;
            }
            // SAFETY: as above.
            if unsafe { (self.pq().is_busy)(self.conn()) } != 0 {
                return Turn::Wait(Wait::Read);
            }
            if !matches!(self.now, Some(InFlight::Running(Part::Wipe))) {
                return Turn::Answer;
            }
            self.take_wiped();
        }
    }

    /// Takes the next result of the wipe, which has arrived.
    fn take_wiped(&mut self) {
        let pq = self.pq();
        // SAFETY: the session's connection, whose libpq has the next result or the wipe's end; the
        // result is this run's alone, and cleared by the libpq that made it.
        unsafe {
            let Some(result) = NonNull::new((pq.get_result)(self.conn())) else {
                self.took(None);
                return;
            };
            let raw = RawResult::new(result, pq.clear);
            if !self.took(Some(raw.as_ptr())) && self.refusal.is_none() {
                self.refusal = Some(server_error(pq, raw.as_ptr()));
            }
        }
    }

    /// Why the caller's statement was not sent, when the server refused the wipe before it.
    pub fn refusal(&mut self) -> Option<ServerError> {
        self.refusal.take()
    }

    /// What needs neither the socket nor the server: the next result when it has already arrived,
    /// or the end. None when there is something to send or to wait for.
    pub fn at_hand(&mut self) -> Option<Turn> {
        if self.lost.is_none() && (self.flushing || (self.now.is_none() && !self.todo.is_empty())) {
            return None;
        }
        match self.advance() {
            Turn::Wait(_) => None,
            turn => Some(turn),
        }
    }

    /// The socket has something to read.
    pub fn readable(&mut self) {
        // SAFETY: the session's connection, which this run alone uses.
        if unsafe { (self.pq().consume_input)(self.conn()) } == 0 {
            self.lost = Some("consuming input");
        }
    }

    /// Whether more of the answer arrives by `until`, blocking the calling thread.
    pub fn arrives(&mut self, until: Instant) -> bool {
        let left = until.saturating_duration_since(Instant::now());
        let arrived = !left.is_zero() && socket::wait(self.socket(), Wait::Read, left).is_ok_and(|ready| ready.read);
        if arrived {
            self.readable();
        }
        arrived
    }

    fn send(&mut self, next: Todo) {
        let (pq, conn) = (self.pq(), self.conn());
        let (sent, step) = match next {
            Todo::Close(name) => {
                self.now = Some(InFlight::Running(Part::Upkeep));
                // SAFETY: the session's connection; the name is NUL-terminated.
                (unsafe { (pq.send_close_prepared)(conn, name.as_ptr()) }, "sending close prepared")
            }
            Todo::Send(want) => self.send_statement(want),
        };
        self.flushing = true;
        if sent == 0 {
            self.lost = Some(step);
            return;
        }
        if let (true, Some(rows)) = (self.answering(), self.rows) {
            // SAFETY: the session's connection, whose statement was sent just now.
            if unsafe { (pq.set_chunked_rows_mode)(conn, rows) } == 0 {
                self.lost = Some("asking for the rows in chunks");
            }
        }
    }

    fn send_statement(&mut self, want: Want) -> (c_int, &'static str) {
        let (pq, conn) = (self.pq(), self.conn());
        let (text, n) = (want.text.as_ptr(), want.values.cells.len() as c_int);
        let result = want.result.code();
        let upkeep = want.part == Part::Upkeep;
        let sending = if self.session.facts.prepares && !upkeep {
            self.session.prepared().sending(&want.text, &want.types)
        } else {
            Sending::Whole
        };
        // SAFETY: the session's connection; every array has one entry per value (`Values`, and
        // the types its caller gives with them) and libpq copies what it is given before it
        // returns.
        unsafe {
            match sending {
                Sending::New(name) => {
                    let types = (want.types.len() as c_int, want.types.as_ptr());
                    let sent = (pq.send_prepare)(conn, name.as_ptr(), text, types.0, types.1);
                    self.now = Some(InFlight::Preparing(want, name));
                    (sent, "sending query preparation")
                }
                Sending::Held(name) => {
                    self.now = Some(InFlight::Running(want.part));
                    let (cells, lengths) = (want.values.pointers(), want.values.lengths());
                    let formats = want.values.formats.as_ptr();
                    let sent = (pq.send_query_prepared)(
                        conn,
                        name.as_ptr(),
                        n,
                        cells.as_ptr(),
                        lengths.as_ptr(),
                        formats,
                        result,
                    );
                    (sent, "sending prepared query")
                }
                // With no values, the simple protocol, as psycopg: it alone takes a text of
                // several statements. Its result is always text.
                Sending::Whole if n == 0 && want.result == Format::Text => {
                    self.now = Some(InFlight::Running(want.part));
                    ((pq.send_query)(conn, text), "sending query")
                }
                Sending::Whole => {
                    self.now = Some(InFlight::Running(want.part));
                    let (cells, lengths) = (want.values.pointers(), want.values.lengths());
                    let (types, formats) = (want.types.as_ptr(), want.values.formats.as_ptr());
                    let sent =
                        (pq.send_query_params)(conn, text, n, types, cells.as_ptr(), lengths.as_ptr(), formats, result);
                    (sent, "sending query and params")
                }
            }
        }
    }

    /// What the caller's `PQgetResult` gave: a result, still live, or None at the statement's end.
    /// False for a result that is no answer: a refusal, or a COPY.
    ///
    /// # Safety
    /// `result` is a live `PGresult` of this run's connection.
    pub unsafe fn took(&mut self, result: Option<*const c_void>) -> bool {
        let Some(result) = result else {
            self.finished();
            return true;
        };
        match (self.pq().result_status)(result) {
            status::COMMAND_OK => {
                let tag = CStr::from_ptr((self.pq().command_status)(result)).to_bytes();
                self.forget |= tag.starts_with(b"DROP ") || tag == b"ROLLBACK";
            }
            status::TUPLES_OK | status::TUPLES_CHUNK | status::EMPTY_QUERY => {}
            status::COPY_IN | status::COPY_OUT | status::COPY_BOTH => {
                // libpq gives a result for every call from here on: there is no end to wait for.
                self.stuck = true;
                self.now = None;
                self.todo.clear();
                return false;
            }
            _ => {
                self.failed = true;
                let state = (self.pq().result_error_field)(result, SQLSTATE);
                self.cancelled |= !state.is_null() && CStr::from_ptr(state).to_bytes() == b"57014";
                return false;
            }
        }
        true
    }

    fn finished(&mut self) {
        let now = self.now.take();
        if std::mem::take(&mut self.failed) {
            self.unwiped |= matches!(now, Some(InFlight::Running(Part::Wipe)));
            // A prepared statement given up for another is still closed: the session has let its
            // name go, and may prepare it again.
            self.todo.retain(|next| matches!(next, Todo::Close(_)));
            if self.opened {
                self.opened = false;
                self.todo.push_back(Todo::Send(Want::plain(Part::Rollback, c"ROLLBACK")));
            }
        } else {
            match now {
                Some(InFlight::Preparing(want, name)) => {
                    let text = want.text.clone().into_owned();
                    let dropped = self.session.prepared().add(text, want.types[..].into(), name);
                    self.todo.push_front(Todo::Send(want));
                    self.todo.extend(dropped.map(Todo::Close));
                }
                Some(InFlight::Running(Part::Begin)) => self.opened = true,
                Some(InFlight::Running(Part::Commit)) => self.opened = false,
                _ => {}
            }
        }
        if std::mem::take(&mut self.forget) && !self.session.prepared().is_empty() {
            self.session.prepared().clear();
            self.todo.push_back(Todo::Send(Want::plain(Part::Upkeep, c"DEALLOCATE ALL")));
        }
    }

    /// Ends the run, whatever it has come to, and says what its connection is fit for. Waits for a
    /// cancel request still on its way (`Stop::over`).
    pub fn end(&mut self) -> After {
        if let Some(after) = self.after {
            return after;
        }
        let asked = self.stop.asked().is_some() && !self.refused;
        let clear = self.stop.over();
        let finished = self.refused || (self.now.is_none() && self.todo.is_empty());
        // A cancel the statement did not end by may still reach the server, and would stop the
        // connection's next statement.
        let spent = !asked || self.cancelled;
        let keep = clear && finished && spent && self.lost.is_none() && !self.stuck && !self.unwiped;
        if keep && self.wipes {
            self.session.wipe();
        }
        let after = if keep && !self.session.discarded() { After::Keep } else { After::Discard };
        if after == After::Discard {
            self.session.discard();
            // The server may still run what was sent, whatever has been asked of it so far.
            if let (Some(_), None, Some(key)) = (&self.now, self.lost, self.session.key()) {
                if let Err(e) = abandoned::end(key, self.socket()) {
                    eprintln!("provisa: a statement given up on may still run on its server: {e}");
                }
            }
        }
        self.after = Some(after);
        self.session.end();
        after
    }
}

impl Drop for Run {
    fn drop(&mut self) {
        self.end();
    }
}

/// Runs to the next turn that needs its caller, blocking the calling thread: at `until`, or when
/// the run's `Stop` is cancelled, the server is asked to end the statement, which then has `GRACE`.
/// `tick` is called between two waits.
pub fn drive(run: &mut Run, until: Option<Instant>, tick: &mut dyn FnMut(&Stop)) -> Turn {
    loop {
        let what = match run.advance() {
            Turn::Wait(what) => what,
            turn => return turn,
        };
        let now = Instant::now();
        let ends = match run.stop.asked() {
            Some((_, at)) if now >= at + GRACE => return Turn::Stopped,
            Some((_, at)) => Some(at + GRACE),
            None if until.is_some_and(|at| now >= at) => {
                run.stop.cancel(Cancelled::Deadline);
                continue;
            }
            None => until,
        };
        let timeout = ends.map_or(SLICE, |at| SLICE.min(at - now));
        match socket::wait(run.socket(), what, timeout) {
            Ok(ready) if ready.read => run.readable(),
            Ok(ready) if ready.write => {}
            Ok(_) => tick(&run.stop),
            Err(_) => run.lost = Some("waiting on the socket"),
        }
    }
}

/// One statement in flight on one connection, whose result this component owns: a `Run` for a
/// caller with no Python. Dropped unfinished, it leaves the connection `After::Discard`.
pub struct Exchange {
    run: Run,
    result: Option<RawResult>,
    /// The rows that have just arrived, of a statement read in chunks.
    rows: Option<RawResult>,
    failure: Option<ServerError>,
}

impl Exchange {
    /// `session` has begun this exchange (`Session::begin`).
    pub fn new(session: Arc<Session>, stop: Stop, statement: &Statement, values: Values) -> Self {
        let (text, types) = (CString::from(&*statement.text), statement.types.clone());
        let mut run = Run::new(session, stop, text, types, values, statement.zone.as_deref(), statement.result);
        run.wipes = true;
        Self { run, result: None, rows: None, failure: None }
    }

    /// Takes the results of the wipe `session`'s last borrower had sent, if there are any, blocking
    /// the calling thread: for a connection that goes to another than a run of this crate's.
    pub fn settle(session: &Arc<Session>) {
        if !session.begin() {
            return;
        }
        if !session.wiping() {
            return session.end();
        }
        let mut run = Run::new(
            session.clone(),
            Stop::new(),
            CString::default(),
            Arc::new([]),
            Values::default(),
            None,
            Format::Text,
        );
        run.todo.clear();
        let settling = Self { run, result: None, rows: None, failure: None };
        // One that could not be wiped is discarded, which its session says.
        let _ = settling.block(Some(Instant::now() + SETTLES));
    }

    /// `Run::in_chunks`: each result of rows is a `Step::Rows`.
    pub fn in_chunks(mut self, rows: c_int) -> Self {
        self.run = self.run.in_chunks(rows);
        self
    }

    /// The socket an event loop waits on.
    pub fn socket(&self) -> i64 {
        self.run.socket()
    }

    /// The socket has something to read: called before the next `step`.
    pub fn readable(&mut self) {
        self.run.readable();
    }

    /// Does what can be done without blocking.
    pub fn step(&mut self) -> Step {
        loop {
            let turn = self.run.advance();
            if let Some(step) = self.turned(turn) {
                return step;
            }
        }
    }

    /// What the connection is fit for now that the exchange has ended.
    pub fn after(&mut self) -> After {
        self.run.end()
    }

    /// Runs to the end, blocking the calling thread (`drive`). Not for one read in chunks.
    pub fn block(mut self, until: Option<Instant>) -> (Result<RawResult, Failure>, After) {
        loop {
            let turn = drive(&mut self.run, until, &mut |_| {});
            if let Some(step) = self.turned(turn) {
                let answer = match step {
                    Step::Done(result) => Ok(result),
                    Step::Failed(failure) => Err(failure),
                    Step::Wait(_) => unreachable!("drive waits"),
                    Step::Rows(_) => unreachable!("its result is whole"),
                };
                return (answer, self.run.end());
            }
        }
    }

    /// None when there is more to do at once.
    fn turned(&mut self, turn: Turn) -> Option<Step> {
        let stopped = |run: &Run| match run.stop.asked() {
            Some((Cancelled::ClientGone, _)) => Failure::ClientGone,
            _ => Failure::Deadline,
        };
        if self.failure.is_none() {
            self.failure = self.run.refusal();
        }
        match turn {
            Turn::Wait(wait) => Some(Step::Wait(wait)),
            Turn::Answer => {
                self.take();
                self.rows.take().map(Step::Rows)
            }
            Turn::Stopped => Some(Step::Failed(stopped(&self.run))),
            Turn::Ended | Turn::Lost(_) if self.run.cancelled && self.run.stop.asked().is_some() => {
                Some(Step::Failed(stopped(&self.run)))
            }
            Turn::Ended | Turn::Lost(_) if self.failure.is_some() => {
                Some(Step::Failed(Failure::Server(self.failure.take()?)))
            }
            Turn::Ended => Some(match self.result.take() {
                Some(result) => Step::Done(result),
                None => Step::Failed(Failure::Lost("the statement gave no result".into())),
            }),
            Turn::Lost(step) => {
                // SAFETY: the connection's own message, read before anything else changes it.
                let said = unsafe { text((self.run.pq().error_message)(self.run.conn())) };
                Some(Step::Failed(Failure::Lost(format!("{step} failed: {said}").into())))
            }
        }
    }

    fn take(&mut self) {
        let (pq, conn) = (self.run.pq(), self.run.conn());
        // SAFETY: `Turn::Answer`: libpq has the next result, or the statement's end.
        unsafe {
            let Some(result) = NonNull::new((pq.get_result)(conn)) else {
                self.run.took(None);
                return;
            };
            let raw = RawResult::new(result, pq.clear);
            let answering = self.run.answering();
            let ok = self.run.took(Some(raw.as_ptr()));
            if !ok && self.failure.is_none() {
                self.failure = Some(server_error(pq, raw.as_ptr()));
            } else if ok && self.run.is_rows(raw.as_ptr()) {
                self.rows = Some(raw);
            } else if ok && answering && self.result.is_none() {
                self.result = Some(raw);
            }
        }
    }
}

/// # Safety
/// `p` is a C string or NULL.
unsafe fn text(p: *const c_char) -> Box<str> {
    if p.is_null() {
        return "".into();
    }
    CStr::from_ptr(p).to_string_lossy().into()
}

/// Every diagnostic field libpq keeps of an error (`PG_DIAG_*`).
const FIELDS: &[u8] = b"SVCMDHPpqWsctdnFLR";

/// # Safety
/// `result` is a live `PGresult` of `pq`.
unsafe fn server_error(pq: &Libpq, result: *const c_void) -> ServerError {
    let field = |code: u8| {
        let p = (pq.result_error_field)(result, c_int::from(code));
        (!p.is_null()).then(|| text(p))
    };
    ServerError {
        sqlstate: field(SQLSTATE as u8).unwrap_or_default(),
        message: text((pq.result_error_message)(result)),
        fields: FIELDS
            .iter()
            .filter(|c| c_int::from(**c) != SQLSTATE)
            .filter_map(|c| field(*c).map(|v| (*c, v)))
            .collect(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::libpq::{unloaded, Opaque};
    use crate::{Conn, Facts};
    use std::sync::atomic::{AtomicUsize, Ordering};

    static SENT: AtomicUsize = AtomicUsize::new(0);

    unsafe extern "C" fn send_query(_conn: Opaque, _text: *const c_char) -> c_int {
        SENT.fetch_add(1, Ordering::SeqCst);
        1
    }
    unsafe extern "C" fn nothing_left(_conn: Opaque) -> c_int {
        0
    }
    unsafe extern "C" fn no_key(_conn: Opaque) -> Opaque {
        ptr::null_mut()
    }
    unsafe extern "C" fn free_cancel(_key: Opaque) {}

    /// The cancel found the session between BEGIN and the statement, and ended neither.
    #[test]
    fn nothing_of_the_callers_is_sent_once_the_run_was_told_to_end() {
        let pq: &'static Libpq = Box::leak(Box::new(Libpq {
            send_query,
            flush: nothing_left,
            is_busy: nothing_left,
            get_cancel: no_key,
            free_cancel,
            ..unloaded()
        }));
        let facts = Facts { pool: "p".into(), raw_readable: true, zone: None, prepares: false };
        let session = Arc::new(Session::new(pq, Conn(NonNull::dangling()), Arc::new(facts), 1, None));
        assert!(session.begin());
        let stop = Stop::new();
        let (text, types) = (c"SELECT 1".to_owned(), Arc::new([]));
        let (values, zone) = (Values::default(), Some("UTC"));
        let mut run = Run::new(session.clone(), stop.clone(), text, types, values, zone, Format::Text);
        assert_eq!(run.advance(), Turn::Answer);
        // SAFETY: no result is passed.
        unsafe { run.took(None) };
        stop.cancel(Cancelled::Deadline);
        assert_eq!(run.advance(), Turn::Stopped);
        assert_eq!(SENT.load(Ordering::SeqCst), 1);
        assert_eq!(run.end(), After::Discard);
        assert!(session.discarded());
    }

    /// What the format test's libpq was last asked: 0 simple, 1 with values, 2 prepared; and the
    /// result format, where one was asked.
    static ASKED: AtomicUsize = AtomicUsize::new(usize::MAX);
    static RESULT_FORMAT: AtomicUsize = AtomicUsize::new(usize::MAX);

    unsafe extern "C" fn simple(_conn: Opaque, _text: *const c_char) -> c_int {
        ASKED.store(0, Ordering::SeqCst);
        RESULT_FORMAT.store(usize::MAX, Ordering::SeqCst);
        1
    }

    unsafe extern "C" fn send_query_params(
        _conn: Opaque,
        _text: *const c_char,
        _n: c_int,
        _types: *const u32,
        _cells: *const *const c_char,
        _lengths: *const c_int,
        _formats: *const c_int,
        result: c_int,
    ) -> c_int {
        ASKED.store(1, Ordering::SeqCst);
        RESULT_FORMAT.store(result as usize, Ordering::SeqCst);
        1
    }

    unsafe extern "C" fn send_prepare(
        _conn: Opaque,
        _name: *const c_char,
        _text: *const c_char,
        _n: c_int,
        _types: *const u32,
    ) -> c_int {
        1
    }

    unsafe extern "C" fn send_query_prepared(
        _conn: Opaque,
        _name: *const c_char,
        _n: c_int,
        _cells: *const *const c_char,
        _lengths: *const c_int,
        _formats: *const c_int,
        result: c_int,
    ) -> c_int {
        ASKED.store(2, Ordering::SeqCst);
        RESULT_FORMAT.store(result as usize, Ordering::SeqCst);
        1
    }

    /// REQ-2404: a statement's result is asked for in its `Format` (pgwire-adapter-design.md,
    /// section 5, "Formats"), sent whole or prepared, with values or none: the simple protocol,
    /// whose result is always text, sends only a statement asked for in text.
    #[test]
    fn the_statement_asks_for_its_result_in_its_format() {
        let pq: &'static Libpq = Box::leak(Box::new(Libpq {
            send_query: simple,
            send_query_params,
            send_prepare,
            send_query_prepared,
            flush: nothing_left,
            is_busy: nothing_left,
            get_cancel: no_key,
            free_cancel,
            ..unloaded()
        }));
        let cases = [
            // (prepares, values, format, what is sent, its result format)
            (false, 1, Format::Binary, 1, 1),
            (false, 1, Format::Text, 1, 0),
            (false, 0, Format::Binary, 1, 1),
            (false, 0, Format::Text, 0, usize::MAX),
            (true, 1, Format::Binary, 2, 1),
            (true, 1, Format::Text, 2, 0),
            (true, 0, Format::Binary, 2, 1),
        ];
        for (prepares, n, format, asked, code) in cases {
            let facts = Facts { pool: "p".into(), raw_readable: true, zone: None, prepares };
            let session = Arc::new(Session::new(pq, Conn(NonNull::dangling()), Arc::new(facts), 1, None));
            assert!(session.begin());
            let mut values = Values::with_capacity(n);
            let types: Arc<[u32]> = if n == 1 {
                values.push(Some(b"7"), false);
                Arc::new([23])
            } else {
                Arc::new([])
            };
            let text = c"SELECT 7".to_owned();
            let mut run = Run::new(session.clone(), Stop::new(), text, types, values, None, format);
            assert_eq!(run.advance(), Turn::Answer);
            if prepares {
                // The preparation's end: the statement is sent next, by its name.
                // SAFETY: no result is passed.
                unsafe { run.took(None) };
                assert_eq!(run.advance(), Turn::Answer);
            }
            let said = (ASKED.load(Ordering::SeqCst), RESULT_FORMAT.load(Ordering::SeqCst));
            assert_eq!(said, (asked, code), "prepares {prepares}, {n} values, {format:?}");
            // SAFETY: no result is passed.
            unsafe { run.took(None) };
            assert_eq!(run.advance(), Turn::Ended);
            assert_eq!(run.end(), After::Keep);
        }
    }

    /// What the wipe's libpq was sent, in order, and the status of the next result it gives.
    static LOG: std::sync::Mutex<Vec<String>> = std::sync::Mutex::new(Vec::new());
    static REFUSES: AtomicUsize = AtomicUsize::new(0);
    static LEFT: AtomicUsize = AtomicUsize::new(0);

    unsafe extern "C" fn logged(_conn: Opaque, text: *const c_char) -> c_int {
        LOG.lock().unwrap().push(CStr::from_ptr(text).to_str().unwrap().into());
        LEFT.store(1, Ordering::SeqCst); // one result, then the statement's end
        1
    }
    unsafe extern "C" fn arrived(_conn: Opaque) -> c_int {
        1
    }
    unsafe extern "C" fn one_result(_conn: Opaque) -> Opaque {
        match LEFT.swap(0, Ordering::SeqCst) {
            0 => ptr::null_mut(),
            _ => NonNull::<u8>::dangling().as_ptr().cast(),
        }
    }
    unsafe extern "C" fn answers(_result: *const c_void) -> c_int {
        const REFUSED: c_int = 7; // PGRES_FATAL_ERROR
        if REFUSES.load(Ordering::SeqCst) == 1 { REFUSED } else { status::TUPLES_OK }
    }
    unsafe extern "C" fn no_field(_result: *const c_void, _code: c_int) -> *const c_char {
        ptr::null()
    }
    unsafe extern "C" fn no_message(_result: *const c_void) -> *const c_char {
        c"refused".as_ptr()
    }
    unsafe extern "C" fn cleared(_result: Opaque) {}
    unsafe extern "C" fn no_socket(_conn: *const c_void) -> c_int {
        -1
    }

    /// REQ-2404: what a statement leaves on a lent connection is undone as it is given back, and
    /// nothing is sent there before that is known to be done.
    #[test]
    fn a_connection_is_wiped_between_two_borrowers() {
        let pq: &'static Libpq = Box::leak(Box::new(Libpq {
            send_query: logged,
            flush: nothing_left,
            is_busy: nothing_left,
            consume_input: arrived,
            get_result: one_result,
            result_status: answers,
            result_error_field: no_field,
            result_error_message: no_message,
            clear: cleared,
            socket: no_socket,
            get_cancel: no_key,
            free_cancel,
            ..unloaded()
        }));
        let facts = Facts { pool: "p".into(), raw_readable: true, zone: None, prepares: false };
        let wipe = Some(c"RESET ALL".to_owned());
        let session = Arc::new(Session::new(pq, Conn(NonNull::dangling()), Arc::new(facts), 1, wipe));
        let statement = Statement { text: c"SELECT 1".into(), types: Arc::new([]), zone: None, result: Format::Text };
        let asked = |stop: Stop| {
            assert!(session.begin());
            Exchange::new(session.clone(), stop, &statement, Values::default())
        };
        let log = || std::mem::take(&mut *LOG.lock().unwrap());

        let (answer, after) = asked(Stop::new()).block(None);
        assert!(answer.is_ok() && after == After::Keep);
        assert_eq!(log(), ["SELECT 1", "RESET ALL"]);

        // A run told to end before it sent anything leaves the wipe to the next one, once.
        let stop = Stop::new();
        stop.cancel(Cancelled::Deadline);
        let (answer, after) = asked(stop).block(None);
        assert!(answer.is_err() && after == After::Keep && session.wiping());
        assert!(log().is_empty());

        // One of several runs of a borrower's (the Python driver's) wipes nothing.
        assert!(session.begin());
        let (text, types) = (c"BEGIN".to_owned(), Arc::new([]));
        let mut run = Run::new(session.clone(), Stop::new(), text, types, Values::default(), None, Format::Text);
        while run.advance() == Turn::Answer {
            // SAFETY: a result of this test's libpq, or none.
            unsafe {
                let result = one_result(ptr::null_mut());
                run.took((!result.is_null()).then_some(result.cast_const()));
            }
        }
        assert_eq!((run.end(), session.wiping()), (After::Keep, false));
        assert_eq!(log(), ["BEGIN"]);
        session.wipe();
        assert_eq!(log(), ["RESET ALL"]);

        // Its results are taken where the connection leaves the lender.
        Exchange::settle(&session);
        assert!(!session.wiping() && !session.discarded() && session.begin());
        session.end();

        // Refused: the statement is never sent, and the connection is closed.
        session.wipe();
        log();
        REFUSES.store(1, Ordering::SeqCst);
        let (answer, after) = asked(Stop::new()).block(None);
        assert!(matches!(answer, Err(Failure::Server(_))), "{answer:?}");
        assert!(after == After::Discard && session.discarded() && log().is_empty());
    }
}
