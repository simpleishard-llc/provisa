// REQ-2445: the listener's event loop is a serving thread of the module's runtime, never one of its
// pool's. One test: the runtime's threads are the process's.
#![cfg(unix)]

use std::net::{TcpListener, TcpStream};
use std::sync::mpsc::channel;
use std::thread;
use std::time::{Duration, Instant};

use ops_listener::Listener;

const WAIT: Duration = Duration::from_secs(10);

fn until(what: &str, mut done: impl FnMut() -> bool) {
    let end = Instant::now() + WAIT;
    while !done() {
        assert!(Instant::now() < end, "{what}");
        thread::sleep(Duration::from_millis(5));
    }
}

#[test]
fn the_listener_serves_on_a_thread_of_the_runtimes_and_leaves_a_pool_of_one_free() {
    assert_eq!(ops_runtime::threads(), 0);
    let socket = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = socket.local_addr().unwrap();
    let listener = Listener::start(vec![socket], None, None, Duration::from_secs(5)).unwrap();
    assert_eq!(ops_runtime::threads(), 1, "the serving thread, and no pool");

    // Every thread of the pool but one is held: what is left is a pool of one.
    let cores = thread::available_parallelism().unwrap().get();
    let (holding, held) = channel();
    let mut holds = Vec::new();
    for _ in 1..cores {
        let (hold, holds_until) = channel::<()>();
        let holding = holding.clone();
        ops_runtime::submit(move || {
            holding.send(()).unwrap();
            let _ = holds_until.recv();
        })
        .unwrap();
        holds.push(hold);
    }
    for _ in 1..cores {
        held.recv_timeout(WAIT).unwrap();
    }

    // As a query cancel is sent (ops_pgexec's stop.rs), while the listener serves.
    let (sent, cancelled) = channel();
    ops_runtime::submit(move || sent.send(()).unwrap()).unwrap();
    cancelled
        .recv_timeout(WAIT)
        .expect("the listener holds the pool's one thread");
    assert_eq!(ops_runtime::threads(), cores + 1);

    // And it does serve: a request Python is to answer comes to it.
    let mut client = TcpStream::connect(address).unwrap();
    std::io::Write::write_all(&mut client, b"GET / HTTP/1.1\r\nHost: x\r\n\r\n").unwrap();
    until("no connection was handed over", || !listener.news().arrivals.is_empty());

    drop(client);
    listener.stop();
    until("the serving thread is still counted", || {
        ops_runtime::threads() == cores
    });
    drop(holds);
}
