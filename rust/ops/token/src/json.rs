// The JSON of a token's header and payload, read as Python's json.loads reads it: the same texts
// are JSON (NaN and the infinities among them), and the last of a repeated name stands. One thing
// is stricter: the text must be UTF-8, as RFC 7519 has it, where json.loads also takes UTF-16 and
// UTF-32. The scan keeps no stack frame per level, so a deeply nested token cannot exhaust it.

use std::borrow::Cow;

/// Python's limit on the digits of an integer it reads from text (sys.int_info).
const INT_DIGITS: usize = 4300;

/// The text is not JSON. What is wrong with it is said by the Python callers' own json.
#[derive(Debug, PartialEq, Eq)]
pub(crate) struct NotJson;

/// One value, as its own checked JSON text.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Value<'a>(&'a str);

/// What a JSON document is at its top.
#[derive(Debug)]
pub(crate) enum Document<'a> {
    Object(Object<'a>),
    /// JSON, and not an object.
    Other,
}

#[derive(Debug)]
pub(crate) struct Object<'a>(Vec<(Cow<'a, [u8]>, Value<'a>)>);

impl<'a> Object<'a> {
    /// The value of `name`, the last one given.
    pub(crate) fn get(&self, name: &str) -> Option<Value<'a>> {
        let held = |(key, _): &&(Cow<'a, [u8]>, Value<'a>)| &**key == name.as_bytes();
        self.0.iter().rev().find(held).map(|(_, value)| *value)
    }
}

pub(crate) fn document(bytes: &[u8]) -> Result<Document<'_>, NotJson> {
    let text = std::str::from_utf8(bytes).map_err(|_| NotJson)?;
    let mut scan = Scan::new(text.strip_prefix('\u{feff}').unwrap_or(text));
    scan.space();
    let found = if scan.peek() == Some(b'{') {
        Document::Object(Object(scan.members()?))
    } else {
        scan.value()?;
        Document::Other
    };
    scan.space();
    if scan.at == scan.text.len() {
        Ok(found)
    } else {
        Err(NotJson)
    }
}

impl<'a> Value<'a> {
    pub(crate) fn is_null(self) -> bool {
        self.0 == "null"
    }

    pub(crate) fn is_false(self) -> bool {
        self.0 == "false"
    }

    /// A string's content. A lone surrogate, which Python's str holds and Rust's cannot, is its
    /// three bytes as UTF-8 would write it, so two strings are equal here when they are in Python.
    pub(crate) fn string(self) -> Option<Cow<'a, [u8]>> {
        let content = self.0.strip_prefix('"')?.strip_suffix('"')?;
        Some(unescaped(content))
    }

    pub(crate) fn elements(self) -> Option<Vec<Value<'a>>> {
        if !self.0.starts_with('[') {
            return None;
        }
        let mut scan = Scan::new(self.0);
        Some(scan.elements().expect("a Value is checked JSON"))
    }

    /// Whether Python's `bool()` of the value is True.
    pub(crate) fn is_truthy(self) -> bool {
        match self.0.as_bytes()[0] {
            b'n' | b'f' => false,
            b'"' => self.0.len() > 2,
            b'[' | b'{' => !self.0[1..self.0.len() - 1].trim_ascii().is_empty(),
            _ => match self.number() {
                Some(Number::Int(n)) => n != 0,
                Some(Number::Float(f)) => f != 0.0,
                None => true, // true, NaN and the infinities
            },
        }
    }

    /// Python's `int()` of the value, None where it raises. Past i128 it is i128's end, which
    /// every instant compares with as it does with the number itself. A string's digits are ASCII
    /// here, where `int()` takes any script's.
    pub(crate) fn int(self) -> Option<i128> {
        match self.0.as_bytes()[0] {
            b't' => Some(1),
            b'f' => Some(0),
            b'"' => int_of_text(std::str::from_utf8(&self.string()?).ok()?),
            _ => match self.number()? {
                Number::Int(n) => Some(n),
                Number::Float(f) => f.is_finite().then_some(f as i128),
            },
        }
    }

    fn number(self) -> Option<Number> {
        let digits = self.0.strip_prefix('-').unwrap_or(self.0);
        if !digits.starts_with(|c: char| c.is_ascii_digit()) {
            return None;
        }
        if digits.bytes().all(|b| b.is_ascii_digit()) {
            return Some(Number::Int(saturated(digits, digits.len() < self.0.len())));
        }
        self.0.parse().ok().map(Number::Float)
    }
}

