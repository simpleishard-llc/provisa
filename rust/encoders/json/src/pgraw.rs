//! REQ-2194: a PostgreSQL result read where libpq holds it. The direct PostgreSQL driver hands the
//! encoder psycopg's `PGresult` itself, never Python rows: each cell is read from libpq's buffer
//! (`PQgetvalue`, PostgreSQL's text of it) into the `P` the surfaces write, the same `P` the row
//! reader (`pyrows`) gives of the Python value psycopg would have loaded from that text. A
//! numeric is its digits, a date its day number, an integer its value; no Decimal, date or int
//! object is made for a cell.
//!
//! The libpq used is the one psycopg loaded in this process (the one that made the result),
//! found among the loaded images when the worker prepares (REQ-2403: before it reports ready).
//! The column types read here are `RAW_OIDS`; the driver hands a result to this reader only when
//! every column is one of them, and keeps psycopg's rows otherwise (REQ-2194 amended 2026-11-02:
//! the remaining types move to this reader in their own change; the docs list them meanwhile).

use std::borrow::Cow;
use std::ffi::{c_char, c_int, c_void, CStr, CString};
use std::sync::OnceLock;

use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::pyrows::{clock_us, days, Cells, DAY_US};
use crate::pyval::{Dec, Dt, Error, Res, Tz, Zone, P};

/// The column type oids this reader reads (`pg_type.oid`), each with the rule below.
pub const RAW_OIDS: &[u32] = &[
    16,   // bool
    19,   // name
    20,   // int8
    21,   // int2
    23,   // int4
    25,   // text
    26,   // oid
    114,  // json (read as its text: the driver's TextLoader)
    700,  // float4
    701,  // float8
    1042, // bpchar
    1043, // varchar
    1082, // date
    1114, // timestamp
    1184, // timestamptz
    1700, // numeric
    2950, // uuid
    3802, // jsonb (as json)
];

type Ntuples = unsafe extern "C" fn(*const c_void) -> c_int;
type Nfields = unsafe extern "C" fn(*const c_void) -> c_int;
type Ftype = unsafe extern "C" fn(*const c_void, c_int) -> u32;
type Fformat = unsafe extern "C" fn(*const c_void, c_int) -> c_int;
type Getisnull = unsafe extern "C" fn(*const c_void, c_int, c_int) -> c_int;
type Getvalue = unsafe extern "C" fn(*const c_void, c_int, c_int) -> *const c_char;
type Getlength = unsafe extern "C" fn(*const c_void, c_int, c_int) -> c_int;

struct Libpq {
    ntuples: Ntuples,
    nfields: Nfields,
    ftype: Ftype,
    fformat: Fformat,
    getisnull: Getisnull,
    getvalue: Getvalue,
    getlength: Getlength,
}

static LIBPQ: OnceLock<Libpq> = OnceLock::new();

/// The paths of the images loaded in this process.
#[cfg(target_os = "macos")]
fn loaded_images() -> Vec<String> {
    extern "C" {
        fn _dyld_image_count() -> u32;
        fn _dyld_get_image_name(index: u32) -> *const c_char;
    }
    let mut out = Vec::new();
    // SAFETY: dyld's own image table, read by index below its count.
    unsafe {
        for i in 0.._dyld_image_count() {
            let name = _dyld_get_image_name(i);
            if !name.is_null() {
                out.push(CStr::from_ptr(name).to_string_lossy().into_owned());
            }
        }
    }
    out
}

#[cfg(target_os = "linux")]
fn loaded_images() -> Vec<String> {
    unsafe extern "C" fn each(info: *mut libc::dl_phdr_info, _size: libc::size_t, data: *mut c_void) -> c_int {
        let out = &mut *(data as *mut Vec<String>);
        let name = (*info).dlpi_name;
        if !name.is_null() {
            out.push(CStr::from_ptr(name).to_string_lossy().into_owned());
        }
        0
    }
    let mut out: Vec<String> = Vec::new();
    // SAFETY: the loader calls `each` once per loaded object with `out` as its data.
    unsafe {
        libc::dl_iterate_phdr(Some(each), &mut out as *mut Vec<String> as *mut c_void);
    }
    out
}

