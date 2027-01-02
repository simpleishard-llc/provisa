// REQ-2404: the core every front of the adapter uses (docs/arch/compiled-operations.md, section 8).
//
// It finds a kept read by the name its front gives the request, for a caller its front resolved;
// binds each statement from the values its front reads; runs it on its source; writes its rows
// with the encoder its front gave, in the frames its front writes; and hands its audit records to
// the queue before the first byte is sent. A front whose requests come on threads of their own
// calls it from them (call.rs). It names no protocol: each front reads its own
// requests and writes its own documents around the rows.

pub mod call;
pub mod file;
pub mod org;
pub mod out;
pub mod pg;
pub mod record;
pub mod replicas;
pub mod run;
pub mod source;
pub mod why;

pub use call::{Answering, Call, RowEncoder, RowLimit, RowWriting, Stop, Taken};
pub use file::{param, FileStatements};
pub use org::{Caller, Named, Org, Servable};
pub use out::{Frame, Out};
pub use pg::PgStatements;
pub use record::{kept_for, pending, record, Hold, Meter, Owing, Pending, Recorder};
pub use replicas::{judged, Judged, Judges, Replica};
pub use run::{Client, Limits};
pub use source::{
    bind, Asking, Cancel, Connection, Connections, Encoder, Fault, Later, Lending, Part, Reading, Ready, Rows, Run, Said,
    Saying, Short, Source, Started, Statements, Stopped, Teller, Texts, Thrown, Untold, Unwritten, Writing,
};
pub use why::{Passes, Why};

#[cfg(test)]
mod tests {
    //! A front of the test's own: a statement named by its text, values by their place, and a
    //! reply framed as length-prefixed parts. Nothing in it is a request the listener reads.

    use std::pin::pin;
    use std::sync::{Arc, Mutex};
    use std::time::{Duration, Instant};

    use ops_bind::{Bound, Coerce, Inputs, Slot, Style, Template, Value, Written};
    use ops_pgexec::Cancelled;
    use ops_plans::{Destination, Digest, Digester, Epochs, Kept, ModelVersion, Room, Stage};
    use ops_sqliteexec::Cell;
    use tokio::sync::mpsc;

    use super::*;

