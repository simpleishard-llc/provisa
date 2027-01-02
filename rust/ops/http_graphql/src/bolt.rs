// A Bolt RUN answered by a kept read (docs/arch/bolt-adapter-design.md, sections 3 to 6): the
// message as its client packed it, what its session may read by the database it names, and the rows
// written as RECORD messages.
//
// It is called by the thread Python gives each connection, with the GIL let go: by Python, which
// writes the bytes and says SUCCESS and FAILURE, or while the connection's socket is lent
// (lent.rs).

use std::any::Any;
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime};

use encoder_cells::pgraw::PgRead;
use encoder_cells::rows::Kind;
use encoder_cells::shapes::{Held, Holds, Numbers};
use ops_bind::{Inputs, Template, Value};
use ops_pgexec::libpq::libpq;
use ops_pgexec::RawResult;
use ops_plans::{Digest, Digester, Stage};
use ops_token::SessionValue;
use packstream_encoder::pack::Form;
use packstream_encoder::pg;
use encoder_cells::given::Cells;
use packstream_encoder::records::{Records, Unnumbered};

use crate::core::{
    Answering, Call, Caller, Named, Replica, RowEncoder, RowLimit, RowWriting, Rows, Recorder, Short, Statements, Stop, Unwritten,
    Why,
};
use crate::front::{Adapter, Org, Reads, Served};
use crate::sql::session_value;

/// The rows taken from the source at a time. A row whose cells are JSON (a node, a path) has no
/// bound of its own, so few of those are.
const ROWS: i32 = 1024;
const ROWS_WITH_JSON: i32 = 32;

/// What of a RUN's `extra` asks that its rows go elsewhere than to its client (REQ-1194).
const REDIRECTS: &str = "provisa_redirect";

// -- the message ------------------------------------------------------------------------------------

/// PackStream, read where it is. Each part is None when it is not what a client sends.
#[derive(Clone, Copy)]
pub(crate) struct Packed<'m>(pub &'m [u8]);

/// What a value's first bytes say of it.
enum Head {
    Null,
    Bool,
    Int(i64),
    Float(f64),
    /// So many bytes of text follow, or of a byte array.
    Text(usize),
    Bytes(usize),
    /// So many values follow; twice as many of a map.
    List(usize),
    Map(usize),
    /// A tag, then so many values.
    Structure(usize),
}

