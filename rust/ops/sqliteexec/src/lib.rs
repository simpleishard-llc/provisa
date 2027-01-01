// REQ-2444: a SQLite file read by the compiled adapter (docs/arch/compiled-operations.md, "SQLite
// execute"). `File` holds the file's connections, at most so many, each read-only; `Lent` is one of
// them, for one statement; `Reading` is a statement under way, read a page at a time.
//
// THIS IS A SECOND SQLITE IN THE PROCESS: Python's sqlite3 module links its own. SQLite's locks are
// the process's, not the connection's, so neither copy sees the other's, and closing a file drops
// every lock the process has on it (sqlite.org/howtocorrupt.html, 2.2). So while Python writes a
// file (`File::pause`), no connection here reads it, opens it or closes it. A file in WAL mode is
// not read here at all: its -wal and -shm files are kept in step by locks a second copy breaks.

use std::fmt;
use std::path::PathBuf;
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use rusqlite::types::{Assign, ValueRef};
use rusqlite::{CachedStatement, Connection, OpenFlags, Rows, ToSql};

#[cfg(feature = "python")]
pub mod python;

/// The steps of a statement between two looks at whether it is to go on.
const STEPS: i32 = 1000;
/// SQLite's primary result code for a failure with no code of its own (SQLITE_ERROR).
const ERROR: i32 = 1;
/// SQLite's result code for a statement ended by its progress handler (SQLITE_INTERRUPT).
const INTERRUPT: i32 = 9;
/// Its codes for a file that is damaged (SQLITE_CORRUPT) and one that is no database (SQLITE_NOTADB).
const DAMAGED: [i32; 2] = [11, 26];

/// One value of a row, by its own storage class: SQLite's columns have none.
#[derive(Clone, Debug, PartialEq)]
pub enum Cell {
    Null,
    Int(i64),
    Float(f64),
    Text(Vec<u8>),
    Blob(Vec<u8>),
}

/// A value bound to a statement.
#[derive(Clone, PartialEq)]
pub enum Param {
    Null,
    Int(i64),
    Float(f64),
    Text(Box<str>),
    Blob(Box<[u8]>),
}

impl fmt::Debug for Param {
    /// The kind alone: a bound value is never shown.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Null => "Null",
            Self::Int(_) => "Int(..)",
            Self::Float(_) => "Float(..)",
            Self::Text(_) => "Text(..)",
            Self::Blob(_) => "Blob(..)",
        })
    }
}

impl ToSql for Param {
    fn to_sql(&self, to: Assign<'_>) -> rusqlite::Result<()> {
        match self {
            Self::Null => ValueRef::Null,
            Self::Int(n) => ValueRef::Integer(*n),
            Self::Float(x) => ValueRef::Real(*x),
            Self::Text(text) => ValueRef::Text(text.as_bytes()),
            Self::Blob(bytes) => ValueRef::Blob(bytes),
        }
        .to_sql(to)
    }
}

/// Why a statement gave no more rows: SQLite's primary result code and its message.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Failure {
    pub code: i32,
    pub said: String,
}

impl Failure {
    /// Whether the statement was ended by what `Reading::begin` was given.
    pub fn ended(&self) -> bool {
        self.code == INTERRUPT
    }
}

impl fmt::Display for Failure {
    /// As Python's sqlite3 module names it.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let class = if DAMAGED.contains(&self.code) { "DatabaseError" } else { "OperationalError" };
        write!(f, "(sqlite3.{class}) {}", self.said)
    }
}

impl From<rusqlite::Error> for Failure {
    fn from(error: rusqlite::Error) -> Self {
        match error {
            rusqlite::Error::SqliteFailure(e, Some(said)) => Self { code: e.extended_code.get() & 0xff, said },
            rusqlite::Error::SqlInputError { error, msg, .. } => Self { code: error.extended_code.get() & 0xff, said: msg },
            other => Self {
                code: other.sqlite_error().map_or(ERROR, |e| e.extended_code.get() & 0xff),
                said: other.to_string(),
            },
        }
    }
}

#[derive(Default)]
struct State {
    /// The connection given back last is lent first.
    idle: Vec<Connection>,
    lent: usize,
    /// How many writers hold the file.
    pauses: usize,
    closed: bool,
}

/// One file's connections.
pub struct File {
    path: PathBuf,
    /// The most connections lent at once.
    most: usize,
    state: Mutex<State>,
    /// None is lent.
    returned: Condvar,
}

