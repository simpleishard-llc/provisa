// The code sources' protocol, the host's side (provisa/codesource/worker.py): what comes on a
// connection, and what a call answers.

use std::borrow::Cow;
use std::collections::HashMap;
use std::os::fd::FromRawFd;
use std::process::exit;
use std::sync::{Arc, Mutex};

use arrow::datatypes::Schema;
use arrow::ipc::reader::StreamReader;
use arrow::ipc::writer::StreamWriter;
use arrow::record_batch::RecordBatch;
use base64::prelude::{Engine, BASE64_STANDARD};
use tokio::io::{AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::UnixStream;
use tokio::sync::{mpsc, Semaphore};
use tokio::task::AbortHandle;

use crate::openapi::Read;
use crate::python::Raised;
use crate::secret::Asked;
use crate::served::Source;
use crate::value::{parse, set, write, Form, Map, Value};

const PROTOCOL: i64 = 5;
/// The version of the source's code this worker serves, said in its hello.
const CODE_HASH_ENV: &str = "PROVISA_CODE_HASH";
/// The items the source serves, by name, as every host is given them.
const DISCOVERED_ENV: &str = "PROVISA_DISCOVERED";
/// How many frames wait to be written before a call waits to give another.
const WAITING: usize = 4;

/// A call in progress: the task that serves it, and how many more rows frames it may send.
struct Running {
    task: AbortHandle,
    credit: Arc<Semaphore>,
}

type Calls = Arc<Mutex<HashMap<u64, Running>>>;

struct Call {
    id: u64,
    export: String,
    kind: String,
    /// Each argument set's given arguments, by name, and its own context.
    sets: Vec<(Map<'static>, Value<'static>)>,
    schema: Option<String>,
    context: Value<'static>,
    traceparent: Option<String>,
}

fn field(name: &'static str, value: Value<'static>) -> (Cow<'static, [u8]>, Value<'static>) {
    (Cow::Borrowed(name.as_bytes()), value)
}

fn framed(kind: u8, write: impl FnOnce(&mut Vec<u8>)) -> Vec<u8> {
    let mut frame = vec![0, 0, 0, 0, kind];
    write(&mut frame);
    let size = u32::try_from(frame.len() - 4).expect("a frame is under 4 GiB");
    frame[..4].copy_from_slice(&size.to_be_bytes());
    frame
}

/// A message's frame. Its value is on the wire's form already, or takes it here.
fn message(fields: Map) -> Vec<u8> {
    framed(b'J', |frame| {
        write(&Value::Map(fields), Form::Wire, frame).expect("the wire has a form of every value");
    })
}

fn rows_frame(id: u64, batch: &RecordBatch) -> Result<Vec<u8>, Raised> {
    let mut frame = framed(b'A', |frame| frame.extend_from_slice(&id.to_be_bytes()));
    let failed = |e: arrow::error::ArrowError| Raised::new("ArrowInvalid", e.to_string());
    let mut stream = StreamWriter::try_new(&mut frame, &batch.schema()).map_err(failed)?;
    stream
        .write(batch)
        .and_then(|()| stream.finish())
        .map_err(failed)?;
    drop(stream);
    let size = u32::try_from(frame.len() - 4)
        .map_err(|_| Raised::value("a batch of rows is over 4 GiB"))?;
    frame[..4].copy_from_slice(&size.to_be_bytes());
    Ok(frame)
}

/// The processor time this process has used, every thread of it, in milliseconds.
fn cpu_ms() -> f64 {
    let mut time = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // SAFETY: the clock is one every platform served has, and `time` is this function's own.
    unsafe { libc::clock_gettime(libc::CLOCK_PROCESS_CPUTIME_ID, &mut time) };
    time.tv_sec as f64 * 1000.0 + time.tv_nsec as f64 / 1e6
}

/// Serve every connection of `address` until one closes: Provisa stopping the worker.
pub async fn run(address: &str, source: Source) {
    let source = Arc::new(source);
    let exports =
        std::env::var(DISCOVERED_ENV)
            .ok()
            .and_then(|given| match parse(given.as_bytes()) {
                Ok(Value::Map(items)) => Some(
                    items
                        .into_iter()
                        .map(|(name, _)| Value::Str(name).owned())
                        .collect(),
                ),
                _ => None,
            });
    let (Some(exports), Ok(hash)) = (exports, std::env::var(CODE_HASH_ENV)) else {
        super::ended("the items it serves and its code's version are not given");
    };
    let hello = message(vec![
        field("op", Value::text("hello")),
        field("protocol", Value::Int(PROTOCOL)),
        field("code_hash", Value::text(hash)),
        field("exports", Value::List(exports)),
    ]);
    let numbers: Option<Vec<i32>> = address
        .strip_prefix("fd:")
        .and_then(|given| given.split(',').map(|n| n.parse().ok()).collect());
    let Some(numbers) = numbers else {
        super::ended(&format!(
            "its connections are given as fd:N,..., not {address:?}"
        ));
    };
    for number in numbers {
        // SAFETY: Provisa hands the descriptor down for this process alone to hold.
        let socket = unsafe { std::os::unix::net::UnixStream::from_raw_fd(number) };
        let connected = socket
            .set_nonblocking(true)
            .and_then(|()| UnixStream::from_std(socket));
        let connection =
            connected.unwrap_or_else(|e| super::ended(&format!("connection {number}: {e}")));
        tokio::spawn(serve(connection, hello.clone(), source.clone()));
    }
    std::future::pending::<()>().await;
}

async fn serve(connection: UnixStream, hello: Vec<u8>, source: Arc<Source>) {
    let (reader, mut writer) = connection.into_split();
    // Whole frames are handed to the one task that writes: a call dropped in the middle of its
    // answer leaves no part of a frame on the connection.
    let (frames, mut waiting) = mpsc::channel::<Vec<u8>>(WAITING);
    tokio::spawn(async move {
        while let Some(frame) = waiting.recv().await {
            if writer.write_all(&frame).await.is_err() {
                exit(0);
            }
        }
    });
    // Sending fails only when the writer has ended, and with it the process.
    let _ = frames.send(hello).await;
    let mut reader = BufReader::new(reader);
    let calls = Calls::default();
    let mut body = Vec::new();
    loop {
        let mut size = [0; 4];
        if reader.read_exact(&mut size).await.is_err() {
            exit(0);
        }
        body.resize(u32::from_be_bytes(size) as usize, 0);
        if reader.read_exact(&mut body).await.is_err() {
            exit(0);
        }
        if body.first() != Some(&b'J') {
            continue; // the rows of a preflight's input, which this worker serves none of
        }
        let given = match parse(&body[1..]) {
            Ok(given) => given,
            Err(raised) => super::ended(&format!("a message is not one: {}", raised.said())),
        };
        let id = match given.get("id") {
            Some(Value::Int(id)) => id.unsigned_abs(),
            _ => 0,
        };
        let text = |name: &str| given.get(name).and_then(Value::as_str).map(str::to_owned);
        match text("op").as_deref() {
            Some("refused") => {
                eprintln!(
                    "provisa refused this host: {}",
                    text("message").unwrap_or_default()
                );
                exit(2);
            }
            Some("ping") => {
                let _ = frames
                    .send(message(vec![
                        field("op", Value::text("pong")),
                        field("id", number(id)),
                    ]))
                    .await;
            }
            Some("cancel") => {
                if let Some(running) = calls.lock().expect("no holder panics").remove(&id) {
                    running.task.abort();
                }
            }
            Some("credit") => {
                if let (Some(running), Some(Value::Int(n))) = (
                    calls.lock().expect("no holder panics").get(&id),
                    given.get("n"),
                ) {
                    running
                        .credit
                        .add_permits(usize::try_from(*n).unwrap_or_default());
                }
            }
            Some("call") => {
                let window = match given.get("window") {
                    Some(Value::Int(window)) => usize::try_from(*window).unwrap_or_default(),
                    _ => 0,
                };
                let credit = Arc::new(Semaphore::new(window));
                let (call, kept) = (read_call(id, &given), credit.clone());
                let (source, frames, done) = (source.clone(), frames.clone(), calls.clone());
                // Held until the call is among those running: one done sooner would stay in them.
                let mut held = calls.lock().expect("no holder panics");
                let task = tokio::spawn(async move {
                    let answered = answer(&source, &call, &frames, &credit).await;
                    let last = answered.unwrap_or_else(|raised| failed(id, &raised));
                    let _ = frames.send(last).await;
                    done.lock().expect("no holder panics").remove(&id);
                });
                held.insert(
                    id,
                    Running {
                        task: task.abort_handle(),
                        credit: kept,
                    },
                );
            }
            _ => {}
        }
    }
}

fn number(id: u64) -> Value<'static> {
    Value::Int(i64::try_from(id).expect("a call's id is a count"))
}

