// The binary form a graph is kept in: a mark, then each array's length and its values, little
// endian. A worker reads what another wrote, so every number read is checked before it is used as
// a position: bytes that are no graph are an error, never a panic in an algorithm.

use std::sync::Arc;

use crate::{Column, Graph, Links, Lists, Nodes, Values, VALUE};

/// The mark of this form. Another form has another mark.
pub const MARK: &[u8; 8] = b"PVGRAPH1";

trait Number: Copy {
    const SIZE: usize;
    fn put(self, out: &mut Vec<u8>);
    fn read(bytes: &[u8]) -> Self;
}

macro_rules! number {
    ($($t:ty),*) => {$(
        impl Number for $t {
            const SIZE: usize = size_of::<$t>();
            fn put(self, out: &mut Vec<u8>) {
                out.extend_from_slice(&self.to_le_bytes());
            }
            fn read(bytes: &[u8]) -> Self {
                <$t>::from_le_bytes(bytes.try_into().expect("as many bytes as the number has"))
            }
        }
    )*};
}
number!(u8, u16, u32, u64, i64, f64);

fn put<T: Number>(out: &mut Vec<u8>, values: &[T]) {
    (values.len() as u64).put(out);
    out.reserve(values.len() * T::SIZE);
    for value in values {
        value.put(out);
    }
}

fn put_text(out: &mut Vec<u8>, text: &str) {
    put(out, text.as_bytes());
}

fn put_texts(out: &mut Vec<u8>, texts: &[String]) {
    (texts.len() as u64).put(out);
    for text in texts {
        put_text(out, text);
    }
}

/// Numbers below `count`, in as few bytes each as it takes: most graphs have few types.
fn put_small(out: &mut Vec<u8>, values: &[u32], count: usize) {
    if count <= 1 << 8 {
        put(out, &values.iter().map(|v| *v as u8).collect::<Vec<_>>());
    } else if count <= 1 << 16 {
        put(out, &values.iter().map(|v| *v as u16).collect::<Vec<_>>());
    } else {
        put(out, values);
    }
}

fn put_column(out: &mut Vec<u8>, name: &str, column: &Column) {
    put_text(out, name);
    put(out, &column.held);
    match &column.values {
        Values::Whole(v) => {
            0u8.put(out);
            put(out, v);
        }
        Values::Real(v) => {
            1u8.put(out);
            put(out, v);
        }
        Values::Wholes(v) => {
            2u8.put(out);
            put(out, &v.ends);
            put(out, &v.items);
        }
        Values::Reals(v) => {
            3u8.put(out);
            put(out, &v.ends);
            put(out, &v.items);
        }
        Values::Json(v) => {
            4u8.put(out);
            put(out, &v.ends);
            put(out, &v.items);
        }
    }
}

pub fn packed(graph: &Graph) -> Vec<u8> {
    let (nodes, links) = (&graph.nodes, &graph.links);
    let mut out = Vec::with_capacity(graph.bytes() + 1024);
    out.extend_from_slice(MARK);
    put(&mut out, &nodes.ids);
    put_texts(&mut out, &nodes.labels);
    (nodes.sets.len() as u64).put(&mut out);
    for set in &nodes.sets {
        put(&mut out, set);
    }
    put_small(&mut out, &nodes.set_of, nodes.sets.len());
    (graph.properties.len() as u64).put(&mut out);
    for (name, column) in &graph.properties {
        put_column(&mut out, name, column);
    }
    put(&mut out, &links.starts);
    put(&mut out, &links.targets);
    put_texts(&mut out, &links.types);
    put_small(&mut out, &links.type_of, links.types.len());
    (links.values.len() as u64).put(&mut out);
    for (name, column) in &links.values {
        put_column(&mut out, name, column);
    }
    out
}

struct Reading<'a>(&'a [u8]);

const SHORT: &str = "it ends before the graph does";

