// provisa._encoders.freshness: the replica facts of one org environment as Python's read backstop
// (provisa/federation/replica_state_view.py) publishes and judges them. The record Python read is
// kept beside its facts as the Python object it is. The table's lock is taken with the GIL held
// and never waits for it.

use std::sync::Arc;

use pyo3::prelude::*;

use crate::{Read, Entry, Facts, Key, Old, Rule, Table, Verdict};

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

    fn __repr__(&self) -> String {
        format!("{:?}", self.0)
    }
}

type Record = Arc<Entry<PyObject>>;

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

    /// Put `record` and its facts in place of what `key` held, with the permission
    /// `old_until`/`old_warn`/`old_state` (none when `old_until` is None). `if_seq`: only in place
    /// of the entry the publish of that number put in place (`known`; None: whatever is held).
    /// Returns the record replaced and when it was read, or None when it replaced none.
    #[pyo3(signature = (key, record, *, completed_at, current_at, built_store, fits, failed, read_at, judged_at, old_until, old_warn, old_state, if_seq))]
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
        read_at: f64,
        judged_at: Option<f64>,
        old_until: Option<f64>,
        old_warn: bool,
        old_state: Option<String>,
        if_seq: Option<u64>,
    ) -> PyResult<Option<(PyObject, f64)>> {
        let facts = Facts {
            completed_at,
            current_at,
            built_store,
            fits,
            failed,
        };
        let old = match (old_until, old_state) {
            (None, None) => None,
            (Some(until), Some(state)) => Some(Old {
                until,
                warn: old_warn,
                state,
            }),
            _ => {
                return Err(pyo3::exceptions::PyValueError::new_err(
                    "a permission is published with both its end and its build state, or neither",
                ))
            }
        };
        Ok(self
            .0
            .publish(key, Entry { facts, read_at, record }, old, judged_at, if_seq)
            .map(|before| held(py, &before)))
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

    /// Let reads of `key` answer from its old copy until `until`, with the warning when `warn`,
    /// given on a record of the build state `state`: only when the entry held is the one the
    /// publish numbered `seq` put in place. False when it is not, and nothing is granted.
    #[pyo3(signature = (key, *, seq, until, warn, state))]
    fn grant_old(&self, key: Key, seq: u64, until: f64, warn: bool, state: String) -> bool {
        self.0.grant_old(&key, seq, Old { until, warn, state })
    }

    /// The permission held for `key` as (until, warn, state), lapsed or not; None when there is
    /// none.
    fn old(&self, key: Key) -> Option<(f64, bool, String)> {
        self.0.old(&key).map(|old| (old.until, old.warn, old.state))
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

    /// Of those, the ones holding a permission to serve the old copy that has not lapsed at `now`.
    fn served_old(&self, since: f64, now: f64) -> Vec<Key> {
        self.0.served_old(since, now)
    }

    fn __len__(&self) -> usize {
        self.0.len()
    }
}

pub fn module<'py>(py: Python<'py>, name: &str) -> PyResult<Bound<'py, PyModule>> {
    let m = PyModule::new(py, name)?;
    m.add_class::<PyRule>()?;
    m.add_class::<PyTable>()?;
    m.add("FRESH", FRESH)?;
    m.add("OLD", OLD)?;
    m.add("OLD_WARNED", OLD_WARNED)?;
    m.add("PYTHON", PYTHON)?;
    Ok(m)
}
