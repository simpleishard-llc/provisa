// provisa._encoders.freshness: the replica facts of one org environment as Python's read backstop
// (provisa/federation/replica_state_view.py) publishes and judges them. The record Python read is
// kept beside its facts as the Python object it is. The table's lock is never held by who waits
// for the GIL. The background reader's comparison of the rows it read runs without it.

use std::sync::Arc;

use std::ffi::{c_int, c_void};

use ops_pgexec::libpq::{libpq, Libpq};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;

use crate::{Entry, Facts, Key, Listed, Old, Read, Row, Rule, Table, Verdict};

/// The verdicts, as `Table.judge` gives them.
const FRESH: u8 = 0;
const OLD: u8 = 1;
const OLD_WARNED: u8 = 2;
const PYTHON: u8 = 3;

/// How a reader's tolerance of age applies to a replica (`crate::Rule`).
#[pyclass(name = "Rule", module = "provisa._encoders.freshness", frozen, eq)]
#[derive(PartialEq)]
pub struct PyRule(pub Rule);

#[pymethods]
impl PyRule {
    /// Python judges every read.
    #[staticmethod]
    fn python() -> Self {
        Self(Rule::Python)
    }

    /// Fresh while no older than `ttl` seconds.
    #[staticmethod]
    fn timed(ttl: f64) -> Self {
        Self(Rule::Timed(ttl))
    }

    /// Fresh at any age while usable.
    #[staticmethod]
    fn standing() -> Self {
        Self(Rule::Standing)
    }

    /// Whether a usable copy current as of `current_at` is within the reader's tolerance at `now`.
    #[pyo3(signature = (current_at, *, now))]
    fn allows(&self, current_at: Option<f64>, now: f64) -> bool {
        self.0.allows(current_at, now)
    }

    fn __repr__(&self) -> String {
        format!("{:?}", self.0)
    }
}

type Record = Arc<Entry<PyObject>>;

/// Replicas the background reader re-reads in one statement.
#[pyclass(name = "Listed", module = "provisa._encoders.freshness", frozen)]
pub struct PyListed(Vec<Listed>);

#[pymethods]
impl PyListed {
    fn keys(&self) -> Vec<&Key> {
        self.0.iter().map(|(key, _)| key).collect()
    }

    /// The `n`th part of each key, "" where a key has none.
    fn part(&self, n: usize) -> Vec<&str> {
        self.0.iter().map(|(key, _)| key.get(n).map_or("", |part| part)).collect()
    }

    fn __len__(&self) -> usize {
        self.0.len()
    }
}

/// The address of a `PGresult` whose Python owner outlives its use.
struct Rows(*const c_void);
// SAFETY: a PGresult is not changed after it is made, and its accessors only read.
unsafe impl Sync for Rows {}

impl Rows {
    /// Each of `n` listed replicas' row: the result's first column is its position, from 1; one
    /// with no row in the result has an empty one.
    ///
    /// # Safety
    /// A live `PGresult` of the libpq `pq` is of.
    unsafe fn read(&self, pq: &Libpq, n: usize) -> Result<Vec<Row>, String> {
        let mut rows = vec![Row::default(); n];
        let columns = (pq.nfields)(self.0);
        for i in 0..(pq.ntuples)(self.0) {
            let at = std::str::from_utf8(self.value(pq, i, 0)).ok().and_then(|at| at.parse::<usize>().ok());
            let Some(row) = at.and_then(|at| rows.get_mut(at.wrapping_sub(1))) else {
                return Err("a row of no replica listed".into());
            };
            let mut whole = Vec::new();
            for j in 1..columns {
                // Its length first, which tells a value from its neighbours; NULL has none.
                if (pq.getisnull)(self.0, i, j) != 0 {
                    whole.extend((-1i64).to_ne_bytes());
                } else {
                    let value = self.value(pq, i, j);
                    whole.extend((value.len() as i64).to_ne_bytes());
                    whole.extend(value);
                }
            }
            *row = whole.into();
        }
        Ok(rows)
    }

    unsafe fn value(&self, pq: &Libpq, i: c_int, j: c_int) -> &[u8] {
        let length = (pq.getlength)(self.0, i, j) as usize;
        std::slice::from_raw_parts((pq.getvalue)(self.0, i, j).cast(), length)
    }
}

/// The replica facts of one org environment (`crate::Table`). `0` is what an adapter with no GIL
/// asks (`Table::answers`).
#[pyclass(name = "Table", module = "provisa._encoders.freshness", frozen)]
pub struct PyTable(pub Table<PyObject>);

fn held(py: Python<'_>, entry: &Record) -> (PyObject, f64) {
    (entry.record.clone_ref(py), entry.read_at)
}

#[pymethods]
impl PyTable {
    #[new]
    fn new() -> Self {
        Self(Table::new())
    }

    /// Put `record` and its facts in place of what `key` held, with the permission to answer from
    /// it once it is past its freshness: `old` says whether with the warning that its last refresh
    /// failed; None gives none. `if_seq`: only in place
    /// of the entry the publish of that number put in place (`known`; None: whatever is held).
    /// Returns the record replaced and when it was read, or None when it replaced none.
    #[pyo3(signature = (key, record, *, completed_at, current_at, built_store, fits, failed, pending, read_at, judged_at, old, if_seq))]
    #[allow(clippy::too_many_arguments)]
    fn publish(
        &self,
        py: Python<'_>,
        key: Key,
        record: PyObject,
        completed_at: Option<f64>,
        current_at: Option<f64>,
        built_store: Option<String>,
        fits: bool,
        failed: bool,
        pending: bool,
        read_at: f64,
        judged_at: Option<f64>,
        old: Option<bool>,
        if_seq: Option<u64>,
    ) -> Option<(PyObject, f64)> {
        let facts = Facts {
            completed_at,
            current_at,
            built_store,
            fits,
            failed,
            pending,
        };
        let old = old.map(|warn| Old { warn });
        self.0
            .publish(key, Entry { facts, read_at, record }, old, judged_at, if_seq)
            .map(|before| held(py, &before))
    }