impl<'m> Packed<'m> {
    fn take(&mut self, count: usize) -> Option<&'m [u8]> {
        let (taken, rest) = self.0.split_at_checked(count)?;
        self.0 = rest;
        Some(taken)
    }

    /// The next `N` bytes as a length.
    fn length<const N: usize>(&mut self) -> Option<usize> {
        let bytes = self.take(N)?;
        Some(bytes.iter().fold(0, |sum, byte| sum << 8 | usize::from(*byte)))
    }

    /// The next `N` bytes as a whole number.
    fn whole<const N: usize>(&mut self) -> Option<i64> {
        let bytes = self.take(N)?;
        let sign = if bytes[0] >= 0x80 { -1 } else { 0 };
        Some(bytes.iter().fold(sign, |sum, byte| sum << 8 | i64::from(*byte)))
    }

    fn head(&mut self) -> Option<Head> {
        let marker = self.take(1)?[0];
        let low = usize::from(marker & 0x0F);
        Some(match marker {
            0x00..=0x7F | 0xF0..=0xFF => Head::Int((marker as i8).into()),
            0x80..=0x8F => Head::Text(low),
            0x90..=0x9F => Head::List(low),
            0xA0..=0xAF => Head::Map(low),
            0xB0..=0xBF => Head::Structure(low),
            0xC0 => Head::Null,
            0xC1 => Head::Float(f64::from_be_bytes(self.take(8)?.try_into().ok()?)),
            0xC2 | 0xC3 => Head::Bool,
            0xC8 => Head::Int(self.whole::<1>()?),
            0xC9 => Head::Int(self.whole::<2>()?),
            0xCA => Head::Int(self.whole::<4>()?),
            0xCB => Head::Int(self.whole::<8>()?),
            0xCC => Head::Bytes(self.length::<1>()?),
            0xCD => Head::Bytes(self.length::<2>()?),
            0xCE => Head::Bytes(self.length::<4>()?),
            0xD0 => Head::Text(self.length::<1>()?),
            0xD1 => Head::Text(self.length::<2>()?),
            0xD2 => Head::Text(self.length::<4>()?),
            0xD4 => Head::List(self.length::<1>()?),
            0xD5 => Head::List(self.length::<2>()?),
            0xD6 => Head::List(self.length::<4>()?),
            0xD8 => Head::Map(self.length::<1>()?),
            0xD9 => Head::Map(self.length::<2>()?),
            0xDA => Head::Map(self.length::<4>()?),
            _ => return None,
        })
    }

    fn text(&mut self) -> Option<&'m str> {
        match self.head()? {
            Head::Text(length) => std::str::from_utf8(self.take(length)?).ok(),
            _ => None,
        }
    }

    /// The next value, whole, as it is packed. However deep it nests, it is read in one loop.
    fn value(&mut self) -> Option<Packed<'m>> {
        let from = self.0;
        let mut left: usize = 1;
        while left > 0 {
            left -= 1;
            left = left.checked_add(match self.head()? {
                Head::Text(length) | Head::Bytes(length) => {
                    self.take(length)?;
                    0
                }
                Head::List(count) => count,
                Head::Map(count) => count.checked_mul(2)?,
                Head::Structure(count) => {
                    self.take(1)?;
                    count
                }
                Head::Null | Head::Bool | Head::Int(_) | Head::Float(_) => 0,
            })?;
        }
        Some(Packed(&from[..from.len() - self.0.len()]))
    }

    /// Whether each text in it, however deep, is UTF-8: Python reads them all.
    pub fn legible(mut self) -> bool {
        while let Some(head) = self.head() {
            let read = match head {
                Head::Text(length) => self.take(length).is_some_and(|text| std::str::from_utf8(text).is_ok()),
                Head::Bytes(length) => self.take(length).is_some(),
                Head::Structure(_) => self.take(1).is_some(),
                // What is in a list or a map comes next.
                _ => true,
            };
            if !read {
                return false;
            }
        }
        self.0.is_empty()
    }

    /// The entries of the map that is next, by name; None when two have one name.
    pub fn map(&mut self) -> Option<Vec<(&'m str, Packed<'m>)>> {
        let Head::Map(count) = self.head()? else { return None };
        // A count the message has no room for is not believed.
        let mut entries = Vec::with_capacity(count.min(self.0.len()));
        for _ in 0..count {
            entries.push((self.text()?, self.value()?));
        }
        entries.sort_unstable_by_key(|(name, _)| *name);
        entries.windows(2).all(|two| two[0].0 != two[1].0).then_some(entries)
    }

    /// It as a whole number, and nothing after it.
    pub fn int(mut self) -> Option<i64> {
        match self.head()? {
            Head::Int(whole) if self.0.is_empty() => Some(whole),
            _ => None,
        }
    }

    /// It as a text, or null (`Some(None)`).
    pub fn text_or_null(mut self) -> Option<Option<&'m str>> {
        match self.head()? {
            Head::Null => Some(None),
            Head::Text(length) => std::str::from_utf8(self.take(length)?).ok().map(Some),
            _ => None,
        }
    }

    /// It as a value the binder takes, and what kind; None for any other, which stays part of what
    /// its read is found by.
    fn bindable(mut self) -> Option<(u8, Value)> {
        match self.head()? {
            // As `Coerce::Int` takes one.
            Head::Int(whole) if i32::try_from(whole).is_ok() => Some((b'i', Value::Int(whole))),
            Head::Float(real) if real.is_finite() => Some((b'f', Value::Float(real))),
            Head::Text(length) => {
                let text = std::str::from_utf8(self.take(length)?).ok()?;
                // PostgreSQL's text holds no NUL.
                (!text.contains('\0')).then(|| (b's', Value::Text(text.into())))
            }
            _ => None,
        }
    }
}

