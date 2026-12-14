//! One read of one PostgreSQL, sent by `connections` threads, each on its own connection, with the
//! GIL released: from the statement's send to the answer's last byte in memory, with no HTTP.
//!
//! Where the JSON is made is the form:
//!   * `typed`: typed columns, the rows written by the product's encoder (`KeptField`);
//!   * `rows`: one JSON value a root row, joined with commas as they are;
//!   * `whole`: one JSON value, the answer, passed through as it is;
//!   * `fetch`: typed columns that nothing formats: what the read costs without an answer.
//! A read of more rows than one batch comes through a cursor, as the product reads it, and each
//! batch's bytes are given up before the next is fetched.

use std::ffi::{c_void, CString};
use std::hint::black_box;
use std::ptr::NonNull;
use std::sync::{Arc, Barrier};
use std::thread;
use std::time::{Duration, Instant};

use json_encoder::kept::KeptField;
use ops_pgexec::libpq::{prepare, Libpq};
use ops_pgexec::{Conn, Exchange, Facts, RawResult, Session, Statement, Stop, Values};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

const OPEN: &[u8] = b"{\"data\":{\"rows\":";
const CLOSE: &[u8] = b"}}";

enum Form {
    Typed(Arc<KeptField>),
    Rows,
    Whole,
    Fetch,
}

struct Read {
    pq: &'static Libpq,
    form: Form,
    statement: Statement,
    /// More rows than one batch: the cursor's `DECLARE` and `FETCH`.
    cursor: Option<(Statement, Statement)>,
    rows: usize,
    zone: Option<Box<str>>,
}

fn statement(text: &str) -> Result<Statement, String> {
    let text = CString::new(text).map_err(|e| e.to_string())?;
    Ok(Statement { text: text.into(), types: Arc::from([]), zone: None })
}

fn run(session: &Arc<Session>, statement: &Statement) -> Result<RawResult, String> {
    if !session.begin() {
        return Err("the connection is busy".into());
    }
    let exchange = Exchange::new(session.clone(), Stop::new(), statement, Values::with_capacity(0));
    exchange.block(None).0.map_err(|e| e.to_string())
}

/// The bytes one answer has: how many it sends, and how many its rows were on the wire.
#[derive(Clone, Copy, Default)]
struct Sizes {
    answer: u64,
    wire: u64,
    rows: u64,
}

struct Out {
    /// The answer, kept whole only to be compared; else each chunk is given up once written.
    kept: Option<Vec<u8>>,
    sizes: Sizes,
    chunk: Vec<u8>,
}

impl Out {
    fn flush(&mut self) {
        self.sizes.answer += self.chunk.len() as u64;
        if let Some(kept) = &mut self.kept {
            kept.extend_from_slice(&self.chunk);
        }
        black_box(&self.chunk);
        self.chunk.clear();
    }
}

impl Read {
    fn value<'a>(&self, result: &'a RawResult, row: i32) -> &'a [u8] {
        // SAFETY: a live text result of one column; the bytes live as long as it does.
        unsafe {
            let at = (self.pq.getvalue)(result.as_ptr(), row, 0).cast::<u8>();
            std::slice::from_raw_parts(at, (self.pq.getlength)(result.as_ptr(), row, 0) as usize)
        }
    }

    /// The rows' bytes on the wire: each `DataRow` is 7 bytes and 4 a column beside its values.
    fn wire(&self, result: &RawResult) -> u64 {
        let at = result.as_ptr();
        // SAFETY: a live result, read within its rows and columns.
        unsafe {
            let (rows, columns) = ((self.pq.ntuples)(at), (self.pq.nfields)(at));
            (0..rows)
                .map(|i| 7 + (0..columns).map(|j| 4 + (self.pq.getlength)(at, i, j) as u64).sum::<u64>())
                .sum()
        }
    }

    /// One batch's part of the answer's list, `first` when nothing of it is written yet.
    fn write(&self, result: RawResult, first: &mut bool, out: &mut Out) -> Result<(), String> {
        // SAFETY: a live result.
        let rows = unsafe { (self.pq.ntuples)(result.as_ptr()) };
        match &self.form {
            Form::Fetch => {
                black_box(&result);
                return Ok(());
            }
            Form::Whole => {
                if rows != 1 {
                    return Err(format!("the whole answer came as {rows} rows"));
                }
                out.chunk.extend_from_slice(self.value(&result, 0));
                return Ok(());
            }
            Form::Rows => {
                for i in 0..rows {
                    out.chunk.push(if std::mem::take(first) { b'[' } else { b',' });
                    out.chunk.extend_from_slice(self.value(&result, i));
                }
            }
            Form::Typed(field) => {
                let said = field.encode(result, self.zone.as_deref()).ok_or("the encoder refused the result")?;
                let list = &said.body[1..said.body.len() - 1];
                if !list.is_empty() {
                    out.chunk.push(if std::mem::take(first) { b'[' } else { b',' });
                    out.chunk.extend_from_slice(list);
                }
            }
        }
        Ok(())
    }

    fn answer(&self, session: &Arc<Session>, out: &mut Out, count_wire: bool) -> Result<(), String> {
        let mut first = true;
        out.chunk.extend_from_slice(OPEN);
        let mut batch = |result: RawResult, out: &mut Out| {
            if count_wire {
                out.sizes.wire += self.wire(&result);
                // SAFETY: a live result.
                out.sizes.rows += unsafe { (self.pq.ntuples)(result.as_ptr()) } as u64;
            }
            self.write(result, &mut first, out)
        };
        match &self.cursor {
            None => batch(run(session, &self.statement)?, out)?,
            Some((declare, fetch)) => {
                run(session, &statement("BEGIN")?)?;
                run(session, declare)?;
                loop {
                    let result = run(session, fetch)?;
                    // SAFETY: a live result.
                    let got = unsafe { (self.pq.ntuples)(result.as_ptr()) } as usize;
                    if got > 0 {
                        batch(result, out)?;
                        out.flush();
                    }
                    if got < self.rows {
                        break;
                    }
                }
                run(session, &statement("COMMIT")?)?;
            }
        }
        if matches!(self.form, Form::Rows | Form::Typed(_)) {
            out.chunk.extend_from_slice(if first { b"[]" } else { b"]" });
        }
        out.chunk.extend_from_slice(CLOSE);
        out.flush();
        Ok(())
    }
}