enum Number {
    Int(i128),
    Float(f64),
}

/// The integer `digits` (ASCII digits alone) write, at i128's end when it is past it.
fn saturated(digits: &str, negative: bool) -> i128 {
    digits.bytes().fold(0i128, |n, b| {
        let digit = i128::from(b - b'0');
        let shifted = n.saturating_mul(10);
        if negative {
            shifted.saturating_sub(digit)
        } else {
            shifted.saturating_add(digit)
        }
    })
}

/// Python's whitespace (`str.isspace`): Unicode's, and the four information separators.
pub(crate) fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// `int(text)`: an optional sign, then digits that single underscores may part. The whitespace it
/// trims is Unicode's alone: the separators `str.strip` also trims are no part of an integer.
fn int_of_text(text: &str) -> Option<i128> {
    let text = text.trim();
    let (negative, body) = match text.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, text.strip_prefix('+').unwrap_or(text)),
    };
    let digits = |part: &str| !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit());
    if !body.split('_').all(digits) {
        return None;
    }
    let digits = body.replace('_', "");
    (digits.len() <= INT_DIGITS).then(|| saturated(&digits, negative))
}

/// A checked string's content without its escapes.
fn unescaped(content: &str) -> Cow<'_, [u8]> {
    if !content.contains('\\') {
        return Cow::Borrowed(content.as_bytes());
    }
    let bytes = content.as_bytes();
    let unit = |at: usize| u32::from_str_radix(&content[at..at + 4], 16).expect("checked hex");
    let mut out = Vec::with_capacity(bytes.len());
    let mut at = 0;
    while at < bytes.len() {
        if bytes[at] != b'\\' {
            out.push(bytes[at]);
            at += 1;
            continue;
        }
        let escape = bytes[at + 1];
        at += 2;
        match escape {
            b'b' => out.push(0x08),
            b'f' => out.push(0x0c),
            b'n' => out.push(b'\n'),
            b'r' => out.push(b'\r'),
            b't' => out.push(b'\t'),
            b'u' => {
                let mut code = unit(at);
                at += 4;
                if (0xd800..0xdc00).contains(&code) && bytes[at..].starts_with(b"\\u") {
                    let low = unit(at + 2);
                    if (0xdc00..0xe000).contains(&low) {
                        code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00);
                        at += 6;
                    }
                }
                push_code(&mut out, code);
            }
            quoted => out.push(quoted), // " \ /
        }
    }
    Cow::Owned(out)
}

fn push_code(out: &mut Vec<u8>, code: u32) {
    match char::from_u32(code) {
        Some(c) => out.extend_from_slice(c.encode_utf8(&mut [0; 4]).as_bytes()),
        None => out.extend_from_slice(&[
            0xe0 | (code >> 12) as u8,
            0x80 | (code >> 6 & 0x3f) as u8,
            0x80 | (code & 0x3f) as u8,
        ]),
    }
}

struct Scan<'a> {
    text: &'a str,
    at: usize,
}

type Member<'a> = (Cow<'a, [u8]>, Value<'a>);

impl<'a> Scan<'a> {
    fn new(text: &'a str) -> Self {
        Self { text, at: 0 }
    }

    fn peek(&self) -> Option<u8> {
        self.text.as_bytes().get(self.at).copied()
    }