/// A RUN as its client packed it.
pub struct Run<'m> {
    text: &'m str,
    parameters: Vec<(&'m str, Packed<'m>)>,
    /// The database it names: None when it names none, `Some(None)` when it names null.
    database: Option<Option<&'m str>>,
    /// Whether the session's database shows the domains of its operation too.
    ops: bool,
}

impl<'m> Run<'m> {
    /// `message` whole, from its marker; None when what it asks is not read here.
    pub fn of(message: &'m [u8]) -> Option<Self> {
        let mut packed = Packed(message);
        if packed.take(2)? != [0xB3, 0x10] {
            return None;
        }
        let text = packed.text()?;
        let parameters = packed.map()?;
        let mut database = None;
        for (name, mut value) in packed.map()? {
            match name {
                "db" => database = Some(value.text_or_null()?),
                "tx_metadata" if value.0 != [0xC0] => {
                    if value.map()?.iter().any(|(name, _)| name.starts_with(REDIRECTS)) {
                        return None;
                    }
                }
                // Python reads none of the others: a driver's bookmarks, its mode, its time limit.
                _ => {}
            }
        }
        packed.0.is_empty().then_some(Self { text, parameters, database, ops: false })
    }

    /// The names of its parameters whose values the binder takes.
    pub fn bindable(&self) -> Vec<&'m str> {
        self.parameters.iter().filter(|(_, value)| value.bindable().is_some()).map(|(name, _)| *name).collect()
    }

    /// It, as asked of a database that shows the domains of the operation (`ops`) or not.
    pub fn asked(self, ops: bool) -> Self {
        Self { ops, ..self }
    }
}

impl Named for Run<'_> {
    fn stage(&self) -> Stage {
        Stage::Bolt
    }

    /// Its text, and each parameter's name and kind: what is a condition's value given a number may
    /// be a constant given a null, so each has its own.
    fn document(&self) -> Digest {
        let mut digester = Digester::default();
        digester.part(b'q', self.text.as_bytes());
        for (name, value) in &self.parameters {
            digester.part(b'n', name.as_bytes());
            digester.open(value.bindable().map_or(b'=', |(kind, _)| kind), 0);
        }
        digester.finish()
    }

    fn shape(&self, bound: &[Box<str>]) -> Option<Digest> {
        let mut digester = Digester::default();
        for (name, value) in &self.parameters {
            digester.part(b'n', name.as_bytes());
            if bound.iter().any(|b| **b == **name) {
                digester.open(value.bindable()?.0, 0);
            } else {
                digester.part(b'=', value.0);
            }
        }
        Some(digester.finish())
    }

    fn domains(&self) -> Digest {
        let mut digester = Digester::default();
        digester.part(b'o', &[self.ops.into()]);
        digester.finish()
    }
}

// -- what a session may read ------------------------------------------------------------------------

/// What Python resolved a database's name to for one signed-in session.
pub struct Grant {
    pub org: Arc<Org>,
    pub role: Arc<str>,
    /// Whom its records name.
    pub user_id: Arc<str>,
    /// Whose graph session its reads would read.
    pub graph_user: Box<str>,
    pub session: Arc<[(Box<str>, SessionValue)]>,
    pub ops: bool,
}

/// By the name a RUN or its BEGIN gives; None: none, or null.
pub type Grants = HashMap<Option<Box<str>>, Arc<Grant>>;

struct Given<'a, 'm> {
    run: &'a Run<'m>,
    grant: &'a Grant,
    constants: &'a [(Box<str>, Box<str>)],
}

impl Inputs for Given<'_, '_> {
    fn variable(&self, name: &str, path: &[Box<str>]) -> Option<Value> {
        let (_, value) = self.run.parameters.iter().find(|(held, _)| *held == name)?;
        path.is_empty().then(|| value.bindable()).flatten().map(|(_, value)| value)
    }