    /// A statement and its values, `$1` first.
    struct Asked<'a> {
        text: &'a str,
        values: Vec<i64>,
    }

    impl Named for Asked<'_> {
        fn stage(&self) -> Stage {
            Stage::Sql
        }

        fn document(&self) -> Digest {
            let mut digester = Digester::default();
            digester.part(b'q', self.text.as_bytes());
            digester.finish()
        }

        fn shape(&self, bound: &[Box<str>]) -> Option<Digest> {
            let mut digester = Digester::default();
            for (at, value) in self.values.iter().enumerate() {
                let name = (at + 1).to_string();
                digester.part(b'n', name.as_bytes());
                if bound.iter().any(|b| **b == *name) {
                    digester.open(b'i', 0);
                } else {
                    digester.part(b'=', value.to_string().as_bytes());
                }
            }
            Some(digester.finish())
        }
    }

    impl Inputs for Asked<'_> {
        fn variable(&self, name: &str, path: &[Box<str>]) -> Option<Value> {
            let at: usize = name.parse().ok()?;
            let value = *self.values.get(at.checked_sub(1)?)?;
            path.is_empty().then_some(Value::Int(value))
        }

        fn session(&self, _name: &str) -> Option<Box<str>> {
            None
        }
    }

    /// Each part as its length and its bytes; the reply opens with `+` and ends with `.`.
    struct Lengths;

    impl Frame for Lengths {
        fn head(&self, out: &mut Vec<u8>) {
            out.push(b'+');
        }

        fn part(&self, text: &[u8], out: &mut Vec<u8>) {
            out.extend_from_slice(&(text.len() as u32).to_be_bytes());
            out.extend_from_slice(text);
        }

        fn end(&self, out: &mut Vec<u8>) {
            out.push(b'.');
        }
    }

    struct Held {
        template: Template,
        run: Run,
        recorder: Arc<Records>,
    }

    impl Servable for Held {
        fn cached(&self) -> bool {
            false
        }

        fn closed(&self) -> bool {
            self.run.closed()
        }
    }

    /// Rows a driver of the test's own gives, already encoded, with the values it was asked with.
    struct Driver {
        asked: Mutex<Vec<Vec<Value>>>,
    }

    struct Ended;

    impl Cancel for Ended {
        fn cancel(&self, _why: Cancelled) {}

        fn untaken(&self) -> bool {
            false
        }
    }

    impl Statements for Driver {
        fn ready(self: Arc<Self>, Bound { values, .. }: Bound) -> Option<Ready> {
            let (give, parts) = mpsc::channel(1);
            let Some(Value::Int(id)) = values.first() else { return None };
            let text = format!("[[{id}]]");
            self.asked.lock().unwrap().push(values);
            let (warnings, joined) = (Vec::new(), Vec::new());
            give.try_send(Part::Done { text: text.into_bytes(), read: 1, rows: 1, warnings, joined }).unwrap();
            Some(Box::new(move |asking| Some(Started { parts, run: Box::new(Ended), taken_by: asking.until }.reading())))
        }

        fn closed(&self) -> bool {
            false
        }
    }

    #[derive(Default)]
    struct Records(Arc<Mutex<Vec<Pending>>>);

    impl Recorder for Records {
        fn record(&self, record: Pending) -> bool {
            self.0.lock().unwrap().push(record);
            true
        }

        fn hold(&self) -> Option<Box<dyn Hold>> {
            Some(Box::new(Records(self.0.clone())))
        }
    }

    impl Hold for Records {
        fn record(self: Box<Self>, record: Pending) {
            self.0.lock().unwrap().push(record);
        }
    }

    /// The client: it stays, and takes all it is sent.
    struct Stays(Vec<u8>);

    impl Client for Stays {
        async fn left(&mut self) {
            std::future::pending::<()>().await;
        }

        async fn send(&mut self, bytes: &[u8]) -> bool {
            self.0.extend_from_slice(bytes);
            true
        }
    }

    fn epochs() -> Epochs {
        let model = ModelVersion { boot: "b".into(), schema: 1 };
        Epochs { model, governance: 1, replicas: 1, hot: 1, views: 1, sources: 1, engine: 1 }
    }

    const TEXT: &str = "SELECT a FROM t WHERE id = $1";

    fn kept(driver: Arc<Driver>, recorder: Arc<Records>) -> Kept<Held> {
        let written = Arc::new(Written::new(&[TEXT], &[], Style::Dollar, 1, None, None).unwrap());
        let slots: Arc<[Slot]> = [Slot::Variable { name: "1".into(), path: [].into(), coerce: Coerce::Int }].into();
        let run = Run { statements: driver, encoder: Arc::new(Texts { list: true }) };
        Kept {
            epochs: Arc::new(epochs()),
            valid_until: None,
            destination: Destination { source_id: "s".into(), pool: "s".into() },
            tables: [].into(),
            role_limit_ms: None,
            served: Held { template: Template::new(written, slots).unwrap(), run, recorder },
            bytes: 0,
        }
    }

    #[tokio::test]
    async fn a_front_that_is_no_listeners_serves_a_kept_read_through_the_core() {
        let org = Arc::new(Org::new("o".into(), Room { entries: 16, bytes: 1 << 20 }));
        org.publish(&epochs());
        let driver = Arc::new(Driver { asked: Mutex::default() });
        let recorder = Arc::new(Records::default());
        let first = Asked { text: TEXT, values: vec![5] };
        assert!(org.keep(&first, "analyst", vec!["1".into()], kept(driver.clone(), recorder.clone())));

        // The caller comes in resolved; another value of a bound place is the same plan.
        let caller = Caller { org: org.clone(), user_id: "u".into(), role: "analyst".into(), session: Arc::new([]) };
        let asked = Asked { text: TEXT, values: vec![7] };
        let plan = caller.org.find(&asked, &caller.role).expect("kept");
        assert!(caller.org.find(&asked, "another role").is_none());
        let other = Asked { text: "SELECT b FROM t WHERE id = $1", values: vec![7] };
        assert!(caller.org.find(&other, &caller.role).is_none());

        let started = Instant::now();
        let mut client = Stays(Vec::new());
        let stopping = pin!(std::future::pending::<()>());
        let mut limits = Limits { until: started + Duration::from_secs(5), client: &mut client, stopping, over: false };
        let mut out = Out::new(Lengths);
        let held = &plan.served;
        let ready = bind(&held.template, &held.run.statements, &asked).expect("bound");
        let mut source = Source::new(65_536, false);
        out.text.extend_from_slice(b"{");
        let (said, read) =
            source.statement(&held.run, ready, None, &mut limits, &mut out).await.ok().expect("answered");
        out.text.extend_from_slice(b"}");
        source.done();
        record(&*held.recorder, pending(&caller, started, 200, Some(said.rows))).ok().unwrap();

        assert_eq!((said.rows, read), (1, 1));
        assert_eq!(*driver.asked.lock().unwrap(), [vec![Value::Int(7)]]);
        let reply = out.rest();
        let body = b"{[[7]]}";
        assert_eq!(reply, [&b"+"[..], &(body.len() as u32).to_be_bytes(), body, b"."].concat());
        let records = recorder.0.lock().unwrap();
        assert_eq!((records.len(), records[0].status, records[0].rows), (1, 200, Some(1)));
        assert_eq!(&*records[0].user_id, "u");
    }

    /// A source of the test's own, which gives rows: two pages of them, then what `ends` says.
    struct Pages {
        refuses: bool,
    }

    struct Paged {
        given: u8,
        refuses: bool,
    }

    fn page(cells: &[i64]) -> Rows {
        Rows::Cells(vec![cells.iter().map(|n| Cell::Int(*n)).collect()])
    }

    impl Statements for Pages {
        fn ready(self: Arc<Self>, bound: Bound) -> Option<Ready> {
            bound.values.is_empty().then_some(())?;
            Some(Box::new(move |asking| {
                assert_eq!(asking.rows, 2, "as many as its front's encoder takes");
                Some(Box::new(Paged { given: 0, refuses: self.refuses }))
            }))
        }

        fn closed(&self) -> bool {
            false
        }
    }

    impl Reading for Paged {
        fn next(&mut self) -> Later<'_, Result<Part, Stopped>> {
            self.given += 1;
            let given = match self.given {
                1 => Ok(Part::Rows(page(&[1, 2]))),
                _ if self.refuses => Err(Stopped::Source(ops_pgexec::Failure::Lost("gone".into()))),
                _ => Ok(Part::Last(page(&[3]))),
            };
            Box::pin(std::future::ready(given))
        }

        fn cancel(&mut self, _why: Cancelled) {}
    }

    /// Rows as no document of the adapter's has them: each a byte of its length and its value.
    struct Packed;

    impl Encoder for Packed {
        fn rows_at_a_time(&self) -> i32 {
            2
        }

        fn open(&self, _zone: Option<&str>) -> Box<dyn Writing> {
            Box::new(Packing(0))
        }

        fn cut_short(&self, _written: bool) -> &'static [u8] {
            b"!"
        }

        fn is_list(&self) -> bool {
            true
        }
    }

    struct Packing(u64);

    impl Writing for Packing {
        fn push(&mut self, rows: Rows, out: &mut Vec<u8>) -> Result<(), Unwritten> {
            self.0 += rows.count();
            let Rows::Cells(columns) = rows else { return Err(Unwritten::Python) };
            for cell in &columns[0] {
                let Cell::Int(n) = cell else { return Err(Unwritten::Python) };
                out.extend_from_slice(&[1, *n as u8]);
            }
            Ok(())
        }

        fn finish(&mut self, _out: &mut Vec<u8>) -> Result<Said, Unwritten> {
            Ok(Said { rows: self.0, ..Said::default() })
        }

        fn is_long(&self, _rows: &Rows) -> bool {
            false
        }

        fn ends_long(&self) -> bool {
            false
        }
    }

    /// Neither knows the other: a source gives rows to a front whose document is not JSON.
    #[tokio::test]
    async fn any_front_s_encoder_writes_the_rows_of_any_source() {
        let written = Arc::new(Written::new(&["SELECT 1"], &[], Style::Dollar, 0, None, None).unwrap());
        let template = Template::new(written, Arc::new([])).unwrap();
        for (refuses, cut_at) in [(false, None), (false, Some(3)), (true, None)] {
            let run = Run { statements: Arc::new(Pages { refuses }), encoder: Arc::new(Packed) };
            assert_eq!((run.is_list(), run.closed(), run.cut_short(true)), (true, false, &b"!"[..]));
            let ready = bind(&template, &run.statements, &Asked { text: "", values: Vec::new() }).expect("bound");
            let mut client = Stays(Vec::new());
            let stopping = pin!(std::future::pending::<()>());
            let until = Instant::now() + Duration::from_secs(5);
            let mut limits = Limits { until, client: &mut client, stopping, over: false };
            let mut out = Out::new(Lengths);
            let mut source = Source::new(2, false);
            let answered = source.statement(&run, ready, cut_at, &mut limits, &mut out).await;
            match (refuses, cut_at) {
                (true, _) => {
                    let stopped = answered.err().expect("it failed");
                    assert!(source.past_first(&stopped), "after its first two rows");
                }
                // It is as long as the row limit: Python looks for the row after.
                (false, Some(_)) => assert!(matches!(answered, Err(Stopped::Python(Why::Cut)))),
                (false, None) => {
                    let (said, read) = answered.ok().expect("answered");
                    assert_eq!((said.rows, read, &*out.text), (3, 3, &[1, 1, 1, 2, 1, 3][..]));
                }
            }
        }
    }

    /// Every statement of a request is bound before any is begun, so a value its source holds no
    /// form of leaves the whole request to Python, with nothing sent.
    #[test]
    fn a_value_its_source_has_no_form_of_is_pythons_before_anything_is_begun() {
        struct Never;

        impl Connections for Never {
            fn lend(self: Arc<Self>) -> Lending {
                panic!("nothing is begun")
            }

            fn closed(&self) -> bool {
                false
            }
        }

        let statements: Arc<dyn Statements> = Arc::new(PgStatements::new(Arc::new(Never)));
        let bound = |text: &str| Bound { text: "SELECT $1".into(), values: vec![Value::Text(text.into())] };
        assert!(statements.clone().ready(bound("a")).is_some());
        assert!(statements.ready(bound("a\0b")).is_none(), "PostgreSQL's text holds no NUL");
    }
}
