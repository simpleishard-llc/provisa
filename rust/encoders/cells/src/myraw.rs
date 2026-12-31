//! REQ-2415: a MySQL result read where the Rust driver holds it (provisa._encoders.mysqlexec).
//! The driver hands the encoder its `RawResult`s, never Python rows: each cell is read from the
//! driver's buffer by its column's rule (`ops_mysqlexec::value`, PyMySQL's converters) into the
//! `P` the surfaces write, the same `P` the row reader (`pyrows`) gives of the Python value
//! PyMySQL would have made of that cell. An integer is its value, a decimal its digits, a date its
//! day number; no int, Decimal or datetime object is made for a cell.

use std::borrow::Cow;
use std::sync::Arc;

#[cfg(feature = "python")]
use ops_mysqlexec::python::PyRawResult;
use ops_mysqlexec::value::{decimal_parts, read, Value};
use ops_mysqlexec::{RawResult, Rule};
#[cfg(feature = "python")]
use pyo3::prelude::*;

use crate::pyval::{clock_us, days, err, Dec, Dt, Res, Tz, DAY_US, P};

/// A MySQL read's results, handed to an encoder as the driver holds them: `MyBatches(results)`,
/// each a `mysqlexec.RawResult` of the one statement's rows.
///
/// The results are held here, so while this object is alive, as it is for the whole encoder call
/// it is passed to, their buffers stay put: the cells are read with the GIL released, and text and
/// bytes are borrowed, not copied.
#[cfg(feature = "python")]
#[pyclass(frozen, module = "provisa._encoders.json")]
pub struct MyBatches {
    results: Vec<Arc<RawResult>>,
}

#[cfg(feature = "python")]
#[pymethods]
impl MyBatches {
    #[new]
    fn new(results: Vec<Bound<'_, PyRawResult>>) -> Self {
        MyBatches { results: results.iter().map(|r| r.get().0.clone()).collect() }
    }

    /// The rows the results hold.
    fn __len__(&self) -> usize {
        self.results.iter().map(|r| r.rows()).sum()
    }
}

/// What a call reads of a `MyBatches`: its results, shared with it.
pub struct MyRead {
    results: Vec<Arc<RawResult>>,
}

impl MyRead {
    /// The results the Rust driver made, for a caller with no Python.
    pub fn of(results: Vec<Arc<RawResult>>) -> Self {
        MyRead { results }
    }
}

#[cfg(feature = "python")]
impl MyBatches {
    pub fn read(&self) -> MyRead {
        MyRead::of(self.results.clone())
    }
}

impl MyRead {
    /// Each result's columns' cells. Text and bytes borrow the results' buffers, which the
    /// `MyBatches` the call holds keeps alive for as long as the cells are used.
    pub fn columns(&self) -> Res<Vec<Vec<Vec<P<'static>>>>> {
        let mut out = Vec::with_capacity(self.results.len());
        for res in &self.results {
            if res.rows() == 0 {
                continue;
            }
            let mut columns: Vec<Vec<P<'static>>> = (0..res.width()).map(|_| Vec::with_capacity(res.rows())).collect();
            for r in 0..res.rows() {
                for (c, (column, out)) in res.columns().iter().zip(columns.iter_mut()).enumerate() {
                    // SAFETY: the bytes live in `res`'s buffer, which the caller's MyBatches holds
                    // (an Arc of the same result) for the whole call the cells are used in.
                    let raw: Option<&'static [u8]> = res.cell(r, c).map(|b| unsafe { &*(b as *const [u8]) });
                    out.push(cell(column.rule, raw)?);
                }
            }
            out.push(columns);
        }
        Ok(out)
    }
}

/// A cell by its column's rule, as the row reader reads the value PyMySQL makes of it.
pub fn cell(rule: Rule, raw: Option<&[u8]>) -> Res<P<'_>> {
    let value = match read(rule, raw) {
        Ok(v) => v,
        Err(why) => return err(why),
    };
    Ok(match value {
        Value::Null => P::None,
        Value::Int(v) => P::Int(v),
        Value::Float(v) => P::Float(v),
        Value::Decimal(text) => {
            let Some((neg, coef, exp)) = decimal_parts(text) else {
                return err("not a decimal");
            };
            // as the row reader reads a Decimal: no negative zero
            P::Dec(Dec { neg: neg && coef != "0", coef: Cow::Owned(coef), exp })
        }
        Value::DateTime(c, utc) => {
            let local_us = days(c.year as i64, c.month, c.day) * DAY_US + clock_us(c.hour, c.minute, c.second, c.micro);
            let (offset, tz) = if utc { (Some(0), Tz::Py(0)) } else { (None, Tz::Naive) };
            P::Dt(Dt { local_us: local_us as i128, offset, tz })
        }
        Value::Date(y, m, d) => P::Date(days(y as i64, m, d)),
        Value::Duration(us) => P::Td(us),
        Value::Text(t) => P::Str(Cow::Borrowed(t.as_bytes())),
        Value::Bytes(b) => P::Bytes(Cow::Borrowed(b)),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn shown(rule: Rule, raw: Option<&[u8]>) -> String {
        format!("{:?}", cell(rule, raw).unwrap())
    }

    #[test]
    fn each_rule_gives_the_value_the_row_reader_gives_of_pymysqls() {
        assert_eq!(shown(Rule::Int, Some(b"-7")), "Int(-7)");
        assert_eq!(shown(Rule::Float, Some(b"2.5")), "Float(2.5)");
        // Decimal('-0.00') has no sign for the row reader
        assert_eq!(shown(Rule::Decimal, Some(b"-0.00")), r#"Dec(Dec { neg: false, coef: "0", exp: -2 })"#);
        assert_eq!(shown(Rule::Decimal, Some(b"-12.50")), r#"Dec(Dec { neg: true, coef: "1250", exp: -2 })"#);
        assert_eq!(shown(Rule::Date, Some(b"1970-01-02")), "Date(1)");
        assert_eq!(shown(Rule::Time, Some(b"-00:00:01")), "Td(-1000000)");
        assert_eq!(
            shown(Rule::Timestamp, Some(b"1970-01-01 00:00:01.5")),
            "Dt(Dt { local_us: 1500000, offset: Some(0), tz: Py(0) })"
        );
        assert_eq!(shown(Rule::DateTime, Some(b"1970-01-01 00:00:01")), "Dt(Dt { local_us: 1000000, offset: None, tz: Naive })");
        assert_eq!(shown(Rule::DateTime, Some(b"0000-00-00 00:00:00")), format!("{:?}", P::str("0000-00-00 00:00:00")));
        assert_eq!(shown(Rule::Bytes, Some(&[1, 2])), format!("{:?}", P::Bytes(Cow::Borrowed(&[1, 2]))));
        assert_eq!(shown(Rule::Text, None), "None");
        assert!(cell(Rule::Text, Some(&[0xFF])).is_err());
    }
}
