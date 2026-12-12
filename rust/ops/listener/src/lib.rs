// REQ-2404: the compiled listener (docs/arch/compiled-operations.md, section 7).
//
// It takes the listening sockets of one worker process and runs them on one event-loop thread that
// never takes the GIL. Python stays the server: what a client sends goes to it as the bytes that
// were read, over a socket pair made for that client connection, whose other end uvicorn's own
// protocol serves with the client's address as its peer. What Python writes goes back the same way.
// Nothing is parsed, so nothing can be answered differently. `desk::whose` is the one place the
// HTTP GraphQL adapter will answer a request itself.

#[cfg(unix)]
mod connection;
#[cfg(unix)]
pub mod desk;
#[cfg(unix)]
mod relay;
#[cfg(unix)]
mod server;
#[cfg(unix)]
mod tls;

#[cfg(unix)]
pub use server::{Arrival, Listener, News};
#[cfg(unix)]
pub use tls::Certificate;

#[cfg(feature = "python")]
pub mod python;
