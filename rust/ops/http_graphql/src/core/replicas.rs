// The replicas a kept statement reads. Each request judges them by the facts this worker holds of
// them, before anything runs (docs/arch/compiled-operations.md, "Replica facts"): a fresh copy
// answers it, and so does an old one that may be served, with the warning that the last
// refresh failed when it did: the facts remember that it was read, and the worker's background
// reader asks for its refresh after. Anything else is Python's. No verdict is kept with the plan.

use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use ops_audit::Replica as ReadFrom;
use ops_freshness::{Copied, Read, Rule, Verdict};

/// The replica facts of one org environment, as a request without Python asks them.
pub trait Judges: Send + Sync {
    /// `ops_freshness::Table::answers`.
    fn answers(&self, key: &[String], ask: Read<'_>) -> (Verdict, Option<Copied>);
    /// Whether nobody re-reads their records any more: Python is to keep the read again.
    fn retired(&self) -> bool;
}

/// One replica a kept statement reads, and how its reader's tolerance of age applies to it.
#[derive(Clone)]
pub struct Replica {
    pub facts: Arc<dyn Judges>,
    pub key: Arc<Vec<String>>,
    pub rule: Rule,
    pub protected: bool,
    /// The identity of the store the statement reads.
    pub store: Box<str>,
    /// The warning of an answer read from its old copy after its refresh failed, as
    /// `extensions.warnings` holds it: the text around each place that says as of when that copy
    /// is current.
    pub warning: Arc<[Box<str>]>,
}

/// What a request's statement is answered from.
#[derive(Debug, Default)]
pub struct Judged {
    /// For its audit record.
    pub read: Vec<ReadFrom>,
    /// What its answer must warn of.
    pub warnings: Vec<Arc<str>>,
}

/// What a read at `now` of `replicas` is answered from. None: Python decides it.
pub fn judged(replicas: &[Replica], now: SystemTime) -> Option<Judged> {
    let mut judged = Judged::default();
    if replicas.is_empty() {
        return Some(judged);
    }
    let now = now.duration_since(UNIX_EPOCH).ok()?.as_secs_f64();
    for replica in replicas {
        let Replica { facts, key, rule, protected, store, warning } = replica;
        let (verdict, copied) = facts.answers(key, Read { rule: *rule, protected: *protected, store, now });
        let (past, copied) = match verdict {
            Verdict::Python => return None,
            Verdict::Fresh => (false, copied?),
            Verdict::Old { warn } => (warn, copied?),
        };
        judged.read.push(ReadFrom { key: key.clone(), built_us: micros(copied.completed_at), past });
        if past {
            judged.warnings.push(warning.join(&*iso(micros(copied.current_at))).into());
        }
    }
    Some(judged)
}

/// `at`, in seconds since 1970, in the microseconds the record it came from holds it in: a double
/// keeps them apart until 2106 and long after.
fn micros(at: f64) -> i64 {
    (at * 1e6).round() as i64
}

/// The UTC instant `us` microseconds after 1970, as Python's `datetime.isoformat` writes it: no
/// fraction when it has none.
fn iso(us: i64) -> String {
    let (seconds, fraction) = (us.div_euclid(1_000_000) as u64, us.rem_euclid(1_000_000));
    let (days, clock) = (seconds / 86_400, seconds % 86_400);
    let (year, month, day) = civil(days);
    let fraction = if fraction == 0 { String::new() } else { format!(".{fraction:06}") };
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}{fraction}+00:00",
        clock / 3600,
        clock / 60 % 60,
        clock % 60
    )
}

