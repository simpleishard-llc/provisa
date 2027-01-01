// Why a request the adapter was asked for is Python's to answer: each is counted by its reason, so
// that a kept read Python answered after all says why (provisa/observability/kept_plan_reasons.py).

use std::sync::atomic::{AtomicU64, Ordering};

macro_rules! reasons {
    ($($(#[$doc:meta])* $name:ident => $said:literal,)+) => {
        /// Why a request is Python's.
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        pub enum Why { $($(#[$doc])* $name,)+ }

        impl Why {
            pub const ALL: &'static [Self] = &[$(Self::$name,)+];

            /// The reason, as Python counts it.
            pub fn said(self) -> &'static str {
                match self { $(Self::$name => $said,)+ }
            }
        }
    };
}

reasons! {
    /// Nothing is published: the server is starting or stopping, or no read is kept yet.
    Unpublished => "no kept read is served now",
    Unread => "the adapter does not read such a request",
    Caller => "its caller is not known to this worker",
    /// The worker's watcher has not read them within their bound.
    Access => "its caller's access was not read in time",
    NotKept => "no read of it is kept",
    Ended => "its kept read has ended",
    Traces => "too many served requests' spans are still to be written",
    /// The caller's graph session holds something, or was not read here since it was written.
    GraphSession => "its caller's graph session is not known to hold nothing",
    /// The database a RUN names is not one Python has resolved for its session since it signed in.
    Database => "its session has not used its database since it signed in",
    Stats => "it asks for query stats its kept read has none of",
    Copy => "a copy it reads is Python's to judge",
    Rate => "its role's requests a second are at their limit",
    Clock => "the clock is before 1970",
    Value => "a value of it is one only Python binds",
    Closed => "its source was closed, or opened again",
    Session => "its connection's session is one only Python reads",
    Rows => "its rows are ones only Python writes",
    Cut => "a row limit cuts its answer",
    Warned => "its rows are answered with a warning",
    /// The source's error, whose words quote the statement as only Python writes it.
    Failure => "its source's error is Python's to word",
    Left => "its client left",
    Unrecorded => "nothing takes its audit record",
    Cache => "the response cache gave no answer",
}

/// How many requests were Python's, by why.
#[derive(Default)]
pub struct Passes([AtomicU64; Why::ALL.len()]);

impl Passes {
    pub fn count(&self, why: Why) {
        self.0[why as usize].fetch_add(1, Ordering::Relaxed);
    }

    /// Each reason counted since the last call, and how often.
    pub fn take(&self) -> Vec<(&'static str, u64)> {
        let counted = Why::ALL.iter().map(|why| (why.said(), self.0[*why as usize].swap(0, Ordering::Relaxed)));
        counted.filter(|(_, times)| *times > 0).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_pass_is_taken_once_by_its_own_reason() {
        let passes = Passes::default();
        for why in [Why::Unpublished, Why::Cache, Why::Cache] {
            passes.count(why);
        }
        assert_eq!(passes.take(), [(Why::Unpublished.said(), 1), (Why::Cache.said(), 2)]);
        assert!(passes.take().is_empty());
        let mut said: Vec<_> = Why::ALL.iter().map(|why| why.said()).collect();
        said.sort_unstable();
        said.dedup();
        assert_eq!(said.len(), Why::ALL.len());
    }
}
