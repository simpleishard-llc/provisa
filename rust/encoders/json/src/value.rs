//! REQ-1867: any Python value written as a JSON response body, `json.ValueWriter`: what
//! `provisa.api.json_response.dumps` answers with. orjson's compact format, written straight from the
//! objects, with no value model between: an encoder of rows reads its cells as `pyval::P`, but a
//! body is any object a route returns, and `P` holds neither its duplicate keys (`1` and `"1"`)
//! nor a decimal's negative zero. A value written here by no rule is given to Python (`unknown`:
//! `jsonable_encoder`), and what that answers is written in its place.

use std::ffi::c_int;
use std::ptr;

use encoder_cells::pyval::{clock_us, days, Dt, Tz, DAY_US};
use encoder_cells::{fmt, pywrite, text};
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyUnicodeEncodeError};
use pyo3::prelude::*;
use pyo3::types::{
    PyBool, PyBytes, PyDate, PyDateAccess, PyDateTime, PyDelta, PyDeltaAccess, PyDict, PyFloat, PyInt, PyList, PyString,
    PyTime, PyTimeAccess, PyTuple, PyType, PyTzInfoAccess,
};
use pyo3::{ffi, intern};

use encoder_cells::python::py_err;

/// `ValueWriter(*, ...)`: the classes a body's values are told by, and what Python answers for one:
/// `unknown(value)`, the value written in place of one no rule here writes; `temporal_text(value)`,
/// a zoned time's JSON; `exact_decimals()`, the setting in force (REQ-2171).
#[pyclass(frozen, module = "provisa._encoders.json")]
pub struct ValueWriter {
    fragment: Py<PyType>,
    json_number: Py<PyType>,
    calendar_text: Py<PyType>,
    decimal_text: Py<PyType>,
    decimal: Py<PyType>,
    uuid: Py<PyType>,
    enumeration: Py<PyType>,
    unknown: Py<PyAny>,
    temporal_text: Py<PyAny>,
    exact_decimals: Py<PyAny>,
}

#[pymethods]
impl ValueWriter {
    #[new]
    #[pyo3(signature = (*, fragment, json_number, calendar_text, decimal_text, decimal, uuid, enumeration, unknown, temporal_text, exact_decimals))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        fragment: Py<PyType>,
        json_number: Py<PyType>,
        calendar_text: Py<PyType>,
        decimal_text: Py<PyType>,
        decimal: Py<PyType>,
        uuid: Py<PyType>,
        enumeration: Py<PyType>,
        unknown: Py<PyAny>,
        temporal_text: Py<PyAny>,
        exact_decimals: Py<PyAny>,
    ) -> Self {
        ValueWriter { fragment, json_number, calendar_text, decimal_text, decimal, uuid, enumeration, unknown, temporal_text, exact_decimals }
    }

    /// `write(content, exact_decimals) -> bytes`: the body. `exact_decimals`: whether a decimal is
    /// the string of its digits, not their number; None: the setting in force when the body's
    /// first decimal is met.
    fn write<'py>(&self, content: &Bound<'py, PyAny>, exact_decimals: Option<bool>) -> PyResult<Bound<'py, PyBytes>> {
        let py = content.py();
        let mut body = Body { by: self, py, out: Vec::with_capacity(256), exact: exact_decimals, lone: false };
        body.value(content, 0)?;
        body.flushed()?;
        Ok(PyBytes::new(py, &body.out))
    }
}

/// One level of Python's own recursion count: a value whose stand-in is a value like it fails with a
/// RecursionError, as Python's writer did, and never runs the stack out.
struct Level;

impl Level {
    fn enter(py: Python<'_>) -> PyResult<Self> {
        // SAFETY: the GIL is held; a level entered is left when the guard drops.
        let entered: c_int = unsafe { ffi::Py_EnterRecursiveCall(pyo3::ffi::c_str!(" while writing a JSON response").as_ptr()) };
        if entered == 0 {
            Ok(Level)
        } else {
            Err(PyErr::fetch(py))
        }
    }
}

