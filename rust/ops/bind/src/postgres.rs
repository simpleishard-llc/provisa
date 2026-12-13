// REQ-2404: bound values as PostgreSQL is sent them, each with the bytes, the format and the type
// psycopg gives it (`%(pN)s`): a null, text and an array in text form, every other value but a
// decimal in binary.

use std::fmt::Write;
use std::sync::Arc;

use ops_pgexec::Values;

use crate::{literal, Refusal, Value};

/// An integer of more digits is none Python reads (`sys.int_info.default_max_str_digits`).
const MAX_DIGITS: usize = 4300;

const UNKNOWN: u32 = 0;
const NUMERIC: u32 = 1700;

/// `values`, `$1` first, and the type of each. The text is UTF-8: for a connection whose
/// `Facts::raw_readable` holds. Refused with the number of a value psycopg refuses, or whose form
/// is Python's to say.
pub fn wire(values: &[Value]) -> Result<(Values, Arc<[u32]>), Refusal> {
    let mut sent = Values::with_capacity(values.len());
    let mut types = Vec::with_capacity(values.len());
    for (at, value) in values.iter().enumerate() {
        types.push(push(value, &mut sent).ok_or(Refusal::Wire(at + 1))?);
    }
    Ok((sent, types.into()))
}

/// Adds `value` to `sent` and gives its type.
fn push(value: &Value, sent: &mut Values) -> Option<u32> {
    let mut binary = |bytes: &[u8], oid| {
        sent.push(Some(bytes), true);
        oid
    };
    Some(match value {
        Value::Bool(b) => binary(&[u8::from(*b)], 16),
        Value::Int(n) => match (i16::try_from(*n), i32::try_from(*n)) {
            (Ok(n), _) => binary(&n.to_be_bytes(), 21),
            (_, Ok(n)) => binary(&n.to_be_bytes(), 23),
            _ => binary(&n.to_be_bytes(), 20),
        },
        Value::Float(x) => binary(&x.to_be_bytes(), 701),
        Value::Bytes(bytes) => binary(bytes, 17),
        Value::Number(digits) => binary(&numeric(integer(digits)?), NUMERIC),
        Value::Decimal(digits) => text(decimal(digits)?, NUMERIC, sent),
        Value::Null => {
            sent.push(None, false);
            UNKNOWN
        }
        Value::Text(value) | Value::Json(value) => text(no_nul(value)?, UNKNOWN, sent),
        Value::List(values) => {
            let mut kind = None;
            kind_of(values, &mut kind)?;
            let mut out = String::new();
            array(values, &mut out)?;
            text(&out, kind.map_or(UNKNOWN, Kind::array), sent)
        }
    })
}

fn text(value: &str, oid: u32, sent: &mut Values) -> u32 {
    sent.push(Some(value.as_bytes()), false);
    oid
}

/// PostgreSQL's text holds no NUL, and psycopg refuses one.
fn no_nul(value: &str) -> Option<&str> {
    (!value.contains('\0')).then_some(value)
}

/// The digits of an integer Python reads.
fn integer(digits: &str) -> Option<&str> {
    (digits.len() <= MAX_DIGITS && literal::is_integer(digits)).then_some(digits)
}

/// The digits of a finite decimal.
fn decimal(digits: &str) -> Option<&str> {
    literal::is_number(digits).then_some(digits)
}

/// What an array holds. Integers of any size are one kind, the widest of them.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Kind {
    Bool,
    Text,
    Bytes,
    Float,
    Decimal,
    Int2,
    Int4,
    Int8,
    /// Past 64 bits.
    Integer,
}

impl Kind {
    /// The type of an array of it. One of text is of unknown type, as text is, and takes the
    /// column's.
    fn array(self) -> u32 {
        match self {
            Self::Bool => 1000,
            Self::Text => UNKNOWN,
            Self::Bytes => 1001,
            Self::Float => 1022,
            Self::Int2 => 1005,
            Self::Int4 => 1007,
            Self::Int8 => 1016,
            Self::Decimal | Self::Integer => 1231,
        }
    }
}

/// Widens `kind` to the values of `values` and of the lists in it. None for values of two kinds,
/// which psycopg puts in no array.
fn kind_of(values: &[Value], kind: &mut Option<Kind>) -> Option<()> {
    for value in values {
        let own = match value {
            Value::Null => continue,
            Value::List(values) => {
                kind_of(values, kind)?;
                continue;
            }
            Value::Bool(_) => Kind::Bool,
            Value::Text(_) | Value::Json(_) => Kind::Text,
            Value::Bytes(_) => Kind::Bytes,
            Value::Float(_) => Kind::Float,
            Value::Int(n) if i16::try_from(*n).is_ok() => Kind::Int2,
            Value::Int(n) if i32::try_from(*n).is_ok() => Kind::Int4,
            Value::Int(_) => Kind::Int8,
            Value::Number(digits) => integer(digits).map(|_| Kind::Integer)?,
            Value::Decimal(digits) => decimal(digits).map(|_| Kind::Decimal)?,
        };
        *kind = Some(match *kind {
            None => own,
            Some(held) if held == own || held.min(own) >= Kind::Int2 => held.max(own),
            Some(_) => return None,
        });
    }
    Some(())
}

