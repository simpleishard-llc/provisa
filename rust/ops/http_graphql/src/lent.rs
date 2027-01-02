// A Bolt connection's socket, lent by the thread Python gives the connection for as long as its
// messages are answered here (docs/arch/bolt-adapter-design.md, section 9).
//
// Python signs the client in, resolves the databases it may read and keeps the reads. Between two
// messages it lends the socket: the thread stays in `Lent::serve`, without the GIL, until a message
// comes that only Python answers. That message is given back as the client sent it, with where the
// session stands, and Python goes on from there.
//
// What is answered here is the plain case: BEGIN, COMMIT, ROLLBACK, RESET, TELEMETRY, a RUN with a
// kept read, and the PULLs and the DISCARD of its one open answer. Before each RUN and each PULL
// what the session was lent under is looked at again (`Terms`); nothing here decides what has
// changed: whatever is not as it was is Python's.

use std::any::Any;
use std::borrow::Cow;
use std::hash::{BuildHasher, Hasher, RandomState};
use std::io::{ErrorKind, Read as _, Write as _};
use std::mem;
use std::net::TcpStream;
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use ops_pgexec::Cancelled;
use ops_token::{Moment, Planes, UnixSeconds, Watch};
use packstream_encoder::pack;

use crate::bolt::{Asked, Grants, Packed, Registers, Words};
use crate::core::run::cut_off;
use crate::core::{Answering, Short, Stop, Stopped, Taken, Why};
use crate::front::{Adapter, Live, RunSeen};

/// The most records written before their client takes them.
const RECORDS: u64 = 1024;
/// The most bytes read from the socket at a time.
const READ: usize = 16 * 1024;
/// The most held of a message that is not whole. Python reads the rest of a longer one.
const MOST_PART: usize = 64 * 1024;

const RUN: [u8; 2] = [0xB3, 0x10];
const PULL: [u8; 2] = [0xB1, 0x3F];
const DISCARD: [u8; 2] = [0xB1, 0x2F];
const BEGIN: [u8; 2] = [0xB1, 0x11];
const TELEMETRY: [u8; 2] = [0xB1, 0x54];
const COMMIT: [u8; 2] = [0xB0, 0x12];
const ROLLBACK: [u8; 2] = [0xB0, 0x13];
const RESET: [u8; 2] = [0xB0, 0x0F];
const SUCCESS: u8 = 0x70;

/// The access stamps a session signed in under, and where this worker reads them.
pub struct Access {
    pub watch: Arc<Watch>,
    pub planes: Arc<Planes>,
    pub grants: ops_token::Grants,
}

/// What a session was lent its socket under. All of it was so when Python last looked.
pub struct Terms {
    /// The number of the model its databases were resolved under (`Adapter::under`).
    pub under: u64,
    /// None for a session no control plane says anything of.
    pub access: Option<Access>,
    /// When the first of what it rests on ends: its credential, a grant, an entry of its lists.
    pub ends: Option<UnixSeconds>,
    /// Until when an outside directory's last answer holds.
    pub asked_until: Option<Instant>,
}

impl Terms {
    /// Whether nothing of it has changed, as far as this worker can say.
    fn hold(&self, adapter: &Adapter) -> bool {
        if adapter.number() != self.under || self.asked_until.is_some_and(|until| Instant::now() >= until) {
            return false;
        }
        let now = Moment::now();
        // A clock before 1970 says nothing.
        let Ok(wall) = now.wall.duration_since(UNIX_EPOCH) else { return false };
        let mut at = UnixSeconds::try_from(wall.as_secs()).unwrap_or(UnixSeconds::MAX);
        if let Some(access) = &self.access {
            let Some(reading) = access.watch.current(&access.planes, now) else { return false };
            if reading.grants != access.grants {
                return false;
            }
            // By whichever clock is later, as Python judges an end.
            at = at.max(reading.at);
        }
        self.ends.is_none_or(|ends| at < ends)
    }
}

/// Where a session stands between two messages.
#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct Talk {
    pub in_tx: bool,
    /// The database its BEGIN named.
    pub begins: Option<Box<str>>,
    /// The number the transaction's next result is given, and its last one's.
    pub next_qid: i64,
    pub last_qid: Option<i64>,
}

/// A RUN's answer, not all given.
pub struct Open<R> {
    pub answer: Answering,
    pub stop: Stop,
    pub facts: Arc<dyn Any + Send + Sync>,
    pub registers: Arc<R>,
    pub begun: Instant,
    /// Its number in its transaction; None outside one.
    pub qid: Option<i64>,
    /// Whether its client was told that it began.
    pub told: bool,
    words: Arc<Words>,
    /// Ends it when the server stops. Held until another holds `stop`.
    pub live: Live,
}

