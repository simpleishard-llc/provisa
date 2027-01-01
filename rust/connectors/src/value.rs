// A JSON value as Python's json module reads and writes it, so an answer read here is the answer
// Python read: integers of any size, NaN and the infinities, an object's keys in their order with
// the last of a repeated key kept, a lone surrogate kept, and its errors' words and positions.
//
// Text is WTF-8: UTF-8, in which a surrogate that has no pair is written as its three bytes.

use std::borrow::Cow;
use std::collections::HashMap;

use crate::python::{self, Raised};

pub type Text<'a> = Cow<'a, [u8]>;

/// A value the wire names a kind of beside JSON's: `$decimal`, `$date`, `$day`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Decimal,
    DateTime,
    Date,
}

#[derive(Clone, Debug)]
pub enum Value<'a> {
    Null,
    Bool(bool),
    Int(i64),
    /// An integer past `Int`'s range, in its digits.
    Big(Cow<'a, str>),
    Float(f64),
    Str(Text<'a>),
    List(Vec<Value<'a>>),
    Map(Map<'a>),
    Named(Kind, String),
}

pub type Map<'a> = Vec<(Text<'a>, Value<'a>)>;

/// The nesting Python's decoder gives up at, near enough: it depends on its stack.
const DEEPEST: usize = 1400;
/// `sys.get_int_max_str_digits()`.
pub const MOST_DIGITS: usize = 4300;
/// Objects of more keys than this are read through an index.
const FEW_KEYS: usize = 24;
/// The largest integer the wire carries as a JSON number.
const EXACT: i64 = (1 << 53) - 1;

pub fn get<'v, 'a>(map: &'v Map<'a>, name: &str) -> Option<&'v Value<'a>> {
    map.iter()
        .find(|(key, _)| key.as_ref() == name.as_bytes())
        .map(|(_, value)| value)
}

/// `map[name] = value`, as a dict: a key there keeps its place.
pub fn set<'a>(map: &mut Map<'a>, name: Text<'a>, value: Value<'a>) {
    match map.iter_mut().find(|(key, _)| *key == name) {
        Some(held) => held.1 = value,
        None => map.push((name, value)),
    }
}

impl<'a> Value<'a> {
    pub fn text(text: impl Into<String>) -> Value<'static> {
        Value::Str(Cow::Owned(text.into().into_bytes()))
    }

    pub fn owned(self) -> Value<'static> {
        match self {
            Value::Null => Value::Null,
            Value::Bool(b) => Value::Bool(b),
            Value::Int(i) => Value::Int(i),
            Value::Big(digits) => Value::Big(Cow::Owned(digits.into_owned())),
            Value::Float(f) => Value::Float(f),
            Value::Str(text) => Value::Str(Cow::Owned(text.into_owned())),
            Value::List(items) => Value::List(items.into_iter().map(Value::owned).collect()),
            Value::Map(map) => Value::Map(
                map.into_iter()
                    .map(|(k, v)| (Cow::Owned(k.into_owned()), v.owned()))
                    .collect(),
            ),
            Value::Named(kind, text) => Value::Named(kind, text),
        }
    }

    pub fn get(&self, name: &str) -> Option<&Value<'a>> {
        match self {
            Value::Map(map) => get(map, name),
            _ => None,
        }
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            Value::Str(text) => std::str::from_utf8(text).ok(),
            _ => None,
        }
    }

    /// `bool(value)`.
    pub fn truthy(&self) -> bool {
        match self {
            Value::Null => false,
            Value::Bool(b) => *b,
            Value::Int(i) => *i != 0,
            Value::Big(_) => true,
            Value::Float(f) => *f != 0.0,
            Value::Str(text) => !text.is_empty(),
            Value::List(items) => !items.is_empty(),
            Value::Map(map) => !map.is_empty(),
            Value::Named(kind, text) => {
                *kind != Kind::Decimal || text.bytes().any(|b| (b'1'..=b'9').contains(&b))
            }
        }
    }

    /// A value the wire carried: its `$...` objects as what they name, None where it is absent.
    pub fn decoded_wire(self) -> Option<Value<'a>> {
        match self {
            Value::List(items) => Some(Value::List(
                items.into_iter().filter_map(Value::decoded_wire).collect(),
            )),
            Value::Map(mut map) => {
                if map.len() == 1 {
                    let named = match (map[0].0.as_ref(), &map[0].1) {
                        (b"$absent", Value::Bool(true)) => return None,
                        (b"$bigint", Value::Str(_)) => 0,
                        (b"$decimal", Value::Str(_)) => 1,
                        (b"$date", Value::Str(_)) => 2,
                        (b"$day", Value::Str(_)) => 3,
                        _ => 4,
                    };
                    if named < 4 {
                        let Some((_, Value::Str(text))) = map.pop() else {
                            unreachable!()
                        };
                        let text = String::from_utf8_lossy(&text).into_owned();
                        return Some(match named {
                            0 => integer(Cow::Owned(text)),
                            1 => Value::Named(Kind::Decimal, text),
                            2 => Value::Named(Kind::DateTime, text.replace('Z', "+00:00")),
                            _ => Value::Named(Kind::Date, text),
                        });
                    }
                }
                Some(Value::Map(
                    map.into_iter()
                        .filter_map(|(k, v)| Some((k, v.decoded_wire()?)))
                        .collect(),
                ))
            }
            other => Some(other),
        }
    }
}

