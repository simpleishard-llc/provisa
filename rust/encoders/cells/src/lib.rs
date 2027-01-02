//! REQ-2194: the cells the encoders of rust/encoders read. `pyval::P` is one, whatever gave it: an
//! engine's Arrow batch (`pyval::Reader`), PostgreSQL's or MySQL's own result (`pgraw`, `myraw`) or a
//! row result's Python rows (`pyrows`). `shapes` reads the nodes, relationships and paths a cell
//! holds (REQ-2404), and `json`, `text`, `fmt` and `pywrite` read and write the texts of values. What
//! takes Python is behind the `python` feature.

pub mod fmt;
pub mod given;
pub mod json;
pub mod myraw;
pub mod pgraw;
mod printable;
pub mod pyval;
pub mod pywrite;
pub mod rows;
pub mod shapes;
pub mod text;

#[cfg(feature = "python")]
pub mod pyrows;
#[cfg(feature = "python")]
pub mod python;
#[cfg(feature = "python")]
pub mod source;
