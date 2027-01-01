//! The bytes of PackStream's values and of Bolt's messages. A value is appended to a buffer; a
//! structure is opened with what comes before the values its caller writes, and closed with what
//! comes after.

/// The most bytes of a message in one chunk.
pub const CHUNK: usize = 16_384;
/// The signature of the message that carries a row.
pub const RECORD: u8 = 0x71;

const NODE: u8 = 0x4E;
const RELATIONSHIP: u8 = 0x52;
const UNBOUND_RELATIONSHIP: u8 = 0x72;
const PATH: u8 = 0x50;
const DATE: u8 = 0x44;
const TIME: u8 = 0x54;
const LOCAL_TIME: u8 = 0x74;
const LOCAL_DATE_TIME: u8 = 0x64;
const DATE_TIME: u8 = 0x49;
const DATE_TIME_ZONE_ID: u8 = 0x69;
const LEGACY_DATE_TIME: u8 = 0x46;
const LEGACY_DATE_TIME_ZONE_ID: u8 = 0x66;
const DURATION: u8 = 0x45;
const POINT_2D: u8 = 0x58;
const POINT_3D: u8 = 0x59;

/// What a version of Bolt makes of a node, a relationship and a date time with a zone.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Form {
    /// Bolt 4: an element has its number alone, and a date time counts the seconds of its own clock.
    V4,
    /// Bolt 5: an element has its number and its element id, the number's text, and a date time
    /// counts the seconds of UTC.
    V5,
}

impl Form {
    /// That of the version `major`; None for one Bolt's values are not written in here.
    pub fn of(major: u8) -> Option<Self> {
        match major {
            4 => Some(Self::V4),
            5 => Some(Self::V5),
            _ => None,
        }
    }
}

pub fn null(out: &mut Vec<u8>) {
    out.push(0xC0);
}

pub fn boolean(out: &mut Vec<u8>, value: bool) {
    out.push(if value { 0xC3 } else { 0xC2 });
}

pub fn int(out: &mut Vec<u8>, value: i64) {
    if (-16..=127).contains(&value) {
        out.push(value as i8 as u8);
    } else if let Ok(value) = i8::try_from(value) {
        out.extend_from_slice(&[0xC8, value as u8]);
    } else if let Ok(value) = i16::try_from(value) {
        out.push(0xC9);
        out.extend_from_slice(&value.to_be_bytes());
    } else if let Ok(value) = i32::try_from(value) {
        out.push(0xCA);
        out.extend_from_slice(&value.to_be_bytes());
    } else {
        out.push(0xCB);
        out.extend_from_slice(&value.to_be_bytes());
    }
}

pub fn float(out: &mut Vec<u8>, value: f64) {
    out.push(0xC1);
    out.extend_from_slice(&value.to_be_bytes());
}

/// The marker of something `len` long: in the marker itself when it is under 16 and `tiny` says
/// how, else after the marker for its width, of the three from `wide`.
fn length(out: &mut Vec<u8>, tiny: Option<u8>, wide: u8, len: usize) {
    match (tiny, len) {
        (Some(tiny), 0..=15) => out.push(tiny | len as u8),
        (_, 0..=0xFF) => out.extend_from_slice(&[wide, len as u8]),
        (_, 0x100..=0xFFFF) => {
            out.push(wide + 1);
            out.extend_from_slice(&(len as u16).to_be_bytes());
        }
        _ => {
            let len = u32::try_from(len).expect("PackStream holds no value of 4 GiB");
            out.push(wide + 2);
            out.extend_from_slice(&len.to_be_bytes());
        }
    }
}

/// A string, `value` its UTF-8.
pub fn text(out: &mut Vec<u8>, value: &[u8]) {
    length(out, Some(0x80), 0xD0, value.len());
    out.extend_from_slice(value);
}

pub fn bytes(out: &mut Vec<u8>, value: &[u8]) {
    length(out, None, 0xCC, value.len());
    out.extend_from_slice(value);
}

