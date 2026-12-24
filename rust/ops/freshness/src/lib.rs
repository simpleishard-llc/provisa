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
// or Python's to decide. An old copy is served only under the permission published with its record
// (`Old`), which stands while a background reader runs to ask for the copy's refresh. Each read
// answered from an old copy is remembered (`Table::take_past`), whoever judged it, so that reader
// learns of it after the answer and asks for the refresh then.
//
// The reader re-reads the records themselves once a second. The row of each is compared here with
// the one its entry was last published from (`Table::changed`), without the GIL: only a record
// whose row has changed is built and published again by Python. A replica whose refresh is asked
// for, running or failed is left to that pass, however often it is read (`Table::take_due`).
//
// Every instant is an argument, in seconds (Python's `time.time()`): the crate reads no clock.

use std::collections::{HashMap, HashSet};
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

impl Rule {
    /// Whether a usable copy current as of `current_at` is within the reader's tolerance at `now`.
    /// `Rule::Python` says nothing of any copy.
    pub fn allows(self, current_at: Option<f64>, now: f64) -> bool {
        match self {
            Rule::Python => false,
            Rule::Standing => true,
            Rule::Timed(ttl) => current_at.is_some_and(|at| now - at <= ttl),
        }
    }

    /// Of two readers' rules, the one that is past first.
    fn tighter(self, other: Rule) -> Rule {
        match (self, other) {
            (Rule::Timed(a), Rule::Timed(b)) => Rule::Timed(a.min(b)),
            (_, other) => other,
        }
    }
}

/// What a replica's record last said, as Python published it.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Facts {
    /// When the build the copy came from completed (for the audit record). None: no copy.
    pub completed_at: Option<f64>,
    /// As of when the copy is known to hold what its source holds: its completion, or the later
    /// moment its probe found the source unchanged (REQ-855). Age is reckoned from here.
    pub current_at: Option<f64>,
    /// The identity of the store the copy was built in.
    pub built_store: Option<String>,
    /// The copy fits the model this worker serves (it is not waiting for a definition).
    pub fits: bool,
    /// The last build failed.
    pub failed: bool,
    /// A build is asked for or running.
    pub pending: bool,
}

impl Facts {
    /// Whether there is a copy a read of the store `store` identifies can answer from: one was
    /// built there, and it fits the model.
    pub fn resident(&self, store: &str) -> bool {
        self.completed_at.is_some() && self.built_store.as_deref() == Some(store) && self.fits
    }
}

/// A permission to answer from the copy once it is past its freshness, given with the record it is
/// of, whose refresh is asked for after the answer: with the warning that the last refresh failed
/// when `warn` (REQ-860).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Old {
    pub warn: bool,
}

/// The verdict on one read of one replica.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Verdict {
    /// Fresh for the reader: answer from the copy.
    Fresh,
    /// Past its freshness, and its refresh asked for after: answer from the copy, saying so when `warn`.
    Old { warn: bool },
    /// Python decides.
    Python,
}

/// What a read asks of the facts: the rule its reader's tolerance of age follows, whether it is
/// load-protected (REQ-1141: a read never refreshes the replica, and any copy it holds answers
/// it), the identity of the store its engine reads, and when it asks.
#[derive(Clone, Copy, Debug)]
pub struct Read<'a> {
    pub rule: Rule,
    pub protected: bool,
    pub store: &'a str,
    pub now: f64,
}