    fn session(&self, name: &str) -> Option<Box<str>> {
        session_value(&self.grant.session, self.constants, name)
    }
}

// -- a kept read ------------------------------------------------------------------------------------

/// What a session says of each answer of a kept read where Python does not (lent.rs), packed as
/// Python packs it.
pub struct Words {
    /// The names of its columns, a list.
    pub fields: Box<[u8]>,
    /// The notifications of an answer its row limit cut, a list; None when it has no limit.
    pub cut: Option<Box<[u8]>>,
    /// Whether an answer is read whole, whoever else holds a connection.
    pub whole: bool,
}

/// A kept RUN: its one statement, and how its rows are written.
pub struct Read {
    pub template: Template,
    pub statements: Arc<dyn Statements>,
    pub columns: Arc<Columns>,
    /// What Python says of each answer of it: the names its SUCCESS gives, and more.
    pub facts: Arc<dyn Any + Send + Sync>,
    pub words: Arc<Words>,
    pub limit: Option<RowLimit>,
    pub replicas: Vec<Replica>,
    pub recorder: Option<Arc<dyn Recorder>>,
    /// The role's own value of each session variable the statement reads.
    pub constants: Vec<(Box<str>, Box<str>)>,
}

impl Read {
    pub fn closed(&self) -> bool {
        self.columns.pythons.load(Ordering::Relaxed) || self.statements.closed() || self.replicas.iter().any(|replica| replica.facts.retired())
    }
}

/// How a read's rows are written, whatever the version of the client.
pub struct Columns {
    records: Records,
    /// Each column's type, by its oid, and how it is read.
    read: Vec<(u32, Kind)>,
    offsets: bool,
    rows_at_a_time: i32,
    numbers: Arc<Numbers>,
    /// Whether a row since held what only Python writes: the read is no longer kept, for the next
    /// RUN would meet it again.
    pythons: AtomicBool,
}

impl Columns {
    /// `columns`: each one's name and what it holds; `read`: its type and its kind for the reader;
    /// `offsets`: whether an instant is told by its offset (`pg::cells`). None when a value of one is
    /// written by Python alone.
    pub fn new(columns: Vec<(String, Holds)>, read: Vec<(u32, Kind)>, offsets: bool, numbers: Arc<Numbers>) -> Option<Self> {
        let json = columns.iter().any(|(_, holds)| holds.is_json());
        let records = Records::of(columns, None);
        let kinds: Vec<_> = read.iter().map(|(_, kind)| kind.clone()).collect();
        let rows_at_a_time = if json { ROWS_WITH_JSON } else { ROWS };
        records.reads(&kinds).then_some(Self { records, read, offsets, rows_at_a_time, numbers, pythons: AtomicBool::new(false) })
    }

    /// Whether `rows` are of the types the read was kept with.
    fn fits(&self, rows: &RawResult) -> bool {
        let Ok(l) = libpq() else { return false };
        let at = rows.as_ptr();
        // SAFETY: a live PGresult, its columns read within PQnfields.
        unsafe {
            (l.nfields)(at) as usize == self.read.len() && (0..).zip(&self.read).all(|(j, (oid, _))| (l.ftype)(at, j) == *oid)
        }
    }
}

/// Registers the nodes and relationships that have no number yet (REQ-394), of one answer: only
/// Python does. It is called by the thread that asked for the answer.
pub trait Registers: Send + Sync {
    /// One of some rows, to be registered with the others by the next `numbers`.
    fn ask(&self, edge: bool, of: Unnumbered<'_>) -> Result<(), Unwritten>;
    /// The numbers of all that were asked for since the last call: of nodes, and of relationships.
    fn numbers(&self) -> Result<(HashMap<String, i64>, HashMap<String, i64>), Unwritten>;
}

struct Encoder {
    columns: Arc<Columns>,
    form: Form,
    /// The rows its client may have; those after are neither numbered nor written.
    most: Option<u64>,
    registers: Arc<dyn Registers>,
}

impl RowEncoder for Encoder {
    fn rows_at_a_time(&self) -> i32 {
        self.columns.rows_at_a_time
    }

