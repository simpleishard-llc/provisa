//! REQ-2404: a kept read's rows as pgwire's DataRow messages, written from the results the
//! compiled execute takes (docs/arch/pgwire-adapter-design.md, section 7), with no Python: what
//! `json_encoder::kept` is for the JSON fronts.
//!
//! The source is asked for one format for the whole result (`ops_pgexec::Format`), chosen from the
//! formats the client's Bind asked for (section 5, "Formats"). A cell asked for in that format is
//! copied as the source sent it, as Python's raw path forwards it; a cell asked for in binary from
//! a result in text is read from its text and written by `pgtypes::convert`, the writer every
//! other row takes. A kept read's columns are of the types Python's raw path copies
//! (`pg_passthrough._OID_TYPE_NAMES`), each told to the client as the source's own.

use std::ffi::{c_int, c_void};
use std::sync::Arc;

use ops_pgexec::libpq::{libpq, Libpq};
use ops_pgexec::{Format, RawResult};

use crate::pgtypes::{self, Bv};
use crate::pyval::{PyVal, RelDelta};
use crate::EncErr;

/// The rows taken from the source at a time: one batch (section 5, "Large answers").
const ROWS: c_int = 65_536;
/// Results of more cells than this are better written off the event loop.
const LONG_CELLS: usize = 20_000;

/// How a column's text is read into the value `pgtypes::convert` writes in binary.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Read {
    /// The text as it is: `convert` reads PostgreSQL's text of the type.
    Text,
    /// `t` or `f` (`convert` would take any text as true).
    Bool,
    /// A whole number.
    Int,
    /// float4out's digits, read as a float4 so the value is the source's own.
    Float4,
    Float8,
    /// byteaout's hex (`\x...`); `convert` wants the bytes.
    Bytea,
    /// interval_out's text with IntervalStyle postgres (`Facts::raw_readable`).
    Interval,
    /// charout's text: the byte itself, `\ooo` for a byte past ASCII, nothing for a zero byte.
    Char,
}

/// A type a kept read's column may be of: its writer, its reader, and whether its two forms are
/// the same bytes (the text family).
fn type_of(oid: u32) -> Option<(Bv, Read, bool)> {
    Some(match oid {
        16 => (Bv::Bool, Read::Bool, false),
        21 => (Bv::Int2, Read::Int, false),
        23 => (Bv::Int4, Read::Int, false),
        20 => (Bv::Int8, Read::Int, false),
        700 => (Bv::Float4, Read::Float4, false),
        701 => (Bv::Float8, Read::Float8, false),
        1700 => (Bv::Numeric, Read::Text, false),
        17 => (Bv::Bytes, Read::Bytea, false),
        1082 => (Bv::Date, Read::Text, false),
        1083 => (Bv::Time, Read::Text, false),
        1266 => (Bv::TimeTz, Read::Text, false),
        1114 => (Bv::Timestamp, Read::Text, false),
        1184 => (Bv::TimestampTz, Read::Text, false),
        1186 => (Bv::Interval, Read::Interval, false),
        114 => (Bv::Json, Read::Text, false),
        3802 => (Bv::Jsonb, Read::Text, false),
        2950 => (Bv::Uuid, Read::Text, false),
        25 | 1043 | 1042 => (Bv::Text, Read::Text, true),
        19 => (Bv::Name, Read::Text, true),
        // "char"'s binary form is its byte, its text is not: not of the text family here.
        18 => (Bv::Char, Read::Char, false),
        _ => return None,
    })
}

/// Why a read is not written here: Python's.
#[derive(Debug, PartialEq, Eq)]
pub struct NotKept(pub String);

/// Why rows were not written.
#[derive(Debug, PartialEq, Eq)]
pub enum Unwritten {
    /// The result is not as the read's own was: nothing of these rows is written.
    Python,
    /// A cell could not be written, in these words.
    Refused(String),
}

impl From<EncErr> for Unwritten {
    fn from(e: EncErr) -> Self {
        Self::Refused(match e {
            EncErr::Overflow(m) | EncErr::Value(m) | EncErr::Type(m) | EncErr::NoDirectWriter(m) => m,
        })
    }
}

/// The format of each of `count` columns, from a Bind's result-format codes: none for text in
/// every column, one for every column, or one for each.
pub fn asked(codes: &[i16], count: usize) -> Result<Vec<Format>, NotKept> {
    let format = |code: &i16| match code {
        0 => Ok(Format::Text),
        1 => Ok(Format::Binary),
        _ => Err(NotKept(format!("result format code {code}"))),
    };
    match codes.len() {
        0 => Ok(vec![Format::Text; count]),
        1 => Ok(vec![format(&codes[0])?; count]),
        n if n == count => codes.iter().map(format).collect(),
        n => Err(NotKept(format!("{n} result format codes for {count} columns"))),
    }
}

