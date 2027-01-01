// One org's kept reads, found by the name a front gives each request, and the caller the front
// resolved (docs/arch/compiled-operations.md, sections 3 and 8).

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::SystemTime;

use ops_token::SessionValue;
use ops_plans::{Digest, Epochs, Kept, KeptPlans, Key, Miss, Registry, Room, Stage};

use crate::core::why::Why;

/// The most documents with bound values held at a time. Past it they are learned again.
const MAX_DOCUMENTS: usize = 4096;

/// Who a request is served for, as its front resolved them: the org it acts in, the user its
/// records name, and the role its plan was kept for.
pub struct Caller<S> {
    pub org: Arc<Org<S>>,
    pub user_id: Arc<str>,
    pub role: Arc<str>,
    /// The session variables the request binds for them.
    pub session: Arc<[(Box<str>, SessionValue)]>,
}

/// How a request names its kept read. A front computes each part from the request it reads.
pub trait Named {
    /// The surface the read is of: the same text is another plan on another.
    fn stage(&self) -> Stage;
    /// The document without the values written in it: texts that differ only in them are one
    /// document, whose plan binds each, or holds it in its shape.
    fn document(&self) -> Digest;
    /// Each value of the request by its text, or by its kind when it is one of `bound`, which the
    /// plan binds. None when one of `bound` is a value the binder does not take.
    fn shape(&self, bound: &[Box<str>]) -> Option<Digest>;
    /// The domains the request narrows its wildcards to (REQ-2253); none by default.
    fn domains(&self) -> Digest {
        [0; 32]
    }
}

/// What a front keeps for a read.
pub trait Servable {
    /// Whether the response cache answers it: each value is another answer, kept apart.
    fn cached(&self) -> bool;
    /// Whether it can no longer be served: a source it runs on was opened again, or closed.
    fn closed(&self) -> bool;
}

/// How the reads of one document are kept.
#[derive(Clone)]
enum Document {
    /// Among the plans, which bind these of its values.
    Run(Arc<[Box<str>]>),
    /// Among the cached.
    Cached,
}

/// What one org's reads are served from: its kept plans, and how each document's are kept.
pub struct Org<S> {
    pub id: Arc<str>,
    pub plans: Registry<Epochs, Kept<S>>,
    /// The reads answered by the response cache. Each value is another answer and so another of
    /// these: apart, they take no room from the plans.
    pub cached: Registry<Epochs, Kept<S>>,
    documents: Mutex<HashMap<(Stage, Digest), Document>>,
}

pub(crate) fn locked<T>(held: &Mutex<T>) -> MutexGuard<'_, T> {
    held.lock().unwrap_or_else(PoisonError::into_inner)
}

impl<S: Servable + Send + Sync> Org<S> {
    pub fn new(id: Arc<str>, room: Room) -> Self {
        Self { id, plans: Registry::new(room), cached: Registry::new(room), documents: Mutex::default() }
    }

    /// The plan `named` names for `role`, when one is kept.
    pub fn find(&self, named: &impl Named, role: &str) -> Option<Arc<Kept<S>>> {
        self.look(named, role).ok()
    }

    /// As `find`, or why there is none.
    pub fn look(&self, named: &impl Named, role: &str) -> Result<Arc<Kept<S>>, Why> {
        let document = (named.stage(), named.document());
        let how = locked(&self.documents).get(&document).ok_or(Why::NotKept)?.clone();
        let (among, bound) = match &how {
            Document::Run(bound) => (&self.plans, &**bound),
            Document::Cached => (&self.cached, &[][..]),
        };
        let shape = named.shape(bound).ok_or(Why::Value)?;
        among.find(&key(named, document.1, shape, role), SystemTime::now()).map_err(|miss| match miss {
            Miss::Absent => Why::NotKept,
            Miss::Ended | Miss::Closed => Why::Ended,
        })
    }

    /// Whether `named` has a plan here that can be served.
    pub fn holds(&self, named: &impl Named, role: &str) -> bool {
        self.find(named, role).is_some_and(|plan| !plan.served.closed())
    }

    /// Keeps `plan` for `named`, whose values `bound` the plan binds: none for a cached answer.
    /// False when it is not kept.
    pub fn keep(&self, named: &impl Named, role: &str, bound: Vec<Box<str>>, plan: Kept<S>) -> bool {
        let document = (named.stage(), named.document());
        let (among, how) = match plan.served.cached() {
            false => (&self.plans, Document::Run(bound.into())),
            true => (&self.cached, Document::Cached),
        };
        let names = if let Document::Run(names) = &how { &**names } else { &[] };
        let Some(shape) = named.shape(names) else { return false };
        if !among.keep(key(named, document.1, shape, role), plan) {
            return false;
        }
        let mut held = locked(&self.documents);
        if held.len() >= MAX_DOCUMENTS {
            held.clear();
        }
        held.insert(document, how);
        true
    }

    /// The versions in force from now on; a plan of any other is gone.
    pub fn publish(&self, epochs: &Epochs) {
        self.plans.publish(epochs.clone());
        self.cached.publish(epochs.clone());
    }

    /// Ends the plans run on `sources`. A read the response cache answers runs on none.
    pub fn end_sources(&self, sources: &[String]) {
        self.plans.end_sources(sources);
    }

    /// Ends the plans that read one of `tables`, those the response cache answers among them.
    pub fn end_tables(&self, tables: &[i64]) {
        self.plans.end_tables(tables);
        self.cached.end_tables(tables);
    }

    /// How many reads are kept.
    pub fn len(&self) -> usize {
        self.plans.len() + self.cached.len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

fn key(named: &impl Named, query: Digest, shape: Digest, role: &str) -> Key {
    let none = [0; 32];
    Key { stage: named.stage(), query, shape, role: role.into(), entitlement: none, domains: named.domains() }
}