/// The libpq psycopg loaded: the one image whose file is a libpq. Two different ones loaded at
/// once cannot be told apart by what made a given result, so that is refused.
fn psycopg_libpq() -> PyResult<String> {
    let mut found: Vec<String> = loaded_images()
        .into_iter()
        .filter(|p| {
            let file = p.rsplit('/').next().unwrap_or(p);
            file.starts_with("libpq.") || file.starts_with("libpq-")
        })
        .collect();
    found.sort();
    found.dedup();
    match found.len() {
        1 => Ok(found.remove(0)),
        0 => Err(pyo3::exceptions::PyRuntimeError::new_err(
            "no libpq is loaded in this process: import psycopg before preparing the PostgreSQL reader",
        )),
        _ => Err(pyo3::exceptions::PyRuntimeError::new_err(format!(
            "several libpq images are loaded ({}); the PostgreSQL reader cannot tell which made a result",
            found.join(", ")
        ))),
    }
}

fn symbol<T: Copy>(handle: *mut c_void, name: &str) -> PyResult<T> {
    let c = CString::new(name).expect("a symbol name");
    // SAFETY: dlsym on a handle dlopen returned; the symbol's type is libpq's documented one.
    let p = unsafe { libc::dlsym(handle, c.as_ptr()) };
    if p.is_null() {
        return Err(pyo3::exceptions::PyRuntimeError::new_err(format!("libpq has no {name}")));
    }
    Ok(unsafe { std::mem::transmute_copy::<*mut c_void, T>(&p) })
}

fn load_libpq() -> PyResult<Libpq> {
    let path = psycopg_libpq()?;
    let c = CString::new(path.clone()).expect("a path");
    // SAFETY: the image is already loaded (found above); this takes a handle on it, never a second copy.
    let handle = unsafe { libc::dlopen(c.as_ptr(), libc::RTLD_NOW | libc::RTLD_NOLOAD) };
    if handle.is_null() {
        return Err(pyo3::exceptions::PyRuntimeError::new_err(format!("could not open {path}")));
    }
    Ok(Libpq {
        ntuples: symbol(handle, "PQntuples")?,
        nfields: symbol(handle, "PQnfields")?,
        ftype: symbol(handle, "PQftype")?,
        fformat: symbol(handle, "PQfformat")?,
        getisnull: symbol(handle, "PQgetisnull")?,
        getvalue: symbol(handle, "PQgetvalue")?,
        getlength: symbol(handle, "PQgetlength")?,
    })
}

fn libpq() -> PyResult<&'static Libpq> {
    if let Some(l) = LIBPQ.get() {
        return Ok(l);
    }
    let loaded = load_libpq()?;
    Ok(LIBPQ.get_or_init(|| loaded))
}

/// Find psycopg's libpq now (REQ-2403: before the worker reports ready).
#[pyfunction]
pub fn prepare_pg() -> PyResult<()> {
    libpq().map(|_| ())
}

/// A direct PostgreSQL read's results, handed to an encoder as libpq holds them:
/// `PgBatches(results, zone)`, `results` psycopg `PGresult`s (text format, every column of a
/// `RAW_OIDS` type), `zone` the session's TimeZone when psycopg reads a timestamptz in it, None
/// when psycopg reads one in UTC (a zone zoneinfo does not know: psycopg._tz.get_tzinfo).
///
/// The results are held here (a copy of the list, never the caller's), so while this object is
/// alive, as it is for the whole encoder call it is passed to, libpq's buffers stay put: the
/// cells are read from them with the GIL released, and text and digits are borrowed, not copied.
#[pyclass(frozen, module = "provisa._encoders.json")]
pub struct PgBatches {
    results: Vec<Py<PyAny>>,
    zone: Option<String>,
}

