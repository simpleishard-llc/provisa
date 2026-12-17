// A cell's value by its column's rule: what PyMySQL's converter makes of the cell's text
// (pymysql.converters, with the driver's TIMESTAMP rule), told as parts, so the Python driver's
// rows and the encoders' reader (myraw.rs) are built from one reading. Each fallback is PyMySQL's
// own: a DATETIME, TIMESTAMP, DATE or TIME that is no date or duration is its text.

use crate::result::Rule;

/// A wall-clock date and time.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Civil {
    pub year: i32,
    pub month: u8,
    pub day: u8,
    pub hour: u8,
    pub minute: u8,
    pub second: u8,
    pub micro: u32,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Value<'a> {
    Null,
    Int(i128),
    Float(f64),
    /// A Decimal's text, as `Decimal(text)` reads it: an optional sign, digits, a point.
    Decimal(&'a str),
    /// `utc`: the TIMESTAMP rule's instant in UTC; else a naive datetime.
    DateTime(Civil, bool),
    Date(i32, u8, u8),
    /// A TIME: a duration in microseconds.
    Duration(i128),
    Text(&'a str),
    Bytes(&'a [u8]),
}

/// Why a cell cannot be read: what PyMySQL would raise for it.
pub type Refusal = String;

fn ascii(raw: &[u8]) -> Result<&str, Refusal> {
    if raw.is_ascii() {
        // SAFETY-free: ASCII is UTF-8.
        Ok(std::str::from_utf8(raw).expect("ASCII is UTF-8"))
    } else {
        Err("'ascii' codec can't decode the value".into())
    }
}

/// `int(text)`: surrounding whitespace, a sign, digits with single underscores between them.
pub fn python_int(text: &str) -> Option<i128> {
    let t = text.trim_matches(|c: char| c.is_ascii_whitespace());
    let (neg, digits) = match t.as_bytes().first()? {
        b'-' => (true, &t[1..]),
        b'+' => (false, &t[1..]),
        _ => (false, t),
    };
    if digits.is_empty() || digits.starts_with('_') || digits.ends_with('_') || digits.contains("__") {
        return None;
    }
    let mut v: i128 = 0;
    for b in digits.bytes() {
        match b {
            b'_' => continue,
            b'0'..=b'9' => v = v.checked_mul(10)?.checked_add((b - b'0') as i128)?,
            _ => return None,
        }
    }
    Some(if neg { -v } else { v })
}

/// A run of 1 to `most` ASCII digits at the start of `s`, all of the run (a regex `\d{1,n}`
/// followed by a literal), or None.
fn field(s: &[u8], most: usize, then: Option<&[u8]>) -> Option<(u32, usize)> {
    let run = s.iter().take_while(|b| b.is_ascii_digit()).count();
    let take = run.min(most);
    if take == 0 {
        return None;
    }
    match then {
        // the literal must follow the digits taken; a longer run cannot be split to reach it
        Some(lits) => {
            if run > most || !s.get(take).is_some_and(|c| lits.contains(c)) {
                return None;
            }
        }
        None => {}
    }
    let v = s[..take].iter().fold(0u32, |v, b| v * 10 + (b - b'0') as u32);
    Some((v, take))
}

/// `(?:.(\d{1,6}))?` at the start of `s`: the fraction's microseconds (`_convert_second_fraction`).
fn fraction(s: &[u8]) -> u32 {
    if s.len() < 2 || s[0] == b'\n' || !s[1].is_ascii_digit() {
        return 0;
    }
    let digits: Vec<u8> = s[1..].iter().take_while(|b| b.is_ascii_digit()).take(6).copied().collect();
    let mut v = 0u32;
    for i in 0..6 {
        v = v * 10 + digits.get(i).map_or(0, |d| (d - b'0') as u32);
    }
    v
}

fn days_in(year: i32, month: u8) -> u8 {
    match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        _ if (year % 4 == 0 && year % 100 != 0) || year % 400 == 0 => 29,
        _ => 28,
    }
}

fn valid_date(y: i128, m: i128, d: i128) -> Option<(i32, u8, u8)> {
    if !(1..=9999).contains(&y) || !(1..=12).contains(&m) {
        return None;
    }
    let (y, m) = (y as i32, m as u8);
    if d < 1 || d > days_in(y, m) as i128 {
        return None;
    }
    Some((y, m, d as u8))
}

/// `convert_date`: `date(*[int(x) for x in text.split("-", 2)])`, or the text.
fn date<'a>(text: &'a str) -> Result<Value<'a>, Refusal> {
    let parts: Vec<&str> = text.splitn(3, '-').collect();
    let ints: Option<Vec<i128>> = parts.iter().map(|p| python_int(p)).collect();
    let Some(ints) = ints else { return Ok(Value::Text(text)) };
    if ints.len() != 3 {
        // date() given fewer than three numbers raises TypeError, which PyMySQL does not catch.
        return Err(format!("a date of {} parts: {text:?}", ints.len()));
    }
    Ok(match valid_date(ints[0], ints[1], ints[2]) {
        Some((y, m, d)) => Value::Date(y, m, d),
        None => Value::Text(text),
    })
}