    fn space(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.at += 1;
        }
    }

    /// Moves past `byte` when it is next.
    fn took(&mut self, byte: u8) -> bool {
        let is_next = self.peek() == Some(byte);
        self.at += usize::from(is_next);
        is_next
    }

    fn expect(&mut self, byte: u8) -> Result<(), NotJson> {
        if self.took(byte) {
            Ok(())
        } else {
            Err(NotJson)
        }
    }

    /// The object here, each member's value checked and kept as its text.
    fn members(&mut self) -> Result<Vec<Member<'a>>, NotJson> {
        let mut members = Vec::new();
        self.expect(b'{')?;
        self.space();
        if self.took(b'}') {
            return Ok(members);
        }
        loop {
            let key = self.key()?;
            members.push((unescaped(key), self.taken()?));
            self.space();
            if self.took(b'}') {
                return Ok(members);
            }
            self.expect(b',')?;
            self.space();
        }
    }

    fn elements(&mut self) -> Result<Vec<Value<'a>>, NotJson> {
        let mut elements = Vec::new();
        self.expect(b'[')?;
        self.space();
        if self.took(b']') {
            return Ok(elements);
        }
        loop {
            elements.push(self.taken()?);
            self.space();
            if self.took(b']') {
                return Ok(elements);
            }
            self.expect(b',')?;
            self.space();
        }
    }

    fn taken(&mut self) -> Result<Value<'a>, NotJson> {
        let start = self.at;
        self.value()?;
        Ok(Value(&self.text[start..self.at]))
    }

    /// A member's name and its colon; the name's content, escapes and all.
    fn key(&mut self) -> Result<&'a str, NotJson> {
        let start = self.at + 1;
        self.quoted()?;
        let key = &self.text[start..self.at - 1];
        self.space();
        self.expect(b':')?;
        self.space();
        Ok(key)
    }

    /// Moves past one whole value, whatever it nests.
    fn value(&mut self) -> Result<(), NotJson> {
        let mut open = Vec::new();
        loop {
            match self.peek().ok_or(NotJson)? {
                b'{' => {
                    self.at += 1;
                    self.space();
                    if !self.took(b'}') {
                        self.key()?;
                        open.push(b'}');
                        continue;
                    }
                }
                b'[' => {
                    self.at += 1;
                    self.space();
                    if !self.took(b']') {
                        open.push(b']');
                        continue;
                    }
                }
                b'"' => self.quoted()?,
                _ => self.scalar()?,
            }
            // A value ended: close what it ends, up to the next value of what is still open.
            loop {
                let Some(&close) = open.last() else {
                    return Ok(());
                };
                self.space();
                if self.took(close) {
                    open.pop();
                    continue;
                }
                self.expect(b',')?;
                self.space();
                if close == b'}' {
                    self.key()?;
                }
                break;
            }
        }
    }

    fn quoted(&mut self) -> Result<(), NotJson> {
        self.expect(b'"')?;
        loop {
            let byte = self.peek().ok_or(NotJson)?;
            self.at += 1;
            match byte {
                b'"' => return Ok(()),
                0..=0x1f => return Err(NotJson),
                b'\\' => {
                    let escape = self.peek().ok_or(NotJson)?;
                    self.at += 1;
                    match escape {
                        b'"' | b'\\' | b'/' | b'b' | b'f' | b'n' | b'r' | b't' => {}
                        b'u' => {
                            let end = self.at + 4;
                            let hex = self.text.as_bytes().get(self.at..end).ok_or(NotJson)?;
                            if !hex.iter().all(u8::is_ascii_hexdigit) {
                                return Err(NotJson);
                            }
                            self.at = end;
                        }
                        _ => return Err(NotJson),
                    }
                }
                _ => {}
            }
        }
    }

    fn scalar(&mut self) -> Result<(), NotJson> {
        let rest = &self.text[self.at..];
        for word in ["null", "true", "false", "NaN", "Infinity", "-Infinity"] {
            if rest.starts_with(word) {
                self.at += word.len();
                return Ok(());
            }
        }
        self.took(b'-');
        let whole = self.at;
        if !self.took(b'0') && self.digits() == 0 {
            return Err(NotJson);
        }
        let whole = self.at - whole;
        let mut is_float = false;
        // A point or an exponent with no digits is not part of the number: what follows it is
        // then refused as whatever it stands for.
        for mark in [&b"."[..], &b"eE"[..]] {
            let back = self.at;
            if self.peek().is_some_and(|b| mark.contains(&b)) {
                self.at += 1;
                if mark.len() == 2 && !self.took(b'+') {
                    self.took(b'-');
                }
                if self.digits() == 0 {
                    self.at = back;
                } else {
                    is_float = true;
                }
            }
        }
        if !is_float && whole > INT_DIGITS {
            return Err(NotJson);
        }
        Ok(())
    }

    fn digits(&mut self) -> usize {
        let start = self.at;
        while self.peek().is_some_and(|b| b.is_ascii_digit()) {
            self.at += 1;
        }
        self.at - start
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn object(text: &str) -> Object<'_> {
        match document(text.as_bytes()) {
            Ok(Document::Object(object)) => object,
            other => panic!("{text}: {other:?}"),
        }
    }

    #[test]
    fn what_is_json() {
        for text in [
            "{}",
            " { } ",
            "[]",
            "1",
            "-0",
            "1.5e3",
            "1E-2",
            "null",
            "NaN",
            "-Infinity",
            "\"\"",
            r#"{"a":[1,{"b":[]},"\u00e9\n"],"c":{}}"#,
            "\u{feff}{}",
            "[[],[[]]]",
        ] {
            assert!(document(text.as_bytes()).is_ok(), "{text}");
        }
        for text in [
            "",
            " ",
            "{",
            "}",
            "{]",
            "[}",
            "{\"a\"}",
            "{\"a\":}",
            "{\"a\":1,}",
            "[1,]",
            "[,1]",
            "01",
            "1.",
            ".5",
            "1e",
            "+1",
            "-",
            "nul",
            "{} {}",
            "'a'",
            "{a:1}",
            "\"a",
            "\"\\x\"",
            "\"\\u12g4\"",
            "\"\\u12",
            "\"a\nb\"",
            "[1 2]",
            "Nan",
            "\u{feff}\u{feff}{}",
        ] {
            assert_eq!(document(text.as_bytes()).err(), Some(NotJson), "{text}");
        }
        assert!(document(b"\"\xff\"").is_err());
    }

    #[test]
    fn nesting_takes_no_stack() {
        let deep = format!("{}{}", "[".repeat(2_000_000), "]".repeat(2_000_000));
        assert!(document(deep.as_bytes()).is_ok());
        assert!(document(&deep.as_bytes()[1..]).is_err());
    }

    #[test]
    fn the_last_of_a_repeated_name_stands() {
        let held = object(r#"{"exp":1,"\u0065xp":2}"#);
        assert_eq!(held.get("exp").unwrap().int(), Some(2));
        assert!(held.get("iat").is_none());
    }

    #[test]
    fn strings_are_compared_without_their_escapes() {
        let held = object(r#"{"a":"\ud83d\ude00\/\u00e9","b":"\ud83d"}"#);
        assert_eq!(&*held.get("a").unwrap().string().unwrap(), "😀/é".as_bytes());
        assert_eq!(&*held.get("b").unwrap().string().unwrap(), b"\xed\xa0\xbd");
    }

    #[test]
    fn int_is_pythons() {
        let past = format!("1{}", "0".repeat(60));
        for (text, int) in [
            ("12", Some(12)),
            ("-12.9", Some(-12)),
            ("1e3", Some(1000)),
            ("true", Some(1)),
            ("false", Some(0)),
            ("\" +1_0\\u00a0\"", Some(10)),
            ("\"10\\u001f\"", None),
            ("\"1__0\"", None),
            ("\"_1\"", None),
            ("\"1.5\"", None),
            ("\"\"", None),
            ("null", None),
            ("[1]", None),
            ("{}", None),
            ("NaN", None),
            ("-Infinity", None),
            ("1e400", None),
            ("1e300", Some(i128::MAX)),
            (&past, Some(i128::MAX)),
        ] {
            let held = format!("{{\"v\":{text}}}");
            assert_eq!(object(&held).get("v").unwrap().int(), int, "{text}");
        }
    }

    #[test]
    fn truth_is_pythons() {
        for text in [
            "null", "false", "0", "-0", "0.0", "-0e9", "1e-999", "\"\"", "[]", "[ ]", "{ }",
        ] {
            let held = format!("{{\"v\":{text}}}");
            assert!(!object(&held).get("v").unwrap().is_truthy(), "{text}");
        }
        for text in ["true", "1", "-1", "0.1", "NaN", "Infinity", "-Infinity", "\" \"", "[0]"] {
            let held = format!("{{\"v\":{text}}}");
            assert!(object(&held).get("v").unwrap().is_truthy(), "{text}");
        }
    }
}