impl Reading<'_> {
    fn bytes(&mut self, count: usize) -> Result<&[u8], String> {
        if count > self.0.len() {
            return Err(SHORT.to_string());
        }
        let (some, rest) = self.0.split_at(count);
        self.0 = rest;
        Ok(some)
    }

    fn one<T: Number>(&mut self) -> Result<T, String> {
        Ok(T::read(self.bytes(T::SIZE)?))
    }

    /// How many of what takes at least `least` bytes each follow.
    fn count(&mut self, least: usize) -> Result<usize, String> {
        let count = self.one::<u64>()? as usize;
        if count > self.0.len() / least {
            return Err(SHORT.to_string());
        }
        Ok(count)
    }

    fn many<T: Number>(&mut self) -> Result<Vec<T>, String> {
        let count = self.count(T::SIZE)?;
        Ok(self.bytes(count * T::SIZE)?.chunks_exact(T::SIZE).map(T::read).collect())
    }

    fn text(&mut self) -> Result<String, String> {
        String::from_utf8(self.many()?).map_err(|e| e.to_string())
    }

    fn texts(&mut self) -> Result<Vec<String>, String> {
        (0..self.count(8)?).map(|_| self.text()).collect()
    }

    /// `length` numbers below `count` (`put_small`).
    fn small(&mut self, count: usize, length: usize) -> Result<Vec<u32>, String> {
        let values: Vec<u32> = if count <= 1 << 8 {
            self.many::<u8>()?.into_iter().map(u32::from).collect()
        } else if count <= 1 << 16 {
            self.many::<u16>()?.into_iter().map(u32::from).collect()
        } else {
            self.many()?
        };
        below(&values, count)?;
        lengths(values.len(), length)?;
        Ok(values)
    }

    fn lists<T: Number>(&mut self) -> Result<Lists<T>, String> {
        let ends: Vec<u64> = self.many()?;
        let items: Vec<T> = self.many()?;
        rising(&ends, items.len() as u64)?;
        Ok(Lists { ends, items })
    }

    fn column(&mut self, length: usize) -> Result<(String, Column), String> {
        let name = self.text()?;
        let held: Vec<u8> = self.many()?;
        let values = match self.one::<u8>()? {
            0 => Values::Whole(self.many()?),
            1 => Values::Real(self.many()?),
            2 => Values::Wholes(self.lists()?),
            3 => Values::Reals(self.lists()?),
            4 => Values::Json(self.lists()?),
            other => return Err(format!("no kind of property is numbered {other}")),
        };
        let column = Column { values, held };
        lengths(column.len(), length)?;
        if !column.held.is_empty() {
            lengths(column.held.len(), length)?;
        }
        if column.held.iter().any(|state| *state > VALUE) {
            return Err("a property neither held nor not".to_string());
        }
        Ok((name, column))
    }
}

fn lengths(found: usize, wanted: usize) -> Result<(), String> {
    if found == wanted {
        return Ok(());
    }
    Err(format!("an array of {found} where {wanted} belong"))
}

fn below(values: &[u32], count: usize) -> Result<(), String> {
    match values.iter().max() {
        Some(most) if *most as usize >= count => Err(format!("{most} where {count} are numbered")),
        _ => Ok(()),
    }
}

fn rising(ends: &[u64], last: u64) -> Result<(), String> {
    if ends.windows(2).any(|w| w[0] > w[1]) || ends.last().copied().unwrap_or(0) != last {
        return Err("lists that do not end where the next begins".to_string());
    }
    Ok(())
}

