//! REQ-2194: a PostgreSQL result read where libpq holds it. The direct PostgreSQL driver hands the
//! encoder psycopg's `PGresult` itself, never Python rows: each cell is read from libpq's buffer
//! (`PQgetvalue`, PostgreSQL's text of it) into the `P` the surfaces write, the same `P` the row
//! reader (`pyrows`) gives of the Python value psycopg would have loaded from that text. A
//! numeric is its digits, a date its day number, an integer its value; no Decimal, date or int
//! object is made for a cell.
//!
//! The libpq used is the one psycopg loaded in this process (the one that made the result): the
//! file in psycopg_binary's own library directory, which the driver names (psycopg2 may load
//! another libpq beside it), taken when the worker prepares (REQ-2403: before it reports ready).
//! Each column comes with its kind, which the driver gives from the loader psycopg would use for
//! it (drivers.postgresql._raw_kinds): a type oid of `RAW_OIDS`, read by that type's rule below;
//! `TEXT_KIND` for a type psycopg reads as its text (a range, an enum, a type with no loader); or
//! the negated element kind for an array of them. A column whose loader this reader does not
//! mirror keeps psycopg's rows.

use std::borrow::Cow;
use std::ffi::{c_char, c_int, c_void, CString};
use std::sync::OnceLock;

use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::pyrows::{clock_us, days, Cells, DAY_US};
use crate::pyval::{Dec, Dt, Error, Res, Tz, Zone, P};

/// The column type oids this reader reads (`pg_type.oid`), each with the rule below.
pub const RAW_OIDS: &[u32] = &[
    16,   // bool
    17,   // bytea (psycopg: bytes)
    18,   // "char"
    19,   // name
    20,   // int8
    21,   // int2
    23,   // int4
    25,   // text
    26,   // oid
    114,  // json (read as its text: the driver's TextLoader)
    650,  // cidr (psycopg: an ip_network; the row reader writes PostgreSQL's text of it)
    700,  // float4
    701,  // float8
    790,  // money (the driver's loader: its numeric value)
    869,  // inet (psycopg: an ip_address / ip_interface; PostgreSQL's text)
    1042, // bpchar
    1043, // varchar
    1082, // date
    1083, // time
    1114, // timestamp
    1184, // timestamptz
    1186, // interval (the driver's loader: the IR interval)
    1266, // timetz
    1700, // numeric
    2950, // uuid
    3802, // jsonb (as json)
];

/// The kind of a column psycopg reads as its text: the value is that text.
pub const TEXT_KIND: i64 = 25;

/// box[]'s type oid.
const BOX_ARRAY: u32 = 1020;

/// What PostgreSQL writes between the elements of an array column of type `oid`: the element
/// type's `pg_type.typdelim`, a comma for every built-in type but box. (An array of a type that
/// is not built in is read as its text, never split.)
fn delimiter(oid: u32) -> u8 {
    if oid == BOX_ARRAY {
        b';'
    } else {
        b','
    }
}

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

/// A handle on the image at `path`, which must already be loaded (never a second copy of it).
#[cfg(unix)]
fn loaded(path: &str) -> PyResult<*mut c_void> {
    let c = CString::new(path).map_err(|_| pyo3::exceptions::PyValueError::new_err("a path with a NUL"))?;
    // SAFETY: RTLD_NOLOAD only looks the image up; it loads nothing.
    let handle = unsafe { libc::dlopen(c.as_ptr(), libc::RTLD_NOW | libc::RTLD_NOLOAD) };
    if handle.is_null() {
        return Err(pyo3::exceptions::PyRuntimeError::new_err(format!("{path} is not loaded: import psycopg first")));
    }
    Ok(handle)
}

#[cfg(unix)]
fn symbol<T: Copy>(handle: *mut c_void, name: &str) -> PyResult<T> {
    let c = CString::new(name).expect("a symbol name");
    // SAFETY: dlsym on a handle dlopen returned; the symbol's type is libpq's documented one.
    let p = unsafe { libc::dlsym(handle, c.as_ptr()) };
    if p.is_null() {
        return Err(pyo3::exceptions::PyRuntimeError::new_err(format!("libpq has no {name}")));
    }
    Ok(unsafe { std::mem::transmute_copy::<*mut c_void, T>(&p) })
}

#[cfg(windows)]
extern "system" {
    fn GetModuleHandleA(name: *const c_char) -> *mut c_void;
    fn GetProcAddress(module: *mut c_void, name: *const c_char) -> *mut c_void;
}

