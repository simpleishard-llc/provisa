// REQ-2404: the compiled listener (docs/arch/compiled-operations.md, section 7).
//
// It takes the listening sockets of one worker process and runs them on one event-loop thread that
// never takes the GIL. A kept `POST /data/graphql` is answered here, by the HTTP GraphQL adapter
// (rust/ops/http_graphql). Python stays the server of every other request: it goes to Python as
// the bytes that were read, over a socket pair made for that client connection, whose other end
// uvicorn's own protocol serves with the client's address as its peer, and Python's answer comes
// back the same way. Of those requests and answers only where each one ends is read, so nothing
// can be answered differently.

#[cfg(unix)]
mod connection;
#[cfg(unix)]
mod relay;
#[cfg(unix)]
mod reply;
#[cfg(unix)]
mod sent;
#[cfg(unix)]
mod server;
#[cfg(unix)]
mod tls;

#[cfg(unix)]
pub use sent::Sent;
#[cfg(unix)]
pub use server::{Arrival, Listener, News};
#[cfg(unix)]
pub use tls::Certificate;

#[cfg(feature = "python")]
pub mod python;
