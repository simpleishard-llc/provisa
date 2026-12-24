//! A float's shortest JSON number (REQ-2171), orjson's string spelling, the civil calendar,
//! and `iso8601_duration` for intervals.

/// A JSON string as orjson escapes it: `"` and `\`, the C0 controls (`\b \t \n \f \r` short,
/// the rest `\u00xx`); everything else, DEL and non-ASCII included, written raw.
pub fn write_str(out: &mut Vec<u8>, s: &[u8]) {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    out.push(b'"');
    let mut start = 0;
    for (i, &b) in s.iter().enumerate() {
        let esc: &[u8] = match b {
            b'"' => b"\\\"",
            b'\\' => b"\\\\",
            0x08 => b"\\b",
            0x09 => b"\\t",
            0x0a => b"\\n",
            0x0c => b"\\f",
            0x0d => b"\\r",
            0x00..=0x1f => b"",
            _ => continue,
        };
        out.extend_from_slice(&s[start..i]);
        if esc.is_empty() {
            out.extend_from_slice(b"\\u00");
            out.push(HEX[(b >> 4) as usize]);
            out.push(HEX[(b & 15) as usize]);
        } else {
            out.extend_from_slice(esc);
        }
        start = i + 1;
    }
    out.extend_from_slice(&s[start..]);
    out.push(b'"');
}

/// The shortest round-trip digits of a finite float: (negative, digits without leading or
/// trailing zeros ("0" for zero), e10) with value = 0.digits × 10^e10.
pub fn shortest(f: f64) -> (bool, Vec<u8>, i32) {
    let mut buf = ryu::Buffer::new();
    digits_of(buf.format_finite(f).as_bytes())
}

/// [`shortest`] at a real's width: the fewest digits that read back as `f` as a float4.
pub fn shortest32(f: f32) -> (bool, Vec<u8>, i32) {
    let mut buf = ryu::Buffer::new();
    digits_of(buf.format_finite(f).as_bytes())
}

/// (negative, digits, e10) of ryu's text of a finite float.
fn digits_of(text: &[u8]) -> (bool, Vec<u8>, i32) {
    let (neg, body) = if text[0] == b'-' { (true, &text[1..]) } else { (false, text) };
    let (mant, exp_part) = match body.iter().position(|&c| c == b'e' || c == b'E') {
        Some(p) => (&body[..p], Some(&body[p + 1..])),
        None => (body, None),
    };
    let mut digits: Vec<u8> = Vec::with_capacity(24);
    let mut point: i32 = -1;
    for &c in mant {
        if c == b'.' {
            point = digits.len() as i32;
        } else {
            digits.push(c);
        }
    }
    if point < 0 {
        point = digits.len() as i32;
    }
    let e10: i32 = exp_part.map(|e| std::str::from_utf8(e).unwrap().parse::<i32>().unwrap()).unwrap_or(0);
    let lead = digits.iter().take(digits.len() - 1).take_while(|&&c| c == b'0').count();
    let mut end = digits.len();
    while end - lead > 1 && digits[end - 1] == b'0' {
        end -= 1;
    }
    let d = digits[lead..end].to_vec();
    if d == b"0" {
        return (neg, d, 0);
    }
    (neg, d, e10 + point - lead as i32)
}

/// Fixed notation of 0.d × 10^e10 with at least one fractional digit.
pub fn fixed(out: &mut Vec<u8>, d: &[u8], e10: i32) {
    if e10 <= 0 {
        out.extend_from_slice(b"0.");
        out.extend(std::iter::repeat(b'0').take((-e10) as usize));
        out.extend_from_slice(d);
    } else if (e10 as usize) >= d.len() {
        out.extend_from_slice(d);
        out.extend(std::iter::repeat(b'0').take(e10 as usize - d.len()));
        out.extend_from_slice(b".0");
    } else {
        out.extend_from_slice(&d[..e10 as usize]);
        out.push(b'.');
        out.extend_from_slice(&d[e10 as usize..]);
    }
}

/// A double precision in its standard JSON form (REQ-2171, REQ-1908, amended 2026-12-11): the
/// shortest digits that read back as the same double, laid out as ECMAScript's Number::toString
/// (JSON.stringify) lays them out: fixed notation for a decimal exponent in [-6, 21), else
/// `d[.ddd]e±x`; `0`, and `-0` for a negative zero, which reads back as itself. NaN and the
/// infinities, which no JSON number spells, are the strings `"NaN"`, `"Infinity"`, `"-Infinity"`
/// (REQ-1908, REQ-2171: never null, which no client could tell from NULL). pgwire keeps
/// float8out's text.
pub fn write_f64(out: &mut Vec<u8>, f: f64) {
    if special(out, f) {
        return;
    }
    let (neg, d, e10) = shortest(f);
    json_digits(out, neg, &d, e10);
}

