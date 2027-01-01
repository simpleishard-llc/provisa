// What Python's own conversions give and raise: `str`, `repr`, `int`, `float`, the mapping's
// boolean, and an exception as its host words one (`<type>: <message>`).

use std::borrow::Cow;

use crate::unicode::{NOT_PRINTABLE, ZEROS};
use crate::value::{codes, push, size_of, Kind, Text, Value, MOST_DIGITS};

/// A failure, named and worded as the exception Python raises for it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Raised {
    pub kind: Cow<'static, str>,
    pub text: String,
}

impl Raised {
    pub fn new(kind: &'static str, text: impl Into<String>) -> Self {
        Self {
            kind: Cow::Borrowed(kind),
            text: text.into(),
        }
    }

    pub fn value(text: impl Into<String>) -> Self {
        Self::new("ValueError", text)
    }

    /// A value `column` was given that is not of its type `kind`, in the words of the API caller's
    /// flattener (provisa/api_source/flattener.py): the column and its type, never the value.
    pub fn not_of_type(column: &str, kind: &str) -> Self {
        Self::value(format!(
            "column {} was given a value that is not of type {kind}",
            repr_text(column.as_bytes())
        ))
    }

    /// `KeyError(key)`, whose message is its key's repr.
    pub fn key(key: &str) -> Self {
        Self::new("KeyError", repr_text(key.as_bytes()))
    }

    pub fn said(&self) -> String {
        format!("{}: {}", self.kind, self.text)
    }
}

pub fn type_name(value: &Value) -> &'static str {
    match value {
        Value::Null => "NoneType",
        Value::Bool(_) => "bool",
        Value::Int(_) | Value::Big(_) => "int",
        Value::Float(_) => "float",
        Value::Str(_) => "str",
        Value::List(_) => "list",
        Value::Map(_) => "dict",
        Value::Named(Kind::Decimal, _) => "Decimal",
        Value::Named(Kind::DateTime, _) => "datetime",
        Value::Named(Kind::Date, _) => "date",
    }
}

/// `repr(f)`: the shortest digits that read back as `f`, with an exponent below 1e-4 and from 1e16.
pub fn float_text(f: f64) -> String {
    if f.is_nan() {
        return "nan".into();
    }
    if f.is_infinite() {
        return if f > 0.0 { "inf".into() } else { "-inf".into() };
    }
    let written = format!("{f:e}");
    let (digits, exponent) = written
        .split_once('e')
        .expect("a float written with its exponent");
    let exponent: i32 = exponent.parse().expect("an exponent is a number");
    if (-4..16).contains(&exponent) {
        let plain = format!("{f}");
        return if plain.contains('.') {
            plain
        } else {
            plain + ".0"
        };
    }
    let sign = if exponent < 0 { '-' } else { '+' };
    format!("{digits}e{sign}{:02}", exponent.abs())
}

/// The text a log or an error shows for WTF-8 `text`: a lone surrogate, which no text a message
/// is sent in holds, as its escape.
pub fn shown(text: &[u8]) -> String {
    match std::str::from_utf8(text) {
        Ok(text) => text.to_owned(),
        Err(_) => codes(text)
            .map(|c| char::from_u32(c).map_or_else(|| format!("\\u{c:04x}"), String::from))
            .collect(),
    }
}

/// `str(value)`, as WTF-8.
pub fn str_of<'v>(value: &'v Value) -> Cow<'v, [u8]> {
    match value {
        Value::Str(text) => Cow::Borrowed(text.as_ref()),
        Value::Big(digits) => Cow::Borrowed(digits.as_bytes()),
        Value::Named(Kind::DateTime, text) => Cow::Owned(text.replacen('T', " ", 1).into_bytes()),
        Value::Named(_, text) => Cow::Borrowed(text.as_bytes()),
        _ => Cow::Owned(repr(value).into_bytes()),
    }
}

/// `str(value)` where a surrogate cannot be sent: shown as its escape.
pub fn string(value: &Value) -> String {
    shown(&str_of(value))
}

/// `repr(value)`.
pub fn repr(value: &Value) -> String {
    let mut out = String::new();
    write_repr(value, &mut out);
    out
}

fn write_repr(value: &Value, out: &mut String) {
    match value {
        Value::Null => out.push_str("None"),
        Value::Bool(b) => out.push_str(if *b { "True" } else { "False" }),
        Value::Int(i) => out.push_str(&i.to_string()),
        Value::Big(digits) => out.push_str(digits),
        Value::Float(f) => out.push_str(&float_text(*f)),
        Value::Str(text) => out.push_str(&repr_text(text)),
        Value::List(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                write_repr(item, out);
            }
            out.push(']');
        }
        Value::Map(map) => {
            out.push('{');
            for (i, (key, item)) in map.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                out.push_str(&repr_text(key));
                out.push_str(": ");
                write_repr(item, out);
            }
            out.push('}');
        }
        Value::Named(kind, text) => {
            let kind = match kind {
                Kind::Decimal => "Decimal",
                Kind::DateTime => "datetime.datetime",
                Kind::Date => "datetime.date",
            };
            out.push_str(&format!("{kind}('{text}')"));
        }
    }
}

