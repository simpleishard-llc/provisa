// provisa._encoders.bind: what Python hands the binder, and what it is told.

use std::sync::Arc;

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::GILOnceCell;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple, PyType};

use crate::{
    literal, postgres, Bind, Binder, Coerce, Inputs, Quoting, Refusal, Sent, Slot, Style, Template, Value, Written,
};

/// A bind style by the name bind_style.py gives it.
#[pyclass(name = "Style", module = "provisa._encoders.bind", frozen, eq, hash)]
#[derive(PartialEq, Eq, Hash)]
pub struct PyStyle(pub Style);

#[pymethods]
impl PyStyle {
    #[new]
    fn new(name: &str) -> PyResult<Self> {
        style(name).map(Self)
    }

    /// The name of every style the binder has.
    #[staticmethod]
    fn names() -> Vec<&'static str> {
        Style::ALL.iter().map(|(_, n)| *n).collect()
    }

    #[getter]
    fn name(&self) -> &'static str {
        Style::ALL
            .iter()
            .find(|(s, _)| *s == self.0)
            .map(|(_, n)| *n)
            .expect("ALL lists every style")
    }

    #[getter]
    fn positional(&self) -> bool {
        self.0.positional()
    }

    #[getter]
    fn writes_values(&self) -> bool {
        self.0.writes_values()
    }

    fn __repr__(&self) -> String {
        format!("Style({:?})", self.name())
    }
}

fn style(name: &str) -> PyResult<Style> {
    Style::named(name).ok_or_else(|| PyValueError::new_err(format!("{name:?} is not a bind style")))
}

/// `decimal.Decimal`.
fn decimal(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> {
    static DECIMAL: GILOnceCell<Py<PyType>> = GILOnceCell::new();
    DECIMAL.import(py, "decimal", "Decimal")
}

/// `value` where it is exactly one the binder holds: a plain Python value, a finite decimal, or a
/// list of them. A subclass of one, a string that is not UTF-8, and any other type are not.
fn held(value: &Bound<'_, PyAny>) -> Option<Value> {
    if value.is_none() {
        return Some(Value::Null);
    }
    if let Ok(text) = value.downcast_exact::<PyString>() {
        return text.to_str().ok().map(|t| Value::Text(t.into()));
    }
    if let Ok(flag) = value.downcast_exact::<PyBool>() {
        return Some(Value::Bool(flag.is_true()));
    }
    if value.is_exact_instance_of::<PyInt>() {
        return match value.extract() {
            Ok(n) => Some(Value::Int(n)),
            // Past 64 bits: its digits, where Python will write them (it refuses past 4,300).
            Err(_) => value.str().ok().map(|digits| Value::Number(digits.to_string().into())),
        };
    }
    if let Ok(number) = value.downcast_exact::<PyFloat>() {
        return Some(Value::Float(number.value()));
    }
    if let Ok(bytes) = value.downcast_exact::<PyBytes>() {
        return Some(Value::Bytes(bytes.as_bytes().into()));
    }
    if let Ok(list) = value.downcast_exact::<PyList>() {
        return list.iter().map(|v| held(&v)).collect::<Option<_>>().map(Value::List);
    }
    if value
        .get_type()
        .is(decimal(value.py()).expect("Python has its decimal module"))
    {
        let digits = value.str().expect("a decimal has its text").to_string();
        return literal::is_number(&digits).then(|| Value::Decimal(digits.into()));
    }
    None
}

/// `value` as the Python value it was held from.
pub fn given_back<'py>(py: Python<'py>, value: &Value) -> PyResult<Bound<'py, PyAny>> {
    Ok(match value {
        Value::Null => py.None().into_bound(py),
        Value::Bool(b) => PyBool::new(py, *b).to_owned().into_any(),
        Value::Int(n) => n.into_pyobject(py)?.into_any(),
        Value::Float(x) => PyFloat::new(py, *x).into_any(),
        Value::Number(digits) => py.get_type::<PyInt>().call1((&**digits,))?,
        Value::Decimal(digits) => decimal(py)?.call1((&**digits,))?,
        Value::Text(text) | Value::Json(text) => PyString::new(py, text).into_any(),
        Value::Bytes(bytes) => PyBytes::new(py, bytes).into_any(),
        Value::List(values) => {
            let values = values.iter().map(|v| given_back(py, v)).collect::<PyResult<Vec<_>>>()?;
            PyList::new(py, values)?.into_any()
        }
    })
}

/// bind_style.py's own refusal, with its text.
fn does_not_fit(py: Python<'_>, refusal: &Refusal) -> PyErr {
    let raised = py
        .import("provisa.compiler.params")
        .and_then(|m| m.getattr("ParametersDoNotFit"))
        .and_then(|class| class.call1((refusal.to_string(),)));
    raised.map_or_else(|e| e, PyErr::from_value)
}