fn failed(id: u64, raised: &Raised) -> Vec<u8> {
    let said = raised.said();
    message(vec![
        field("op", Value::text("error")),
        field("id", number(id)),
        field("message", Value::text(said.clone())),
        field("stack", Value::text(said)),
    ])
}

/// The arguments `names` are given with, those absent left out.
fn arguments(from: &Value) -> Map<'static> {
    let (Some(Value::List(values)), Some(Value::List(names))) =
        (from.get("args"), from.get("names"))
    else {
        return Map::new();
    };
    let mut given = Map::new();
    for (name, value) in names.iter().zip(values) {
        if let (Value::Str(name), Some(value)) = (name, value.clone().owned().decoded_wire()) {
            set(&mut given, Cow::Owned(name.to_vec()), value);
        }
    }
    given
}

fn read_call(id: u64, given: &Value) -> Call {
    let text = |name: &str| given.get(name).and_then(Value::as_str).map(str::to_owned);
    let context = |from: &Value| {
        let context = from.get("context").map(|c| c.clone().owned());
        context.and_then(Value::decoded_wire).unwrap_or(Value::Null)
    };
    let sets = match given.get("calls") {
        Some(Value::List(calls)) => calls.iter().map(|c| (arguments(c), context(c))).collect(),
        _ => vec![(arguments(given), Value::Null)],
    };
    Call {
        id,
        export: text("export").unwrap_or_default(),
        kind: text("kind").unwrap_or_default(),
        sets,
        schema: text("schema"),
        context: context(given),
        traceparent: text("traceparent"),
    }
}

