// REQ-2444: a kept statement of a SQLite source, read from its file by the adapter's own driver
// (ops_sqliteexec) on the shared pool, a page of rows a job, so a client that reads slowly holds no
// thread. Its rows are given to the request as those of a run on other threads are (`Started`).
//
// The pool is for short jobs (REQ-2445): a statement that has not given its first page within
// `BRIEF` is ended and is Python's from then on, for as long as the read is kept.
//
// What it cannot read it says nothing of, or refuses in SQLite's words: with nothing of the answer
// sent, the request is Python's either way (`Stopped::short`), which reads the file itself.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use ops_bind::{Bound, Value};
use ops_pgexec::Cancelled;
use ops_sqliteexec::{past, File, Param, Reading};
use tokio::runtime::Handle;
use tokio::sync::mpsc::error::TrySendError;
use tokio::sync::mpsc::{self, Sender, WeakSender};

use super::source::{Asking, Cancel, Part, Ready, Rows, Started, Statements};

/// The longest a statement holds a thread of the pool before its first page.
const BRIEF: Duration = Duration::from_millis(500);

/// The statements of one kept read of a file, each written with `$1`, `$2` ... for its values.
pub struct FileStatements {
    file: Arc<File>,
    /// Whether one was once too slow for the pool.
    slow: Arc<AtomicBool>,
}

impl FileStatements {
    pub fn new(file: Arc<File>) -> Self {
        Self { file, slow: Arc::default() }
    }
}

/// A value as SQLite holds it; None for one it has no class for, which Python binds or refuses.
pub fn param(value: Value) -> Option<Param> {
    Some(match value {
        Value::Null => Param::Null,
        Value::Bool(b) => Param::Int(b.into()),
        Value::Int(n) => Param::Int(n),
        Value::Float(x) => Param::Float(x),
        Value::Text(text) => Param::Text(text),
        Value::Bytes(bytes) => Param::Blob(bytes),
        Value::Number(_) | Value::Decimal(_) | Value::List(_) | Value::Json(_) => return None,
    })
}

impl Statements for FileStatements {
    fn ready(self: Arc<Self>, bound: Bound) -> Option<Ready> {
        let values = bound.values.into_iter().map(param).collect::<Option<Vec<_>>>()?;
        let sql = bound.text;
        Some(Box::new(move |Asking { until, rows, .. }| Some(self.start(sql, values, until, rows as usize)?.reading())))
    }

    fn closed(&self) -> bool {
        self.file.closed()
    }
}

impl FileStatements {
    /// `sql` asked for, `most` rows at a time, to end by `until`. None when it is Python's.
    fn start(&self, sql: Arc<str>, values: Vec<Param>, until: Instant, most: usize) -> Option<Started> {
        if self.file.away() || self.slow.load(Ordering::Relaxed) {
            return None;
        }
        let (parts, given) = mpsc::channel(1);
        let asked = Asked { left: Arc::default(), taken: Arc::default(), parts: parts.downgrade() };
        let run = Run { parts, until, left: asked.left.clone(), slow: self.slow.clone(), loop_: Handle::current() };
        let (file, taken) = (self.file.clone(), asked.taken.clone());
        let begin = move || {
            if std::mem::replace(&mut *taken.lock().unwrap_or_else(PoisonError::into_inner), true) {
                return;
            }
            if run.left.load(Ordering::Relaxed) {
                return;
            }
            let Some(Ok(lent)) = file.lend() else { return };
            let paged = Arc::new(AtomicBool::new(false));
            let over = {
                let (paged, brief) = (paged.clone(), Instant::now() + BRIEF);
                let mut past = past(until, run.left.clone());
                move || past() || (!paged.load(Ordering::Relaxed) && Instant::now() >= brief)
            };
            match Reading::begin(lent, &sql, &values, over) {
                Ok(reading) => Page { reading, most, paged }.read(run),
                Err(failure) => run.failed(failure),
            }
        };
        ops_runtime::submit(begin).ok()?;
        Some(Started { parts: given, run: Box::new(asked), taken_by: until })
    }
}