/// The verdict on the read `ask` of the replica `facts` describe, with the permission `old` held:
///
/// 1. `Rule::Python`: Python.
/// 2. Fresh: load-protected and resident; or resident, last build not failed, and either timed
///    with `now - current_at <= ttl` or standing.
/// 3. Otherwise, resident, with a permission that is either warned or of a last build that did not
///    fail: the old copy.
/// 4. Otherwise: Python.
///
/// Resident: a copy built in the store the read's engine reads, fitting the model.
pub fn verdict(facts: &Facts, old: Option<&Old>, ask: Read<'_>) -> Verdict {
    let resident = facts.resident(ask.store);
    let fresh = match ask.rule {
        Rule::Python => return Verdict::Python,
        _ if ask.protected => resident,
        _ if !resident || facts.failed => false,
        rule => rule.allows(facts.current_at, ask.now),
    };
    if fresh {
        return Verdict::Fresh;
    }
    match old {
        Some(old) if resident && (old.warn || !facts.failed) => Verdict::Old { warn: old.warn },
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
    /// When its record was last read: the entry's own `read_at`, or a later moment the background
    /// reader found the record's row unchanged (`Table::changed`).
    read_at: f64,
    /// The row the entry was published from, as the background reader compared it; None when it
    /// was published from a read of Python's, or the model it was judged by has changed since.
    row: Option<Row>,
    /// The row the reader has read since and is to publish the record of.
    read: Option<Row>,
    /// The reader asked for its refresh (`Table::asked`) and has not read its record since.
    asked: bool,
    /// Which publish put the entry in place: what a conditional publish compares.
    /// `read_at` cannot tell two entries apart, since a coarse clock gives one instant to two
    /// publishes (Python 3.12's `time.monotonic` ticks every 15.6 ms on Windows).
    seq: u64,
    old: Option<Old>,
    /// When a read last asked for its verdict; what the background reader goes by.
    judged_at: f64,
}

impl<P> Held<P> {
    /// Whether a refresh owed for it waits for the pass that re-reads every record: one is coming,
    /// or the last failed and is retried no sooner for being looked at more often.
    fn waits(&self, everything: bool) -> bool {
        let facts = &self.entry.facts;
        facts.pending || self.asked || (facts.failed && !everything)
    }
}

/// A record's row as the control plane sent it, whole; empty when there is none.
pub type Row = Box<[u8]>;

/// A replica the background reader is to re-read, and the number of the publish that put its entry
/// in place when it was listed (None: no entry).
pub type Listed = (Key, Option<u64>);

/// The copy a read is answered from: when the build it came from completed, and as of when it is
/// known to hold what its source holds.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Copied {
    pub completed_at: f64,
    pub current_at: f64,
}

struct Inner<P> {
    held: HashMap<Key, Held<P>>,
    /// The replicas a read was answered the old copy of since they were last taken
    /// (`Table::take_past`), each with the tightest rule among those reads. Kept apart from the
    /// entries: one replaced or dropped meanwhile was still read, and its refresh is still owed.
    past: HashMap<Key, Rule>,
    /// The number of the last publish.
    published: u64,
    /// Nobody re-reads its records any more (`Table::retire`).
    retired: bool,
}

impl<P> Inner<P> {
    /// The verdict on the read `ask` of `key`, remembering the read: as recent, and as one whose
    /// refresh is owed when the old copy answers it. None: no entry.
    fn judge(&mut self, key: &[String], ask: Read<'_>) -> Option<(Verdict, &Arc<Entry<P>>)> {
        let h = self.held.get_mut(key)?;
        h.judged_at = ask.now;
        let said = verdict(&h.entry.facts, h.old.as_ref(), ask);
        if matches!(said, Verdict::Old { .. }) {
            match self.past.get_mut(key) {
                Some(rule) => *rule = rule.tighter(ask.rule),
                None => {
                    self.past.insert(key.to_vec(), ask.rule);
                }
            }
        }
        Some((said, &h.entry))
    }
}

/// The replica facts of one org environment in one worker.
pub struct Table<P> {
    inner: Mutex<Inner<P>>,
}

impl<P> Default for Table<P> {
    fn default() -> Self {
        Self::new()
    }
}