/// `convert_datetime`.
fn datetime<'a>(text: &'a str, utc: bool) -> Result<Value<'a>, Refusal> {
    let s = text.as_bytes();
    let parsed = (|| {
        let (y, a) = field(s, 4, Some(b"-"))?;
        let (mo, b) = field(&s[a + 1..], 2, Some(b"-"))?;
        let at = a + 1 + b + 1;
        let (d, c) = field(&s[at..], 2, Some(b"T "))?;
        let at = at + c + 1;
        let (h, e) = field(&s[at..], 2, Some(b":"))?;
        let at = at + e + 1;
        let (mi, f) = field(&s[at..], 2, Some(b":"))?;
        let at = at + f + 1;
        let (sec, g) = field(&s[at..], 2, None)?;
        let micro = fraction(&s[at + g..]);
        Some((y, mo, d, h, mi, sec, micro))
    })();
    let Some((y, mo, d, h, mi, sec, micro)) = parsed else { return date(text) };
    match valid_date(y as i128, mo as i128, d as i128) {
        Some((year, month, day)) if h < 24 && mi < 60 && sec < 60 => Ok(Value::DateTime(
            Civil { year, month, day, hour: h as u8, minute: mi as u8, second: sec as u8, micro },
            utc,
        )),
        _ => date(text),
    }
}

/// `convert_timedelta`.
fn duration(text: &str) -> Value<'_> {
    let s = text.as_bytes();
    let parsed = (|| {
        let neg = s.first() == Some(&b'-');
        let at = neg as usize;
        let (h, a) = field(&s[at..], 3, Some(b":"))?;
        let at = at + a + 1;
        let (m, b) = field(&s[at..], 2, Some(b":"))?;
        let at = at + b + 1;
        let (sec, c) = field(&s[at..], 2, None)?;
        let micro = fraction(&s[at + c..]);
        let us = ((h as i128 * 60 + m as i128) * 60 + sec as i128) * 1_000_000 + micro as i128;
        Some(if neg { -us } else { us })
    })();
    match parsed {
        Some(us) => Value::Duration(us),
        None => Value::Text(text),
    }
}

/// The value PyMySQL's converter makes of `raw` (None: SQL NULL) by `rule`.
pub fn read(rule: Rule, raw: Option<&[u8]>) -> Result<Value<'_>, Refusal> {
    let Some(raw) = raw else { return Ok(Value::Null) };
    Ok(match rule {
        Rule::Bytes => Value::Bytes(raw),
        Rule::Text => Value::Text(std::str::from_utf8(raw).map_err(|e| format!("'utf-8' codec can't decode the value: {e}"))?),
        Rule::Ascii => Value::Text(ascii(raw)?),
        Rule::Int => {
            let t = ascii(raw)?;
            Value::Int(python_int(t).ok_or_else(|| format!("invalid literal for int() with base 10: {t:?}"))?)
        }
        Rule::Float => {
            let t = ascii(raw)?;
            let trimmed = t.trim_matches(|c: char| c.is_ascii_whitespace());
            Value::Float(trimmed.parse::<f64>().map_err(|_| format!("could not convert string to float: {t:?}"))?)
        }
        Rule::Decimal => {
            let t = ascii(raw)?;
            if decimal_parts(t).is_none() {
                return Err(format!("[<class 'decimal.ConversionSyntax'>] {t:?}"));
            }
            Value::Decimal(t)
        }
        Rule::DateTime => datetime(ascii(raw)?, false)?,
        Rule::Timestamp => datetime(ascii(raw)?, true)?,
        Rule::Date => date(ascii(raw)?)?,
        Rule::Time => duration(ascii(raw)?),
    })
}

