//! REQ-2194: PackStream, the values of Bolt, written for every row a Bolt client is answered with,
//! in the form of its version. `pack` writes the values and frames the messages; `records` writes a
//! read's rows from its cells, `pg` reads PostgreSQL's; `python` writes Python's rows, and what else Bolt sends.

pub mod pack;
pub mod pg;
pub mod records;

#[cfg(feature = "python")]
pub mod python;
