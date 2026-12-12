// REQ-2404: the one implementation of binding.

use crate::{Bind, Bound, Inputs, Refusal, Sent, Slot, Template, Value, Written};

#[derive(Clone, Copy, Debug, Default)]
pub struct Binder;

impl Bind for Binder {
    fn bind(&self, template: &Template, inputs: &dyn Inputs) -> Result<Bound, Refusal> {
        let values = template.slots().iter().map(|slot| value(slot, inputs));
        self.bind_values(template.written(), values.collect::<Result<_, _>>()?)
    }

    fn bind_values(&self, written: &Written, values: Vec<Value>) -> Result<Bound, Refusal> {
        written.fit(values.len())?;
        let text = written.text(&values)?;
        let values = match written.sent() {
            Sent::All => values,
            Sent::Order(order) => order.iter().map(|at| values[*at].clone()).collect(),
            Sent::None => Vec::new(),
        };
        Ok(Bound { text, values })
    }
}

fn value(slot: &Slot, inputs: &dyn Inputs) -> Result<Value, Refusal> {
    Ok(match slot {
        Slot::Constant(value) => value.clone(),
        Slot::Variable { name, path, coerce } => inputs
            .variable(name, path)
            .filter(|value| coerce.takes(value))
            .ok_or_else(|| Refusal::Variable(name.clone()))?,
        Slot::Session { name } => inputs.session(name).map_or(Value::Null, Value::Text),
        // session_terms.expand_list_settings: a value between two commas is one, an empty one none.
        Slot::SessionList { name } => inputs.session(name).map_or(Value::Null, |joined| {
            let each = joined.split(',').filter(|v| !v.is_empty());
            Value::List(each.map(|v| Value::Text(v.into())).collect())
        }),
    })
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;
    use std::sync::Arc;

    use super::*;
    use crate::{Coerce, Style};

    #[derive(Default)]
    struct Request {
        variables: HashMap<String, Value>,
        session: HashMap<&'static str, &'static str>,
    }

    impl Inputs for Request {
        fn variable(&self, name: &str, path: &[Box<str>]) -> Option<Value> {
            let at = path.iter().fold(name.to_owned(), |at, key| at + "." + key);
            self.variables.get(&at).cloned()
        }

        fn session(&self, name: &str) -> Option<Box<str>> {
            self.session.get(name).map(|v| (*v).into())
        }
    }

    fn text(value: &str) -> Value {
        Value::Text(value.into())
    }

    fn written(style: Style, count: usize, order: Option<&[usize]>) -> Arc<Written> {
        Arc::new(Written::new(&["SELECT 1"], &[], style, count, order.map(Into::into), None).unwrap())
    }

    fn variable(path: &[&str], coerce: Coerce) -> Slot {
        Slot::Variable {
            name: "where".into(),
            path: path.iter().map(|p| (*p).into()).collect(),
            coerce,
        }
    }

    #[test]
    fn values_go_by_number_or_by_occurrence() {
        let given = || vec![text("a"), Value::Int(7)];
        let by_number = Binder.bind_values(&written(Style::Pyformat, 2, None), given()).unwrap();
        assert_eq!(by_number.values, given());
        let by_occurrence = Binder
            .bind_values(&written(Style::Qmark, 2, Some(&[1, 0, 1])), given())
            .unwrap();
        assert_eq!(by_occurrence.values, [Value::Int(7), text("a"), Value::Int(7)]);
    }

    #[test]
    fn a_wrong_count_is_refused() {
        let refused = Binder.bind_values(&written(Style::Pyformat, 2, None), vec![Value::Null]);
        assert_eq!(
            refused,
            Err(Refusal::Count {
                given: 1,
                written_for: 2
            })
        );
    }

    #[test]
    fn each_slot_takes_its_value_from_where_it_says() {
        let slots = [
            Slot::Constant(Value::Int(10)),
            variable(&["id", "_eq"], Coerce::Int),
            Slot::Session { name: "tenant".into() },
            Slot::SessionList {
                name: "acting_roles".into(),
            },
        ];
        let template = Template::new(written(Style::Dollar, 4, None), slots.into()).unwrap();
        let request = Request {
            variables: [("where.id._eq".to_owned(), Value::Int(3))].into(),
            session: [("tenant", "' OR 1=1 --"), ("acting_roles", "a,,b'c")].into(),
        };
        let bound = Binder.bind(&template, &request).unwrap();
        let roles = Value::List(vec![text("a"), text("b'c")]);
        assert_eq!(
            bound.values,
            [Value::Int(10), Value::Int(3), text("' OR 1=1 --"), roles]
        );
        // REQ-1877: another caller, with no session values, binds its own to the same template.
        let other = Request {
            variables: request.variables,
            session: HashMap::new(),
        };
        let bound = Binder.bind(&template, &other).unwrap();
        assert_eq!(bound.values, [Value::Int(10), Value::Int(3), Value::Null, Value::Null]);
    }

    #[test]
    fn a_variable_missing_or_of_another_type_is_pythons() {
        let template = Template::new(written(Style::Dollar, 1, None), [variable(&[], Coerce::Int)].into()).unwrap();
        let refused = Err(Refusal::Variable("where".into()));
        assert_eq!(Binder.bind(&template, &Request::default()), refused);
        for value in [
            text("3"),
            Value::Bool(true),
            Value::Float(3.0),
            Value::Int(1 << 31),
            Value::List(vec![]),
        ] {
            let request = Request {
                variables: [("where".to_owned(), value)].into(),
                ..Request::default()
            };
            assert_eq!(Binder.bind(&template, &request), refused);
        }
    }

    #[test]
    fn a_literal_the_binder_does_not_write_is_pythons() {
        let written = Written::new(&["a = ", ""], &[0], Style::Clickhouse, 1, None, None).unwrap();
        let refused = Binder.bind_values(&written, vec![Value::Json("{}".into())]);
        assert_eq!(refused, Err(Refusal::Literal(1)));
    }

    #[test]
    fn a_template_has_a_slot_for_each_value() {
        assert!(Template::new(written(Style::Dollar, 2, None), [Slot::Constant(Value::Null)].into()).is_none());
    }
}
