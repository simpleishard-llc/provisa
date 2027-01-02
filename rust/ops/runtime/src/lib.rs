// REQ-2445: the threads provisa._encoders owns.
//
// - `submit`: the shared pool, one thread per core, for work handed off a request.
// - `Registered::send`: the one background thread for recorded work. A recorder (the tracing
//   recorder, the audit writer) registers once with `register`, and every record it sends is
//   handed to it on that thread, so the caller only queues it.
// - `serve`: a thread of its own for a loop that lives as long as the server (the listener's event
//   loop), so that it never holds a thread of the pool.
// - `across`: one call's work on several cores while its caller waits, on threads that end with it.
//   It may take minutes, which a thread of the pool must not.
//
// Nothing starts at import: a pool starts on its first job. Provisa's workers fork after importing
// it, and a fork keeps only the thread that forked, so a pool started in another process is
// started again in this one, and `serve` starts its thread in the process that calls it, whatever
// the process it was forked from serves.

use std::io;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::thread;

#[cfg(feature = "python")]
pub mod python;

type Job = Box<dyn FnOnce() + Send + 'static>;

/// A started pool: the process that started it and the queue its threads take jobs from.
struct Started {
    pid: u32,
    queue: Sender<Job>,
    threads: usize,
}

/// A pool of threads named `name`, `size` of them, started on its first job.
struct Workers {
    name: &'static str,
    size: fn() -> io::Result<usize>,
    started: Mutex<Option<Started>>,
}

impl Workers {
    const fn new(name: &'static str, size: fn() -> io::Result<usize>) -> Self {
        Self {
            name,
            size,
            started: Mutex::new(None),
        }
    }

    fn run(&self, job: Job) -> io::Result<()> {
        let pid = std::process::id();
        let mut started = self.started.lock().expect("a pool's lock is never held across a job");
        if started.as_ref().is_none_or(|s| s.pid != pid) {
            if let Some(forked) = started.replace(self.start(pid)?) {
                // A pool the parent started before it forked. Its threads are not in this process,
                // and dropping its queue would wake them: on macOS through a semaphore the fork
                // left behind, which traps. It is never dropped.
                std::mem::forget(forked);
            }
        }
        let started = started.as_ref().expect("started above");
        started
            .queue
            .send(job)
            .map_err(|_| io::Error::other(format!("{}: its threads have ended", self.name)))
    }

    fn start(&self, pid: u32) -> io::Result<Started> {
        let (queue, jobs) = channel::<Job>();
        let jobs = Arc::new(Mutex::new(jobs));
        let threads = (self.size)()?;
        for n in 0..threads {
            let jobs = Arc::clone(&jobs);
            thread::Builder::new()
                .name(if threads == 1 {
                    self.name.to_owned()
                } else {
                    format!("{}-{n}", self.name)
                })
                .spawn(move || work(&jobs))?;
        }
        Ok(Started { pid, queue, threads })
    }

    fn threads(&self) -> usize {
        let pid = std::process::id();
        let started = self.started.lock().expect("a pool's lock is never held across a job");
        started.as_ref().filter(|s| s.pid == pid).map_or(0, |s| s.threads)
    }
}

/// A pool thread: runs jobs until the queue closes. A job that panics ends with the panic hook's
/// message on stderr; the thread goes on to the next job.
fn work(jobs: &Mutex<Receiver<Job>>) {
    loop {
        let job = match jobs.lock().expect("no job runs under the queue's lock").recv() {
            Ok(job) => job,
            Err(_) => return,
        };
        let _ = catch_unwind(AssertUnwindSafe(job));
    }
}

/// The serving threads: how many run, in the process that started them.
struct Serving(Mutex<(u32, usize)>);

impl Serving {
    const fn new() -> Self {
        Self(Mutex::new((0, 0)))
    }

    fn serve(&'static self, name: &'static str, job: impl FnOnce() + Send + 'static) -> io::Result<()> {
        let pid = std::process::id();
        {
            let mut running = self.0.lock().expect("the count's lock is held for the count alone");
            if running.0 != pid {
                // Those of the process this one was forked from are not in it.
                *running = (pid, 0);
            }
            running.1 += 1;
        }
        let counted = Counted(self);
        thread::Builder::new().name(name.to_owned()).spawn(move || {
            // Dropped once the job has ended, by a panic too, or when no thread could be started.
            let _counted = counted;
            job();
        })?;
        Ok(())
    }