    /// The verdict on a read of `key` at `now`, under `rule`, by an engine reading the store
    /// `store` (FRESH, OLD, OLD_WARNED or PYTHON), and the record it was judged on (None when no
    /// entry is held).
    #[pyo3(signature = (key, rule, *, protected, store, now))]
    fn judge(
        &self,
        py: Python<'_>,
        key: Key,
        rule: &PyRule,
        protected: bool,
        store: &str,
        now: f64,
    ) -> (u8, Option<PyObject>) {
        let ask = Read {
            rule: rule.0,
            protected,
            store,
            now,
        };
        let (verdict, entry) = self.0.judge(&key, ask);
        let code = match verdict {
            Verdict::Fresh => FRESH,
            Verdict::Old { warn: false } => OLD,
            Verdict::Old { warn: true } => OLD_WARNED,
            Verdict::Python => PYTHON,
        };
        (code, entry.map(|e| e.record.clone_ref(py)))
    }

    /// The record held for `key`, when it was read, and the number of the publish that put it in
    /// place; None when no entry is held.
    fn known(&self, py: Python<'_>, key: Key) -> Option<(PyObject, f64, u64)> {
        self.0.known(&key).map(|(entry, seq)| {
            let (record, read_at) = held(py, &entry);
            (record, read_at, seq)
        })
    }

    /// When the record of `key` was last read; None when no entry is held.
    fn read_at(&self, key: Key) -> Option<f64> {
        self.0.read_at(&key)
    }

    /// As `take_past`, without those whose refresh is asked for or running, and unless
    /// `everything` those whose last refresh failed: they stay owed.
    #[pyo3(signature = (*, everything))]
    fn take_due(&self, everything: bool) -> Vec<(Key, PyRule)> {
        self.0.take_due(everything).into_iter().map(|(key, rule)| (key, PyRule(rule))).collect()
    }

    /// The refresh of each of `keys` was just asked for.
    fn asked(&self, keys: Vec<Key>) {
        self.0.asked(&keys)
    }

    /// The replicas to re-read, at most `size` to a statement: `owed` first, then (`since`) the
    /// others a read asked about at or after then.
    #[pyo3(signature = (owed, *, since, size))]
    fn listed(&self, py: Python<'_>, owed: Vec<Key>, since: Option<f64>, size: usize) -> Vec<PyListed> {
        py.allow_threads(|| {
            self.0.listed(owed, since).chunks(size).map(|part| PyListed(part.to_vec())).collect()
        })
    }

    /// Which of `listed` have a record to read and publish, by psycopg's `PGresult` of their rows
    /// read at `read_at`: the position of each in `listed`, from 1, then every column in text.
    #[pyo3(signature = (listed, result, *, read_at))]
    fn changed(
        &self,
        py: Python<'_>,
        listed: &PyListed,
        result: &Bound<'_, PyAny>,
        read_at: f64,
    ) -> PyResult<Vec<Key>> {
        let pq = libpq().map_err(PyRuntimeError::new_err)?;
        let address: Option<usize> = result.getattr("pgresult_ptr")?.extract()?;
        let Some(address) = address.filter(|a| *a != 0) else {
            return Err(PyValueError::new_err("the result is cleared"));
        };
        let rows = Rows(address as *const c_void);
        py.allow_threads(|| {
            // SAFETY: `result` holds psycopg's PGresult, of the libpq psycopg loaded, for this call.
            let rows = unsafe { rows.read(pq, listed.0.len()) }?;
            Ok(self.0.changed(&listed.0, rows, read_at))
        })
        .map_err(|why: String| PyValueError::new_err(why))
    }

    /// The model `key` is judged by has changed: its record is published again at the next pass.
    fn unsettle(&self, key: Key) {
        self.0.unsettle(&key)
    }

    /// The permission held for `key`, as `publish` takes it.
    fn old(&self, key: Key) -> Option<bool> {
        self.0.old(&key).map(|old| old.warn)
    }

    /// The replicas a read was answered the old copy of since this was last asked, each with the
    /// tightest rule among those reads.
    fn take_past(&self) -> Vec<(Key, PyRule)> {
        self.0.take_past().into_iter().map(|(key, rule)| (key, PyRule(rule))).collect()
    }

    /// Drop the entry of `key`. True when one was held.
    fn forget(&self, key: Key) -> bool {
        self.0.forget(&key)
    }

    /// Drop every entry.
    fn clear(&self) {
        self.0.clear()
    }

    /// Nobody re-reads its records any more: a kept read that holds the table asks Python.
    fn retire(&self) {
        self.0.retire()
    }

    #[getter]
    fn retired(&self) -> bool {
        self.0.is_retired()
    }

    /// The keys a read asked about at or after `since`.
    fn recent(&self, since: f64) -> Vec<Key> {
        self.0.recent(since)
    }

    fn __len__(&self) -> usize {
        self.0.len()
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyRule>()?;
    m.add_class::<PyTable>()?;
    m.add_class::<PyListed>()?;
    m.add("FRESH", FRESH)?;
    m.add("OLD", OLD)?;
    m.add("OLD_WARNED", OLD_WARNED)?;
    m.add("PYTHON", PYTHON)?;
    Ok(m)
}
