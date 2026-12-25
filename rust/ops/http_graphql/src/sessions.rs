// REQ-2404: which principals' graph sessions (REQ-2176) hold nothing, as this worker's copies of
// them say. A kept Cypher read is served only to a caller whose session is known here: what one that
// holds something reads is Python's, and so is one nobody has read here.

use std::collections::HashMap;
use std::sync::{PoisonError, RwLock};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Default)]
pub struct Sessions(RwLock<HashMap<Box<str>, HashMap<Box<str>, f64>>>);

impl Sessions {
    /// The session of `user_id` in `schema` holds nothing. Python marks a session used as it reads
    /// it, at most once in a while: past `until` (seconds since 1970) the next read is Python's, so
    /// one read only here does not go past its retention.
    pub fn empty(&self, schema: &str, user_id: &str, until: f64) {
        let mut held = self.0.write().unwrap_or_else(PoisonError::into_inner);
        held.entry(schema.into()).or_default().insert(user_id.into(), until);
    }

    pub fn forget(&self, schema: &str, user_id: &str) {
        let mut held = self.0.write().unwrap_or_else(PoisonError::into_inner);
        if let Some(users) = held.get_mut(schema) {
            users.remove(user_id);
        }
    }

    pub fn clear(&self) {
        self.0.write().unwrap_or_else(PoisonError::into_inner).clear();
    }

    pub fn is_empty(&self, schema: &str, user_id: &str, at: SystemTime) -> bool {
        // Before 1970 nothing is known to be fresh.
        let Ok(at) = at.duration_since(UNIX_EPOCH) else { return false };
        let held = self.0.read().unwrap_or_else(PoisonError::into_inner);
        held.get(schema).and_then(|users| users.get(user_id)).is_some_and(|until| at.as_secs_f64() < *until)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    #[test]
    fn a_session_is_empty_while_it_is_known_to_be() {
        let (sessions, at) = (Sessions::default(), |s| UNIX_EPOCH + Duration::from_secs(s));
        assert!(!sessions.is_empty("org", "u", at(5)));
        sessions.empty("org", "u", 10.0);
        assert!(sessions.is_empty("org", "u", at(5)));
        assert!(!sessions.is_empty("org", "u", at(10)));
        assert!(!sessions.is_empty("org", "v", at(5)) && !sessions.is_empty("other", "u", at(5)));
        sessions.forget("org", "u");
        assert!(!sessions.is_empty("org", "u", at(5)));
        sessions.empty("org", "u", 10.0);
        sessions.clear();
        assert!(!sessions.is_empty("org", "u", at(5)));
    }
}
