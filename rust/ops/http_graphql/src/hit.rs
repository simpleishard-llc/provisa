// A read that opted into the response cache, answered by the answer kept there: the document Python
// kept (provisa/cache/parts.py), its lists put in their places as the store gives them.

use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use ops_redis::{Lent, Link};

use crate::answer::{timings, Caller, Read};
use crate::core::{pending, record, Hold, Pending, Recorder, Short, Why};
use crate::front::{Adapter, Cached, CachedTimes, Encoded, Served};
use crate::json::{self, Encoding, Kept, Segment};
use crate::core::{Client, Limits};
use crate::sending::Sending;
use crate::stats::provisa_stats;

/// What is written of a long answer before it is sent on.
const CHUNK: usize = 256 * 1024;

/// Why an answer was not read to its end.
enum Broken {
    /// The request is over: its client has left, its time is up or the server is stopping.
    Over,
    Store(String),
}

impl From<std::io::Error> for Broken {
    fn from(e: std::io::Error) -> Self {
        Self::Store(e.to_string())
    }
}

/// What the store does for the request, for as long as the request lasts.
async fn within<C: Client, T>(
    limits: &mut Limits<'_, C>,
    read: impl std::future::Future<Output = std::io::Result<T>>,
) -> Result<T, Broken> {
    let (until, over) = (limits.until, limits.over);
    tokio::select! {
        biased;
        read = read => Ok(read?),
        _ = limits.ended(), if !over => Err(Broken::Over),
        () = tokio::time::sleep_until(until.into()) => Err(Broken::Over),
    }
}

/// The records a request owes: its fields', handed over before any of its answer is sent, and its
/// own, which says how long the answer is (REQ-1174): room for it is kept then, and it is handed
/// over once the answer is written.
struct Owed<'a> {
    fields: Vec<(&'a dyn Recorder, Pending)>,
    request: Option<(&'a dyn Recorder, Pending)>,
    room: Option<(Box<dyn Hold>, Pending)>,
    /// How long handing them over took (REQ-2441).
    took: Duration,
}

impl Owed<'_> {
    fn settle(&mut self) -> Result<(), Short> {
        let begun = Instant::now();
        if let Some((recorder, pending)) = self.request.take() {
            self.room = Some((recorder.hold().ok_or(Short::Python(Why::Unrecorded))?, pending));
        }
        for (recorder, pending) in self.fields.drain(..) {
            record(recorder, pending)?;
        }
        self.took += begun.elapsed();
        Ok(())
    }

    /// The request's own, of an answer of which `bytes` are sent. Nothing when it is Python's.
    fn answered(&mut self, bytes: u64) {
        if let Some((room, pending)) = self.room.take() {
            room.record(Pending { bytes: Some(bytes), ..pending });
        }
    }
}

