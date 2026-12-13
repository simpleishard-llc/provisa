// The kept principals: what each credential was resolved to, and the one read that says whether it
// still holds.
//
// Python resolves a credential in full (provisa/auth/middleware.py) and keeps the result here with
// the access stamps it read before it began, so a write made while it resolved ends the result. A
// request finds it by its `Key`, reads the stamps again (`Planes`), and has it only if none moved.
// Nothing hands out a principal without that read: `Principals::find` gives a `Candidate`, and
// only `Principals::settle` turns one into a `Principal`.

use std::collections::HashMap;
use std::ffi::{CStr, CString};
use std::fmt;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Instant;

use ops_pgexec::libpq::{libpq, Libpq};
use ops_pgexec::{After, Exchange, Failure, RawResult, Session, Statement, Stop, Values};
use ring::digest::{Context, SHA256};

use crate::{AccessStamp, Grants, Principal, Serving, UnixSeconds};

/// What a kept principal is found by: the digest of the credential, the org the host names, the
/// role header and the environment header. Each part is told from the next by its length, and an
/// absent part from an empty one.
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub struct Key([u8; 32]);

impl Key {
    pub fn new(credential: &str, org: Option<&str>, roles: Option<&str>, env: Option<&str>) -> Self {
        let mut digest = Context::new(&SHA256);
        for part in [Some(credential), org, roles, env] {
            let length = part.map_or(u64::MAX, |p| p.len() as u64);
            digest.update(&length.to_le_bytes());
            digest.update(part.unwrap_or_default().as_bytes());
        }
        Self(digest.finish().as_ref().try_into().expect("SHA-256 is 32 bytes"))
    }
}

/// The digest is no secret, but it stands for one: it is not shown.
impl fmt::Debug for Key {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Key(<hidden>)")
    }
}

/// What one read of the control plane says: its access stamps, and its clock.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Reading {
    pub grants: Grants,
    /// A grant's end is judged by the control plane's clock, as Python's queries judge it.
    pub at: UnixSeconds,
}

/// Why the stamps were not read. The request has no verdict here and goes to Python.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Unread {
    Failed(Failure),
    /// A plane has no `access` row, or the answer is not the statement's.
    Malformed,
    /// The connection is running another statement.
    Busy,
}

impl fmt::Display for Unread {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Failed(failure) => write!(f, "the access stamps could not be read: {failure}"),
            Self::Malformed => f.write_str("a control plane holds no access stamp"),
            Self::Busy => f.write_str("the connection is running another statement"),
        }
    }
}

/// The schemas whose access stamps one org's principals rest on, all in one database: the platform
/// plane's, the deployment's own org's (where platform rights are granted) and the org's.
#[derive(Debug)]
pub struct Planes {
    statement: Statement,
}

impl Planes {
    /// None for a schema name PostgreSQL cannot hold.
    pub fn new(platform: &str, home: &str, org: &str) -> Option<Self> {
        let stamp = |schema: &str| {
            let quoted = schema.replace('"', "\"\"");
            format!("(SELECT stamp FROM \"{quoted}\".config_stamp WHERE kind = 'access')")
        };
        let text = format!(
            "SELECT {}, {}, {}, floor(extract(epoch FROM now()))::bigint",
            stamp(platform),
            stamp(home),
            stamp(org)
        );
        let statement = Statement {
            text: CString::new(text).ok()?.into(),
            types: Arc::new([]),
            zone: None,
        };
        Some(Self { statement })
    }

    /// The read on `session`, for a caller that waits for the socket itself. None when the
    /// connection is running another statement.
    pub fn exchange(&self, session: Arc<Session>, stop: Stop) -> Option<Exchange> {
        session
            .begin()
            .then(|| Exchange::new(session, stop, &self.statement, Values::default()))
    }

    /// The read, blocking the calling thread.
    pub fn read(&self, session: Arc<Session>, stop: Stop, until: Option<Instant>) -> (Result<Reading, Unread>, After) {
        match self.exchange(session, stop) {
            None => (Err(Unread::Busy), After::Keep),
            Some(exchange) => {
                let (result, after) = exchange.block(until);
                (
                    result.map_err(Unread::Failed).and_then(|raw| Self::reading(&raw)),
                    after,
                )
            }
        }
    }

    /// What an exchange's result says.
    pub fn reading(raw: &RawResult) -> Result<Reading, Unread> {
        let pq = libpq().map_err(|_| Unread::Malformed)?;
        // SAFETY: the result is alive and its columns are read within its bounds.
        let [platform, home, org, at] = unsafe { row(pq, raw) }.ok_or(Unread::Malformed)?;
        let stamp = |cell: i64| u64::try_from(cell).map_err(|_| Unread::Malformed);
        Ok(Reading {
            grants: Grants {
                platform: stamp(platform)?,
                home: stamp(home)?,
                org: stamp(org)?,
            },
            at,
        })
    }
}

