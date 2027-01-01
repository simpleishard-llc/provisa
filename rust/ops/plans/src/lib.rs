// REQ-2404: the kept-plan registry's interface (docs/arch/compiled-operations.md, "Kept plans").
//
// One registry per org runtime (an org and environment's store), as the compiled query cache is
// today, so a key never names an org: a lookup cannot cross one. A kept plan is the same for every
// caller of its role; what differs by caller (session values, user, stamp) is never in it.

use std::sync::Arc;
use std::time::SystemTime;

#[cfg(feature = "python")]
pub mod python;

mod digest;
mod registry;

pub use digest::Digester;
pub use registry::{Answer, Claim, Flight, Registry, Room, Ticket};

/// A SHA-256. Computed by the caller over the exact bytes the plan is a function of.
pub type Digest = [u8; 32];

/// Which statement a key is of: the same text is a different plan on two surfaces, and at two
/// stages of one.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Stage {
    GraphQl,
    Sql,
    Cypher,
    Sparql,
    Rest,
    JsonApi,
    OData,
    Grpc,
    /// A Cypher text a Bolt RUN names: its rows are records, not a document.
    Bolt,
    /// A GraphQL text parsed and validated, whatever its variables.
    GraphQlDocument,
    /// The GraphQL text REST, JSON:API, OData and gRPC write from a request.
    GeneratedGraphQl,
    /// A statement a surface compiled, governed.
    Compiled,
    /// A role's governance context.
    Governance,
    /// A request's response-cache keys (REQ-1897).
    SqlPreKey,
    CompiledPreKey,
    /// A decision kept beside one governed plan: its lowering, its route, its engine form.
    Decision,
}

impl Stage {
    pub fn named(name: &str) -> Option<Self> {
        Some(match name {
            "graphql" => Self::GraphQl,
            "sql" => Self::Sql,
            "cypher" => Self::Cypher,
            "sparql" => Self::Sparql,
            "rest" => Self::Rest,
            "jsonapi" => Self::JsonApi,
            "odata" => Self::OData,
            "grpc" => Self::Grpc,
            "bolt" => Self::Bolt,
            "graphql_document" => Self::GraphQlDocument,
            "generated-graphql" => Self::GeneratedGraphQl,
            "compiled" => Self::Compiled,
            "governance" => Self::Governance,
            "prekey:sql" => Self::SqlPreKey,
            "prekey:compiled" => Self::CompiledPreKey,
            "decision" => Self::Decision,
            _ => return None,
        })
    }
}

/// The model a plan was made from: `schema_boot_id` and `schema_version`.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct ModelVersion {
    pub boot: Arc<str>,
    pub schema: u64,
}

/// What a kept plan is found by.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Key {
    pub stage: Stage,
    /// The statement's text and operation name.
    pub query: Digest,
    /// The values the plan was compiled for: every variable the compiler read, by name and value,
    /// and by name alone for one it only binds. Zero for a statement with none.
    pub shape: Digest,
    pub role: Arc<str>,
    /// The caller's column-mask set (REQ-2219); zero when the role has none.
    pub entitlement: Digest,
    /// The domains the caller selected (REQ-2253); zero when every domain is.
    pub domains: Digest,
}

/// Every version, besides the key, a kept plan's decisions were made under: one number per thing
/// that can move one without the model moving. Python publishes the set in force as one snapshot
/// each time any moves; a plan is served only while its own equals it in every field.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Epochs {
    pub model: ModelVersion,
    /// The settings governance reads: the default row limit, the high-security switch.
    pub governance: u64,
    /// Which tables a replica serves.
    pub replicas: u64,
    /// The hot tier's tables and rows.
    pub hot: u64,
    /// The materialized views and their freshness.
    pub views: u64,
    /// The sources attached, their residency and credentials.
    pub sources: u64,
    /// The federation engine in use.
    pub engine: u64,
}

/// Where a kept plan's statement runs. Only a plan on one PostgreSQL source's own connection is
/// served here; every other route is Python's and has no kept entry.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Destination {
    pub source_id: Arc<str>,
    /// The connection identity the pool is opened with: two sign-ins of one source never share a
    /// connection.
    pub pool: Arc<str>,
}

