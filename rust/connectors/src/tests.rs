// The parts whose answers Python's own were: what the reads, the calls and the retries are made of.

use std::collections::HashMap;
use std::sync::Arc;

use arrow::array::{Array, AsArray};
use arrow::datatypes::{DataType, Field, Float64Type, Int64Type, Schema};
use chrono::{TimeZone, Utc};

use crate::body;
use crate::http::Headers;
use crate::rows::{at_path, items, Column, Rows, Type, BATCH};
use crate::url::Url;
use crate::value::{dumps, parse, Form, Value};
use crate::wait::asked;

fn column(name: &str, kind: Type) -> Column {
    Column {
        name: name.to_owned(),
        kind,
    }
}

fn field(name: &str, data_type: DataType, ir: Option<&str>) -> Field {
    let field = Field::new(name, data_type, true);
    match ir {
        None => field,
        Some(ir) => field.with_metadata(HashMap::from([("provisa.ir".to_owned(), ir.to_owned())])),
    }
}

const COLUMNS: [(&str, Type); 5] = [
    ("text", Type::Text),
    ("whole", Type::Integer),
    ("real", Type::Number),
    ("yes", Type::Boolean),
    ("any", Type::Json),
];

/// The batches the rows of `answer` make, or what is raised as they are read.
fn read(answer: &str) -> Result<Vec<Result<arrow::array::RecordBatch, String>>, String> {
    let columns: Vec<Column> = COLUMNS.iter().map(|(n, k)| column(n, *k)).collect();
    let schema = Arc::new(Schema::new(vec![
        field("text", DataType::Utf8, None),
        field("whole", DataType::Int64, None),
        field("real", DataType::Float64, None),
        field("yes", DataType::Boolean, None),
        field("any", DataType::Utf8, Some("json")),
        field("asked", DataType::Utf8, None),
    ]));
    let answer = parse(answer.as_bytes()).map_err(|e| e.said())?;
    let mut rows = Rows::new(schema, &columns).map_err(|e| e.said())?;
    items(&answer, None, &columns, |item| rows.row(item, None)).map_err(|e| e.said())?;
    Ok(rows
        .finish()
        .into_iter()
        .map(|batch| batch.map_err(|e| e.said()))
        .collect())
}

fn one(answer: &str) -> arrow::array::RecordBatch {
    let mut batches = read(answer).unwrap();
    assert_eq!(batches.len(), 1);
    batches.remove(0).unwrap()
}

#[test]
fn a_value_is_held_as_its_column_declares_it() {
    let batch = one(
        r#"[{"text": 1.50, "whole": "12", "real": "2.5", "yes": "true", "any": {"b": [1, 2.0]}},
            {"text": true, "whole": 3.9, "real": 7, "yes": 0, "any": "x"},
            {"text": null, "other": 1}]"#,
    );
    let text = batch.column(0).as_string::<i32>();
    assert_eq!((text.value(0), text.value(1)), ("1.5", "True"));
    let whole = batch.column(1).as_primitive::<Int64Type>();
    assert_eq!((whole.value(0), whole.value(1)), (12, 3));
    let real = batch.column(2).as_primitive::<Float64Type>();
    assert_eq!((real.value(0), real.value(1)), (2.5, 7.0));
    let yes = batch.column(3).as_boolean();
    assert_eq!((yes.value(0), yes.value(1)), (true, false));
    let any = batch.column(4).as_string::<i32>();
    assert_eq!(any.value(1), "\"x\"");
    // Absent in the third row, and a field no column gives in every row.
    for at in 0..5 {
        assert!(batch.column(at).is_null(2), "column {at}");
    }
    assert_eq!(batch.column(5).null_count(), 3);
}