impl File {
    /// `path`: absolute, so SQLite takes it as a path and never as a `file:` URI. `most`: the
    /// connections open at once.
    pub fn new(path: PathBuf, most: usize) -> Result<Self, Failure> {
        if !path.is_absolute() || most == 0 {
            return Err(Failure { code: ERROR, said: format!("not a file read by {most} connections: {path:?}") });
        }
        Ok(Self { path, most, state: Mutex::default(), returned: Condvar::new() })
    }

    fn held(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub fn closed(&self) -> bool {
        self.held().closed
    }

    /// Whether it lends nothing now: closed, or let go for a writer.
    pub fn away(&self) -> bool {
        let state = self.held();
        state.closed || state.pauses > 0
    }

    /// A connection; None while a writer holds the file, once it is closed, and while as many as
    /// may be are lent.
    pub fn lend(self: &Arc<Self>) -> Option<Result<Lent, Failure>> {
        let idle = {
            let mut state = self.held();
            if state.closed || state.pauses > 0 || state.lent >= self.most {
                return None;
            }
            state.lent += 1;
            state.idle.pop()
        };
        // Counted as lent before it is opened: a writer waits for this too.
        let mut lent = Lent { file: self.clone(), connection: idle, keep: false };
        if lent.connection.is_none() {
            match self.opened() {
                Ok(connection) => lent.connection = Some(connection),
                Err(failure) => return Some(Err(failure)),
            }
        }
        Some(Ok(lent))
    }

    fn opened(&self) -> Result<Connection, Failure> {
        let connection =
            Connection::open_with_flags(&self.path, OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX)?;
        // A file another process is writing is not waited for here: Python waits, as it does today.
        connection.busy_timeout(Duration::ZERO)?;
        Ok(connection)
    }

    /// Whether SQLite takes `sql`, a read written with `$1` to `$count`: how many columns it gives.
    /// None when no connection is lent.
    pub fn check(self: &Arc<Self>, sql: &str, count: usize) -> Option<Result<usize, Failure>> {
        let mut lent = match self.lend()? {
            Ok(lent) => lent,
            Err(failure) => return Some(Err(failure)),
        };
        let checked = lent.checked(sql, count);
        lent.keep = checked.is_ok();
        Some(checked)
    }

    /// Lets the file go for a writer: lends no more, and once every statement under way has ended
    /// closes each connection (`let_go`), until `resume`.
    pub fn pause(&self) {
        self.held().pauses += 1;
    }

    /// Whether every connection is closed, waiting at most `wait` for those lent.
    pub fn let_go(&self, wait: Duration) -> bool {
        let state = self.held();
        let (mut state, _) =
            self.returned.wait_timeout_while(state, wait, |s| s.lent > 0).unwrap_or_else(PoisonError::into_inner);
        if state.lent > 0 {
            return false;
        }
        state.idle.clear();
        true
    }

    /// The writer that paused it has ended.
    pub fn resume(&self) {
        let mut state = self.held();
        state.pauses = state.pauses.checked_sub(1).expect("a file is resumed once for each pause");
    }

    /// Lends nothing more. A connection still lent closes as it comes back.
    pub fn close(&self) {
        let mut state = self.held();
        state.closed = true;
        state.idle.clear();
    }

    /// The connections lent, and those open and idle.
    pub fn counts(&self) -> (usize, usize) {
        let state = self.held();
        (state.lent, state.idle.len())
    }
}

/// A file's connection for one statement. Dropped, it goes back to the file, open only when its
/// statement was read to its end: any other is closed.
pub struct Lent {
    file: Arc<File>,
    connection: Option<Connection>,
    keep: bool,
}

impl Lent {
    fn connection(&self) -> &Connection {
        self.connection.as_ref().expect("a lent connection is open until it is given back")
    }

    fn checked(&self, sql: &str, count: usize) -> Result<usize, Failure> {
        let statement = self.connection().prepare_cached(sql)?;
        if !statement.readonly() {
            return Err(Failure { code: ERROR, said: "the statement is not a read".into() });
        }
        for at in 1..=statement.parameter_count() {
            let named = statement.parameter_name(at).and_then(|name| name.strip_prefix('$')?.parse::<usize>().ok());
            if !named.is_some_and(|n| (1..=count).contains(&n)) {
                return Err(Failure { code: ERROR, said: format!("its placeholder {at} is not one of its {count} values") });
            }
        }
        self.no_wal()?;
        Ok(statement.column_count())
    }

