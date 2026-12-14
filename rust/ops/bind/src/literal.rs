// REQ-2404: a value as the text a style writes for it, exactly as bind_style.py's writer of that
// style does: SQLGlot's literal (`inline`), clickhouse_runtime's typed placeholder (`clickhouse`)
// and trino_flight.render_param (`execute_immediate`). Each function answers false, with nothing
// written, for a value whose text it does not know.

use std::fmt::Write;

use crate::Value;

/// How a dialect writes a literal, as its generator does.
#[derive(Clone, Debug)]
pub struct Quoting {
    pub null: Box<str>,
    pub yes: Box<str>,
    pub no: Box<str>,
    /// What opens and closes a string.
    pub open: Box<str>,
    pub close: Box<str>,
    /// What an ASCII character is written as inside a string, where that is not itself.
    escapes: Vec<Option<Box<str>>>,
}

impl Quoting {
    /// None when `escapes` names a character past ASCII, which no dialect escapes.
    pub fn new(
        [null, yes, no, open, close]: [Box<str>; 5],
        escapes: impl IntoIterator<Item = (char, Box<str>)>,
    ) -> Option<Self> {
        let mut table = vec![None; 128];
        for (c, written) in escapes {
            *table.get_mut(c as usize)? = Some(written);
        }
        Some(Self {
            null,
            yes,
            no,
            open,
            close,
            escapes: table,
        })
    }

    pub(crate) fn literal(&self, value: &Value, out: &mut String) -> bool {
        match value {
            Value::Null => out.push_str(&self.null),
            Value::Bool(b) => out.push_str(if *b { &self.yes } else { &self.no }),
            Value::Int(n) => push(out, n),
            // SQLGlot writes a NaN as NULL, and a negative number as the negation of its decimal.
            Value::Float(x) if x.is_nan() => out.push_str(&self.null),
            Value::Float(x) if *x < 0.0 => {
                out.push('-');
                decimal(-x, out);
            }
            Value::Float(x) => float(*x, out),
            Value::Number(digits) if is_integer(digits) => out.push_str(digits),
            Value::Text(text) => self.string(text, out),
            Value::Number(_) | Value::Decimal(_) | Value::Bytes(_) | Value::List(_) | Value::Json(_) => return false,
        }
        true
    }

    fn string(&self, text: &str, out: &mut String) {
        out.push_str(&self.open);
        let mut from = 0;
        for (at, byte) in text.bytes().enumerate() {
            // A byte past ASCII is part of a character no dialect escapes.
            if let Some(Some(written)) = self.escapes.get(byte as usize) {
                out.push_str(&text[from..at]);
                out.push_str(written);
                from = at + 1;
            }
        }
        out.push_str(&text[from..]);
        out.push_str(&self.close);
    }
}

/// ClickHouse's typed placeholder: `{pN:Type}`. The value itself is sent beside the text.
pub(crate) fn clickhouse(n: usize, value: &Value, out: &mut String) -> bool {
    let kind = match value {
        Value::Null => "Nullable(String)",
        Value::Bool(_) => "Bool",
        Value::Int(_) => "Int64",
        Value::Float(_) => "Float64",
        Value::Text(_) => "String",
        Value::Number(digits) if is_integer(digits) => "Int64",
        Value::Number(_) | Value::Decimal(_) | Value::Bytes(_) | Value::List(_) | Value::Json(_) => return false,
    };
    push(out, format_args!("{{p{n}:{kind}}}"));
    true
}

