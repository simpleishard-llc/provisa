//! REQ-2404: the kept read's DataRow bytes are today's for every type and format
//! (docs/arch/pgwire-adapter-design.md, section 11, job 2). Today a PostgreSQL source's cells
//! reach the client as the source sent them (Python's raw path, `pg_passthrough`), in the format
//! the client asked for; an engine's reach it through the Arrow writers (`encode`). A copied cell
//! is the source's own bytes; a converted one is held both to PostgreSQL's binary form, written
//! out here, and to what the Arrow writers send for the same value.

use std::ffi::c_int;
use std::sync::Arc;

use arrow::array::*;
use arrow::datatypes::*;
use arrow::record_batch::RecordBatch;

use super::*;
use crate::{encode, Framing, Plan, RowWriter};

/// A result as libpq would give it: each column's oid, one format for all, the rows' cells.
struct Fake {
    oids: Vec<u32>,
    format: c_int,
    rows: Vec<Vec<Option<Vec<u8>>>>,
}

impl Rows for Fake {
    fn width(&self) -> usize {
        self.oids.len()
    }
    fn len(&self) -> usize {
        self.rows.len()
    }
    fn oid(&self, column: usize) -> u32 {
        self.oids[column]
    }
    fn format(&self, column: usize) -> c_int {
        let _ = column;
        self.format
    }
    fn cell(&self, row: usize, column: usize) -> Option<&[u8]> {
        self.rows[row][column].as_deref()
    }
}

/// Each DataRow message's cells.
fn cells(mut messages: &[u8]) -> Vec<Vec<Option<Vec<u8>>>> {
    let mut rows = Vec::new();
    while !messages.is_empty() {
        assert_eq!(messages[0], b'D');
        let len = i32::from_be_bytes(messages[1..5].try_into().unwrap()) as usize;
        let (message, rest) = messages.split_at(len + 1);
        crate::check_data_row(message).unwrap();
        let width = i16::from_be_bytes(message[5..7].try_into().unwrap());
        let mut at = 7;
        let mut row = Vec::new();
        for _ in 0..width {
            let n = i32::from_be_bytes(message[at..at + 4].try_into().unwrap());
            at += 4;
            if n < 0 {
                row.push(None);
            } else {
                row.push(Some(message[at..at + n as usize].to_vec()));
                at += n as usize;
            }
        }
        rows.push(row);
        messages = rest;
    }
    rows
}

/// The cells of a column of `oid` asked for in binary, from the source's text: the column beside
/// it, an int4 asked for in text, makes the source answer in text.
fn converted(oid: u32, texts: &[Option<&str>]) -> Vec<Option<Vec<u8>>> {
    let read = KeptRead::new(vec![oid, 23], &[Format::Binary, Format::Text]).unwrap();
    assert_eq!(read.result(), Format::Text);
    assert_eq!(read.cells, vec![Cell::Converted(type_of(oid).unwrap().0, type_of(oid).unwrap().1), Cell::Copied]);
    let rows = texts.iter().map(|t| vec![t.map(|t| t.as_bytes().to_vec()), Some(b"1".to_vec())]).collect();
    let mut out = Vec::new();
    let n = read.write(&Fake { oids: vec![oid, 23], format: 0, rows }, &mut out).unwrap();
    assert_eq!(n as usize, texts.len());
    cells(&out).into_iter().map(|mut row| row.remove(0)).collect()
}

/// What the Arrow writers send of `array` as BVType `bv` in binary: today's bytes for an engine.
fn arrow_binary(bv: &str, array: ArrayRef) -> Vec<Option<Vec<u8>>> {
    let schema = Schema::new(vec![Field::new("c", array.data_type().clone(), true)]);
    let batch = RecordBatch::try_new(Arc::new(schema), vec![array]).unwrap();
    let mut out = Vec::new();
    let plan = Plan::new(&[bv.to_string()], None).unwrap();
    encode(&batch, &plan, &[1], &mut RowWriter::new(Framing::DataRow), &mut out).unwrap();
    cells(&out).into_iter().map(|mut row| row.remove(0)).collect()
}

