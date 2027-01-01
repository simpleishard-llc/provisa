// The copies of projections a worker keeps between calls, one for each. A copy is kept with the
// version of the row it was read from and given only for that version, so one whose row was
// changed is never given; within a stated size, the least used let go first.

use std::collections::HashMap;
use std::sync::{Mutex, MutexGuard};

use crate::Graph;

struct Copy {
    version: String,
    graph: Graph,
    bytes: usize,
    used: u64,
}

#[derive(Default)]
struct Held {
    /// By owner (whose projection it is, and where), then by name.
    copies: HashMap<(String, String), Copy>,
    bytes: usize,
    uses: u64,
}

impl Held {
    fn let_go(&mut self, key: &(String, String)) {
        if let Some(copy) = self.copies.remove(key) {
            self.bytes -= copy.bytes;
        }
    }
}

pub struct Kept {
    /// The most bytes the copies take together.
    limit: usize,
    held: Mutex<Held>,
}

impl Kept {
    pub fn new(limit: usize) -> Kept {
        Kept { limit, held: Mutex::default() }
    }

    fn held(&self) -> MutexGuard<'_, Held> {
        // Nothing done under the lock leaves the counts half changed, so a panic elsewhere in a
        // holder's thread is no reason to refuse the copies.
        self.held.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// The copy of `owner`'s projection `name` as of `version`. One of another version is let go:
    /// its row says `version` now.
    pub fn get(&self, owner: &str, name: &str, version: &str) -> Option<Graph> {
        let mut held = self.held();
        held.uses += 1;
        let used = held.uses;
        let key = (owner.to_string(), name.to_string());
        let copy = held.copies.get_mut(&key)?;
        if copy.version == version {
            copy.used = used;
            return Some(copy.graph.clone());
        }
        held.let_go(&key);
        None
    }

    /// Keep `graph` as the copy of `owner`'s projection `name`, in place of any other. One larger
    /// than the limit is not kept.
    pub fn put(&self, owner: &str, name: &str, version: &str, graph: Graph) {
        let bytes = graph.bytes();
        let key = (owner.to_string(), name.to_string());
        let mut held = self.held();
        held.let_go(&key);
        if bytes > self.limit {
            return;
        }
        while held.bytes + bytes > self.limit {
            let least = held.copies.iter().min_by_key(|(_, copy)| copy.used).map(|(k, _)| k.clone());
            match least {
                Some(least) => held.let_go(&least),
                None => break,
            }
        }
        held.uses += 1;
        held.bytes += bytes;
        let used = held.uses;
        let version = version.to_string();
        held.copies.insert(key, Copy { version, graph, bytes, used });
    }

    /// Let go of the copy of `owner`'s projection `name`, or of each of `owner`'s; one as of
    /// `version`, the version just written, stays.
    pub fn forget(&self, owner: &str, name: Option<&str>, version: Option<&str>) {
        let mut held = self.held();
        let gone: Vec<_> = held
            .copies
            .iter()
            .filter(|((o, n), copy)| {
                o == owner && name.is_none_or(|name| n == name) && version != Some(copy.version.as_str())
            })
            .map(|(key, _)| key.clone())
            .collect();
        for key in gone {
            held.let_go(&key);
        }
    }

    /// How many copies are kept, and the bytes they take.
    pub fn size(&self) -> (usize, usize) {
        let held = self.held();
        (held.copies.len(), held.bytes)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::build::Building;

    /// A graph of `nodes` nodes: 16 bytes each and 4.
    fn graph(nodes: i64) -> Graph {
        let mut b = Building::default();
        b.label(&(0..nodes).collect::<Vec<_>>(), "N").unwrap();
        b.finish(vec![]).unwrap()
    }

    #[test]
    fn a_copy_is_given_to_its_owner_for_its_version_alone() {
        let kept = Kept::new(1000);
        kept.put("ada", "g", "1", graph(2));
        assert!(kept.get("ada", "g", "1").is_some());
        assert!(kept.get("bob", "g", "1").is_none());
        assert!(kept.get("ada", "h", "1").is_none());
        assert!(kept.get("ada", "g", "2").is_none());
        assert_eq!(kept.size(), (0, 0));
    }

    #[test]
    fn the_least_used_goes_first_and_one_over_the_limit_is_not_kept() {
        let each = graph(10).bytes();
        let kept = Kept::new(2 * each);
        kept.put("ada", "a", "1", graph(10));
        kept.put("ada", "b", "1", graph(10));
        assert!(kept.get("ada", "a", "1").is_some());
        kept.put("bob", "c", "1", graph(10));
        assert_eq!(kept.size(), (2, 2 * each));
        assert!(kept.get("ada", "b", "1").is_none());
        assert!(kept.get("ada", "a", "1").is_some());
        kept.put("ada", "a", "2", graph(100));
        assert!(kept.get("ada", "a", "2").is_none());
        assert_eq!(kept.size(), (1, each));
    }

    #[test]
    fn what_is_forgotten_is_the_owners_and_not_the_version_just_written() {
        let kept = Kept::new(10_000);
        for (owner, name) in [("ada", "a"), ("ada", "b"), ("bob", "a")] {
            kept.put(owner, name, "1", graph(1));
        }
        kept.forget("ada", Some("a"), Some("1"));
        assert_eq!(kept.size().0, 3);
        kept.forget("ada", Some("a"), Some("2"));
        assert_eq!(kept.size().0, 2);
        kept.forget("ada", None, None);
        assert!(kept.get("bob", "a", "1").is_some());
        assert_eq!(kept.size().0, 1);
    }
}