fn cpu_seconds() -> f64 {
    let mut at = std::mem::MaybeUninit::<libc::timespec>::uninit();
    // SAFETY: the process CPU clock, written into `at`.
    let at = unsafe {
        assert_eq!(libc::clock_gettime(libc::CLOCK_PROCESS_CPUTIME_ID, at.as_mut_ptr()), 0);
        at.assume_init()
    };
    at.tv_sec as f64 + at.tv_nsec as f64 / 1e9
}

/// The `usage_usec` of a cgroup's `cpu.stat`, in seconds.
fn cgroup_seconds(path: &str) -> Result<f64, String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("{path}: {e}"))?;
    let usec = text.lines().find_map(|l| l.strip_prefix("usage_usec ")).ok_or("no usage_usec")?;
    usec.parse::<f64>().map(|u| u / 1e6).map_err(|e| e.to_string())
}

struct Taken {
    took: Vec<f64>,
    cpu_s: f64,
    database_cpu_s: Option<f64>,
    wall_s: f64,
}

/// A form of one read, ready to be sent on psycopg's connections.
#[pyclass(frozen)]
struct Answerer {
    read: Arc<Read>,
    sessions: Vec<Arc<Session>>,
}

#[pymethods]
impl Answerer {
    /// `connections` are the `PGconn` addresses of open psycopg connections, which the caller
    /// keeps open and uses for nothing else. `columns` and `read` are what `KeptField` takes.
    #[new]
    #[pyo3(signature = (libpq, connections, form, sql, columns, read, *, zone, rows, batch))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        libpq: &str,
        connections: Vec<usize>,
        form: &str,
        sql: &str,
        columns: &Bound<'_, PyAny>,
        read: Vec<(u32, i64)>,
        zone: Option<String>,
        rows: usize,
        batch: usize,
    ) -> PyResult<Self> {
        let pq = prepare(libpq).map_err(PyRuntimeError::new_err)?;
        let form = match form {
            "typed" => Form::Typed(Arc::new(KeptField::new(columns, "rows", None, None, read)?)),
            "rows" => Form::Rows,
            "whole" => Form::Whole,
            "fetch" => Form::Fetch,
            other => return Err(PyValueError::new_err(format!("not a form: {other:?}"))),
        };
        let zone: Option<Box<str>> = zone.map(Into::into);
        let streamed = rows > batch && !matches!(form, Form::Whole);
        let cursor = streamed
            .then(|| {
                let declare = statement(&format!("DECLARE c NO SCROLL CURSOR FOR {sql}"))?;
                Ok::<_, String>((declare, statement(&format!("FETCH FORWARD {batch} FROM c"))?))
            })
            .transpose()
            .map_err(PyValueError::new_err)?;
        let statement = statement(sql).map_err(PyValueError::new_err)?;
        let facts =
            Arc::new(Facts { pool: "bench".into(), raw_readable: true, zone: zone.clone(), prepares: true });
        let sessions = connections
            .into_iter()
            .map(|at| {
                let conn = NonNull::new(at as *mut c_void).ok_or_else(|| PyValueError::new_err("a null PGconn"))?;
                Ok(Arc::new(Session::new(pq, Conn(conn), facts.clone(), 100)))
            })
            .collect::<PyResult<_>>()?;
        Ok(Self { read: Arc::new(Read { pq, form, statement, cursor, rows: batch, zone }), sessions })
    }

    /// The answer, its rows' bytes on the wire and how many rows the database sent.
    fn answer<'py>(&self, py: Python<'py>) -> PyResult<(Bound<'py, PyBytes>, u64, u64)> {
        let mut out = Out { kept: Some(Vec::new()), sizes: Sizes::default(), chunk: Vec::new() };
        let session = self.sessions.first().ok_or_else(|| PyValueError::new_err("no connection"))?;
        py.allow_threads(|| self.read.answer(session, &mut out, true)).map_err(PyRuntimeError::new_err)?;
        Ok((PyBytes::new(py, &out.kept.unwrap_or_default()), out.sizes.wire, out.sizes.rows))
    }

    /// One answer whose chunks are given up as they are written: what it needs in memory.
    fn answer_dropped(&self, py: Python<'_>) -> PyResult<u64> {
        let mut out = Out { kept: None, sizes: Sizes::default(), chunk: Vec::new() };
        let session = self.sessions.first().ok_or_else(|| PyValueError::new_err("no connection"))?;
        py.allow_threads(|| self.read.answer(session, &mut out, false)).map_err(PyRuntimeError::new_err)?;
        Ok(out.sizes.answer)
    }

    /// Every connection sends the read again and again for `warmup_s`, then, together, until
    /// `window_s` has passed and each has at least `least` answers. Gives each answer's
    /// milliseconds, the CPU seconds of this process and of the cgroup whose `cpu.stat` is named
    /// over those answers, and their wall seconds. An answer of other than `expect` bytes stops it.
    #[pyo3(signature = (warmup_s, window_s, least, expect, database_cpu))]
    fn measure(
        &self,
        py: Python<'_>,
        warmup_s: f64,
        window_s: f64,
        least: usize,
        expect: u64,
        database_cpu: Option<String>,
    ) -> PyResult<(Vec<f64>, f64, Option<f64>, f64)> {
        let (warmup, window) = (Duration::from_secs_f64(warmup_s), Duration::from_secs_f64(window_s));
        let taken = py
            .allow_threads(|| self.taken(warmup, window, least, expect, database_cpu.as_deref()))
            .map_err(PyRuntimeError::new_err)?;
        Ok((taken.took, taken.cpu_s, taken.database_cpu_s, taken.wall_s))
    }
}

