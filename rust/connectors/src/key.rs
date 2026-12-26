// A value as the key of a Python dict: equal where Python's `==` and `hash` are.

use crate::python::{self, Raised};
use crate::value::{Kind, Value};

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum Key {
    Null,
    Whole(String),
    Float(u64),
    Decimal(String),
    Text(Vec<u8>),
    Stamp(String),
}

/// The digits of the decimal number `text`, without the zeros that say nothing.
fn plain(text: &str) -> String {
    let text = text.trim_start_matches('+');
    match text.split_once('.') {
        Some((whole, part)) => {
            let part = part.trim_end_matches('0');
            if part.is_empty() {
                whole.to_owned()
            } else {
                format!("{whole}.{part}")
            }
        }
        None => text.to_owned(),
    }
}

/// `value` as a key; None for a NaN, which equals none. A list or an object is no key.
pub fn key(value: &Value) -> Result<Option<Key>, Raised> {
    Ok(Some(match value {
        Value::Null => Key::Null,
        Value::Bool(b) => Key::Whole(u8::from(*b).to_string()),
        Value::Int(i) => Key::Whole(i.to_string()),
        Value::Big(digits) => Key::Whole(digits.clone().into_owned()),
        Value::Float(f) if f.is_nan() => return Ok(None),
        Value::Float(f) if f.is_finite() && f.fract() == 0.0 => {
            Key::Whole(format!("{:.0}", f + 0.0))
        }
        Value::Float(f) => Key::Float(f.to_bits()),
        Value::Str(text) => Key::Text(text.to_vec()),
        Value::Named(Kind::Decimal, text) => {
            let digits = plain(text);
            match digits.parse::<f64>() {
                Ok(_) if !digits.contains(['.', 'e', 'E']) => Key::Whole(digits),
                // A decimal equals the float it is written of exactly, and no other.
                Ok(f) if plain(&format!("{f:.1074}")) == digits => Key::Float(f.to_bits()),
                _ => Key::Decimal(digits),
            }
        }
        Value::Named(_, text) => Key::Stamp(text.clone()),
        Value::List(_) | Value::Map(_) => {
            return Err(Raised::new(
                "TypeError",
                format!("unhashable type: '{}'", python::type_name(value)),
            ));
        }
    }))
}
