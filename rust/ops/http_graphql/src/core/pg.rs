// A kept statement run on a PostgreSQL connection the adapter drives itself, on the listener's event
// loop: its source's, or the engine's.

use std::ffi::CString;
use std::sync::Arc;
use std::time::Instant;

use ops_bind::{postgres, Bound};
use ops_pgexec::{After, Cancelled, Exchange, Failure, Format, Statement, Stop, Values};
use tokio::time::timeout_at;

use super::run::{Given, Running};
use super::source::{Connection, Connections, Later, Lending, Part, Reading, Ready, Rows, Statements, Stopped};
use super::why::Why;

/// The statements of one pool's connections.
pub struct PgStatements {
    connections: Arc<dyn Connections>,
}

impl PgStatements {
    pub fn new(connections: Arc<dyn Connections>) -> Self {
        Self { connections }
    }
}

impl Statements for PgStatements {
    fn ready(self: Arc<Self>, bound: Bound) -> Option<Ready> {
        let (values, types) = postgres::wire(&bound.values).ok()?;
        let text = CString::new(&*bound.text).ok()?;
        let statement = Statement { text: text.into(), types, zone: None, result: Format::Text };
        Some(Box::new(move |asking| {
            // An answer already begun does not wait for another.
            let turn = match asking.held.take() {
                Some(connection) => Turn::Held(connection),
                None => Turn::Waits(self.connections.clone().lend()),
            };
            Some(Box::new(PgReading {
                running: None,
                connection: None,
                turn: Some((turn, statement, values)),
                rows: asking.rows,
                until: asking.until,
                ended: None,
            }))
        }))
    }

    fn closed(&self) -> bool {
        self.connections.closed()
    }
}

/// How a statement has its connection.
enum Turn {
    Held(Connection),
    Waits(Lending),
}

struct PgReading {
    /// Dropped before its connection is given back.
    running: Option<Running>,
    connection: Option<Connection>,
    /// What is still to be sent, and the connection it waits for.
    turn: Option<(Turn, Statement, Values)>,
    rows: i32,
    until: Instant,
    ended: Option<Cancelled>,
}

impl PgReading {
    /// Sends the statement, once a connection is lent. Why there is none when the request ended
    /// first, or none could be opened.
    async fn begin(&mut self) -> Result<(), Stopped> {
        match self.ended {
            Some(Cancelled::ClientGone) => return Err(Stopped::Source(Failure::ClientGone)),
            // The server is stopping, which ends Python's requests too.
            Some(Cancelled::Deadline) => return Err(Stopped::Python(Why::Unpublished)),
            None => {}
        }
        if let Some((turn @ Turn::Waits(_), ..)) = &mut self.turn {
            let Turn::Waits(lending) = turn else { unreachable!("matched") };
            // Its place in the line is kept while the request looks elsewhere.
            let lent = timeout_at(self.until.into(), lending.as_mut()).await;
            // Its time went waiting its turn: Python's would go again.
            *turn = Turn::Held(lent.unwrap_or(Err(Stopped::Source(Failure::Deadline)))?);
        }
        let Some((Turn::Held(connection), statement, values)) = self.turn.take() else {
            unreachable!("a statement is sent once, on the connection it was lent")
        };
        // The encoder reads no other session's text, and the values were written for UTF-8.
        if !connection.session.facts.raw_readable {
            connection.give_back(After::Keep);
            return Err(Stopped::Python(Why::Session));
        }
        if !connection.session.begin() {
            return Err(Stopped::Python(Why::Session));
        }
        let stop = Stop::new();
        let exchange = Exchange::new(connection.session.clone(), stop.clone(), &statement, values);
        self.running = Some(Running::new(exchange.in_chunks(self.rows), stop, self.until));
        self.connection = Some(connection);
        Ok(())
    }
}

impl Reading for PgReading {
    fn next(&mut self) -> Later<'_, Result<Part, Stopped>> {
        Box::pin(async move {
            if self.running.is_none() {
                self.begin().await?;
            }
            let running = self.running.as_mut().expect("begun");
            Ok(match running.next().await.map_err(Stopped::Source)? {
                Given::Rows(rows) => Part::Rows(Rows::Pg(Arc::new(rows))),
                Given::Last(rows) => Part::Last(Rows::Pg(Arc::new(rows))),
            })
        })
    }

    fn zone(&self) -> Option<&str> {
        self.connection.as_ref().and_then(|connection| connection.session.facts.zone.as_deref())
    }

    fn cancel(&mut self, why: Cancelled) {
        self.ended = Some(why);
        if let Some(running) = &self.running {
            running.cancel(why);
        }
    }

    fn end(&mut self) -> Later<'_, ()> {
        Box::pin(async move {
            if let Some(running) = &mut self.running {
                running.abandon().await;
            }
        })
    }

    fn over(self: Box<Self>) -> Later<'static, Option<Connection>> {
        Box::pin(async move {
            let Self { running, connection, .. } = *self;
            match (running, connection) {
                (Some(running), Some(connection)) => match running.over().await {
                    After::Keep => Some(connection),
                    After::Discard => {
                        connection.give_back(After::Discard);
                        None
                    }
                },
                _ => None,
            }
        })
    }
}