/// One kept plan. `S` is what the composing adapter runs: for HTTP GraphQL each root field's
/// statement, binder, result shape, encoder plan and audit constant. It is immutable and shared by
/// every request that finds it.
#[derive(Debug)]
pub struct Kept<S> {
    pub epochs: Arc<Epochs>,
    /// The first instant a decision made by the clock may change (a load window opening or
    /// closing, a replica's freshness bound): not served from then on. None when none is.
    pub valid_until: Option<SystemTime>,
    pub destination: Destination,
    /// The registered tables and views it reads: a change of the rows held hot of one for every
    /// read ends it (REQ-2404).
    pub tables: Arc<[i64]>,
    /// The role's own statement limit (`max_query_time_ms`), when it has one.
    pub role_limit_ms: Option<u64>,
    pub served: S,
    /// What this costs the store's memory bound.
    pub bytes: usize,
}

impl<S> Kept<S> {
    /// Whether every decision this plan holds is the one that would be made at `now`.
    pub fn in_force(&self, current: &Epochs, now: SystemTime) -> bool {
        *self.epochs == *current && self.valid_until.is_none_or(|end| now < end)
    }
}

/// Why a lookup gave no plan. Each sends the request to Python; they differ only in a count.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Miss {
    /// No plan under this key, which Python may be about to keep.
    Absent,
    /// One was kept, and a version or the clock moved since: it is dropped.
    Ended,
    /// The model is being rebuilt, so nothing is served from or added to the registry.
    Closed,
}

/// The one implementation of keeping and finding plans, shared by every surface.
pub trait KeptPlans<S>: Send + Sync {
    /// The plan under `key`, when it is in force under the versions last published.
    fn find(&self, key: &Key, now: SystemTime) -> Result<Arc<Kept<S>>, Miss>;

    /// Keeps `plan`. False, and nothing is kept, when its epochs are not those in force: the model
    /// moved while it was being made.
    fn keep(&self, key: Key, plan: Kept<S>) -> bool;

    /// The versions in force from now on. Plans of any other are dropped.
    fn publish(&self, epochs: Epochs);

    /// Serves and keeps nothing until the next `publish`: a rebuild has begun.
    fn close(&self);
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    fn epochs() -> Epochs {
        Epochs {
            model: ModelVersion {
                boot: "b".into(),
                schema: 1,
            },
            governance: 1,
            replicas: 1,
            hot: 1,
            views: 1,
            sources: 1,
            engine: 1,
        }
    }

    fn kept(valid_until: Option<SystemTime>) -> Kept<()> {
        Kept {
            epochs: Arc::new(epochs()),
            valid_until,
            destination: Destination {
                source_id: "s".into(),
                pool: "s".into(),
            },
            tables: [].into(),
            role_limit_ms: None,
            served: (),
            bytes: 0,
        }
    }

    #[test]
    fn a_kept_plan_ends_with_each_version() {
        let now = SystemTime::UNIX_EPOCH;
        assert!(kept(None).in_force(&epochs(), now));
        let moved = [
            Epochs {
                model: ModelVersion {
                    boot: "c".into(),
                    schema: 1,
                },
                ..epochs()
            },
            Epochs {
                model: ModelVersion {
                    boot: "b".into(),
                    schema: 2,
                },
                ..epochs()
            },
            Epochs {
                governance: 2,
                ..epochs()
            },
            Epochs {
                replicas: 2,
                ..epochs()
            },
            Epochs { hot: 2, ..epochs() },
            Epochs { views: 2, ..epochs() },
            Epochs { sources: 2, ..epochs() },
            Epochs { engine: 2, ..epochs() },
        ];
        for current in &moved {
            assert!(!kept(None).in_force(current, now), "{current:?}");
        }
    }

    #[test]
    fn a_kept_plan_ends_at_its_instant() {
        let end = SystemTime::UNIX_EPOCH + Duration::from_secs(5);
        let plan = kept(Some(end));
        assert!(plan.in_force(&epochs(), end - Duration::from_nanos(1)));
        assert!(!plan.in_force(&epochs(), end));
    }

    #[test]
    fn each_part_of_a_key_tells_two_plans_apart() {
        let key = Key {
            stage: Stage::GraphQl,
            query: [0; 32],
            shape: [0; 32],
            role: "a".into(),
            entitlement: [0; 32],
            domains: [0; 32],
        };
        for other in [
            Key {
                stage: Stage::Sql,
                ..key.clone()
            },
            Key {
                query: [1; 32],
                ..key.clone()
            },
            Key {
                shape: [1; 32],
                ..key.clone()
            },
            Key {
                role: "b".into(),
                ..key.clone()
            },
            Key {
                entitlement: [1; 32],
                ..key.clone()
            },
            Key {
                domains: [1; 32],
                ..key.clone()
            },
        ] {
            assert_ne!(key, other);
        }
    }
}