impl Drop for Level {
    fn drop(&mut self) {
        // SAFETY: made only by `enter`, whose level it leaves.
        unsafe { ffi::Py_LeaveRecursiveCall() }
    }
}

struct Body<'a, 'py> {
    by: &'a ValueWriter,
    py: Python<'py>,
    out: Vec<u8>,
    exact: Option<bool>,
    /// Whether a string since the last fragment holds a lone surrogate: refused where the text is
    /// ended, so that a value with no JSON form after it is what the answer names.
    lone: bool,
}

/// A finite float in Python's layout, which is ryu's own but for the sign of a positive exponent:
/// a double fixed for a decimal exponent in [-5, 16), a real in [-6, 13).
fn number(out: &mut Vec<u8>, shortest: &str) {
    match shortest.split_once('e') {
        Some((digits, power)) if !power.starts_with('-') => {
            out.extend_from_slice(digits.as_bytes());
            out.extend_from_slice(b"e+");
            out.extend_from_slice(power.as_bytes());
        }
        _ => out.extend_from_slice(shortest.as_bytes()),
    }
}

/// A float; one that is no number is the string PostgreSQL writes of it (REQ-1908, REQ-2171).
fn float(out: &mut Vec<u8>, f: f64) {
    if f.is_finite() {
        number(out, ryu::Buffer::new().format_finite(f));
    } else {
        fmt::write_f64(out, f);
    }
}

/// [`float`] at a real's width.
fn float4(out: &mut Vec<u8>, f: f32) {
    if f.is_finite() {
        number(out, ryu::Buffer::new().format_finite(f));
    } else {
        fmt::write_f32(out, f);
    }
}

/// A date, a timestamp or a time of day with no zone, as PostgreSQL's JSON writes it, a timestamptz
/// in UTC (REQ-1908); false for any other value, a subclass of one of them included.
fn temporal(out: &mut Vec<u8>, v: &Bound<'_, PyAny>) -> PyResult<bool> {
    if let Ok(d) = v.downcast_exact::<PyDateTime>() {
        let mut local_us = (days(d.get_year() as i64, d.get_month(), d.get_day()) * DAY_US
            + clock_us(d.get_hour(), d.get_minute(), d.get_second(), d.get_microsecond())) as i128;
        let mut offset = None;
        if d.get_tzinfo().is_some() {
            let east = v.call_method0(intern!(v.py(), "utcoffset"))?;
            if !east.is_none() {
                // The offset may hold microseconds, which `Dt` has no place for: the instant in UTC.
                let east = east.downcast::<PyDelta>()?;
                local_us -= (east.get_days() as i128 * 86_400 + east.get_seconds() as i128) * 1_000_000 + east.get_microseconds() as i128;
                offset = Some(0);
            }
        }
        text::dt_json(out, &Dt { local_us, offset, tz: Tz::Naive });
        return Ok(true);
    }
    if let Ok(d) = v.downcast_exact::<PyDate>() {
        text::date_json(out, days(d.get_year() as i64, d.get_month(), d.get_day()));
        return Ok(true);
    }
    if let Ok(t) = v.downcast_exact::<PyTime>() {
        if t.get_tzinfo().is_none() {
            text::time_iso(out, clock_us(t.get_hour(), t.get_minute(), t.get_second(), t.get_microsecond()), true);
            return Ok(true);
        }
    }
    Ok(false)
}

fn integer(out: &mut Vec<u8>, v: &Bound<'_, PyInt>) -> PyResult<()> {
    if let Ok(i) = v.extract::<i64>() {
        out.extend_from_slice(itoa::Buffer::new().format(i).as_bytes());
        return Ok(());
    }
    // Past 64 bits: Python's own digits, with its own limit on how many.
    let digits = v.py().get_type::<PyInt>().call_method1(intern!(v.py(), "__repr__"), (v,))?;
    out.extend_from_slice(digits.downcast::<PyString>()?.to_str()?.as_bytes());
    Ok(())
}

