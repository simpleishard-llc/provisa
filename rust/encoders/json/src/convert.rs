//! `serialize.column_value`: a raw value as JSON writes it. A JSON-typed column's text parsed
//! (`json_value`, the strings at its `json_text` key paths parsed again), an integer-typed
//! column's Decimal as its int (`integer_value`), a Float-declared column's Decimal as the JSON
//! number of its digits (`number_value`), any other value through `_convert_value`. A decimal is the
//! string of its exact digits, or where exact decimals are off (REQ-2171, JSON FORM SETTINGS) the
//! JSON number of them, at every depth; its NaN and infinities are strings under either.

use std::borrow::Cow;
use std::collections::HashSet;
use std::sync::Arc;

use crate::fmt;
use crate::json;
use crate::pyval::{err, Dec, Res, P};
use crate::pywrite;
use crate::text;

/// What the encoder knows of a JSON value's insides: `ColumnRef`'s `json_text` and `json_decimals`
/// key paths, and whether exact decimals are on (`exact_decimals`).
#[derive(Default)]
pub struct JsonPaths {
    pub text: HashSet<Vec<u8>>,
    pub decimals: HashSet<Vec<u8>>,
    pub exact: bool,
}

#[derive(Clone)]
pub enum Mode {
    /// Any other value, a decimal the string of its exact digits.
    Convert,
    /// Any other value, a decimal the JSON number of its exact digits (exact decimals off).
    Digits,
    Integer,
    /// `col.number`: declared a GraphQL Float (money, an unsized numeric; REQ-2171).
    Number,
    /// A column of a data route's rows (`/data/sql`), as `json_response.dumps` writes the value
    /// Python read: `Integer` or `Convert`/`Digits` by `exact`, and a float, at any depth, in that
    /// response's spelling (`fmt::response_float`).
    Response { integer: bool, exact: bool },
    /// `col.json`.
    Json(Arc<JsonPaths>),
    /// `col.built` (REQ-2404): JSON the engine built from the statement Provisa compiled. Its text is
    /// written as its bytes, with no parse, no tree and no second write; `checked`, it is first
    /// looked through for what only a stored value brings (`json::suspect`). A value the driver
    /// already read is written as `Json`'s is.
    Built { paths: Arc<JsonPaths>, checked: bool },
}

/// `_convert_value(p, exact_decimals)`.
pub fn convert<'a>(p: P<'a>, exact: bool) -> P<'a> {
    match p {
        P::Dec(ref d) if exact => {
            let mut t = Vec::new();
            text::decimal_f(&mut t, d);
            P::Str(Cow::Owned(t))
        }
        P::Dec(ref d) => digits(d),
        P::DecSpecial(s) => P::Str(Cow::Owned(s.into_owned().into_bytes())),
        P::Td(..) | P::Iv(..) => {
            let mut t = Vec::new();
            pywrite::write(&mut t, &p, 0).unwrap();
            P::Str(Cow::Owned(t[1..t.len() - 1].to_vec()))
        }
        P::Bytes(ref b) => {
            let mut t = Vec::new();
            text::hex_text(&mut t, b);
            P::Str(Cow::Owned(t))
        }
        P::Date(_) | P::Dt(_) | P::Time(_) | P::TimeTz(..) | P::InfDate(_) | P::InfDt(..) => {
            let mut t = Vec::new();
            pywrite::temporal_text(&mut t, &p);
            P::Str(Cow::Owned(t))
        }
        P::Dict(e) => P::Dict(e.into_iter().map(|(k, v)| (k, convert(v, exact))).collect()),
        P::List(v) => P::List(v.into_iter().map(|x| convert(x, exact)).collect()),
        P::Tuple(_) if !exact => entry(p),
        other => other,
    }
}

