// REQ-2404: the binder's interface (docs/arch/compiled-operations.md, "Binding").
//
// A statement is written once, by provisa/transpiler/bind_style.py, for a style and a count of
// values; a request binds its values into it. The binder writes no value into a statement's text
// except in a style whose driver takes none beside it, and then exactly the literal that style
// writes today.

use std::fmt;
use std::sync::Arc;

mod binder;
mod literal;
pub mod postgres;
#[cfg(feature = "python")]
pub mod python;
mod written;

pub use binder::Binder;
pub use literal::Quoting;
pub use written::{Hole, Sent, Written};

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
    /// `?` by occurrence, as `Qmark`; bind_style.py writes a list or a map into the text.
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
            Self::Qmark | Self::Format | Self::Numeric | Self::Databricks | Self::ExecuteImmediate
        )
    }

    /// Whether the statement's text depends on its values, so it is written per request.
    pub fn writes_values(self) -> bool {
        matches!(self, Self::Inline | Self::Clickhouse | Self::ExecuteImmediate)
    }
}

/// A value to bind, as the client gave it or the session holds it.
#[derive(Clone, PartialEq)]
pub enum Value {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    /// An integer past 64 bits, by its digits.
    Number(Box<str>),
    /// A finite decimal as Python writes it, each of its digits and its scale kept.
    Decimal(Box<str>),
    Text(Box<str>),
    Bytes(Box<[u8]>),
    List(Vec<Value>),
    /// A JSON object, as its text.
    Json(Box<str>),
}

impl fmt::Debug for Value {
    /// The kind alone: a bound value is never shown.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Null => "Null",
            Self::Bool(_) => "Bool(..)",
            Self::Int(_) => "Int(..)",
            Self::Float(_) => "Float(..)",
            Self::Number(_) => "Number(..)",
            Self::Decimal(_) => "Decimal(..)",
            Self::Text(_) => "Text(..)",
            Self::Bytes(_) => "Bytes(..)",
            Self::List(_) => "List(..)",
            Self::Json(_) => "Json(..)",
        })
    }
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
    /// The caller's session value a row filter names (REQ-1877), as text. Absent in the session,
    /// it is NULL, which no row equals.
    Session { name: Box<str> },
    /// A session value holding several (`acting_roles`, `owned_products`), bound as one array.
    SessionList { name: Box<str> },
}

/// A variable's declared type. A value of that type binds as the request gave it, which is what
/// the compiler binds. Any other is not refused here, nor converted: the request is Python's.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Coerce {
    Boolean,
    Int,
    Float,
    String,
    Id,
    /// Any other scalar of the schema, given as text or a number; the source reads it as its
    /// column's type.
    Scalar,
}

impl Coerce {
    pub const ALL: [(Self, &'static str); 6] = [
        (Self::Boolean, "Boolean"),
        (Self::Int, "Int"),
        (Self::Float, "Float"),
        (Self::String, "String"),
        (Self::Id, "ID"),
        (Self::Scalar, "Scalar"),
    ];

    pub fn named(name: &str) -> Option<Self> {
        Self::ALL.iter().find(|(_, n)| *n == name).map(|(c, _)| *c)
    }

    /// Whether `value` is of this type as it stands. A null is of every type: the kept plan's
    /// shape names the variables given as null, and one that may not be null is never kept so.
    fn takes(self, value: &Value) -> bool {
        match value {
            Value::Null => true,
            Value::Bool(_) => self == Self::Boolean,
            Value::Int(n) => match self {
                Self::Int => i32::try_from(*n).is_ok(),
                Self::Float | Self::Id | Self::Scalar => true,
                Self::Boolean | Self::String => false,
            },
            Value::Float(x) => x.is_finite() && matches!(self, Self::Float | Self::Scalar),
            Value::Number(digits) | Value::Decimal(digits) => {
                literal::is_number(digits) && matches!(self, Self::Float | Self::Scalar)
            }
            Value::Text(_) => matches!(self, Self::String | Self::Id | Self::Scalar),
            Value::Bytes(_) | Value::List(_) | Value::Json(_) => false,
        }
    }
}

/// A kept plan's statement, and where each of its values comes from.
#[derive(Clone, Debug)]
pub struct Template {
    written: Arc<Written>,
    /// `$1` first.
    slots: Arc<[Slot]>,
}

impl Template {
    /// None when there is not one slot for each value the statement was written for.
    pub fn new(written: Arc<Written>, slots: Arc<[Slot]>) -> Option<Self> {
        (slots.len() == written.count()).then_some(Self { written, slots })
    }

    pub fn written(&self) -> &Arc<Written> {
        &self.written
    }

    pub fn slots(&self) -> &[Slot] {
        &self.slots
    }
}

/// A statement ready for its driver.
#[derive(Clone, PartialEq)]
pub struct Bound {
    pub text: Arc<str>,
    /// In the order the driver binds them; none in a style whose text holds them.
    pub values: Vec<Value>,
}

impl fmt::Debug for Bound {
    /// Its size alone: the text of a style that writes its values holds them.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Bound({} bytes, {} value(s))", self.text.len(), self.values.len())
    }
}

/// Why values do not bind.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Refusal {
    /// `ParametersDoNotFit`, with its text.
    Count { given: usize, written_for: usize },
    /// A variable whose value is not of its declared type, or is missing: Python answers it.
    Variable(Box<str>),
    /// The style writes `$n` into the text, and how it writes a value of its kind is Python's to
    /// say.
    Literal(usize),
    /// PostgreSQL is not sent `$n` as it stands: psycopg refuses it, or its form is Python's to say.
    Wire(usize),
}

impl fmt::Display for Refusal {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Count { given, written_for } => {
                write!(f, "{given} value(s) given to a statement written for {written_for}")
            }
            Self::Variable(name) => write!(f, "the value of ${name} is not of its declared type"),
            Self::Literal(n) => write!(f, "${n} has no compiled literal"),
            Self::Wire(n) => write!(f, "${n} has no compiled wire form"),
        }
    }
}

/// What a request brings. The binder asks for what the template's slots name and nothing else.
pub trait Inputs {
    /// The variable's value at `path`; None when the request gives none.
    fn variable(&self, name: &str, path: &[Box<str>]) -> Option<Value>;
    /// The caller's session value, its text as the session holds it (a list's values joined by
    /// commas). None when the session has none.
    fn session(&self, name: &str) -> Option<Box<str>>;
}

/// The one implementation of binding is `Binder`.
pub trait Bind: Send + Sync {
    /// The template with a request's values.
    fn bind(&self, template: &Template, inputs: &dyn Inputs) -> Result<Bound, Refusal>;

    /// The statement with values already in `$1..$n` order: what `Written.bind` is given.
    fn bind_values(&self, written: &Written, values: Vec<Value>) -> Result<Bound, Refusal>;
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
    fn a_value_is_never_shown() {
        let bound = Bound {
            text: "SELECT 'secret'".into(),
            values: vec![Value::Text("secret".into())],
        };
        let shown = format!(
            "{bound:?} {:?} {:?} {:?}",
            bound.values,
            Slot::Constant(Value::Number("42".into())),
            Slot::Constant(Value::Decimal("4.2".into()))
        );
        assert!(!shown.contains("secret") && !shown.contains('4'), "{shown}");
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