/// A column as RowDescription tells it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Column {
    pub name: String,
    pub oid: u32,
    pub typmod: i32,
}

/// The RowDescription message of `columns`, each in its `formats` (none: text, as a Describe of a
/// statement tells them), as buenavista's `send_row_description` writes it: no table, no
/// attribute number, no type length.
pub fn row_description(columns: &[Column], formats: Option<&[Format]>) -> Vec<u8> {
    let mut out = vec![b'T', 0, 0, 0, 0];
    out.extend_from_slice(&(columns.len() as i16).to_be_bytes());
    for (j, column) in columns.iter().enumerate() {
        out.extend_from_slice(column.name.as_bytes());
        out.push(0);
        out.extend_from_slice(&0i32.to_be_bytes());
        out.extend_from_slice(&0i16.to_be_bytes());
        out.extend_from_slice(&column.oid.to_be_bytes());
        out.extend_from_slice(&0i16.to_be_bytes());
        out.extend_from_slice(&column.typmod.to_be_bytes());
        let format = formats.map_or(Format::Text, |f| f[j]);
        out.extend_from_slice(&(format.code() as i16).to_be_bytes());
    }
    let len = (out.len() - 1) as i32;
    out[1..5].copy_from_slice(&len.to_be_bytes());
    out
}

/// How one column's cells are written.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Cell {
    /// As the source sent them.
    Copied,
    /// Read from the source's text, written in binary.
    Converted(Bv, Read),
}

/// A kept read's rows as one Bind asked for them.
#[derive(Debug)]
pub struct KeptRead {
    /// Each column's type oid, the source's own and the one the client is told.
    oids: Vec<u32>,
    /// The format the source is asked for.
    result: Format,
    cells: Vec<Cell>,
}

impl KeptRead {
    /// The rows of a read whose columns are of `oids`, asked for in `formats` (`asked`).
    pub fn new(oids: Vec<u32>, formats: &[Format]) -> Result<Self, NotKept> {
        if formats.len() != oids.len() {
            return Err(NotKept(format!("{} formats for {} columns", formats.len(), oids.len())));
        }
        let types = oids
            .iter()
            .map(|oid| type_of(*oid).ok_or_else(|| NotKept(format!("a column of type oid {oid}"))))
            .collect::<Result<Vec<_>, _>>()?;
        let asks = |f: Format| formats.iter().all(|asked| *asked == f);
        // Section 5, "Formats": one format in every column is the source's; binary but in columns
        // of the text family is binary, whose text is the same bytes; any other mix is text.
        let result = if asks(Format::Text) {
            Format::Text
        } else if formats.iter().zip(&types).all(|(f, (_, _, same))| *f == Format::Binary || *same) {
            Format::Binary
        } else {
            Format::Text
        };
        let cells = formats
            .iter()
            .zip(&types)
            .map(|(f, (bv, read, same))| match (result, *f) {
                (Format::Text, Format::Binary) if !*same => Cell::Converted(*bv, *read),
                _ => Cell::Copied,
            })
            .collect();
        Ok(Self { oids, result, cells })
    }

    /// The format the source is asked for (`Statement::result`).
    pub fn result(&self) -> Format {
        self.result
    }

    /// The most rows a result given to `KeptWriter::push` may hold.
    pub fn rows_at_a_time(&self) -> c_int {
        ROWS
    }

    /// Its next answer, begun.
    pub fn open(self: Arc<Self>) -> KeptWriter {
        KeptWriter { read: self, rows: 0 }
    }

    /// The DataRow messages of `rows`, appended to `out`; how many. Nothing of them is left in
    /// `out` when one is not written, as the Arrow writers leave nothing of a batch that fails.
    fn write(&self, rows: &impl Rows, out: &mut Vec<u8>) -> Result<u64, Unwritten> {
        let start = out.len();
        let written = self.write_rows(rows, out);
        if written.is_err() {
            out.truncate(start);
        }
        written
    }