/// A list of the `len` values written next.
pub fn list(out: &mut Vec<u8>, len: usize) {
    length(out, Some(0x90), 0xD4, len);
}

/// A map of the `len` entries written next, each its key and its value.
pub fn map(out: &mut Vec<u8>, len: usize) {
    length(out, Some(0xA0), 0xD8, len);
}

fn structure(out: &mut Vec<u8>, tag: u8, fields: u8) {
    out.extend_from_slice(&[0xB0 | fields, tag]);
}

/// The element id of an element: its number's text.
fn element_id(out: &mut Vec<u8>, number: i64) {
    text(out, number.to_string().as_bytes());
}

/// A node, up to its labels (a list) and its properties (a map), which its caller writes.
pub fn open_node(out: &mut Vec<u8>, form: Form, number: i64) {
    structure(out, NODE, if form == Form::V4 { 3 } else { 4 });
    int(out, number);
}

pub fn close_node(out: &mut Vec<u8>, form: Form, number: i64) {
    if form == Form::V5 {
        element_id(out, number);
    }
}

/// The labels of a node of one table: `Domain:Table` is two, `Table` and `Domain`.
pub fn labels(out: &mut Vec<u8>, label: &[u8]) {
    match label.iter().position(|b| *b == b':') {
        Some(at) => {
            list(out, 2);
            text(out, &label[at + 1..]);
            text(out, &label[..at]);
        }
        None if label.is_empty() => list(out, 0),
        None => {
            list(out, 1);
            text(out, label);
        }
    }
}

/// A relationship's number and those of the nodes it starts and ends at.
#[derive(Clone, Copy)]
pub struct Ends {
    pub number: i64,
    pub start: i64,
    pub end: i64,
}

/// A relationship, up to its type (a string) and its properties, which its caller writes.
pub fn open_edge(out: &mut Vec<u8>, form: Form, of: Ends) {
    structure(out, RELATIONSHIP, if form == Form::V4 { 5 } else { 8 });
    for number in [of.number, of.start, of.end] {
        int(out, number);
    }
}

pub fn close_edge(out: &mut Vec<u8>, form: Form, of: Ends) {
    if form == Form::V5 {
        for number in [of.number, of.start, of.end] {
            element_id(out, number);
        }
    }
}

/// A relationship in a path, up to its type and its properties.
pub fn open_unbound(out: &mut Vec<u8>, form: Form, number: i64) {
    structure(out, UNBOUND_RELATIONSHIP, if form == Form::V4 { 3 } else { 4 });
    int(out, number);
}

pub fn close_unbound(out: &mut Vec<u8>, form: Form, number: i64) {
    if form == Form::V5 {
        element_id(out, number);
    }
}

/// A path of the lists written next: its nodes, its relationships and its steps (`steps`).
pub fn path(out: &mut Vec<u8>) {
    structure(out, PATH, 3);
}

/// The steps of a path, `forward` for each of its relationships whether it leaves the node it is
/// reached from: the relationship's place, negative when it does not, and the next node's.
pub fn steps(out: &mut Vec<u8>, forward: impl ExactSizeIterator<Item = bool>) {
    list(out, forward.len() * 2);
    for (at, forward) in (1i64..).zip(forward) {
        int(out, if forward { at } else { -at });
        int(out, at);
    }
}

/// A date, `days` from 1970-01-01.
pub fn date(out: &mut Vec<u8>, days: i64) {
    structure(out, DATE, 1);
    int(out, days);
}

/// A time of day, with its offset from UTC in seconds when it has one.
pub fn time(out: &mut Vec<u8>, micros: i64, offset: Option<i64>) {
    match offset {
        None => {
            structure(out, LOCAL_TIME, 1);
            int(out, micros * 1000);
        }
        Some(offset) => {
            structure(out, TIME, 2);
            int(out, micros * 1000);
            int(out, offset);
        }
    }
}