fn printable(code: u32) -> bool {
    match code {
        0x20..=0x7e => true,
        0..=0x7f => false,
        _ => {
            let after = NOT_PRINTABLE.partition_point(|(_, last)| *last < code);
            NOT_PRINTABLE
                .get(after)
                .is_none_or(|(first, _)| code < *first)
        }
    }
}

/// `repr(text)`.
pub fn repr_text(text: &[u8]) -> String {
    let quote = if text.contains(&b'\'') && !text.contains(&b'"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::from(quote);
    for code in codes(text) {
        match char::from_u32(code) {
            Some(c) if c == quote || c == '\\' => out.extend(['\\', c]),
            Some('\n') => out.push_str("\\n"),
            Some('\r') => out.push_str("\\r"),
            Some('\t') => out.push_str("\\t"),
            Some(c) if printable(code) => out.push(c),
            _ if code < 0x100 => out.push_str(&format!("\\x{code:02x}")),
            _ if code < 0x10000 => out.push_str(&format!("\\u{code:04x}")),
            _ => out.push_str(&format!("\\U{code:08x}")),
        }
    }
    out.push(quote);
    out
}

/// `repr(bytes)`.
pub fn repr_bytes(bytes: &[u8]) -> String {
    let quote = if bytes.contains(&b'\'') && !bytes.contains(&b'"') {
        b'"'
    } else {
        b'\''
    };
    let mut out = format!("b{}", quote as char);
    for &b in bytes {
        match b {
            b'\n' => out.push_str("\\n"),
            b'\r' => out.push_str("\\r"),
            b'\t' => out.push_str("\\t"),
            _ if b == quote || b == b'\\' => out.extend(['\\', b as char]),
            0x20..=0x7e => out.push(b as char),
            _ => out.push_str(&format!("\\x{b:02x}")),
        }
    }
    out.push(quote as char);
    out
}

// -- numbers ------------------------------------------------------------------------------------------

pub fn too_many_digits(digits: usize) -> Raised {
    Raised::value(format!(
        "Exceeds the limit ({MOST_DIGITS} digits) for integer string conversion: value has {digits} digits; \
         use sys.set_int_max_str_digits() to increase the limit"
    ))
}

fn is_space(code: u32) -> bool {
    matches!(code, 0x09..=0x0d | 0x1c..=0x20 | 0x85 | 0xa0 | 0x1680 | 0x2000..=0x200a | 0x2028 | 0x2029 | 0x202f | 0x205f | 0x3000)
}

/// `text.strip()`.
pub fn strip(text: &[u8]) -> &[u8] {
    let (mut at, mut first, mut end) = (0, None, 0);
    for code in codes(text) {
        let next = at + size_of(code);
        if !is_space(code) {
            first = first.or(Some(at));
            end = next;
        }
        at = next;
    }
    first.map_or(&[], |first| &text[first..end])
}

/// Number text as `int` and `float` read it: stripped, its digits ASCII ones, each underscore
/// between two digits taken out. None where a character no number holds is in it.
fn number_text(text: &[u8]) -> Option<String> {
    let mut plain = String::with_capacity(text.len());
    for code in codes(strip(text)) {
        let c = match code {
            0..=0x7f => code as u8 as char,
            _ => {
                let zero = ZEROS[..ZEROS.partition_point(|z| *z <= code)].last()?;
                char::from_digit(code - zero, 10)?
            }
        };
        plain.push(c);
    }
    if plain.contains('_') {
        let b = plain.as_bytes();
        let digit = |i: Option<usize>| i.and_then(|i| b.get(i)).is_some_and(u8::is_ascii_digit);
        if (0..b.len()).any(|i| b[i] == b'_' && !(digit(i.checked_sub(1)) && digit(Some(i + 1)))) {
            return None;
        }
        plain.retain(|c| c != '_');
    }
    Some(plain)
}

fn int_of_text(text: &[u8]) -> Result<Value<'static>, Raised> {
    let refused = || {
        Raised::value(format!(
            "invalid literal for int() with base 10: {}",
            repr_text(text)
        ))
    };
    let plain = number_text(text).ok_or_else(refused)?;
    let (minus, digits) = match plain.as_bytes().first() {
        Some(b'-') => (true, &plain[1..]),
        Some(b'+') => (false, &plain[1..]),
        _ => (false, &plain[..]),
    };
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return Err(refused());
    }
    if digits.len() > MOST_DIGITS {
        return Err(too_many_digits(digits.len()));
    }
    let digits = digits.trim_start_matches('0');
    if digits.is_empty() {
        return Ok(Value::Int(0));
    }
    let written = if minus {
        format!("-{digits}")
    } else {
        digits.to_owned()
    };
    Ok(written
        .parse()
        .map_or_else(|_| Value::Big(Cow::Owned(written)), Value::Int))
}