/// A real in its standard JSON form at its own width (REQ-2171): [`write_f64`]'s layout of the
/// fewest digits that read back as the same float4, so 0.1 is `0.1`, not the widened double's
/// `0.10000000149011612`, and 16777216 is `16777216`.
pub fn write_f32(out: &mut Vec<u8>, f: f32) {
    if special(out, f as f64) {
        return;
    }
    let (neg, d, e10) = shortest32(f);
    json_digits(out, neg, &d, e10);
}

/// A finite float as `json_response._float` spells it, which is what `/data/sql` and the other data
/// routes answer with (REQ-1867): the same digits in Python's layout, fixed with a fraction for a
/// decimal exponent in [-5, 16) (`5.0`), else `d[.ddd]e±x`. None for NaN and the infinities, which
/// have no number: that response writes the text of each (`text::float_special`, REQ-1908, REQ-2171).
pub fn response_float(f: f64, real: bool) -> Option<Vec<u8>> {
    if !f.is_finite() {
        return None;
    }
    let (neg, d, e10) = if real { shortest32(f as f32) } else { shortest(f) };
    let mut out = Vec::with_capacity(24);
    if neg {
        out.push(b'-');
    }
    if d == b"0" {
        out.extend_from_slice(b"0.0");
    } else if (-5..16).contains(&(e10 - 1)) {
        fixed(&mut out, &d, e10);
    } else {
        scientific(&mut out, &d, e10 - 1);
    }
    Some(out)
}

/// NaN and the infinities as their JSON strings; false for a finite float.
fn special(out: &mut Vec<u8>, f: f64) -> bool {
    if f.is_nan() {
        out.extend_from_slice(b"\"NaN\"");
    } else if f.is_infinite() {
        out.extend_from_slice(if f > 0.0 { b"\"Infinity\"" } else { b"\"-Infinity\"" });
    } else {
        return false;
    }
    true
}

/// 0.d × 10^e10 as ECMAScript's Number::toString writes it: fixed for a decimal exponent in
/// [-6, 21), else `d[.ddd]e±x` with no exponent padding.
fn json_digits(out: &mut Vec<u8>, neg: bool, d: &[u8], e10: i32) {
    if neg {
        out.push(b'-');
    }
    if d == b"0" {
        out.push(b'0');
        return;
    }
    let sci = e10 - 1;
    if (-6..21).contains(&sci) {
        if e10 <= 0 {
            out.extend_from_slice(b"0.");
            out.extend(std::iter::repeat_n(b'0', (-e10) as usize));
            out.extend_from_slice(d);
        } else if (e10 as usize) >= d.len() {
            out.extend_from_slice(d);
            out.extend(std::iter::repeat_n(b'0', e10 as usize - d.len()));
        } else {
            out.extend_from_slice(&d[..e10 as usize]);
            out.push(b'.');
            out.extend_from_slice(&d[e10 as usize..]);
        }
        return;
    }
    scientific(out, d, sci);
}

/// `d[.ddd]e±x`, the exponent without padding.
fn scientific(out: &mut Vec<u8>, d: &[u8], sci: i32) {
    out.push(d[0]);
    if d.len() > 1 {
        out.push(b'.');
        out.extend_from_slice(&d[1..]);
    }
    out.push(b'e');
    out.push(if sci < 0 { b'-' } else { b'+' });
    push_int(out, sci.unsigned_abs() as i128);
}

/// (year, month, day) of a day count from 1970-01-01 (proleptic Gregorian).
pub fn civil(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (if m <= 2 { y + 1 } else { y }, m, d)
}

/// `iso8601_duration` of an interval's PostgreSQL parts.
pub fn iso8601_duration(out: &mut Vec<u8>, months: i64, days: i64, micros: i64) {
    let (m, d, u) = (months as i128, days as i128, micros as i128);
    if (m, d, u) != (0, 0, 0) && m.max(d).max(u) <= 0 {
        out.push(b'-');
        iso8601(out, -m, -d, -u);
    } else {
        iso8601(out, m, d, u);
    }
}

fn push_int(out: &mut Vec<u8>, v: i128) {
    let mut b = itoa::Buffer::new();
    out.extend_from_slice(b.format(v).as_bytes());
}

