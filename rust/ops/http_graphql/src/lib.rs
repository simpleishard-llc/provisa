// REQ-2404: the HTTP GraphQL adapter (docs/arch/compiled-operations.md, sections 7 and 8).
//
// What does not depend on GraphQL, SQL, Cypher or HTTP is one core (core/), which each front uses:
// GraphQL over HTTP (answer.rs) is the first, SQL over HTTP (sql.rs) the second, and Cypher over
// HTTP the third: SQL's, with a document and an encoder of its own (json_encoder's graph.rs).
//
// It answers a `POST` to `/data/graphql`, `/data/sql` or `/data/cypher`, a SPARQL query (sparql.rs) or a `GET` of a
// REST table (rest.rs), a JSON:API resource or an OData entity set (whole.rs) whose plan is kept, on the listener's thread, without the GIL:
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
pub mod bolt;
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
pub mod lent;
#[cfg(unix)]
mod rest;
#[cfg(unix)]
mod whole;
#[cfg(unix)]
mod sending;
#[cfg(unix)]
mod sparql;
#[cfg(unix)]
mod sql;
#[cfg(unix)]
mod stats;
#[cfg(unix)]
mod written;
// Python's own path counts in it too, wherever it runs.
pub mod rate;
// Python keeps it wherever it runs.
pub mod sessions;

#[cfg(unix)]
pub use answer::{Answer, Outcome};
#[cfg(unix)]
pub use crate::core::{
    param, Answering, Call, Cancel, Client, Connection, Connections, Encoder, Fault, FileStatements, Hold, Judges, Part, Pending,
    PgStatements, Ready, Recorder, Replica, RowEncoder, RowLimit, RowWriting, Rows, Run, Said, Short, Started, Statements, Stop,
    Stopped, Taken, Teller, Texts, Thrown, Untold, Unwritten, Why, Writing,
};
#[cfg(unix)]
pub use front::{
    Adapter, Answers, Cached, CachedTimes, Encoded, Field, Front, Live, LogLine, Org, Piece, Rate, Reads, RunSeen, Secured, Seen, Served,
    Statement, Tracer, Written, RATE_WINDOW_S,
};
#[cfg(unix)]
pub use stats::{FieldStats, StatsPiece};
#[cfg(unix)]
pub use http::{next, Ask, Next, Surface, FAILURE_HEADER};

#[cfg(feature = "python")]
pub mod python;