    /// Once a statement is prepared or read, whose mode the file is in is known.
    fn no_wal(&self) -> Result<(), Failure> {
        let mode: String = self.connection().prepare_cached("PRAGMA journal_mode")?.query_row([], |row| row.get(0))?;
        if mode == "wal" {
            return Err(Failure { code: ERROR, said: "the file is in WAL mode".into() });
        }
        Ok(())
    }

}

impl Drop for Lent {
    fn drop(&mut self) {
        let connection = self.connection.take();
        let mut state = self.file.held();
        if let Some(mut connection) = connection {
            // What ended its statement (`Reading::begin`) goes with it: kept, it would end the
            // next one lent, its own request long over, once SQLite looks at it (`STEPS`).
            let kept = self.keep && !state.closed && state.pauses == 0;
            if kept && connection.progress_handler(0, None::<fn() -> bool>).is_ok() {
                state.idle.push(connection);
            } else {
                drop(connection);
            }
        }
        // After the close: a writer that finds none lent finds none open.
        state.lent -= 1;
        if state.lent == 0 {
            self.file.returned.notify_all();
        }
    }
}

/// A statement under way with the connection it runs on, which any thread may go on with. The file
/// is locked against other processes' writes from its first row to its drop.
pub struct Reading {
    /// None once dropped. It borrows `statement`, which borrows `lent`'s connection.
    rows: Option<Rows<'static>>,
    statement: *mut CachedStatement<'static>,
    lent: *mut Lent,
    width: usize,
    begun: bool,
}

// SAFETY: the connection, its statement and its rows go from thread to thread together, and only
// the one that holds the Reading uses them. SQLite allows it of a connection opened NO_MUTEX.
unsafe impl Send for Reading {}

impl Reading {
    /// `sql` with `values`, `$1` first. It is ended once `over` says so, looked at as it runs.
    pub fn begin(
        mut lent: Lent,
        sql: &str,
        values: &[Param],
        over: impl FnMut() -> bool + Send + 'static,
    ) -> Result<Self, Failure> {
        let connection = lent.connection.as_mut().expect("a lent connection is open until it is given back");
        connection.progress_handler(STEPS, Some(over))?;
        let lent = Box::into_raw(Box::new(lent));
        // SAFETY: `lent` is this Reading's own from here, freed by its drop alone, after what
        // borrows its connection. Made at once, it frees it when what follows fails too.
        let mut reading = Self { rows: None, statement: std::ptr::null_mut(), lent, width: 0, begun: false };
        let connection: &'static Connection = unsafe { &*lent }.connection();
        let mut statement = connection.prepare_cached(sql)?;
        for (n, value) in (1..).zip(values) {
            // `$1` names a value in SQLite, wherever and however often it stands.
            if let Some(at) = statement.parameter_index(&format!("${n}"))? {
                statement.raw_bind_parameter(at, value)?;
            }
        }
        reading.width = statement.column_count();
        reading.statement = Box::into_raw(Box::new(statement));
        // SAFETY: as `lent`'s; `rows` is the statement's one borrow, and is dropped before it.
        reading.rows = Some(unsafe { &mut *reading.statement }.raw_query());
        Ok(reading)
    }

    /// Up to `most` more rows, as each column's cells, and whether they are the last.
    pub fn next(&mut self, most: usize) -> Result<(Vec<Vec<Cell>>, bool), Failure> {
        let page = self.page(most)?;
        if !self.begun {
            self.begun = true;
            // SAFETY: a live `lent`, only read here as `rows` only reads it.
            unsafe { &*self.lent }.no_wal()?;
        }
        Ok(page)
    }

