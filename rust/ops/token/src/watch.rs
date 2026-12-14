// What this worker last read of the access stamps, and for how long that may be used.
//
// A watcher (provisa/auth/access_watch.py) reads the stamps every second and records them here, so a
// request asks memory and not the control plane. A read is used for less than `BOUND` from the
// instant it STARTED: a write it did not see was saved after that instant, so the write holds for
// every request from `BOUND` after it was saved, whether the watcher runs, hangs or cannot reach
// the control plane.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant, SystemTime};

use crate::{Grants, Planes, Reading, UnixSeconds};

/// How soon a changed grant, membership, account or token holds for every new request.
pub const BOUND: Duration = Duration::from_secs(5);
/// A schema no request rested on for this long is not read any more.
const ASKED: Duration = Duration::from_secs(60);

/// An instant by both clocks: the one that only runs forward stops while the machine is suspended.
#[derive(Clone, Copy, Debug)]
pub struct Moment {
    pub running: Instant,
    pub wall: SystemTime,
}

impl Moment {
    pub fn now() -> Self {
        Self {
            running: Instant::now(),
            wall: SystemTime::now(),
        }
    }

    /// The time since `earlier`, by whichever clock says more.
    fn since(&self, earlier: &Self) -> Duration {
        let running = self.running.saturating_duration_since(earlier.running);
        // A wall clock set back says nothing.
        self.wall
            .duration_since(earlier.wall)
            .map_or(running, |wall| wall.max(running))
    }
}

#[derive(Debug)]
struct Seen {
    stamp: u64,
    /// The control plane's clock then.
    at: UnixSeconds,
    /// When the read started.
    began: Moment,
}

#[derive(Debug)]
struct Watched {
    asked: Instant,
    seen: Option<Seen>,
}

/// The access stamp of each schema this worker's requests rest on.
#[derive(Debug, Default)]
pub struct Watch {
    schemas: Mutex<HashMap<Arc<str>, Watched>>,
}

impl Watch {
    fn schemas(&self) -> MutexGuard<'_, HashMap<Arc<str>, Watched>> {
        self.schemas.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The stamps of `planes` for a request at `now`; None when one of them was not read in time,
    /// and the request is to read them itself. Being asked is what keeps a schema watched.
    pub fn current(&self, planes: &Planes, now: Moment) -> Option<Reading> {
        let mut schemas = self.schemas();
        let mut read = |schema: &Arc<str>| {
            let Some(watched) = schemas.get_mut(schema) else {
                schemas.insert(
                    schema.clone(),
                    Watched {
                        asked: now.running,
                        seen: None,
                    },
                );
                return None;
            };
            watched.asked = watched.asked.max(now.running);
            let seen = watched.seen.as_ref()?;
            let age = now.since(&seen.began);
            // Rounded up: what ends by the control plane's clock ends no later by this one.
            let at = seen.at + i64::try_from(age.as_secs()).ok()? + 1;
            (age < BOUND).then_some((seen.stamp, at))
        };
        let [platform, home, org] = planes.schemas().each_ref().map(&mut read);
        let (platform, home, org) = (platform?, home?, org?);
        Some(Reading {
            grants: Grants {
                platform: platform.0,
                home: home.0,
                org: org.0,
            },
            at: platform.1.max(home.1).max(org.1),
        })
    }

    /// `schema`'s stamp as a read that started at `began` gave it, `at` the control plane's clock.
    /// A read that started before the one recorded changes nothing, and a schema no request
    /// rests on is not recorded.
    pub fn saw(&self, schema: &str, stamp: u64, at: UnixSeconds, began: Moment) {
        if let Some(watched) = self.schemas().get_mut(schema) {
            if watched
                .seen
                .as_ref()
                .is_none_or(|seen| seen.began.running <= began.running)
            {
                watched.seen = Some(Seen { stamp, at, began });
            }
        }
    }

    /// `reading`, a request's own read of `planes`.
    pub fn read(&self, planes: &Planes, reading: Reading, began: Moment) {
        let Grants { platform, home, org } = reading.grants;
        for (schema, stamp) in planes.schemas().iter().zip([platform, home, org]) {
            self.saw(schema, stamp, reading.at, began);
        }
    }

