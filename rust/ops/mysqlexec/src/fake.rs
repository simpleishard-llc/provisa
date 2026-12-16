// A server for the crate's own tests: it speaks the handshake (mysql_native_password, or
// caching_sha2_password's fast path), checks the password, and answers each statement by a table
// of its own. `SELECT SLEEP` waits until a `KILL QUERY <its thread>` arrives on another of its
// connections, then answers 1317 as MySQL does.

use std::collections::HashMap;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::thread;
use std::time::Duration;

use crate::auth::{client, scramble_native, scramble_sha2};
use crate::wire::put_lenenc;

pub const PASSWORD: &[u8] = b"fake-secret";
const SALT: &[u8; 20] = b"abcdefghijklmnopqrst";

#[derive(Default)]
struct Killed {
    threads: Mutex<Vec<u32>>,
    arrived: Condvar,
}

pub struct Fake {
    pub port: u16,
    /// Every statement each connection was sent, by its thread id.
    pub log: Arc<Mutex<Vec<(u32, String)>>>,
    pub opened: Arc<AtomicU32>,
}

/// One column's type, charset and name, and the rows (each cell's text or NULL).
pub struct Rows {
    pub columns: Vec<(&'static str, u8, u16)>,
    pub rows: Vec<Vec<Option<Vec<u8>>>>,
}

pub fn start(plugin: &'static str, answers: HashMap<String, Rows>) -> Fake {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    let log = Arc::new(Mutex::new(Vec::new()));
    let opened = Arc::new(AtomicU32::new(0));
    let killed = Arc::new(Killed::default());
    let answers = Arc::new(answers);
    let (log2, opened2) = (log.clone(), opened.clone());
    thread::spawn(move || {
        for (n, stream) in listener.incoming().enumerate() {
            let Ok(stream) = stream else { return };
            let id = 100 + n as u32;
            opened2.fetch_add(1, Ordering::SeqCst);
            let (log, killed, answers) = (log2.clone(), killed.clone(), answers.clone());
            thread::spawn(move || serve(stream, id, plugin, &log, &killed, &answers));
        }
    });
    Fake { port, log, opened }
}

fn packet(out: &mut TcpStream, seq: &mut u8, payload: &[u8]) {
    let n = payload.len();
    let mut p = vec![n as u8, (n >> 8) as u8, (n >> 16) as u8, *seq];
    p.extend_from_slice(payload);
    *seq = seq.wrapping_add(1);
    let _ = out.write_all(&p);
}

fn read(stream: &mut TcpStream, seq: &mut u8) -> Option<Vec<u8>> {
    let mut h = [0u8; 4];
    stream.read_exact(&mut h).ok()?;
    let n = h[0] as usize | (h[1] as usize) << 8 | (h[2] as usize) << 16;
    *seq = h[3].wrapping_add(1);
    let mut p = vec![0u8; n];
    stream.read_exact(&mut p).ok()?;
    Some(p)
}

fn ok(affected: u64, insert_id: u64, status: u16) -> Vec<u8> {
    let mut p = vec![0];
    put_lenenc(&mut p, affected);
    put_lenenc(&mut p, insert_id);
    p.extend_from_slice(&status.to_le_bytes());
    p.extend_from_slice(&[0, 0]);
    p
}

fn err(code: u16, state: &str, text: &str) -> Vec<u8> {
    let mut p = vec![0xFF];
    p.extend_from_slice(&code.to_le_bytes());
    p.push(b'#');
    p.extend_from_slice(state.as_bytes());
    p.extend_from_slice(text.as_bytes());
    p
}

fn eof() -> Vec<u8> {
    vec![0xFE, 0, 0, 0x02, 0]
}

fn serve(
    mut s: TcpStream,
    id: u32,
    plugin: &str,
    log: &Mutex<Vec<(u32, String)>>,
    killed: &Killed,
    answers: &HashMap<String, Rows>,
) {
    let mut seq = 0u8;
    let mut hs = vec![10];
    hs.extend_from_slice(b"8.4.0-fake\0");
    hs.extend_from_slice(&id.to_le_bytes());
    hs.extend_from_slice(&SALT[..8]);
    hs.push(0);
    let caps = client::CAPABILITIES | client::CONNECT_WITH_DB;
    hs.extend_from_slice(&(caps as u16).to_le_bytes());
    hs.push(45);
    hs.extend_from_slice(&0u16.to_le_bytes()); // autocommit off: the client turns it on
    hs.extend_from_slice(&((caps >> 16) as u16).to_le_bytes());
    hs.push(21);
    hs.extend_from_slice(&[0u8; 10]);
    hs.extend_from_slice(&SALT[8..]);
    hs.push(0);
    hs.extend_from_slice(plugin.as_bytes());
    hs.push(0);
    packet(&mut s, &mut seq, &hs);
    let Some(response) = read(&mut s, &mut seq) else { return };
    // flags(4) max(4) charset(1) zeros(23), user NUL, lenenc response
    let at = 32 + response[32..].iter().position(|b| *b == 0).unwrap() + 1;
    let n = response[at] as usize;
    let given = &response[at + 1..at + 1 + n];
    let expected = if plugin == "caching_sha2_password" { scramble_sha2(PASSWORD, SALT) } else { scramble_native(PASSWORD, SALT) };
    if given != expected.as_slice() {
        packet(&mut s, &mut seq, &err(1045, "28000", "Access denied for user"));
        return;
    }
    if plugin == "caching_sha2_password" {
        packet(&mut s, &mut seq, &[0x01, 3]);
    }
    // autocommit off, as the handshake said, until the client turns it on
    let mut status = 0u16;
    packet(&mut s, &mut seq, &ok(0, 0, status));
    loop {
        let Some(cmd) = read(&mut s, &mut seq) else { return };
        if cmd.first() == Some(&0x01) {
            return;
        }
        let sql = String::from_utf8_lossy(&cmd[1..]).into_owned();
        log.lock().unwrap().push((id, sql.clone()));
        if let Some(victim) = sql.strip_prefix("KILL QUERY ") {
            killed.threads.lock().unwrap().push(victim.parse().unwrap());
            killed.arrived.notify_all();
            packet(&mut s, &mut seq, &ok(0, 0, status));
        } else if sql == "SELECT SLEEP(60)" {
            let mut k = killed.threads.lock().unwrap();
            while !k.contains(&id) {
                let (next, timeout) = killed.arrived.wait_timeout(k, Duration::from_secs(30)).unwrap();
                k = next;
                if timeout.timed_out() {
                    return;
                }
            }
            drop(k);
            packet(&mut s, &mut seq, &err(1317, "70100", "Query execution was interrupted"));
        } else if let Some(rows) = answers.get(&sql) {
            let mut count = Vec::new();
            put_lenenc(&mut count, rows.columns.len() as u64);
            packet(&mut s, &mut seq, &count);
            for (name, type_code, charset) in &rows.columns {
                let mut c = Vec::new();
                for t in ["def", "db", "t", "t", name, name] {
                    put_lenenc(&mut c, t.len() as u64);
                    c.extend_from_slice(t.as_bytes());
                }
                c.push(0x0c);
                c.extend_from_slice(&charset.to_le_bytes());
                c.extend_from_slice(&10u32.to_le_bytes());
                c.push(*type_code);
                c.extend_from_slice(&[0, 0, 0, 0, 0]);
                packet(&mut s, &mut seq, &c);
            }
            packet(&mut s, &mut seq, &eof());
            for row in &rows.rows {
                let mut r = Vec::new();
                for cell in row {
                    match cell {
                        None => r.push(0xFB),
                        Some(v) => {
                            put_lenenc(&mut r, v.len() as u64);
                            r.extend_from_slice(v);
                        }
                    }
                }
                packet(&mut s, &mut seq, &r);
            }
            packet(&mut s, &mut seq, &eof());
        } else if sql.starts_with("SELECT * FROM missing") {
            packet(&mut s, &mut seq, &err(1146, "42S02", "Table 'db.missing' doesn't exist"));
        } else if sql.starts_with("INSERT") {
            packet(&mut s, &mut seq, &ok(3, 41, status));
        } else {
            if sql == "SET AUTOCOMMIT = 1" {
                status |= 0x0002;
            }
            packet(&mut s, &mut seq, &ok(0, 0, status));
        }
    }
}
