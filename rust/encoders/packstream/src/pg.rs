//! The cells of PostgreSQL's own results as Bolt's rows hold them.

use encoder_cells::pgraw::PgRead;
use encoder_cells::pyval::{Dt, Error, Tz, P};
use encoder_cells::rows::Kind;

/// A result's columns' cells, and the buffer some of them borrow, kept as long as they are.
pub type Columns = (Vec<Vec<P<'static>>>, Vec<u8>);

/// `change` made of the value of a cell, or of each in a list.
fn each(cell: &mut P<'static>, change: &mut impl FnMut(&mut P<'static>)) {
    match cell {
        P::List(items) => items.iter_mut().for_each(|item| each(item, change)),
        value => change(value),
    }
}

fn at_offset(p: &mut P<'static>) {
    if let P::Dt(Dt { offset: Some(offset), tz, .. }) = p {
        *tz = Tz::Py(*offset);
    }
}

/// PostgreSQL's types inet and cidr, by oid.
const ADDRESS: i64 = 869;
const NETWORK: i64 = 650;

/// An address or a network as the text of the `ipaddress` value a row holds: PostgreSQL's, but for
/// an IPv4 address at the end of an IPv6 one that is not mapped to it (`::ffff:`), which is two more
/// groups, and for a network inside an array, whose length the cell leaves off when it is whole.
fn address(p: &mut P<'static>, network: bool) {
    let P::Str(text) = p else { return };
    let text = std::str::from_utf8(text).expect("PostgreSQL's text of an address is ASCII");
    let (at, length) = text.split_once('/').map_or((text, None), |(at, length)| (at, Some(length)));
    let sixth = at.contains(':');
    let mut said = if sixth && at.contains('.') { at.parse::<std::net::Ipv6Addr>().expect("an IPv6 address").to_string() } else { at.to_string() };
    if let Some(length) = length.or(network.then_some(if sixth { "128" } else { "32" })) {
        said.push('/');
        said.push_str(length);
    }
    *p = P::owned_str(said);
}

/// The cells of each of `read`'s results, which it borrows from. `offsets`: an instant in a named zone
/// is told by its offset there, as the PostgreSQL engine's rows hold one.
pub fn cells(read: &PgRead, offsets: bool) -> Result<Vec<Columns>, Error> {
    let batch = |(mut cells, arena): (Vec<Vec<P<'static>>>, encoder_cells::pgraw::Arena)| {
        for (column, kind) in cells.iter_mut().zip(read.kinds()) {
            if let Kind::Type(kind) = kind {
                if let ADDRESS | NETWORK = kind.abs() {
                    column.iter_mut().for_each(|cell| each(cell, &mut |p| address(p, kind.abs() == NETWORK)));
                }
            }
        }
        if offsets {
            at_offsets(&mut cells);
        }
        (cells, arena.into_vec())
    };
    Ok(read.columns()?.into_iter().map(batch).collect())
}

/// Each instant of `cells` told by its offset.
pub fn at_offsets(cells: &mut [Vec<P<'static>>]) {
    cells.iter_mut().flatten().for_each(|cell| each(cell, &mut at_offset));
}