/// What is left to Python beside the messages not read.
pub enum Left<R> {
    /// Nothing: the next message is its to read, or the client is gone.
    Nothing,
    /// A RUN no kept read answered, whole, and why.
    Run(Vec<u8>, Short),
    /// The open answer ended so, in the middle of a PULL.
    Failed { why: Stopped, registers: Arc<R>, begun: Instant, qid: Option<i64> },
}

/// The socket given back.
pub struct Back<R> {
    /// What was read of the socket and not answered.
    pub unread: Vec<u8>,
    /// What was answered and not sent: to be sent before anything else is.
    pub unsent: Vec<u8>,
    pub talk: Talk,
    pub open: Option<Open<R>>,
    pub left: Left<R>,
}

/// One session's socket, lent.
pub struct Lent<'a, R, N> {
    pub adapter: &'a Arc<Adapter>,
    pub grants: &'a Grants,
    pub terms: Terms,
    /// The version of Bolt its client speaks.
    pub major: u8,
    /// Whose bytes are metered.
    pub org: Arc<str>,
    /// How long a request may take.
    pub timeout: Duration,
    /// Whether each RUN's span or metrics are to be written.
    pub traced: bool,
    /// What registers the nodes of one answer.
    pub registers: N,
    pub talk: Talk,
    pub open: Option<Open<R>>,
    pub sending: Sending<'a>,
}

/// What is to be sent.
pub struct Sending<'a> {
    socket: &'a TcpStream,
    bytes: Vec<u8>,
    /// Whether a write may wait for so long alone.
    limited: bool,
}

/// Why not everything was sent. What was not is still held.
enum Unsent {
    Late,
    /// The client is gone: the next read says so.
    Gone,
}

impl<'a> Sending<'a> {
    pub fn to(socket: &'a TcpStream) -> Self {
        Self { socket, bytes: Vec::new(), limited: false }
    }

    /// Sends all there is, waiting for the client to take it, no longer than `until`.
    fn flush(&mut self, until: Option<Instant>) -> Result<(), Unsent> {
        let mut sent = 0;
        let ended = loop {
            if sent == self.bytes.len() {
                break Ok(());
            }
            let left = until.map(|until| until.saturating_duration_since(Instant::now()));
            if left.is_some_and(|left| left.is_zero()) {
                break Err(Unsent::Late);
            }
            if (left.is_some() || self.limited) && self.socket.set_write_timeout(left).is_err() {
                break Err(Unsent::Gone);
            }
            self.limited = left.is_some();
            match self.socket.write(&self.bytes[sent..]) {
                Ok(0) => break Err(Unsent::Gone),
                Ok(count) => sent += count,
                // Its time is looked at again.
                Err(e) if matches!(e.kind(), ErrorKind::Interrupted | ErrorKind::WouldBlock | ErrorKind::TimedOut) => {}
                Err(_) => break Err(Unsent::Gone),
            }
        };
        self.bytes.drain(..sent);
        ended
    }

    /// Writes wait as long as they did before any answer's time limited one.
    fn unlimited(&mut self) {
        // A socket that takes no setting has lost its client: whoever reads it next is told.
        if self.limited && self.socket.set_write_timeout(None).is_ok() {
            self.limited = false;
        }
    }

    /// A SUCCESS of the `entries` `write` writes. How many bytes it is.
    fn success(&mut self, entries: usize, write: impl FnOnce(&mut Vec<u8>)) -> usize {
        let out = &mut self.bytes;
        let start = pack::frame(out);
        pack::message(out, SUCCESS, 1);
        pack::map(out, entries);
        write(out);
        pack::framed(out, start);
        out.len() - start
    }
}

/// The first message of `from` and how many bytes it takes there; None when it is not whole.
fn message(from: &[u8]) -> Option<(Cow<'_, [u8]>, usize)> {
    let mut whole: Cow<'_, [u8]> = Cow::Borrowed(&[]);
    let mut at = 0;
    loop {
        let size = usize::from(u16::from_be_bytes(from.get(at..at + 2)?.try_into().ok()?));
        at += 2;
        if size == 0 {
            return Some((whole, at));
        }
        let chunk = from.get(at..at + size)?;
        at += size;
        if whole.is_empty() {
            whole = Cow::Borrowed(chunk);
        } else {
            whole.to_mut().extend_from_slice(chunk);
        }
    }
}

/// How many records a PULL or a DISCARD asks for (-1: all), and of which result (-1: the last's).
fn asked_of(fields: &[u8]) -> Option<(i64, i64)> {
    let mut packed = Packed(fields);
    let (mut n, mut qid) = (-1, -1);
    for (name, value) in packed.map()? {
        match name {
            "n" => n = value.int()?,
            "qid" => qid = value.int()?,
            _ => {}
        }
    }
    (packed.0.is_empty() && (n == -1 || n > 0)).then_some((n, qid))
}

