// REQ-2404: a statement written once, and the two things a request adds to it: which values go
// beside the text and in what order, and, in a style that writes them, each value's literal in the
// text.

use std::sync::Arc;

use crate::literal::Quoting;
use crate::{Refusal, Style, Value};

/// Where a value is written into the text: before the byte `at`, the value of index `value`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Hole {
    pub at: usize,
    pub value: usize,
}

/// Which values go beside the text.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Sent<'a> {
    /// Each value, `$1` first.
    All,
    /// The value of each index, one per placeholder of the text.
    Order(&'a [usize]),
    /// The text holds them.
    None,
}

/// A statement bind_style.py wrote for one style and one count of values.
#[derive(Clone, Debug)]
pub struct Written {
    text: Arc<str>,
    style: Style,
    count: usize,
    order: Option<Arc<[usize]>>,
    holes: Arc<[Hole]>,
    quoting: Option<Arc<Quoting>>,
}

impl Written {
    /// `pieces` are the text around each hole, one more than `holes`, which are the index of the
    /// value each hole takes. `order` is, for a positional style, the index of the value each
    /// placeholder binds, in the order the text holds them. `quoting` is how the dialect writes a
    /// literal, for `Style::Inline`.
    pub fn new(
        pieces: &[&str],
        holes: &[usize],
        style: Style,
        count: usize,
        order: Option<Arc<[usize]>>,
        quoting: Option<Arc<Quoting>>,
    ) -> Result<Self, &'static str> {
        if pieces.len() != holes.len() + 1 {
            return Err("a statement has one piece of text more than it has holes");
        }
        if !holes.is_empty() && !style.writes_values() {
            return Err("only a style that writes its values has holes for them");
        }
        if holes
            .iter()
            .chain(order.iter().flat_map(|o| o.iter()))
            .any(|i| *i >= count)
        {
            return Err("a placeholder names a value past the count");
        }
        if order.is_some() != style.positional() {
            return Err("a positional style has an order, and no other style has one");
        }
        let mut at = 0;
        let mut placed = Vec::with_capacity(holes.len());
        for (piece, value) in pieces.iter().zip(holes) {
            at += piece.len();
            placed.push(Hole { at, value: *value });
        }
        Ok(Self {
            text: pieces.concat().into(),
            style,
            count,
            order,
            holes: placed.into(),
            quoting,
        })
    }

    pub fn style(&self) -> Style {
        self.style
    }

    /// How many values the statement was written for.
    pub fn count(&self) -> usize {
        self.count
    }

    /// The text, when no value is written into it.
    pub fn fixed(&self) -> Option<&Arc<str>> {
        self.holes.is_empty().then_some(&self.text)
    }

    pub fn fit(&self, given: usize) -> Result<(), Refusal> {
        if given == self.count {
            return Ok(());
        }
        Err(Refusal::Count {
            given,
            written_for: self.count,
        })
    }

    pub fn sent(&self) -> Sent<'_> {
        match (&self.order, self.style) {
            (Some(order), _) => Sent::Order(order),
            (None, Style::Inline) => Sent::None,
            (None, _) => Sent::All,
        }
    }

    /// The text with each hole filled by `literal`, which is given the hole's value by its index.
    pub fn filled<E>(&self, mut literal: impl FnMut(usize, &mut String) -> Result<(), E>) -> Result<String, E> {
        let mut out = String::with_capacity(self.text.len() + 24 * self.holes.len());
        let mut from = 0;
        for hole in self.holes.iter() {
            out.push_str(&self.text[from..hole.at]);
            from = hole.at;
            let start = out.len();
            literal(hole.value, &mut out)?;
            // SQLGlot writes the negation of a negative literal `- -5`: `--5` is a comment.
            if self.style == Style::Inline && out[..start].ends_with('-') && out[start..].starts_with('-') {
                out.insert(start, ' ');
            }
        }
        out.push_str(&self.text[from..]);
        Ok(out)
    }

    /// Writes `value`, of index `at`, as the style writes it into the text. False, with nothing
    /// written, when how a value of its kind is written is Python's to say.
    pub fn literal(&self, at: usize, value: &Value, out: &mut String) -> bool {
        match self.style {
            Style::Inline => self.quoting.as_ref().is_some_and(|q| q.literal(value, out)),
            Style::Clickhouse => crate::literal::clickhouse(at + 1, value, out),
            Style::ExecuteImmediate => crate::literal::trino(value, out),
            _ => false,
        }
    }

    /// The statement's text with `values`, of which there are `count`.
    pub(crate) fn text(&self, values: &[Value]) -> Result<Arc<str>, Refusal> {
        if let Some(text) = self.fixed() {
            return Ok(text.clone());
        }
        let filled = self.filled(|at, out| {
            if self.literal(at, &values[at], out) {
                Ok(())
            } else {
                Err(Refusal::Literal(at + 1))
            }
        })?;
        Ok(filled.into())
    }
}

#[cfg(test)]
mod tests {
    use std::convert::Infallible;

    use super::*;

    fn filled(written: &Written, literals: &[&str]) -> String {
        written
            .filled(|at, out| {
                out.push_str(literals[at]);
                Ok::<(), Infallible>(())
            })
            .unwrap()
    }

    #[test]
    fn a_hole_takes_its_own_value_and_the_text_around_it_stands() {
        let written = Written::new(
            &["é = ", " AND b = ", " -- ", ""],
            &[1, 0, 1],
            Style::Clickhouse,
            2,
            None,
            None,
        )
        .unwrap();
        assert_eq!(filled(&written, &["x", "ü"]), "é = ü AND b = x -- ü");
    }

    #[test]
    fn a_literal_is_never_read_for_holes() {
        let written = Written::new(&["a = ", " AND b = ", ""], &[0, 1], Style::Clickhouse, 2, None, None).unwrap();
        assert_eq!(filled(&written, &["{p2:String}", "y"]), "a = {p2:String} AND b = y");
    }

    #[test]
    fn the_negation_of_a_negative_literal_is_no_comment() {
        let written = Written::new(&["SELECT -", ""], &[0], Style::Inline, 1, None, None).unwrap();
        assert_eq!(filled(&written, &["-5"]), "SELECT - -5");
        assert_eq!(filled(&written, &["5"]), "SELECT -5");
    }

    #[test]
    fn a_statement_that_does_not_add_up_is_not_made() {
        let order = |o: &[usize]| Some(Arc::<[usize]>::from(o));
        for made in [
            Written::new(&["a"], &[0], Style::Clickhouse, 1, None, None),
            Written::new(&["a", "b"], &[0], Style::Pyformat, 1, None, None),
            Written::new(&["a", "b"], &[1], Style::Clickhouse, 1, None, None),
            Written::new(&["a"], &[], Style::Qmark, 1, order(&[1]), None),
            Written::new(&["a"], &[], Style::Qmark, 1, None, None),
            Written::new(&["a"], &[], Style::Pyformat, 1, order(&[0]), None),
        ] {
            assert!(made.is_err());
        }
    }
}
