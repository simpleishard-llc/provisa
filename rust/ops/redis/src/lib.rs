// REQ-2404: what the compiled path reads of the response cache's Redis (docs/arch/compiled-operations.md,
// "The response cache"): some keys at once, and some lists as they stood at one instant, their
// elements taken as they arrive.
//
// It writes nothing to the store: keeping an answer is Python's (provisa/cache/parts.py).

#[cfg(feature = "python")]
pub mod python;

#[cfg(unix)]
mod link;
#[cfg(unix)]
mod store;

#[cfg(unix)]
pub use link::Link;
#[cfg(unix)]
pub use store::{Address, Lent, Login, Store};