impl Answerer {
    fn taken(
        &self,
        warmup: Duration,
        window: Duration,
        least: usize,
        expect: u64,
        database_cpu: Option<&str>,
    ) -> Result<Taken, String> {
        let warm = Arc::new(Barrier::new(self.sessions.len() + 1));
        let go = Arc::new(Barrier::new(self.sessions.len() + 1));
        let threads: Vec<_> = self
            .sessions
            .iter()
            .map(|session| {
                let (read, session, warm, go) = (self.read.clone(), session.clone(), warm.clone(), go.clone());
                thread::spawn(move || {
                    let mut out = Out { kept: None, sizes: Sizes::default(), chunk: Vec::new() };
                    let mut once = || -> Result<f64, String> {
                        out.sizes = Sizes::default();
                        let began = Instant::now();
                        read.answer(&session, &mut out, false)?;
                        let took = began.elapsed().as_secs_f64() * 1000.0;
                        match out.sizes.answer {
                            n if n == expect => Ok(took),
                            n => Err(format!("an answer of {n} bytes, the checked one was {expect}")),
                        }
                    };
                    let mut warming = || -> Result<(), String> {
                        let until = Instant::now() + warmup;
                        once()?;
                        while Instant::now() < until {
                            once()?;
                        }
                        Ok(())
                    };
                    let warmed = warming();
                    warm.wait();
                    go.wait();
                    warmed?;
                    let until = Instant::now() + window;
                    let mut took = Vec::new();
                    while took.len() < least || Instant::now() < until {
                        took.push(once()?);
                    }
                    Ok::<_, String>(took)
                })
            })
            .collect();
        warm.wait();
        let before = database_cpu.map(cgroup_seconds).transpose();
        let (cpu, began) = (cpu_seconds(), Instant::now());
        go.wait();
        let mut took = Vec::new();
        let mut failed = None;
        for t in threads {
            match t.join().map_err(|_| "a thread panicked".to_string())? {
                Ok(t) => took.extend(t),
                Err(e) => failed = Some(e),
            }
        }
        let (cpu_s, wall_s) = (cpu_seconds() - cpu, began.elapsed().as_secs_f64());
        if let Some(e) = failed {
            return Err(e);
        }
        let after = database_cpu.map(cgroup_seconds).transpose()?;
        let database_cpu_s = after.zip(before?).map(|(a, b)| a - b);
        Ok(Taken { took, cpu_s, database_cpu_s, wall_s })
    }
}

#[pymodule]
fn bench_pgjson(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Answerer>()
}
