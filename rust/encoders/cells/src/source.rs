//! What Python hands an encoder: an engine's Arrow batches, a source's own result or a row result's
//! rows.

use arrow::array::RecordBatch;
use arrow::pyarrow::PyArrowType;
use pyo3::prelude::*;

use crate::pyval::P;
use crate::{myraw, pgraw, pyrows};

/// A row result's batches handed to an encoder (REQ-2195): `RowBatches(batches, kinds=None)`,
/// each batch a list of rows (each a sequence of its cells), `kinds` each column's engine type
/// name (or None). The encoder reads the cells as they are, never through Arrow.
#[pyclass(frozen, module = "provisa._encoders.json")]
pub struct RowBatches {
    batches: Py<PyAny>,
    kinds: Vec<Option<String>>,
}

#[pymethods]
impl RowBatches {
    #[new]
    #[pyo3(signature = (batches, kinds=None))]
    fn new(batches: Py<PyAny>, kinds: Option<Vec<Option<String>>>) -> Self {
        RowBatches { batches, kinds: kinds.unwrap_or_default() }
    }

    /// The rows the batches hold.
    fn __len__(&self, py: Python<'_>) -> PyResult<usize> {
        let mut n = 0;
        for batch in self.batches.bind(py).try_iter()? {
            n += batch?.len()?;
        }
        Ok(n)
    }
}

/// What an encoder reads: a result's Arrow batches, or a row result's cells.
pub enum Source {
    Arrow(Vec<RecordBatch>),
    /// Each batch's columns' cells.
    Rows(Vec<Vec<Vec<P<'static>>>>),
    /// A PostgreSQL result read from libpq's buffer (REQ-2194), read when prepared: with the GIL
    /// released, its cells as the row reader gives them, so prepared as rows are. It borrows the
    /// PgBatches argument, which the call holds until it returns.
    Pg(pgraw::PgRead),
    /// REQ-2415: a MySQL result as the Rust driver holds it, its cells as the row reader gives
    /// them, so prepared as rows are. It borrows the MyBatches argument, which the call holds.
    My(myraw::MyRead),
}

impl<'py> FromPyObject<'py> for Source {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        Self::read(ob, false).map(|(source, _)| source)
    }
}

impl Source {
    /// What `ob` holds, and whether its cells are all that Python's own values of them are
    /// (`pyrows::Cells::is_exact`); `bolt`: they are Bolt's to write.
    pub fn read(ob: &Bound<'_, PyAny>, bolt: bool) -> PyResult<(Self, bool)> {
        if let Ok(pg) = ob.downcast::<pgraw::PgBatches>() {
            // REQ-2194: a PostgreSQL result read from libpq's buffer, cells as the row reader
            // gives them, so it is prepared as rows are.
            return Ok((Source::Pg(pg.get().read(ob.py())?), true));
        }
        if let Ok(my) = ob.downcast::<myraw::MyBatches>() {
            return Ok((Source::My(my.get().read()), true));
        }
        let Ok(rows) = ob.downcast::<RowBatches>() else {
            let batches: Vec<PyArrowType<RecordBatch>> = ob.extract()?;
            return Ok((Source::Arrow(batches.into_iter().map(|b| b.0).collect()), true));
        };
        let rows = rows.get();
        let cells = pyrows::Cells::new(ob.py(), bolt)?;
        let mut out = Vec::new();
        for batch in rows.batches.bind(ob.py()).try_iter()? {
            let batch = batch?;
            let width = match batch.try_iter()?.next() {
                Some(row) => row?.len()?,
                None => continue,
            };
            out.push(cells.columns(&batch, width, &rows.kinds)?);
        }
        Ok((Source::Rows(out), cells.is_exact()))
    }
}
