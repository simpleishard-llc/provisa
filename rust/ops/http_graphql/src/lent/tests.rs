//! A session's socket, lent over a connection of the test's own. What a RUN reads is PostgreSQL's:
//! tests/unit/test_bolt_lent_socket.py.

use std::collections::HashMap;
use std::io::Read;
use std::net::{Shutdown, TcpListener};
use std::thread;

use packstream_encoder::records::Unnumbered;

use super::*;
use crate::core::call::testing::{began, source, Next, Request};
use crate::core::{Teller, Unwritten, Untold};

const NOTHING: &[u8] = &[0, 3, 0xB1, 0x70, 0xA0, 0, 0];
const PULL_ALL: &[u8] = &[0, 6, 0xB1, 0x3F, 0xA1, 0x81, b'n', 0xFF, 0, 0];

struct Silent;

impl Teller for Silent {
    fn told(&self, _failure: Untold) -> Option<String> {
        None
    }
}

struct Unasked;

impl Registers for Unasked {
    fn ask(&self, _edge: bool, _of: Unnumbered<'_>) -> Result<(), Unwritten> {
        unreachable!("nothing here is a node")
    }

    fn numbers(&self) -> Result<(HashMap<String, i64>, HashMap<String, i64>), Unwritten> {
        unreachable!("nothing here is a node")
    }
}

fn framed(body: &[u8]) -> Vec<u8> {
    [&(body.len() as u16).to_be_bytes()[..], body, &[0, 0]].concat()
}

/// The two ends of a connection.
fn ends() -> (TcpStream, TcpStream) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
    (client, listener.accept().unwrap().0)
}

fn terms(under: u64) -> Terms {
    Terms { under, access: None, ends: None, asked_until: None }
}

/// A session lent its socket, with the answer of `request` open when there is one.
struct Session {
    adapter: Arc<Adapter>,
    terms: Terms,
    talk: Talk,
    timeout: Duration,
    request: Option<Request>,
    cut: bool,
}

impl Session {
    fn new() -> Self {
        let adapter = Arc::new(Adapter::new("s", Arc::new(Silent)));
        adapter.under(7);
        Self { adapter, terms: terms(7), talk: Talk::default(), timeout: Duration::from_secs(10), request: None, cut: false }
    }

    fn with(request: Request) -> Self {
        Self { request: Some(request), ..Self::new() }
    }

    fn serve(self, socket: &TcpStream, unread: &[u8]) -> Back<Unasked> {
        let open = self.request.as_ref().map(|request| {
            let mut answer = began(request).begun();
            answer.read_whole();
            Open {
                answer,
                stop: request.stop.clone(),
                facts: Arc::new(()),
                registers: Arc::new(Unasked),
                begun: Instant::now(),
                qid: self.talk.last_qid,
                told: true,
                words: Arc::new(Words { fields: [0x90].into(), cut: self.cut.then(|| [0x91, 0x01].into()), whole: true }),
                live: Adapter::live(&self.adapter, &request.stop),
            }
        });
        let lent = Lent {
            adapter: &self.adapter,
            grants: &Grants::default(),
            terms: self.terms,
            major: 5,
            org: "o".into(),
            timeout: self.timeout,
            traced: false,
            registers: || Arc::new(Unasked),
            talk: self.talk,
            open,
            sending: Sending::to(socket),
        };
        lent.serve(unread.to_vec())
    }
}

/// What the client got up to where the socket was given back, its bookmarks left out.
fn told(back: &Back<Unasked>, client: &mut TcpStream, server: TcpStream) -> Vec<u8> {
    drop(server);
    let mut got = Vec::new();
    client.read_to_end(&mut got).unwrap();
    got.extend_from_slice(&back.unsent);
    while let Some(at) = got.windows(8).position(|at| at == b"provisa:") {
        assert!(got[at + 8..at + 40].iter().all(u8::is_ascii_hexdigit));
        got.drain(at..at + 40);
    }
    got
}

fn summary_of(entries: &[&[u8]], lost: usize) -> Vec<u8> {
    let body = [&[0xB1, 0x70, 0xA0 | entries.len() as u8][..], &entries.concat()].concat();
    [&((body.len() + lost) as u16).to_be_bytes()[..], &body, &[0, 0]].concat()
}

const ENDED: &[u8] = b"\x88has_more\xC2";
const MORE: &[u8] = b"\x88has_more\xC3";
const LAST: &[u8] = b"\x86t_last\x00";
const TYPE: &[u8] = b"\x84type\x81r";
const BOOKMARK: &[u8] = b"\x88bookmark\xD0\x28";

