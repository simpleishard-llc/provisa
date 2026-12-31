//! What the encoders raise in Python: the classes `provisa._encoders.json` names.

use pyo3::create_exception;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::pyval::Error;

create_exception!(provisa._encoders.json, EncodeError, PyValueError, "The answer cannot be written (a 500).");
create_exception!(provisa._encoders.json, ValueRefused, EncodeError, "JsonValueRefused(field, reason).");
create_exception!(provisa._encoders.json, ResponseRefused, EncodeError, "JsonResponseRefused(reason).");
create_exception!(provisa._encoders.json, ODataRefused, EncodeError, "QueryOptionRefused(status, code, message).");

pub fn py_err(e: Error) -> PyErr {
    match e {
        Error::Value(m) => EncodeError::new_err(m),
        Error::ValueRefused(f, r) => ValueRefused::new_err((f, r)),
        Error::ResponseRefused(r) => ResponseRefused::new_err((r,)),
        Error::ODataRefused(s, c, m) => ODataRefused::new_err((s, c, m)),
    }
}