/// The one row of four whole numbers, none of them NULL.
///
/// # Safety
/// `pq` is the libpq that made `raw`.
unsafe fn row(pq: &Libpq, raw: &RawResult) -> Option<[i64; 4]> {
    let result = raw.as_ptr();
    if (pq.ntuples)(result) != 1 || (pq.nfields)(result) != 4 {
        return None;
    }
    let mut cells = [0; 4];
    for (column, cell) in (0..).zip(&mut cells) {
        if (pq.getisnull)(result, 0, column) != 0 {
            return None;
        }
        *cell = CStr::from_ptr((pq.getvalue)(result, 0, column))
            .to_str()
            .ok()?
            .parse()
            .ok()?;
    }
    Some(cells)
}

#[derive(Debug)]
struct Entry {
    principal: Arc<Principal>,
    planes: Arc<Planes>,
}

/// A kept principal before its stamps are read.
#[derive(Clone, Debug)]
pub struct Candidate {
    key: Key,
    entry: Arc<Entry>,
}

impl Candidate {
    pub fn planes(&self) -> &Arc<Planes> {
        &self.entry.planes
    }

    /// The org whose model the request's process must be serving.
    pub fn org_id(&self) -> Option<&str> {
        self.entry.principal.org_id.as_deref()
    }
}

struct Held {
    entry: Arc<Entry>,
    /// The turn it was last found in.
    used: u64,
}

#[derive(Default)]
struct State {
    held: HashMap<Key, Held>,
    turn: u64,
}

/// One worker's kept principals, at most `max` of them: the one found longest ago gives up its
/// place.
pub struct Principals {
    max: usize,
    state: Mutex<State>,
}