#[test]
fn a_message_is_read_however_it_is_cut() {
    let (mut client, server) = ends();
    let begin = framed(b"\xB1\x11\xA2\x82db\x84home\x84mode\x81r");
    // In two chunks, as a client may send any.
    let commit = [0, 1, 0xB0, 0, 1, 0x12, 0, 0];
    let sent = [&begin[..], &commit].concat();
    let writes = client.try_clone().unwrap();
    let sends = thread::spawn(move || {
        for byte in sent.chunks(1) {
            (&writes).write_all(byte).unwrap();
            thread::sleep(Duration::from_millis(1));
        }
        writes.shutdown(Shutdown::Write).unwrap();
    });
    let back = Session::new().serve(&server, b"");
    sends.join().unwrap();
    assert!(back.unread.is_empty() && matches!(back.left, Left::Nothing));
    assert_eq!(back.talk, Talk::default());
    assert_eq!(told(&back, &mut client, server), [NOTHING, &summary_of(&[BOOKMARK], 40)].concat());
}

/// Python reads each byte of a long message once; read here to its end, each would be looked at again
/// at every read of the socket.
#[test]
fn a_long_message_is_given_back_before_its_end() {
    let (client, server) = ends();
    server.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
    let begin = framed(b"\xB1\x11\xA1\x82db\x84home");
    let chunk = [&16_384u16.to_be_bytes()[..], &[0x41; 16_384]].concat();
    let long = chunk.repeat(256);
    let sent = [&begin[..], &long].concat();
    let whole = sent.clone();
    // Its end never comes, and the client waits.
    let (gone, goes) = std::sync::mpsc::channel::<()>();
    let sends = thread::spawn(move || {
        let _ = (&client).write_all(&sent);
        let _ = goes.recv();
    });
    let back = Session::new().serve(&server, b"");
    assert!(matches!(back.left, Left::Nothing));
    assert!(back.talk.in_tx, "the message before it was answered");
    let held = back.unread.len();
    assert!(held > 0 && held <= MOST_PART + READ, "{held} bytes");
    assert_eq!(back.unread, whole[begin.len()..begin.len() + held]);
    drop((gone, server));
    sends.join().unwrap();
}

#[test]
fn a_message_that_is_pythons_is_given_back_as_it_was_sent() {
    let run = framed(b"\xB3\x10\x88RETURN 1\xA0\xA0");
    for pythons in [
        framed(b"\xB0\x02"),           // GOODBYE
        framed(b"\xB1\x01\xA0"),       // HELLO
        framed(b"\xB1\x11\xA1\x82db\x01"), // a database that is no name
        // Text that is not UTF-8, in what a BEGIN says beside its database.
        framed(b"\xB1\x11\xA1\x84mode\x81\xFF"),
        framed(b"\xB1\x11\xA1\x89bookmarks\x92\x81a\x81\xFF"),
        framed(b"\xB1\x11\xA1\x8Btx_metadata\xA1\x81\xFF\x01"),
        framed(b"\xB1\x3F\xA0"),       // a PULL with nothing open
        framed(b"\xB1\x2F\xA0"),       // a DISCARD, too
        framed(b"\xB1"),
        vec![0, 0],
    ] {
        let (mut client, server) = ends();
        let sent = [&framed(b"\xB1\x11\xA1\x82db\x84home"), &pythons[..], &run].concat();
        let back = Session::new().serve(&server, &sent);
        assert_eq!(back.unread, [&pythons[..], &run].concat());
        let begins = Some("home".into());
        assert_eq!(back.talk, Talk { in_tx: true, begins, next_qid: 0, last_qid: None });
        assert_eq!(told(&back, &mut client, server), NOTHING);
    }
}

#[test]
fn what_a_begin_says_beside_its_database_is_passed_over() {
    let (mut client, server) = ends();
    // A list of bookmarks, a map with a byte array, which is no text, and a structure.
    let begin = b"\xB1\x11\xA3\x89bookmarks\x91\x81a\x8Btx_metadata\xA2\x81b\xCC\x01\xFF\x81d\xB1D\x05\x82db\x84home";
    let back = Session::new().serve(&server, &[&framed(begin)[..], &framed(b"\xB0\x02")].concat());
    assert_eq!(back.talk.begins, Some("home".into()));
    assert_eq!(told(&back, &mut client, server), NOTHING);
}

#[test]
fn a_run_with_no_kept_read_is_handed_over_with_why() {
    let (_client, server) = ends();
    let run = b"\xB3\x10\x88RETURN 1\xA0\xA0";
    let back = Session::new().serve(&server, &[&framed(run)[..], PULL_ALL].concat());
    assert!(matches!(&back.left, Left::Run(message, Short::Python(Why::Database)) if message == run));
    assert_eq!(back.unread, PULL_ALL);
}

