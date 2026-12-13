// provisa._encoders.listener: what Python hands the compiled listener, and takes from it.

use std::path::PathBuf;

use ops_http_graphql::python::PyAdapter;
use pyo3::prelude::*;

/// `(descriptor, (client host, port), (server host, port))`: the caller owns the descriptor.
type Arrival = (i32, (String, u16), (String, u16));

/// A running listener (the module's stub says what each method gives).
#[pyclass(name = "Listener", module = "provisa._encoders.listener", frozen)]
pub struct PyListener {
    #[cfg(unix)]
    inner: crate::Listener,
}

#[cfg(unix)]
#[pymethods]
impl PyListener {
    #[new]
    #[pyo3(signature = (sockets, *, keep_alive_s, adapter=None, certificate=None, key=None, only_tls_1_3=false))]
    fn new(
        sockets: Vec<i32>,
        keep_alive_s: f64,
        adapter: Option<PyRef<'_, PyAdapter>>,
        certificate: Option<PathBuf>,
        key: Option<PathBuf>,
        only_tls_1_3: bool,
    ) -> PyResult<Self> {
        use std::os::fd::{FromRawFd, OwnedFd};
        let keep_alive = std::time::Duration::try_from_secs_f64(keep_alive_s)
            .map_err(|e| pyo3::exceptions::PyValueError::new_err(format!("keep_alive_s: {e}")))?;
        // SAFETY: the caller gives up the descriptors it names.
        let sockets = sockets
            .into_iter()
            .map(|fd| unsafe { OwnedFd::from_raw_fd(fd) }.into())
            .collect();
        let certificate = match (certificate, key) {
            (None, None) => None,
            (Some(chain), Some(key)) => Some(crate::Certificate {
                chain,
                key,
                only_1_3: only_tls_1_3,
            }),
            _ => {
                return Err(pyo3::exceptions::PyValueError::new_err(
                    "a certificate and its key come together",
                ))
            }
        };
        Ok(Self {
            inner: crate::Listener::start(
                sockets,
                certificate.as_ref(),
                adapter.map(|adapter| std::sync::Arc::clone(&adapter.0)),
                keep_alive,
            )?,
        })
    }

    fn fileno(&self) -> i32 {
        self.inner.bell()
    }

    fn news(&self) -> (Vec<Arrival>, Vec<String>, bool) {
        use std::os::fd::IntoRawFd;
        let news = self.inner.news();
        let named = |a: std::net::SocketAddr| (a.ip().to_string(), a.port());
        let arrivals = news
            .arrivals
            .into_iter()
            .map(|a| (a.socket.into_raw_fd(), named(a.client), named(a.server)))
            .collect();
        (arrivals, news.troubles, news.ended)
    }

    fn stop(&self) {
        self.inner.stop();
    }
}

#[cfg(not(unix))]
#[pymethods]
impl PyListener {
    #[new]
    #[pyo3(signature = (sockets, *, keep_alive_s, adapter=None, certificate=None, key=None, only_tls_1_3=false))]
    #[allow(unused_variables)]
    fn new(
        sockets: Vec<i32>,
        keep_alive_s: f64,
        adapter: Option<PyRef<'_, PyAdapter>>,
        certificate: Option<PathBuf>,
        key: Option<PathBuf>,
        only_tls_1_3: bool,
    ) -> PyResult<Self> {
        Err(pyo3::exceptions::PyNotImplementedError::new_err(
            "the compiled listener needs a socket pair, which Windows does not have",
        ))
    }

    fn fileno(&self) -> i32 {
        unreachable!("no listener is made on this platform")
    }

    fn news(&self) -> (Vec<Arrival>, Vec<String>, bool) {
        unreachable!("no listener is made on this platform")
    }

    fn stop(&self) {
        unreachable!("no listener is made on this platform")
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyListener>()?;
    Ok(m)
}
