// REQ-2404: the binder's interface (docs/arch/compiled-operations.md, "Binding").
//
// A statement is written once, by provisa/transpiler/bind_style.py, for a style and a count of
// values; a request binds its values into it. The binder writes no value into a statement's text
// except in a style whose driver takes none beside it, and then exactly the literal that style
// writes today.

use std::fmt;
use std::sync::Arc;

#[cfg(feature = "python")]
pub mod python;

/// How a driver takes a statement's values: each `BindStyle` of bind_style.py, by its `name`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Style {
    Pyformat,
    ClickhouseConnect,
    Named,
    Qmark,
    Format,
    Numeric,
    Dollar,
    Databricks,
    Cypher,
    Bigquery,
    Inline,
    Dialect,
    Tree,
    /// The placeholder names its value's type: `{pN:Type}`.
    Clickhouse,
    /// Trino over Flight: the values are literals of the statement's own `USING`.
    ExecuteImmediate,
}

impl Style {
    /// Every style, with the name bind_style.py gives it.
    pub const ALL: [(Self, &'static str); 15] = [
        (Self::Pyformat, "pyformat"),
        (Self::ClickhouseConnect, "clickhouse_connect"),
        (Self::Named, "named"),
        (Self::Qmark, "qmark"),
        (Self::Format, "format"),
        (Self::Numeric, "numeric"),
        (Self::Dollar, "dollar"),
        (Self::Databricks, "databricks"),
        (Self::Cypher, "cypher"),
        (Self::Bigquery, "bigquery"),
        (Self::Inline, "inline"),
        (Self::Dialect, "dialect"),
        (Self::Tree, "tree"),
        (Self::Clickhouse, "clickhouse"),
        (Self::ExecuteImmediate, "execute_immediate"),
    ];

    pub fn named(name: &str) -> Option<Self> {
        Self::ALL.iter().find(|(_, n)| *n == name).map(|(s, _)| *s)
    }

    /// Whether the driver takes a value per placeholder in the text's order, not by number.
    pub fn positional(self) -> bool {
        matches!(
            self,
            Self::Qmark | Self::Format | Self::Numeric | Self::ExecuteImmediate
        )
    }

    /// Whether the statement's text depends on its values, so it is written per request.
    pub fn writes_values(self) -> bool {
        matches!(self, Self::Inline | Self::Clickhouse | Self::ExecuteImmediate)
    }
}

/// A value to bind, as the client gave it or the session holds it.
#[derive(Clone, Debug, PartialEq)]
pub enum Value {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    /// A number neither of the two above holds exactly (a decimal, an integer past 64 bits), by
    /// its digits.
    Number(Box<str>),
    Text(Box<str>),
    Bytes(Box<[u8]>),
    List(Vec<Value>),
    /// A JSON object, as its text.
    Json(Box<str>),
}

/// Where one of a statement's values comes from. `$n` is the n-th slot.
#[derive(Clone, Debug, PartialEq)]
pub enum Slot {
    /// A value the compiler fixed: the same for every request of the plan.
    Constant(Value),
    /// The request's variable, at a path below it (`where.id._eq` of `$where`). The compiler has
    /// established that the value reaches the statement only here.
    Variable {
        name: Box<str>,
        path: Vec<Box<str>>,
        coerce: Coerce,
    },
    /// The caller's session value a row filter names (REQ-1877). Absent in the session, it is
    /// NULL, which no row equals.
    Session { name: Box<str> },
    /// A list session value (`acting_roles`, `owned_products`), bound as one array.
    SessionList { name: Box<str> },
}

/// The GraphQL input coercion of a variable's declared type. A value it does not accept is not
/// refused here: the request is Python's, whose refusal names the variable and the type.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Coerce {
    Boolean,
    Int,
    Float,
    String,
    Id,
    /// Any other scalar of the schema, given as text; the source reads it as its column's type.
    Scalar,
}

/// A statement written for its style, and where each of its values comes from.
#[derive(Clone, Debug, PartialEq)]
pub struct Template {
    pub text: Arc<str>,
    pub style: Style,
    /// `$1` first.
    pub slots: Arc<[Slot]>,
    /// For a positional style, the index into `slots` each placeholder binds, in the order the
    /// text holds them; None for a style binding by number.
    pub order: Option<Arc<[usize]>>,
}

/// A statement ready for its driver.
#[derive(Clone, Debug, PartialEq)]
pub struct Bound {
    pub text: Arc<str>,
    /// In the order the driver binds them.
    pub values: Vec<Value>,
}

/// Why values do not bind.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Refusal {
    /// `ParametersDoNotFit`, with its text.
    Count { given: usize, written_for: usize },
    /// A variable whose value is not of its declared type, or is missing: Python answers it.
    Variable(Box<str>),
}

impl fmt::Display for Refusal {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Count { given, written_for } => {
                write!(f, "{given} value(s) given to a statement written for {written_for}")
            }
            Self::Variable(name) => write!(f, "the value of ${name} is not of its declared type"),
        }
    }
}

/// What a request brings. The binder asks for what the template's slots name and nothing else.
pub trait Inputs {
    /// The variable's value at `path`; None when the request gives none.
    fn variable(&self, name: &str, path: &[Box<str>]) -> Option<Value>;
    /// The caller's session value; a list setting's is a `List`. None when the session has none.
    fn session(&self, name: &str) -> Option<Value>;
}

/// The one implementation of binding.
pub trait Bind: Send + Sync {
    /// The template with a request's values.
    fn bind(&self, template: &Template, inputs: &dyn Inputs) -> Result<Bound, Refusal>;

    /// The template with values already in `$1..$n` order: what `Written.bind` is given today.
    fn bind_values(&self, template: &Template, values: Vec<Value>) -> Result<Bound, Refusal>;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_style_has_one_name() {
        for (style, name) in Style::ALL {
            assert_eq!(Style::named(name), Some(style));
        }
        assert_eq!(Style::named("ansi"), None);
    }

    #[test]
    fn the_refusal_reads_as_pythons() {
        let refusal = Refusal::Count {
            given: 1,
            written_for: 2,
        };
        assert_eq!(refusal.to_string(), "1 value(s) given to a statement written for 2");
    }
}