impl<'py> Body<'_, 'py> {
    /// The text so far is ended: refused when a string of it is none UTF-8 can carry.
    fn flushed(&self) -> PyResult<()> {
        if self.lone {
            return Err(py_err(pywrite::surrogate()));
        }
        Ok(())
    }

    fn string(&mut self, s: &Bound<'py, PyString>) -> PyResult<()> {
        match s.to_str() {
            Ok(t) => fmt::write_str(&mut self.out, t.as_bytes()),
            Err(e) if e.is_instance_of::<PyUnicodeEncodeError>(self.py) => self.lone = true,
            Err(e) => return Err(e),
        }
        Ok(())
    }

    /// `text` between quotes, as it is: digits, a date, a UUID.
    fn quoted(&mut self, text: &Bound<'py, PyAny>) -> PyResult<()> {
        self.out.push(b'"');
        self.out.extend_from_slice(text.downcast::<PyString>()?.to_str()?.as_bytes());
        self.out.push(b'"');
        Ok(())
    }

    fn fragment(&mut self, text: &Bound<'py, PyAny>) -> PyResult<()> {
        self.flushed()?;
        match text.downcast::<PyBytes>() {
            Ok(bytes) => self.out.extend_from_slice(bytes.as_bytes()),
            Err(_) => self.out.extend_from_slice(text.downcast::<PyString>()?.to_str()?.as_bytes()),
        }
        Ok(())
    }

    /// `v` when it is of a type whose text takes nothing but the value.
    fn scalar(&mut self, v: &Bound<'py, PyAny>) -> PyResult<bool> {
        if let Ok(s) = v.downcast_exact::<PyString>() {
            self.string(s)?;
        } else if let Ok(i) = v.downcast_exact::<PyInt>() {
            integer(&mut self.out, i)?;
        } else if let Ok(f) = v.downcast_exact::<PyFloat>() {
            float(&mut self.out, f.value());
        } else if v.is_none() {
            self.out.extend_from_slice(b"null");
        } else if let Ok(b) = v.downcast_exact::<PyBool>() {
            self.out.extend_from_slice(if b.is_true() { b"true" } else { b"false" });
        } else {
            return Ok(false);
        }
        Ok(true)
    }

    fn value(&mut self, v: &Bound<'py, PyAny>, depth: usize) -> PyResult<()> {
        if self.scalar(v)? {
            Ok(())
        } else if let Ok(d) = v.downcast_exact::<PyDict>() {
            self.dict(d, depth)
        } else if let Ok(items) = v.downcast_exact::<PyList>() {
            self.array(!items.is_empty(), items.iter().map(Ok), depth)
        } else if let Ok(items) = v.downcast_exact::<PyTuple>() {
            self.array(!items.is_empty(), items.iter().map(Ok), depth)
        } else {
            let _level = Level::enter(self.py)?;
            self.other(v, depth)
        }
    }

    /// orjson's nesting limit, for what is written inside the container at `depth`.
    fn deeper(depth: usize) -> PyResult<usize> {
        if depth + 1 > pywrite::MAX_DEPTH {
            return Err(py_err(pywrite::recursion()));
        }
        Ok(depth + 1)
    }

    /// A list, whose nesting is not asked of when it is empty.
    fn array(&mut self, any: bool, items: impl Iterator<Item = PyResult<Bound<'py, PyAny>>>, depth: usize) -> PyResult<()> {
        if !any {
            self.out.extend_from_slice(b"[]");
            return Ok(());
        }
        let inner = Self::deeper(depth)?;
        self.out.push(b'[');
        for (i, item) in items.enumerate() {
            if i > 0 {
                self.out.push(b',');
            }
            self.value(&item?, inner)?;
        }
        self.out.push(b']');
        Ok(())
    }

    /// An object of a dict itself: read in place, no pair made for an entry.
    fn dict(&mut self, d: &Bound<'py, PyDict>, depth: usize) -> PyResult<()> {
        let inner = Self::deeper(depth)?;
        let size = d.len();
        self.out.push(b'{');
        let mut at: ffi::Py_ssize_t = 0;
        let mut first = true;
        loop {
            let (mut key, mut item) = (ptr::null_mut(), ptr::null_mut());
            // SAFETY: `d` is a dict, held; the pair is borrowed from it, and owned below before
            // anything else runs. `at` is this walk's own, over a dict found unchanged each time.
            if unsafe { ffi::PyDict_Next(d.as_ptr(), &mut at, &mut key, &mut item) } == 0 {
                break;
            }
            let (key, item) = unsafe { (Bound::from_borrowed_ptr(self.py, key), Bound::from_borrowed_ptr(self.py, item)) };
            self.entry(&key, &item, first, inner)?;
            first = false;
            if d.len() != size {
                return Err(PyRuntimeError::new_err("dictionary changed size during iteration"));
            }
        }
        self.out.push(b'}');
        Ok(())
    }

    fn entry(&mut self, key: &Bound<'py, PyAny>, item: &Bound<'py, PyAny>, first: bool, inner: usize) -> PyResult<()> {
        if !first {
            self.out.push(b',');
        }
        match key.downcast_exact::<PyString>() {
            Ok(name) => self.string(name)?,
            Err(_) => self.key(key)?,
        }
        self.out.push(b':');
        self.value(item, inner)
    }

    /// A key that is no plain string, as orjson's OPT_NON_STR_KEYS writes it.
    fn key(&mut self, key: &Bound<'py, PyAny>) -> PyResult<()> {
        let py = self.py;
        if let Ok(name) = key.downcast::<PyString>() {
            if key.is_instance(self.by.calendar_text.bind(py))? {
                return self.string(key.getattr(intern!(py, "iso_text"))?.downcast::<PyString>()?);
            }
            return self.string(name);
        }
        if let Ok(f) = key.downcast_exact::<PyFloat>() {
            let quote: &[u8] = if f.value().is_finite() { b"\"" } else { b"" }; // no number: a string already
            self.out.extend_from_slice(quote);
            float(&mut self.out, f.value());
            self.out.extend_from_slice(quote);
            return Ok(());
        }
        if key.is_instance_of::<PyInt>() || key.is_none() {
            self.out.push(b'"');
            if !key.is_instance_of::<PyBool>() && !key.is_none() {
                integer(&mut self.out, key.downcast::<PyInt>()?)?;
            } else {
                self.scalar(key)?;
            }
            self.out.push(b'"');
            return Ok(());
        }
        if self.dated(key)? || self.uuid(key)? {
            return Ok(());
        }
        if key.is_instance(self.by.enumeration.bind(py))? {
            let _level = Level::enter(py)?;
            return self.key(&key.getattr(intern!(py, "value"))?);
        }
        Err(PyTypeError::new_err("Dict key must a type serializable with OPT_NON_STR_KEYS"))
    }

    /// A date, a time or a timestamp, quoted; false, and nothing written, for any other value.
    fn dated(&mut self, v: &Bound<'py, PyAny>) -> PyResult<bool> {
        let start = self.out.len();
        self.out.push(b'"');
        if temporal(&mut self.out, v)? {
            self.out.push(b'"');
            return Ok(true);
        }
        self.out.truncate(start);
        if v.is_exact_instance_of::<PyTime>() {
            // a time with a zone is written with its offset
            self.quoted(&self.by.temporal_text.bind(self.py).call1((v,))?)?;
            return Ok(true);
        }
        Ok(false)
    }

    fn uuid(&mut self, v: &Bound<'py, PyAny>) -> PyResult<bool> {
        if !v.is_exact_instance(self.by.uuid.bind(self.py)) {
            return Ok(false);
        }
        let int: u128 = v.getattr(intern!(self.py, "int"))?.extract()?;
        self.out.push(b'"');
        text::uuid_text(&mut self.out, &int.to_be_bytes());
        self.out.push(b'"');
        Ok(true)
    }

    /// A value of none of the exact types [`Body::value`] writes.
    fn other(&mut self, v: &Bound<'py, PyAny>, depth: usize) -> PyResult<()> {
        let py = self.py;
        let by = self.by;
        if v.is_exact_instance(by.fragment.bind(py)) {
            return self.fragment(&v.getattr(intern!(py, "text"))?);
        }
        if self.dated(v)? {
            return Ok(());
        }
        if v.is_exact_instance(by.calendar_text.bind(py)) {
            // A BC date or one past year 9999, which is text to every writer but JSON (REQ-1908).
            return self.quoted(&v.getattr(intern!(py, "iso_text"))?);
        }
        if self.uuid(v)? {
            return Ok(());
        }
        if v.is_exact_instance(by.decimal_text.bind(py)) {
            return self.digits(v);
        }
        if v.is_instance(by.decimal.bind(py))? {
            return self.digits(&v.call_method1(intern!(py, "__format__"), (intern!(py, "f"),))?);
        }
        if let Ok(s) = v.downcast::<PyString>() {
            return self.string(s);
        }
        let enumerated = v.is_instance(by.enumeration.bind(py))?;
        if let (Ok(i), false) = (v.downcast::<PyInt>(), enumerated) {
            return integer(&mut self.out, i);
        }
        if v.is_instance_of::<PyDict>() {
            return self.mapping(v, depth);
        }
        if v.is_instance_of::<PyList>() {
            return self.array(v.len()? > 0, v.try_iter()?, depth);
        }
        if enumerated {
            return self.value(&v.getattr(intern!(py, "value"))?, depth);
        }
        let kind = v.get_type();
        if kind.hasattr(intern!(py, "__dataclass_fields__"))? {
            return self.dataclass(v, depth);
        }
        if kind.getattr(intern!(py, "__module__"))?.eq(intern!(py, "numpy"))? && self.numpy(v, depth)? {
            return Ok(());
        }
        if v.is_instance(by.json_number.bind(py))? {
            // A number inside JSON text, written as the text it was: every digit, past a float's 17.
            return self.fragment(&v.getattr(intern!(py, "text"))?);
        }
        self.value(&by.unknown.bind(py).call1((v,))?, depth)
    }

    /// A decimal of these digits, as the encoders write one (REQ-2171): their number, or the string
    /// of them where exact decimals are on; its NaN and infinities are strings.
    fn digits(&mut self, digits: &Bound<'py, PyAny>) -> PyResult<()> {
        let exact = match self.exact {
            Some(exact) => exact,
            None => {
                let exact = self.by.exact_decimals.bind(self.py).call0()?.extract()?;
                self.exact = Some(exact);
                exact
            }
        };
        let text = digits.downcast::<PyString>()?.to_str()?;
        let finite = text.trim_start_matches('-').starts_with(|c: char| c.is_ascii_digit());
        if exact || !finite {
            return self.quoted(digits);
        }
        self.out.extend_from_slice(text.as_bytes());
        Ok(())
    }

    /// An object of a dict's subclass, by the entries it says it has.
    fn mapping(&mut self, v: &Bound<'py, PyAny>, depth: usize) -> PyResult<()> {
        let inner = Self::deeper(depth)?;
        self.out.push(b'{');
        if v.is_truthy()? {
            for (i, entry) in v.call_method0(intern!(self.py, "items"))?.try_iter()?.enumerate() {
                let (key, item): (Bound<'py, PyAny>, Bound<'py, PyAny>) = entry?.extract()?;
                self.entry(&key, &item, i == 0, inner)?;
            }
        }
        self.out.push(b'}');
        Ok(())
    }

    /// A dataclass's fields as an object, as orjson writes one: a field named with `_` is left out.
    fn dataclass(&mut self, v: &Bound<'py, PyAny>, depth: usize) -> PyResult<()> {
        let py = self.py;
        let shown = PyDict::new(py);
        let public = |name: &Bound<'py, PyAny>| Ok::<_, PyErr>(!name.downcast::<PyString>()?.to_str()?.starts_with('_'));
        if v.hasattr(intern!(py, "__dict__"))? {
            for (name, item) in v.getattr(intern!(py, "__dict__"))?.downcast::<PyDict>()?.copy()?.iter() {
                if public(&name)? {
                    shown.set_item(name, item)?;
                }
            }
        } else {
            for field in py.import("dataclasses")?.call_method1("fields", (v,))?.try_iter()? {
                let name = field?.getattr("name")?;
                if public(&name)? {
                    shown.set_item(&name, v.getattr(name.downcast::<PyString>()?)?)?;
                }
            }
        }
        self.dict(&shown, depth)
    }

    /// A numpy value as orjson's OPT_SERIALIZE_NUMPY writes it; false, and nothing written, for one
    /// it does not (a 0-d or non-contiguous array, a complex, string or object dtype).
    fn numpy(&mut self, v: &Bound<'py, PyAny>, depth: usize) -> PyResult<bool> {
        let np = self.py.import("numpy")?;
        let float64 = np.getattr("float64")?;
        let is = |name: &str| v.is_instance(&np.getattr(name)?);
        if is("ndarray")? {
            let dtype = v.getattr("dtype")?;
            let kind: String = dtype.getattr("kind")?.extract()?;
            let contiguous: bool = v.getattr("flags")?.getattr("c_contiguous")?.extract()?;
            if v.getattr("ndim")?.extract::<usize>()? == 0 || !contiguous || !"biufM".contains(&kind) {
                return Ok(false);
            }
            // Whole numbers, booleans and float64 are Python's own as a list; a float32 or float16
            // and a datetime64 are written element by element, in their own forms.
            let items = if "biu".contains(&kind) || dtype.eq(&float64)? { v.call_method0("tolist")? } else { v.clone() };
            self.array(items.len()? > 0, items.try_iter()?, depth)?;
        } else if is("bool_")? {
            self.out.extend_from_slice(if v.is_truthy()? { b"true" } else { b"false" });
        } else if is("integer")? {
            integer(&mut self.out, v.call_method0("__int__")?.downcast::<PyInt>()?)?;
        } else if is("floating")? {
            if v.getattr("dtype")?.eq(&float64)? {
                float(&mut self.out, v.call_method0("__float__")?.extract()?);
            } else {
                let single = np.call_method1("float32", (v,))?;
                float4(&mut self.out, single.call_method0("__float__")?.extract::<f64>()? as f32);
            }
        } else if is("datetime64")? {
            if np.call_method1("isnat", (v,))?.is_truthy()? {
                return Err(PyTypeError::new_err("unsupported numpy.datetime64 unit: NaT"));
            }
            let at = v.call_method1("astype", ("datetime64[us]",))?.call_method0("item")?;
            if !self.dated(at.downcast_exact::<PyDateTime>()?)? {
                unreachable!("a datetime is written");
            }
        } else {
            return Ok(false);
        }
        Ok(true)
    }
}