type QuotingArg = ([String; 5], Vec<(char, String)>);

/// A statement bind_style.py wrote once. `pieces` are the text around each of its `holes`, which
/// are the index of the value written there. `write(n, value)` is the style's own writer of `$n`.
/// It is asked for each value the binder has no literal for, and for every value where `compiled`
/// is false.
#[pyclass(name = "Written", module = "provisa._encoders.bind", frozen)]
pub struct PyWritten {
    written: Arc<Written>,
    /// The text, where no value is written into it.
    fixed: Option<Py<PyString>>,
    compiled: bool,
    write: Option<Py<PyAny>>,
}

#[pymethods]
impl PyWritten {
    #[new]
    #[pyo3(signature = (pieces, holes, style, count, *, order=None, quoting=None, compiled=false, write=None))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        py: Python<'_>,
        pieces: Vec<String>,
        holes: Vec<usize>,
        style: &str,
        count: usize,
        order: Option<Vec<usize>>,
        quoting: Option<QuotingArg>,
        compiled: bool,
        write: Option<Py<PyAny>>,
    ) -> PyResult<Self> {
        let quoting = quoting
            .map(|(words, escapes)| {
                Quoting::new(words.map(Into::into), escapes.into_iter().map(|(c, w)| (c, w.into())))
                    .ok_or_else(|| PyValueError::new_err("a dialect escapes ASCII characters alone"))
            })
            .transpose()?;
        if write.is_none() && !holes.is_empty() {
            return Err(PyValueError::new_err(
                "a style that writes its values has a writer for them",
            ));
        }
        let pieces: Vec<&str> = pieces.iter().map(String::as_str).collect();
        let style = self::style(style)?;
        let written = Written::new(
            &pieces,
            &holes,
            style,
            count,
            order.map(Into::into),
            quoting.map(Arc::new),
        )
        .map_err(PyValueError::new_err)?;
        let fixed = written.fixed().map(|text| PyString::new(py, text).unbind());
        Ok(Self {
            written: Arc::new(written),
            fixed,
            compiled,
            write,
        })
    }

    /// The statement's text with `values` (`$1` first), and those its driver is sent beside it, in
    /// the order it binds them.
    fn bind<'py>(
        &self,
        py: Python<'py>,
        values: &Bound<'py, PyTuple>,
    ) -> PyResult<(Bound<'py, PyString>, Bound<'py, PyTuple>)> {
        self.written
            .fit(values.len())
            .map_err(|refusal| does_not_fit(py, &refusal))?;
        let text = match &self.fixed {
            Some(text) => text.bind(py).clone(),
            None => {
                let filled = self
                    .written
                    .filled(|at, out| self.literal(at, &values.get_item(at)?, out))?;
                PyString::new(py, &filled)
            }
        };
        let sent = match self.written.sent() {
            Sent::All => values.clone(),
            Sent::Order(order) => {
                let each = order
                    .iter()
                    .map(|at| values.get_item(*at))
                    .collect::<PyResult<Vec<_>>>()?;
                PyTuple::new(py, each)?
            }
            Sent::None => PyTuple::empty(py),
        };
        Ok((text, sent))
    }

    #[getter]
    fn count(&self) -> usize {
        self.written.count()
    }

    fn __repr__(&self) -> String {
        format!("Written({:?}, {} value(s))", self.written.style(), self.written.count())
    }
}

impl PyWritten {
    fn literal(&self, at: usize, value: &Bound<'_, PyAny>, out: &mut String) -> PyResult<()> {
        if self.compiled && held(value).is_some_and(|v| self.written.literal(at, &v, out)) {
            return Ok(());
        }
        let write = self.write.as_ref().expect("checked when made: a hole has a writer");
        let literal = write.bind(value.py()).call1((at + 1, value))?;
        out.push_str(literal.downcast::<PyString>()?.to_str()?);
        Ok(())
    }
}

/// A kept plan's statement, and where each of its values comes from. A slot is
/// `("constant", value)`, `("variable", name, path, type)`, `("session", name)` or
/// `("session_list", name)`.
#[pyclass(name = "Template", module = "provisa._encoders.bind", frozen)]
pub struct PyTemplate(pub Template);