    fn page(&mut self, most: usize) -> Result<(Vec<Vec<Cell>>, bool), Failure> {
        let mut columns: Vec<Vec<Cell>> = (0..self.width).map(|_| Vec::new()).collect();
        let rows = self.rows.as_mut().expect("held until the drop");
        for _ in 0..most {
            let Some(row) = rows.next()? else { return Ok((columns, true)) };
            for (at, column) in columns.iter_mut().enumerate() {
                let cell = match row.get_ref(at)? {
                    ValueRef::Null => Cell::Null,
                    ValueRef::Integer(n) => Cell::Int(n),
                    ValueRef::Real(x) => Cell::Float(x),
                    ValueRef::Text(text) if std::str::from_utf8(text).is_err() => {
                        // As Python's sqlite3 refuses it.
                        let name = row.as_ref().column_name(at)?;
                        let text = String::from_utf8_lossy(text);
                        let said = format!("Could not decode to UTF-8 column '{name}' with text '{text}'");
                        return Err(Failure { code: ERROR, said });
                    }
                    ValueRef::Text(text) => Cell::Text(text.to_vec()),
                    ValueRef::Blob(bytes) => Cell::Blob(bytes.to_vec()),
                };
                column.push(cell);
            }
        }
        Ok((columns, false))
    }