#[pymethods]
impl PgBatches {
    #[new]
    #[pyo3(signature = (results, zone=None))]
    fn new(results: Bound<'_, PyList>, zone: Option<String>) -> Self {
        PgBatches {
            results: results.iter().map(Bound::unbind).collect(),
            zone,
        }
    }

    /// The rows the results hold.
    fn __len__(&self, py: Python<'_>) -> PyResult<usize> {
        let l = libpq()?;
        let mut n = 0usize;
        for r in &self.results {
            let ptr = result_ptr(r.bind(py))?;
            // SAFETY: a live PGresult (the Python object holding it is held here).
            n += unsafe { (l.ntuples)(ptr) } as usize;
        }
        Ok(n)
    }
}

fn result_ptr(r: &Bound<'_, PyAny>) -> PyResult<*const c_void> {
    let addr: usize = r.getattr("pgresult_ptr")?.extract()?;
    if addr == 0 {
        return Err(pyo3::exceptions::PyValueError::new_err("the PGresult has been cleared"));
    }
    Ok(addr as *const c_void)
}

fn refused(m: impl Into<String>) -> Error {
    Error::Value(m.into())
}

/// A PGresult's address, read without the GIL.
struct Ptr(*const c_void);
// SAFETY: libpq's result accessors are read-only and a PGresult is never changed after it is
// made; the PgBatches it comes from keeps it alive (see PgRead).
unsafe impl Send for Ptr {}

/// A PgBatches' results, ready to read with the GIL released. It borrows the libpq buffers of
/// the PgBatches it was taken from, which the caller keeps alive (the encoder call's argument)
/// for as long as this and the cells read from it are used.
pub struct PgRead {
    libpq: &'static Libpq,
    results: Vec<Ptr>,
    aware: Aware,
}

impl PgBatches {
    /// The results' addresses and the session zone, taken with the GIL.
    pub fn read(&self, py: Python<'_>) -> PyResult<PgRead> {
        let libpq = libpq()?;
        let aware = match &self.zone {
            Some(key) => Aware::Session(match Zone::parse(key) {
                Ok(Zone::Named(_, name)) => Some(Tz::Named(name)),
                _ => None,
            }),
            None => Aware::Utc,
        };
        let results = self.results.iter().map(|r| result_ptr(r.bind(py)).map(Ptr)).collect::<PyResult<_>>()?;
        Ok(PgRead { libpq, results, aware })
    }
}

/// A cell PostgreSQL's text alone cannot give (a numeric NaN or infinity, a date Python's calendar
/// cannot hold), read as the row reader reads the Python value psycopg loads: the one place the
/// reader takes the GIL, and only for such a cell.
fn through_python(f: impl for<'py> FnOnce(Python<'py>, &Cells<'py>) -> PyResult<P<'static>>) -> Res<P<'static>> {
    Python::with_gil(|py| {
        let cells = Cells::new(py)?;
        f(py, &cells)
    })
    .map_err(|e| Error::Value(e.to_string()))
}

/// The digits of a result's numerics that are not one run in libpq's text (a fraction's), laid
/// end to end in one buffer made big enough for all of them up front, so it never moves and each
/// numeric borrows its digits from it. The buffer is handed on with the result's cells and kept
/// for as long as they are (nest::Batch::keep).
pub struct Digits {
    buf: String,
}

impl Digits {
    fn with_capacity(n: usize) -> Self {
        Digits { buf: String::with_capacity(n) }
    }

    /// `parts` appended, as a slice of the buffer.
    fn push(&mut self, parts: &[&str]) -> Res<&'static str> {
        let n: usize = parts.iter().map(|p| p.len()).sum();
        if self.buf.len() + n > self.buf.capacity() {
            // The capacity is the sum of the column texts' lengths, which bounds their digits.
            return Err(refused("a numeric's digits outgrew the buffer sized for them"));
        }
        let start = self.buf.len();
        for p in parts {
            self.buf.push_str(p);
        }
        // SAFETY: the buffer is within its capacity, so it never reallocates; the slice stays
        // valid while the buffer lives, and the cells borrowing it are dropped before it (Batch).
        Ok(unsafe { std::str::from_utf8_unchecked(std::slice::from_raw_parts(self.buf.as_ptr().add(start), n)) })
    }

    pub fn into_string(self) -> String {
        self.buf
    }
}

