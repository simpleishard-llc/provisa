// REQ-1877 (amended 2026-12-12, A QUERY IS PREPARED ONCE PER SHAPE): the values a client wrote in
// a document's text, read as variables are. A kept read is found by its document without them, and
// binds each as it binds a variable; one the plan reads is in its key by its text, as a variable's
// value is (front.rs, `shape`), so texts that differ only in it never share a plan.
//
// What is a value is the rule of the generated-GraphQL stage (provisa/api/generated_plan.py,
// `_LITERAL` and `_value_of`): a string with no quote, backslash or control character but a tab,
// a number as GraphQL's grammar writes one that is not part of a name, an integer within 32 bits.
// A document with a block string has none: what one says is not the text between its quotes. A
// date, a timestamp or a UUID is a value too (amended 2026-12-14, DATES, TIMESTAMPS AND UUIDS ARE
// VALUES TOO): the compiler binds it as its column's type, and one it reads is in the plan's key.

use std::ops::Range;

/// Where each value written in `query` stands, in order.
pub fn written(query: &str) -> Vec<Range<usize>> {
    let mut out = Vec::new();
    if query.contains("\"\"\"") {
        return out;
    }
    let text = query.as_bytes();
    let mut at = 0;
    while at < text.len() {
        match text[at] {
            b'#' => {
                while at < text.len() && !matches!(text[at], b'\n' | b'\r') {
                    at += 1;
                }
            }
            b'"' => {
                let (end, clean) = string(text, at);
                if clean {
                    out.push(at..end);
                }
                at = end;
            }
            b'-' | b'0'..=b'9' => {
                let end = number(text, at);
                let after = text.get(end).copied();
                let before = at.checked_sub(1).map(|b| text[b]);
                if end > at
                    && !after.is_some_and(|b| is_name(b) || b == b'.' || b == b'"')
                    && !before.is_some_and(|b| b == b'.' || b == b'"')
                    && fits(&query[at..end])
                {
                    out.push(at..end);
                }
                at = end.max(at + 1);
                while at < text.len() && (is_name(text[at]) || text[at] == b'.') {
                    at += 1;
                }
            }
            b if is_name(b) => {
                while at < text.len() && is_name(text[at]) {
                    at += 1;
                }
            }
            _ => at += 1,
        }
    }
    out
}

fn is_name(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

/// The end of the string that opens at `at`, past its closing quote, and whether it is a value.
/// One a line ends before it closes is not.
fn string(text: &[u8], at: usize) -> (usize, bool) {
    let (mut end, mut clean) = (at + 1, true);
    while end < text.len() {
        match text[end] {
            b'"' => return (end + 1, clean),
            b'\n' | b'\r' => return (end, false),
            b'\\' => {
                clean = false;
                end += 1;
            }
            b'\t' => {}
            0..=0x1f => clean = false,
            _ => {}
        }
        end += 1;
    }
    (text.len(), false)
}

/// The end of the number that begins at `at`, as GraphQL's grammar writes one; `at` when none
/// does.
fn number(text: &[u8], at: usize) -> usize {
    let digits = |from: usize| from + text[from..].iter().take_while(|b| b.is_ascii_digit()).count();
    let mut end = at + usize::from(text[at] == b'-');
    match text.get(end) {
        Some(b'0') => end += 1,
        Some(b'1'..=b'9') => end = digits(end),
        _ => return at,
    }
    if text.get(end) == Some(&b'.') && text.get(end + 1).is_some_and(u8::is_ascii_digit) {
        end = digits(end + 1);
    }
    if matches!(text.get(end), Some(b'e' | b'E')) {
        let sign = usize::from(matches!(text.get(end + 1), Some(b'+' | b'-')));
        if text.get(end + 1 + sign).is_some_and(u8::is_ascii_digit) {
            end = digits(end + 1 + sign);
        }
    }
    end
}

/// Whether a number is a value: any float, and an integer within 32 bits.
fn fits(number: &str) -> bool {
    number.contains(['.', 'e', 'E']) || number.parse::<i32>().is_ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn values(query: &str) -> Vec<&str> {
        written(query).into_iter().map(|at| &query[at]).collect()
    }

    #[test]
    fn each_value_written_in_the_text_is_found_in_order() {
        let query = r#"{ a(where: {id: {_eq: 5}, zone: {_eq: "x y"}, f: {_gt: -1.5e3}}, limit: 10) { id } }"#;
        assert_eq!(values(query), ["5", r#""x y""#, "-1.5e3", "10"]);
        assert_eq!(values("{ a(n: -0, t: \"a\tb\") { id } }"), ["-0", "\"a\tb\""]);
    }

    #[test]
    fn what_is_not_a_value_stays_in_the_text() {
        for query in [
            r#"{ a(z: "a\"b") { id } }"#,
            r#"{ a(z: "a\nb") { id } }"#,
            "{ a(z: \"a\u{1}b\") { id } }",
            "{ a(n: 2147483648) { id } }",
            "{ a(n: 007) { id } }",
            "{ a(n: 1x) { id } }",
            "{ a2(n: $v1) { id } }",
            "{ a(n: true, e: ASC) { id } }",
            "# 5 \"x\"\n{ a { id } }",
            "{ a(z: \"open\n) { id } }",
            "{ a(z: \"\"\"b\"\"\", n: 5) { id } }",
            "{ a(n: 1.) { id } }",
        ] {
            assert_eq!(values(query), Vec::<&str>::new(), "{query}");
        }
        assert_eq!(values("{ a(n: 2147483647, m: -2147483648) { id } }"), ["2147483647", "-2147483648"]);
        assert_eq!(values(r#"{ a(z: "a\"b", n: 3) { id } }"#), ["3"]);
    }

    #[test]
    fn a_date_a_timestamp_and_a_uuid_are_values() {
        let query = r#"{ a(where: {d: {_lt: "2024-01-01"}, t: {_gte: "2024-01-01T10:00:00.5+05:30"}, u: {_eq: "00000000-0000-0000-0000-000000000007"}}) { id } }"#;
        assert_eq!(
            values(query),
            [r#""2024-01-01""#, r#""2024-01-01T10:00:00.5+05:30""#, r#""00000000-0000-0000-0000-000000000007""#]
        );
    }
}