/// The database a BEGIN names; None when what it asks is not read here.
fn begun(fields: &[u8]) -> Option<Option<Box<str>>> {
    let mut packed = Packed(fields);
    let mut database = None;
    for (name, value) in packed.map()? {
        if name == "db" {
            database = value.text_or_null()?.map(Into::into);
        } else if !value.legible() {
            return None;
        }
    }
    packed.0.is_empty().then_some(database)
}

/// A unit of work's bookmark: opaque, and new each time.
fn bookmark(out: &mut Vec<u8>) {
    // Each state is seeded anew from the system's own random numbers.
    let random = || RandomState::new().build_hasher().finish();
    pack::text(out, b"bookmark");
    pack::text(out, format!("provisa:{:016x}{:016x}", random(), random()).as_bytes());
}

/// What became of one message.
enum Step<R> {
    Answered,
    /// It is Python's, as it was sent.
    Pythons,
    /// It was taken, and Python goes on with what is left of it.
    Over(Left<R>),
}

impl<R: Registers + 'static, N: Fn() -> Arc<R>> Lent<'_, R, N> {
    /// Answers the messages that come, those `unread` first, until one is Python's. The socket
    /// blocks.
    pub fn serve(mut self, mut unread: Vec<u8>) -> Back<R> {
        let mut at = 0;
        let mut chunk = [0; READ];
        let left = loop {
            let Some((message, size)) = message(&unread[at..]) else {
                unread.drain(..at);
                at = 0;
                if unread.len() > MOST_PART || self.sending.flush(None).is_err() {
                    break Left::Nothing;
                }
                match self.sending.socket.read(&mut chunk) {
                    Ok(count) if count > 0 => unread.extend_from_slice(&chunk[..count]),
                    Err(e) if e.kind() == ErrorKind::Interrupted => {}
                    // Gone: Python reads that too, and ends the session.
                    _ => break Left::Nothing,
                }
                continue;
            };
            match self.step(&message) {
                Step::Answered => at += size,
                Step::Pythons => break Left::Nothing,
                Step::Over(left) => {
                    at += size;
                    break left;
                }
            }
        };
        unread.drain(..at);
        self.sending.unlimited();
        Back { unread, unsent: self.sending.bytes, talk: self.talk, open: self.open, left }
    }

    fn step(&mut self, message: &[u8]) -> Step<R> {
        let Some((head, fields)) = message.split_first_chunk::<2>() else { return Step::Pythons };
        match *head {
            RUN if self.open.is_none() => return self.run(message),
            PULL => return self.pull(fields),
            DISCARD => return self.discard(fields),
            TELEMETRY if Packed(fields).int().is_some() => self.succeed(0, |_| {}),
            BEGIN if self.open.is_none() => {
                let Some(begins) = begun(fields) else { return Step::Pythons };
                self.talk = Talk { in_tx: true, begins, next_qid: 0, last_qid: None };
                self.succeed(0, |_| {});
            }
            COMMIT | ROLLBACK | RESET if self.open.is_none() && fields.is_empty() => {
                self.talk = Talk { next_qid: self.talk.next_qid, ..Talk::default() };
                if *head == COMMIT {
                    self.succeed(1, bookmark);
                } else {
                    self.succeed(0, |_| {});
                }
            }
            _ => return Step::Pythons,
        }
        Step::Answered
    }

    fn succeed(&mut self, entries: usize, write: impl FnOnce(&mut Vec<u8>)) {
        let bytes = self.sending.success(entries, write);
        self.adapter.meter(&self.org, bytes);
    }

    fn run(&mut self, message: &[u8]) -> Step<R> {
        // What was answered before it does not wait for its rows. Its client may be long in taking
        // that: what the session rests on is looked at after.
        if self.sending.flush(None).is_err() {
            return Step::Pythons;
        }
        // Known to a server that stops before it is looked at whether one has.
        let stop = Stop::default();
        let live = Adapter::live(self.adapter, &stop);
        if !self.terms.hold(self.adapter) {
            return Step::Pythons;
        }
        if self.traced && !self.adapter.sees_runs() {
            return Step::Over(Left::Run(message.to_vec(), Short::Python(Why::Traces)));
        }
        let (begun, at) = (Instant::now(), SystemTime::now());
        let registers = (self.registers)();
        let asked = Asked {
            grants: self.grants,
            begins: self.talk.begins.as_deref(),
            major: self.major,
            begun,
            until: begun + self.timeout,
            stop: stop.clone(),
            registers: registers.clone(),
        };
        let answered = match self.adapter.run(message, asked) {
            Ok(answered) => answered,
            Err(short) => return Step::Over(Left::Run(message.to_vec(), short)),
        };
        self.adapter.count_lent();
        let rows = answered.answer.rows();
        let (facts, words) = (answered.facts, answered.words);
        // Which answers wait for their clients on their connections is decided by Python; and what
        // one warns of is its to say.
        let plain = answered.answer.warnings().is_empty() && (rows.is_some() || words.whole);
        let open = self.open.insert(Open {
            answer: answered.answer,
            stop,
            facts,
            registers,
            begun,
            qid: None,
            told: plain,
            words,
            live,
        });
        if !plain {
            return Step::Over(Left::Nothing);
        }
        if rows.is_none() {
            open.answer.read_whole();
        }
        if self.talk.in_tx {
            open.qid = Some(self.talk.next_qid);
            self.talk.last_qid = open.qid;
            self.talk.next_qid += 1;
        }
        if self.traced {
            self.adapter.saw_run(RunSeen { facts: open.facts.clone(), org: self.org.clone(), at, took: begun.elapsed(), rows });
        }
        let (words, qid) = (open.words.clone(), open.qid);
        self.succeed(if qid.is_some() { 3 } else { 2 }, |out| {
            pack::text(out, b"fields");
            out.extend_from_slice(&words.fields);
            pack::text(out, b"t_first");
            pack::int(out, 0);
            if let Some(qid) = qid {
                pack::text(out, b"qid");
                pack::int(out, qid);
            }
        });
        Step::Answered
    }