/// The request's hold on its run: dropped, or told to end it, nothing more is read.
struct Asked {
    left: Arc<AtomicBool>,
    /// Whether a thread of the pool has it, or never will.
    taken: Arc<Mutex<bool>>,
    parts: WeakSender<Part>,
}

impl Cancel for Asked {
    fn cancel(&self, _why: Cancelled) {
        self.left.store(true, Ordering::Relaxed);
    }

    /// Its time passed with no thread free to take it.
    fn untaken(&self) -> bool {
        let mut taken = self.taken.lock().unwrap_or_else(PoisonError::into_inner);
        if *taken {
            return false;
        }
        *taken = true;
        self.parts.upgrade().is_some_and(|parts| parts.try_send(Part::Deadline).is_ok())
    }

    /// Its statement looks for it as it runs, and each page before it is read.
    fn lets_go(&self) -> bool {
        true
    }
}

impl Drop for Asked {
    fn drop(&mut self) {
        self.left.store(true, Ordering::Relaxed);
    }
}

/// What a run needs beside its statement.
struct Run {
    parts: Sender<Part>,
    until: Instant,
    left: Arc<AtomicBool>,
    slow: Arc<AtomicBool>,
    /// The request's own event loop, which waits for a client that reads slowly.
    loop_: Handle,
}

impl Run {
    /// Gives the request `part`, then runs `next` on the pool, once the part before was taken.
    fn give(self, part: Part, next: Option<Page>) {
        match self.parts.try_send(part) {
            Ok(()) => self.go_on(next),
            Err(TrySendError::Full(part)) => {
                self.loop_.clone().spawn(async move {
                    if self.parts.send(part).await.is_ok() {
                        self.go_on(next);
                    }
                });
            }
            Err(TrySendError::Closed(_)) => {}
        }
    }

    fn go_on(self, next: Option<Page>) {
        if let Some(page) = next {
            // Not queued, the parts end without a word.
            let _ = ops_runtime::submit(move || page.read(self));
        }
    }

    fn failed(self, failure: ops_sqliteexec::Failure) {
        if !failure.ended() {
            return self.give(Part::File(failure), None);
        }
        if Instant::now() >= self.until {
            return self.give(Part::Deadline, None);
        }
        if !self.left.load(Ordering::Relaxed) {
            // Too slow for the pool. Unsaid, it is Python's.
            self.slow.store(true, Ordering::Relaxed);
        }
    }
}

/// A statement whose next page is to be read.
struct Page {
    reading: Reading,
    most: usize,
    /// Whether its first page was read.
    paged: Arc<AtomicBool>,
}