fn be<const N: usize>(bytes: [u8; N]) -> Option<Vec<u8>> {
    Some(bytes.to_vec())
}

/// Holds the converted cells to PostgreSQL's binary form and to the Arrow writers' bytes.
fn same(oid: u32, texts: &[Option<&str>], postgres: &[Option<Vec<u8>>], arrow: Option<(&str, ArrayRef)>) {
    let ours = converted(oid, texts);
    assert_eq!(ours, postgres, "oid {oid}: PostgreSQL's binary form of {texts:?}");
    if let Some((bv, array)) = arrow {
        assert_eq!(ours, arrow_binary(bv, array), "oid {oid}: the Arrow writers' bytes of {texts:?}");
    }
}

#[test]
fn a_bind_says_each_columns_format() {
    use Format::{Binary as B, Text as T};
    assert_eq!(asked(&[], 2), Ok(vec![T, T]));
    assert_eq!(asked(&[1], 3), Ok(vec![B, B, B]));
    assert_eq!(asked(&[0, 1], 2), Ok(vec![T, B]));
    assert!(asked(&[0, 1], 3).is_err());
    assert!(asked(&[2], 1).is_err());
}

#[test]
fn the_source_is_asked_for_one_format_as_section_5_says() {
    use Format::{Binary as B, Text as T};
    let decide = |oids: &[u32], formats: &[Format]| {
        let read = KeptRead::new(oids.to_vec(), formats).unwrap();
        (read.result(), read.cells)
    };
    // Text in every column (psycopg, every simple Query): text, copied.
    assert_eq!(decide(&[23, 25], &[T, T]), (T, vec![Cell::Copied, Cell::Copied]));
    // Binary in every column (asyncpg): binary, copied.
    assert_eq!(decide(&[23, 25], &[B, B]), (B, vec![Cell::Copied, Cell::Copied]));
    // Binary but in the text family (pgjdbc's `0,1`): binary, copied, a text's forms being one.
    for text in [25, 1043, 1042, 19] {
        assert_eq!(decide(&[text, 23], &[T, B]), (B, vec![Cell::Copied, Cell::Copied]));
    }
    // Any other mix: text, converted where binary is asked.
    assert_eq!(decide(&[23, 1082], &[T, B]), (T, vec![Cell::Copied, Cell::Converted(Bv::Date, Read::Text)]));
    let int = Cell::Converted(Bv::Int4, Read::Int);
    assert_eq!(decide(&[25, 1082, 23], &[B, T, B]), (T, vec![Cell::Copied, Cell::Copied, int]));
    // "char"'s text is not its byte: text, converted.
    assert_eq!(decide(&[18, 23], &[T, B]), (T, vec![Cell::Copied, Cell::Converted(Bv::Int4, Read::Int)]));
}

#[test]
fn a_type_python_does_not_copy_is_not_kept() {
    // int4[], money, inet: outside pg_passthrough._OID_TYPE_NAMES.
    for oid in [1007, 790, 869] {
        assert!(KeptRead::new(vec![23, oid], &[Format::Text, Format::Text]).is_err());
    }
    assert!(KeptRead::new(vec![23], &[]).is_err());
}

#[test]
fn copied_cells_are_the_sources_bytes_framed_as_data_rows() {
    for (format, code) in [(Format::Text, 0), (Format::Binary, 1)] {
        let read = KeptRead::new(vec![23, 25], &[format, format]).unwrap();
        let int: &[u8] = if code == 1 { &[0, 0, 0, 7] } else { b"7" };
        let rows = vec![
            vec![Some(int.to_vec()), Some(b"seven".to_vec())],
            vec![None, Some(Vec::new())],
        ];
        let mut out = Vec::new();
        assert_eq!(read.write(&Fake { oids: vec![23, 25], format: code, rows }, &mut out), Ok(2));
        let mut expected = vec![b'D', 0, 0, 0, (4 + 2 + 4 + int.len() + 4 + 5) as u8, 0, 2];
        expected.extend_from_slice(&(int.len() as i32).to_be_bytes());
        expected.extend_from_slice(int);
        expected.extend_from_slice(&[0, 0, 0, 5]);
        expected.extend_from_slice(b"seven");
        expected.extend_from_slice(&[b'D', 0, 0, 0, 14, 0, 2, 255, 255, 255, 255, 0, 0, 0, 0]);
        assert_eq!(out, expected);
    }
}