impl PgRead {
    /// Each result's columns' cells, with the buffer its numerics' digits borrow. Text and the
    /// other digits borrow libpq's buffers (see PgRead).
    pub fn columns(&self) -> Res<Vec<(Vec<Vec<P<'static>>>, Digits)>> {
        let l = self.libpq;
        let mut out = Vec::with_capacity(self.results.len());
        for res in &self.results {
            let res = res.0;
            // SAFETY: `res` is a live PGresult (PgRead); libpq's accessors are read-only and every
            // index is below PQntuples / PQnfields. A value's bytes live as long as the result.
            unsafe {
                let rows = (l.ntuples)(res);
                let width = (l.nfields)(res);
                let mut room = 0usize;
                for j in 0..width {
                    if (l.ftype)(res, j) == 1700 {
                        for i in 0..rows {
                            room += (l.getlength)(res, i, j) as usize;
                        }
                    }
                }
                let mut digits = Digits::with_capacity(room);
                let mut columns: Vec<Vec<P<'static>>> = Vec::with_capacity(width as usize);
                for j in 0..width {
                    if (l.fformat)(res, j) != 0 {
                        return Err(refused("the PostgreSQL reader reads text results; this column is binary"));
                    }
                    let oid = (l.ftype)(res, j);
                    let mut column = Vec::with_capacity(rows as usize);
                    for i in 0..rows {
                        if (l.getisnull)(res, i, j) != 0 {
                            column.push(P::None);
                            continue;
                        }
                        let p = (l.getvalue)(res, i, j) as *const u8;
                        let n = (l.getlength)(res, i, j) as usize;
                        let text: &'static [u8] = std::slice::from_raw_parts(p, n);
                        column.push(cell(oid, text, self.aware, &mut digits)?);
                    }
                    columns.push(column);
                }
                out.push((columns, digits));
            }
        }
        Ok(out)
    }
}

fn ascii(text: &[u8]) -> Res<&str> {
    std::str::from_utf8(text).map_err(|_| refused("a value's text is not UTF-8"))
}