impl Page {
    /// The file is let go before the request hears the end, whatever it is: the next statement is
    /// lent its connection.
    fn read(mut self, run: Run) {
        if run.left.load(Ordering::Relaxed) {
            return drop(self.reading);
        }
        if Instant::now() >= run.until {
            drop(self.reading);
            return run.give(Part::Deadline, None);
        }
        let (columns, last) = match self.reading.next(self.most) {
            Ok(page) => page,
            Err(failure) => {
                drop(self.reading);
                return run.failed(failure);
            }
        };
        self.paged.store(true, Ordering::Relaxed);
        if !last {
            return run.give(Part::Rows(Rows::Cells(columns)), Some(self));
        }
        self.reading.done();
        run.give(Part::Last(Rows::Cells(columns)), None);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;
    use std::pin::pin;
    use std::task::{Context, Wake, Waker};
    use std::time::Duration;

    use ops_sqliteexec::Cell;

    use crate::core::source::{Run as Kept, Source, Stopped};
    use crate::core::{Client, Encoder, Frame, Limits, Out, Said, Unwritten, Why, Writing};

    /// Each row's first cell in brackets, a page of two at a time.
    struct Brackets;

    impl Encoder for Brackets {
        fn rows_at_a_time(&self) -> i32 {
            2
        }

        fn open(&self, zone: Option<&str>) -> Box<dyn Writing> {
            assert!(zone.is_none(), "a file has no session");
            Box::new(Written(0))
        }

        fn is_list(&self) -> bool {
            true
        }
    }

    struct Written(u64);

    impl Writing for Written {
        fn push(&mut self, rows: Rows, out: &mut Vec<u8>) -> Result<(), Unwritten> {
            let Rows::Cells(columns) = rows else { panic!("a file gives cells") };
            for cell in &columns[0] {
                match cell {
                    Cell::Int(n) => out.extend(format!("[{n}]").bytes()),
                    Cell::Null => return Err(Unwritten::Refused("null".into())),
                    _ => return Err(Unwritten::Python),
                }
                self.0 += 1;
            }
            Ok(())
        }

        fn finish(&mut self, out: &mut Vec<u8>) -> Result<Said, Unwritten> {
            out.push(b'.');
            Ok(Said { rows: self.0, warnings: Vec::new(), joined: Vec::new() })
        }

        fn is_long(&self, _rows: &Rows) -> bool {
            false
        }

        fn ends_long(&self) -> bool {
            false
        }
    }

    struct Bare;

    impl Frame for Bare {
        fn head(&self, _out: &mut Vec<u8>) {}
        fn part(&self, text: &[u8], out: &mut Vec<u8>) {
            out.extend_from_slice(text);
        }
        fn end(&self, _out: &mut Vec<u8>) {}
    }

    struct Stays;

    impl Client for Stays {
        async fn left(&mut self) {
            std::future::pending::<()>().await;
        }

        async fn send(&mut self, _bytes: &[u8]) -> bool {
            true
        }
    }

    /// `sql` answered as a request's statement is, with how many rows were written and given.
    async fn answer(file: &Arc<File>, sql: &str, values: Vec<Value>) -> Result<(String, u64, u64), Stopped> {
        let run = Kept { statements: Arc::new(FileStatements::new(file.clone())), encoder: Arc::new(Brackets) };
        let ready = run.statements.clone().ready(Bound { text: sql.into(), values }).expect("bound");
        let until = Instant::now() + Duration::from_secs(600);
        let stopping = pin!(std::future::pending::<()>());
        let mut limits = Limits { until, client: &mut Stays, stopping, over: false };
        let mut out = Out::new(Bare);
        let (said, read) = Source::new(65_536, false).statement(&run, ready, None, &mut limits, &mut out).await?;
        Ok((String::from_utf8(out.rest()).unwrap(), said.rows, read))
    }

    /// An empty database of the test's own, read by `most` connections.
    fn file(name: &str, most: usize) -> (PathBuf, Arc<File>) {
        let path = std::env::temp_dir().join(format!("adapter-file-{}-{name}.sqlite", std::process::id()));
        std::fs::write(&path, b"").unwrap();
        let file = Arc::new(File::new(path.clone(), most).unwrap());
        (path, file)
    }

    const FIVE: &str = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < $1) SELECT i FROM n";
    const ENDLESS: &str = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n";

    fn start(file: &Arc<File>, sql: &str, values: Vec<Value>, seconds: f64) -> Option<Started> {
        begin(&FileStatements::new(file.clone()), sql, values, Instant::now() + Duration::from_secs_f64(seconds))
    }

    fn begin(statements: &FileStatements, sql: &str, values: Vec<Value>, until: Instant) -> Option<Started> {
        let values = values.into_iter().map(param).collect::<Option<Vec<_>>>()?;
        statements.start(sql.into(), values, until, 2)
    }