#[test]
fn a_run_under_other_terms_is_not_looked_at() {
    let run = framed(b"\xB3\x10\x88RETURN 1\xA0\xA0");
    let watch = Arc::new(Watch::default());
    let planes = Arc::new(Planes::new("p", "h", "o"));
    let stamps = |org| ops_token::Grants { platform: 1, home: 2, org };
    let access = |grants| Some(Access { watch: watch.clone(), planes: planes.clone(), grants });
    assert!(watch.current(&planes, Moment::now()).is_none());
    for (schema, stamp) in [("p", 1), ("h", 2), ("o", 3)] {
        watch.saw(schema, stamp, 5_000_000_000, Moment::now());
    }
    let holds = |terms: Terms| {
        let (_client, server) = ends();
        let back = Session { terms, ..Session::new() }.serve(&server, &run);
        assert_eq!(back.unread.is_empty(), matches!(back.left, Left::Run(..)));
        back.unread.is_empty()
    };
    let now = || UnixSeconds::try_from(SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs()).unwrap();
    assert!(holds(terms(7)));
    assert!(!holds(terms(6)), "the model moved");
    assert!(holds(Terms { ends: Some(now() + 60), ..terms(7) }));
    assert!(!holds(Terms { ends: Some(now()), ..terms(7) }), "its credential ended");
    assert!(holds(Terms { asked_until: Some(Instant::now() + Duration::from_secs(60)), ..terms(7) }));
    assert!(!holds(Terms { asked_until: Some(Instant::now()), ..terms(7) }), "a directory is to be asked");
    assert!(holds(Terms { access: access(stamps(3)), ..terms(7) }));
    assert!(!holds(Terms { access: access(stamps(2)), ..terms(7) }), "a grant changed");
    let late = Some(now() + 60);
    assert!(!holds(Terms { access: access(stamps(3)), ends: late, ..terms(7) }), "by the control plane's clock");
    let elsewhere = Access { watch: watch.clone(), planes: Arc::new(Planes::new("p", "h", "q")), grants: stamps(3) };
    assert!(!holds(Terms { access: Some(elsewhere), ..terms(7) }), "not read");
}

#[test]
fn a_model_that_moves_while_the_client_is_silent_is_seen_by_its_next_run() {
    let (client, server) = ends();
    let session = Session::new();
    let adapter = session.adapter.clone();
    let waits = thread::spawn(move || session.serve(&server, b""));
    thread::sleep(Duration::from_millis(50));
    adapter.under(8);
    let run = framed(b"\xB3\x10\x88RETURN 1\xA0\xA0");
    (&client).write_all(&run).unwrap();
    assert_eq!(waits.join().unwrap().unread, run);
}

/// What a session rests on is looked at once a RUN can be answered, not while what comes before it
/// still waits for the client to take it.
#[test]
fn a_model_that_moves_while_an_answer_waits_for_its_client_is_seen_by_the_next_run() {
    let (mut client, server) = ends();
    let adapter = Session::new().adapter;
    let lent = adapter.clone();
    let run = framed(b"\xB3\x10\x88RETURN 1\xA0\xA0");
    let sent = run.clone();
    // More than both ends of the connection hold.
    let before = vec![7; 32 << 20];
    let waits = thread::spawn(move || {
        let mut sending = Sending::to(&server);
        sending.bytes = before;
        let lent = Lent {
            adapter: &lent,
            grants: &Grants::default(),
            terms: terms(7),
            major: 5,
            org: "o".into(),
            timeout: Duration::from_secs(10),
            traced: false,
            registers: || Arc::new(Unasked),
            talk: Talk::default(),
            open: None,
            sending,
        };
        let back = lent.serve(sent);
        (back.unread, matches!(back.left, Left::Nothing))
    });
    thread::sleep(Duration::from_millis(300));
    assert!(!waits.is_finished(), "it waits for its client");
    adapter.under(8);
    let mut got = Vec::new();
    client.read_to_end(&mut got).unwrap();
    assert_eq!(got.len(), 32 << 20);
    assert_eq!(waits.join().unwrap(), (run, true));
}

/// A socket is given back with no time limit of an answer's left on it.
#[test]
fn a_socket_given_back_waits_for_its_client_as_it_did() {
    let many: Vec<i64> = (1_000_000_000..1_002_000_000).collect();
    let (request, _heard) = source([Next::Last(many)]);
    let (_client, server) = ends();
    let back = Session { timeout: Duration::from_millis(300), ..Session::with(request) }.serve(&server, PULL_ALL);
    assert!(matches!(back.left, Left::Failed { .. }));
    assert_eq!(server.write_timeout().unwrap(), None);
}

