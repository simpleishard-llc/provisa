// REQ-2194: provisa._encoders, Provisa's compiled encoders as one extension module. Each encoder is
// a submodule: `from provisa._encoders import pgwire` (or `import provisa._encoders.pgwire`), and
// so is each compiled operation of the warm request path (REQ-2404, rust/ops).

use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::PyModule;

// Linked for the module inits below.
use grpc_encoder as _;
use pgwire_encoder as _;

extern "C" {
    // The init the pgwire source's #[pymodule] exports: its functions are private to it, so the
    // module it builds is the one provisa._encoders.pgwire serves.
    fn PyInit_pgwire_encoder() -> *mut ffi::PyObject;
    // The gRPC result encoder's (rust/encoders/grpc), served as provisa._encoders.grpc.
    fn PyInit_grpc_encoder() -> *mut ffi::PyObject;
}

/// Adds `module` to `parent` as `name`, also under its qualified name in sys.modules: that is the
/// only place the import system finds an extension's submodules.
fn add_encoder(
    parent: &Bound<'_, PyModule>,
    name: &str,
    module: Bound<'_, PyModule>,
) -> PyResult<()> {
    let qualified = format!("{}.{}", parent.name()?, name);
    module.setattr("__name__", &qualified)?;
    parent.add(name, &module)?;
    parent
        .py()
        .import("sys")?
        .getattr("modules")?
        .set_item(&qualified, &module)?;
    Ok(())
}

#[pymodule]
#[pyo3(name = "_encoders")]
fn encoders(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    // SAFETY: a module init returns a new reference, or NULL with the error set.
    let pgwire = unsafe { Bound::from_owned_ptr_or_err(py, PyInit_pgwire_encoder()) }?;
    add_encoder(m, "pgwire", pgwire.downcast_into::<PyModule>()?)?;
    // REQ-2194: the JSON encoders (rust/encoders/json), provisa._encoders.json.
    let json = json_encoder::module(py, &format!("{}.json", m.name()?))?;
    m.add("json", &json)?;
    // SAFETY: as above.
    let grpc = unsafe { Bound::from_owned_ptr_or_err(py, PyInit_grpc_encoder()) }?;
    add_encoder(m, "grpc", grpc.downcast_into::<PyModule>()?)?;
    // REQ-2404: the compiled operations (rust/ops), one submodule each.
    let operation = |name: &str| m.name().map(|parent| format!("{parent}.{name}"));
    // REQ-2194: every row Bolt answers.
    add_encoder(m, "packstream", packstream_encoder::python::module(py, &operation("packstream")?)?)?;
    add_encoder(m, "token", ops_token::python::module(py, &operation("token")?)?)?;
    add_encoder(m, "plans", ops_plans::python::module(py, &operation("plans")?)?)?;
    add_encoder(m, "bind", ops_bind::python::module(py, &operation("bind")?)?)?;
    add_encoder(m, "pgexec", ops_pgexec::python::module(py, &operation("pgexec")?)?)?;
    add_encoder(m, "audit", ops_audit::python::module(py, &operation("audit")?)?)?;
    add_encoder(m, "redis", ops_redis::python::module(py, &operation("redis")?)?)?;
    add_encoder(m, "http_graphql", ops_http_graphql::python::module(py, &operation("http_graphql")?)?)?;
    add_encoder(m, "listener", ops_listener::python::module(py, &operation("listener")?)?)?;
    // REQ-2415: the MySQL driver in Rust.
    add_encoder(m, "mysqlexec", ops_mysqlexec::python::module(py, &operation("mysqlexec")?)?)?;
    add_encoder(m, "sqliteexec", ops_sqliteexec::python::module(py, &operation("sqliteexec")?)?)?;
    // REQ-2404: the replica facts a read is judged on.
    add_encoder(m, "freshness", ops_freshness::python::module(py, &operation("freshness")?)?)?;
    // REQ-2448: projected graphs as arrays.
    add_encoder(m, "graph", ops_graph::python::module(py, &operation("graph")?)?)?;
    // REQ-2445: the module's one shared pool and one background thread for recorded work.
    add_encoder(m, "runtime", ops_runtime::python::module(py, &operation("runtime")?)?)?;
    // REQ-2442: the span recorder, whose spans the background thread gathers.
    add_encoder(m, "trace", ops_trace::python::module(py, &operation("trace")?)?)?;
    Ok(())
}
