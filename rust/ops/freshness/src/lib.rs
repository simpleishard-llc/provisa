// REQ-2404: the facts of each replica a worker reads, and the verdict on a read of it
// (lead/reports/kept-read-freshness-design.md, sections 2, 3 and 10).
//
// One `Table` per org environment in each worker holds, for each replica it has read, what the
// replica's record last said: when its copy was built and found current, whether that copy is in
// the store this engine reads and fits the model, whether its last build failed. Python publishes
// each entry whole, from the record it read, so a reader never sees half an update; the record
// itself is kept beside the facts, so it is the one copy of it the worker has.
//
// A read asks `verdict`: fresh, the old copy (with or without the warning that its refresh failed),
// or Python's to decide. An old copy is served only while the permission Python gave lasts
// (`Old::until`); nobody extends it but whoever re-reads the record, so when that stops the
// permission lapses and the reads go back to Python.
//
// Every instant is an argument, in seconds (Python's `time.time()`): the crate reads no clock.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard};

#[cfg(feature = "python")]
pub mod python;

/// A replica's key: `(source_id, schema_name, table_name[, for_region])`.
pub type Key = Vec<String>;

/// How a reader's tolerance of age applies to a replica. Python gives it with each verdict, from
/// the model and the reader's role: a change to either ends the kept read that holds it.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Rule {
    /// Python judges every read (a source gated on freshness, REQ-860): the table says nothing.
    Python,
    /// Fresh while the copy is no older than this many seconds: the reader's effective TTL
    /// (REQ-1907).
    Timed(f64),
    /// Fresh at any age while the copy is usable: a table kept current by its change path (pushed,
    /// probed or triggered, REQ-929, REQ-1149) or one that never expires (REQ-2031).
    Standing,
}

/// What a replica's record last said, as Python published it.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Facts {
    /// When the build the copy came from completed (for the audit record).
    pub completed_at: Option<f64>,
    /// As of when the copy is known to hold what its source holds: its completion, or the later
    /// moment its probe found the source unchanged (REQ-855). Age is reckoned from here.
    pub current_at: Option<f64>,
    /// The copy is in the store this engine reads, and fits the model this worker serves.
    pub resident: bool,
    /// The last build failed.
    pub failed: bool,
}

/// A permission to answer from the old copy while its refresh runs: until `until`, with the
/// warning that the refresh failed when `warn` (REQ-860).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Old {
    pub until: f64,
    pub warn: bool,
}

/// The verdict on one read of one replica.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Verdict {
    /// Fresh for the reader: answer from the copy.
    Fresh,
    /// Past its freshness, and its refresh asked for: answer from the copy, saying so when `warn`.
    Old { warn: bool },
    /// Python decides.
    Python,
}

/// The verdict on a read at `now` of the replica `facts` describe, under `rule`. `protected`: the
/// read is load-protected (REQ-1141), so a read never refreshes the replica and any copy it holds
/// answers it. `old`: the permission held, if any.
///
/// 1. `Rule::Python`: Python.
/// 2. Fresh: load-protected and resident; or resident, last build not failed, and either timed
///    with `now - current_at <= ttl` or standing.
/// 3. Otherwise, before `old.until`: the old copy.
/// 4. Otherwise: Python.
pub fn verdict(facts: &Facts, old: Option<Old>, rule: Rule, protected: bool, now: f64) -> Verdict {
    let fresh = match rule {
        Rule::Python => return Verdict::Python,
        _ if protected => facts.resident,
        _ if !facts.resident || facts.failed => false,
        Rule::Standing => true,
        Rule::Timed(ttl) => facts.current_at.is_some_and(|at| now - at <= ttl),
    };
    if fresh {
        return Verdict::Fresh;
    }
    match old {
        Some(old) if now < old.until => Verdict::Old { warn: old.warn },
        _ => Verdict::Python,
    }
}

/// One replica's entry as published: its facts, when Python read its record (on Python's own
/// clock, which the crate only hands back), and the record itself.
#[derive(Debug)]
pub struct Entry<P> {
    pub facts: Facts,
    pub read_at: f64,
    pub record: P,
}