/// Where a date time is.
#[derive(Clone, Copy)]
pub enum Zone<'a> {
    /// Nowhere: a local one.
    Local,
    /// At an offset from UTC, in microseconds.
    Offset(i64),
    /// In a zone, at the offset it has there then.
    Named(&'a str, i64),
}

/// A date time, `local` the microseconds of its own clock from 1970-01-01T00:00.
pub fn date_time(out: &mut Vec<u8>, form: Form, local: i64, zone: Zone<'_>) {
    let (tag, legacy, offset) = match zone {
        Zone::Local => (LOCAL_DATE_TIME, LOCAL_DATE_TIME, 0),
        Zone::Offset(offset) => (DATE_TIME, LEGACY_DATE_TIME, offset),
        Zone::Named(_, offset) => (DATE_TIME_ZONE_ID, LEGACY_DATE_TIME_ZONE_ID, offset),
    };
    let (tag, micros) = if form == Form::V4 { (legacy, local) } else { (tag, local - offset) };
    structure(out, tag, if matches!(zone, Zone::Local) { 2 } else { 3 });
    int(out, micros.div_euclid(1_000_000));
    int(out, micros.rem_euclid(1_000_000) * 1000);
    match zone {
        Zone::Local => {}
        // Whole seconds, what is left of one dropped.
        Zone::Offset(offset) => int(out, offset / 1_000_000),
        Zone::Named(name, _) => text(out, name.as_bytes()),
    }
}

pub fn duration(out: &mut Vec<u8>, months: i64, days: i64, micros: i64) {
    structure(out, DURATION, 4);
    int(out, months);
    int(out, days);
    int(out, micros.div_euclid(1_000_000));
    int(out, micros.rem_euclid(1_000_000) * 1000);
}

/// A point of two coordinates or of three; false, and nothing written, for any other.
#[must_use]
pub fn point(out: &mut Vec<u8>, srid: i64, coordinates: &[f64]) -> bool {
    let (tag, fields) = match coordinates.len() {
        2 => (POINT_2D, 3),
        3 => (POINT_3D, 4),
        _ => return false,
    };
    structure(out, tag, fields);
    int(out, srid);
    coordinates.iter().for_each(|c| float(out, *c));
    true
}

/// A message of `fields` values, written next.
pub fn message(out: &mut Vec<u8>, signature: u8, fields: u8) {
    structure(out, signature, fields);
}

/// A message to be written to `out` in chunks: where it starts, for `framed`.
pub fn frame(out: &mut Vec<u8>) -> usize {
    let start = out.len();
    out.extend_from_slice(&[0, 0]);
    start
}