/// The integer written `digits` (an optional minus, no leading zero).
fn integer(digits: Cow<'_, str>) -> Value<'_> {
    match digits.parse::<i64>() {
        Ok(i) => Value::Int(i),
        Err(_) => Value::Big(digits),
    }
}

// -- reading ----------------------------------------------------------------------------------------

/// `json.loads(text)`: the value, or what Python raises.
pub fn parse(text: &[u8]) -> Result<Value<'_>, Raised> {
    let mut reader = Reader {
        text,
        at: 0,
        depth: 0,
    };
    reader.space();
    let value = reader.value()?;
    reader.space();
    if reader.at != text.len() {
        return Err(reader.refused("Extra data", reader.at));
    }
    Ok(value)
}

/// The four hexadecimal digits at `from`.
fn hex(text: &[u8], from: usize) -> Option<u32> {
    let digits = text.get(from..from + 4)?;
    digits
        .iter()
        .try_fold(0, |n, d| Some(n * 16 + (*d as char).to_digit(16)?))
}

struct Reader<'a> {
    text: &'a [u8],
    at: usize,
    depth: usize,
}

impl<'a> Reader<'a> {
    /// `json.JSONDecodeError(message)` at the byte `at`, which Python counts in characters.
    fn refused(&self, message: &str, at: usize) -> Raised {
        let before = &self.text[..at.min(self.text.len())];
        let count = |bytes: &[u8]| bytes.iter().filter(|b| (**b & 0xc0) != 0x80).count();
        let line = 1 + before.iter().filter(|b| **b == b'\n').count();
        let start = before
            .iter()
            .rposition(|b| *b == b'\n')
            .map_or(0, |i| i + 1);
        let column = 1 + count(&before[start..]);
        Raised::new(
            "JSONDecodeError",
            format!(
                "{message}: line {line} column {column} (char {})",
                count(before)
            ),
        )
    }

    fn peek(&self) -> Option<u8> {
        self.text.get(self.at).copied()
    }