    /// Its last row was read: its connection is lent again.
    pub fn done(self) {
        // SAFETY: a live `lent`; `keep` is no part of the connection that `rows` borrows.
        unsafe { (*self.lent).keep = true };
    }
}

impl Drop for Reading {
    fn drop(&mut self) {
        self.rows = None;
        // SAFETY: each came from Box::into_raw in `begin` and is freed once, here, after what
        // borrowed it.
        unsafe {
            if !self.statement.is_null() {
                drop(Box::from_raw(self.statement));
            }
            drop(Box::from_raw(self.lent));
        }
    }
}

/// When a statement is to end: at `until`, or once `left` says that nobody waits for it.
pub fn past(until: Instant, left: Arc<std::sync::atomic::AtomicBool>) -> impl FnMut() -> bool + Send + 'static {
    move || left.load(std::sync::atomic::Ordering::Relaxed) || Instant::now() >= until
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};

    static FILES: AtomicUsize = AtomicUsize::new(0);

    /// A database file of the test's own, removed with it.
    struct Written(PathBuf);

    impl Written {
        fn new(sql: &str) -> Self {
            let n = FILES.fetch_add(1, Ordering::Relaxed);
            let path = std::env::temp_dir().join(format!("sqliteexec-{}-{n}.sqlite", std::process::id()));
            let _ = std::fs::remove_file(&path);
            Connection::open(&path).unwrap().execute_batch(sql).unwrap();
            Self(path)
        }

        fn file(&self, most: usize) -> Arc<File> {
            Arc::new(File::new(self.0.clone(), most).unwrap())
        }
    }

    impl Drop for Written {
        fn drop(&mut self) {
            let _ = std::fs::remove_file(&self.0);
        }
    }

    fn lent(file: &Arc<File>) -> Lent {
        file.lend().expect("not away").expect("opened")
    }

    fn all(file: &Arc<File>, sql: &str, values: &[Param]) -> Result<Vec<Vec<Cell>>, Failure> {
        let mut reading = Reading::begin(lent(file), sql, values, || false)?;
        let (columns, last) = reading.next(1000)?;
        assert!(last);
        reading.done();
        Ok(columns)
    }

    /// A statement with its first row read and more to come.
    fn begun(file: &Arc<File>) -> Reading {
        let mut reading = Reading::begin(lent(file), "SELECT id FROM t ORDER BY id", &[], || false).unwrap();
        assert_eq!(reading.next(1).unwrap(), (vec![vec![Cell::Int(1)]], false));
        reading
    }

    const TABLE: &str = "CREATE TABLE t (id INTEGER PRIMARY KEY, a);
        INSERT INTO t VALUES (1, 7), (2, 'x'), (3, 2.5), (4, NULL), (5, x'00ff');";

    #[test]
    fn a_cell_has_its_own_storage_class() {
        let written = Written::new(TABLE);
        let file = written.file(1);
        let rows = all(&file, "SELECT a FROM t ORDER BY id", &[]).unwrap();
        let expected = [
            Cell::Int(7),
            Cell::Text(b"x".to_vec()),
            Cell::Float(2.5),
            Cell::Null,
            Cell::Blob(vec![0, 255]),
        ];
        assert_eq!(rows, [expected]);
    }

    #[test]
    fn a_value_is_bound_by_its_number_wherever_it_stands() {
        let written = Written::new(TABLE);
        let file = written.file(1);
        let sql = "SELECT $2, id FROM t WHERE id = $1 OR id = $1 + 1 ORDER BY id";
        let rows = all(&file, sql, &[Param::Int(2), Param::Text("two".into())]).unwrap();
        let two = Cell::Text(b"two".to_vec());
        assert_eq!(rows, [vec![two.clone(), two], vec![Cell::Int(2), Cell::Int(3)]]);
    }

    #[test]
    fn a_connection_keeps_nothing_of_the_statement_before() {
        let written = Written::new(TABLE);
        let file = written.file(1);
        let sql = "SELECT id FROM t WHERE id = $1";
        for id in [3, 4] {
            assert_eq!(all(&file, sql, &[Param::Int(id)]).unwrap(), [[Cell::Int(id)]]);
        }
        assert_eq!(file.counts(), (0, 1));
        // No read lock is left on the file.
        Connection::open(&written.0).unwrap().execute_batch("BEGIN EXCLUSIVE; COMMIT").unwrap();
    }

    #[test]
    fn a_statement_it_cannot_run_is_told_before_it_is_kept() {
        let written = Written::new(TABLE);
        let file = written.file(1);
        let check = |sql: &str, count| file.check(sql, count).expect("not away");
        assert_eq!(check("SELECT id, a FROM t WHERE id = $1", 1), Ok(2));
        assert!(check("SELECT nothing_here(a) FROM t", 0).unwrap_err().said.contains("nothing_here"));
        assert!(check("SELECT a FROM t WHERE id = $2", 1).unwrap_err().said.contains("placeholder"));
        assert!(check("SELECT a FROM t WHERE id = :p1", 1).unwrap_err().said.contains("placeholder"));
        assert!(check("DELETE FROM t", 0).unwrap_err().said.contains("not a read"));
    }

    #[test]
    fn a_connection_writes_nothing_and_no_file_is_made() {
        let written = Written::new(TABLE);
        let failure = all(&written.file(1), "DELETE FROM t", &[]).unwrap_err();
        assert_eq!(failure.code, 8); // SQLITE_READONLY
        let gone = std::env::temp_dir().join(format!("sqliteexec-{}-none.sqlite", std::process::id()));
        let file = Arc::new(File::new(gone.clone(), 1).unwrap());
        assert!(file.lend().expect("not away").is_err());
        assert!(!gone.exists());
        assert_eq!(file.counts(), (0, 0));
        assert!(File::new("relative.sqlite".into(), 1).is_err());
    }

    const ENDLESS: &str = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n";

    #[test]
    fn a_statement_ends_at_its_time_and_when_nobody_waits_for_it() {
        let written = Written::new(TABLE);
        let file = written.file(1);
        let left = Arc::new(AtomicBool::new(false));
        let ended = |until, left: &Arc<AtomicBool>| {
            let mut reading = Reading::begin(lent(&file), ENDLESS, &[], past(until, left.clone())).unwrap();
            reading.next(1).unwrap_err().ended()
        };
        let started = Instant::now();
        assert!(ended(started + Duration::from_millis(100), &left));
        assert!(started.elapsed() < Duration::from_secs(5));
        left.store(true, Ordering::Relaxed);
        assert!(ended(started + Duration::from_secs(600), &left));
        assert_eq!(file.counts(), (0, 0));
        assert!(started.elapsed() < Duration::from_secs(10));
    }

    #[test]
    fn a_connection_lent_again_is_not_ended_by_what_ended_the_statement_before() {
        let written = Written::new(TABLE);
        let file = written.file(1);
        let left = Arc::new(AtomicBool::new(false));
        let until = Instant::now() + Duration::from_secs(600);
        let mut reading = Reading::begin(lent(&file), "SELECT id FROM t", &[], past(until, left.clone())).unwrap();
        assert!(reading.next(10).unwrap().1);
        reading.done();
        assert_eq!(file.counts(), (0, 1));
        // Its request has ended: nobody waits for that statement now.
        left.store(true, Ordering::Relaxed);
        // SQLite looks at whether to go on once each STEPS steps of a statement, counted over all
        // its runs: a statement the connection keeps, run often enough, is looked at.
        for _ in 0..STEPS {
            assert_eq!(file.check("SELECT a FROM t WHERE id = $1", 1).expect("not away"), Ok(1));
        }
        assert_eq!(file.counts(), (0, 1));
    }

    #[test]
    fn a_writer_waits_for_the_reads_under_way_and_finds_no_connection_open() {
        let written = Written::new(TABLE);
        let file = written.file(2);
        let reading = begun(&file);
        all(&file, "SELECT 1", &[]).unwrap();
        assert_eq!(file.counts(), (1, 1));
        file.pause();
        assert!(file.away() && !file.closed());
        assert!(file.lend().is_none(), "lent while a writer waits");
        assert!(!file.let_go(Duration::from_millis(20)), "a read is under way");
        reading.done();
        assert!(file.let_go(Duration::ZERO));
        assert_eq!(file.counts(), (0, 0));
        // Two writers: read again once both have ended.
        file.pause();
        file.resume();
        assert!(file.away());
        file.resume();
        assert!(all(&file, "SELECT 1", &[]).is_ok());
    }

    #[test]
    fn a_statement_is_read_a_page_at_a_time_from_any_thread() {
        let written = Written::new(TABLE);
        let file = written.file(1);
        let mut reading = begun(&file);
        assert!(file.lend().is_none(), "as many as may be are lent");
        let (page, mut reading) = std::thread::spawn(move || (reading.next(2).unwrap(), reading)).join().unwrap();
        assert_eq!(page, (vec![vec![Cell::Int(2), Cell::Int(3)]], false));
        // Another connection does not write the file while it is read.
        let writer = Connection::open(&written.0).unwrap();
        writer.busy_timeout(Duration::ZERO).unwrap();
        assert!(writer.execute_batch("DELETE FROM t").is_err());
        assert_eq!(reading.next(10).unwrap(), (vec![vec![Cell::Int(4), Cell::Int(5)]], true));
        reading.done();
        assert_eq!(file.counts(), (0, 1));
        writer.execute_batch("DELETE FROM t").unwrap();
        assert_eq!(all(&file, "SELECT count(*) FROM t", &[]).unwrap(), [[Cell::Int(0)]]);
    }

    #[test]
    fn a_file_in_wal_mode_is_not_read() {
        let written = Written::new(TABLE);
        let file = written.file(1);
        all(&file, "SELECT 1 FROM t", &[]).unwrap();
        // Its mode is changed while a connection is open on it.
        let other = Connection::open(&written.0).unwrap();
        other.execute_batch("PRAGMA journal_mode = wal; INSERT INTO t VALUES (6, 6)").unwrap();
        assert_eq!(all(&file, "SELECT id FROM t", &[]).unwrap_err().said, "the file is in WAL mode");
        assert_eq!(file.check("SELECT id FROM t", 0).unwrap().unwrap_err().said, "the file is in WAL mode");
        drop(other);
        for end in ["-wal", "-shm"] {
            let _ = std::fs::remove_file(format!("{}{end}", written.0.display()));
        }
    }

    #[test]
    fn a_closed_file_lends_nothing_and_closes_what_comes_back() {
        let written = Written::new(TABLE);
        let file = written.file(1);
        let reading = begun(&file);
        file.close();
        assert!(file.closed() && file.lend().is_none());
        reading.done();
        assert_eq!(file.counts(), (0, 0));
    }

    #[test]
    fn a_file_another_process_holds_is_not_waited_for() {
        let written = Written::new(TABLE);
        let file = written.file(1);
        let holder = Connection::open(&written.0).unwrap();
        holder.execute_batch("BEGIN EXCLUSIVE").unwrap();
        let started = Instant::now();
        let failure = all(&file, "SELECT id FROM t", &[]).unwrap_err();
        assert_eq!((failure.code, failure.to_string().as_str()), (5, "(sqlite3.OperationalError) database is locked"));
        assert!(started.elapsed() < Duration::from_secs(1));
    }

    #[test]
    fn text_that_is_no_utf_8_is_refused_as_python_refuses_it() {
        let written = Written::new("CREATE TABLE t (a); INSERT INTO t VALUES (CAST(x'61ff' AS TEXT));");
        let failure = all(&written.file(1), "SELECT a FROM t", &[]).unwrap_err();
        assert!(failure.said.starts_with("Could not decode to UTF-8 column 'a' with text 'a"), "{failure}");
        std::fs::write(&written.0, [b'x'; 4096]).unwrap();
        let failure = all(&written.file(1), "SELECT a FROM t", &[]).unwrap_err();
        assert_eq!(failure.to_string(), "(sqlite3.DatabaseError) file is not a database");
    }

    #[test]
    fn a_bound_value_is_never_shown() {
        assert_eq!(format!("{:?}", [Param::Text("secret".into()), Param::Int(42)]), "[Text(..), Int(..)]");
    }
}
