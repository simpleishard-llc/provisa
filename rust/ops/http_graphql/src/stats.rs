// The query stats of a kept read (REQ-1517, REQ-2441): what of them is the read's, written once by
// Python as its own path writes it (provisa/executor/stats.py), and the times and the rows of each
// request in their places.

use std::time::Duration;

/// A stretch of a root field's stats, or the place of a value of the request's own.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum StatsPiece {
    Text(Box<str>),
    /// The milliseconds the field took, to a tenth.
    Elapsed,
    /// The same, whole.
    ElapsedWhole,
    /// The rows the field answered.
    Rows,
    /// The rows of these relationships it answered.
    Joined(Box<[Box<str>]>),
}

/// One root field's stats, each as JSON writes it.
#[derive(Debug, Clone)]
pub struct FieldStats {
    /// Its entries of `sources`, with a comma between two.
    pub sources: Box<[StatsPiece]>,
    /// Its part of the diagram, as text within a JSON string; empty when it has none.
    pub diagram: Box<[StatsPiece]>,
}

/// What a root field's read was, once its rows are written.
pub struct Ran<'a> {
    pub stats: &'a FieldStats,
    /// Without the time its client took to be sent them.
    pub elapsed: Duration,
    pub rows: u64,
    pub joined: Vec<(String, u64)>,
}

fn ms(of: Duration) -> f64 {
    of.as_secs_f64() * 1000.0
}

impl Ran<'_> {
    fn write(&self, pieces: &[StatsPiece], out: &mut String) {
        for piece in pieces {
            match piece {
                StatsPiece::Text(text) => out.push_str(text),
                StatsPiece::Elapsed => out.push_str(&format!("{:.1}", ms(self.elapsed))),
                StatsPiece::ElapsedWhole => out.push_str(&format!("{:.0}", ms(self.elapsed))),
                StatsPiece::Rows => out.push_str(&self.rows.to_string()),
                StatsPiece::Joined(names) => {
                    let of = self.joined.iter().filter(|(name, _)| names.iter().any(|n| **n == **name));
                    out.push_str(&of.map(|(_, rows)| rows).sum::<u64>().to_string());
                }
            }
        }
    }
}

/// `"provisa_stats":{..}` of a request that took `total` and whose fields ran as `ran`, in the
/// order they did. The response cache's answer ran none.
pub fn provisa_stats(total: Duration, ran: &[Ran<'_>]) -> String {
    let mut out = format!(r#""provisa_stats":{{"total_elapsed_ms":{:.1},"sources":["#, ms(total));
    for (at, field) in ran.iter().filter(|field| !field.stats.sources.is_empty()).enumerate() {
        if at > 0 {
            out.push(',');
        }
        field.write(&field.stats.sources, &mut out);
    }
    out.push(']');
    let drawn = ran.iter().filter(|field| !field.stats.diagram.is_empty());
    for (at, field) in drawn.clone().enumerate() {
        out.push_str(if at > 0 { "\\n\\n" } else { r#","mermaid":""# });
        field.write(&field.stats.diagram, &mut out);
    }
    if drawn.count() > 0 {
        out.push('"');
    }
    out.push('}');
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn text(of: &str) -> StatsPiece {
        StatsPiece::Text(of.into())
    }

    #[test]
    fn a_requests_own_values_are_written_in_their_places() {
        let sources = [text("{\"ms\":"), StatsPiece::Elapsed, text(",\"rows\":"), StatsPiece::Joined([
            "lines".into(),
            "notes".into(),
        ].into()), text("}")];
        let diagram = [text("a "), StatsPiece::ElapsedWhole, text("ms "), StatsPiece::Rows];
        let stats = FieldStats { sources: sources.into(), diagram: diagram.into() };
        let joined = || vec![("lines".to_string(), 3), ("other".to_string(), 50), ("notes".to_string(), 4)];
        let ran = |rows| Ran { stats: &stats, elapsed: Duration::from_micros(12_340), rows, joined: joined() };
        assert_eq!(
            provisa_stats(Duration::from_micros(20_060), &[ran(2), ran(0)]),
            r#""provisa_stats":{"total_elapsed_ms":20.1,"sources":[{"ms":12.3,"rows":7},{"ms":12.3,"rows":7}],"mermaid":"a 12ms 2\n\na 12ms 0"}"#
        );
    }

    #[test]
    fn an_answer_no_statement_gave_names_none() {
        let said = provisa_stats(Duration::ZERO, &[]);
        assert_eq!(said, r#""provisa_stats":{"total_elapsed_ms":0.0,"sources":[]}"#);
    }
}