#[cfg(windows)]
fn loaded(path: &str) -> PyResult<*mut c_void> {
    let c = CString::new(path).map_err(|_| pyo3::exceptions::PyValueError::new_err("a path with a NUL"))?;
    // SAFETY: GetModuleHandle only finds a module already loaded; it loads nothing.
    let handle = unsafe { GetModuleHandleA(c.as_ptr()) };
    if handle.is_null() {
        return Err(pyo3::exceptions::PyRuntimeError::new_err(format!("{path} is not loaded: import psycopg first")));
    }
    Ok(handle)
}

#[cfg(windows)]
fn symbol<T: Copy>(handle: *mut c_void, name: &str) -> PyResult<T> {
    let c = CString::new(name).expect("a symbol name");
    // SAFETY: GetProcAddress on a loaded module; the symbol's type is libpq's documented one.
    let p = unsafe { GetProcAddress(handle, c.as_ptr()) };
    if p.is_null() {
        return Err(pyo3::exceptions::PyRuntimeError::new_err(format!("libpq has no {name}")));
    }
    Ok(unsafe { std::mem::transmute_copy::<*mut c_void, T>(&p) })
}

/// libpq's result accessors, from psycopg's own libpq at `path` (psycopg2 may load another).
fn load_libpq(path: &str) -> PyResult<Libpq> {
    let handle = loaded(path)?;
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
    LIBPQ.get().ok_or_else(|| pyo3::exceptions::PyRuntimeError::new_err("the PostgreSQL reader is not prepared (prepare_pg)"))
}

/// Take psycopg's libpq, the file at `path` psycopg loaded (REQ-2403: before the worker reports
/// ready).
#[pyfunction]
pub fn prepare_pg(path: &str) -> PyResult<()> {
    if LIBPQ.get().is_none() {
        let l = load_libpq(path)?;
        LIBPQ.get_or_init(|| l);
    }
    Ok(())
}

/// A direct PostgreSQL read's results, handed to an encoder as libpq holds them:
/// `PgBatches(results, zone, kinds)`, `results` psycopg `PGresult`s (text format), `kinds` each
/// column's kind (the module doc), `zone` the session's TimeZone when psycopg reads a timestamptz in it, None
/// when psycopg reads one in UTC (a zone zoneinfo does not know: psycopg._tz.get_tzinfo).
///
/// The results are held here (a copy of the list, never the caller's), so while this object is
/// alive, as it is for the whole encoder call it is passed to, libpq's buffers stay put: the
/// cells are read from them with the GIL released, and text and digits are borrowed, not copied.
#[pyclass(frozen, module = "provisa._encoders.json")]
pub struct PgBatches {
    results: Vec<Py<PyAny>>,
    zone: Option<String>,
    kinds: Vec<i64>,
}

