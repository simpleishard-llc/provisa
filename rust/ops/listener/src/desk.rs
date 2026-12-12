// Who answers a request.

/// Who answers what a client has just sent.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Owner {
    /// The Python server, given the bytes as they were read.
    Python,
}

/// THE PLACE WHERE THE HTTP GRAPHQL ADAPTER ANSWERS (rust-ops-http-graphql). It is asked with what
/// a connection sent while Python owes it no answer, before Python hears of the connection: a kept
/// `POST /data/graphql` gets an owner of its own here, and everything else stays Python's. Today
/// that is every request, and a connection once given to Python is Python's until it ends.
pub fn whose(_read: &[u8]) -> Owner {
    Owner::Python
}