/// The graph `bytes` hold, or why they hold none.
pub fn unpacked(bytes: &[u8]) -> Result<Graph, String> {
    let Some(rest) = bytes.strip_prefix(MARK) else {
        return Err("it does not begin with this form's mark".to_string());
    };
    let mut from = Reading(rest);
    let ids: Vec<i64> = from.many()?;
    let labels = from.texts()?;
    let sets: Vec<Vec<u32>> = (0..from.count(8)?).map(|_| from.many()).collect::<Result<_, _>>()?;
    for set in &sets {
        below(set, labels.len())?;
    }
    let set_of = from.small(sets.len(), ids.len())?;
    let properties = (0..from.count(8)?)
        .map(|_| from.column(ids.len()).map(|(name, column)| (name, Arc::new(column))))
        .collect::<Result<_, _>>()?;
    let starts: Vec<u32> = from.many()?;
    let targets: Vec<u32> = from.many()?;
    lengths(starts.len(), ids.len() + 1)?;
    below(&targets, ids.len())?;
    if starts[0] != 0
        || starts.windows(2).any(|w| w[0] > w[1])
        || starts[ids.len()] as usize != targets.len()
    {
        return Err("relationships that do not begin where a node's do".to_string());
    }
    let types = from.texts()?;
    let type_of = from.small(types.len(), targets.len())?;
    let values = (0..from.count(8)?)
        .map(|_| from.column(targets.len()))
        .collect::<Result<_, _>>()?;
    if !from.0.is_empty() {
        return Err(format!("{} bytes follow the graph", from.0.len()));
    }
    Ok(Graph {
        nodes: Arc::new(Nodes { ids, labels, sets, set_of }),
        properties,
        links: Arc::new(Links { starts, targets, types, type_of, values }),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::build::{related, Building, Orientation};

    fn graph() -> Graph {
        let mut b = Building::default();
        let sets = [vec!["A".to_string()], vec!["B".to_string(), "A".to_string()], vec![]];
        b.rows(&[4, -5, 1 << 50], &sets, &[0, 1, 2]).unwrap();
        let kinds = ["R".to_string(), "S".to_string()];
        b.relate(&[4, 4, -5], &[-5, 4, 4], &kinds, &[0, 1, 0], Orientation::Natural).unwrap();
        let whole = Column { values: Values::Whole(vec![1, 0, i64::MIN]), held: vec![2, 0, 2] };
        let real = Column { values: Values::Real(vec![0.1, f64::INFINITY, -0.0]), held: vec![] };
        let wholes = Lists { ends: vec![2, 2, 3], items: vec![1, 2, 3] };
        let reals = Lists { ends: vec![0, 1, 1], items: vec![2.5] };
        let json = Lists { ends: vec![3, 7, 7], items: b"\"x\"null".to_vec() };
        let g = b
            .finish(vec![
                ("whole".to_string(), whole),
                ("réel".to_string(), real),
                ("wholes".to_string(), Column { values: Values::Wholes(wholes), held: vec![] }),
                ("reals".to_string(), Column { values: Values::Reals(reals), held: vec![] }),
                ("json".to_string(), Column { values: Values::Json(json), held: vec![2, 1, 0] }),
            ])
            .unwrap();
        related(&g, &[0], &[2], "T", Some(("w", &[0.75]))).unwrap()
    }

    #[test]
    fn a_graph_is_read_back_as_it_was() {
        assert_eq!(unpacked(&packed(&graph())), Ok(graph()));
        let none = Building::default().finish(vec![]).unwrap();
        assert_eq!(unpacked(&packed(&none)), Ok(none));
    }

    #[test]
    fn more_types_than_a_byte_numbers_are_read_back() {
        let mut b = Building::default();
        b.label(&[1], "N").unwrap();
        let kinds: Vec<String> = (0..300).map(|i| format!("R{i}")).collect();
        let every: Vec<u32> = (0..300).collect();
        b.relate(&[1; 300], &[1; 300], &kinds, &every, Orientation::Natural).unwrap();
        let g = b.finish(vec![]).unwrap();
        assert_eq!(unpacked(&packed(&g)), Ok(g));
    }

    #[test]
    fn bytes_that_are_no_graph_are_an_error() {
        let whole = packed(&graph());
        for end in 0..whole.len() {
            assert!(unpacked(&whole[..end]).is_err(), "cut at {end}");
        }
        // A byte changed gives a graph or an error, and either can be packed or told.
        for at in 0..whole.len() {
            for change in [1, 0x80, 0xff] {
                let mut other = whole.clone();
                other[at] ^= change;
                if let Ok(read) = unpacked(&other) {
                    packed(&read);
                }
            }
        }
        let mut longer = whole;
        longer.push(0);
        assert!(unpacked(&longer).is_err());
        assert!(unpacked(b"\x78\x9c old").unwrap_err().contains("mark"));
    }
}
