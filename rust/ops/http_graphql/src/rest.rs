// A read of a table over REST (provisa/api/rest/generator.py, `rest_table_endpoint`):
// `GET /data/rest/{domain}/{table}`, what it asks for in its query string. Its `filter` is JSON,
// `[{"field": ..., "comparator": ..., "value": ...}]`: each value there that a kept read may bind is
// read as a variable named by its number, as one written in a GraphQL text is (written.rs). The rest of
// the query string names the read as it was sent.
//
// Python's, whatever they say: a path whose names are not plain, a parameter sent twice or one the
// endpoint does not read (the middleware may), time travel, and a filter Python reads otherwise.

use std::borrow::Cow;
use std::ops::Range;

use crate::json::{self, Body};
use crate::sparql::decoded;

const PREFIX: &str = "/data/rest/";
/// What the endpoint reads of the query string but `filter`, `as_of` and `as_recorded`.
const NAMES: [&str; 8] = [
    "limit",
    "offset",
    "fields",
    "orderBy",
    "params",
    "aggregate",
    "groupBy",
    "includeNodes",
];
/// The comparisons whose value reaches the statement as one bound parameter, as a filter names them.
const COMPARISONS: [&str; 6] = [r#""eq""#, r#""neq""#, r#""gt""#, r#""gte""#, r#""lt""#, r#""lte""#];
/// Between what names the read and its filter: no target holds one.
const MARK: char = '\0';

/// Whether `path` is a table's: two names, each of characters no URL escapes.
pub fn is_table(path: &str) -> bool {
    let Some((domain, table)) = path.strip_prefix(PREFIX).and_then(|names| names.split_once('/')) else {
        return false;
    };
    is_plain(domain) && is_plain(table)
}

/// Whether `name` is of characters no URL escapes.
pub fn is_plain(name: &str) -> bool {
    !name.is_empty()
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.' | b'~'))
}

/// The read `target` asks for, its document the target without its filter, then the filter; None
/// for any that is Python's.
pub fn body(target: &str) -> Option<Body<'_>> {
    let (path, string) = target.split_once('?').unwrap_or((target, ""));
    if !is_table(path) || (string.is_empty() && target.ends_with('?')) {
        return None;
    }
    // Starlette reads a byte that should have been escaped as Latin-1; and none here is `MARK`.
    if !string.bytes().all(|b| b.is_ascii_graphic()) {
        return None;
    }
    let (mut query, mut said, mut filter) = (path.to_string(), Vec::new(), None);
    for pair in string.split('&').filter(|_| !string.is_empty()) {
        // One with no `=` is blank.
        let (name, value) = pair.split_once('=').unwrap_or((pair, ""));
        if said.contains(&name) {
            return None;
        }
        said.push(name);
        if name == "filter" {
            filter = Some(decoded(value.as_bytes())?);
        } else if NAMES.contains(&name) {
            query.push(if query.len() == path.len() { '?' } else { '&' });
            query.push_str(pair);
        } else {
            return None;
        }
    }
    let mut written = Vec::new();
    if let Some(filter) = filter {
        query.push(MARK);
        let from = query.len();
        written = values(&filter)?
            .into_iter()
            .map(|at| at.start + from..at.end + from)
            .collect();
        query.push_str(&filter);
    }
    Some(Body {
        query: Cow::Owned(query),
        operation: None,
        variables: Vec::new(),
        written,
        sql: None,
        sparql: None,
    })
}

/// The filter of the read `target` asks for, and where each value a read may bind stands in it.
pub fn filter(target: &str) -> Option<(String, Vec<Range<usize>>)> {
    let body = body(target)?;
    let Some(from) = body.query.find(MARK).map(|at| at + MARK.len_utf8()) else {
        return Some(Default::default());
    };
    let written = body.written.iter().map(|at| at.start - from..at.end - from).collect();
    Some((body.query[from..].to_string(), written))
}