fn int_of_float(f: f64) -> Result<Value<'static>, Raised> {
    if f.is_nan() {
        return Err(Raised::value("cannot convert float NaN to integer"));
    }
    if f.is_infinite() {
        return Err(Raised::new(
            "OverflowError",
            "cannot convert float infinity to integer",
        ));
    }
    let whole = f.trunc();
    if (-(2f64.powi(63))..2f64.powi(63)).contains(&whole) {
        return Ok(Value::Int(whole as i64));
    }
    Ok(Value::Big(Cow::Owned(format!("{whole:.0}"))))
}

/// `int(value)`: an `Int` or a `Big`.
pub fn int_of<'v>(value: &'v Value) -> Result<Value<'v>, Raised> {
    match value {
        Value::Int(i) => Ok(Value::Int(*i)),
        Value::Big(digits) => Ok(Value::Big(Cow::Borrowed(digits))),
        Value::Bool(b) => Ok(Value::Int(i64::from(*b))),
        Value::Float(f) => int_of_float(*f),
        Value::Str(text) => int_of_text(text),
        _ => Err(Raised::new(
            "TypeError",
            format!(
                "int() argument must be a string, a bytes-like object or a real number, not '{}'",
                type_name(value)
            ),
        )),
    }
}

/// `float(text)`.
pub fn float_of_text(text: &[u8]) -> Result<f64, Raised> {
    let refused = || {
        Raised::value(format!(
            "could not convert string to float: {}",
            repr_text(text)
        ))
    };
    let plain = number_text(text).ok_or_else(refused)?;
    let named = plain.trim_start_matches(['+', '-']).to_ascii_lowercase();
    let word = matches!(named.as_str(), "nan" | "inf" | "infinity");
    if !word
        && plain
            .bytes()
            .any(|b| !matches!(b, b'0'..=b'9' | b'+' | b'-' | b'.' | b'e' | b'E'))
    {
        return Err(refused());
    }
    plain.parse().map_err(|_| refused())
}

/// `float(value)`.
pub fn float_of(value: &Value) -> Result<f64, Raised> {
    match value {
        Value::Float(f) => Ok(*f),
        Value::Int(i) => Ok(*i as f64),
        Value::Bool(b) => Ok(f64::from(u8::from(*b))),
        Value::Str(text) => float_of_text(text),
        Value::Big(digits) => match digits.parse::<f64>() {
            Ok(f) if f.is_finite() => Ok(f),
            _ => Err(Raised::new(
                "OverflowError",
                "int too large to convert to float",
            )),
        },
        _ => Err(Raised::new(
            "TypeError",
            format!(
                "float() argument must be a string or a real number, not '{}'",
                type_name(value)
            ),
        )),
    }
}

/// A boolean column's value, as the mapping reads one: xsd:boolean's four words among them.
pub fn bool_of(value: &Value) -> Result<bool, Raised> {
    match value {
        Value::Bool(b) => return Ok(*b),
        Value::Int(i) => return Ok(*i != 0),
        Value::Big(_) => return Ok(true),
        Value::Str(text) => match strip(text).to_ascii_lowercase().as_slice() {
            b"true" | b"1" => return Ok(true),
            b"false" | b"0" => return Ok(false),
            _ => {}
        },
        _ => {}
    }
    Err(Raised::value(format!("{} is not a boolean", repr(value))))
}

// -- text and bytes -------------------------------------------------------------------------------------

/// `text.encode(...)` refusing what `encoding` cannot hold: the run of characters it stops at.
fn encode_refused(
    text: &[u8],
    encoding: &str,
    held: impl Fn(u32) -> bool,
    reason: &str,
) -> Option<Raised> {
    let start = codes(text).position(|c| !held(c))?;
    let run: Vec<u32> = codes(text).skip(start).take_while(|c| !held(*c)).collect();
    let said = if let [one] = run[..] {
        let escape = match one {
            0..=0xff => format!("\\x{one:02x}"),
            0x100..=0xffff => format!("\\u{one:04x}"),
            _ => format!("\\U{one:08x}"),
        };
        format!(
            "'{encoding}' codec can't encode character '{escape}' in position {start}: {reason}"
        )
    } else {
        let end = start + run.len() - 1;
        format!("'{encoding}' codec can't encode characters in position {start}-{end}: {reason}")
    };
    Some(Raised::new("UnicodeEncodeError", said))
}

