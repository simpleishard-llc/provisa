//! The rows an engine gave, whatever form it gave them in, read a cell at a time.

use std::borrow::Cow;

use arrow::array::RecordBatch;

use crate::pyval::{Error, Reader, P};
use crate::shapes::Unwritten;

/// Rows an engine gave, each column's cells.
pub trait Cells {
    fn rows(&self) -> usize;
    fn cell(&self, column: usize, row: usize) -> Result<Cow<'_, P<'_>>, Unwritten>;
}

/// Those of a source's own result, read.
impl Cells for Vec<Vec<P<'static>>> {
    fn rows(&self) -> usize {
        self.first().map_or(0, Vec::len)
    }

    fn cell(&self, column: usize, row: usize) -> Result<Cow<'_, P<'_>>, Unwritten> {
        Ok(Cow::Borrowed(&self[column][row]))
    }
}

/// Those of an Arrow batch.
pub struct Batch {
    pub columns: Vec<Reader>,
    pub rows: usize,
}

impl Cells for Batch {
    fn rows(&self) -> usize {
        self.rows
    }

    fn cell(&self, column: usize, row: usize) -> Result<Cow<'_, P<'_>>, Unwritten> {
        let cell = self.columns[column].get(row).map_err(|_| Unwritten::Python)?;
        Ok(Cow::Owned(match cell {
            // A row holds one of a REAL column widened, and one inside a list as its digits say
            // (ir_arrow.reals_as_written).
            P::Float4(real) => P::Float(real.into()),
            cell => cell,
        }))
    }
}

/// One batch of a read, in the form the engine gave it.
pub enum Given {
    Arrow(Batch),
    /// The cells, and the buffer some of them borrow.
    Cells(Vec<Vec<P<'static>>>, #[allow(dead_code)] Vec<u8>),
}

impl Given {
    pub fn arrow(batch: &RecordBatch) -> Result<Self, Error> {
        let schema = batch.schema();
        let columns = schema.fields().iter().zip(batch.columns()).map(|(field, column)| Reader::new(field, column));
        Ok(Self::Arrow(Batch { columns: columns.collect::<Result<_, _>>()?, rows: batch.num_rows() }))
    }

    /// How many columns its rows have.
    pub fn width(&self) -> usize {
        match self {
            Self::Arrow(batch) => batch.columns.len(),
            Self::Cells(cells, _) => cells.len(),
        }
    }
}

impl Cells for Given {
    fn rows(&self) -> usize {
        match self {
            Self::Arrow(batch) => batch.rows(),
            Self::Cells(cells, _) => cells.rows(),
        }
    }

    fn cell(&self, column: usize, row: usize) -> Result<Cow<'_, P<'_>>, Unwritten> {
        match self {
            Self::Arrow(batch) => batch.cell(column, row),
            Self::Cells(cells, _) => cells.cell(column, row),
        }
    }
}