#[pymethods]
impl PgBatches {
    #[new]
    #[pyo3(signature = (results, zone, kinds))]
    fn new(results: Bound<'_, PyList>, zone: Option<String>, kinds: Vec<i64>) -> Self {
        PgBatches {
            results: results.iter().map(Bound::unbind).collect(),
            zone,
            kinds,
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
    kinds: Vec<i64>,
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
        Ok(PgRead { libpq, results, aware, kinds: self.kinds.clone() })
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

/// Bytes a result's cells hold that are not one run in libpq's text (a fraction's digits, a
/// quoted array element unescaped, a bytea decoded), laid end to end in one buffer made big
/// enough for all of them up front, so it never moves and each cell borrows from it. The buffer
/// is handed on with the result's cells and kept for as long as they are (nest::Batch::keep).
pub struct Arena {
    buf: Vec<u8>,
}

impl Arena {
    fn with_capacity(n: usize) -> Self {
        Arena { buf: Vec::with_capacity(n) }
    }

    /// `parts` appended, as a slice of the buffer.
    fn push(&mut self, parts: &[&[u8]]) -> Res<&'static [u8]> {
        let start = self.buf.len();
        for p in parts {
            self.extend(p)?;
        }
        Ok(self.since(start))
    }

    /// The bytes appended from `start` on, as a slice of the buffer.
    fn since(&self, start: usize) -> &'static [u8] {
        // SAFETY: the buffer never grows past its capacity (`extend`), so it never reallocates;
        // the slice stays valid while the buffer lives, and the cells borrowing it are dropped
        // before it (Batch).
        unsafe { std::slice::from_raw_parts(self.buf.as_ptr().add(start), self.buf.len() - start) }
    }

    fn extend(&mut self, b: &[u8]) -> Res<()> {
        if self.buf.len() + b.len() > self.buf.capacity() {
            // The capacity bounds what every column's text can make (PgRead::columns).
            return Err(refused("a value outgrew the buffer sized for its result"));
        }
        self.buf.extend_from_slice(b);
        Ok(())
    }

    pub fn into_vec(self) -> Vec<u8> {
        self.buf
    }
}

/// What a column of `kind` can put in the arena per byte of its text, at most: a numeric's
/// digits, a bytea's bytes (both no longer than the text), an array's elements unescaped and
/// then read (each step no longer than its input).
fn arena_factor(kind: i64) -> usize {
    match kind {
        k if k < 0 => 2,
        790 => 2,
        17 | 1700 => 1,
        _ => 0,
    }
}

impl PgRead {
    /// Each result's columns' cells, with the buffer its numerics' digits borrow. Text and the
    /// other digits borrow libpq's buffers (see PgRead).
    pub fn columns(&self) -> Res<Vec<(Vec<Vec<P<'static>>>, Arena)>> {
        let l = self.libpq;
        let mut out = Vec::with_capacity(self.results.len());
        for res in &self.results {
            let res = res.0;
            // SAFETY: `res` is a live PGresult (PgRead); libpq's accessors are read-only and every
            // index is below PQntuples / PQnfields. A value's bytes live as long as the result.
            unsafe {
                let rows = (l.ntuples)(res);
                let width = (l.nfields)(res);
                if width as usize != self.kinds.len() {
                    return Err(refused(format!("the result has {width} columns, the kinds {}", self.kinds.len())));
                }
                let mut room = 0usize;
                for (j, &kind) in self.kinds.iter().enumerate() {
                    let factor = arena_factor(kind);
                    if factor > 0 {
                        for i in 0..rows {
                            room += factor * (l.getlength)(res, i, j as c_int) as usize;
                        }
                    }
                }
                let mut arena = Arena::with_capacity(room);
                let mut columns: Vec<Vec<P<'static>>> = Vec::with_capacity(width as usize);
                for j in 0..width {
                    if (l.fformat)(res, j) != 0 {
                        return Err(refused("the PostgreSQL reader reads text results; this column is binary"));
                    }
                    let kind = self.kinds[j as usize];
                    let delim = delimiter((l.ftype)(res, j));
                    let mut column = Vec::with_capacity(rows as usize);
                    for i in 0..rows {
                        if (l.getisnull)(res, i, j) != 0 {
                            column.push(P::None);
                            continue;
                        }
                        let p = (l.getvalue)(res, i, j) as *const u8;
                        let n = (l.getlength)(res, i, j) as usize;
                        let text: &'static [u8] = std::slice::from_raw_parts(p, n);
                        column.push(value(kind, delim, text, self.aware, &mut arena)?);
                    }
                    columns.push(column);
                }
                out.push((columns, arena));
            }
        }
        Ok(out)
    }
}

fn ascii(text: &[u8]) -> Res<&str> {
    std::str::from_utf8(text).map_err(|_| refused("a value's text is not UTF-8"))
}

/// A cell of a column of `kind` (the module doc) from PostgreSQL's text of it; `delim` separates an
/// array's elements.
fn value(kind: i64, delim: u8, text: &'static [u8], tz: Aware, arena: &mut Arena) -> Res<P<'static>> {
    if kind < 0 {
        return array(-kind, delim, text, tz, arena);
    }
    cell(kind, text, tz, arena, false)
}

/// A cell of type `oid` from PostgreSQL's text of it, as `pyrows` reads the value psycopg (with
/// the driver's loaders, provisa.executor.drivers.postgresql) loads from that text. `element`: an
/// array's element (the row reader writes a cidr there without its type, see `address`).
fn cell(oid: i64, text: &'static [u8], tz: Aware, arena: &mut Arena, element: bool) -> Res<P<'static>> {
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
        1700 => numeric(text, arena)?,
        790 => money(text, arena)?,
        17 => P::Bytes(Cow::Borrowed(bytea(text, arena)?)),
        650 | 869 => address(text, oid == 650 && element)?,
        1083 => time(text)?,
        1266 => timetz(text)?,
        1186 => interval(text)?,
        18 | 19 | 25 | 114 | 1042 | 1043 | 3802 => {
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
fn numeric(text: &'static [u8], arena: &mut Arena) -> Res<P<'static>> {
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
        let run = arena.push(&[int[lead..].as_bytes(), frac.as_bytes()])?;
        // SAFETY: ASCII digits, checked above.
        Cow::Borrowed(unsafe { std::str::from_utf8_unchecked(run) })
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

// ---------------------------------------------------------------- the types read since REQ-2403

/// money (the driver's _PgMoneyLoader): `Decimal(cash_in(text)).scaleb(-2)`, its cents as the
/// coefficient (provisa.core.pg_money.cash_in, ported rule for rule).
fn money(text: &'static [u8], arena: &mut Arena) -> Res<P<'static>> {
    const SPACES: &[u8] = b" \t\n\r\x0c\x0b";
    let invalid = || refused(format!("invalid input syntax for type money: {:?}", String::from_utf8_lossy(text)));
    let at_byte = |at: usize| text.get(at).copied();
    let skip = |mut at: usize| {
        while at < text.len() && SPACES.contains(&text[at]) {
            at += 1;
        }
        at
    };
    let past_symbol = |at: usize| {
        let mut at = skip(at);
        if at_byte(at) == Some(b'$') {
            at += 1;
        }
        skip(at)
    };
    let mut at = past_symbol(0);
    let mut negative = matches!(at_byte(at), Some(b'-' | b'('));
    if matches!(at_byte(at), Some(b'-' | b'(' | b'+')) {
        at += 1;
    }
    at = past_symbol(at);
    let (mut value, mut decimals, mut dot) = (0i128, 0u32, false);
    while at < text.len() {
        let c = text[at];
        if c.is_ascii_digit() && (!dot || decimals < 2) {
            value = value * 10 + (c - b'0') as i128;
            if dot {
                decimals += 1;
            }
            if value > i64::MAX as i128 * 10 {
                return Err(refused(format!("value {:?} is out of range for type money", String::from_utf8_lossy(text))));
            }
        } else if c == b'.' && !dot {
            dot = true;
        } else if c != b',' {
            break;
        }
        at += 1;
    }
    if matches!(at_byte(at), Some(c) if c.is_ascii_digit() && c >= b'5') {
        value += 1;
    }
    value *= 10i128.pow(2 - decimals);
    while matches!(at_byte(at), Some(c) if c.is_ascii_digit()) {
        at += 1;
    }
    while at < text.len() {
        let c = text[at];
        if c == b'-' {
            negative = true;
        } else if !(SPACES.contains(&c) || b")+$".contains(&c)) {
            return Err(invalid());
        }
        at += 1;
    }
    let cents = if negative { -value } else { value };
    if cents < i64::MIN as i128 || cents > i64::MAX as i128 {
        return Err(refused(format!("value {:?} is out of range for type money", String::from_utf8_lossy(text))));
    }
    let mut b = itoa::Buffer::new();
    let digits = arena.push(&[b.format(cents.unsigned_abs()).as_bytes()])?;
    // SAFETY: itoa's ASCII digits.
    let coef = unsafe { std::str::from_utf8_unchecked(digits) };
    Ok(P::Dec(Dec { neg: cents < 0, coef: Cow::Borrowed(coef), exp: -2 }))
}

/// bytea's text (psycopg's ByteaLoader): `\x` and hex digits, or the escape format's bytes with
/// `\\` and `\nnn` octal escapes.
fn bytea(text: &[u8], arena: &mut Arena) -> Res<&'static [u8]> {
    let start = arena.buf.len();
    if let Some(hexits) = text.strip_prefix(b"\\x") {
        if hexits.len() % 2 != 0 {
            return Err(refused("not bytea's hex text"));
        }
        for pair in hexits.chunks(2) {
            arena.extend(&[hex(pair[0])? << 4 | hex(pair[1])?])?;
        }
        return Ok(arena.since(start));
    }
    let mut k = 0;
    while k < text.len() {
        let c = text[k];
        if c != b'\\' {
            arena.extend(&[c])?;
            k += 1;
        } else if text.get(k + 1) == Some(&b'\\') {
            arena.extend(b"\\")?;
            k += 2;
        } else {
            let oct = text.get(k + 1..k + 4).filter(|o| o.iter().all(|d| (b'0'..=b'7').contains(d)));
            let Some(o) = oct else { return Err(refused("not bytea's escape text")) };
            let v = (o[0] - b'0') as u32 * 64 + (o[1] - b'0') as u32 * 8 + (o[2] - b'0') as u32;
            arena.extend(&[u8::try_from(v).map_err(|_| refused("not bytea's escape text"))?])?;
            k += 4;
        }
    }
    Ok(arena.since(start))
}

/// inet or cidr: PostgreSQL's text of it, which is the text the row reader writes of psycopg's
/// address (ir_arrow._address_text with the column's type). An array's cidr element is written
/// there with no type, so a whole-length prefix is left off it, as an inet's is.
fn address(text: &'static [u8], element_cidr: bool) -> Res<P<'static>> {
    let s = ascii(text)?;
    if element_cidr {
        let whole = if s.contains(':') { "/128" } else { "/32" };
        if let Some(bare) = s.strip_suffix(whole) {
            return Ok(P::Str(Cow::Borrowed(bare.as_bytes())));
        }
    }
    Ok(P::Str(Cow::Borrowed(text)))
}

/// time (the driver's _PgTimeLoader): a time of day, `24:00:00` as its text.
fn time(text: &'static [u8]) -> Res<P<'static>> {
    if text.starts_with(b"24:") {
        return Ok(P::Str(Cow::Borrowed(text)));
    }
    Ok(P::Time(clock(text)?))
}

/// timetz (the driver's _PgTimetzLoader): the row reader writes psycopg's time-with-offset as
/// `temporal_text` does, its ISO text (`+HH:MM[:SS]` offset, a fraction without trailing zeros);
/// `24:00:00` with its offset as PostgreSQL's text.
fn timetz(text: &'static [u8]) -> Res<P<'static>> {
    if text.starts_with(b"24:") {
        return Ok(P::Str(Cow::Borrowed(text)));
    }
    let k = text.iter().rposition(|b| *b == b'+' || *b == b'-').ok_or_else(|| refused("a timetz's text has no offset"))?;
    let (clock_text, off_text) = (&text[..k], &text[k..]);
    clock(clock_text)?; // checked as psycopg reads it
    let off = offset(off_text)?;
    let mut out = Vec::with_capacity(clock_text.len() + 9);
    out.extend_from_slice(clock_text);
    if let Some(dot) = clock_text.iter().position(|b| *b == b'.') {
        // isoformat's six digits, then temporal_text's trailing zeros dropped
        let frac = &clock_text[dot + 1..];
        let kept = frac.iter().rposition(|b| *b != b'0').map_or(0, |p| p + 1);
        out.truncate(clock_text.len() - frac.len() + kept);
        if kept == 0 {
            out.pop();
        }
    }
    let a = off.unsigned_abs();
    out.push(if off < 0 { b'-' } else { b'+' });
    out.extend_from_slice(format!("{:02}:{:02}", a / 3600, a % 3600 / 60).as_bytes());
    if a % 60 != 0 {
        out.extend_from_slice(format!(":{:02}", a % 60).as_bytes());
    }
    Ok(P::Str(Cow::Owned(out)))
}

/// interval in the postgres IntervalStyle (the driver's _PgIntervalLoader, psycopg's pattern):
/// `[N year[s]] [N mon[s]] [N day[s]] [[+-]H:M:S[.f]]`, as the IR interval: a timedelta (P::Td)
/// when it has no months and a timedelta says its fields back, else its fields (P::Iv).
fn interval(text: &[u8]) -> Res<P<'static>> {
    let s = ascii(text)?;
    let mut rest = s;
    let mut unit = |names: &[&str]| -> Res<i64> {
        let Some((num, after)) = rest.split_once(' ') else { return Ok(0) };
        let after = after.trim_start();
        let word_end = after.find(|c: char| !c.is_ascii_alphabetic()).unwrap_or(after.len());
        if !names.contains(&&after[..word_end]) {
            return Ok(0);
        }
        let n: i64 = num.trim_start_matches('+').parse().map_err(|_| refused(format!("can't parse interval {s:?}")))?;
        rest = after[word_end..].trim_start();
        Ok(n)
    };
    let years = unit(&["year", "years"])?;
    let months = unit(&["mon", "mons"])?;
    let days = unit(&["day", "days"])?;
    let mut micros = 0i64;
    if !rest.is_empty() {
        let (neg, t) = match rest.as_bytes()[0] {
            b'-' => (true, &rest[1..]),
            b'+' => (false, &rest[1..]),
            _ => (false, rest),
        };
        let mut parts = t.splitn(3, ':');
        let bad = || refused(format!("can't parse interval {s:?}"));
        let h: i64 = parts.next().ok_or_else(bad)?.parse().map_err(|_| bad())?;
        let m: i64 = parts.next().ok_or_else(bad)?.parse().map_err(|_| bad())?;
        let sec = parts.next().ok_or_else(bad)?;
        let (whole, frac) = sec.split_once('.').unwrap_or((sec, ""));
        let whole: i64 = whole.parse().map_err(|_| bad())?;
        let mut f = 0i64;
        for (k, d) in frac.bytes().take(6).enumerate() {
            if !d.is_ascii_digit() {
                return Err(bad());
            }
            f += (d - b'0') as i64 * 10i64.pow(5 - k as u32);
        }
        micros = ((h * 60 + m) * 60 + whole) * 1_000_000 + f;
        if neg {
            micros = -micros;
        }
    }
    let months = 12 * years + months;
    // ir_types.interval_value: a timedelta when it has no months and says the same fields back
    const MAX_DAYS: i64 = 999_999_999;
    if months == 0 && days.abs() <= MAX_DAYS {
        let total = days as i128 * DAY_US as i128 + micros as i128;
        let (d, us) = (total.abs() / DAY_US as i128, total.abs() % DAY_US as i128);
        let back = if total < 0 { (-(d as i64), -(us as i64)) } else { (d as i64, us as i64) };
        if back == (days, micros) {
            if d > MAX_DAYS as i128 {
                return Err(refused(format!("interval {s:?} is past a timedelta")));
            }
            return Ok(P::Td(total));
        }
    }
    Ok(P::Iv(months, days, micros))
}

/// An array's text (psycopg's array loader, elements by `elem`'s rule): `{...}`, nested for each
/// dimension, `delim` between elements and between dimensions, a `[lo:hi]=` bound prefix left off,
/// NULL a null, a quoted element unescaped.
fn array(elem: i64, delim: u8, text: &'static [u8], tz: Aware, arena: &mut Arena) -> Res<P<'static>> {
    let mut at = 0;
    if text.first() == Some(&b'[') {
        at = text.iter().position(|b| *b == b'=').ok_or_else(|| refused("not an array's text"))? + 1;
    }
    let (v, end) = level(elem, delim, text, at, tz, arena)?;
    if end != text.len() {
        return Err(refused("not an array's text"));
    }
    Ok(v)
}

fn level(elem: i64, delim: u8, text: &'static [u8], mut at: usize, tz: Aware, arena: &mut Arena) -> Res<(P<'static>, usize)> {
    let bad = || refused("not an array's text");
    if text.get(at) != Some(&b'{') {
        return Err(bad());
    }
    at += 1;
    let mut items = Vec::new();
    if text.get(at) == Some(&b'}') {
        return Ok((P::List(items), at + 1));
    }
    loop {
        match text.get(at) {
            Some(b'{') => {
                let (v, next) = level(elem, delim, text, at, tz, arena)?;
                items.push(v);
                at = next;
            }
            Some(b'"') => {
                at += 1;
                let start = at;
                let mut escaped = false;
                while at < text.len() && text[at] != b'"' {
                    if text[at] == b'\\' {
                        escaped = true;
                        at += 1;
                    }
                    at += 1;
                }
                if at >= text.len() {
                    return Err(bad());
                }
                let raw = &text[start..at];
                at += 1;
                let element = if escaped {
                    let s0 = arena.buf.len();
                    let mut k = 0;
                    while k < raw.len() {
                        if raw[k] == b'\\' {
                            k += 1;
                        }
                        arena.extend(&raw[k..k + 1])?;
                        k += 1;
                    }
                    arena.since(s0)
                } else {
                    raw
                };
                items.push(cell(elem, element, tz, arena, true)?);
            }
            Some(_) => {
                let start = at;
                while at < text.len() && text[at] != delim && text[at] != b'}' {
                    at += 1;
                }
                let token = &text[start..at];
                items.push(if token == b"NULL" { P::None } else { cell(elem, token, tz, arena, true)? });
            }
            None => return Err(bad()),
        }
        match text.get(at) {
            Some(&c) if c == delim => at += 1,
            Some(b'}') => return Ok((P::List(items), at + 1)),
            _ => return Err(bad()),
        }
    }
}