struct Held<P> {
    entry: Arc<Entry<P>>,
    old: Option<Old>,
    /// When a read last asked for its verdict; what the background reader goes by.
    judged_at: f64,
}

/// The replica facts of one org environment in one worker.
pub struct Table<P> {
    held: Mutex<HashMap<Key, Held<P>>>,
}

impl<P> Default for Table<P> {
    fn default() -> Self {
        Self::new()
    }
}

impl<P> Table<P> {
    pub fn new() -> Self {
        Self {
            held: Mutex::new(HashMap::new()),
        }
    }

    fn held(&self) -> MutexGuard<'_, HashMap<Key, Held<P>>> {
        // Nothing panics while holding it; a poisoned lock is that bug, and says so.
        self.held.lock().expect("the replica facts' lock was poisoned")
    }

    /// Replace the entry of `key` with `entry` and the permission `old`, at once. `judged_at`: the
    /// read that read the record, or None for the background reader, which keeps the last read's.
    /// Returns the entry it replaced.
    pub fn publish(
        &self,
        key: Key,
        entry: Entry<P>,
        old: Option<Old>,
        judged_at: Option<f64>,
    ) -> Option<Arc<Entry<P>>> {
        let mut held = self.held();
        let before = held.get(&key);
        let judged_at = judged_at.or(before.map(|h| h.judged_at)).unwrap_or(f64::NEG_INFINITY);
        held.insert(
            key,
            Held {
                entry: Arc::new(entry),
                old,
                judged_at,
            },
        )
        .map(|h| h.entry)
    }

    /// The verdict on a read of `key` at `now` (`verdict`), with the entry it was judged on. No
    /// entry: Python. The read is remembered as recent.
    pub fn judge(&self, key: &[String], rule: Rule, protected: bool, now: f64) -> (Verdict, Option<Arc<Entry<P>>>) {
        let mut held = self.held();
        match held.get_mut(key) {
            None => (Verdict::Python, None),
            Some(h) => {
                h.judged_at = now;
                (
                    verdict(&h.entry.facts, h.old, rule, protected, now),
                    Some(Arc::clone(&h.entry)),
                )
            }
        }
    }

    /// The entry of `key`, if one is held.
    pub fn known(&self, key: &[String]) -> Option<Arc<Entry<P>>> {
        self.held().get(key).map(|h| Arc::clone(&h.entry))
    }

    /// Let reads of `key` answer from its old copy under `old`. False when no entry is held.
    pub fn grant_old(&self, key: &[String], old: Old) -> bool {
        match self.held().get_mut(key) {
            None => false,
            Some(h) => {
                h.old = Some(old);
                true
            }
        }
    }

    /// The permission held for `key`, lapsed or not.
    pub fn old(&self, key: &[String]) -> Option<Old> {
        self.held().get(key).and_then(|h| h.old)
    }

    /// Drop the entry of `key`: the next read of it is Python's. True when one was held.
    pub fn forget(&self, key: &[String]) -> bool {
        self.held().remove(key).is_some()
    }

    /// Drop every entry.
    pub fn clear(&self) {
        self.held().clear();
    }

    /// The keys a read asked about at or after `since`.
    pub fn recent(&self, since: f64) -> Vec<Key> {
        self.held()
            .iter()
            .filter(|(_, h)| h.judged_at >= since)
            .map(|(k, _)| k.clone())
            .collect()
    }

    /// Of those, the ones that hold a permission to serve the old copy.
    pub fn served_old(&self, since: f64) -> Vec<Key> {
        self.held()
            .iter()
            .filter(|(_, h)| h.judged_at >= since && h.old.is_some())
            .map(|(k, _)| k.clone())
            .collect()
    }

    pub fn len(&self) -> usize {
        self.held().len()
    }

    pub fn is_empty(&self) -> bool {
        self.held().is_empty()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(name: &str) -> Key {
        vec!["src".into(), "public".into(), name.into()]
    }

    fn landed(at: f64) -> Facts {
        Facts {
            completed_at: Some(at),
            current_at: Some(at),
            resident: true,
            failed: false,
        }
    }

    #[test]
    fn a_timed_copy_is_fresh_up_to_its_ttl_and_not_after() {
        let facts = landed(100.0);
        assert_eq!(verdict(&facts, None, Rule::Timed(60.0), false, 160.0), Verdict::Fresh);
        assert_eq!(verdict(&facts, None, Rule::Timed(60.0), false, 160.5), Verdict::Python);
        assert_eq!(verdict(&facts, None, Rule::Timed(0.0), false, 100.0), Verdict::Fresh);
        assert_eq!(verdict(&facts, None, Rule::Timed(0.0), false, 100.001), Verdict::Python);
    }

    #[test]
    fn a_standing_copy_is_fresh_at_any_age_while_usable() {
        let facts = landed(0.0);
        assert_eq!(verdict(&facts, None, Rule::Standing, false, 1e9), Verdict::Fresh);
        let failed = Facts { failed: true, ..facts };
        assert_eq!(verdict(&failed, None, Rule::Standing, false, 1.0), Verdict::Python);
        let elsewhere = Facts {
            resident: false,
            ..facts
        };
        assert_eq!(verdict(&elsewhere, None, Rule::Standing, false, 1.0), Verdict::Python);
    }

    #[test]
    fn python_rules_are_pythons_whatever_the_facts() {
        let old = Some(Old {
            until: 1e9,
            warn: false,
        });
        assert_eq!(verdict(&landed(0.0), old, Rule::Python, true, 1.0), Verdict::Python);
    }

    #[test]
    fn a_load_protected_read_takes_any_copy_held_even_after_a_failed_build() {
        let failed = Facts {
            failed: true,
            ..landed(0.0)
        };
        assert_eq!(verdict(&failed, None, Rule::Timed(1.0), true, 1e9), Verdict::Fresh);
        let none = Facts::default();
        assert_eq!(verdict(&none, None, Rule::Timed(1.0), true, 1.0), Verdict::Python);
    }

    #[test]
    fn an_old_copy_is_served_only_until_its_permission_lapses() {
        let facts = landed(0.0);
        let old = Some(Old {
            until: 100.2,
            warn: true,
        });
        assert_eq!(
            verdict(&facts, old, Rule::Timed(1.0), false, 100.1),
            Verdict::Old { warn: true }
        );
        assert_eq!(verdict(&facts, old, Rule::Timed(1.0), false, 100.2), Verdict::Python);
    }

    #[test]
    fn the_table_judges_each_entry_and_remembers_who_asked() {
        let table: Table<&str> = Table::new();
        assert_eq!(table.judge(&key("a"), Rule::Standing, false, 1.0).0, Verdict::Python);
        assert!(table
            .publish(
                key("a"),
                Entry {
                    facts: landed(0.0),
                    read_at: 7.0,
                    record: "r1"
                },
                None,
                Some(1.0)
            )
            .is_none());
        table.publish(
            key("b"),
            Entry {
                facts: landed(0.0),
                read_at: 7.0,
                record: "r2",
            },
            None,
            None,
        );
        let (v, entry) = table.judge(&key("a"), Rule::Timed(10.0), false, 5.0);
        assert_eq!((v, entry.map(|e| e.record)), (Verdict::Fresh, Some("r1")));
        assert_eq!(table.recent(5.0), vec![key("a")]);
        assert!(table.served_old(0.0).is_empty());
        assert!(table.grant_old(
            &key("a"),
            Old {
                until: 6.0,
                warn: false
            }
        ));
        assert!(!table.grant_old(
            &key("c"),
            Old {
                until: 6.0,
                warn: false
            }
        ));
        assert_eq!(table.served_old(0.0), vec![key("a")]);
        // The background reader's publish keeps when the entry was last asked about.
        let before = table.publish(
            key("a"),
            Entry {
                facts: landed(3.0),
                read_at: 8.0,
                record: "r3",
            },
            None,
            None,
        );
        assert_eq!(before.map(|e| e.record), Some("r1"));
        assert_eq!(table.recent(5.0), vec![key("a")]);
        assert_eq!(table.old(&key("a")), None);
        assert!(table.forget(&key("a")));
        assert_eq!(table.len(), 1);
        table.clear();
        assert!(table.is_empty());
    }
}
