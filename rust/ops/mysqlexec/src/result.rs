// A statement's columns and rows as the server sent them: each cell the text protocol's bytes, in
// one buffer, never a value of any language. Each column carries the rule PyMySQL reads it by
// (pymysql.connections.MySQLResult._get_descriptions: its encoding and its converter), which the
// encoders' reader (rust/encoders/json myraw.rs) and the Python driver's rows both follow.

use std::sync::Arc;

use crate::wire::lenenc_str;
use crate::{Error, Result};

/// pymysql.constants.FIELD_TYPE, the ones a rule names.
pub mod field_type {
    pub const DECIMAL: u8 = 0;
    pub const TINY: u8 = 1;
    pub const SHORT: u8 = 2;
    pub const LONG: u8 = 3;
    pub const FLOAT: u8 = 4;
    pub const DOUBLE: u8 = 5;
    pub const TIMESTAMP: u8 = 7;
    pub const LONGLONG: u8 = 8;
    pub const INT24: u8 = 9;
    pub const DATE: u8 = 10;
    pub const TIME: u8 = 11;
    pub const DATETIME: u8 = 12;
    pub const YEAR: u8 = 13;
    pub const VARCHAR: u8 = 15;
    pub const BIT: u8 = 16;
    pub const JSON: u8 = 245;
    pub const NEWDECIMAL: u8 = 246;
    pub const TINY_BLOB: u8 = 249;
    pub const MEDIUM_BLOB: u8 = 250;
    pub const LONG_BLOB: u8 = 251;
    pub const BLOB: u8 = 252;
    pub const VAR_STRING: u8 = 253;
    pub const STRING: u8 = 254;
    pub const GEOMETRY: u8 = 255;
}

/// The binary charset's number: a text type in it is bytes.
pub const BINARY: u16 = 63;

/// How a column's cell is read, as PyMySQL reads it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Rule {
    /// ASCII, then `int`: the integer types and YEAR.
    Int,
    /// ASCII, then `float`: FLOAT and DOUBLE.
    Float,
    /// ASCII, then `Decimal`.
    Decimal,
    /// ASCII, then `convert_datetime`: a naive datetime, or the text when it is no date.
    DateTime,
    /// The datetime as `DateTime`, read as its instant in UTC (the driver's `_timestamp_in_utc`).
    Timestamp,
    /// ASCII, then `convert_date`.
    Date,
    /// ASCII, then `convert_timedelta`: a duration, or the text.
    Time,
    /// UTF-8 text, no converter: the text types in a charset, and JSON whatever its charset.
    Text,
    /// The bytes: a text type in the binary charset (BINARY, BLOB, BIT, GEOMETRY).
    Bytes,
    /// ASCII text, no converter: a type PyMySQL has no converter for (ENUM, SET, NULL, ...).
    Ascii,
}

impl Rule {
    /// pymysql: JSON by the connection's encoding; a text type by it, or as bytes in the binary
    /// charset; any other type ASCII, through its converter.
    pub fn of(type_code: u8, charset: u16) -> Rule {
        use field_type::*;
        match type_code {
            JSON => Rule::Text,
            BIT | BLOB | LONG_BLOB | MEDIUM_BLOB | STRING | TINY_BLOB | VAR_STRING | VARCHAR | GEOMETRY => {
                if charset == BINARY {
                    Rule::Bytes
                } else {
                    Rule::Text
                }
            }
            TINY | SHORT | LONG | LONGLONG | INT24 | YEAR => Rule::Int,
            FLOAT | DOUBLE => Rule::Float,
            DECIMAL | NEWDECIMAL => Rule::Decimal,
            TIMESTAMP => Rule::Timestamp,
            DATETIME => Rule::DateTime,
            DATE => Rule::Date,
            TIME => Rule::Time,
            _ => Rule::Ascii,
        }
    }

    /// The rule's name, as the Python driver's rows read it.
    pub fn name(self) -> &'static str {
        match self {
            Rule::Int => "int",
            Rule::Float => "float",
            Rule::Decimal => "decimal",
            Rule::DateTime => "datetime",
            Rule::Timestamp => "timestamp",
            Rule::Date => "date",
            Rule::Time => "time",
            Rule::Text => "text",
            Rule::Bytes => "bytes",
            Rule::Ascii => "ascii",
        }
    }
}

/// A column definition (pymysql.protocol.FieldDescriptorPacket).
#[derive(Clone, Debug)]
pub struct Column {
    pub name: String,
    pub type_code: u8,
    pub charset: u16,
    pub length: u32,
    pub flags: u16,
    pub decimals: u8,
    pub rule: Rule,
}

impl Column {
    pub fn parse(data: &[u8]) -> Result<Column> {
        let mut at = 0;
        let mut text = [(0usize, 0usize); 6];
        for slot in &mut text {
            let (range, next) = lenenc_str(data, at)?;
            *slot = range.ok_or_else(|| Error::malformed("a NULL in a column definition"))?;
            at = next;
        }
        let (s, e) = text[4];
        let name = std::str::from_utf8(&data[s..e])
            .map_err(|_| Error::malformed("a column name that is not UTF-8"))?
            .to_owned();
        // a length (0x0c), then the fixed fields
        let fixed = data.get(at + 1..at + 1 + 10).ok_or_else(|| Error::malformed("a short column definition"))?;
        let charset = u16::from_le_bytes([fixed[0], fixed[1]]);
        let length = u32::from_le_bytes([fixed[2], fixed[3], fixed[4], fixed[5]]);
        let type_code = fixed[6];
        let flags = u16::from_le_bytes([fixed[7], fixed[8]]);
        let decimals = fixed[9];
        Ok(Column { name, type_code, charset, length, flags, decimals, rule: Rule::of(type_code, charset) })
    }
}