#[test]
fn a_result_not_as_the_reads_own_is_pythons() {
    let read = KeptRead::new(vec![23, 25], &[Format::Text, Format::Text]).unwrap();
    let row = || vec![vec![Some(b"1".to_vec()), Some(b"a".to_vec())]];
    let mut out = Vec::new();
    for fake in [
        Fake { oids: vec![20, 25], format: 0, rows: row() },
        Fake { oids: vec![23, 25], format: 1, rows: row() },
        Fake { oids: vec![23], format: 0, rows: vec![vec![Some(b"1".to_vec())]] },
    ] {
        assert_eq!(read.write(&fake, &mut out), Err(Unwritten::Python));
    }
    assert!(out.is_empty());
}

#[test]
fn a_cell_that_cannot_be_read_is_refused() {
    let read = KeptRead::new(vec![17, 23], &[Format::Binary, Format::Text]).unwrap();
    // bytea_output escape, not hex, in the second row: nothing of these rows is left in `out`.
    let rows = vec![
        vec![Some(b"\\x00".to_vec()), Some(b"1".to_vec())],
        vec![Some(b"abc".to_vec()), Some(b"2".to_vec())],
    ];
    let mut out = b"written before".to_vec();
    let fake = Fake { oids: vec![17, 23], format: 0, rows };
    assert!(matches!(read.write(&fake, &mut out), Err(Unwritten::Refused(_))));
    assert_eq!(out, b"written before");
}

#[test]
fn a_cell_refused_is_named_by_its_type_never_its_text() {
    // REQ-2087: the message reaches the client and the log
    for (read, text, said) in [
        (Read::Bool, "zq7731", "invalid input syntax for type boolean"),
        (Read::Int, "zq7731", "invalid input syntax for type integer"),
        (Read::Float4, "zq7731", "invalid input syntax for type real"),
        (Read::Float8, "zq7731", "invalid input syntax for type double precision"),
        (Read::Bytea, "zq7731", "invalid input syntax for type bytea in hex"),
        (Read::Bytea, "\\xzq773", "invalid input syntax for type bytea"),
        (Read::Bytea, "\\xzq7731", "invalid input syntax for type bytea"),
        (Read::Interval, "zq7731", "invalid input syntax for type interval"),
        (Read::Char, "zq7731", "invalid input syntax for type \"char\""),
    ] {
        match read_text(read, text.as_bytes()) {
            Err(EncErr::Value(m)) => assert_eq!(m, said, "{read:?} of {text:?}"),
            other => panic!("{read:?} of {text:?}: {other:?}"),
        }
    }
}

#[test]
fn bool_from_text() {
    let arrow: ArrayRef = Arc::new(BooleanArray::from(vec![Some(true), Some(false), None]));
    same(16, &[Some("t"), Some("f"), None], &[be([1]), be([0]), None], Some(("BOOL", arrow)));
}

#[test]
fn whole_numbers_from_text() {
    let texts = [Some("0"), Some("-32768"), Some("32767")];
    let int2: ArrayRef = Arc::new(Int16Array::from(vec![0, -32768, 32767]));
    same(21, &texts, &[be([0, 0]), be([0x80, 0]), be([0x7f, 0xff])], Some(("SMALLINT", int2)));
    let texts = [Some("0"), Some("-2147483648"), Some("2147483647")];
    let int4: ArrayRef = Arc::new(Int32Array::from(vec![0, i32::MIN, i32::MAX]));
    let pg = [be(0i32.to_be_bytes()), be(i32::MIN.to_be_bytes()), be(i32::MAX.to_be_bytes())];
    same(23, &texts, &pg, Some(("INTEGER", int4)));
    let texts = [Some("-9223372036854775808"), Some("9223372036854775807"), Some("42")];
    let int8: ArrayRef = Arc::new(Int64Array::from(vec![i64::MIN, i64::MAX, 42]));
    let pg = [be(i64::MIN.to_be_bytes()), be(i64::MAX.to_be_bytes()), be(42i64.to_be_bytes())];
    same(20, &texts, &pg, Some(("BIGINT", int8)));
}