    fn space(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.at += 1;
        }
    }

    fn word(&mut self, word: &str, value: Value<'a>) -> Result<Value<'a>, Raised> {
        if self.text[self.at..].starts_with(word.as_bytes()) {
            self.at += word.len();
            Ok(value)
        } else {
            Err(self.refused("Expecting value", self.at))
        }
    }

    fn value(&mut self) -> Result<Value<'a>, Raised> {
        match self.peek() {
            Some(b'"') => Ok(Value::Str(self.string()?)),
            Some(b'{') => self.nested("object", Self::object),
            Some(b'[') => self.nested("array", Self::array),
            Some(b'n') => self.word("null", Value::Null),
            Some(b't') => self.word("true", Value::Bool(true)),
            Some(b'f') => self.word("false", Value::Bool(false)),
            Some(b'N') => self.word("NaN", Value::Float(f64::NAN)),
            Some(b'I') => self.word("Infinity", Value::Float(f64::INFINITY)),
            Some(b'-') if self.text[self.at..].starts_with(b"-I") => {
                self.word("-Infinity", Value::Float(f64::NEG_INFINITY))
            }
            Some(b'-' | b'0'..=b'9') => self.number(),
            _ => Err(self.refused("Expecting value", self.at)),
        }
    }

    fn nested(
        &mut self,
        what: &str,
        read: fn(&mut Self) -> Result<Value<'a>, Raised>,
    ) -> Result<Value<'a>, Raised> {
        if self.depth == DEEPEST {
            return Err(Raised::new(
                "RecursionError",
                format!("maximum recursion depth exceeded while decoding a JSON {what} from a unicode string"),
            ));
        }
        self.depth += 1;
        self.at += 1;
        let value = read(self);
        self.depth -= 1;
        value
    }

    fn array(&mut self) -> Result<Value<'a>, Raised> {
        let mut items = Vec::new();
        self.space();
        if self.peek() == Some(b']') {
            self.at += 1;
            return Ok(Value::List(items));
        }
        loop {
            items.push(self.value()?);
            self.space();
            match self.peek() {
                Some(b']') => {
                    self.at += 1;
                    return Ok(Value::List(items));
                }
                Some(b',') => self.at += 1,
                _ => return Err(self.refused("Expecting ',' delimiter", self.at)),
            }
            self.space();
        }
    }

    fn object(&mut self) -> Result<Value<'a>, Raised> {
        let mut map: Map<'a> = Vec::new();
        let mut index: HashMap<Text<'a>, usize> = HashMap::new();
        self.space();
        if self.peek() == Some(b'}') {
            self.at += 1;
            return Ok(Value::Map(map));
        }
        loop {
            if self.peek() != Some(b'"') {
                return Err(
                    self.refused("Expecting property name enclosed in double quotes", self.at)
                );
            }
            let key = self.string()?;
            self.space();
            if self.peek() != Some(b':') {
                return Err(self.refused("Expecting ':' delimiter", self.at));
            }
            self.at += 1;
            self.space();
            let value = self.value()?;
            if map.len() < FEW_KEYS {
                set(&mut map, key, value);
            } else {
                if index.is_empty() {
                    index.extend(map.iter().enumerate().map(|(i, (k, _))| (k.clone(), i)));
                }
                match index.get(&key) {
                    Some(&i) => map[i].1 = value,
                    None => {
                        index.insert(key.clone(), map.len());
                        map.push((key, value));
                    }
                }
            }
            self.space();
            match self.peek() {
                Some(b'}') => {
                    self.at += 1;
                    return Ok(Value::Map(map));
                }
                Some(b',') => self.at += 1,
                _ => return Err(self.refused("Expecting ',' delimiter", self.at)),
            }
            self.space();
        }
    }

    fn digits(&mut self) {
        while matches!(self.peek(), Some(b'0'..=b'9')) {
            self.at += 1;
        }
    }

    fn number(&mut self) -> Result<Value<'a>, Raised> {
        let start = self.at;
        if self.peek() == Some(b'-') {
            self.at += 1;
        }
        match self.peek() {
            Some(b'0') => self.at += 1,
            Some(b'1'..=b'9') => self.digits(),
            _ => return Err(self.refused("Expecting value", start)),
        }
        let whole = self.at;
        if self.peek() == Some(b'.') && matches!(self.text.get(self.at + 1), Some(b'0'..=b'9')) {
            self.at += 1;
            self.digits();
        }
        if matches!(self.peek(), Some(b'e' | b'E')) {
            let exponent = self.at;
            self.at += 1;
            if matches!(self.peek(), Some(b'+' | b'-')) {
                self.at += 1;
            }
            let from = self.at;
            self.digits();
            if self.at == from {
                self.at = exponent;
            }
        }
        let text = std::str::from_utf8(&self.text[start..self.at]).expect("a number is ASCII");
        if self.at > whole {
            return Ok(Value::Float(
                text.parse().expect("a JSON number is a float's text"),
            ));
        }
        let digits = text.trim_start_matches('-').len();
        if digits > MOST_DIGITS {
            return Err(python::too_many_digits(digits));
        }
        Ok(integer(Cow::Borrowed(text)))
    }

    fn string(&mut self) -> Result<Text<'a>, Raised> {
        let quote = self.at;
        self.at += 1;
        let start = self.at;
        let mut made: Option<Vec<u8>> = None;
        loop {
            let from = self.at;
            while self
                .peek()
                .is_some_and(|b| b != b'"' && b != b'\\' && b >= 0x20)
            {
                self.at += 1;
            }
            if let Some(made) = &mut made {
                made.extend_from_slice(&self.text[from..self.at]);
            }
            match self.peek() {
                Some(b'"') => {
                    let end = self.at;
                    self.at += 1;
                    return Ok(match made {
                        Some(made) => Cow::Owned(made),
                        None => Cow::Borrowed(&self.text[start..end]),
                    });
                }
                Some(b'\\') => {}
                Some(_) => return Err(self.refused("Invalid control character at", self.at)),
                None => return Err(self.refused("Unterminated string starting at", quote)),
            }
            let made = made.get_or_insert_with(|| self.text[start..self.at].to_vec());
            let escape = self.at;
            let Some(letter) = self.text.get(escape + 1) else {
                return Err(self.refused("Unterminated string starting at", quote));
            };
            self.at += 2;
            made.push(match letter {
                b'"' | b'\\' | b'/' => *letter,
                b'b' => 8,
                b'f' => 12,
                b'n' => b'\n',
                b'r' => b'\r',
                b't' => b'\t',
                b'u' => {
                    // Python reads the four digits only where the text goes on after them.
                    let text = self.text;
                    let hex = |at: usize| {
                        if at + 4 < text.len() {
                            hex(text, at)
                        } else {
                            None
                        }
                    };
                    let invalid = "Invalid \\uXXXX escape";
                    let mut code = hex(self.at).ok_or_else(|| self.refused(invalid, escape + 1))?;
                    self.at += 4;
                    if (0xd800..0xdc00).contains(&code)
                        && self.at + 6 < self.text.len()
                        && self.text[self.at..].starts_with(b"\\u")
                    {
                        let low =
                            hex(self.at + 2).ok_or_else(|| self.refused(invalid, self.at + 1))?;
                        if (0xdc00..0xe000).contains(&low) {
                            code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00);
                            self.at += 6;
                        }
                    }
                    push(made, code);
                    continue;
                }
                _ => return Err(self.refused("Invalid \\escape", escape)),
            });
        }
    }
}