/// A cell of type `oid` from PostgreSQL's text of it, as `pyrows` reads the value psycopg (with
/// the driver's loaders, provisa.executor.drivers.postgresql) loads from that text.
fn cell(oid: u32, text: &'static [u8], tz: Aware, digits: &mut Digits) -> Res<P<'static>> {
    Ok(match oid {
        16 => P::Bool(text == b"t"),
        20 | 21 | 23 | 26 => P::Int(integer(text)?),
        700 | 701 => {
            let s = ascii(text)?;
            let v: f64 = s.parse().map_err(|_| refused(format!("not a float: {s:?}")))?;
            // psycopg loads a real as a Python float (the double of its text); the row reader
            // writes it at a real's width (REQ-2171).
            if oid == 700 {
                P::Float4(v as f32)
            } else {
                P::Float(v)
            }
        }
        1700 => numeric(text, digits)?,
        19 | 25 | 114 | 1042 | 1043 | 3802 => {
            ascii(text)?; // psycopg decodes the text; text that is not UTF-8 is refused there too
            P::Str(Cow::Borrowed(text))
        }
        2950 => P::Uuid(uuid(text)?),
        1082 => date(text)?,
        1114 => timestamp(text, None)?,
        1184 => timestamp(text, Some(tz))?,
        _ => return Err(refused(format!("the PostgreSQL reader does not read type oid {oid}"))),
    })
}

/// An integer's text (PostgreSQL writes `-?[0-9]+`).
fn integer(text: &[u8]) -> Res<i128> {
    let (neg, digits) = match text.first() {
        Some(b'-') => (true, &text[1..]),
        _ => (false, text),
    };
    if digits.is_empty() || digits.len() > 38 || !digits.iter().all(u8::is_ascii_digit) {
        return Err(refused(format!("not an integer: {:?}", String::from_utf8_lossy(text))));
    }
    let v = digits.iter().fold(0i128, |a, b| a * 10 + (b - b'0') as i128);
    Ok(if neg { -v } else { v })
}

/// A numeric: its digits and exponent, as Decimal(text).as_tuple() gives them (pyrows::decimal).
/// NaN and the infinities are read as the Decimal they are, by the row reader's own rule.
fn numeric(text: &'static [u8], digits: &mut Digits) -> Res<P<'static>> {
    let s = ascii(text)?;
    let (neg, body) = match s.as_bytes().first() {
        Some(b'-') => (true, &s[1..]),
        _ => (false, s),
    };
    if body.is_empty() || !body.bytes().all(|b| b.is_ascii_digit() || b == b'.') {
        // NaN, Infinity, -Infinity
        return through_python(|py, cells| cells.read(&cells.decimal_of(py, s)?, None));
    }
    let (int, frac) = match body.split_once('.') {
        Some((i, f)) => (i, f),
        None => (body, ""),
    };
    let lead = int.len() - int.trim_start_matches('0').len();
    let coef: Cow<'static, str> = if frac.is_empty() {
        // The integer digits as they are in libpq's buffer.
        Cow::Borrowed(&int[lead..])
    } else if lead == int.len() {
        // No integer digits: the fraction's, from its first nonzero one.
        Cow::Borrowed(frac.trim_start_matches('0'))
    } else {
        Cow::Borrowed(digits.push(&[&int[lead..], frac])?)
    };
    let coef = if coef.is_empty() { Cow::Borrowed("0") } else { coef };
    let neg = neg && coef != "0";
    Ok(P::Dec(Dec { neg, coef, exp: -(frac.len() as i32) }))
}

fn hex(b: u8) -> Res<u8> {
    match b {
        b'0'..=b'9' => Ok(b - b'0'),
        b'a'..=b'f' => Ok(b - b'a' + 10),
        b'A'..=b'F' => Ok(b - b'A' + 10),
        _ => Err(refused("not a uuid")),
    }
}

fn uuid(text: &[u8]) -> Res<[u8; 16]> {
    let mut out = [0u8; 16];
    let mut k = 0usize;
    let mut digits = text.iter().copied().filter(|b| *b != b'-');
    while let Some(hi) = digits.next() {
        let Some(lo) = digits.next() else { return Err(refused("not a uuid")) };
        if k == 16 {
            return Err(refused("not a uuid"));
        }
        out[k] = hex(hi)? << 4 | hex(lo)?;
        k += 1;
    }
    if k != 16 {
        return Err(refused("not a uuid"));
    }
    Ok(out)
}

/// A date or timestamp's text Python's calendar cannot hold: BC, or past year 9999
/// (postgresql._past_python_calendar).
fn past_calendar(text: &[u8]) -> bool {
    text.ends_with(b" BC") || text.iter().position(|b| *b == b' ').unwrap_or(text.len()) > 10
}

fn infinity(text: &[u8]) -> i8 {
    match text {
        b"infinity" => 1,
        b"-infinity" => -1,
        _ => 0,
    }
}

fn digits(t: &[u8]) -> Res<i64> {
    if t.is_empty() || !t.iter().all(u8::is_ascii_digit) {
        return Err(refused("not PostgreSQL's ISO text of a date or time"));
    }
    Ok(t.iter().fold(0i64, |a, b| a * 10 + (b - b'0') as i64))
}

/// `YYYY-MM-DD` as days from 1970-01-01.
fn ymd(t: &[u8]) -> Res<i64> {
    if t.len() != 10 || t[4] != b'-' || t[7] != b'-' {
        return Err(refused("not PostgreSQL's ISO text of a date"));
    }
    Ok(days(digits(&t[0..4])? as i32, digits(&t[5..7])? as u8, digits(&t[8..10])? as u8))
}

fn date(text: &[u8]) -> Res<P<'static>> {
    let sign = infinity(text);
    if sign != 0 {
        return Ok(P::InfDate(sign));
    }
    if past_calendar(text) {
        let t = ascii(text)?;
        return through_python(|py, cells| cells.read(&cells.calendar_text_of(py, t)?, None));
    }
    Ok(P::Date(ymd(text)? as i32))
}

