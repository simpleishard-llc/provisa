// REQ-2491: a Prometheus server, read live. Provisa compiles each read's query_range call (its
// PromQL with the read's label matchers, and its start, end and step) in
// provisa/prometheus/code_source.py and gives it in the read's context; this makes the call, as
// the Python client does (provisa/prometheus/fetch.py), and answers each sample of each series as
// a row: its timestamp (UTC, to the microsecond as Python rounds it), its value as a float, and
// each other column the series' label of its name.

use std::sync::Arc;
use std::time::Duration;

use arrow::array::{
    ArrayRef, Float64Builder, RecordBatch, RecordBatchOptions, StringBuilder,
    TimestampMicrosecondBuilder,
};
use arrow::datatypes::{DataType, Schema, TimeUnit};

use crate::http::{Client, Headers, Wording};
use crate::openapi::Read;
use crate::python::{self, Raised};
use crate::rows::BATCH;
use crate::secret::{self, Asked};
use crate::url::Url;
use crate::value::{self, Value};

/// How long the call may take: the Python client's timeout.
const LIMIT: Duration = Duration::from_secs(60);
/// Every table's column of a sample's time.
const TIMESTAMP: &str = "timestamp";
/// The call's parameters, in the order the Python client sends them.
const PARAMS: [&str; 4] = ["query", "start", "end", "step"];

struct Table {
    name: String,
    value_column: String,
}

pub struct Source {
    server: String,
    /// The declared secret the bearer token is read from; None: the server asks for none.
    token: Option<String>,
    user_agent: String,
    tables: Vec<Table>,
}

fn text(value: &Value<'static>, name: &str) -> Result<String, String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or_else(|| format!("a Prometheus source's operations give its {name}"))
}

impl Source {
    /// The source the operations `value` give (code_source.operations).
    pub fn read(value: &Value<'static>) -> Result<Self, String> {
        let token = match value.get("token") {
            Some(Value::Null) => None,
            Some(held) => Some(text(held, "$secret")?),
            None => return Err("a Prometheus source's operations give its token".into()),
        };
        let Some(Value::Map(tables)) = value.get("tables") else {
            return Err("a Prometheus source's operations give its tables".into());
        };
        let mut read = Vec::with_capacity(tables.len());
        for (name, table) in tables {
            read.push(Table {
                name: String::from_utf8_lossy(name).into_owned(),
                value_column: text(table, "value_column")?,
            });
        }
        Ok(Self {
            server: text(value, "server")?,
            token,
            user_agent: text(value, "user_agent")?,
            tables: read,
        })
    }

    pub fn is_table(&self, name: &str) -> bool {
        self.tables.iter().any(|t| t.name == name)
    }

    /// The table `name`'s rows: the samples the call `context` gives answers, as batches of
    /// `schema`. A call of no query (a range no point of which the read keeps) is not made.
    pub async fn table(
        &self,
        name: &str,
        context: &Value<'static>,
        schema: Arc<Schema>,
        asked: &Asked,
    ) -> Result<Read, Raised> {
        let table = self.tables.iter().find(|t| t.name == name).ok_or_else(|| {
            Raised::new("LookupError", format!("the code has no function {name}"))
        })?;
        let Some(call) = context.get("range_read") else {
            return Err(Raised::value(format!(
                "{name}: a Prometheus read is given its compiled call in its context"
            )));
        };
        if matches!(call.get("query"), Some(Value::Null)) {
            return Ok(Read {
                batches: Vec::new(),
                warning: None,
            });
        }
        let mut params = Vec::with_capacity(PARAMS.len());
        for param in PARAMS {
            let given = call.get(param).and_then(Value::as_str).ok_or_else(|| {
                Raised::value(format!(
                    "{name}: a Prometheus read's call gives its {param}"
                ))
            })?;
            params.push((param.to_owned(), vec![given.to_owned()]));
        }
        let url = Url::parse(&format!(
            "{}/api/v1/query_range",
            self.server.trim_end_matches('/')
        ))?
        .with_params(&params)?;
        let mut headers = Headers::default();
        if let Some(held) = &self.token {
            let token = secret::get(held, asked).await?;
            headers.set("Authorization", format!("Bearer {token}"));
        }
        let mut client = Client::new(LIMIT, Wording::Async, &self.user_agent);
        let answer = client.request("GET", url, &headers, None).await?;
        answer.succeeded()?;
        let body = value::parse(&answer.body)?;
        if body.get("status").and_then(Value::as_str) != Some("success") {
            return Err(Raised::value(format!(
                "Prometheus API error: {}: {}",
                said(body.get("errorType")),
                said(body.get("error"))
            )));
        }
        let samples = samples(&body)?;
        let batches = samples
            .chunks(BATCH)
            .map(|chunk| batch(&schema, &table.value_column, chunk))
            .collect();
        Ok(Read {
            batches,
            warning: None,
        })
    }
}

/// A value of the answer as an f-string writes it: `None` for one that is not there.
fn said(value: Option<&Value>) -> String {
    match value {
        None | Some(Value::Null) => "None".into(),
        Some(given) => python::string(given),
    }
}

/// One sample: its series' labels, its time and its value as the answer gives them.
struct Sample<'a> {
    labels: Option<&'a Value<'a>>,
    at: &'a Value<'a>,
    value: &'a Value<'a>,
}