/// The year, month and day `days` after 1970 began (Howard Hinnant's algorithm, by years that
/// begin in March).
pub fn civil(days: u64) -> (u64, u64, u64) {
    let z = days + 719_468;
    let (era, of_era) = (z / 146_097, z % 146_097);
    let year_of_era = (of_era - of_era / 1460 + of_era / 36_524 - of_era / 146_096) / 365;
    let day_of_year = of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let m = (5 * day_of_year + 2) / 153;
    let month = (m + 2) % 12 + 1;
    (year_of_era + era * 400 + u64::from(month <= 2), month, day_of_year - (153 * m + 2) / 5 + 1)
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use ops_freshness::{Entry, Facts, Old, Table};

    use super::*;

    struct Held(Table<()>);

    impl Judges for Held {
        fn answers(&self, key: &[String], ask: Read<'_>) -> (Verdict, Option<Copied>) {
            self.0.answers(key, ask)
        }

        fn retired(&self) -> bool {
            self.0.is_retired()
        }
    }

    /// An instant in December 2026, on the second.
    const BUILT: f64 = 1_798_000_000.0;

    fn at(after: f64) -> SystemTime {
        UNIX_EPOCH + Duration::from_secs_f64(BUILT + after)
    }

    fn replica(table: &Arc<Held>, name: &str, rule: Rule) -> Replica {
        Replica {
            facts: table.clone(),
            key: Arc::new(vec!["src".into(), "public".into(), name.into()]),
            rule,
            protected: false,
            store: "here".into(),
            warning: [format!(r#"{{"{name}":""#).into(), r#"","as of ":""#.into(), r#""}"#.into()].into(),
        }
    }

    fn publish(table: &Held, name: &str, built: f64, failed: bool, old: Option<Old>) {
        let key = vec!["src".to_owned(), "public".into(), name.into()];
        let facts = Facts {
            completed_at: Some(built),
            current_at: Some(built + 0.000_123),
            built_store: Some("here".into()),
            fits: true,
            failed,
            pending: false,
        };
        table.0.publish(key.clone(), Entry { facts, read_at: 0.0, record: () }, old, None, None);
    }

    #[test]
    fn each_request_is_judged_by_what_the_facts_say_at_that_moment() {
        let table = Arc::new(Held(Table::new()));
        publish(&table, "timed", BUILT, false, None);
        publish(&table, "standing", BUILT, false, None);
        let read = [replica(&table, "timed", Rule::Timed(60.0)), replica(&table, "standing", Rule::Standing)];
        let built = |judged: Judged| judged.read.iter().map(|r| r.built_us).collect::<Vec<_>>();
        let first = BUILT as i64 * 1_000_000;
        assert_eq!(built(judged(&read, at(60.0)).unwrap()), [first, first]);
        // With nothing published since, as when the control plane is down: the one no age makes
        // stale goes on, and the timed one is Python's once its time is up.
        assert!(judged(&read, at(61.0)).is_none());
        assert!(judged(&read[1..], at(61.0)).is_some());
        // Refreshed: the same kept read, of the new copy.
        publish(&table, "timed", BUILT + 61.5, false, None);
        assert_eq!(built(judged(&read, at(62.0)).unwrap()), [first + 61_500_000, first]);
        // Of no facts, or a clock before 1970: Python's.
        assert!(judged(&[replica(&table, "other", Rule::Standing)], at(0.0)).is_none());
        assert!(judged(&read, UNIX_EPOCH - Duration::from_secs(1)).is_none());
        assert!(judged(&[], UNIX_EPOCH - Duration::from_secs(1)).is_some());
    }

    #[test]
    fn an_old_copy_is_served_under_its_permission_and_says_so_only_when_its_refresh_failed() {
        let table = Arc::new(Held(Table::new()));
        let read = [replica(&table, "t", Rule::Timed(1.0))];
        for warn in [false, true] {
            publish(&table, "t", BUILT, warn, Some(Old { warn }));
            let given = judged(&read, at(10.1)).unwrap();
            assert_eq!(given.read[0].past, warn);
            let said: &[&str] = &[
                r#"{"t":"2026-12-23T04:26:40.000123+00:00","as of ":"2026-12-23T04:26:40.000123+00:00"}"#,
            ];
            assert_eq!(given.warnings.iter().map(|w| &**w).collect::<Vec<_>>(), if warn { said } else { &[] });
            assert_eq!(table.0.take_past().len(), 1);
            // Published again with none: Python's.
            publish(&table, "t", BUILT, warn, None);
            assert!(judged(&read, at(10.2)).is_none());
        }
    }

    #[test]
    fn the_time_is_written_as_python_writes_it() {
        for (us, text) in [
            (0, "1970-01-01T00:00:00+00:00"),
            (1, "1970-01-01T00:00:00.000001+00:00"),
            (1_709_210_096_500_000, "2024-02-29T12:34:56.500000+00:00"),
            (1_798_761_599_999_999, "2026-12-31T23:59:59.999999+00:00"),
        ] {
            assert_eq!(iso(us), text);
            assert_eq!(micros(us as f64 / 1e6), us);
        }
    }
}
