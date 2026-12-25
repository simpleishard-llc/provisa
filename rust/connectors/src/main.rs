// REQ-2267: the built-in connectors' worker. Provisa starts it as it starts any code source's host
// (provisa/codesource/worker.py), with the source's saved operations on its standard input, and
// speaks the code sources' protocol to it over the connected sockets it inherits:
//
//     provisa-connectors fd:N[,M...]
//
// Each connection carries one of Provisa's concurrent calls. A call is a task of its own, whose
// request in flight or wait before a retry is dropped the moment Provisa cancels it.

mod body;
mod document;
mod host;
mod http;
mod key;
mod openapi;
mod python;
mod rows;
mod secret;
mod unicode;
mod url;
mod value;
mod wait;

#[cfg(test)]
mod tests;

use std::io::Read;
use std::process::exit;

/// The most threads the calls run on.
const THREADS: usize = 8;

fn ended(why: &str) -> ! {
    eprintln!("provisa-connectors: {why}");
    exit(1)
}

fn main() {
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
    let document = value::parse(&saved)
        .map_err(|raised| raised.said())
        .and_then(|value| document::Document::read(&value.owned()))
        .unwrap_or_else(|why| ended(&why));
    drop(saved);
    let threads = std::thread::available_parallelism().map_or(1, |n| n.get().min(THREADS));
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(threads)
        .enable_all()
        .build()
        .unwrap_or_else(|e| ended(&format!("no threads to run on: {e}")))
        .block_on(host::run(&address, openapi::Source::new(document)))
}