#[test]
fn floats_from_text() {
    // float4out's and float8out's shortest digits.
    let values = [1.5f32, -0.1, f32::MAX, 1e-45, f32::INFINITY, f32::NEG_INFINITY, f32::NAN];
    let texts = ["1.5", "-0.1", "3.4028235e+38", "1e-45", "Infinity", "-Infinity", "NaN"].map(Some);
    let pg: Vec<_> = values.iter().map(|v| be(v.to_be_bytes())).collect();
    same(700, &texts, &pg, Some(("REAL", Arc::new(Float32Array::from(values.to_vec())) as ArrayRef)));
    let values = [1.5f64, 0.1, 1e300, -2.5e-300, 5e-324, f64::INFINITY, f64::NAN];
    let texts = ["1.5", "0.1", "1e+300", "-2.5e-300", "5e-324", "Infinity", "NaN"].map(Some);
    let pg: Vec<_> = values.iter().map(|v| be(v.to_be_bytes())).collect();
    same(701, &texts, &pg, Some(("FLOAT", Arc::new(Float64Array::from(values.to_vec())) as ArrayRef)));
}

#[test]
fn numeric_from_text() {
    // numeric_send: ndigits, weight, sign, dscale, base-10000 digits.
    let texts = [Some("1.50"), Some("-123.45"), Some("0.00"), Some("12345678901234567.89")];
    let pg = [
        be([0, 2, 0, 0, 0, 0, 0, 2, 0, 1, 0x13, 0x88]),
        be([0, 2, 0, 0, 0x40, 0, 0, 2, 0, 123, 0x11, 0x94]),
        be([0, 0, 0, 0, 0, 0, 0, 2]),
        be([0, 6, 0, 4, 0, 0, 0, 2, 0, 1, 0x09, 0x29, 0x1a, 0x85, 0, 0x7b, 0x11, 0xd7, 0x22, 0xc4]),
    ];
    let arrow = Decimal128Array::from(vec![150i128, -12345, 0, 1_234_567_890_123_456_789])
        .with_precision_and_scale(38, 2)
        .unwrap();
    same(1700, &texts, &pg, Some(("DECIMAL", Arc::new(arrow) as ArrayRef)));
    let specials = [Some("NaN"), Some("Infinity"), Some("-Infinity")];
    let pg = [
        be([0, 0, 0, 0, 0xc0, 0, 0, 0]),
        be([0, 0, 0, 0, 0xd0, 0, 0, 32]),
        be([0, 0, 0, 0, 0xf0, 0, 0, 32]),
    ];
    same(1700, &specials, &pg, None);
}

#[test]
fn bytea_from_hex() {
    let arrow: ArrayRef = Arc::new(BinaryArray::from(vec![&b""[..], &b"\x00\xff\x7f"[..]]));
    same(17, &[Some("\\x"), Some("\\x00ff7f")], &[be([]), be([0, 0xff, 0x7f])], Some(("BYTES", arrow)));
}

#[test]
fn dates_from_text() {
    let day = |y, m, d| {
        let epoch = chrono::NaiveDate::from_ymd_opt(1970, 1, 1).unwrap();
        (chrono::NaiveDate::from_ymd_opt(y, m, d).unwrap() - epoch).num_days() as i32
    };
    let days = [day(1970, 1, 1), day(2000, 1, 1), day(1, 1, 1), day(-43, 3, 15), day(2026, 12, 26)];
    let texts = ["1970-01-01", "2000-01-01", "0001-01-01", "0044-03-15 BC", "2026-12-26"].map(Some);
    let pg: Vec<_> = days.iter().map(|d| be((d - 10957).to_be_bytes())).collect();
    same(1082, &texts, &pg, Some(("DATE", Arc::new(Date32Array::from(days.to_vec())) as ArrayRef)));
    same(1082, &[Some("infinity"), Some("-infinity")], &[be(i32::MAX.to_be_bytes()), be(i32::MIN.to_be_bytes())], None);
}