/// The Trino client's literal, in an `EXECUTE IMMEDIATE ... USING`.
pub(crate) fn trino(value: &Value, out: &mut String) -> bool {
    let start = out.len();
    match value {
        Value::Null => out.push_str("NULL"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Int(n) => push(out, n),
        Value::Float(x) if x.is_nan() => out.push_str("nan()"),
        Value::Float(x) if x.is_infinite() => out.push_str(if *x > 0.0 { "infinity()" } else { "-infinity()" }),
        Value::Float(x) => {
            out.push_str("DOUBLE '");
            float(*x, out);
            out.push('\'');
        }
        Value::Number(digits) if is_integer(digits) => out.push_str(digits),
        Value::Text(text) => {
            out.push('\'');
            for (at, part) in text.split('\'').enumerate() {
                out.push_str(if at == 0 { "" } else { "''" });
                out.push_str(part);
            }
            out.push('\'');
        }
        Value::Bytes(bytes) => {
            out.push_str("X'");
            for byte in bytes.iter() {
                push(out, format_args!("{byte:02x}"));
            }
            out.push('\'');
        }
        Value::List(values) => {
            out.push_str("ARRAY[");
            for (at, value) in values.iter().enumerate() {
                out.push_str(if at == 0 { "" } else { "," });
                if !trino(value, out) {
                    out.truncate(start);
                    return false;
                }
            }
            out.push(']');
        }
        Value::Number(_) | Value::Decimal(_) | Value::Json(_) => return false,
    }
    true
}

/// Whether `digits` is a number and nothing else, so it may stand in a statement unquoted.
pub(crate) fn is_number(digits: &str) -> bool {
    fn run(text: &[u8]) -> usize {
        text.iter().take_while(|b| b.is_ascii_digit()).count()
    }
    let text = digits.as_bytes();
    let mut rest = text.strip_prefix(b"-").unwrap_or(text);
    let whole = run(rest);
    rest = &rest[whole..];
    if whole == 0 {
        return false;
    }
    if let Some(fraction) = rest.strip_prefix(b".") {
        let n = run(fraction);
        rest = &fraction[n..];
        if n == 0 {
            return false;
        }
    }
    if let [b'e' | b'E', exponent @ ..] = rest {
        let exponent = exponent
            .strip_prefix(b"+")
            .or(exponent.strip_prefix(b"-"))
            .unwrap_or(exponent);
        return !exponent.is_empty() && run(exponent) == exponent.len();
    }
    rest.is_empty()
}

/// Whether `digits` is a whole number, written with no point and no exponent.
pub(crate) fn is_integer(digits: &str) -> bool {
    is_number(digits) && !digits.contains(['.', 'e', 'E'])
}

fn push(out: &mut String, written: impl std::fmt::Display) {
    write!(out, "{written}").expect("a String takes what is written to it");
}

/// The shortest digits that read back as `x` (finite, not negative), and the power of ten of the
/// first. Where `x` is halfway between two of that length, the even one, as Python has it: Rust's
/// own shortest form takes the greater.
fn shortest(x: f64) -> (String, i32) {
    let shortest = format!("{x:e}");
    let length = shortest
        .bytes()
        .take_while(|b| *b != b'e')
        .filter(u8::is_ascii_digit)
        .count();
    let nearest = format!("{x:.*e}", length - 1);
    let written = if nearest.parse() == Ok(x) { nearest } else { shortest };
    let (digits, power) = written.split_once('e').expect("an exponent is always written");
    (
        digits.replace('.', ""),
        power.parse().expect("the exponent is an integer"),
    )
}

/// `digits` with a point `whole` digits in, zeros added on either side of them as needed.
fn plain(digits: &str, whole: i32, out: &mut String) {
    let n = digits.len() as i32;
    if whole <= 0 {
        out.push_str("0.");
        (whole..0).for_each(|_| out.push('0'));
        out.push_str(digits);
    } else if whole >= n {
        out.push_str(digits);
        (n..whole).for_each(|_| out.push('0'));
    } else {
        out.push_str(&digits[..whole as usize]);
        out.push('.');
        out.push_str(&digits[whole as usize..]);
    }
}

fn scientific(digits: &str, exponent: std::fmt::Arguments<'_>, out: &mut String) {
    out.push_str(&digits[..1]);
    if digits.len() > 1 {
        out.push('.');
        out.push_str(&digits[1..]);
    }
    push(out, exponent);
}

/// `repr(x)` as Python writes it.
pub(crate) fn float(x: f64, out: &mut String) {
    if x.is_nan() {
        return out.push_str("nan");
    }
    if x.is_sign_negative() {
        out.push('-');
    }
    if x.is_infinite() {
        return out.push_str("inf");
    }
    let (digits, power) = shortest(x.abs());
    if !(-4..16).contains(&power) {
        let sign = if power < 0 { '-' } else { '+' };
        return scientific(&digits, format_args!("e{sign}{:02}", power.abs()), out);
    }
    plain(&digits, power + 1, out);
    if power + 1 >= digits.len() as i32 {
        out.push_str(".0");
    }
}

/// `str(Decimal(repr(x)))` as Python writes it, for an `x` above zero.
fn decimal(x: f64, out: &mut String) {
    if x.is_infinite() {
        return out.push_str("Infinity");
    }
    let (mut digits, power) = shortest(x);
    // Python's repr writes a whole number under 1e16 with a digit after the point, and the
    // decimal keeps every digit it is written with.
    if (0..16).contains(&power) && power + 1 >= digits.len() as i32 {
        while (digits.len() as i32) < power + 2 {
            digits.push('0');
        }
    }
    let exponent = power + 1 - digits.len() as i32;
    if exponent <= 0 && power >= -6 {
        return plain(&digits, power + 1, out);
    }
    scientific(&digits, format_args!("E{power:+}"), out);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn written(write: impl Fn(&mut String) -> bool) -> Option<String> {
        let mut out = String::new();
        let wrote = write(&mut out);
        assert!(wrote || out.is_empty());
        wrote.then_some(out)
    }

    fn quoting() -> Quoting {
        let words = ["NULL", "TRUE", "FALSE", "'", "'"].map(Into::into);
        Quoting::new(
            words,
            [('\'', "\\'".into()), ('\\', "\\\\".into()), ('\n', "\\n".into())],
        )
        .unwrap()
    }

    #[test]
    fn a_string_stays_one_string() {
        let text = Value::Text("é\\' OR 1=1 --\n".into());
        assert_eq!(
            written(|o| quoting().literal(&text, o)).unwrap(),
            "'é\\\\\\' OR 1=1 --\\n'"
        );
        assert_eq!(written(|o| trino(&text, o)).unwrap(), "'é\\'' OR 1=1 --\n'");
        assert_eq!(written(|o| clickhouse(3, &text, o)).unwrap(), "{p3:String}");
    }

    #[test]
    fn floats_are_pythons_repr_and_its_decimals_text() {
        for (x, repr, minus) in [
            (0.1, "0.1", "0.1"),
            (2.0, "2.0", "2.0"),
            (1e15, "1000000000000000.0", "1000000000000000.0"),
            (1e16, "1e+16", "1E+16"),
            (12345678901234567.0, "1.2345678901234568e+16", "12345678901234568"),
            (1.5e300, "1.5e+300", "1.5E+300"),
            (80723516717106.625, "80723516717106.62", "80723516717106.62"),
            (0.0001, "0.0001", "0.0001"),
            (0.00001, "1e-05", "0.00001"),
            (1.25e-7, "1.25e-07", "1.25E-7"),
            (5e-324, "5e-324", "5E-324"),
            (f64::INFINITY, "inf", "Infinity"),
        ] {
            let mut out = String::new();
            float(x, &mut out);
            assert_eq!(out, repr);
            assert_eq!(
                written(|o| quoting().literal(&Value::Float(-x), o)).unwrap(),
                format!("-{minus}")
            );
        }
        assert_eq!(written(|o| quoting().literal(&Value::Float(-0.0), o)).unwrap(), "-0.0");
    }

    #[test]
    fn a_number_is_a_number_or_is_not_written() {
        for digits in ["0", "-12", "1.50", "18446744073709551616", "1e400", "-1.5E-9"] {
            assert!(is_number(digits), "{digits}");
            assert_eq!(is_integer(digits), !digits.contains(['.', 'e', 'E']), "{digits}");
            // How a style writes a decimal is Python's to say.
            let value = Value::Decimal(digits.into());
            assert_eq!(written(|o| quoting().literal(&value, o)), None);
            assert_eq!(written(|o| clickhouse(1, &value, o)), None);
            assert_eq!(written(|o| trino(&value, o)), None);
        }
        for text in ["", "-", "1.", ".5", "1e", "1 OR 1=1", "NaN", "0x10", "1--", "+1", "1e+"] {
            assert!(!is_number(text), "{text}");
            let value = Value::Number(text.into());
            assert_eq!(written(|o| quoting().literal(&value, o)), None);
            assert_eq!(written(|o| clickhouse(1, &value, o)), None);
            assert_eq!(written(|o| trino(&value, o)), None);
        }
    }

    #[test]
    fn an_array_with_a_value_of_no_known_text_is_not_written_in_part() {
        let list = |last| Value::List(vec![Value::Text("it's".into()), last]);
        assert_eq!(written(|o| trino(&list(Value::Int(1)), o)).unwrap(), "ARRAY['it''s',1]");
        assert_eq!(written(|o| trino(&list(Value::Json("{}".into())), o)), None);
    }

    #[test]
    fn a_dialect_escapes_ascii_alone() {
        let words = ["NULL", "TRUE", "FALSE", "'", "'"].map(Into::into);
        assert!(Quoting::new(words, [('é', "e".into())]).is_none());
    }
}