    fn write_rows(&self, rows: &impl Rows, out: &mut Vec<u8>) -> Result<u64, Unwritten> {
        let same = rows.width() == self.oids.len()
            && (0..self.oids.len()).all(|j| rows.oid(j) == self.oids[j] && rows.format(j) == self.result.code());
        if !same {
            return Err(Unwritten::Python);
        }
        let count = rows.len();
        let width = self.cells.len() as i16;
        let mut value = Vec::new();
        for i in 0..count {
            let message = out.len();
            out.push(b'D');
            out.extend_from_slice(&[0; 4]);
            out.extend_from_slice(&width.to_be_bytes());
            for (j, cell) in self.cells.iter().enumerate() {
                let Some(bytes) = rows.cell(i, j) else {
                    out.extend_from_slice(&(-1i32).to_be_bytes());
                    continue;
                };
                let bytes = match cell {
                    Cell::Copied => bytes,
                    Cell::Converted(bv, read) => {
                        value.clear();
                        pgtypes::convert(*bv, true, &read_text(*read, bytes)?, &mut value)?;
                        &value[..]
                    }
                };
                out.extend_from_slice(&(bytes.len() as i32).to_be_bytes());
                out.extend_from_slice(bytes);
            }
            let len = (out.len() - message - 1) as i32;
            out[message + 1..message + 5].copy_from_slice(&len.to_be_bytes());
        }
        Ok(count as u64)
    }
}

/// One answer being written.
pub struct KeptWriter {
    read: Arc<KeptRead>,
    rows: u64,
}

impl KeptWriter {
    /// Writes the DataRow messages of `rows` to `out`.
    pub fn push(&mut self, rows: &RawResult, out: &mut Vec<u8>) -> Result<(), Unwritten> {
        let pq = libpq().map_err(|_| Unwritten::Python)?;
        self.rows += self.read.write(&Pq { pq, at: rows.as_ptr() }, out)?;
        Ok(())
    }

    /// Ends the answer, once every row has been pushed: how many rows were written. A DataRow
    /// message needs nothing after the last.
    pub fn finish(&mut self) -> u64 {
        self.rows
    }

    /// Whether `rows` are better written off the event loop.
    pub fn is_long(&self, rows: &RawResult) -> bool {
        libpq().is_ok_and(|pq| rows.rows(pq) * self.read.cells.len() > LONG_CELLS)
    }

    /// How many rows `rows` holds.
    pub fn count(&self, rows: &RawResult) -> u64 {
        libpq().map_or(0, |pq| rows.rows(pq) as u64)
    }
}

/// A result's cells, as libpq gives them.
trait Rows {
    fn width(&self) -> usize;
    fn len(&self) -> usize;
    fn oid(&self, column: usize) -> u32;
    /// libpq's format code of the column.
    fn format(&self, column: usize) -> c_int;
    /// The cell's bytes; None for NULL.
    fn cell(&self, row: usize, column: usize) -> Option<&[u8]>;
}

/// A live `PGresult` of `pq`.
struct Pq {
    pq: &'static Libpq,
    at: *const c_void,
}

impl Rows for Pq {
    fn width(&self) -> usize {
        // SAFETY: a live PGresult (`KeptWriter::push` holds it).
        unsafe { (self.pq.nfields)(self.at) as usize }
    }

    fn len(&self) -> usize {
        // SAFETY: as above.
        unsafe { (self.pq.ntuples)(self.at) as usize }
    }

    fn oid(&self, column: usize) -> u32 {
        // SAFETY: as above, a column within PQnfields.
        unsafe { (self.pq.ftype)(self.at, column as c_int) }
    }

    fn format(&self, column: usize) -> c_int {
        // SAFETY: as above.
        unsafe { (self.pq.fformat)(self.at, column as c_int) }
    }

    fn cell(&self, row: usize, column: usize) -> Option<&[u8]> {
        let (i, j) = (row as c_int, column as c_int);
        // SAFETY: as above, a cell within PQntuples and PQnfields; PQgetvalue's bytes are the
        // result's and live as long as it does, which outlives this borrow.
        unsafe {
            if (self.pq.getisnull)(self.at, i, j) != 0 {
                return None;
            }
            let at = (self.pq.getvalue)(self.at, i, j) as *const u8;
            Some(std::slice::from_raw_parts(at, (self.pq.getlength)(self.at, i, j) as usize))
        }
    }
}

fn utf8(bytes: &[u8]) -> Result<&str, EncErr> {
    std::str::from_utf8(bytes).map_err(|e| EncErr::Value(e.to_string()))
}

