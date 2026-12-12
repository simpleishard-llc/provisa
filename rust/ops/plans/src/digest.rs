// The SHA-256 a plan is found by, over parts written so that no two sequences of parts share their
// bytes: each is its kind, its length and its content.

use ring::digest::{Context, SHA256};

use crate::Digest;

pub struct Digester(Context);

impl Default for Digester {
    fn default() -> Self {
        Self(Context::new(&SHA256))
    }
}

impl Digester {
    /// One part of `kind`, whose content is `bytes`.
    pub fn part(&mut self, kind: u8, bytes: &[u8]) {
        self.open(kind, bytes.len());
        self.0.update(bytes);
    }

    /// The start of a part that holds `count` others, which follow.
    pub fn open(&mut self, kind: u8, count: usize) {
        let mut head = [kind; 9];
        head[1..].copy_from_slice(&(count as u64).to_le_bytes());
        self.0.update(&head);
    }

    pub fn finish(self) -> Digest {
        let mut out = [0; 32];
        out.copy_from_slice(self.0.finish().as_ref());
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn of(parts: &[(u8, &[u8])]) -> Digest {
        let mut digester = Digester::default();
        for (kind, bytes) in parts {
            digester.part(*kind, bytes);
        }
        digester.finish()
    }

    #[test]
    fn parts_that_join_to_the_same_bytes_differ() {
        assert_eq!(of(&[(b's', b"ab")]), of(&[(b's', b"ab")]));
        assert_ne!(of(&[(b's', b"ab")]), of(&[(b's', b"a"), (b's', b"b")]));
        assert_ne!(of(&[(b's', b"1")]), of(&[(b'i', b"1")]));
        assert_ne!(of(&[]), of(&[(b's', b"")]));
    }
}