impl Adapter {
    /// The answer `cached` names, when the store keeps it now. Python answers the request when it
    /// does not, and keeps the answer again. `shown`: the answer carries its query stats (REQ-2441).
    #[allow(clippy::too_many_arguments)]
    pub(crate) async fn hit<C: Client>(
        &self,
        cached: &Cached,
        served: &Served,
        caller: Caller,
        started: Instant,
        shown: bool,
        limits: &mut Limits<'_, C>,
        sending: &mut Sending<'_>,
    ) -> Result<Read, Short> {
        let begun = Instant::now();
        let mut lent: Lent = within(limits, cached.store.lend()).await.map_err(|_| Short::Python(Why::Cache))?;
        let link = lent.link().ok_or(Short::Python(Why::Cache))?;
        let held = within(limits, link.values(&[&cached.entry, &cached.meta])).await.map_err(|_| Short::Python(Why::Cache))?;
        let [Some(entry), Some(meta)] = &held[..] else {
            lent.give_back();
            return Err(Short::Python(Why::Cache));
        };
        let (outer, kept) = (json::outer(entry).ok_or(Short::Python(Why::Cache))?, json::kept(meta).ok_or(Short::Python(Why::Cache))?);
        if outer.roots != cached.names.len() || kept.reads.len() != outer.roots {
            return Err(Short::Python(Why::Cache));
        }
        // REQ-2441: the document's time is written before its closing brace, which its last text holds.
        if !matches!(outer.segments.last(), Some(Segment::Text(text)) if text.ends_with('}')) {
            return Err(Short::Python(Why::Cache));
        }
        let lists: Vec<(&str, u64)> = outer
            .segments
            .iter()
            .filter_map(|segment| match segment {
                Segment::List(key, count) => Some((&**key, *count)),
                _ => None,
            })
            .collect();
        if !lists.is_empty() {
            let keys: Vec<&str> = lists.iter().map(|(key, _)| *key).collect();
            let lengths = within(limits, link.lists(&keys)).await.map_err(|_| Short::Python(Why::Cache))?;
            // One the store no longer holds whole is not the answer (PartsStore.kept).
            if lists.iter().zip(&lengths).any(|((_, count), length)| count != length) {
                return Err(Short::Python(Why::Cache));
            }
        }
        let (read, writing) = (begun.elapsed(), Instant::now());
        let age = age(&kept);
        sending.frame.cache_age = Some(age);

        // Each field's record says what its own rows were read from; the request's, what they all were.
        let owing = |reads: Box<str>, rows| Pending {
            cache_age: Some(age),
            cache_reads: Some(reads),
            ..pending(&caller, started, 200, rows)
        };
        let fields = cached.recorders.iter().zip(&kept.reads);
        let fields = fields.map(|(recorder, read)| (recorder, owing(format!("[{read}]").into(), None)));
        let reads = vec![started.elapsed(); cached.names.len()];
        let request = owing(kept.all.into(), Some(outer.rows));
        let mut owed = Owed {
            fields: fields.filter_map(|(recorder, pending)| Some((recorder.as_deref()?, pending))).collect(),
            request: served.recorder.as_deref().map(|recorder| (recorder, request)),
            room: None,
            took: Duration::ZERO,
        };

        let answered = |whole: bool, sending: &Sending<'_>| Read {
            org: caller.org.id.clone(),
            whole,
            reads: reads.clone(),
            rows: outer.rows,
            cached: Some(CachedTimes { read, written: writing.elapsed().saturating_sub(sending.took) }),
            tracer: served.tracer.clone(),
        };
        for segment in &outer.segments {
            let written = match segment {
                Segment::Text(text) => {
                    sending.text.extend_from_slice(text.as_bytes());
                    Ok(())
                }
                Segment::Name(at) => {
                    sending.text.extend_from_slice(&cached.names[*at]);
                    Ok(())
                }
                Segment::List(..) => list(link, limits, sending, &mut owed).await?,
            };
            if let Err(why) = written {
                if !sending.begun {
                    return Err(Short::Python(Why::Cache));
                }
                if let Broken::Store(said) = why {
                    self.cut_short("the response cache's answer".into(), said);
                }
                owed.answered(sending.sent());
                return Ok(answered(false, sending));
            }
        }
        let answer = answered(true, sending);
        owed.settle()?;
        lent.give_back();
        // REQ-2441: the kept document's closing brace, its last text's and not yet sent, follows its
        // time, as Python writes it after the answer the store gave it (StreamedDocument).
        let closing = sending.text.pop();
        debug_assert_eq!(closing, Some(b'}'));
        let (audit, read) = (owed.took, begun.elapsed());
        sending.text.extend_from_slice(b",\"extensions\":{");
        let collecting = Instant::now();
        if shown {
            // No statement ran: as Python's, they name none.
            let total = started.elapsed().saturating_sub(sending.took);
            sending.text.extend_from_slice(provisa_stats(total, &[]).as_bytes());
            sending.text.push(b',');
        }
        let stats = collecting.elapsed();
        let timings = timings(started, read.saturating_sub(audit), audit, stats, sending.took);
        sending.text.extend_from_slice(&[timings.as_bytes(), b"}}"].concat());
        owed.answered(sending.document());
        Ok(answer)
    }
}