/// Every sample of every series of the answer, in order: a series of no values gives none.
fn samples<'a>(body: &'a Value<'a>) -> Result<Vec<Sample<'a>>, Raised> {
    let mut found = Vec::new();
    let series = match body.get("data").and_then(|d| d.get("result")) {
        Some(Value::List(series)) => series.as_slice(),
        _ => &[],
    };
    for one in series {
        let labels = one.get("metric");
        let Some(Value::List(values)) = one.get("values") else {
            continue;
        };
        for pair in values {
            match pair {
                Value::List(pair) if pair.len() == 2 => found.push(Sample {
                    labels,
                    at: &pair[0],
                    value: &pair[1],
                }),
                _ => {
                    return Err(Raised::value(
                        "a Prometheus sample is its time and its value",
                    ))
                }
            }
        }
    }
    Ok(found)
}

/// Micros since the epoch of `datetime.fromtimestamp(seconds, tz=UTC)`: the whole seconds and
/// the fraction's microseconds, rounded half to even.
fn micros(seconds: f64) -> Result<i64, Raised> {
    if seconds.is_nan() {
        return Err(Raised::value("cannot convert float NaN to integer"));
    }
    if seconds.is_infinite() {
        return Err(Raised::new(
            "OverflowError",
            "cannot convert float infinity to integer",
        ));
    }
    let mut whole = seconds.trunc();
    let mut part = ((seconds - whole) * 1e6).round_ties_even();
    if part >= 1e6 {
        part -= 1e6;
        whole += 1.0;
    } else if part < 0.0 {
        part += 1e6;
        whole -= 1.0;
    }
    (whole as i64)
        .checked_mul(1_000_000)
        .and_then(|at| at.checked_add(part as i64))
        .ok_or_else(|| {
            Raised::new(
                "OverflowError",
                "timestamp out of range for platform time_t",
            )
        })
}

fn refused(value: &Value, to: &str) -> Raised {
    Raised::new(
        "ArrowInvalid",
        format!("a Prometheus value {} is not a {to}", python::repr(value)),
    )
}

enum Builder {
    Text(StringBuilder),
    Double(Float64Builder),
    Timestamp(TimestampMicrosecondBuilder),
}

impl Builder {
    fn of(data_type: &DataType) -> Result<Self, Raised> {
        Ok(match data_type {
            DataType::Utf8 => Self::Text(StringBuilder::new()),
            DataType::Float64 => Self::Double(Float64Builder::new()),
            DataType::Timestamp(TimeUnit::Microsecond, zone) => {
                Self::Timestamp(TimestampMicrosecondBuilder::new().with_timezone_opt(zone.clone()))
            }
            other => {
                return Err(Raised::new(
                    "TypeError",
                    format!("a Prometheus value is made for no {other} field"),
                ))
            }
        })
    }

    fn finish(&mut self) -> ArrayRef {
        match self {
            Self::Text(b) => Arc::new(b.finish()),
            Self::Double(b) => Arc::new(b.finish()),
            Self::Timestamp(b) => Arc::new(b.finish()),
        }
    }
}

/// A batch of `schema` from `samples`: the timestamp column each sample's time, the value column
/// its value, and every other column its series' label of that name (null where it has none).
fn batch(
    schema: &Arc<Schema>,
    value_column: &str,
    samples: &[Sample],
) -> Result<RecordBatch, Raised> {
    let mut builders = schema
        .fields()
        .iter()
        .map(|f| Builder::of(f.data_type()))
        .collect::<Result<Vec<_>, _>>()?;
    for sample in samples {
        for (field, builder) in schema.fields().iter().zip(builders.iter_mut()) {
            let name = field.name().as_str();
            match builder {
                Builder::Timestamp(b) if name == TIMESTAMP => {
                    b.append_value(micros(python::float_of(sample.at)?)?);
                }
                Builder::Double(b) if name == value_column => {
                    b.append_value(python::float_of(sample.value)?);
                }
                Builder::Text(b) if name != TIMESTAMP && name != value_column => {
                    match sample.labels.and_then(|labels| labels.get(name)) {
                        None => b.append_null(),
                        Some(Value::Str(label)) => b.append_value(python::utf8(label)?),
                        Some(other) => return Err(refused(other, "text")),
                    }
                }
                _ => {
                    return Err(Raised::new(
                        "TypeError",
                        format!("a Prometheus row has no {name} of the type its field declares"),
                    ))
                }
            }
        }
    }
    let arrays: Vec<ArrayRef> = builders.iter_mut().map(Builder::finish).collect();
    let options = RecordBatchOptions::new().with_row_count(Some(samples.len()));
    RecordBatch::try_new_with_options(schema.clone(), arrays, &options)
        .map_err(|e| Raised::new("ArrowInvalid", e.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_time_is_read_to_the_microsecond_rounded_half_to_even() {
        assert_eq!(micros(1.5).unwrap(), 1_500_000);
        assert_eq!(micros(1_700_000_000.123).unwrap(), 1_700_000_000_123_000);
        assert_eq!(micros(0.000_000_5).unwrap(), 0);
        assert_eq!(micros(0.000_001_5).unwrap(), 2);
        assert_eq!(micros(-1.25).unwrap(), -1_250_000);
        assert!(micros(f64::NAN).is_err());
    }
}