#[test]
fn timestamps_from_text() {
    const Y2K: i64 = 946_684_800_000_000;
    let micros = [0i64, 1_234_567, 1_767_323_045_500_000];
    let texts = ["1970-01-01 00:00:00", "1970-01-01 00:00:01.234567", "2026-01-02 03:04:05.5"].map(Some);
    let pg: Vec<_> = micros.iter().map(|m| be((m - Y2K).to_be_bytes())).collect();
    let arrow = TimestampMicrosecondArray::from(micros.to_vec());
    same(1114, &texts, &pg, Some(("TIMESTAMP", Arc::new(arrow) as ArrayRef)));
    same(1114, &[Some("infinity"), Some("-infinity")], &[be(i64::MAX.to_be_bytes()), be(i64::MIN.to_be_bytes())], None);
}

#[test]
fn timestamptz_from_text_in_any_session_zone() {
    const Y2K: i64 = 946_684_800_000_000;
    // The same instants written in the source session's zone: UTC, India, New York's LMT.
    let micros = [0i64, 1_782_864_000_000_000, -2_208_971_038_000_000];
    let texts = ["1970-01-01 00:00:00+00", "2026-07-01 05:30:00+05:30", "1900-01-01 00:00:00-04:56:02"].map(Some);
    let pg: Vec<_> = micros.iter().map(|m| be((m - Y2K).to_be_bytes())).collect();
    let arrow = TimestampMicrosecondArray::from(micros.to_vec()).with_timezone("UTC");
    same(1184, &texts, &pg, Some(("TIMESTAMPTZ", Arc::new(arrow) as ArrayRef)));
}

#[test]
fn times_from_text() {
    let micros = [0i64, 45_296_789_000, 86_399_999_999];
    let texts = ["00:00:00", "12:34:56.789", "23:59:59.999999"].map(Some);
    let pg: Vec<_> = micros.iter().map(|m| be(m.to_be_bytes())).collect();
    same(1083, &texts, &pg, Some(("TIME", Arc::new(Time64MicrosecondArray::from(micros.to_vec())) as ArrayRef)));
    same(1083, &[Some("24:00:00")], &[be(86_400_000_000i64.to_be_bytes())], None);
    // timetz_send: the clock, then the zone in seconds west of UTC.
    let tz = |us: i64, west: i32| {
        let mut b = us.to_be_bytes().to_vec();
        b.extend_from_slice(&west.to_be_bytes());
        Some(b)
    };
    let texts = [Some("12:34:56+05:30"), Some("00:00:00-08"), Some("23:59:59.5+00")];
    same(1266, &texts, &[tz(45_296_000_000, -19_800), tz(0, 28_800), tz(86_399_500_000, 0)], None);
}

#[test]
fn intervals_from_text() {
    // interval_send: microseconds, days, months.
    let iv = |us: i64, d: i32, m: i32| {
        let mut b = us.to_be_bytes().to_vec();
        b.extend_from_slice(&d.to_be_bytes());
        b.extend_from_slice(&m.to_be_bytes());
        Some(b)
    };
    let parts = [(14, 3, 14_706_789_000i64), (-1, -2, -3), (1, -2, 10_800_000_000), (0, 0, 0), (0, 1, 0)];
    let texts = [
        "1 year 2 mons 3 days 04:05:06.789",
        "-1 mons -2 days -00:00:00.000003",
        "1 mon -2 days +03:00:00",
        "00:00:00",
        "1 day",
    ]
    .map(Some);
    let pg: Vec<_> = parts.iter().map(|(m, d, us)| iv(*us, *d, *m)).collect();
    let arrow: Vec<_> = parts.iter().map(|(m, d, us)| IntervalMonthDayNano::new(*m, *d, us * 1000)).collect();
    same(1186, &texts, &pg, Some(("INTERVAL", Arc::new(IntervalMonthDayNanoArray::from(arrow)) as ArrayRef)));
    let edges = [
        Some("-178956970 years -8 mons -2147483648 days -2562047788:00:54.775807"),
        Some("infinity"),
        Some("-infinity"),
    ];
    let pg = [iv(-i64::MAX, i32::MIN, i32::MIN), iv(i64::MAX, i32::MAX, i32::MAX), iv(i64::MIN, i32::MIN, i32::MIN)];
    same(1186, &edges, &pg, None);
}