/// A map's entry, written as it is but for its decimals, each the number of its digits.
fn entry(p: P<'_>) -> P<'_> {
    match p {
        P::Dec(ref d) => digits(d),
        P::Dict(e) => P::Dict(e.into_iter().map(|(k, v)| (k, entry(v))).collect()),
        P::List(v) => P::List(v.into_iter().map(entry).collect()),
        P::Tuple(v) => P::Tuple(v.into_iter().map(entry).collect()),
        other => other,
    }
}

/// The JSON number of a decimal's exact digits.
fn digits<'a>(d: &Dec) -> P<'a> {
    let mut t = Vec::new();
    text::decimal_f(&mut t, d);
    P::JNum(Cow::Owned(String::from_utf8(t).expect("decimal digits are ASCII")))
}

/// Whether `s` is a finite number as JSON spells one: what an engine writes of a decimal's digits,
/// and not its `NaN` or `Infinity`.
fn is_number(s: &[u8]) -> bool {
    let run = |b: &[u8]| b.iter().take_while(|c| c.is_ascii_digit()).count();
    let s = s.strip_prefix(b"-").unwrap_or(s);
    let whole = run(s);
    if whole == 0 || (whole > 1 && s[0] == b'0') {
        return false;
    }
    let Some(fraction) = s[whole..].strip_prefix(b".") else { return whole == s.len() };
    let n = run(fraction);
    n > 0 && n == fraction.len()
}

/// An integer column's refusal of a value that is no whole number, in words that never hold the
/// value: the message reaches a client and the log (REQ-2087).
fn no_whole_number(field: &str) -> String {
    format!("field '{field}' is typed integer but holds no whole number")
}

/// `integer_value(p, field)`.
pub fn integer<'a>(p: P<'a>, field: &str) -> Res<P<'a>> {
    match p {
        P::Dec(ref d) => {
            let (neg, digits, exp) = text::decimal_canon(d);
            if exp < 0 {
                return err(no_whole_number(field));
            }
            let mut s = String::new();
            if neg {
                s.push('-');
            }
            s.push_str(&digits);
            if digits != "0" {
                s.extend(std::iter::repeat('0').take(exp as usize));
            }
            Ok(match s.parse::<i128>() {
                Ok(i) => P::Int(i),
                Err(_) => P::BigInt(Cow::Owned(s)),
            })
        }
        P::DecSpecial(_) => err(no_whole_number(field)),
        other => Ok(other),
    }
}

/// `number_value(p)`: a Decimal as the JSON number of its exact digits, its NaN and infinities as
/// their strings (REQ-2171), as a float's are.
pub fn number(p: P<'_>) -> P<'_> {
    match p {
        P::Dec(ref d) => digits(d),
        P::DecSpecial(s) => P::Str(Cow::Owned(s.into_owned().into_bytes())),
        other => other,
    }
}

/// `json_value(p, field, col)`.
pub fn json_value<'a>(p: P<'a>, field: &str, paths: &JsonPaths) -> Res<P<'a>> {
    let v = match p {
        P::Str(Cow::Borrowed(s)) => json::parse_column_text(s, field)?,
        P::Str(s) => json::parse_column_text(&s, field)?.into_owned(),
        other => other,
    };
    walk(v, field, paths, &mut Vec::new())
}

/// `path` ends with the `.` its members' keys follow; a list's elements share their list's path.
fn walk<'a>(v: P<'a>, field: &str, paths: &JsonPaths, path: &mut Vec<u8>) -> Res<P<'a>> {
    Ok(match v {
        P::Dict(e) => {
            let mut out = Vec::with_capacity(e.len());
            for (k, x) in e {
                let len = path.len();
                path.extend_from_slice(&k);
                let x = match x {
                    P::Str(Cow::Borrowed(s)) if !paths.text.is_empty() && paths.text.contains(path.as_slice()) => json::parse_column_text(s, field)?,
                    P::Str(s) if !paths.text.is_empty() && paths.text.contains(path.as_slice()) => json::parse_column_text(&s, field)?.into_owned(),
                    x => x,
                };
                path.push(b'.');
                let x = walk(x, field, paths, path)?;
                path.truncate(len);
                out.push((k, x));
            }
            P::Dict(out)
        }
        P::List(items) => {
            let mut out = Vec::with_capacity(items.len());
            for x in items {
                out.push(walk(x, field, paths, path)?);
            }
            P::List(out)
        }
        P::Str(s) if !paths.decimals.is_empty() && paths.decimals.contains(path.strip_suffix(b".").unwrap_or(path)) && is_number(&s) => {
            P::JNum(match s {
                Cow::Borrowed(b) => String::from_utf8_lossy(b),
                Cow::Owned(b) => Cow::Owned(String::from_utf8(b).expect("decimal digits are ASCII")),
            })
        }
        other => convert(other, paths.exact),
    })
}

/// `integer(p)` for a data route's column. A numeric's NaN or infinity comes as its text, which a
/// text column may hold too: `integer_value` refuses the one and passes the other, so either is
/// refused here, for Python to decide.
fn response_integer<'a>(p: P<'a>, field: &str) -> Res<P<'a>> {
    match p {
        P::Str(s) if matches!(&*s, b"NaN" | b"Infinity" | b"-Infinity") => err(no_whole_number(field)),
        other => integer(other, field),
    }
}

