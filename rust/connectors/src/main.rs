// REQ-2267: the built-in connectors' worker. Provisa starts it as it starts any code source's host
// (provisa/codesource/worker.py), with the source's saved operations on its standard input, and
// speaks the code sources' protocol to it over the connected sockets it inherits:
//
//     provisa-connectors fd:N[,M...]
//
// Each connection carries one of Provisa's concurrent calls. A call is a task of its own, whose
// request in flight or wait before a retry is dropped the moment Provisa cancels it.

#[cfg(unix)]
mod body;
#[cfg(unix)]
mod cosmosdb;
#[cfg(unix)]
mod document;
#[cfg(unix)]
mod druid;
#[cfg(unix)]
mod elasticsearch;
#[cfg(unix)]
mod graphql;
#[cfg(unix)]
mod grpc;
#[cfg(unix)]
mod host;
#[cfg(unix)]
mod http;
#[cfg(unix)]
mod iso;
#[cfg(unix)]
mod isoformat;
#[cfg(unix)]
mod key;
#[cfg(unix)]
mod neo4j;
#[cfg(unix)]
mod openapi;
#[cfg(unix)]
mod pinot;
#[cfg(unix)]
mod prometheus;
#[cfg(unix)]
mod python;
#[cfg(unix)]
mod qdrant;
#[cfg(unix)]
mod redis;
#[cfg(unix)]
mod rows;
#[cfg(unix)]
mod secret;
#[cfg(unix)]
mod served;
#[cfg(unix)]
mod sparql;
#[cfg(unix)]
mod trino;
#[cfg(unix)]
mod unicode;
#[cfg(unix)]
mod url;
#[cfg(unix)]
mod value;
#[cfg(unix)]
mod wait;

#[cfg(all(test, unix))]
mod tests;

use std::process::exit;

/// The most threads the calls run on.
#[cfg(unix)]
const THREADS: usize = 8;

fn ended(why: &str) -> ! {
    eprintln!("provisa-connectors: {why}");
    exit(1)
}

#[cfg(unix)]
fn main() {
    use std::io::Read;

    // A failure of the worker's own ends it, for Provisa to name and start another: a call it
    // was serving would otherwise be waited for with no one to answer.
    let said = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |panic| {
        said(panic);
        exit(101);
    }));
    let Some(address) = std::env::args().nth(1) else {
        ended("its connections are given as fd:N,...")
    };
    let mut saved = Vec::new();
    if let Err(e) = std::io::stdin().read_to_end(&mut saved) {
        ended(&format!("its operations did not come: {e}"));
    }
    let source = value::parse(&saved)
        .map_err(|raised| raised.said())
        .and_then(|value| served::Source::read(&value.owned()))
        .unwrap_or_else(|why| ended(&why));
    drop(saved);
    let threads = std::thread::available_parallelism().map_or(1, |n| n.get().min(THREADS));
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(threads)
        .enable_all()
        .build()
        .unwrap_or_else(|e| ended(&format!("no threads to run on: {e}")))
        .block_on(host::run(&address, source))
}

/// A code source's host is spoken to over Unix sockets.
#[cfg(not(unix))]
fn main() {
    ended("code sources run on Linux and macOS")
}