const NULL: (usize, usize) = (usize::MAX, 0);

/// Rows of one result as they arrived: each cell's bytes in one buffer. A batch of a streamed
/// result is one of these; so is a whole result read at once.
#[derive(Debug)]
pub struct RawResult {
    columns: Arc<[Column]>,
    buf: Vec<u8>,
    cells: Vec<(usize, usize)>,
    rows: usize,
}

impl RawResult {
    pub fn new(columns: Arc<[Column]>) -> Self {
        RawResult { columns, buf: Vec::new(), cells: Vec::new(), rows: 0 }
    }

    pub fn columns(&self) -> &Arc<[Column]> {
        &self.columns
    }

    pub fn width(&self) -> usize {
        self.columns.len()
    }

    pub fn rows(&self) -> usize {
        self.rows
    }

    pub fn bytes(&self) -> usize {
        self.buf.len()
    }

    /// Row `r`'s cell `c`: its bytes, None for SQL NULL.
    pub fn cell(&self, r: usize, c: usize) -> Option<&[u8]> {
        let (start, len) = self.cells[r * self.columns.len() + c];
        if start == usize::MAX {
            None
        } else {
            Some(&self.buf[start..start + len])
        }
    }

    /// A text-protocol row packet's cells, appended.
    pub fn push_row(&mut self, packet: &[u8]) -> Result<()> {
        let base = self.buf.len();
        self.buf.extend_from_slice(packet);
        self.index_row(base)
    }

    /// Where the next packet is read to, so a row is copied once, from the socket's buffer.
    pub(crate) fn buf_mut(&mut self) -> &mut Vec<u8> {
        &mut self.buf
    }

    /// The row packet at `base..` of the buffer, indexed. A row of fewer cells than columns is
    /// refused: PyMySQL would hand on a short row, which no reader of a result takes.
    pub(crate) fn index_row(&mut self, base: usize) -> Result<()> {
        let packet = &self.buf[base..];
        let mut at = 0;
        for _ in 0..self.columns.len() {
            if at >= packet.len() {
                self.cells.truncate(self.rows * self.columns.len());
                self.buf.truncate(base);
                return Err(Error::malformed("a row with fewer values than columns"));
            }
            let (range, next) = lenenc_str(packet, at)?;
            self.cells.push(match range {
                None => NULL,
                Some((s, e)) => (base + s, e - s),
            });
            at = next;
        }
        self.rows += 1;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wire::put_lenenc;

    fn column(name: &str, type_code: u8, charset: u16) -> Vec<u8> {
        let mut out = Vec::new();
        for s in ["def", "db", "t", "t", name, name] {
            put_lenenc(&mut out, s.len() as u64);
            out.extend_from_slice(s.as_bytes());
        }
        out.push(0x0c);
        out.extend_from_slice(&charset.to_le_bytes());
        out.extend_from_slice(&11u32.to_le_bytes());
        out.push(type_code);
        out.extend_from_slice(&1u16.to_le_bytes());
        out.push(2);
        out.extend_from_slice(&[0, 0]);
        out
    }

    #[test]
    fn a_column_definition_reads_its_name_type_and_rule() {
        let c = Column::parse(&column("amount", field_type::NEWDECIMAL, 63)).unwrap();
        assert_eq!((c.name.as_str(), c.type_code, c.charset, c.length, c.flags, c.decimals), ("amount", 246, 63, 11, 1, 2));
        assert_eq!(c.rule, Rule::Decimal);
    }

    #[test]
    fn each_type_has_pymysqls_rule() {
        use field_type::*;
        assert_eq!(Rule::of(JSON, BINARY), Rule::Text);
        assert_eq!(Rule::of(BLOB, BINARY), Rule::Bytes);
        assert_eq!(Rule::of(BLOB, 45), Rule::Text);
        assert_eq!(Rule::of(BIT, BINARY), Rule::Bytes);
        assert_eq!(Rule::of(STRING, 45), Rule::Text);
        assert_eq!(Rule::of(GEOMETRY, BINARY), Rule::Bytes);
        assert_eq!(Rule::of(YEAR, BINARY), Rule::Int);
        assert_eq!(Rule::of(LONGLONG, BINARY), Rule::Int);
        assert_eq!(Rule::of(DOUBLE, BINARY), Rule::Float);
        assert_eq!(Rule::of(TIMESTAMP, BINARY), Rule::Timestamp);
        assert_eq!(Rule::of(DATETIME, BINARY), Rule::DateTime);
        assert_eq!(Rule::of(TIME, BINARY), Rule::Time);
        assert_eq!(Rule::of(DATE, BINARY), Rule::Date);
        // ENUM, SET and NULL have no converter: ASCII text
        for t in [247u8, 248, 6, 14] {
            assert_eq!(Rule::of(t, BINARY), Rule::Ascii, "{t}");
        }
    }

    #[test]
    fn a_row_keeps_each_cell_and_null() {
        let cols: Arc<[Column]> = vec![
            Column::parse(&column("a", field_type::LONG, 63)).unwrap(),
            Column::parse(&column("b", field_type::VAR_STRING, 45)).unwrap(),
        ]
        .into();
        let mut r = RawResult::new(cols);
        r.push_row(&[2, b'4', b'2', 0xFB]).unwrap();
        r.push_row(&[0xFB, 3, b'a', b'b', b'c']).unwrap();
        assert_eq!(r.rows(), 2);
        assert_eq!(r.cell(0, 0), Some(&b"42"[..]));
        assert_eq!(r.cell(0, 1), None);
        assert_eq!(r.cell(1, 0), None);
        assert_eq!(r.cell(1, 1), Some(&b"abc"[..]));
        assert!(r.push_row(&[1, b'1']).is_err());
    }
}