/// Where each entry's value stands in `filter`, when a read may bind it; None when Python reads
/// the filter otherwise. A blank one is none.
fn values(filter: &str) -> Option<Vec<Range<usize>>> {
    if filter.is_empty() {
        return Some(Vec::new());
    }
    let mut held = Vec::new();
    for entry in json::entries(filter)? {
        let named = |wanted: &str| entry.iter().find(|(name, _)| name == wanted).map(|(_, text)| *text);
        let (Some(value), Some(comparator)) = (named("value"), named("comparator")) else {
            continue;
        };
        if COMPARISONS.contains(&comparator) && json::bindable(value).is_some() {
            // `value` is a slice of `filter`.
            let start = value.as_ptr() as usize - filter.as_ptr() as usize;
            held.push(start..start + value.len());
        }
    }
    Some(held)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn escaped(text: &str) -> String {
        text.bytes().map(|b| format!("%{b:02X}")).collect()
    }

    #[test]
    fn a_table_is_named_by_two_plain_names() {
        for path in ["/data/rest/sales/orders", "/data/rest/s-1/o_2.x~"] {
            assert!(is_table(path), "{path}");
        }
        for path in [
            "/data/rest/sales",
            "/data/rest/sales/",
            "/data/rest//orders",
            "/data/rest/sales/commands/c",
            "/data/rest/s%20/o",
            "/data/restx/a/b",
            "/data/graphql",
        ] {
            assert!(!is_table(path), "{path}");
        }
    }

    #[test]
    fn a_filter_s_values_are_read_by_their_numbers() {
        let sent = r#"[{"field":"id","comparator":"gt","value":5}, {"value":"é\n","field":"zone","comparator":"eq"},{"field":"a","comparator":"in","value":[1]},{"field":"a","comparator":"like","value":"x"}]"#;
        let target = format!("/data/rest/s/o?limit=2&filter={}&fields=id%2Czone", escaped(sent));
        let read = body(&target).unwrap();
        assert_eq!(read.query, format!("/data/rest/s/o?limit=2&fields=id%2Czone\0{sent}"));
        assert_eq!(
            (read.variable("0"), read.variable("1"), read.variable("2")),
            (Some("5"), Some(r#""é\n""#), None)
        );
        let (text, written) = filter(&target).unwrap();
        assert_eq!(text, sent);
        assert_eq!(
            written.iter().map(|at| &text[at.clone()]).collect::<Vec<_>>(),
            ["5", r#""é\n""#]
        );
    }

    #[test]
    fn where_the_filter_stands_and_how_it_is_escaped_names_no_other_read() {
        let same = body("/data/rest/s/o?filter=%5B%5D&limit=1").unwrap();
        assert_eq!(same.query, body("/data/rest/s/o?limit=1&filter=[]").unwrap().query);
        assert_ne!(same.query, body("/data/rest/s/o?limit=1").unwrap().query);
        assert_eq!(body("/data/rest/s/o").unwrap().query, "/data/rest/s/o");
        assert_eq!(body("/data/rest/s/o?aggregate").unwrap().query, "/data/rest/s/o?aggregate");
        assert_eq!(filter("/data/rest/s/o"), Some((String::new(), Vec::new())));
        assert_eq!(filter("/data/rest/s/o?filter="), Some((String::new(), Vec::new())));
    }

    #[test]
    fn what_python_reads_otherwise_is_python_s() {
        for string in [
            "?",
            "?limit=1&",
            "?limit=1&limit=1",
            "?filter=[]&filter=[]",
            "?role=x",
            "?as_of=2024-01-01",
            "?as_recorded=2024-01-01",
            "?domains=x",
            "?li%6Dit=1",
            "?filter=%",
            "?filter=%ff",
            "?filter=[",
            "?filter={}",
            "?filter=[1]",
            "?filter=[{}]x",
            "?filter=[{\"value\":1,\"value\":2}]",
            "?filter=[{\"value\":NaN}]",
            "?filter=é",
            "?limit=1\0",
        ] {
            assert!(body(&format!("/data/rest/s/o{string}")).is_none(), "{string}");
        }
    }
}