#[test]
fn a_value_its_column_cannot_hold_is_refused_by_column_and_type() {
    assert_eq!(
        read(r#"[{"whole": "1.5"}]"#).unwrap_err(),
        "ValueError: column 'whole' was given a value that is not of type integer"
    );
    assert_eq!(
        read(r#"[{"real": "wide"}]"#).unwrap_err(),
        "ValueError: column 'real' was given a value that is not of type number"
    );
    // Read by Python's int and refused by the Arrow field: refused with its batch.
    let batches = read(r#"[{"whole": 9223372036854775808}]"#).unwrap();
    assert_eq!(
        batches[0].as_ref().unwrap_err(),
        "OverflowError: Python int too large to convert to C long"
    );
}

#[test]
fn rows_come_in_batches_and_a_refused_one_keeps_its_place() {
    let mut rows = vec![r#"{"whole": 1}"#; BATCH + 1];
    rows[0] = r#"{"whole": 9223372036854775808}"#;
    let batches = read(&format!("[{}]", rows.join(","))).unwrap();
    assert_eq!(batches.len(), 2);
    assert!(batches[0].is_err());
    assert_eq!(batches[1].as_ref().unwrap().num_rows(), 1);
}

#[test]
fn the_last_of_a_repeated_key_is_the_one_read() {
    let batch = one(r#"[{"whole": 1, "text": "a", "whole": 2}]"#);
    assert_eq!(batch.column(1).as_primitive::<Int64Type>().value(0), 2);
}

#[test]
fn an_object_is_one_row_and_a_map_of_counts_a_row_for_each() {
    assert_eq!(one(r#"{"text": "a"}"#).num_rows(), 1);
    let columns = [column("status", Type::Text), column("count", Type::Integer)];
    let answer = parse(br#"{"sold": 3, "pending": 1}"#).unwrap();
    let mut found = Vec::new();
    items(&answer, None, &columns, |row| {
        found.push(dumps(&Value::Map(row.clone()), Form::Wire).unwrap());
        Ok(())
    })
    .unwrap();
    assert_eq!(found.len(), 2);
    assert!(String::from_utf8_lossy(&found[0]).contains("sold"));
}

#[test]
fn rows_are_found_at_their_path() {
    let answer = parse(br#"{"a": {"b": [{"c": 1}]}}"#).unwrap();
    assert!(matches!(
        at_path(&answer, Some("a.b.0.c")),
        Ok(Value::Int(1))
    ));
    assert_eq!(
        at_path(&answer, Some("a.x")).unwrap_err().said(),
        "KeyError: 'x'"
    );
    let said = at_path(&answer, Some("a.b.x")).unwrap_err().said();
    assert!(
        said.contains("Cannot navigate path 'a.b.x': 'x' not found in list"),
        "{said}"
    );
}

#[test]
fn json_is_read_as_python_reads_it() {
    assert!(matches!(parse(b"NaN"), Ok(Value::Float(f)) if f.is_nan()));
    assert!(matches!(parse(b"1e400"), Ok(Value::Float(f)) if f.is_infinite()));
    assert!(
        matches!(parse(b"123456789012345678901"), Ok(Value::Big(d)) if d == "123456789012345678901")
    );
    assert_eq!(
        parse(b"[1,]").unwrap_err().said(),
        "JSONDecodeError: Expecting value: line 1 column 4 (char 3)"
    );
}

#[test]
fn an_address_is_written_as_the_client_wrote_it() {
    let with = |address: &str, params: &[(&str, &str)]| {
        let params = params
            .iter()
            .map(|(n, v)| ((*n).to_owned(), vec![(*v).to_owned()]))
            .collect();
        Url::parse(address).unwrap().with_params(&params).unwrap()
    };
    let url = with(
        "http://Api.Test:80/a/../b c?x=1",
        &[("q", "a b&c"), ("x", "2")],
    );
    assert_eq!(
        (url.netloc(), url.target()),
        ("api.test".into(), "/b%20c?x=2&q=a%20b%26c".into())
    );
    assert_eq!(url.reached_port(), 80);
    assert_eq!(
        Url::parse("http://api.test:99999/").unwrap_err().said(),
        "InvalidURL: Invalid port: '99999'"
    );
}

#[test]
fn a_wait_is_seconds_or_a_date() {
    let now = Utc.with_ymd_and_hms(2026, 1, 2, 3, 4, 5).unwrap();
    assert_eq!(asked("7", now), Some(7.0));
    assert_eq!(asked("Fri, 02 Jan 2026 03:04:35 GMT", now), Some(30.0));
    assert_eq!(asked("soon", now), None);
}

#[test]
fn bodies_are_encoded_and_decoded() {
    let fields = vec![
        ("a".to_owned(), "1 &".to_owned()),
        ("b".to_owned(), "é".to_owned()),
    ];
    assert_eq!(body::form(&fields), "a=1+%26&b=%C3%A9");
    assert_eq!(body::basic("ada", "pw"), "Basic YWRhOnB3");
    // gzip of "{}".
    let packed = {
        use std::io::Write;
        let mut to = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
        to.write_all(b"{}").unwrap();
        to.finish().unwrap()
    };
    assert_eq!(body::decoded(packed, Some("gzip")).unwrap(), b"{}");
    assert!(body::decoded(b"{}".to_vec(), Some("gzip")).is_err());
    assert_eq!(
        body::text(b"\xe9", Some("text/plain; charset=latin-1")),
        "é"
    );
}

#[test]
fn a_document_that_is_not_an_openapi_sources_is_refused() {
    let read = |text: &'static str| {
        crate::document::Document::read(&parse(text.as_bytes()).unwrap().owned()).err()
    };
    assert!(read("{}").is_some());
    assert_eq!(
        read(r#"{"type": "odata"}"#).unwrap(),
        "source type \"odata\" is not one served"
    );
}

#[test]
fn a_refused_address_is_taken_to_the_sources_own_server_without_its_login() {
    let own = Url::parse("https://api.test:8443").unwrap();
    let other = Url::parse("http://u:p@[::1]:9/v1/q/slug?x=1").unwrap();
    assert_eq!(other.server(), "http://[::1]:9");
    assert_eq!(own.server(), "https://api.test:8443");
    let taken = own.at_own_server(&other);
    assert_eq!(taken.to_string(), "https://api.test:8443/v1/q/slug?x=1");
    assert!(own.same_server(&taken) && taken.login().is_none());
}

#[test]
fn a_refusal_elsewhere_says_which_credential_was_withheld() {
    let own = Url::parse("https://api.test/v1").unwrap();
    let other = Url::parse("https://other.test/v1?token=t").unwrap();
    let mut headers = Headers::default();
    headers.set("Accept", "application/json");
    assert_eq!(crate::http::withheld(&own, &other, &headers, 401), None);
    headers.set("X-Api-Key", "value-1");
    assert_eq!(crate::http::withheld(&own, &other, &headers, 404), None);
    assert_eq!(crate::http::withheld(&own, &own, &headers, 401), None);
    for status in [401, 403] {
        let said = crate::http::withheld(&own, &other, &headers, status).unwrap();
        assert!(said.contains("X-Api-Key") && said.contains("https://other.test is not"));
        assert!(said.contains("https://api.test") && !said.contains("value-1"));
    }
}

#[test]
fn an_address_is_at_the_sources_own_server_by_its_scheme_host_and_port() {
    let source = Url::parse("https://api.test/v1").unwrap();
    let own = |address: &str| source.same_server(&Url::parse(address).unwrap());
    assert!(own("https://api.test/v2?p=2"));
    assert!(own("https://API.test:443/"));
    for elsewhere in [
        "https://other.test/v1",
        "https://api.test:8443/v1",
        "http://api.test/v1",
        "http://api.test:443/v1",
        "https://api.test@other.test/v1",
        "/v1",
    ] {
        assert!(!own(elsewhere), "{elsewhere}");
    }
}
