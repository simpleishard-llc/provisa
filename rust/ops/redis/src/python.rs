// provisa._encoders.redis: where the store is, as Python gives it (provisa/api/http_graphql.py).
// Nothing is read through it from Python.

use pyo3::prelude::*;

#[cfg(unix)]
pub use here::PyStore;

#[cfg(unix)]
mod here {
    use std::sync::Arc;

    use pyo3::prelude::*;

    use crate::{Address, Login, Store};

    #[pyclass(name = "Store", module = "provisa._encoders.redis", frozen)]
    pub struct PyStore(pub Arc<Store>);

    #[pymethods]
    impl PyStore {
        #[new]
        #[pyo3(signature = (host, port, *, username, password, database, trusted, most))]
        fn new(
            host: String,
            port: u16,
            username: Option<String>,
            password: Option<String>,
            database: u32,
            trusted: Option<Vec<Vec<u8>>>,
            most: usize,
        ) -> PyResult<Self> {
            let login = Login { username, password, database };
            Ok(Self(Arc::new(Store::new(Address { host, port, trusted }, login, most)?)))
        }
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    #[cfg(unix)]
    m.add_class::<PyStore>()?;
    Ok(m)
}