fn read_schema(given: &str) -> Result<Arc<Schema>, Raised> {
    let failed = |e: String| Raised::new("ArrowInvalid", e);
    let bytes = BASE64_STANDARD
        .decode(given)
        .map_err(|e| failed(e.to_string()))?;
    Ok(StreamReader::try_new(&bytes[..], None)
        .map_err(|e| failed(e.to_string()))?
        .schema())
}

/// Serve `call`, its rows sent as its reader takes them; its last message.
async fn answer(
    source: &Source,
    call: &Call,
    frames: &mpsc::Sender<Vec<u8>>,
    credit: &Semaphore,
) -> Result<Vec<u8>, Raised> {
    let started = cpu_ms();
    let name = &call.export;
    if call.kind == "preflight" {
        return Err(Raised::new("LookupError", "this host serves no preflight"));
    }
    let asked = Asked {
        call: call.id,
        traceparent: call.traceparent.clone(),
    };
    let schema = call.schema.as_deref().map(read_schema).transpose()?;
    let mut warnings = Vec::new();
    for (given, own) in &call.sets {
        let given = given.clone();
        let context = if matches!(own, Value::Null) {
            &call.context
        } else {
            own
        };
        let keys = match context.get("keys") {
            Some(Value::Map(keys)) => Some(keys),
            _ => None,
        };
        let paged = match (&schema, source.is_table(name)) {
            (Some(schema), true) => {
                source
                    .pages(name, &given, keys, context, schema.clone(), &asked)
                    .await
            }
            _ => None,
        };
        if let Some(pages) = paged {
            // REQ-2486, REQ-2487, REQ-2489, REQ-2491: each page of a Trino, Cosmos DB, Elasticsearch,
            // Druid, Pinot, Qdrant or gRPC read, and each SCAN page of a Redis read, is sent as it
            // comes, never read whole first.
            let mut pages = pages?;
            while let Some(batch) = pages.recv().await {
                let batch = batch?;
                credit
                    .acquire()
                    .await
                    .expect("a call's credit is never closed")
                    .forget();
                let _ = frames.send(rows_frame(call.id, &batch)?).await;
            }
            continue;
        }
        let read = match (&schema, source.is_table(name)) {
            (Some(schema), true) => {
                source
                    .table(name, given, keys, context, schema.clone(), &asked)
                    .await?
            }
            (Some(schema), false) if !source.is_command(name) => {
                source.query(name, given, schema.clone(), &asked).await?
            }
            (Some(schema), false) => {
                source
                    .command_rows(name, given, schema.clone(), &asked)
                    .await?
            }
            (None, false) if source.is_command(name) => {
                let value = source.command(name, given, &asked).await?;
                let frame = message(vec![
                    field("op", Value::text("value")),
                    field("id", number(call.id)),
                    field("value", value),
                ]);
                let _ = frames.send(frame).await;
                continue;
            }
            _ => {
                return Err(Raised::new(
                    "LookupError",
                    format!("the code has no function {name}"),
                ))
            }
        };
        let Read { batches, warning } = read;
        for batch in batches {
            credit
                .acquire()
                .await
                .expect("a call's credit is never closed")
                .forget();
            let _ = frames.send(rows_frame(call.id, &batch?)?).await;
        }
        warnings.extend(warning);
    }
    for warning in warnings {
        let mut fields = vec![
            field("op", Value::text("warning")),
            field("id", number(call.id)),
        ];
        fields.extend(warning);
        let _ = frames.send(message(fields)).await;
    }
    let used = ((cpu_ms() - started) * 1000.0).round() / 1000.0;
    Ok(message(vec![
        field("op", Value::text("end")),
        field("id", number(call.id)),
        field("cpu_ms", Value::Float(used)),
    ]))
}
