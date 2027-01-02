// A kept SQL, Cypher, SPARQL, REST, JSON:API or OData read answered: its one statement, and the document of POST /data/sql
// (provisa/api/data/endpoint_dev.py) or POST /data/cypher (provisa/api/rest/cypher_router.py) around
// its rows.

use std::time::{Duration, Instant};

use ops_bind::{Inputs, Slot, Value};
use ops_pgexec::Failure;
use ops_token::SessionValue;

use crate::answer::Caller;
use crate::core::{bind, pending, record, Client, Fault, Judged, Limits, Pending, Short, Source, Why};
use crate::front::{Adapter, Statement};
use crate::json;
use crate::sending::{warned, Sending};

/// What a request's statement is bound with: its values, by their placeholders' names, and its
/// caller's session.
pub(crate) struct Values<'a> {
    pub body: &'a json::Body<'a>,
    pub caller: &'a Caller,
    /// The role's own of each session variable the statement reads.
    pub constants: &'a [(Box<str>, Box<str>)],
}

impl Inputs for Values<'_> {
    fn variable(&self, name: &str, path: &[Box<str>]) -> Option<Value> {
        if !path.is_empty() {
            return None;
        }
        json::bindable(self.body.variable(name)?)
    }

    /// What the request binds, over the role's own (`request_context.session_vars_for`).
    fn session(&self, name: &str) -> Option<Box<str>> {
        session_value(&self.caller.session, self.constants, name)
    }
}

/// What a caller's `session` binds for the variable `name`, over the role's own in `constants`.
pub(crate) fn session_value(
    session: &[(Box<str>, SessionValue)],
    constants: &[(Box<str>, Box<str>)],
    name: &str,
) -> Option<Box<str>> {
    match session.iter().find(|(held, _)| **held == *name) {
        Some((_, SessionValue::One(text))) => Some(text.clone()),
        Some((_, SessionValue::Each(texts))) => Some(texts.join(",").into()),
        None => constants.iter().find(|(held, _)| **held == *name).map(|(_, text)| text.clone()),
    }
}

impl Adapter {
    /// The statement run and the document written around its rows, none of it sent: its length is
    /// in its head. How many rows the source gave, and how long the statement took.
    #[allow(clippy::too_many_arguments)]
    pub(crate) async fn statement<C: Client>(
        &self,
        statement: &Statement,
        values: &Values<'_>,
        judged: Judged,
        batch_rows: u64,
        started: Instant,
        limits: &mut Limits<'_, C>,
        sending: &mut Sending<'_>,
    ) -> Result<(u64, Duration), Short> {
        let read = &statement.read;
        let ready = bind(&read.template, &read.run.statements, values).ok_or(Short::Python(Why::Value))?;
        let mut source = Source::new(batch_rows, true);
        sending.text.extend_from_slice(&read.open);
        let (said, rows) = source.statement(&read.run, ready, read.cut_at, limits, sending).await.map_err(|stopped| {
            match stopped.short(0) {
                // The source's error quotes the statement around the value that failed, and Python's
                // statement has the session's values in its text: only Python's own says it.
                Short::Failed(_, Fault::Statement(Failure::Server(_))) if reads_session(statement) => {
                    Short::Python(Why::Failure)
                }
                short => short,
            }
        })?;
        source.done();
        sending.text.extend_from_slice(&statement.tail);
        let mut warnings = judged.warnings;
        for warning in said.warnings {
            if !warnings.contains(&warning) {
                warnings.push(warning);
            }
        }
        if !warnings.is_empty() {
            sending.frame.warned = warned(&warnings);
            if statement.says_warnings {
                let warnings = warnings.join(",");
                sending.text.extend_from_slice(&[b",\"extensions\":{\"warnings\":[", warnings.as_bytes(), b"]}"].concat());
            }
        }
        sending.text.extend_from_slice(&statement.close);
        // The statement's record is the request's: one, from its governance to its last row.
        let bytes = Some(sending.document());
        let read_from = Pending { replicas: judged.read, bytes, ..pending(values.caller, started, 200, Some(rows)) };
        let took = read_from.duration;
        if let Some(recorder) = read.recorder.as_deref() {
            record(recorder, read_from)?;
        }
        Ok((rows, took))
    }
}

fn reads_session(statement: &Statement) -> bool {
    let slots = statement.read.template.slots();
    slots.iter().any(|slot| matches!(slot, Slot::Session { .. } | Slot::SessionList { .. }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;

    use ops_plans::Room;

    #[test]
    fn a_session_value_is_the_caller_s_over_the_role_s_own() {
        let held = |name: &str, text: &str| (name.into(), SessionValue::One(text.into()));
        let caller = Caller {
            org: Arc::new(crate::front::Org::new("o".into(), Room { entries: 1, bytes: 1 })),
            user_id: "u".into(),
            role: "r".into(),
            session: Arc::new([held("tenant", "theirs"), held("empty", "")]),
        };
        let (body, _) = json::sql(br#"{"sql":"q","params":[7,"a",1.5]}"#).unwrap();
        let constants = [("tenant".into(), "role's".into()), ("team".into(), "blue".into())];
        let values = Values { body: &body, caller: &caller, constants: &constants };
        assert_eq!(values.session("tenant").as_deref(), Some("theirs"));
        assert_eq!(values.session("empty").as_deref(), Some(""));
        assert_eq!(values.session("team").as_deref(), Some("blue"));
        assert_eq!(values.session("region"), None);
        assert_eq!(values.variable("$1", &[]), Some(Value::Int(7)));
        assert_eq!(values.variable("$2", &[]), Some(Value::Text("a".into())));
        assert_eq!(values.variable("$3", &[]), None);
    }
}