impl Adapter {
    /// The answer to a SQL or a Cypher request, as Python kept it encoded. Python's when the store does not
    /// hold its entry and this form of it now, or it says something of itself.
    pub(crate) async fn encoded<C: Client>(
        &self,
        held: &Encoded,
        served: &Served,
        caller: Caller,
        started: Instant,
        limits: &mut Limits<'_, C>,
        sending: &mut Sending<'_>,
    ) -> Result<Read, Short> {
        let begun = Instant::now();
        let mut lent: Lent = within(limits, held.store.lend()).await.map_err(|_| Short::Python(Why::Cache))?;
        let link = lent.link().ok_or(Short::Python(Why::Cache))?;
        let beside = link.beside(&held.entry, &held.meta, (&held.beside, &held.field));
        let (meta, data) = within(limits, beside).await.map_err(|_| Short::Python(Why::Cache))?;
        lent.give_back();
        let (meta, data) = (meta.ok_or(Short::Python(Why::Cache))?, data.ok_or(Short::Python(Why::Cache))?);
        let kept = json::kept(&meta).ok_or(Short::Python(Why::Cache))?;
        let (last, before) = held.around.split_last().ok_or(Short::Python(Why::Cache))?;
        let Encoding { rows: count, parts } = json::encoded(&data, before.len()).ok_or(Short::Python(Why::Cache))?;
        let (read, writing) = (begun.elapsed(), Instant::now());
        let age = age(&kept);
        sending.frame.cache_age = Some(age);
        for (before, part) in before.iter().zip(parts) {
            sending.text.extend_from_slice(before);
            sending.text.extend_from_slice(part);
        }
        sending.text.extend_from_slice(last);
        let written = writing.elapsed();
        // The statement's record is the request's, as a run statement's is (sql.rs).
        let owed = Pending {
            cache_age: Some(age),
            cache_reads: Some(kept.all.into()),
            bytes: Some(sending.document()),
            ..pending(&caller, started, 200, Some(count))
        };
        let took = owed.duration;
        if let Some(recorder) = served.recorder.as_deref() {
            record(recorder, owed)?;
        }
        Ok(Read {
            org: caller.org.id.clone(),
            whole: true,
            reads: vec![took],
            rows: count,
            cached: Some(CachedTimes { read, written }),
            tracer: served.tracer.clone(),
        })
    }
}

/// How old an answer is, in whole seconds; 0 for one kept by a clock ahead of this one.
fn age(kept: &Kept<'_>) -> u64 {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64());
    (now - kept.at) as u64
}

/// Writes the store's next list, sending what is written of a long one. The outer error is the
/// request's, of which nothing was sent.
async fn list<C: Client>(
    link: &mut Link,
    limits: &mut Limits<'_, C>,
    sending: &mut Sending<'_>,
    owed: &mut Owed<'_>,
) -> Result<Result<(), Broken>, Short> {
    sending.text.push(b'[');
    let count = match within(limits, link.list()).await {
        Ok(count) => count,
        Err(why) => return Ok(Err(why)),
    };
    for at in 0..count {
        if at > 0 {
            sending.text.push(b',');
        }
        match within(limits, link.element()).await {
            Ok(Some(_)) => {}
            Ok(None) => return Ok(Err(Broken::Store("an element of a list is null".into()))),
            Err(why) => return Ok(Err(why)),
        }
        loop {
            let room = CHUNK.saturating_sub(sending.text.len()).max(1);
            match within(limits, link.some(room, &mut sending.text)).await {
                Ok(true) => {}
                Ok(false) => break,
                Err(why) => return Ok(Err(why)),
            }
            if sending.text.len() >= CHUNK {
                owed.settle()?;
                if sending.send(limits).await.is_err() {
                    return Ok(Err(Broken::Over));
                }
            }
        }
    }
    sending.text.push(b']');
    Ok(Ok(()))
}