// -- text ---------------------------------------------------------------------------------------------

/// The code point `code` onto WTF-8 `text`.
pub fn push(text: &mut Vec<u8>, code: u32) {
    match char::from_u32(code) {
        Some(c) => text.extend_from_slice(c.encode_utf8(&mut [0; 4]).as_bytes()),
        None => text.extend_from_slice(&[
            0xed,
            0x80 | ((code >> 6) & 0x3f) as u8,
            0x80 | (code & 0x3f) as u8,
        ]),
    }
}

/// The code points of WTF-8 `text`.
pub fn codes(text: &[u8]) -> impl Iterator<Item = u32> + '_ {
    let mut at = 0;
    std::iter::from_fn(move || {
        let first = *text.get(at)?;
        let (size, bits) = match first {
            0..=0x7f => (1, u32::from(first)),
            0x80..=0xdf => (2, u32::from(first & 0x1f)),
            0xe0..=0xef => (3, u32::from(first & 0x0f)),
            _ => (4, u32::from(first & 0x07)),
        };
        let code = text[at + 1..at + size]
            .iter()
            .fold(bits, |c, b| (c << 6) | u32::from(b & 0x3f));
        at += size;
        Some(code)
    })
}

// -- writing ------------------------------------------------------------------------------------------

/// How `write` writes: `json.dumps`'s separators, and whether a value takes the wire's form
/// (a large integer as `$bigint`).
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Form {
    /// `json.dumps(value)`.
    Plain,
    /// `json.dumps(to_wire(value), separators=(",", ":"))`.
    Wire,
}