    /// Each part, a page as its first column in brackets and how many rows it holds.
    async fn all(mut started: Started) -> Vec<String> {
        let page = |rows: Rows| {
            let count = rows.count();
            let Rows::Cells(columns) = rows else { panic!("a file gives cells") };
            let cells = columns[0].iter().map(|cell| match cell {
                Cell::Int(n) => format!("[{n}]"),
                _ => panic!("not an integer"),
            });
            format!("{} {count}", cells.collect::<String>())
        };
        let mut said = Vec::new();
        while let Some(part) = started.parts.recv().await {
            said.push(match part {
                Part::Rows(rows) => page(rows),
                Part::Last(rows) => format!("{}.", page(rows)),
                Part::Deadline => "deadline".into(),
                Part::File(failure) => failure.to_string(),
                _ => panic!("a file gives no such part"),
            });
        }
        said
    }

    /// Waits until nothing of `file` is lent.
    async fn let_go(file: &File) {
        let started = Instant::now();
        while file.counts().0 > 0 {
            assert!(started.elapsed() < Duration::from_secs(10), "its connection was not given back");
            tokio::time::sleep(Duration::from_millis(2)).await;
        }
    }

    #[tokio::test]
    async fn a_statement_is_given_a_page_at_a_time_and_its_connection_is_lent_again() {
        let (path, file) = file("pages", 1);
        for _ in 0..3 {
            let started = start(&file, FIVE, vec![Value::Int(5)], 10.0).expect("started");
            assert_eq!(all(started).await, ["[1][2] 2", "[3][4] 2", "[5] 1."]);
            assert_eq!(file.counts(), (0, 1));
            let answered = answer(&file, FIVE, vec![Value::Int(5)]).await.ok().expect("answered");
            assert_eq!(answered, ("[1][2][3][4][5].".into(), 5, 5));
            assert_eq!(file.counts(), (0, 1));
        }
        std::fs::remove_file(path).unwrap();
    }

    #[tokio::test]
    async fn a_statement_ends_at_its_time_and_when_its_request_leaves() {
        let (path, file) = file("ends", 2);
        assert_eq!(all(start(&file, ENDLESS, vec![], 0.1).expect("started")).await, ["deadline"]);
        drop(start(&file, ENDLESS, vec![], 600.0).expect("started"));
        let_go(&file).await;
        // One its client reads no more of, with pages to come.
        let mut started = start(&file, FIVE, vec![Value::Int(1000)], 600.0).expect("started");
        assert!(matches!(started.parts.recv().await, Some(Part::Rows(_))));
        drop(started);
        let_go(&file).await;
        std::fs::remove_file(path).unwrap();
    }

    #[tokio::test]
    async fn a_statement_too_slow_for_the_pool_is_pythons_from_then_on() {
        let (path, file) = file("slow", 1);
        let read = FileStatements::new(file.clone());
        let until = Instant::now() + Duration::from_secs(600);
        let none: [&str; 0] = [];
        assert_eq!(all(begin(&read, ENDLESS, vec![], until).expect("started")).await, none);
        assert!(until - Instant::now() > Duration::from_secs(500));
        assert!(begin(&read, ENDLESS, vec![], until).is_none());
        // Another statement of the file is read as before, however long its client takes.
        let mut started = start(&file, FIVE, vec![Value::Int(100_000)], 600.0).expect("started");
        assert!(started.parts.recv().await.is_some());
        tokio::time::sleep(BRIEF + Duration::from_millis(100)).await;
        let pages = all(started).await;
        assert_eq!(pages[pages.len() - 2..], ["[99999][100000] 2", " 0."]);
        std::fs::remove_file(path).unwrap();
    }