    /// How many records of the open answer `fields` ask for; None when what they ask is Python's.
    fn asked(&self, fields: &[u8]) -> Option<i64> {
        let (n, qid) = asked_of(fields)?;
        (qid == -1 || self.open.as_ref()?.qid == Some(qid)).then_some(n)
    }

    fn pull(&mut self, fields: &[u8]) -> Step<R> {
        let Some(n) = self.asked(fields) else { return Step::Pythons };
        if !self.terms.hold(self.adapter) {
            return Step::Pythons;
        }
        let Some(mut open) = self.open.take() else { return Step::Pythons };
        let failed = |why, open: (Arc<R>, Instant, Option<i64>)| {
            Step::Over(Left::Failed { why, registers: open.0, begun: open.1, qid: open.2 })
        };
        let of = (open.registers.clone(), open.begun, open.qid);
        let mut wanted = u64::try_from(n).unwrap_or(u64::MAX);
        loop {
            let Taken { bytes, rows, rest, cut } = match open.answer.take(wanted.min(RECORDS)) {
                Ok(taken) => taken,
                Err(why) => return failed(why, of),
            };
            self.adapter.meter(&self.org, bytes.len());
            self.sending.bytes.extend_from_slice(&bytes);
            wanted -= rows;
            let Some(answer) = rest else {
                self.pulled(cut.then_some(&*open.words));
                return Step::Answered;
            };
            open = Open { answer, ..open };
            if wanted == 0 {
                self.open = Some(open);
                self.more();
                return Step::Answered;
            }
            match self.sending.flush(Some(open.begun + self.timeout)) {
                Ok(()) => {}
                Err(Unsent::Late) => {
                    open.answer.expired();
                    return failed(Stopped::Source(cut_off(Cancelled::Deadline)), of);
                }
                Err(Unsent::Gone) => {
                    self.open = Some(open);
                    return Step::Over(Left::Nothing);
                }
            }
        }
    }

    /// A PULL has given what it asked for, and more is left.
    fn more(&mut self) {
        self.succeed(3, |out| summary(out, true));
    }

    /// A PULL has given the last record; `cut`: what is said when the row limit left some out.
    fn pulled(&mut self, cut: Option<&Words>) {
        let notes = cut.map(|words| words.cut.as_deref().expect("only a limit cuts an answer"));
        let commits = !self.talk.in_tx;
        self.succeed(3 + usize::from(notes.is_some()) + usize::from(commits), |out| {
            summary(out, false);
            if let Some(notes) = notes {
                pack::text(out, b"notifications");
                out.extend_from_slice(notes);
            }
            if commits {
                bookmark(out);
            }
        });
    }

    /// The rest of an answer is wanted by nobody. Of some of it, Python says what is left.
    fn discard(&mut self, fields: &[u8]) -> Step<R> {
        if self.open.is_none() || self.asked(fields) != Some(-1) {
            return Step::Pythons;
        }
        // Its record counts what was given.
        drop(mem::take(&mut self.open));
        let commits = !self.talk.in_tx;
        self.succeed(1 + usize::from(commits), |out| {
            pack::text(out, b"has_more");
            pack::boolean(out, false);
            if commits {
                bookmark(out);
            }
        });
        Step::Answered
    }
}

fn summary(out: &mut Vec<u8>, more: bool) {
    pack::text(out, b"has_more");
    pack::boolean(out, more);
    pack::text(out, b"t_last");
    pack::int(out, 0);
    pack::text(out, b"type");
    pack::text(out, b"r");
}

#[cfg(test)]
mod tests;