    fn threads(&self) -> usize {
        let running = self.0.lock().expect("the count's lock is held for the count alone");
        if running.0 == std::process::id() {
            running.1
        } else {
            0
        }
    }
}

/// One serving thread, for as long as it is counted.
struct Counted(&'static Serving);

impl Drop for Counted {
    fn drop(&mut self) {
        self.0
             .0
            .lock()
            .expect("the count's lock is held for the count alone")
            .1 -= 1;
    }
}

fn cores() -> io::Result<usize> {
    thread::available_parallelism().map(|n| n.get())
}

static POOL: Workers = Workers::new("provisa-pool", cores);
static RECORDING: Workers = Workers::new("provisa-recorder", || Ok(1));
static SERVING: Serving = Serving::new();
static RECORDERS: Mutex<Vec<&'static str>> = Mutex::new(Vec::new());

/// Runs `job` on the shared pool.
pub fn submit(job: impl FnOnce() + Send + 'static) -> io::Result<()> {
    POOL.run(Box::new(job))
}

/// Runs `job`, a loop that lives as long as the server, on a thread of its own named `name`, which
/// ends with it.
pub fn serve(name: &'static str, job: impl FnOnce() + Send + 'static) -> io::Result<()> {
    SERVING.serve(name, job)
}

/// What `work` answers for each of `pieces` pieces (by its number), in their order, worked out on at
/// most `cores` threads, the caller's among them. A thread takes the next piece when it has done
/// one, so which thread does which is not the same twice; the answers and their order are.
pub fn across<T: Send>(cores: usize, pieces: usize, work: impl Fn(usize) -> T + Sync) -> Vec<T> {
    let next = AtomicUsize::new(0);
    let take = || {
        let mut done = Vec::new();
        loop {
            let piece = next.fetch_add(1, Ordering::Relaxed);
            if piece >= pieces {
                return done;
            }
            done.push((piece, work(piece)));
        }
    };
    let mut done = thread::scope(|scope| {
        // A thread the system does not start leaves its pieces to the others.
        let others: Vec<_> = (1..cores.min(pieces))
            .filter_map(|_| {
                thread::Builder::new().name("provisa-across".to_owned()).spawn_scoped(scope, take).ok()
            })
            .collect();
        let mut done = take();
        for other in others {
            done.extend(other.join().unwrap_or_else(|panic| std::panic::resume_unwind(panic)));
        }
        done
    });
    done.sort_unstable_by_key(|(piece, _)| *piece);
    done.into_iter().map(|(_, answer)| answer).collect()
}

/// Recorded work: what a recorder does with each record it is sent, on the background thread.
pub trait Recorder: Send + Sync + 'static {
    /// Its name, as `recorders` lists it.
    const NAME: &'static str;
    type Record: Send + 'static;
    fn record(&self, record: Self::Record);
}

/// A registered recorder: what its records are sent through.
pub struct Registered<R: Recorder>(&'static R);

impl<R: Recorder> Clone for Registered<R> {
    fn clone(&self) -> Self {
        *self
    }
}

impl<R: Recorder> Copy for Registered<R> {}

impl<R: Recorder> Registered<R> {
    /// Queues `record` for the background thread, which hands it to the recorder.
    pub fn send(self, record: R::Record) -> io::Result<()> {
        let recorder = self.0;
        RECORDING.run(Box::new(move || recorder.record(record)))
    }
}

/// Registers `recorder`: the registration point of recorded work. None is registered yet.
pub fn register<R: Recorder>(recorder: &'static R) -> Registered<R> {
    RECORDERS
        .lock()
        .expect("no recorder panics while registering")
        .push(R::NAME);
    Registered(recorder)
}

/// The names of the registered recorders, in the order they registered.
pub fn recorders() -> Vec<&'static str> {
    RECORDERS.lock().expect("no recorder panics while registering").clone()
}