impl<P> Table<P> {
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(Inner {
                held: HashMap::new(),
                past: HashMap::new(),
                published: 0,
                retired: false,
            }),
        }
    }

    fn inner(&self) -> MutexGuard<'_, Inner<P>> {
        // Nothing panics while holding it; a poisoned lock is that bug, and says so.
        self.inner.lock().expect("the replica facts' lock was poisoned")
    }

    /// Replace the entry of `key` with `entry` and the permission `old`, at once. `judged_at`: the
    /// read that read the record, or None for the background reader, which keeps the last read's.
    /// `if_seq`: replace only the entry that publish numbered (`known`) put in place (a
    /// compare-and-set: none held, or one published since, and nothing is published). Returns the
    /// entry it replaced; None when it replaced none.
    pub fn publish(
        &self,
        key: Key,
        entry: Entry<P>,
        old: Option<Old>,
        judged_at: Option<f64>,
        if_seq: Option<u64>,
    ) -> Option<Arc<Entry<P>>> {
        let mut inner = self.inner();
        let before = inner.held.get(&key);
        if let Some(seq) = if_seq {
            if before.is_none_or(|h| h.seq != seq) {
                return None;
            }
        }
        let judged_at = judged_at.or(before.map(|h| h.judged_at)).unwrap_or(f64::NEG_INFINITY);
        // The reader's own publish, of the record whose row it compared just before.
        let row = match if_seq {
            Some(_) => inner.held.get_mut(&key).and_then(|h| h.read.take()),
            None => None,
        };
        inner.published += 1;
        let seq = inner.published;
        inner
            .held
            .insert(
                key,
                Held {
                    read_at: entry.read_at,
                    row,
                    read: None,
                    asked: false,
                    entry: Arc::new(entry),
                    seq,
                    old,
                    judged_at,
                },
            )
            .map(|h| h.entry)
    }

    /// The verdict on the read `ask` of `key` (`verdict`), with the entry it was judged on. No
    /// entry: Python. The read is remembered as recent.
    pub fn judge(&self, key: &[String], ask: Read<'_>) -> (Verdict, Option<Arc<Entry<P>>>) {
        match self.inner().judge(key, ask) {
            None => (Verdict::Python, None),
            Some((said, entry)) => (said, Some(Arc::clone(entry))),
        }
    }

    /// The verdict on the read `ask` of `key`, as `judge` gives it, with the copy that answers it
    /// unless Python decides. For a caller without the GIL: no hold on the record is taken, whose
    /// release may need it. A retired table has every read Python's.
    pub fn answers(&self, key: &[String], ask: Read<'_>) -> (Verdict, Option<Copied>) {
        let mut inner = self.inner();
        if inner.retired {
            return (Verdict::Python, None);
        }
        let Some((said, entry)) = inner.judge(key, ask) else { return (Verdict::Python, None) };
        match (said, entry.facts.completed_at, entry.facts.current_at) {
            (said, Some(completed_at), Some(current_at)) if said != Verdict::Python => {
                (said, Some(Copied { completed_at, current_at }))
            }
            _ => (Verdict::Python, None),
        }
    }

    /// The table is held for no org environment any more, so nobody re-reads its records: whoever
    /// still holds it (a kept read) is to ask Python, which reads another. Its entries are dropped.
    pub fn retire(&self) {
        let mut inner = self.inner();
        inner.retired = true;
        let Inner { held, past, .. } = &mut *inner;
        past.retain(|key, _| !held.get(key).is_some_and(|h| h.waits(true)));
        held.clear();
    }

    pub fn is_retired(&self) -> bool {
        self.inner().retired
    }

    /// The entry of `key` and the number of the publish that put it in place, if one is held.
    pub fn known(&self, key: &[String]) -> Option<(Arc<Entry<P>>, u64)> {
        self.inner().held.get(key).map(|h| (Arc::clone(&h.entry), h.seq))
    }

    /// When the record of `key` was last read, if an entry is held.
    pub fn read_at(&self, key: &[String]) -> Option<f64> {
        self.inner().held.get(key).map(|h| h.read_at)
    }

    /// The permission held for `key`.
    pub fn old(&self, key: &[String]) -> Option<Old> {
        self.inner().held.get(key).and_then(|h| h.old)
    }

    /// The replicas a read was answered the old copy of since this was last asked, each with the
    /// tightest rule among those reads: whoever takes them asks for their refresh.
    pub fn take_past(&self) -> Vec<(Key, Rule)> {
        std::mem::take(&mut self.inner().past).into_iter().collect()
    }

    /// As `take_past`, those alone whose refresh is to be looked at now. One whose record says a
    /// refresh is asked for or running, or that was asked for since (`asked`), stays owed until a
    /// re-read of the record says otherwise; so does one whose last refresh failed, unless
    /// `everything` (the pass that re-reads every record).
    pub fn take_due(&self, everything: bool) -> Vec<(Key, Rule)> {
        let mut inner = self.inner();
        let Inner { held, past, .. } = &mut *inner;
        let mut due = Vec::new();
        past.retain(|key, rule| {
            let waits = held.get(key).is_some_and(|h| h.waits(everything));
            if !waits {
                due.push((key.clone(), *rule));
            }
            waits
        });
        due
    }

    /// The refresh of each of `keys` was just asked for.
    pub fn asked(&self, keys: &[Key]) {
        let mut inner = self.inner();
        for key in keys {
            if let Some(h) = inner.held.get_mut(key) {
                h.asked = true;
            }
        }
    }

    /// The replicas to re-read: `owed` first, then (`since`) each other a read asked about at or
    /// after then.
    pub fn listed(&self, owed: Vec<Key>, since: Option<f64>) -> Vec<Listed> {
        let inner = self.inner();
        let recent = since.map(|since| {
            let named: HashSet<&Key> = owed.iter().collect();
            let recent = inner.held.iter().filter(|(k, h)| h.judged_at >= since && !named.contains(k));
            recent.map(|(k, h)| (k.clone(), Some(h.seq))).collect::<Vec<_>>()
        });
        let numbered = |key: Key| {
            let seq = inner.held.get(&key).map(|h| h.seq);
            (key, seq)
        };
        owed.into_iter().map(numbered).chain(recent.into_iter().flatten()).collect()
    }

    /// Which of `listed` have a record to build and publish, by the `rows` read of them at
    /// `read_at`, one each: those whose row is not the one their entry was published from. The
    /// others were just found as they are held. One published since it was listed is of a later
    /// read, and is neither. The lock is taken for each alone, so no read waits for them all.
    pub fn changed(&self, listed: &[Listed], rows: Vec<Row>, read_at: f64) -> Vec<Key> {
        let mut changed = Vec::new();
        for ((key, seq), row) in listed.iter().zip(rows) {
            match self.inner().held.get_mut(key) {
                None => {}
                Some(h) if Some(h.seq) != *seq => continue,
                Some(h) if h.row.as_ref() == Some(&row) => {
                    h.read_at = h.read_at.max(read_at);
                    h.asked = false;
                    continue;
                }
                Some(h) => h.read = Some(row),
            }
            changed.push(key.clone());
        }
        changed
    }

    /// The model `key` is judged by has changed: its record is to be published again, by the new
    /// one, though its row has not changed.
    pub fn unsettle(&self, key: &[String]) {
        if let Some(h) = self.inner().held.get_mut(key) {
            (h.row, h.read) = (None, None);
        }
    }

    /// Drop the entry of `key`: the next read of it is Python's. True when one was held.
    pub fn forget(&self, key: &[String]) -> bool {
        self.inner().held.remove(key).is_some()
    }

    /// Drop every entry.
    pub fn clear(&self) {
        self.inner().held.clear();
    }

    /// The keys a read asked about at or after `since`.
    pub fn recent(&self, since: f64) -> Vec<Key> {
        self.inner()
            .held
            .iter()
            .filter(|(_, h)| h.judged_at >= since)
            .map(|(k, _)| k.clone())
            .collect()
    }

    pub fn len(&self) -> usize {
        self.inner().held.len()
    }

    pub fn is_empty(&self) -> bool {
        self.inner().held.is_empty()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const HERE: &str = "store-a";

    fn key(name: &str) -> Key {
        vec!["src".into(), "public".into(), name.into()]
    }

    fn landed(at: f64) -> Facts {
        Facts {
            completed_at: Some(at),
            current_at: Some(at),
            built_store: Some(HERE.into()),
            fits: true,
            failed: false,
            pending: false,
        }
    }

    fn ask(rule: Rule, protected: bool, now: f64) -> Read<'static> {
        Read {
            rule,
            protected,
            store: HERE,
            now,
        }
    }

    #[test]
    fn a_timed_copy_is_fresh_up_to_its_ttl_and_not_after() {
        let facts = landed(100.0);
        assert_eq!(
            verdict(&facts, None, ask(Rule::Timed(60.0), false, 160.0)),
            Verdict::Fresh
        );
        assert_eq!(
            verdict(&facts, None, ask(Rule::Timed(60.0), false, 160.5)),
            Verdict::Python
        );
        assert_eq!(
            verdict(&facts, None, ask(Rule::Timed(0.0), false, 100.0)),
            Verdict::Fresh
        );
        assert_eq!(
            verdict(&facts, None, ask(Rule::Timed(0.0), false, 100.001)),
            Verdict::Python
        );
    }

    #[test]
    fn a_standing_copy_is_fresh_at_any_age_while_usable() {
        let facts = landed(0.0);
        assert_eq!(verdict(&facts, None, ask(Rule::Standing, false, 1e9)), Verdict::Fresh);
        let failed = Facts {
            failed: true,
            ..landed(0.0)
        };
        assert_eq!(verdict(&failed, None, ask(Rule::Standing, false, 1.0)), Verdict::Python);
        let unfitting = Facts {
            fits: false,
            ..landed(0.0)
        };
        assert_eq!(
            verdict(&unfitting, None, ask(Rule::Standing, false, 1.0)),
            Verdict::Python
        );
    }

    fn old(warn: bool) -> Old {
        Old { warn }
    }

    #[test]
    fn a_copy_in_another_store_answers_nothing() {
        let there = Read {
            store: "store-b",
            ..ask(Rule::Standing, true, 1.0)
        };
        assert_eq!(verdict(&landed(0.0), Some(&old(false)), there), Verdict::Python);
    }

    #[test]
    fn python_rules_are_pythons_whatever_the_facts() {
        assert_eq!(
            verdict(&landed(0.0), Some(&old(false)), ask(Rule::Python, true, 1.0)),
            Verdict::Python
        );
    }

    #[test]
    fn a_load_protected_read_takes_any_copy_held_even_after_a_failed_build() {
        let failed = Facts {
            failed: true,
            ..landed(0.0)
        };
        assert_eq!(verdict(&failed, None, ask(Rule::Timed(1.0), true, 1e9)), Verdict::Fresh);
        let none = Facts::default();
        assert_eq!(verdict(&none, None, ask(Rule::Timed(1.0), true, 1.0)), Verdict::Python);
    }

    #[test]
    fn an_old_copy_is_served_at_any_age_only_under_a_permission() {
        let facts = landed(0.0);
        for now in [1.1, 1e9] {
            let past = ask(Rule::Timed(1.0), false, now);
            assert_eq!(verdict(&facts, Some(&old(true)), past), Verdict::Old { warn: true });
            assert_eq!(verdict(&facts, Some(&old(false)), past), Verdict::Old { warn: false });
            assert_eq!(verdict(&facts, None, past), Verdict::Python);
        }
        // Within its freshness it is fresh, whatever the permission.
        let fresh = ask(Rule::Timed(1.0), false, 1.0);
        assert_eq!(verdict(&facts, Some(&old(false)), fresh), Verdict::Fresh);
    }

    #[test]
    fn an_unwarned_permission_never_serves_a_failed_copy() {
        let failed = Facts {
            failed: true,
            ..landed(0.0)
        };
        let ask_ = ask(Rule::Timed(1.0), false, 100.1);
        assert_eq!(verdict(&failed, Some(&old(false)), ask_), Verdict::Python);
        assert_eq!(
            verdict(&failed, Some(&old(true)), ask_),
            Verdict::Old { warn: true }
        );
    }

    fn entry(at: f64, record: &'static str) -> Entry<&'static str> {
        entry_read(at, record, 7.0)
    }

    fn entry_read(at: f64, record: &'static str, read_at: f64) -> Entry<&'static str> {
        Entry {
            facts: landed(at),
            read_at,
            record,
        }
    }

    #[test]
    fn the_table_judges_each_entry_and_remembers_who_asked() {
        let table: Table<&str> = Table::new();
        assert_eq!(
            table.judge(&key("a"), ask(Rule::Standing, false, 1.0)).0,
            Verdict::Python
        );
        assert!(table
            .publish(key("a"), entry(0.0, "r1"), None, Some(1.0), None)
            .is_none());
        table.publish(key("b"), entry(0.0, "r2"), None, None, None);
        let (v, held) = table.judge(&key("a"), ask(Rule::Timed(10.0), false, 5.0));
        assert_eq!((v, held.map(|e| e.record)), (Verdict::Fresh, Some("r1")));
        assert_eq!(table.recent(5.0), vec![key("a")]);
        table.publish(key("a"), entry(0.0, "r1"), Some(old(false)), None, None);
        assert_eq!(table.old(&key("a")), Some(old(false)));
        // The background reader's publish keeps when the entry was last asked about.
        let before = table.publish(key("a"), entry(3.0, "r3"), None, None, None);
        assert_eq!(before.map(|e| e.record), Some("r1"));
        assert_eq!(table.recent(5.0), vec![key("a")]);
        assert_eq!(table.old(&key("a")), None);
        assert!(table.forget(&key("a")));
        assert_eq!(table.len(), 1);
        table.clear();
        assert!(table.is_empty());
    }

    fn seq_of(table: &Table<&'static str>, name: &str) -> u64 {
        table.known(&key(name)).unwrap().1
    }

    #[test]
    fn each_read_answered_from_an_old_copy_is_remembered_until_taken() {
        let table: Table<&str> = Table::new();
        for name in ["a", "b", "c"] {
            table.publish(key(name), entry(0.0, "r"), Some(old(false)), None, None);
        }
        let timed = |ttl, now| ask(Rule::Timed(ttl), false, now);
        // Fresh, Python's, or of no entry: nothing is owed.
        table.judge(&key("a"), timed(10.0, 5.0));
        table.answers(&key("a"), ask(Rule::Python, false, 50.0));
        table.answers(&key("d"), timed(10.0, 50.0));
        assert!(table.take_past().is_empty());
        // By either way of asking, once for a burst, at the tightest of its readers' rules.
        for ttl in [30.0, 10.0, 20.0] {
            assert_eq!(table.answers(&key("a"), timed(ttl, 50.0)).0, Verdict::Old { warn: false });
        }
        assert_eq!(table.judge(&key("b"), timed(10.0, 50.0)).0, Verdict::Old { warn: false });
        // Whatever becomes of the entry meanwhile.
        table.publish(key("a"), entry(50.0, "r2"), None, None, None);
        table.clear();
        let mut taken = table.take_past();
        taken.sort_by(|x, y| x.0.cmp(&y.0));
        assert_eq!(taken, [(key("a"), Rule::Timed(10.0)), (key("b"), Rule::Timed(10.0))]);
        assert!(table.take_past().is_empty());
        // One read as the table was dropped is owed still, and none is answered after.
        table.publish(key("c"), entry(0.0, "r"), Some(old(true)), None, None);
        table.answers(&key("c"), timed(1.0, 50.0));
        table.retire();
        table.answers(&key("c"), timed(1.0, 50.0));
        assert_eq!(table.take_past(), [(key("c"), Rule::Timed(1.0))]);
    }

    fn in_state(state: &str) -> Entry<&'static str> {
        let facts = Facts { failed: state == "failed", pending: state == "requested", ..landed(0.0) };
        Entry { facts, read_at: 7.0, record: "r" }
    }

    #[test]
    fn an_old_copy_whose_refresh_is_coming_or_failed_is_left_to_the_pass_of_every_record() {
        let table: Table<&str> = Table::new();
        let names = |mut taken: Vec<(Key, Rule)>| {
            taken.sort_by(|x, y| x.0.cmp(&y.0));
            taken.into_iter().map(|(mut k, _)| k.pop().unwrap()).collect::<Vec<_>>()
        };
        let read = |name: &str| table.answers(&key(name), ask(Rule::Timed(1.0), false, 50.0)).0;
        for state in ["idle", "requested", "failed"] {
            table.publish(key(state), in_state(state), Some(old(true)), None, None);
            read(state);
        }
        assert_eq!(names(table.take_due(false)), ["idle"]);
        assert!(table.take_due(false).is_empty());
        assert_eq!(names(table.take_due(true)), ["failed"]);
        // Asked for: left, until its record is published again.
        table.asked(&[key("idle"), key("unknown")]);
        read("idle");
        assert!(table.take_due(true).is_empty());
        for state in ["idle", "requested"] {
            table.publish(key(state), in_state("idle"), Some(old(true)), None, None);
        }
        // What was left was owed all along, though nobody read it since.
        assert_eq!(names(table.take_due(false)), ["idle", "requested"]);
        // A table that is dropped owes nothing for a refresh that is coming.
        table.publish(key("requested"), in_state("requested"), Some(old(true)), None, None);
        read("requested");
        read("idle");
        table.retire();
        assert_eq!(names(table.take_past()), ["idle"]);
    }

    #[test]
    fn only_a_record_whose_row_changed_is_to_be_published_again() {
        let table: Table<&str> = Table::new();
        let row = |text: &str| Row::from(text.as_bytes());
        for name in ["a", "b", "c"] {
            table.publish(key(name), entry(0.0, "r"), None, Some(5.0), None);
        }
        let listed = table.listed(vec![key("c"), key("gone")], Some(5.0));
        assert_eq!(listed[..2], [(key("c"), Some(seq_of(&table, "c"))), (key("gone"), None)]);
        assert_eq!(listed.len(), 4);
        assert_eq!(table.listed(vec![key("c")], None).len(), 1);
        // Published by reads of Python's: each is compared for the first time.
        let one = |name: &str| table.listed(vec![key(name)], None);
        let seen = |name: &str, text: &str, at: f64| !table.changed(&one(name), vec![row(text)], at).is_empty();
        assert_eq!(table.changed(&listed[1..2], vec![row("")], 8.0), [key("gone")]);
        assert!(seen("a", "1", 8.0));
        // Not published: said again.
        assert!(seen("a", "1", 8.0));
        table.publish(key("a"), entry_read(0.0, "r1", 8.0), None, None, Some(seq_of(&table, "a")));
        assert!(!seen("a", "1", 9.0));
        assert_eq!(table.read_at(&key("a")), Some(9.0));
        table.asked(&[key("a")]);
        assert!(!seen("a", "1", 8.5));
        assert_eq!(table.read_at(&key("a")), Some(9.0));
        assert!(!table.inner().held[&key("a")].asked);
        assert!(seen("a", "2", 10.0));
        // Published by a read since it was listed: the reader's row is older, and says nothing.
        let before = one("b");
        table.publish(key("b"), entry(1.0, "newer"), None, Some(6.0), None);
        assert!(table.changed(&before, vec![row("1")], 9.0).is_empty());
        assert_eq!(table.read_at(&key("b")), Some(7.0));
        // Judged by another model now.
        table.publish(key("a"), entry(0.0, "r2"), None, None, Some(seq_of(&table, "a")));
        assert!(!seen("a", "2", 11.0));
        table.unsettle(&key("a"));
        assert!(seen("a", "2", 12.0));
    }

    #[test]
    fn two_entries_read_at_one_instant_are_still_two() {
        // A coarse clock (15.6 ms ticks) gives two publishes the same read_at.
        let table: Table<&str> = Table::new();
        table.publish(key("a"), entry_read(0.0, "judged", 1.0), None, Some(1.0), None);
        let judged = seq_of(&table, "a");
        table.publish(key("a"), entry_read(0.0, "later", 1.0), None, Some(1.0), None);
        assert!(table
            .publish(key("a"), entry_read(0.0, "reader", 1.0), None, None, Some(judged))
            .is_none());
        assert_eq!(table.known(&key("a")).map(|(e, _)| e.record), Some("later"));
    }

    #[test]
    fn a_conditional_publish_replaces_only_the_entry_it_names() {
        let table: Table<&str> = Table::new();
        // Nothing held: nothing published.
        assert!(table
            .publish(key("a"), entry_read(0.0, "r", 1.0), None, None, Some(1))
            .is_none());
        assert!(table.known(&key("a")).is_none());
        table.publish(key("a"), entry_read(0.0, "listed", 1.0), None, Some(1.0), None);
        let listed = seq_of(&table, "a");
        table.publish(key("a"), entry_read(5.0, "newer", 3.0), None, Some(3.0), None);
        let newer = seq_of(&table, "a");
        // The reader listed the entry it numbered first: the newer one stays.
        assert!(table
            .publish(key("a"), entry_read(0.0, "reader", 2.0), None, None, Some(listed))
            .is_none());
        assert_eq!(table.known(&key("a")).map(|(e, _)| e.record), Some("newer"));
        let replaced = table.publish(key("a"), entry_read(5.0, "reader", 4.0), None, None, Some(newer));
        assert_eq!(replaced.map(|e| e.record), Some("newer"));
        assert_eq!(table.known(&key("a")).map(|(e, _)| e.record), Some("reader"));
    }

    fn holding(facts: Facts) -> Entry<()> {
        Entry { facts, read_at: 0.0, record: () }
    }

    #[test]
    fn a_read_without_python_is_told_the_copy_it_is_answered_from() {
        let table = Table::new();
        let verified = Facts { current_at: Some(150.0), ..landed(100.0) };
        table.publish(key("t"), holding(verified), None, None, None);
        let copy = Copied { completed_at: 100.0, current_at: 150.0 };
        let timed = |now| ask(Rule::Timed(60.0), false, now);
        assert_eq!(table.answers(&key("t"), timed(210.0)), (Verdict::Fresh, Some(copy)));
        assert_eq!(table.recent(210.0), [key("t")]);
        assert_eq!(table.answers(&key("t"), timed(211.0)), (Verdict::Python, None));
        assert_eq!(table.answers(&key("other"), timed(100.0)), (Verdict::Python, None));
        assert_eq!(table.answers(&key("t"), ask(Rule::Python, true, 100.0)), (Verdict::Python, None));
        // The old copy, under a permission.
        let verified = Facts { current_at: Some(150.0), ..landed(100.0) };
        table.publish(key("t"), holding(verified), Some(old(true)), None, None);
        assert_eq!(table.answers(&key("t"), timed(211.0)), (Verdict::Old { warn: true }, Some(copy)));
    }

    #[test]
    fn a_retired_table_answers_nothing_whatever_is_published_in_it_later() {
        let table = Table::new();
        table.publish(key("t"), holding(landed(100.0)), None, None, None);
        let standing = ask(Rule::Standing, false, 100.0);
        assert_eq!(table.answers(&key("t"), standing).0, Verdict::Fresh);
        assert!(!table.is_retired());
        table.retire();
        assert!(table.is_retired() && table.is_empty());
        table.publish(key("t"), holding(landed(100.0)), None, None, None);
        assert_eq!(table.answers(&key("t"), standing), (Verdict::Python, None));
    }
}