#[test]
fn json_and_uuid_from_text() {
    let doc = r#"{"a": [1, 2.5, "x"]}"#;
    let arrow: ArrayRef = Arc::new(StringArray::from(vec![doc]));
    same(114, &[Some(doc)], &[Some(doc.as_bytes().to_vec())], Some(("JSON", arrow.clone())));
    let mut jsonb = vec![1];
    jsonb.extend_from_slice(doc.as_bytes());
    same(3802, &[Some(doc)], &[Some(jsonb)], Some(("JSONB", arrow)));
    let id = [0x12, 0x34, 0x56, 0x78, 0x9a, 0xbc, 0xde, 0xf0, 0x01, 0x23, 0x45, 0x67, 0x89, 0xab, 0xcd, 0xef];
    let arrow: ArrayRef = Arc::new(FixedSizeBinaryArray::try_from_iter([id].into_iter()).unwrap());
    same(2950, &[Some("12345678-9abc-def0-0123-456789abcdef")], &[be(id)], Some(("UUID", arrow)));
}

#[test]
fn text_and_char_from_text() {
    // A text's binary form is its text, whichever of the family it is told as.
    for oid in [25, 1043, 1042, 19] {
        let read = KeptRead::new(vec![oid, 1082], &[Format::Binary, Format::Text]).unwrap();
        assert_eq!((read.result(), read.cells[0]), (Format::Text, Cell::Copied));
    }
    // charsend: the byte; charout: `\ooo` past ASCII, nothing for zero.
    let texts = [Some("a"), Some(""), Some("\\201"), Some("\\377")];
    same(18, &texts, &[be([b'a']), be([0]), be([0x81]), be([0xff])], None);
}

#[test]
fn intervals_read_as_interval_out_writes_them() {
    assert_eq!(interval_of_text("2 years"), Some((24, 0, 0)));
    assert_eq!(interval_of_text("-1 years +2 mons"), Some((-10, 0, 0)));
    assert_eq!(interval_of_text("-00:00:01.5"), Some((0, 0, -1_500_000)));
    assert_eq!(interval_of_text("100:00:00"), Some((0, 0, 360_000_000_000)));
    for bad in ["", "1", "1 fortnight", "1:2:3", "00:00:00.1234567", "@ 1 day"] {
        assert_eq!(interval_of_text(bad), None, "{bad:?}");
    }
}

#[test]
fn row_description_as_buenavista_writes_it() {
    let columns = [
        Column { name: "id".into(), oid: 23, typmod: -1 },
        Column { name: "région".into(), oid: 1043, typmod: 24 },
    ];
    // struct.pack("!cih", b"T", len + 6, 2), then each name, b"\0", struct.pack("!ihihih", 0, 0, oid, 0, typmod, fmt).
    let mut expected = vec![b'T', 0, 0, 0, 0, 0, 2];
    expected.extend_from_slice(b"id\0");
    expected.extend_from_slice(&[0, 0, 0, 0, 0, 0, 0, 0, 0, 23, 0, 0, 255, 255, 255, 255, 0, 0]);
    expected.extend_from_slice("région\0".as_bytes());
    expected.extend_from_slice(&[0, 0, 0, 0, 0, 0, 0, 0, 0x04, 0x13, 0, 0, 0, 0, 0, 24, 0, 1]);
    let len = (expected.len() - 1) as u32;
    expected[1..5].copy_from_slice(&len.to_be_bytes());
    assert_eq!(row_description(&columns, Some(&[Format::Text, Format::Binary])), expected);
    // A statement's Describe tells every column in text.
    let text = row_description(&columns, None);
    assert_eq!(text[text.len() - 2..], [0, 0]);
    assert_eq!(text.len(), expected.len());
}
