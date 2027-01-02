// A reply on its way to the client: written whole at once when it is small, and otherwise in
// parts as its rows are (REQ-2399). The front writes its frames; when a part goes is decided here.

use std::time::{Duration, Instant};

use ops_pgexec::Cancelled;

use crate::core::run::{Client, Limits};

/// What is held of a reply before it is sent, when its rows have not said so first: past it a
/// failure is the reply's, not the request's.
const HELD: usize = 64 * 1024 * 1024;
/// The least sent at a time of a reply on its way.
const PART: usize = 64 * 1024;

/// How a front's protocol frames a reply.
pub trait Frame {
    /// The reply's head, written once, before its first part.
    fn head(&self, out: &mut Vec<u8>);
    /// One part of the document.
    fn part(&self, text: &[u8], out: &mut Vec<u8>);
    /// What ends the reply, after its last part.
    fn end(&self, out: &mut Vec<u8>);
}

/// A reply and how much of it the client has.
pub struct Out<F> {
    pub frame: F,
    /// What is written of the document and not yet sent.
    pub text: Vec<u8>,
    /// Whether the head and a part of the document have been sent.
    pub begun: bool,
    /// How long the client has taken to be sent what it has.
    pub took: Duration,
    sent: u64,
}

impl<F: Frame> Out<F> {
    pub fn new(frame: F) -> Self {
        Self { frame, text: Vec::new(), begun: false, took: Duration::ZERO, sent: 0 }
    }

    /// The document's bytes the client has been sent.
    pub fn sent(&self) -> u64 {
        self.sent
    }

    /// The document's bytes, sent or not.
    pub fn document(&self) -> u64 {
        self.sent + self.text.len() as u64
    }

    /// `may_begin`: what is written can no longer be taken back.
    pub fn is_due(&self, may_begin: bool) -> bool {
        self.text.len() >= if self.begun || may_begin { PART } else { HELD }
    }

    /// Sends what is written so far.
    pub async fn send<C: Client>(&mut self, limits: &mut Limits<'_, C>) -> Result<(), Cancelled> {
        let mut out = Vec::with_capacity(self.text.len() + if self.begun { 32 } else { 512 });
        if !self.begun {
            self.begun = true;
            self.frame.head(&mut out);
        }
        self.frame.part(&self.text, &mut out);
        let text = self.text.len() as u64;
        self.text.clear();
        let begun = Instant::now();
        let sent = limits.send(&out).await;
        self.took += begun.elapsed();
        sent?;
        self.sent += text;
        Ok(())
    }

    /// What is left to send, which ends the reply: one part when it is all of it.
    pub fn rest(self) -> Vec<u8> {
        let mut out = Vec::with_capacity(self.text.len() + 512);
        if !self.begun {
            self.frame.head(&mut out);
        }
        if !self.text.is_empty() {
            self.frame.part(&self.text, &mut out);
        }
        self.frame.end(&mut out);
        out
    }
}