/// `text` as UTF-8, refused where it holds a lone surrogate.
pub fn utf8(text: &[u8]) -> Result<&str, Raised> {
    std::str::from_utf8(text).map_err(|_| {
        encode_refused(
            text,
            "utf-8",
            |c| char::from_u32(c).is_some(),
            "surrogates not allowed",
        )
        .expect("WTF-8 that is not UTF-8 holds a surrogate")
    })
}

/// `text` as ASCII, refused where it is not.
pub fn ascii(text: &[u8]) -> Result<&str, Raised> {
    match encode_refused(text, "ascii", |c| c < 0x80, "ordinal not in range(128)") {
        Some(refused) => Err(refused),
        None => utf8(text),
    }
}

fn decode_refused(codec: &str, bytes: &[u8], start: usize, size: usize, reason: &str) -> Raised {
    let what = if size == 1 {
        format!("byte 0x{:02x} in position {start}", bytes[start])
    } else {
        format!("bytes in position {start}-{}", start + size - 1)
    };
    Raised::new(
        "UnicodeDecodeError",
        format!("'{codec}' codec can't decode {what}: {reason}"),
    )
}

/// `bytes.decode("utf-8")`; with `surrogates`, `errors="surrogatepass"`: the text is WTF-8.
pub fn decode_utf8(bytes: &[u8], surrogates: bool) -> Result<(), Raised> {
    let mut at = 0;
    while let Err(e) = std::str::from_utf8(&bytes[at..]) {
        let start = at + e.valid_up_to();
        let rest = &bytes[start..];
        if surrogates && matches!(rest, [0xed, 0xa0..=0xbf, 0x80..=0xbf, ..]) {
            at = start + 3;
            continue;
        }
        return Err(match e.error_len() {
            None => decode_refused("utf-8", bytes, start, rest.len(), "unexpected end of data"),
            Some(_) if !(0xc2..=0xf4).contains(&rest[0]) => {
                decode_refused("utf-8", bytes, start, 1, "invalid start byte")
            }
            Some(size) => decode_refused("utf-8", bytes, start, size, "invalid continuation byte"),
        });
    }
    Ok(())
}

/// The text `json.loads` reads in `bytes`: UTF-8, or the UTF-16 or UTF-32 its first bytes say.
pub fn json_text(bytes: &[u8]) -> Result<Text<'_>, Raised> {
    let (rest, unit, big): (&[u8], usize, bool) = match bytes {
        [0, 0, 0xfe, 0xff, rest @ ..] => (rest, 4, true),
        [0xff, 0xfe, 0, 0, rest @ ..] => (rest, 4, false),
        [0xfe, 0xff, rest @ ..] => (rest, 2, true),
        [0xff, 0xfe, rest @ ..] => (rest, 2, false),
        [0xef, 0xbb, 0xbf, rest @ ..] => (rest, 1, false),
        [0, second, ..] if bytes.len() >= 4 => (bytes, if *second == 0 { 4 } else { 2 }, true),
        [_, 0, third, fourth, ..] => (
            bytes,
            if *third != 0 || *fourth != 0 { 2 } else { 4 },
            false,
        ),
        [0, _] => (bytes, 2, true),
        [_, 0] => (bytes, 2, false),
        _ => (bytes, 1, false),
    };
    if unit == 1 {
        decode_utf8(rest, true)?;
        return Ok(Cow::Borrowed(rest));
    }
    let codec = format!("utf-{}-{}", unit * 8, if big { "be" } else { "le" });
    let skipped = bytes.len() - rest.len();
    let number = |piece: &[u8]| {
        let add = |n: u32, b: &u8| (n << 8) | u32::from(*b);
        if big {
            piece.iter().fold(0, add)
        } else {
            piece.iter().rev().fold(0, add)
        }
    };
    let units: Vec<u32> = rest.chunks_exact(unit).map(number).collect();
    let mut text = Vec::with_capacity(rest.len());
    let mut at = 0;
    while at < units.len() {
        let mut code = units[at];
        at += 1;
        if unit == 2 && (0xd800..0xdc00).contains(&code) {
            if let Some(low) = units.get(at).filter(|low| (0xdc00..0xe000).contains(*low)) {
                code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00);
                at += 1;
            }
        }
        if code > 0x10ffff {
            let reason = "code point not in range(0x110000)";
            return Err(decode_refused(
                &codec,
                bytes,
                skipped + (at - 1) * unit,
                unit,
                reason,
            ));
        }
        push(&mut text, code);
    }
    let left = rest.len() % unit;
    if left > 0 {
        return Err(decode_refused(
            &codec,
            bytes,
            bytes.len() - left,
            left,
            "truncated data",
        ));
    }
    Ok(Cow::Owned(text))
}
