//! What the tests of a call and of what makes one share: a source that gives what it is told to, and
//! a request of it. Its front is the tests' own: whole numbers, each written as `n;`.

use std::collections::VecDeque;
use std::sync::mpsc::{channel, Receiver as Heard, Sender as Says};
use std::time::Duration;

use ops_bind::{Bound, Coerce, Slot, Style, Value, Written};
use ops_plans::Room;
use ops_sqliteexec::Cell;

use super::super::source::{Connection, Later};
use super::super::{Org, Servable};
use super::*;

pub(super) const WAIT: Duration = Duration::from_secs(10);

fn rows(numbers: &[i64]) -> Rows {
    Rows::Cells(vec![numbers.iter().map(|n| Cell::Int(*n)).collect()])
}

/// What a source of the test's own does next.
pub(crate) enum Next {
    Rows(Vec<i64>),
    Last(Vec<i64>),
    Fails,
    Text,
    /// Nothing, until it is cancelled; then its other rows, as a server gives those on their way.
    Hangs,
    Panics,
}

/// Gives what it is told to, once, and says what became of it.
struct Source {
    script: Mutex<Option<VecDeque<Next>>>,
    says: Says<&'static str>,
}

struct Running {
    script: VecDeque<Next>,
    says: Says<&'static str>,
    cancelled: Option<Cancelled>,
}

impl Statements for Source {
    fn ready(self: Arc<Self>, bound: Bound) -> Option<Ready> {
        if !matches!(bound.values[..], [Value::Int(_)]) {
            return None;
        }
        Some(Box::new(move |_| {
            let script = self.script.lock().unwrap().take()?;
            Some(Box::new(Running { script, says: self.says.clone(), cancelled: None }))
        }))
    }

    fn closed(&self) -> bool {
        false
    }
}

impl Reading for Running {
    fn next(&mut self) -> Later<'_, Result<Part, Stopped>> {
        Box::pin(async move {
            if matches!(self.script.front(), Some(Next::Hangs)) {
                if self.cancelled.is_none() {
                    std::future::pending::<()>().await;
                }
                self.script.pop_front();
            }
            match self.script.pop_front().expect("nothing is asked of it past its end") {
                Next::Rows(numbers) => Ok(Part::Rows(rows(&numbers))),
                Next::Last(numbers) => Ok(Part::Last(rows(&numbers))),
                Next::Fails => Err(Stopped::Source(Failure::Lost("gone".into()))),
                Next::Text => Ok(Part::Text(b"[1]".to_vec(), 1)),
                Next::Hangs => unreachable!("it hangs once"),
                Next::Panics => panic!("the source's panic"),
            }
        })
    }

    fn cancel(&mut self, why: Cancelled) {
        self.cancelled = Some(why);
        self.says.send("cancelled").unwrap();
    }

    fn end(&mut self) -> Later<'_, ()> {
        self.says.send("ended").unwrap();
        Box::pin(ready(()))
    }

    fn over(self: Box<Self>) -> Later<'static, Option<Connection>> {
        self.says.send("let go").unwrap();
        Box::pin(ready(None))
    }
}

/// Two rows at a time, each `n;`. One below zero is one only Python writes.
struct Semicolons;

impl RowEncoder for Semicolons {
    fn rows_at_a_time(&self) -> i32 {
        2
    }

    fn open(&self, zone: Option<&str>) -> Box<dyn RowWriting> {
        assert!(zone.is_none(), "this source has no session");
        Box::new(Semicolons)
    }
}

impl RowWriting for Semicolons {
    fn push(&mut self, rows: Rows, out: &mut Vec<u8>, ends: &mut Vec<usize>) -> Result<(), Unwritten> {
        let Rows::Cells(columns) = rows else { return Err(Unwritten::Python) };
        for cell in &columns[0] {
            let Cell::Int(n) = cell else { return Err(Unwritten::Python) };
            if *n < 0 {
                return Err(Unwritten::Python);
            }
            out.extend_from_slice(format!("{n};").as_bytes());
            ends.push(out.len());
        }
        Ok(())
    }
}