/// How many threads this process has started: the pool's and the background thread, once each
/// has had work, and every serving thread that has not ended.
pub fn threads() -> usize {
    POOL.threads() + RECORDING.threads() + SERVING.threads()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;
    use std::sync::mpsc::sync_channel;
    use std::time::Duration;

    const WAIT: Duration = Duration::from_secs(10);

    /// Each test uses its own pools: the statics are shared by every test of the process.
    static TEST_POOL: Workers = Workers::new("test-pool", || Ok(3));
    static TEST_RECORDING: Workers = Workers::new("test-recorder", || Ok(1));

    #[test]
    fn work_across_cores_answers_in_the_order_of_its_pieces() {
        for cores in [1, 3, 50] {
            let met = Mutex::new(HashSet::new());
            let answers = across(cores, 40, |piece| {
                met.lock().unwrap().insert(thread::current().id());
                thread::sleep(Duration::from_millis((piece % 3) as u64));
                piece * 2
            });
            assert_eq!(answers, (0..40).map(|piece| piece * 2).collect::<Vec<_>>());
            assert!(met.lock().unwrap().len() <= cores);
        }
        assert_eq!(across(4, 0, |piece| piece), Vec::<usize>::new());
    }

    #[test]
    fn a_panic_in_a_piece_is_the_callers() {
        let ran = catch_unwind(|| across(3, 9, |piece| assert_ne!(piece, 5)));
        assert!(ran.is_err());
    }

    #[test]
    fn a_pool_starts_no_thread_before_its_first_job() {
        static IDLE: Workers = Workers::new("idle", || Ok(4));
        assert_eq!(IDLE.threads(), 0);
        let (done, ran) = sync_channel(1);
        IDLE.run(Box::new(move || done.send(()).unwrap())).unwrap();
        ran.recv_timeout(WAIT).unwrap();
        assert_eq!(IDLE.threads(), 4);
    }

    #[test]
    fn the_pool_runs_jobs_on_its_own_threads() {
        let (done, ran) = channel();
        for _ in 0..30 {
            let done = done.clone();
            TEST_POOL
                .run(Box::new(move || {
                    done.send(thread::current().name().map(str::to_owned)).unwrap()
                }))
                .unwrap();
        }
        let names: HashSet<_> = (0..30).map(|_| ran.recv_timeout(WAIT).unwrap().unwrap()).collect();
        assert!(names.iter().all(|n| n.starts_with("test-pool-")), "{names:?}");
        assert!(names.len() <= 3, "{names:?}");
        assert_eq!(TEST_POOL.threads(), 3);
    }

    #[test]
    fn a_job_that_panics_leaves_its_thread_serving() {
        static ONE: Workers = Workers::new("one", || Ok(1));
        ONE.run(Box::new(|| panic!("a job's panic"))).unwrap();
        let (done, ran) = sync_channel(1);
        ONE.run(Box::new(move || done.send(()).unwrap())).unwrap();
        ran.recv_timeout(WAIT).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn a_pool_started_before_a_fork_starts_again_in_the_child() {
        if !in_a_process_of_its_own("tests::a_pool_started_before_a_fork_starts_again_in_the_child") {
            return;
        }
        static FORKED: Workers = Workers::new("forked", || Ok(2));
        // Both of the pool's threads have started and run a job before the fork: neither is still
        // starting, with what a start holds, when the process is copied.
        let met = Arc::new(std::sync::Barrier::new(3));
        for _ in 0..2 {
            let met = Arc::clone(&met);
            FORKED
                .run(Box::new(move || {
                    met.wait();
                }))
                .unwrap();
        }
        met.wait();
        let (done, ran) = sync_channel(1);
        FORKED.run(Box::new(move || done.send(()).unwrap())).unwrap();
        ran.recv_timeout(WAIT).unwrap();
        assert_eq!(FORKED.threads(), 2);
        // SAFETY: the child touches only this test's own pool, then ends with _exit, never
        // returning into the test harness.
        let child = unsafe { libc::fork() };
        assert!(child >= 0, "fork: {}", io::Error::last_os_error());
        if child == 0 {
            let restarted = catch_unwind(|| {
                // The parent's threads are not in the child: its pool has started none here.
                assert_eq!(FORKED.threads(), 0);
                let (done, ran) = sync_channel(1);
                FORKED
                    .run(Box::new(move || done.send(std::process::id()).unwrap()))
                    .unwrap();
                // Polled: on macOS the forking thread cannot park in the child (its parker's
                // semaphore is a Mach port, which a fork does not carry over).
                let until = std::time::Instant::now() + WAIT;
                let pid = loop {
                    match ran.try_recv() {
                        Ok(pid) => break pid,
                        Err(_) if std::time::Instant::now() < until => thread::sleep(Duration::from_millis(5)),
                        Err(e) => panic!("the child's pool ran nothing: {e}"),
                    }
                };
                assert_eq!(pid, std::process::id());
                assert_eq!(FORKED.threads(), 2);
            });
            // SAFETY: ends the child without running the parent's exit handlers.
            unsafe { libc::_exit(if restarted.is_ok() { 0 } else { 1 }) };
        }
        let mut status = 0;
        // SAFETY: waits on the child this test forked.
        assert_eq!(unsafe { libc::waitpid(child, &mut status, 0) }, child);
        assert!(
            libc::WIFEXITED(status) && libc::WEXITSTATUS(status) == 0,
            "the child's pool did not start again: {status}"
        );
        // The parent's pool is the one it started.
        let (done, ran) = sync_channel(1);
        FORKED.run(Box::new(move || done.send(()).unwrap())).unwrap();
        ran.recv_timeout(WAIT).unwrap();
        assert_eq!(FORKED.threads(), 2);
    }

    /// Runs the test `name` again in a process of its own and asserts it passed there; true only
    /// in that process. A fork keeps every lock another thread held at that instant, and the
    /// sibling tests of this binary start and end threads all the time, so a test that forks
    /// beside them can leave its child waiting on a lock no thread of the child will release.
    #[cfg(unix)]
    fn in_a_process_of_its_own(name: &str) -> bool {
        const ALONE: &str = "OPS_RUNTIME_TEST_ALONE";
        if std::env::var_os(ALONE).is_some_and(|alone| alone == name) {
            return true;
        }
        let ran = std::process::Command::new(std::env::current_exe().unwrap())
            .args([name, "--exact", "--test-threads=1", "--nocapture"])
            .env(ALONE, name)
            .output()
            .unwrap();
        let said = format!(
            "{}{}",
            String::from_utf8_lossy(&ran.stdout),
            String::from_utf8_lossy(&ran.stderr)
        );
        // A name that matches no test passes too: the one test must have run.
        assert!(
            ran.status.success() && said.contains("test result: ok. 1 passed"),
            "{said}"
        );
        false
    }

    fn until(what: &str, mut done: impl FnMut() -> bool) {
        let end = std::time::Instant::now() + WAIT;
        while !done() {
            assert!(std::time::Instant::now() < end, "{what}");
            thread::sleep(Duration::from_millis(5));
        }
    }

    #[test]
    fn a_serving_thread_has_its_name_and_is_counted_until_its_job_ends() {
        static LOOPS: Serving = Serving::new();
        assert_eq!(LOOPS.threads(), 0);
        let (named, name) = channel();
        let (stop, stopped) = channel::<()>();
        LOOPS
            .serve("a-loop", move || {
                named.send(thread::current().name().map(str::to_owned)).unwrap();
                let _ = stopped.recv();
            })
            .unwrap();
        assert_eq!(name.recv_timeout(WAIT).unwrap().as_deref(), Some("a-loop"));
        // Each is a thread of its own, whatever its name.
        LOOPS.serve("a-loop", || panic!("a loop's panic")).unwrap();
        until("a loop that panicked is still counted", || LOOPS.threads() == 1);
        drop(stop);
        until("a loop that ended is still counted", || LOOPS.threads() == 0);
    }

    #[test]
    fn a_pool_of_one_runs_its_jobs_while_a_loop_is_served() {
        static ONE: Workers = Workers::new("one-beside-a-loop", || Ok(1));
        let (began, begun) = channel();
        let (stop, stopped) = channel::<()>();
        let before = threads();
        serve("test-loop", move || {
            began.send(()).unwrap();
            let _ = stopped.recv();
        })
        .unwrap();
        begun.recv_timeout(WAIT).unwrap();
        assert!(threads() > before, "the loop is not counted");
        let (done, ran) = sync_channel(1);
        ONE.run(Box::new(move || done.send(()).unwrap())).unwrap();
        ran.recv_timeout(WAIT).unwrap();
        assert_eq!(ONE.threads(), 1);
        drop(stop);
    }

    #[cfg(unix)]
    #[test]
    fn a_loop_served_before_a_fork_is_served_again_in_the_child() {
        if !in_a_process_of_its_own("tests::a_loop_served_before_a_fork_is_served_again_in_the_child") {
            return;
        }
        static LOOPS: Serving = Serving::new();
        let (stop, stopped) = channel::<()>();
        // The loop's thread has started before the fork: it is not still starting when the
        // process is copied.
        let (began, begun) = channel();
        LOOPS
            .serve("before-the-fork", move || {
                began.send(()).unwrap();
                let _ = stopped.recv();
            })
            .unwrap();
        begun.recv_timeout(WAIT).unwrap();
        assert_eq!(LOOPS.threads(), 1);
        // SAFETY: the child touches only this test's own threads, then ends with _exit, never
        // returning into the test harness.
        let child = unsafe { libc::fork() };
        assert!(child >= 0, "fork: {}", io::Error::last_os_error());
        if child == 0 {
            let served = catch_unwind(|| {
                assert_eq!(LOOPS.threads(), 0);
                static RAN_IN: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
                LOOPS
                    .serve("after-the-fork", || {
                        RAN_IN.store(std::process::id(), std::sync::atomic::Ordering::SeqCst);
                        loop {
                            thread::sleep(WAIT);
                        }
                    })
                    .unwrap();
                until("the child's loop was not served", || {
                    RAN_IN.load(std::sync::atomic::Ordering::SeqCst) == std::process::id()
                });
                assert_eq!(LOOPS.threads(), 1);
            });
            // SAFETY: ends the child without running the parent's exit handlers.
            unsafe { libc::_exit(if served.is_ok() { 0 } else { 1 }) };
        }
        let mut status = 0;
        // SAFETY: waits on the child this test forked.
        assert_eq!(unsafe { libc::waitpid(child, &mut status, 0) }, child);
        assert!(
            libc::WIFEXITED(status) && libc::WEXITSTATUS(status) == 0,
            "the child did not serve its loop: {status}"
        );
        assert_eq!(LOOPS.threads(), 1);
        drop(stop);
    }

    struct Spans(Mutex<Vec<(u32, Option<String>)>>);

    impl Recorder for Spans {
        const NAME: &'static str = "spans";
        type Record = u32;
        fn record(&self, record: u32) {
            self.0
                .lock()
                .unwrap()
                .push((record, thread::current().name().map(str::to_owned)));
        }
    }

    #[test]
    fn one_background_thread_serves_every_record_in_order() {
        static SPANS: Spans = Spans(Mutex::new(Vec::new()));
        for n in 0..50 {
            let recorder = &SPANS;
            TEST_RECORDING.run(Box::new(move || recorder.record(n))).unwrap();
        }
        let (done, ran) = sync_channel(1);
        TEST_RECORDING.run(Box::new(move || done.send(()).unwrap())).unwrap();
        ran.recv_timeout(WAIT).unwrap();
        let seen = SPANS.0.lock().unwrap();
        assert_eq!(
            seen.iter().map(|(n, _)| *n).collect::<Vec<_>>(),
            (0..50).collect::<Vec<_>>()
        );
        assert!(seen.iter().all(|(_, name)| name.as_deref() == Some("test-recorder")));
        assert_eq!(TEST_RECORDING.threads(), 1);
    }

    #[test]
    fn a_registered_recorder_is_listed_and_served_on_the_background_thread() {
        static SPANS: Spans = Spans(Mutex::new(Vec::new()));
        let spans = register(&SPANS);
        assert!(recorders().contains(&"spans"));
        spans.send(7).unwrap();
        let (done, ran) = sync_channel(1);
        RECORDING.run(Box::new(move || done.send(()).unwrap())).unwrap();
        ran.recv_timeout(WAIT).unwrap();
        assert_eq!(*SPANS.0.lock().unwrap(), vec![(7, Some("provisa-recorder".to_owned()))]);
        assert_eq!(RECORDING.threads(), 1);
    }
}