/// Puts the message written since `frame` gave `start` in chunks, and ends it.
pub fn framed(out: &mut Vec<u8>, start: usize) {
    let body = start + 2;
    let len = out.len() - body;
    if len <= CHUNK {
        out[start..body].copy_from_slice(&(len as u16).to_be_bytes());
    } else {
        let message = out.split_off(body);
        out.truncate(start);
        for chunk in message.chunks(CHUNK) {
            out.extend_from_slice(&(chunk.len() as u16).to_be_bytes());
            out.extend_from_slice(chunk);
        }
    }
    out.extend_from_slice(&[0, 0]);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn written(write: impl FnOnce(&mut Vec<u8>)) -> Vec<u8> {
        let mut out = Vec::new();
        write(&mut out);
        out
    }

    #[test]
    fn a_whole_number_takes_the_least_width() {
        for (value, expected) in [
            (-16, &[0xF0][..]),
            (127, &[0x7F]),
            (-17, &[0xC8, 0xEF]),
            (-128, &[0xC8, 0x80]),
            (128, &[0xC9, 0x00, 0x80]),
            (-32_768, &[0xC9, 0x80, 0x00]),
            (32_768, &[0xCA, 0x00, 0x00, 0x80, 0x00]),
            (i64::MIN, &[0xCB, 0x80, 0, 0, 0, 0, 0, 0, 0]),
        ] {
            assert_eq!(written(|out| int(out, value)), expected, "{value}");
        }
    }

    #[test]
    fn a_length_takes_the_least_width() {
        let header = |len| written(|out| text(out, &vec![b'a'; len]))[..5].to_vec();
        assert_eq!(header(15)[0], 0x8F);
        assert_eq!(header(16)[..2], [0xD0, 16]);
        assert_eq!(header(255)[..2], [0xD0, 255]);
        assert_eq!(header(256)[..3], [0xD1, 1, 0]);
        assert_eq!(header(65_536), [0xD2, 0, 1, 0, 0]);
        assert_eq!(written(|out| bytes(out, b"")), [0xCC, 0]);
        assert_eq!(written(|out| list(out, 16)), [0xD4, 16]);
        assert_eq!(written(|out| map(out, 256)), [0xD9, 1, 0]);
    }

    #[test]
    fn an_element_of_bolt_4_has_no_element_id() {
        let node = |form| {
            written(|out| {
                open_node(out, form, 7);
                labels(out, b"D:T");
                map(out, 0);
                close_node(out, form, 7);
            })
        };
        assert_eq!(node(Form::V4), b"\xB3N\x07\x92\x81T\x81D\xA0");
        assert_eq!(node(Form::V5), b"\xB4N\x07\x92\x81T\x81D\xA0\x817");
        let edge = |form| {
            written(|out| {
                let of = Ends { number: 9, start: 7, end: 8 };
                open_edge(out, form, of);
                text(out, b"R");
                map(out, 0);
                close_edge(out, form, of);
            })
        };
        assert_eq!(edge(Form::V4), b"\xB5R\x09\x07\x08\x81R\xA0");
        assert_eq!(edge(Form::V5), b"\xB8R\x09\x07\x08\x81R\xA0\x819\x817\x818");
        let unbound = |form| {
            written(|out| {
                open_unbound(out, form, 9);
                text(out, b"R");
                map(out, 0);
                close_unbound(out, form, 9);
            })
        };
        assert_eq!(unbound(Form::V4), b"\xB3r\x09\x81R\xA0");
        assert_eq!(unbound(Form::V5), b"\xB4r\x09\x81R\xA0\x819");
    }

    #[test]
    fn a_date_time_of_bolt_4_counts_the_seconds_of_its_own_clock() {
        const HOUR: i64 = 3_600_000_000;
        let at = |form, zone| written(|out| date_time(out, form, HOUR + 5, zone));
        let clock = |tag, seconds: &[u8], zone: &[u8]| [&[0xB3, tag], seconds, &[0xC9, 0x13, 0x88], zone].concat();
        let (hour, none) = (&[0xC9, 0x0E, 0x10][..], &[0][..]);
        assert_eq!(at(Form::V5, Zone::Offset(HOUR)), clock(b'I', none, hour));
        assert_eq!(at(Form::V4, Zone::Offset(HOUR)), clock(b'F', hour, hour));
        assert_eq!(at(Form::V5, Zone::Named("A/B", HOUR)), clock(b'i', none, b"\x83A/B"));
        assert_eq!(at(Form::V4, Zone::Named("A/B", HOUR)), clock(b'f', hour, b"\x83A/B"));
        assert_eq!(at(Form::V4, Zone::Local), at(Form::V5, Zone::Local));
    }

    #[test]
    fn a_long_message_is_in_chunks() {
        for len in [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, CHUNK * 2, CHUNK * 3 + 5] {
            let message: Vec<u8> = (0..len).map(|i| i as u8).collect();
            let mut out = b"before".to_vec();
            let start = frame(&mut out);
            out.extend_from_slice(&message);
            framed(&mut out, start);
            let mut expected = b"before".to_vec();
            for chunk in message.chunks(CHUNK) {
                expected.extend_from_slice(&(chunk.len() as u16).to_be_bytes());
                expected.extend_from_slice(chunk);
            }
            if len == 0 {
                expected.extend_from_slice(&[0, 0]);
            }
            expected.extend_from_slice(&[0, 0]);
            assert_eq!(out, expected, "{len}");
        }
    }
}