/// The value of a cell's text, as `convert` writes it in binary.
fn read_text(read: Read, bytes: &[u8]) -> Result<PyVal, EncErr> {
    let text = utf8(bytes)?;
    // REQ-2087: the message reaches the client and the log, so it never holds the value
    let bad = |what: &str| EncErr::Value(format!("invalid input syntax for type {what}"));
    Ok(match read {
        Read::Text => PyVal::Str(text.into()),
        Read::Bool => match text {
            "t" => PyVal::Bool(true),
            "f" => PyVal::Bool(false),
            _ => return Err(bad("boolean")),
        },
        Read::Int => PyVal::Int(text.parse().map_err(|_| bad("integer"))?),
        Read::Float4 => PyVal::Float(f64::from(text.parse::<f32>().map_err(|_| bad("real"))?)),
        Read::Float8 => PyVal::Float(text.parse().map_err(|_| bad("double precision"))?),
        Read::Bytea => {
            let hex = text.strip_prefix("\\x").ok_or_else(|| bad("bytea in hex"))?.as_bytes();
            if hex.len() % 2 != 0 {
                return Err(bad("bytea"));
            }
            let nibble = |c: u8| (c as char).to_digit(16).map(|d| d as u8).ok_or_else(|| bad("bytea"));
            PyVal::Bytes(hex.chunks(2).map(|p| Ok(nibble(p[0])? << 4 | nibble(p[1])?)).collect::<Result<_, EncErr>>()?)
        }
        Read::Interval => {
            let (months, days, micros) = interval_of_text(text).ok_or_else(|| bad("interval"))?;
            PyVal::Interval(RelDelta {
                years: 0,
                months: 0,
                days: 0,
                hours: 0,
                minutes: 0,
                seconds: 0,
                microseconds: 0,
                exact: Some((months, days, micros)),
            })
        }
        Read::Char => {
            let byte = match bytes {
                [] => 0,
                [b'\\', a, b, c] if [a, b, c].iter().all(|d| (b'0'..=b'7').contains(d)) => {
                    (a - b'0') << 6 | (b - b'0') << 3 | (c - b'0')
                }
                [b] if b.is_ascii() => *b,
                _ => return Err(bad("\"char\"")),
            };
            PyVal::Str(char::from(byte).to_string())
        }
    })
}

/// interval_out's text with IntervalStyle postgres (`1 year -2 mons +3 days -04:05:06.5`,
/// `infinity`): (months, days, microseconds), as interval_send writes them.
fn interval_of_text(text: &str) -> Option<(i64, i64, i64)> {
    match text {
        "infinity" => return Some((i32::MAX.into(), i32::MAX.into(), i64::MAX)),
        "-infinity" => return Some((i32::MIN.into(), i32::MIN.into(), i64::MIN)),
        _ => {}
    }
    let (mut months, mut days, mut micros) = (0i64, 0i64, 0i64);
    let mut words = text.split(' ');
    while let Some(word) = words.next() {
        if word.contains(':') {
            micros = micros.checked_add(clock_of_interval(word)?)?;
            continue;
        }
        let n: i64 = word.parse().ok()?;
        match words.next()? {
            "year" | "years" => months = months.checked_add(n.checked_mul(12)?)?,
            "mon" | "mons" => months = months.checked_add(n)?,
            "day" | "days" => days = days.checked_add(n)?,
            _ => return None,
        }
    }
    Some((months, days, micros))
}

/// `[+-]H:MM:SS[.ffffff]`, hours of any count, as its signed microseconds.
fn clock_of_interval(word: &str) -> Option<i64> {
    let (sign, rest) = match word.as_bytes().first()? {
        b'-' => (-1, &word[1..]),
        b'+' => (1, &word[1..]),
        _ => (1, word),
    };
    let mut parts = rest.splitn(3, ':');
    let (hours, minutes, seconds) = (parts.next()?, parts.next()?, parts.next()?);
    let (seconds, fraction) = seconds.split_once('.').unwrap_or((seconds, ""));
    let digits = |s: &str| !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit());
    if !digits(hours) || minutes.len() != 2 || seconds.len() != 2 || !digits(minutes) || !digits(seconds) {
        return None;
    }
    if fraction.len() > 6 || (!fraction.is_empty() && !digits(fraction)) {
        return None;
    }
    let fraction: i128 = if fraction.is_empty() { 0 } else { format!("{fraction:0<6}").parse().ok()? };
    let number = |s: &str| s.parse::<i128>().ok();
    let clock = number(hours)?.checked_mul(3_600_000_000)?
        + number(minutes)? * 60_000_000
        + number(seconds)? * 1_000_000
        + fraction;
    i64::try_from(sign * clock).ok()
}

#[cfg(test)]
mod tests;