pub fn write(value: &Value, form: Form, out: &mut Vec<u8>) -> Result<(), Raised> {
    let (comma, colon): (&[u8], &[u8]) = if form == Form::Wire {
        (b",", b":")
    } else {
        (b", ", b": ")
    };
    match value {
        Value::Null => out.extend_from_slice(b"null"),
        Value::Bool(b) => out.extend_from_slice(if *b { b"true" } else { b"false" }),
        Value::Int(i) if form == Form::Wire && !(-EXACT..=EXACT).contains(i) => {
            named("$bigint", &i.to_string(), out)
        }
        Value::Big(digits) if form == Form::Wire => named("$bigint", digits, out),
        Value::Int(i) => out.extend_from_slice(i.to_string().as_bytes()),
        Value::Big(digits) => out.extend_from_slice(digits.as_bytes()),
        Value::Float(f) if f.is_nan() => out.extend_from_slice(b"NaN"),
        Value::Float(f) if f.is_infinite() => {
            out.extend_from_slice(if *f > 0.0 { b"Infinity" } else { b"-Infinity" });
        }
        Value::Float(f) => out.extend_from_slice(python::float_text(*f).as_bytes()),
        Value::Str(text) => write_text(text, out),
        Value::List(items) => {
            out.push(b'[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.extend_from_slice(comma);
                }
                write(item, form, out)?;
            }
            out.push(b']');
        }
        Value::Map(map) => {
            out.push(b'{');
            for (i, (key, item)) in map.iter().enumerate() {
                if i > 0 {
                    out.extend_from_slice(comma);
                }
                write_text(key, out);
                out.extend_from_slice(colon);
                write(item, form, out)?;
            }
            out.push(b'}');
        }
        Value::Named(kind, text) if form == Form::Wire => {
            let name = match kind {
                Kind::Decimal => "$decimal",
                Kind::DateTime => "$date",
                Kind::Date => "$day",
            };
            named(name, text, out);
        }
        Value::Named(..) => {
            let kind = python::type_name(value);
            return Err(Raised::new(
                "TypeError",
                format!("Object of type {kind} is not JSON serializable"),
            ));
        }
    }
    Ok(())
}

fn named(name: &str, text: &str, out: &mut Vec<u8>) {
    out.push(b'{');
    write_text(name.as_bytes(), out);
    out.push(b':');
    write_text(text.as_bytes(), out);
    out.push(b'}');
}

pub fn write_text(text: &[u8], out: &mut Vec<u8>) {
    out.push(b'"');
    let mut rest = text;
    loop {
        let plain = rest
            .iter()
            .take_while(|b| (0x20..0x7f).contains(*b) && **b != b'"' && **b != b'\\')
            .count();
        out.extend_from_slice(&rest[..plain]);
        rest = &rest[plain..];
        let Some(code) = codes(rest).next() else {
            break;
        };
        match code {
            0x22 => out.extend_from_slice(b"\\\""),
            0x5c => out.extend_from_slice(b"\\\\"),
            0x0a => out.extend_from_slice(b"\\n"),
            0x0d => out.extend_from_slice(b"\\r"),
            0x09 => out.extend_from_slice(b"\\t"),
            0x0c => out.extend_from_slice(b"\\f"),
            0x08 => out.extend_from_slice(b"\\b"),
            0x10000.. => {
                let c = code - 0x10000;
                out.extend_from_slice(
                    format!(
                        "\\u{:04x}\\u{:04x}",
                        0xd800 + (c >> 10),
                        0xdc00 + (c & 0x3ff)
                    )
                    .as_bytes(),
                );
            }
            _ => out.extend_from_slice(format!("\\u{code:04x}").as_bytes()),
        }
        rest = &rest[size_of(code)..];
    }
    out.push(b'"');
}

/// How many bytes WTF-8 writes `code` in.
pub fn size_of(code: u32) -> usize {
    match code {
        0..=0x7f => 1,
        0x80..=0x7ff => 2,
        0x800..=0xffff => 3,
        _ => 4,
    }
}

pub fn dumps(value: &Value, form: Form) -> Result<Vec<u8>, Raised> {
    let mut out = Vec::new();
    write(value, form, &mut out)?;
    Ok(out)
}