#[cfg(test)]
mod tests {
    use super::{float, float4};

    fn said(write: impl FnOnce(&mut Vec<u8>)) -> String {
        let mut out = Vec::new();
        write(&mut out);
        String::from_utf8(out).unwrap()
    }

    #[test]
    fn a_double_is_laid_out_as_python_lays_it_out() {
        for (f, text) in [
            (0.0, "0.0"),
            (-0.0, "-0.0"),
            (100.0, "100.0"),
            (1e-5, "0.00001"),
            (-1.5e-5, "-0.000015"),
            (1e-6, "1e-6"),
            (1e15, "1000000000000000.0"),
            (1e16, "1e+16"),
            (f64::MAX, "1.7976931348623157e+308"),
            (5e-324, "5e-324"),
            (f64::NAN, "\"NaN\""),
            (f64::NEG_INFINITY, "\"-Infinity\""),
        ] {
            assert_eq!(said(|out| float(out, f)), text);
        }
    }

    #[test]
    fn a_real_is_laid_out_at_its_own_width() {
        for (f, text) in [(0.1, "0.1"), (1e-6, "0.000001"), (1e-7, "1e-7"), (1e12, "1000000000000.0"), (1e13, "1e+13"), (f32::INFINITY, "\"Infinity\"")] {
            assert_eq!(said(|out| float4(out, f)), text);
        }
    }
}