    /// The schemas to read now: those a request rested on lately. The others are let go.
    pub fn watched(&self, now: Moment) -> Vec<Arc<str>> {
        let mut schemas = self.schemas();
        schemas.retain(|_, watched| now.running.saturating_duration_since(watched.asked) < ASKED);
        schemas.keys().cloned().collect()
    }

    /// `schema` is gone from the control plane.
    pub fn forget(&self, schema: &str) {
        self.schemas().remove(schema);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const GRANTS: Grants = Grants {
        platform: 5,
        home: 6,
        org: 7,
    };

    fn planes(org: &str) -> Planes {
        Planes::new("public", "org_root", org).unwrap()
    }

    fn after(start: Moment, millis: u64) -> Moment {
        let by = Duration::from_millis(millis);
        Moment {
            running: start.running + by,
            wall: start.wall + by,
        }
    }

    /// A watch that read `GRANTS` for acme, asked at `start`, the read starting then.
    fn read(start: Moment) -> Watch {
        let watch = Watch::default();
        assert_eq!(watch.current(&planes("org_acme"), start), None);
        watch.read(
            &planes("org_acme"),
            Reading {
                grants: GRANTS,
                at: 100,
            },
            start,
        );
        watch
    }

    #[test]
    fn a_read_serves_until_the_bound_and_no_longer() {
        let start = Moment::now();
        let watch = read(start);
        let grants = |at| watch.current(&planes("org_acme"), after(start, at)).map(|r| r.grants);
        assert_eq!(grants(0), Some(GRANTS));
        assert_eq!(grants(4_999), Some(GRANTS));
        assert_eq!(grants(5_000), None);
        assert_eq!(grants(60_000), None);
    }

    #[test]
    fn time_the_machine_was_suspended_counts() {
        let start = Moment::now();
        let watch = read(start);
        let woken = Moment {
            running: start.running,
            wall: start.wall + BOUND,
        };
        assert_eq!(watch.current(&planes("org_acme"), woken), None);
        let set_back = Moment {
            running: start.running,
            wall: start.wall - BOUND,
        };
        assert!(watch.current(&planes("org_acme"), set_back).is_some());
    }

    #[test]
    fn every_plane_is_read_in_time_or_there_is_no_answer() {
        let start = Moment::now();
        let watch = read(start);
        let later = after(start, 5_000);
        watch.saw("public", 8, 105, later);
        watch.saw("org_root", 6, 105, later);
        assert_eq!(watch.current(&planes("org_acme"), later), None);
        watch.saw("org_acme", 7, 105, later);
        let now = watch.current(&planes("org_acme"), later).unwrap();
        assert_eq!(now.grants, Grants { platform: 8, ..GRANTS });
        assert_eq!(watch.current(&planes("org_globex"), later), None);
    }

    #[test]
    fn a_read_that_started_earlier_changes_nothing() {
        let start = Moment::now();
        let watch = read(after(start, 1_000));
        watch.saw("public", 1, 100, start);
        let now = watch.current(&planes("org_acme"), after(start, 1_000)).unwrap();
        assert_eq!(now.grants, GRANTS);
        assert_eq!(
            watch
                .current(&planes("org_acme"), after(start, 5_999))
                .map(|r| r.grants),
            Some(GRANTS)
        );
    }

    #[test]
    fn the_control_planes_clock_is_never_told_behind() {
        let start = Moment::now();
        let watch = read(start);
        let at = |millis| watch.current(&planes("org_acme"), after(start, millis)).unwrap().at;
        assert_eq!((at(0), at(999), at(1_000), at(4_999)), (101, 101, 102, 105));
    }

    #[test]
    fn a_schema_is_watched_while_requests_rest_on_it() {
        let start = Moment::now();
        let watch = read(start);
        let names = |at| {
            let mut names = watch.watched(after(start, at));
            names.sort();
            names.iter().map(|name| name.to_string()).collect::<Vec<_>>()
        };
        assert_eq!(names(59_999), ["org_acme", "org_root", "public"]);
        watch.current(&planes("org_globex"), after(start, 59_999));
        assert_eq!(names(60_000), ["org_globex", "org_root", "public"]);
        watch.forget("org_globex");
        assert_eq!(names(60_000), ["org_root", "public"]);
        watch.saw("org_globex", 1, 100, start); // a read that was under way when it was let go
        assert_eq!(names(60_000), ["org_root", "public"]);
    }
}