fn iso8601(out: &mut Vec<u8>, months: i128, days: i128, micros: i128) {
    // int(months / 12): a float quotient truncated; exact for any i64 month count below 2^53.
    let years = ((months as f64) / 12.0).trunc() as i128;
    let months = months - years * 12;
    let sign: &[u8] = if micros < 0 { b"-" } else { b"" };
    let a = micros.abs();
    let hours = a / 3_600_000_000;
    let minutes = (a % 3_600_000_000) / 60_000_000;
    let rem = a % 60_000_000;
    let secs = rem / 1_000_000;
    let frac = rem % 1_000_000;
    let start = out.len();
    out.push(b'P');
    if years != 0 {
        push_int(out, years);
        out.push(b'Y');
    }
    if months != 0 {
        push_int(out, months);
        out.push(b'M');
    }
    if days != 0 {
        push_int(out, days);
        out.push(b'D');
    }
    let has_date = out.len() > start + 1;
    let has_time = hours != 0 || minutes != 0 || secs != 0 || frac != 0;
    if !has_date && !has_time {
        out.extend_from_slice(b"T0S");
        return;
    }
    if has_time {
        out.push(b'T');
        if hours != 0 {
            out.extend_from_slice(sign);
            push_int(out, hours);
            out.push(b'H');
        }
        if minutes != 0 {
            out.extend_from_slice(sign);
            push_int(out, minutes);
            out.push(b'M');
        }
        if secs != 0 || frac != 0 {
            out.extend_from_slice(sign);
            push_int(out, secs);
            if frac != 0 {
                out.push(b'.');
                let s = format!("{:06}", frac);
                out.extend_from_slice(s.trim_end_matches('0').as_bytes());
            }
            out.push(b'S');
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn f8(f: f64) -> String {
        let mut out = Vec::new();
        write_f64(&mut out, f);
        String::from_utf8(out).unwrap()
    }

    fn f4(f: f32) -> String {
        let mut out = Vec::new();
        write_f32(&mut out, f);
        String::from_utf8(out).unwrap()
    }

    #[test]
    fn a_data_routes_float_is_as_python_writes_it() {
        for (f, t) in [
            (0.0, "0.0"),
            (-0.0, "-0.0"),
            (5.0, "5.0"),
            (-1.5, "-1.5"),
            (0.0001, "0.0001"),
            (0.000015, "0.000015"),
            (0.0000015, "1.5e-6"),
            (1e15, "1000000000000000.0"),
            (1.2345678901234568e15, "1234567890123456.8"),
            (1e16, "1e+16"),
            (1.2345678901234567e19, "1.2345678901234567e+19"),
            (1e300, "1e+300"),
        ] {
            assert_eq!(response_float(f, false).unwrap(), t.as_bytes(), "{f}");
        }
        assert_eq!(response_float(0.1f32 as f64, true).unwrap(), b"0.1");
        assert_eq!(response_float(f64::NAN, false), None);
        assert_eq!(response_float(f64::NEG_INFINITY, false), None);
    }

    #[test]
    fn a_double_is_its_shortest_json_number() {
        for (f, t) in [
            (0.0, "0"),
            (-0.0, "-0"),
            (1.0, "1"),
            (0.1, "0.1"),
            (0.0001, "0.0001"),
            (0.00001, "0.00001"),
            (0.000001, "0.000001"),
            (1e-7, "1e-7"),
            (16777216.0, "16777216"),
            (1e15, "1000000000000000"),
            (1.2345678901234568e17, "123456789012345680"),
            (1e20, "100000000000000000000"),
            (1e21, "1e+21"),
            (1e300, "1e+300"),
            (5e-324, "5e-324"),
            (f64::NAN, "\"NaN\""),
            (f64::NEG_INFINITY, "\"-Infinity\""),
        ] {
            assert_eq!(f8(f), t, "{f:e}");
        }
    }

    #[test]
    fn a_real_is_its_shortest_json_number_at_its_width() {
        for (f, t) in [
            (0.0f32, "0"),
            (-0.0, "-0"),
            (0.1, "0.1"),
            (1000000.0, "1000000"),
            (16777216.0, "16777216"),
            (1.5e10, "15000000000"),
            (f32::MAX, "3.4028235e+38"),
            (1e-45, "1e-45"),
            (f32::INFINITY, "\"Infinity\""),
        ] {
            assert_eq!(f4(f), t, "{f:e}");
        }
    }
}

/// An integer's decimal text, appended to `out` (at 64-bit width when it fits: the common case,
/// and twice as fast to format as 128-bit).
pub fn write_int(out: &mut Vec<u8>, i: i128) {
    match i64::try_from(i) {
        Ok(v) => out.extend_from_slice(itoa::Buffer::new().format(v).as_bytes()),
        Err(_) => out.extend_from_slice(itoa::Buffer::new().format(i).as_bytes()),
    }
}
