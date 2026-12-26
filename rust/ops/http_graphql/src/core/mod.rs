// REQ-2404: the core every front of the adapter uses (docs/arch/compiled-operations.md, section 8).
//
// It finds a kept read by the name its front gives the request, for a caller its front resolved;
// binds each statement from the values its front reads; runs it on its source; writes its rows
// with the encoder its front gave, in the frames its front writes; and hands its audit records to
// the queue before the first byte is sent. It names no protocol: each front reads its own
// requests and writes its own documents around the rows.

pub mod file;
pub mod org;
pub mod out;
pub mod record;
pub mod replicas;
pub mod run;
pub mod source;
pub mod why;

pub use file::{param, CellEncoder, CellWriting, FileRead};
pub use org::{Caller, Named, Org, Servable};
pub use out::{Frame, Out};
pub use record::{pending, record, Meter, Pending, Recorder};
pub use replicas::{judged, Judged, Judges, Replica};
pub use run::{Client, Limits};
pub use source::{
    bind, Cancel, Connection, Connections, Encoder, Fault, Lending, Part, Ready, Run, Said, Saying, Short, Source,
    Started, Statements, Stopped, Teller, Thrown, Untold, Unwritten, Writing,
};
pub use why::{Passes, Why};

#[cfg(test)]
mod tests {
    //! A front of the test's own: a statement named by its text, values by their place, and a
    //! reply framed as length-prefixed parts. Nothing in it is a request the listener reads.

    use std::pin::pin;
    use std::sync::{Arc, Mutex};
    use std::time::{Duration, Instant};

    use ops_bind::{Coerce, Inputs, Slot, Style, Template, Value, Written};
    use ops_pgexec::Cancelled;
    use ops_plans::{Destination, Digest, Digester, Epochs, Kept, ModelVersion, Room, Stage};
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
        fn start(&self, values: Vec<Value>, until: Instant) -> Option<Started> {
            let (give, parts) = mpsc::channel(1);
            let Some(Value::Int(id)) = values.first() else { return None };
            let text = format!("[[{id}]]");
            self.asked.lock().unwrap().push(values);
            let (warnings, joined) = (Vec::new(), Vec::new());
            give.try_send(Part::Done { text: text.into_bytes(), read: 1, rows: 1, warnings, joined }).unwrap();
            Some(Started { parts, run: Box::new(Ended), taken_by: until })
        }

        fn closed(&self) -> bool {
            false
        }
    }

    #[derive(Default)]
    struct Records(Mutex<Vec<Pending>>);

    impl Recorder for Records {
        fn record(&self, record: Pending) -> bool {
            self.0.lock().unwrap().push(record);
            true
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
        let run = Run::Python { statements: driver, list: true };
        Kept {
            epochs: Arc::new(epochs()),
            valid_until: None,
            destination: Destination { source_id: "s".into(), pool: "s".into() },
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
        let ready = bind(&held.template, &held.run, &asked).expect("bound");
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
}