    #[tokio::test]
    async fn what_it_does_not_read_is_pythons() {
        let (path, file) = file("pythons", 1);
        let none: [&str; 0] = [];
        let stopped = answer(&file, "SELECT 'text'", vec![]).await.err();
        assert!(matches!(stopped, Some(Stopped::Python(Why::Rows))));
        let stopped = answer(&file, "SELECT NULL", vec![]).await.err();
        assert!(matches!(stopped, Some(Stopped::Refused(said)) if said == "null"));
        let said = all(start(&file, "SELECT a FROM gone", vec![], 10.0).expect("started")).await;
        assert_eq!(said, ["(sqlite3.OperationalError) no such table: gone"]);
        for unheld in [Value::Decimal("1.5".into()), Value::Number("9".into()), Value::List(vec![]), Value::Json("{}".into())] {
            // Said as it is bound, before any statement of its request is begun.
            let bound = Bound { text: FIVE.into(), values: vec![unheld] };
            assert!(Arc::new(FileStatements::new(file.clone())).ready(bound).is_none());
        }
        // As many as may be are lent; then a writer has the file.
        let held = file.lend().expect("lent").expect("opened");
        assert_eq!(all(start(&file, "SELECT 1", vec![], 10.0).expect("started")).await, none);
        drop(held);
        file.pause();
        assert!(start(&file, "SELECT 1", vec![], 10.0).is_none());
        file.resume();
        assert_eq!(all(start(&file, "SELECT 1", vec![], 10.0).expect("started")).await, ["[1] 1."]);
        std::fs::remove_file(path).unwrap();
    }

    #[tokio::test]
    async fn a_file_whose_rows_are_refused_part_way_is_let_go_before_its_request_hears() {
        let (path, file) = file("refused", 1);
        let sql = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT CASE WHEN i < 4 THEN i END FROM n";
        for _ in 0..20 {
            assert!(matches!(answer(&file, sql, vec![]).await.err(), Some(Stopped::Refused(_))));
            assert_eq!(file.counts().0, 0, "the next statement is lent its connection");
        }
        std::fs::remove_file(path).unwrap();
    }

    /// Notes how many connections of the file are lent as its request is woken.
    struct Woken {
        file: Arc<File>,
        lent: Mutex<Option<usize>>,
    }

    impl Wake for Woken {
        fn wake(self: Arc<Self>) {
            self.lent.lock().unwrap().get_or_insert(self.file.counts().0);
        }
    }

    #[tokio::test]
    async fn the_file_is_let_go_before_its_request_hears_the_end() {
        let (path, file) = file("let-go", 1);
        let later = Instant::now() + Duration::from_secs(600);
        for (sql, until, left) in [
            ("SELECT 1", later, false),
            ("SELECT NULL", later, false),
            ("SELECT 'text'", later, false),
            ("SELECT abs(-9223372036854775807 - 1)", later, false),
            ("SELECT 1", Instant::now(), false),
            ("SELECT 1", later, true),
        ] {
            let lent = file.lend().expect("lent").expect("opened");
            let page = Page {
                reading: Reading::begin(lent, sql, &[], || false).expect("begun"),
                most: 2,
                paged: Arc::default(),
            };
            let (parts, mut given) = mpsc::channel(1);
            let left = Arc::new(AtomicBool::new(left));
            let woken = Arc::new(Woken { file: file.clone(), lent: Mutex::default() });
            let waker = Waker::from(woken.clone());
            assert!(given.poll_recv(&mut Context::from_waker(&waker)).is_pending());
            page.read(Run { parts, until, left, slow: Arc::default(), loop_: Handle::current() });
            assert_eq!(*woken.lent.lock().unwrap(), Some(0), "{sql}");
        }
        std::fs::remove_file(path).unwrap();
    }

    #[tokio::test]
    async fn a_run_no_thread_took_in_its_time_is_told_so() {
        let (parts, mut given) = mpsc::channel(1);
        let asked = Asked { left: Arc::default(), taken: Arc::default(), parts: parts.downgrade() };
        assert!(asked.untaken());
        assert!(matches!(given.recv().await, Some(Part::Deadline)));
        assert!(!asked.untaken(), "told once");
    }
}