impl Principals {
    pub fn new(max: usize) -> Self {
        Self {
            max,
            state: Mutex::default(),
        }
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// What `key` was resolved to, if it is kept: its stamps are read next.
    pub fn find(&self, key: &Key) -> Option<Candidate> {
        let mut state = self.state();
        state.turn += 1;
        let turn = state.turn;
        let held = state.held.get_mut(key)?;
        held.used = turn;
        Some(Candidate {
            key: *key,
            entry: held.entry.clone(),
        })
    }

    /// `candidate` under the stamps just read, for a request in a process serving `serving` whose
    /// clock says `now`; None when anything it rests on moved or it has ended. A moved access
    /// stamp drops every principal that rested on it.
    pub fn settle(
        &self,
        candidate: Candidate,
        reading: Reading,
        serving: Serving,
        now: UnixSeconds,
    ) -> Option<Arc<Principal>> {
        let principal = &candidate.entry.principal;
        let current = AccessStamp {
            grants: reading.grants,
            serving,
        };
        // The later of the two clocks: neither one running behind extends a grant.
        if principal.in_force(current, now.max(reading.at)) {
            return Some(principal.clone());
        }
        let moved = principal.access.grants != reading.grants;
        let mut state = self.state();
        if moved {
            let org = principal.org_id.clone();
            state.held.retain(|_, held| {
                let p = &held.entry.principal;
                let Grants {
                    platform,
                    home,
                    org: own,
                } = p.access.grants;
                platform == reading.grants.platform
                    && home == reading.grants.home
                    && (p.org_id != org || own == reading.grants.org)
            });
        }
        // The one found, unless another request has kept a newer one in its place.
        if state
            .held
            .get(&candidate.key)
            .is_some_and(|held| Arc::ptr_eq(&held.entry, &candidate.entry))
        {
            state.held.remove(&candidate.key);
        }
        None
    }

    /// Keeps what `key` was resolved to. `principal.access.grants` is what `planes` said before
    /// the resolving began.
    pub fn keep(&self, key: Key, principal: Principal, planes: Arc<Planes>) {
        let mut state = self.state();
        state.turn += 1;
        let used = state.turn;
        if state.held.len() >= self.max && !state.held.contains_key(&key) {
            let oldest = state.held.iter().min_by_key(|(_, held)| held.used).map(|(key, _)| *key);
            if let Some(oldest) = oldest {
                state.held.remove(&oldest);
            }
        }
        let entry = Arc::new(Entry {
            principal: Arc::new(principal),
            planes,
        });
        state.held.insert(key, Held { entry, used });
    }

    pub fn len(&self) -> usize {
        self.state().held.len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SERVING: Serving = Serving { rules: 1, model: 3 };
    const GRANTS: Grants = Grants {
        platform: 5,
        home: 6,
        org: 7,
    };
    const READ: Reading = Reading {
        grants: GRANTS,
        at: 100,
    };

    fn key(credential: &str) -> Key {
        Key::new(credential, Some("acme"), None, None)
    }

    fn planes() -> Arc<Planes> {
        Arc::new(Planes::new("public", "org_root", "org_acme").unwrap())
    }

    fn principal(org: &str, grants: Grants, valid_until: Option<UnixSeconds>) -> Principal {
        Principal {
            user_id: "u".into(),
            org_id: Some(org.into()),
            role_id: "analyst".into(),
            session: Arc::new([]),
            access: AccessStamp {
                grants,
                serving: SERVING,
            },
            valid_until,
        }
    }

    fn kept(store: &Principals, name: &str, org: &str, grants: Grants) {
        store.keep(key(name), principal(org, grants, None), planes());
    }

    #[test]
    fn a_principal_is_had_while_nothing_it_rests_on_moves() {
        let store = Principals::new(8);
        kept(&store, "a", "acme", GRANTS);
        let found = store.find(&key("a")).unwrap();
        assert_eq!(&*store.settle(found, READ, SERVING, 100).unwrap().user_id, "u");
        assert!(store.find(&key("b")).is_none());
    }

    #[test]
    fn a_moved_stamp_ends_every_principal_that_rested_on_it() {
        for (moved, left) in [
            (Grants { platform: 9, ..GRANTS }, 0),
            (Grants { home: 9, ..GRANTS }, 0),
            (Grants { org: 9, ..GRANTS }, 1), // the other org's
        ] {
            let store = Principals::new(8);
            kept(&store, "a", "acme", GRANTS);
            kept(&store, "b", "acme", GRANTS);
            kept(&store, "c", "globex", GRANTS);
            let found = store.find(&key("a")).unwrap();
            let reading = Reading { grants: moved, at: 100 };
            assert!(store.settle(found, reading, SERVING, 100).is_none());
            assert_eq!(store.len(), left, "{moved:?}");
        }
    }

    #[test]
    fn a_changed_model_or_configuration_ends_the_one_found() {
        for serving in [Serving { rules: 9, ..SERVING }, Serving { model: 9, ..SERVING }] {
            let store = Principals::new(8);
            kept(&store, "a", "acme", GRANTS);
            kept(&store, "b", "acme", GRANTS);
            let found = store.find(&key("a")).unwrap();
            assert!(store.settle(found, READ, serving, 100).is_none());
            assert_eq!(store.len(), 1);
        }
    }

    #[test]
    fn a_principal_ends_by_whichever_clock_is_later() {
        for (here, there, held) in [(99, 99, true), (100, 99, false), (99, 100, false)] {
            let store = Principals::new(8);
            store.keep(key("a"), principal("acme", GRANTS, Some(100)), planes());
            let found = store.find(&key("a")).unwrap();
            let reading = Reading {
                grants: GRANTS,
                at: there,
            };
            assert_eq!(store.settle(found, reading, SERVING, here).is_some(), held);
        }
    }

    #[test]
    fn a_late_reader_does_not_drop_what_was_kept_since() {
        let store = Principals::new(8);
        kept(&store, "a", "acme", GRANTS);
        let found = store.find(&key("a")).unwrap();
        let newer = Grants { org: 8, ..GRANTS };
        kept(&store, "a", "acme", newer);
        let reading = Reading { grants: newer, at: 100 };
        assert!(store.settle(found, reading, SERVING, 100).is_none());
        assert_eq!(store.len(), 1);
    }

    #[test]
    fn the_one_found_longest_ago_gives_up_its_place() {
        let store = Principals::new(2);
        kept(&store, "a", "acme", GRANTS);
        kept(&store, "b", "acme", GRANTS);
        assert!(store.find(&key("a")).is_some());
        kept(&store, "c", "acme", GRANTS);
        assert!(store.find(&key("a")).is_some() && store.find(&key("b")).is_none());
        assert_eq!(store.len(), 2);
    }

    #[test]
    fn every_part_of_a_key_tells_it_from_another() {
        let parts = |c, o, r, e| Key::new(c, o, r, e);
        let all = [
            parts("t", None, None, None),
            parts("t", Some(""), None, None),
            parts("t", Some("a"), None, None),
            parts("t", None, Some("a"), None),
            parts("t", None, None, Some("a")),
            parts("ta", None, None, None),
        ];
        for (n, one) in all.iter().enumerate() {
            assert!(all[n + 1..].iter().all(|other| one != other), "{n}");
        }
        assert_eq!(parts("t", Some("a"), None, None), all[2]);
        assert_eq!(format!("{:?}", all[0]), "Key(<hidden>)");
    }

    #[test]
    fn a_schema_is_named_by_a_quoted_identifier() {
        let planes = Planes::new("public", "org_root", "org_a\"b").unwrap();
        let text = planes.statement.text.to_str().unwrap();
        assert!(text.contains("\"org_a\"\"b\".config_stamp"), "{text}");
        assert!(Planes::new("a\0b", "", "").is_none());
    }
}