fn slot(given: &Bound<'_, PyTuple>) -> PyResult<Slot> {
    let kind: String = given.get_item(0)?.extract()?;
    let name = || -> PyResult<Box<str>> { Ok(given.get_item(1)?.extract::<String>()?.into()) };
    Ok(match (kind.as_str(), given.len()) {
        ("constant", 2) => Slot::Constant(held(&given.get_item(1)?).ok_or_else(|| {
            PyTypeError::new_err(
                "a constant is a plain value: None, bool, int, float, finite Decimal, str, bytes or a list",
            )
        })?),
        ("variable", 4) => {
            let kind: String = given.get_item(3)?.extract()?;
            Slot::Variable {
                name: name()?,
                path: given
                    .get_item(2)?
                    .extract::<Vec<String>>()?
                    .into_iter()
                    .map(Into::into)
                    .collect(),
                coerce: Coerce::named(&kind)
                    .ok_or_else(|| PyValueError::new_err(format!("{kind:?} is not a variable's type")))?,
            }
        }
        ("session", 2) => Slot::Session { name: name()? },
        ("session_list", 2) => Slot::SessionList { name: name()? },
        _ => {
            return Err(PyValueError::new_err(format!(
                "{kind:?} of {} part(s) is not a slot",
                given.len()
            )))
        }
    })
}

#[pymethods]
impl PyTemplate {
    #[new]
    fn new(written: &PyWritten, slots: Vec<Bound<'_, PyTuple>>) -> PyResult<Self> {
        let slots: Vec<Slot> = slots.iter().map(slot).collect::<PyResult<_>>()?;
        Template::new(written.written.clone(), slots.into())
            .map(Self)
            .ok_or_else(|| PyValueError::new_err("a template has one slot for each value of its statement"))
    }

    /// As `Written.bind`, for a request's variables and its caller's session values. None when
    /// the binder cannot say, and the request is Python's.
    fn bind<'py>(
        &self,
        py: Python<'py>,
        variables: &Bound<'py, PyDict>,
        session: &Bound<'py, PyDict>,
    ) -> PyResult<Option<(Bound<'py, PyString>, Bound<'py, PyTuple>)>> {
        // A session value the binder cannot read is no absent one: it would bind NULL.
        for slot in self.0.slots() {
            if let Slot::Session { name } | Slot::SessionList { name } = slot {
                if let Some(value) = session.get_item(&**name)? {
                    value.downcast::<PyString>()?.to_str()?;
                }
            }
        }
        let Ok(bound) = Binder.bind(&self.0, &Given { variables, session }) else {
            return Ok(None);
        };
        let values = bound
            .values
            .iter()
            .map(|v| given_back(py, v))
            .collect::<PyResult<Vec<_>>>()?;
        Ok(Some((PyString::new(py, &bound.text), PyTuple::new(py, values)?)))
    }

    fn __repr__(&self) -> String {
        format!(
            "Template({:?}, {} value(s))",
            self.0.written().style(),
            self.0.slots().len()
        )
    }
}

/// A request's inputs as Python holds them: the JSON it was sent, and the session's texts.
struct Given<'a, 'py> {
    variables: &'a Bound<'py, PyDict>,
    session: &'a Bound<'py, PyDict>,
}

impl Inputs for Given<'_, '_> {
    fn variable(&self, name: &str, path: &[Box<str>]) -> Option<Value> {
        let mut value = self.variables.get_item(name).ok()??;
        for key in path {
            value = value.downcast::<PyDict>().ok()?.get_item(&**key).ok()??;
        }
        held(&value)
    }

    fn session(&self, name: &str) -> Option<Box<str>> {
        let value = self.session.get_item(name).ok()??;
        Some(value.downcast::<PyString>().ok()?.to_str().ok()?.into())
    }
}

/// Each value's bytes, its type and its format (1 is binary).
type Wire<'py> = (Vec<Option<Bound<'py, PyBytes>>>, Vec<u32>, Vec<i32>);

/// What the compiled execute sends PostgreSQL for `values`, as `pgexec.Session.run` takes it.
/// None where the binder cannot say, and the request is Python's.
#[pyfunction]
fn postgres_wire<'py>(py: Python<'py>, values: &Bound<'py, PyTuple>) -> PyResult<Option<Wire<'py>>> {
    let Some(values) = values.iter().map(|v| held(&v)).collect::<Option<Vec<_>>>() else {
        return Ok(None);
    };
    let Ok((sent, types)) = postgres::wire(&values) else {
        return Ok(None);
    };
    let (bytes, formats) = sent
        .iter()
        .map(|(bytes, binary)| (bytes.map(|b| PyBytes::new(py, b)), i32::from(binary)))
        .unzip();
    Ok(Some((bytes, types.to_vec(), formats)))
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyStyle>()?;
    m.add_class::<PyWritten>()?;
    m.add_class::<PyTemplate>()?;
    m.add_function(wrap_pyfunction!(postgres_wire, &m)?)?;
    Ok(m)
}