/// `values` as PostgreSQL's array text.
fn array(values: &[Value], out: &mut String) -> Option<()> {
    out.push('{');
    for (at, value) in values.iter().enumerate() {
        if at > 0 {
            out.push(',');
        }
        match value {
            Value::Null => out.push_str("NULL"),
            Value::Bool(b) => out.push(if *b { 't' } else { 'f' }),
            Value::Int(n) => write!(out, "{n}").expect("a String takes what is written to it"),
            Value::Float(x) => literal::float(*x, out),
            Value::Number(digits) | Value::Decimal(digits) => out.push_str(digits),
            Value::Text(text) | Value::Json(text) => element(no_nul(text)?, out),
            Value::Bytes(bytes) => {
                // bytea's hex text, its backslash escaped for the array.
                out.push_str("\"\\\\x");
                for byte in bytes.iter() {
                    write!(out, "{byte:02x}").expect("a String takes what is written to it");
                }
                out.push('"');
            }
            Value::List(values) => array(values, out)?,
        }
    }
    out.push('}');
    Some(())
}

/// One text of an array: quoted where its bare form would read as another value, or as more.
fn element(text: &str, out: &mut String) {
    let special = |b: u8| matches!(b, b'"' | b'\\' | b'{' | b'}' | b',' | b' ' | b'\t'..=b'\r');
    if !text.is_empty() && !text.eq_ignore_ascii_case("null") && !text.bytes().any(special) {
        return out.push_str(text);
    }
    out.push('"');
    for c in text.chars() {
        if matches!(c, '"' | '\\') {
            out.push('\\');
        }
        out.push(c);
    }
    out.push('"');
}

/// An integer's digits as numeric's binary form: a count of base 10,000 digits, the weight of the
/// first, the sign, the decimals, and the digits.
fn numeric(digits: &str) -> Vec<u8> {
    let (sign, digits) = match digits.strip_prefix('-') {
        Some(digits) => (0x4000, digits),
        None => (0u16, digits),
    };
    let groups: Vec<u16> = digits
        .as_bytes()
        .rchunks(4)
        .rev()
        .map(|group| group.iter().fold(0, |n, b| n * 10 + u16::from(b - b'0')))
        .collect();
    // psycopg counts the digits from the bits, which may be one more than there are.
    let count = (f64::from(bits(&groups)) * std::f64::consts::LOG10_2 / 4.0) as usize + 1;
    let mut out = Vec::with_capacity(8 + 2 * count);
    for head in [count as u16, count as u16 - 1, sign, 0] {
        out.extend_from_slice(&head.to_be_bytes());
    }
    out.resize(8 + 2 * (count - groups.len()), 0);
    for group in &groups {
        out.extend_from_slice(&group.to_be_bytes());
    }
    out
}

/// How many bits the number of these base 10,000 digits has.
fn bits(groups: &[u16]) -> u32 {
    // Base 2^32, the least first.
    let mut limbs: Vec<u32> = Vec::new();
    for group in groups {
        let mut carry = u64::from(*group);
        for limb in &mut limbs {
            carry += u64::from(*limb) * 10_000;
            *limb = carry as u32;
            carry >>= 32;
        }
        if carry > 0 {
            limbs.push(carry as u32);
        }
    }
    limbs
        .last()
        .map_or(0, |top| 32 * limbs.len() as u32 - top.leading_zeros())
}

#[cfg(test)]
mod tests {
    use super::*;

    // tests/unit/test_bind_postgres_wire.py compares every kind with psycopg's own dump. Here is
    // what no Python value is held as.

    fn sent(value: Value) -> Option<(Option<Vec<u8>>, bool, u32)> {
        let (values, types) = wire(&[value]).ok()?;
        let (bytes, binary) = values.iter().next().unwrap();
        Some((bytes.map(<[u8]>::to_vec), binary, types[0]))
    }

    fn json(text: &str) -> Value {
        Value::Json(text.into())
    }

    #[test]
    fn a_json_object_is_its_text() {
        assert_eq!(sent(json("{\"a\": 1}")), Some((Some(b"{\"a\": 1}".to_vec()), false, 0)));
        let list = Value::List(vec![json("{\"a\":1}")]);
        assert_eq!(sent(list), Some((Some(b"{\"{\\\"a\\\":1}\"}".to_vec()), false, 0)));
    }

    #[test]
    fn what_has_no_form_is_refused_by_its_number() {
        for value in [
            Value::Number("1 OR 1=1".into()),
            Value::Number("9".repeat(MAX_DIGITS + 1).into()),
            Value::Text("a\0b".into()),
            Value::Number("1.5".into()),
            Value::Decimal("1 OR 1=1".into()),
            Value::List(vec![Value::Decimal("NaN".into())]),
        ] {
            assert!(matches!(wire(&[Value::Null, value]), Err(Refusal::Wire(2))));
        }
    }
}