    fn open(&self, zone: Option<&str>) -> Box<dyn RowWriting> {
        Box::new(Writer {
            columns: self.columns.clone(),
            form: self.form,
            left: self.most.unwrap_or(u64::MAX),
            registers: self.registers.clone(),
            zone: zone.map(Into::into),
        })
    }
}

struct Writer {
    columns: Arc<Columns>,
    form: Form,
    left: u64,
    registers: Arc<dyn Registers>,
    zone: Option<Box<str>>,
}

/// The first `rows` of some cells.
struct First<'a, C> {
    of: &'a C,
    rows: usize,
}

impl<C: Cells> Cells for First<'_, C> {
    fn rows(&self) -> usize {
        self.rows
    }

    fn cell(
        &self,
        column: usize,
        row: usize,
    ) -> Result<std::borrow::Cow<'_, encoder_cells::pyval::P<'_>>, encoder_cells::shapes::Unwritten> {
        self.of.cell(column, row)
    }
}

impl RowWriting for Writer {
    fn push(&mut self, rows: Rows, out: &mut Vec<u8>, ends: &mut Vec<usize>) -> Result<(), Unwritten> {
        let written = self.batch(rows, out, ends);
        if matches!(written, Err(Unwritten::Python)) {
            self.columns.pythons.store(true, Ordering::Relaxed);
        }
        written
    }
}

impl Writer {
    fn batch(&mut self, rows: Rows, out: &mut Vec<u8>, ends: &mut Vec<usize>) -> Result<(), Unwritten> {
        let Rows::Pg(rows) = rows else { return Err(Unwritten::Python) };
        if !self.columns.fits(&rows) {
            return Err(Unwritten::Python);
        }
        let kinds = self.columns.read.iter().map(|(_, kind)| kind.clone()).collect();
        let read = PgRead::of(std::iter::once(&*rows), self.zone.as_deref(), kinds).map_err(|_| Unwritten::Python)?;
        for (cells, _arena) in &pg::cells(&read, self.columns.offsets).map_err(|_| Unwritten::Python)? {
            let count = cells.rows();
            let wanted = usize::try_from(self.left).map_or(count, |left| left.min(count));
            self.left -= wanted as u64;
            self.write(&First { of: cells, rows: wanted }, out, ends)?;
            // Of a row past the limit nothing is said but that it came.
            ends.resize(ends.len() + count - wanted, out.len());
        }
        Ok(())
    }

    fn write(&self, rows: &impl Cells, out: &mut Vec<u8>, ends: &mut Vec<usize>) -> Result<(), Unwritten> {
        let Columns { records, numbers, .. } = &*self.columns;
        let python = |_| Unwritten::Python;
        {
            let held = numbers.held();
            let mut unknown = false;
            let known = records.unnumbered(rows, &held, &mut |_, _| {
                unknown = true;
                Err(encoder_cells::shapes::Unwritten::Python)
            });
            if !unknown {
                known.map_err(python)?;
                return records.write(out, ends, rows, &held, self.form).map_err(python);
            }
        }
        // By numbers of these rows' own: what is held may be let go by another thread meanwhile.
        let mut refused = None;
        let none = Held::of(HashMap::new(), HashMap::new());
        let asked = records.unnumbered(rows, &none, &mut |edge, of| {
            self.registers.ask(edge, of).map_err(|why| {
                refused = Some(why);
                encoder_cells::shapes::Unwritten::Python
            })
        });
        if let Some(why) = refused {
            return Err(why);
        }
        asked.map_err(python)?;
        let (nodes, edges) = self.registers.numbers()?;
        numbers.learn(nodes.clone(), edges.clone());
        records.write(out, ends, rows, &Held::of(nodes, edges), self.form).map_err(python)
    }
}