/// A decimal's text as `Decimal.as_tuple()` holds it: its sign, its digits with the leading zeros
/// dropped ("0" for zero), and its exponent. None for text that is not `[+-]digits[.digits]`.
pub fn decimal_parts(text: &str) -> Option<(bool, String, i32)> {
    let t = text.trim_matches(|c: char| c.is_ascii_whitespace());
    let (neg, rest) = match t.as_bytes().first()? {
        b'-' => (true, &t[1..]),
        b'+' => (false, &t[1..]),
        _ => (false, t),
    };
    let (int, frac) = match rest.split_once('.') {
        Some((i, f)) => (i, f),
        None => (rest, ""),
    };
    if (int.is_empty() && frac.is_empty()) || !int.bytes().chain(frac.bytes()).all(|b| b.is_ascii_digit()) {
        return None;
    }
    let mut coef: String = int.chars().chain(frac.chars()).collect();
    let lead = coef.len() - coef.trim_start_matches('0').len();
    coef.drain(..lead);
    if coef.is_empty() {
        coef.push('0');
    }
    Some((neg, coef, -(frac.len() as i32)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn civil(year: i32, month: u8, day: u8, hour: u8, minute: u8, second: u8, micro: u32) -> Civil {
        Civil { year, month, day, hour, minute, second, micro }
    }

    // Each case is what pymysql.converters makes of the same text (checked against PyMySQL 1.2).
    #[test]
    fn datetimes_and_their_fallbacks() {
        let r = |t: &'static str| read(Rule::DateTime, Some(t.as_bytes())).unwrap();
        assert_eq!(r("2007-02-25 23:06:20"), Value::DateTime(civil(2007, 2, 25, 23, 6, 20, 0), false));
        assert_eq!(r("2007-02-25T23:06:20"), Value::DateTime(civil(2007, 2, 25, 23, 6, 20, 0), false));
        assert_eq!(r("2007-02-25 23:06:20.5"), Value::DateTime(civil(2007, 2, 25, 23, 6, 20, 500_000), false));
        assert_eq!(r("2007-02-25 23:06:20.000123"), Value::DateTime(civil(2007, 2, 25, 23, 6, 20, 123), false));
        assert_eq!(r("2007-02-31 23:06:20"), Value::Text("2007-02-31 23:06:20"));
        assert_eq!(r("0000-00-00 00:00:00"), Value::Text("0000-00-00 00:00:00"));
        assert_eq!(read(Rule::Timestamp, Some(b"1970-01-01 00:00:01")).unwrap(), Value::DateTime(civil(1970, 1, 1, 0, 0, 1, 0), true));
        assert_eq!(read(Rule::Timestamp, Some(b"0000-00-00 00:00:00")).unwrap(), Value::Text("0000-00-00 00:00:00"));
    }

    #[test]
    fn dates_and_durations() {
        assert_eq!(read(Rule::Date, Some(b"2007-02-26")).unwrap(), Value::Date(2007, 2, 26));
        assert_eq!(read(Rule::Date, Some(b"0000-00-00")).unwrap(), Value::Text("0000-00-00"));
        assert_eq!(read(Rule::Date, Some(b"2007-02-31")).unwrap(), Value::Text("2007-02-31"));
        assert_eq!(read(Rule::Time, Some(b"25:06:17")).unwrap(), Value::Duration(((25 * 60 + 6) * 60 + 17) * 1_000_000));
        assert_eq!(read(Rule::Time, Some(b"-25:06:17")).unwrap(), Value::Duration(-((25 * 60 + 6) * 60 + 17) * 1_000_000));
        assert_eq!(read(Rule::Time, Some(b"-838:59:59.000001")).unwrap(), Value::Duration(-(((838 * 60 + 59) * 60 + 59) * 1_000_000 + 1)));
        assert_eq!(read(Rule::Time, Some(b"random crap")).unwrap(), Value::Text("random crap"));
    }

    #[test]
    fn numbers() {
        assert_eq!(read(Rule::Int, Some(b"18446744073709551615")).unwrap(), Value::Int(18_446_744_073_709_551_615));
        assert_eq!(read(Rule::Int, Some(b"-128")).unwrap(), Value::Int(-128));
        assert_eq!(read(Rule::Float, Some(b"1.7976931348623157e308")).unwrap(), Value::Float(f64::MAX));
        assert_eq!(read(Rule::Float, Some(b"-0")).unwrap(), Value::Float(-0.0));
        assert_eq!(decimal_parts("-0012.340"), Some((true, "12340".into(), -3)));
        assert_eq!(decimal_parts("0.00"), Some((false, "0".into(), -2)));
        assert_eq!(decimal_parts("-0.00"), Some((true, "0".into(), -2)));
        assert_eq!(decimal_parts("12"), Some((false, "12".into(), 0)));
        assert!(read(Rule::Decimal, Some(b"1e5x")).is_err());
        assert_eq!(python_int(" 1_000 "), Some(1000));
        assert_eq!(python_int("1__0"), None);
    }

    #[test]
    fn text_bytes_and_null() {
        assert_eq!(read(Rule::Text, Some("é".as_bytes())).unwrap(), Value::Text("é"));
        assert!(read(Rule::Text, Some(&[0xC3])).is_err());
        assert_eq!(read(Rule::Bytes, Some(&[0, 255])).unwrap(), Value::Bytes(&[0, 255]));
        assert!(read(Rule::Ascii, Some("é".as_bytes())).is_err());
        assert_eq!(read(Rule::Int, None).unwrap(), Value::Null);
    }
}