/// `HH:MM:SS[.ffffff]` as microseconds into the day.
fn clock(t: &[u8]) -> Res<i64> {
    if t.len() < 8 || t[2] != b':' || t[5] != b':' {
        return Err(refused("not PostgreSQL's ISO text of a time"));
    }
    let (h, m, s) = (digits(&t[0..2])?, digits(&t[3..5])?, digits(&t[6..8])?);
    let mut us = 0i64;
    if t.len() > 8 {
        if t[8] != b'.' || t.len() > 15 {
            return Err(refused("not PostgreSQL's ISO text of a time"));
        }
        let f = &t[9..];
        us = digits(f)? * 10i64.pow(6 - f.len() as u32);
    }
    Ok(clock_us(h as u8, m as u8, s as u8, us as u32))
}

/// `+HH[:MM[:SS]]` as seconds east of UTC.
fn offset(t: &[u8]) -> Res<i32> {
    let sign = match t.first() {
        Some(b'+') => 1,
        Some(b'-') => -1,
        _ => return Err(refused("not a UTC offset")),
    };
    let parts: Vec<&[u8]> = t[1..].split(|b| *b == b':').collect();
    if parts.is_empty() || parts.len() > 3 || parts.iter().any(|p| p.len() != 2) {
        return Err(refused("not a UTC offset"));
    }
    let mut secs = 0i64;
    for (k, p) in parts.iter().enumerate() {
        secs += digits(p)? * [3600, 60, 1][k];
    }
    Ok(sign * secs as i32)
}

/// The zone psycopg gives a timestamptz.
#[derive(Clone, Copy)]
enum Aware {
    /// The session's zone, which PostgreSQL writes the value in (with its zoneinfo tz when it is
    /// a named one).
    Session(Option<Tz>),
    /// UTC (`datetime.timezone.utc`): the value is moved from the session's offset to UTC.
    Utc,
}

/// A timestamp (`aware` None) or a timestamptz: its wall clock and offset, as psycopg's datetime
/// of it is read (pyrows::datetime).
fn timestamp(text: &[u8], aware: Option<Aware>) -> Res<P<'static>> {
    let sign = infinity(text);
    if sign != 0 {
        return Ok(P::InfDt(sign, aware.is_some()));
    }
    if past_calendar(text) {
        let t = ascii(text)?;
        return through_python(|py, cells| cells.read(&cells.calendar_text_of(py, t)?, None));
    }
    if text.len() < 19 || text[10] != b' ' {
        return Err(refused("not PostgreSQL's ISO text of a timestamp"));
    }
    let day = ymd(&text[0..10])?;
    let rest = &text[11..];
    let (clock_text, off_text) = match aware {
        None => (rest, None),
        Some(_) => match rest.iter().rposition(|b| *b == b'+' || *b == b'-') {
            Some(k) => (&rest[..k], Some(&rest[k..])),
            None => return Err(refused("a timestamptz's text has no offset")),
        },
    };
    let local_us = day * DAY_US + clock(clock_text)?;
    Ok(match (aware, off_text) {
        (None, _) => P::Dt(Dt {
            local_us,
            offset: None,
            tz: Tz::Naive,
        }),
        (Some(Aware::Session(named)), Some(o)) => {
            let off = offset(o)?;
            P::Dt(Dt {
                local_us,
                offset: Some(off),
                tz: named.unwrap_or(Tz::Py(off)),
            })
        }
        (Some(Aware::Utc), Some(o)) => {
            let off = offset(o)? as i64;
            P::Dt(Dt {
                local_us: local_us - off * 1_000_000,
                offset: Some(0),
                tz: Tz::Py(0),
            })
        }
        (Some(_), None) => unreachable!("an aware timestamp's offset was found above"),
    })
}