// -- one RUN ----------------------------------------------------------------------------------------

/// What one RUN is asked with, beside its message.
pub struct Asked<'a> {
    pub grants: &'a Grants,
    /// The database its transaction's BEGIN named.
    pub begins: Option<&'a str>,
    /// The version of Bolt its client speaks.
    pub major: u8,
    pub begun: Instant,
    pub until: Instant,
    pub stop: Stop,
    pub registers: Arc<dyn Registers>,
}

/// A RUN answered: what Python says of it, and its rows.
pub struct Answered {
    pub facts: Arc<dyn Any + Send + Sync>,
    pub words: Arc<Words>,
    pub answer: Answering,
}

impl Adapter {
    /// Answers the RUN `message` when a read of it is kept, once its first rows are written. Whatever
    /// is not answered is as if it was never asked: its session is told nothing.
    pub fn run(&self, message: &[u8], asked: Asked<'_>) -> Result<Answered, Short> {
        let answered = self.run_kept(message, asked);
        match &answered {
            Ok(_) => self.count_run(),
            Err(Short::Python(why)) => self.passes.count(*why),
            Err(Short::Failed(..)) => self.passes.count(Why::Failure),
        }
        answered
    }

    fn run_kept(&self, message: &[u8], asked: Asked<'_>) -> Result<Answered, Short> {
        let python = |why| Short::Python(why);
        let run = Run::of(message).ok_or(python(Why::Unread))?;
        let form = Form::of(asked.major).ok_or(python(Why::Unread))?;
        let database = run.database.unwrap_or(asked.begins).map(Into::into);
        let grant = asked.grants.get(&database).ok_or(python(Why::Database))?;
        let run = run.asked(grant.ops);
        let plan = grant.org.look(&run, &grant.role).map_err(python)?;
        let Served { reads: Reads::Bolt(read), sessions, .. } = &plan.served else { return Err(python(Why::NotKept)) };
        if let Some((sessions, schema)) = sessions {
            if !sessions.is_empty(schema, &grant.graph_user, SystemTime::now()) {
                return Err(python(Why::GraphSession));
            }
        }
        // The role's own time limit is kept only where it is the tighter.
        let until = plan.role_limit_ms.map_or(asked.until, |ms| asked.until.min(asked.begun + Duration::from_millis(ms)));
        self.asked(&grant.org.id, &plan.destination.source_id);
        let limit = read.limit.as_ref().map(|limit| limit.rows);
        let caller = Caller {
            org: grant.org.clone(),
            user_id: grant.user_id.clone(),
            role: grant.role.clone(),
            session: grant.session.clone(),
        };
        let encoder = Encoder { columns: read.columns.clone(), form, most: limit, registers: asked.registers };
        let call = Call {
            template: &read.template,
            statements: &read.statements,
            encoder: Arc::new(encoder),
            limit: read.limit.as_ref(),
            replicas: &read.replicas,
            recorder: read.recorder.as_ref(),
            caller: &caller,
            query_text: None,
            begun: asked.begun,
            until,
            stop: asked.stop,
        };
        let answer = call.answer(&Given { run: &run, grant, constants: &read.constants })?.begun();
        Ok(Answered { facts: read.facts.clone(), words: read.words.clone(), answer })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A RUN of `text`, its parameters and its extra as they are packed.
    fn message(text: &str, parameters: &[u8], extra: &[u8]) -> Vec<u8> {
        let text = text.as_bytes();
        [&[0xB3, 0x10, 0xD0, text.len() as u8], text, parameters, extra].concat()
    }

    fn named(parameters: &[u8]) -> (Digest, Option<Digest>) {
        let message = message("MATCH (n) WHERE n.id = $a RETURN n", parameters, b"\xA0");
        let run = Run::of(&message).expect("read");
        (run.document(), run.shape(&["a".into()]))
    }

    #[test]
    fn a_run_is_read_as_its_client_packed_it() {
        let extra = b"\xA3\x82db\x8Cprovisa_dana\x84mode\x81r\x8Btx_metadata\xA1\x83app\x81x";
        let packed = message("RETURN 1", b"\xA2\x81b\x91\xB1D\x05\x81a\x07", extra);
        let run = Run::of(&packed).expect("read");
        assert_eq!((run.text, run.database), ("RETURN 1", Some(Some("provisa_dana"))));
        assert_eq!(run.parameters.iter().map(|(name, value)| (*name, value.0)).collect::<Vec<_>>(), [
            ("a", &b"\x07"[..]),
            ("b", &b"\x91\xB1D\x05"[..]),
        ]);
        assert_eq!(Run::of(&message("RETURN 1", b"\xA0", b"\xA0")).unwrap().database, None);
        assert_eq!(Run::of(&message("RETURN 1", b"\xA0", b"\xA1\x82db\xC0")).unwrap().database, Some(None));
    }

    #[test]
    fn what_is_no_run_or_asks_for_more_is_pythons() {
        let of = |parameters: &[u8], extra: &[u8]| Run::of(&message("RETURN 1", parameters, extra)).is_none();
        assert!(of(b"\xA0", b"\xA1\x8Btx_metadata\xA1\xD0\x10provisa_redirect\xC3"), "its rows go elsewhere");
        assert!(of(b"\xA2\x81a\x01\x81a\x02", b"\xA0"), "one name twice");
        assert!(of(b"\xC0", b"\xA0") && of(b"\xA1\x81a", b""), "no map, and one cut short");
        assert!(of(b"\xA1\x81a\xDA\xFF\xFF\xFF\xFF", b"\xA0"), "a count the message has no room for");
        assert!(of(b"\xA0", b"\xA0\x01"), "more than its fields");
        assert!(Run::of(b"\xB3\x3F\x80\xA0\xA0").is_none(), "another message");
        assert!(Run::of(b"").is_none());
    }

    #[test]
    fn a_bound_value_is_known_by_its_kind_and_any_other_by_itself() {
        // Two whole numbers are one read, however each is packed; a real, a text and a null are others'.
        assert_eq!(named(b"\xA1\x81a\x01"), named(b"\xA1\x81a\xC9\x01\x00"));
        let float = named(b"\xA1\x81a\xC1\x3F\xF0\0\0\0\0\0\0");
        let (text, null) = (named(b"\xA1\x81a\x811"), named(b"\xA1\x81a\xC0"));
        let whole = named(b"\xA1\x81a\x01");
        let documents = [whole.0, float.0, text.0, null.0];
        assert!((0..4).all(|a| (0..a).all(|b| documents[a] != documents[b])));
        // One past 32 bits is not bound: it stays Python's to read, and is kept by its value.
        assert_eq!(named(b"\xA1\x81a\xCB\0\0\0\x01\0\0\0\0").1, None);
        let by_value = |parameters: &[u8]| Run::of(&message("RETURN $a", parameters, b"\xA0")).unwrap().shape(&[]);
        assert_ne!(by_value(b"\xA1\x81a\x01"), by_value(b"\xA1\x81a\x02"));
        assert_ne!(by_value(b"\xA1\x81a\xC2"), by_value(b"\xA1\x81a\x00"));
    }

    #[test]
    fn the_domains_a_database_shows_are_part_of_its_reads_name() {
        let packed = message("RETURN 1", b"\xA0", b"\xA0");
        let domains = |ops| Run::of(&packed).unwrap().asked(ops).domains();
        assert_ne!(domains(true), domains(false));
    }

    #[test]
    fn a_value_nested_deep_is_read_in_one_loop() {
        let deep = [&b"\xA1\x81a"[..], &[0x91; 100_000], b"\x01"].concat();
        let packed = message("RETURN 1", &deep, b"\xA0");
        assert_eq!(Run::of(&packed).expect("read").parameters[0].1 .0.len(), 100_001);
    }
}