#[test]
fn an_open_answer_is_pulled_as_python_says_it() {
    let (request, _heard) = source([Next::Rows(vec![1, 2]), Next::Last(vec![3])]);
    let (mut client, server) = ends();
    let two = framed(b"\xB1\x3F\xA2\x81n\x02\x83qid\xFF");
    let session = Session::with(request);
    let adapter = session.adapter.clone();
    let back = session.serve(&server, &[&two[..], PULL_ALL, &framed(b"\xB0\x02")].concat());
    assert!(back.open.is_none());
    let got = told(&back, &mut client, server);
    let more = summary_of(&[MORE, LAST, TYPE], 0);
    let last = summary_of(&[ENDED, LAST, TYPE, BOOKMARK], 40);
    assert_eq!(got, [b"1;2;", &more[..], b"3;", &last].concat());
    assert_eq!(adapter.take_egress(), HashMap::from([("o".into(), got.len() as u64 + 40)]));
}

#[test]
fn a_transactions_answer_is_known_by_its_number_and_ends_without_a_bookmark() {
    let (mut request, _heard) = source([Next::Rows(vec![1, 2]), Next::Last(vec![3])]);
    request.limit = Some(2);
    let talk = Talk { in_tx: true, begins: None, next_qid: 5, last_qid: Some(4) };
    let (mut client, server) = ends();
    let pull = |qid| framed(&[0xB1, 0x3F, 0xA1, 0x83, b'q', b'i', b'd', qid]);
    let session = Session { talk: talk.clone(), cut: true, ..Session::with(request) };
    let back = session.serve(&server, &[pull(4), pull(3)].concat());
    assert_eq!((&back.talk, &back.unread), (&talk, &pull(3)));
    let last = summary_of(&[ENDED, LAST, TYPE, b"\x8Dnotifications\x91\x01"], 0);
    assert_eq!(told(&back, &mut client, server), [b"1;2;", &last[..]].concat());
}

#[test]
fn an_open_answer_goes_with_the_message_that_is_pythons() {
    for pythons in [&b"\xB3\x10\x88RETURN 1\xA0\xA0"[..], b"\xB0\x0F", b"\xB0\x12", b"\xB1\x2F\xA1\x81n\x01", b"\xB1\x3F\xA1\x83qid\x02"] {
        let (request, _heard) = source([Next::Last(vec![1, 2])]);
        let (_client, server) = ends();
        let back = Session::with(request).serve(&server, &framed(pythons));
        assert_eq!(back.unread, framed(pythons));
        assert_eq!(back.open.expect("open").answer.rows(), Some(2));
    }
}

#[test]
fn a_pull_under_other_terms_is_pythons_and_its_answer_stays_open() {
    let (request, _heard) = source([Next::Last(vec![1, 2])]);
    let (_client, server) = ends();
    let back = Session { terms: terms(6), ..Session::with(request) }.serve(&server, PULL_ALL);
    assert!(back.open.is_some() && back.unread == PULL_ALL && back.unsent.is_empty());
}

#[test]
fn a_discarded_answer_is_recorded_with_what_was_given() {
    let (request, _heard) = source([Next::Last(vec![1, 2])]);
    let (mut client, server) = ends();
    let one = framed(b"\xB1\x3F\xA1\x81n\x01");
    let sent = [&one[..], &framed(b"\xB1\x2F\xA1\x81n\xFF"), &framed(b"\xB0\x02")].concat();
    let back = Session::with(request.again()).serve(&server, &sent);
    assert!(back.open.is_none());
    assert_eq!(request.records(), [("whole", 200, Some(1))]);
    let got = told(&back, &mut client, server);
    assert!(got.ends_with(&summary_of(&[ENDED, BOOKMARK], 40)));
}

#[test]
fn a_stopping_server_ends_an_open_answer() {
    let (request, _heard) = source([Next::Last(vec![1, 2])]);
    let (client, server) = ends();
    let session = Session::with(request);
    let adapter = session.adapter.clone();
    let waits = thread::spawn(move || session.serve(&server, b""));
    thread::sleep(Duration::from_millis(50));
    adapter.expire();
    (&client).write_all(PULL_ALL).unwrap();
    let back = waits.join().unwrap();
    assert!(back.unread.is_empty() && back.open.is_none());
    assert!(matches!(back.left, Left::Failed { .. }));
}

#[test]
fn a_client_that_takes_nothing_holds_an_answer_no_longer_than_a_request_lasts() {
    // More than both ends of the connection hold.
    let many: Vec<i64> = (1_000_000_000..1_002_000_000).collect();
    let (request, _heard) = source([Next::Last(many)]);
    let (mut client, server) = ends();
    let back = Session { timeout: Duration::from_millis(300), ..Session::with(request) }.serve(&server, PULL_ALL);
    assert!(matches!(back.left, Left::Failed { .. }) && back.open.is_none());
    assert!(!back.unsent.is_empty(), "what is left of it comes before the failure");
    let got = told(&back, &mut client, server);
    let rows = got.len() / 11;
    assert_eq!((got.len() % 11, &got[..11], rows % 1024), (0, &b"1000000000;"[..], 0));
}
