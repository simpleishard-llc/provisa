// REQ-2404: the HTTP GraphQL adapter (docs/arch/compiled-operations.md, sections 7 and 8).
//
// What does not depend on GraphQL or HTTP is one core (core/), which each front uses: GraphQL over
// HTTP is the first.
//
// It answers a `POST /data/graphql` whose plan is kept, on the listener's thread, without the GIL:
// the principal (ops_token), the plan (ops_plans), each root field's values (ops_bind), its
// statement (ops_pgexec), its rows as JSON (json_encoder) and its audit records (ops_audit). A read
// that opted into the response cache is answered by the answer kept there (ops_redis). It
// makes no decision of its own: whatever it cannot say is Python's, which is given the request as
// the client sent it.
//
// Python publishes what it serves with as one immutable `Front`, swapped whole.

#[cfg(unix)]
mod answer;
#[cfg(unix)]
pub mod core;
#[cfg(unix)]
mod front;
#[cfg(unix)]
mod hit;
#[cfg(unix)]
mod http;
#[cfg(unix)]
mod json;
#[cfg(unix)]
mod sending;
#[cfg(unix)]
mod written;
// Python's own path counts in it too, wherever it runs.
pub mod rate;

#[cfg(unix)]
pub use answer::{Answer, Outcome};
#[cfg(unix)]
pub use crate::core::{
    Cancel, Client, Connection, Connections, Encoder, Fault, Judges, Part, Pending, Recorder, Replica, Run, Said, Started, Statements,
    Thrown, Unwritten, Writing,
};
#[cfg(unix)]
pub use front::{
    Adapter, Cached, CachedTimes, Field, Front, LogLine, Org, Rate, Reads, Secured, Seen, Served, Tracer,
    ValuedHeaders, RATE_WINDOW_S,
};
#[cfg(unix)]
pub use http::{next, Ask, Next, FAILURE_HEADER};

#[cfg(feature = "python")]
pub mod python;