/// The audit queue: each record under the name of the constant part it completes.
#[derive(Default)]
pub(super) struct Queue {
    pub(super) records: Mutex<Vec<(&'static str, Pending)>>,
    pub(super) shut: bool,
}

struct Records(Arc<Queue>, &'static str);

impl Recorder for Records {
    fn record(&self, _record: Pending) -> bool {
        unreachable!("room is held before any row is given")
    }

    fn hold(&self) -> Option<Box<dyn Hold>> {
        (!self.0.shut).then(|| Box::new(Records(self.0.clone(), self.1)) as Box<dyn Hold>)
    }
}

impl Hold for Records {
    fn record(self: Box<Self>, record: Pending) {
        self.0.records.lock().unwrap().push((self.1, record));
    }
}

/// The one value a request binds.
struct Asked(Value);

impl Inputs for Asked {
    fn variable(&self, _name: &str, path: &[Box<str>]) -> Option<Value> {
        path.is_empty().then(|| self.0.clone())
    }

    fn session(&self, _name: &str) -> Option<Box<str>> {
        None
    }
}

fn template(text: &str) -> Template {
    let written = Arc::new(Written::new(&[text], &[], Style::Dollar, 1, None, None).unwrap());
    let slots: Arc<[Slot]> = [Slot::Variable { name: "1".into(), path: [].into(), coerce: Coerce::Int }].into();
    Template::new(written, slots).unwrap()
}

/// What the org keeps, which no call looks for: its front found the read.
struct Nothing;

impl Servable for Nothing {
    fn cached(&self) -> bool {
        false
    }

    fn closed(&self) -> bool {
        false
    }
}

/// A request of the test's own, and the audit queue it is recorded in.
pub(crate) struct Request {
    pub(super) statements: Arc<dyn Statements>,
    pub(super) text: &'static str,
    pub(super) value: i64,
    pub(crate) limit: Option<u64>,
    pub(super) lasts: Duration,
    pub(crate) stop: Stop,
    pub(super) queue: Arc<Queue>,
}

impl Request {
    pub(super) fn of(statements: Arc<dyn Statements>) -> Self {
        let (stop, queue) = (Stop::default(), Arc::default());
        Self { statements, text: "SELECT $1", value: 1, limit: None, lasts: WAIT, stop, queue }
    }

    /// It asked again, recorded in the same queue.
    pub(crate) fn again(&self) -> Self {
        let (statements, stop, queue) = (self.statements.clone(), self.stop.clone(), self.queue.clone());
        Self { statements, text: self.text, value: self.value, limit: self.limit, lasts: self.lasts, stop, queue }
    }

    pub(super) fn answer(&self) -> Result<Answering, Short> {
        let org = Arc::new(Org::<Nothing>::new("o".into(), Room { entries: 1, bytes: 1 }));
        let recorder = |name| Arc::new(Records(self.queue.clone(), name)) as Arc<dyn Recorder>;
        let limit = self.limit.map(|rows| RowLimit { rows, recorder: Some(recorder("cut")) });
        let begun = Instant::now();
        let call = Call {
            template: &template(self.text),
            statements: &self.statements,
            encoder: Arc::new(Semicolons),
            limit: limit.as_ref(),
            replicas: &[],
            recorder: Some(&recorder("whole")),
            caller: &Caller { org, user_id: "u".into(), role: "r".into(), session: Arc::new([]) },
            query_text: Some("as sent".into()),
            begun,
            until: begun + self.lasts,
            stop: self.stop.clone(),
        };
        call.answer(&Asked(Value::Int(self.value)))
    }

    /// Which constant part each record completes, its status and its rows.
    pub(crate) fn records(&self) -> Vec<(&'static str, u16, Option<u64>)> {
        let records = self.queue.records.lock().unwrap();
        records.iter().map(|(name, record)| (*name, record.status, record.rows)).collect()
    }
}

pub(crate) fn source(script: impl IntoIterator<Item = Next>) -> (Request, Heard<&'static str>) {
    let (says, heard) = channel();
    let script = Mutex::new(Some(script.into_iter().collect()));
    (Request::of(Arc::new(Source { script, says })), heard)
}

pub(crate) fn began(request: &Request) -> Answering {
    request.answer().ok().expect("answered")
}