/// `p` with each float the text a data route's response has of it.
fn response_floats(p: P<'_>) -> P<'_> {
    let spelled = |f: f64, real: bool| match fmt::response_float(f, real) {
        Some(t) => P::JNum(Cow::Owned(String::from_utf8(t).expect("a number is ASCII"))),
        None => P::Str(Cow::Borrowed(text::float_special(f).expect("a float with no number has a text"))),
    };
    match p {
        P::Float(f) => spelled(f, false),
        P::Float4(f) => spelled(f as f64, true),
        P::List(v) => P::List(v.into_iter().map(response_floats).collect()),
        P::Tuple(v) => P::Tuple(v.into_iter().map(response_floats).collect()),
        P::Dict(e) => P::Dict(e.into_iter().map(|(k, v)| (k, response_floats(v))).collect()),
        other => other,
    }
}

/// `column_value(p, col)`.
pub fn column_value<'a>(p: P<'a>, mode: &Mode, field: &str) -> Res<P<'a>> {
    match mode {
        Mode::Convert => Ok(convert(p, true)),
        Mode::Digits => Ok(convert(p, false)),
        Mode::Integer => integer(p, field),
        Mode::Number => Ok(number(p)),
        Mode::Response { integer: whole, exact } => {
            Ok(response_floats(convert(if *whole { response_integer(p, field)? } else { p }, *exact)))
        }
        Mode::Json(paths) | Mode::Built { paths, .. } => json_value(p, field, paths),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn column(text: &str, decimals: &[&str], exact: bool) -> String {
        let paths = JsonPaths { text: HashSet::new(), decimals: decimals.iter().map(|p| p.as_bytes().to_vec()).collect(), exact };
        let v = column_value(P::Str(Cow::Borrowed(text.as_bytes())), &Mode::Json(Arc::new(paths)), "f").unwrap();
        let mut out = Vec::new();
        pywrite::write(&mut out, &v, 0).unwrap();
        String::from_utf8(out).unwrap()
    }

    #[test]
    fn a_decimals_string_is_its_digits_where_its_path_says_so() {
        let held = r#"{"id":"7","fare":"12.30","tags":["1.10",null,"NaN"],"lines":[{"p":"-0.00"},{"p":"Infinity"}]}"#;
        let written = r#"{"id":"7","fare":12.30,"tags":[1.10,null,"NaN"],"lines":[{"p":-0.00},{"p":"Infinity"}]}"#;
        assert_eq!(column(held, &["fare", "tags", "lines.p"], false), written);
        assert_eq!(column(held, &[], true), held);
        // a list at the top: the value itself
        assert_eq!(column(r#"["1.10",["2.20"]]"#, &[""], false), "[1.10,[2.20]]");
    }

    #[test]
    fn what_is_no_number_is_its_text_in_a_data_routes_answer_and_no_integer() {
        let read = |p, integer| column_value(p, &Mode::Response { integer, exact: false }, "f");
        let written = |p| {
            let mut out = Vec::new();
            pywrite::write(&mut out, &read(p, false).unwrap(), 0).unwrap();
            String::from_utf8(out).unwrap()
        };
        assert_eq!(written(P::Float(f64::NAN)), r#""NaN""#);
        assert_eq!(written(P::Float4(f32::NEG_INFINITY)), r#""-Infinity""#);
        assert_eq!(written(P::List(vec![P::Float(5.0), P::Float(f64::INFINITY)])), r#"[5.0,"Infinity"]"#);
        assert_eq!(written(P::Str(Cow::Borrowed(b"NaN"))), r#""NaN""#);
        // refused in words that name the column and its type, never the value (REQ-2087)
        let Err(crate::pyval::Error::Value(said)) = read(P::Str(Cow::Borrowed(b"NaN")), true) else {
            panic!("a NaN is refused in an integer column")
        };
        assert_eq!(said, "field 'f' is typed integer but holds no whole number");
        assert!(matches!(read(P::Str(Cow::Borrowed(b"n")), true), Ok(P::Str(_))));
    }

    #[test]
    fn a_number_in_json_keeps_its_digits() {
        let held = r#"{"fare":12345678901234567890.1234567890}"#;
        assert_eq!(column(held, &["fare"], false), held);
    }

    #[test]
    fn only_a_number_json_spells_is_one() {
        for s in ["0", "-1", "12.30", "0.00", "-0.5"] {
            assert!(is_number(s.as_bytes()), "{s}");
        }
        for s in ["", "-", "01", "1.", ".5", "1e5", "NaN", "-Infinity", "1.2.3", " 1"] {
            assert!(!is_number(s.as_bytes()), "{s}");
        }
    }
}
