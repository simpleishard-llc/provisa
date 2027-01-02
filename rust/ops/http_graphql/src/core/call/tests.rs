//! A call, over the source and the request of testing.rs.

use std::sync::mpsc::{channel, Receiver as Heard, Sender as Says};
use std::thread;
use std::time::Duration;

use ops_sqliteexec::File;

use super::super::source::{Connections, Lending};
use super::super::{FileStatements, Fault, PgStatements};
use super::testing::{began, source, Next, Queue, Request, WAIT};
use super::*;

/// What the source said, up to its being let go.
fn said(heard: &Heard<&'static str>) -> Vec<&'static str> {
    let mut said = Vec::new();
    while said.last() != Some(&"let go") {
        said.push(heard.recv_timeout(WAIT).expect("its connection is given back"));
    }
    said
}

/// Takes `most` rows at a time to the end: what each gave, and whether the limit cut the answer.
fn all(mut answer: Answering, most: u64) -> (Vec<String>, bool) {
    let mut given = Vec::new();
    loop {
        let Taken { bytes, rows, rest, cut } = answer.take(most).ok().expect("taken");
        let text = String::from_utf8(bytes).unwrap();
        assert_eq!(text.matches(';').count() as u64, rows);
        given.push(text);
        match rest {
            Some(rest) => answer = rest,
            None => return (given, cut),
        }
    }
}

#[test]
fn rows_are_taken_by_number_across_the_batches_they_came_in() {
    let five = || [Next::Rows(vec![1, 2]), Next::Rows(vec![3, 4]), Next::Last(vec![5])];
    for (most, given) in [(1, vec!["1;", "2;", "3;", "4;", "5;"]), (3, vec!["1;2;", "3;4;", "5;"]), (u64::MAX, vec!["1;2;", "3;4;", "5;"])] {
        let (request, heard) = source(five());
        assert_eq!(all(began(&request), most), (given.into_iter().map(str::to_owned).collect(), false));
        assert_eq!(said(&heard), ["let go"], "a statement read to its end is not ended");
        assert_eq!(request.records(), [("whole", 200, Some(5))]);
        let records = request.queue.records.lock().unwrap();
        assert_eq!((&*records[0].1.user_id, records[0].1.query_text.as_deref()), ("u", Some("as sent")));
    }
}

/// PostgreSQL says a statement has ended after its last rows, with none.
#[test]
fn the_last_rows_say_that_none_are_left_when_their_number_is_a_batchs() {
    let (request, _heard) = source([Next::Rows(vec![1, 2]), Next::Rows(vec![3, 4]), Next::Last(vec![])]);
    assert_eq!(all(began(&request), 2).0, ["1;2;", "3;4;"]);
    let (request, _heard) = source([Next::Last(vec![])]);
    assert_eq!(all(began(&request), 2).0, [""]);
    assert_eq!(request.records(), [("whole", 200, Some(0))]);
}

#[test]
fn a_short_answers_connection_is_given_back_before_its_rows_are() {
    let (request, heard) = source([Next::Rows(vec![1]), Next::Last(vec![])]);
    let answer = began(&request);
    assert_eq!(heard.try_iter().collect::<Vec<_>>(), ["let go"]);
    assert!(answer.take(1).ok().unwrap().rest.is_none());
}

#[test]
fn an_answer_is_cut_only_when_a_row_past_its_limit_came() {
    let three = || [Next::Rows(vec![1, 2]), Next::Last(vec![3])];
    for (limit, given, cut, record) in [
        (4, vec!["1;2;", "3;"], false, ("whole", 200, Some(3))),
        (3, vec!["1;2;", "3;"], false, ("whole", 200, Some(3))),
        (2, vec!["1;2;"], true, ("cut", 200, Some(2))),
        (1, vec!["1;"], true, ("cut", 200, Some(1))),
    ] {
        let (request, heard) = source(three());
        let request = Request { limit: Some(limit), ..request };
        let given: Vec<_> = given.into_iter().map(str::to_owned).collect();
        assert_eq!(all(began(&request), 100), (given, cut), "{limit}");
        assert_eq!(request.records(), [record], "{limit}");
        assert_eq!(said(&heard).last(), Some(&"let go"));
    }
}

/// The client is told that the answer was cut with its last rows, however it takes them.
#[test]
fn the_cut_is_said_with_the_last_rows() {
    let (request, _heard) = source([Next::Rows(vec![1, 2]), Next::Last(vec![3])]);
    let request = Request { limit: Some(2), ..request };
    let first = began(&request).take(1).ok().unwrap();
    assert!(!first.cut && request.records().is_empty());
    let last = first.rest.expect("one more").take(1).ok().unwrap();
    assert!(last.cut && last.rest.is_none());
}

#[test]
fn a_dropped_answer_ends_its_statement_and_is_recorded_with_what_was_given() {
    let (request, heard) = source([Next::Rows(vec![1, 2]), Next::Rows(vec![3, 4]), Next::Hangs]);
    let taken = began(&request).take(1).ok().unwrap();
    assert!(request.records().is_empty());
    drop(taken.rest);
    assert_eq!(request.records(), [("whole", 200, Some(1))]);
    assert_eq!(said(&heard), ["ended", "let go"]);
}

fn cut_short(stopped: &Stopped, why: Failure) -> bool {
    matches!(stopped, Stopped::Source(failure) if *failure == why)
}

/// Nobody takes its rows: the connection is given back at the deadline all the same.
#[test]
fn an_answer_left_untaken_lets_its_connection_go_at_its_deadline() {
    let (request, heard) = source([Next::Rows(vec![1, 2]), Next::Rows(vec![3, 4]), Next::Rows(vec![5, 6]), Next::Hangs, Next::Last(vec![7])]);
    let request = Request { lasts: Duration::from_millis(100), ..request };
    let answer = began(&request);
    assert_eq!(said(&heard), ["cancelled", "let go"]);
    // Rows it holds are given no more, as a PULL that comes late sends none.
    assert!(answer.take(1).err().is_some_and(|why| cut_short(&why, Failure::Deadline)));
    assert_eq!(request.records(), [("whole", 500, Some(0))]);
}

#[test]
fn a_stop_ends_a_statement_that_is_running_or_waits_for_its_rows_to_be_taken() {
    let (request, heard) = source([Next::Hangs, Next::Rows(vec![1, 2]), Next::Last(vec![])]);
    let stop = request.stop.clone();
    let stops = thread::spawn(move || {
        thread::sleep(Duration::from_millis(50));
        stop.cancel(Cancelled::ClientGone);
        stop.cancel(Cancelled::Deadline);
    });
    assert!(matches!(request.answer(), Err(Short::Failed(0, Fault::Statement(Failure::ClientGone)))));
    stops.join().unwrap();
    assert_eq!(said(&heard), ["cancelled", "let go"]);
    assert!(request.records().is_empty(), "Python records a read that gave nothing");

    let (request, heard) = source([Next::Rows(vec![1, 2]), Next::Rows(vec![3, 4]), Next::Rows(vec![5, 6]), Next::Hangs, Next::Last(vec![7])]);
    let rest = began(&request).take(1).ok().unwrap().rest.expect("more");
    request.stop.cancel(Cancelled::Deadline);
    assert_eq!(said(&heard), ["cancelled", "let go"]);
    assert!(rest.take(1).err().is_some_and(|why| cut_short(&why, Failure::Deadline)));
    assert_eq!(request.records(), [("whole", 500, Some(1))]);
}

/// PostgreSQL's connection is closed when a cancel is sent for a statement it has ended.
#[test]
fn a_stop_sends_no_cancel_for_a_statement_that_has_ended() {
    let (request, heard) = source([Next::Rows(vec![1, 2]), Next::Rows(vec![3, 4]), Next::Rows(vec![5, 6]), Next::Last(vec![7])]);
    let answer = began(&request);
    // Two batches wait to be taken, and the source has said its last.
    thread::sleep(Duration::from_millis(50));
    request.stop.cancel(Cancelled::ClientGone);
    assert_eq!(said(&heard), ["let go"]);
    assert!(answer.take(1).err().is_some_and(|why| cut_short(&why, Failure::ClientGone)));
}

/// A source with no connection free, which says when nobody waits for one any more.
struct NoneFree(Says<&'static str>);

struct Waits(Says<&'static str>);

impl Drop for Waits {
    fn drop(&mut self) {
        self.0.send("let go").unwrap();
    }
}

impl Connections for NoneFree {
    fn lend(self: Arc<Self>) -> Lending {
        let waits = Waits(self.0.clone());
        Box::pin(async move {
            let _waits = waits;
            std::future::pending().await
        })
    }

    fn closed(&self) -> bool {
        false
    }
}

/// Python would run it again: a read that was stopped is never Python's.
#[test]
fn a_stop_or_the_deadline_ends_the_wait_for_a_connection() {
    for (stops, why) in [(Some(Cancelled::Deadline), Failure::Deadline), (Some(Cancelled::ClientGone), Failure::ClientGone), (None, Failure::Deadline)] {
        let (says, heard) = channel();
        let request = Request::of(Arc::new(PgStatements::new(Arc::new(NoneFree(says)))));
        let request = Request { lasts: if stops.is_some() { WAIT } else { Duration::from_millis(50) }, ..request };
        if let Some(why) = stops {
            request.stop.cancel(why);
        }
        let failed = request.answer().err().expect("no connection came");
        assert!(matches!(failed, Short::Failed(0, Fault::Statement(failure)) if failure == why));
        // One told to stop before it began asks for none.
        assert_eq!(said(&heard), ["let go"]);
    }
}

#[test]
fn rows_read_before_a_failure_are_given_first() {
    let (request, heard) = source([Next::Rows(vec![1, 2]), Next::Fails]);
    let taken = began(&request).take(10).ok().unwrap();
    assert_eq!((&*taken.bytes, taken.rows), (&b"1;2;"[..], 2));
    let failed = taken.rest.expect("it did not end well").take(10).err().expect("failed");
    assert!(cut_short(&failed, Failure::Lost("gone".into())));
    assert_eq!(request.records(), [("whole", 500, Some(2))]);
    assert_eq!(said(&heard).last(), Some(&"let go"));
}

#[test]
fn what_only_python_reads_is_pythons_and_leaves_no_record_while_nothing_was_given() {
    for (script, why) in [(vec![Next::Text], Why::Rows), (vec![Next::Last(vec![-1])], Why::Rows)] {
        let (request, heard) = source(script);
        assert!(matches!(request.answer(), Err(Short::Python(said)) if said == why));
        assert_eq!(said(&heard).last(), Some(&"let go"));
        assert!(request.records().is_empty());
    }
    // Its second batch is one only Python writes: known before the first is given.
    let (request, _heard) = source([Next::Rows(vec![1, 2]), Next::Last(vec![-1])]);
    let taken = began(&request).take(0).ok().unwrap();
    assert_eq!(taken.rows, 0);
    let taken = taken.rest.unwrap().take(2).ok().unwrap();
    assert!(matches!(taken.rest.unwrap().take(2), Err(Stopped::Python(Why::Rows))));
    assert_eq!(request.records(), [("whole", 500, Some(2))], "rows were given: it is recorded");

    let (request, _heard) = source([Next::Last(vec![1])]);
    let request = Request { queue: Arc::new(Queue { shut: true, ..Queue::default() }), ..request };
    assert!(matches!(request.answer(), Err(Short::Python(Why::Unrecorded))));
    // Its one run was taken already: its source is closed.
    let (request, _heard) = source([Next::Last(vec![1])]);
    began(&request);
    assert!(matches!(request.answer(), Err(Short::Python(Why::Closed))));
}

/// Two answers of one client may need two connections: the first is read to its end for the second.
#[test]
fn an_answer_read_whole_gives_its_connection_back_and_is_taken_as_before() {
    let four = || [Next::Rows(vec![1, 2]), Next::Rows(vec![3, 4]), Next::Rows(vec![5, 6]), Next::Last(vec![7])];
    for (limit, given, cut) in [(None, ["2;3;4;", "5;6;7;"], false), (Some(5), ["2;3;4;", "5;"], true)] {
        let (request, heard) = source(four());
        let request = Request { limit, ..request };
        let mut rest = began(&request).take(1).ok().unwrap().rest.expect("more");
        rest.read_whole();
        assert_eq!(said(&heard).last(), Some(&"let go"));
        assert!(request.records().is_empty(), "its client has not asked for the rest");
        assert_eq!(all(rest, 3), (given.map(str::to_owned).to_vec(), cut));
        let (name, rows) = if cut { ("cut", 5) } else { ("whole", 7) };
        assert_eq!(request.records(), [(name, 200, Some(rows))]);
    }
    // What broke it is said after the rows before it.
    let (request, _heard) = source([Next::Rows(vec![1, 2]), Next::Rows(vec![3, 4]), Next::Fails]);
    let mut answer = began(&request);
    answer.read_whole();
    let taken = answer.take(3).ok().unwrap();
    assert_eq!(taken.bytes, b"1;2;3;");
    let taken = taken.rest.unwrap().take(3).ok().unwrap();
    assert_eq!(taken.bytes, b"4;");
    assert!(cut_short(&taken.rest.unwrap().take(1).err().unwrap(), Failure::Lost("gone".into())));
    assert_eq!(request.records(), [("whole", 500, Some(4))]);
}

#[test]
fn rows_its_client_wants_none_of_are_read_and_not_counted() {
    let (request, _heard) = source([Next::Rows(vec![1, 2]), Next::Last(vec![3, 4])]);
    let taken = began(&request).skip(1).ok().unwrap();
    let taken = taken.rest.unwrap().take(2).ok().unwrap();
    assert_eq!(taken.bytes, b"2;");
    let taken = taken.rest.unwrap().take(1).ok().unwrap();
    assert_eq!(taken.bytes, b"3;");
    assert!(taken.rest.unwrap().skip(u64::MAX).ok().unwrap().rest.is_none());
    assert_eq!(request.records(), [("whole", 200, Some(2))]);
}

/// Python cannot answer it any more, so that it failed is recorded here.
#[test]
fn an_answer_its_client_was_told_of_records_a_failure_before_any_row() {
    let (request, _heard) = source([Next::Rows(vec![1, 2]), Next::Last(vec![-1])]);
    let rest = began(&request).begun().skip(2).ok().unwrap().rest.unwrap();
    assert!(matches!(rest.take(2), Err(Stopped::Python(Why::Rows))));
    assert_eq!(request.records(), [("whole", 500, Some(0))]);
}

#[test]
fn an_answer_whose_deadline_passed_in_its_clients_hands_is_recorded_as_a_failure() {
    let (request, heard) = source([Next::Rows(vec![1, 2]), Next::Rows(vec![3, 4]), Next::Hangs]);
    began(&request).take(1).ok().unwrap().rest.unwrap().expired();
    assert_eq!(request.records(), [("whole", 500, Some(1))]);
    assert_eq!(said(&heard), ["ended", "let go"]);
}

/// The thread that waits for it is told, and the loop serves the next.
#[test]
fn a_read_that_breaks_ends_alone() {
    let (request, _heard) = source([Next::Panics]);
    assert!(matches!(request.answer(), Err(Short::Failed(0, Fault::Statement(Failure::Lost(_))))));
    let (request, _heard) = source([Next::Last(vec![1])]);
    assert_eq!(all(began(&request), 1).0, ["1;"]);
}

/// A file read by the adapter's own driver, by many threads at once: a real source behind the call.
/// It lends each a connection, since a read that finds none free is Python's.
#[test]
fn many_threads_read_a_file_through_one_loop() {
    const THREADS: i64 = 16;
    const COUNTED: &str = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < $1) SELECT i FROM n";
    let path = std::env::temp_dir().join(format!("adapter-call-{}.sqlite", std::process::id()));
    std::fs::write(&path, b"").unwrap();
    let file = Arc::new(File::new(path.clone(), THREADS as usize).unwrap());
    let reads: Vec<_> = (1..=THREADS)
        .map(|value| {
            let request = Request { text: COUNTED, value, ..Request::of(Arc::new(FileStatements::new(file.clone()))) };
            thread::spawn(move || {
                for most in [1, 3, 100] {
                    let expected: String = (1..=value).map(|n| format!("{n};")).collect();
                    let (given, cut) = all(began(&request), most);
                    assert_eq!((given.concat(), cut), (expected, false));
                }
                assert_eq!(request.records(), [("whole", 200, Some(value as u64)); 3]);
            })
        })
        .collect();
    for read in reads {
        read.join().unwrap();
    }
    std::fs::remove_file(path).unwrap();
}
