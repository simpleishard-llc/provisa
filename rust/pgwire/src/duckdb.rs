// DuckDB's types Arrow has no match for, as its lossless export carries them (arrow.opaque, in
// DuckDB's own bytes) and the value each of them holds, as provisa/executor/drivers/duckdb_arrow.py
// reads the same bytes. The pgwire and JSON encoders and the gRPC one (which reads this file in by
// path) decode them here, so every protocol answers the value and none its bytes (REQ-2195).

use arrow::array::*;
use arrow::datatypes::*;

const DAY_US: i64 = 86_400_000_000;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Kind {
    HugeInt,
    UHugeInt,
    VarInt,
    Bit,
    TimeTz,
}

/// A value of one of them.
#[derive(Clone, Debug, PartialEq)]
pub enum Value {
    Int(i128),
    /// An integer past i128, as its digits.
    BigInt(String),
    /// A varint's digits, or a bit string's '0's and '1's.
    Text(String),
    /// A TIMETZ: its microseconds of the day, to the day's end (24:00:00), and its offset in
    /// seconds east of UTC.
    TimeTz(i64, i32),
}

impl Kind {
    /// The kind `f` declares its values are of; None for any other field.
    pub fn of(f: &Field) -> Option<Kind> {
        let md = f.metadata();
        if md.get("ARROW:extension:name").map(String::as_str) != Some("arrow.opaque") {
            return None;
        }
        let said = md.get("ARROW:extension:metadata")?;
        if !said.contains("\"DuckDB\"") {
            return None;
        }
        let named = |n: &str| said.contains(&format!("\"type_name\":\"{n}\""));
        if named("hugeint") {
            Some(Kind::HugeInt)
        } else if named("uhugeint") {
            Some(Kind::UHugeInt)
        } else if named("varint") || named("bignum") {
            Some(Kind::VarInt)
        } else if named("bit") {
            Some(Kind::Bit)
        } else if named("time_tz") {
            Some(Kind::TimeTz)
        } else {
            None
        }
    }

    /// The value at `i` of an array of this kind, which is not null there.
    pub fn at(self, a: &ArrayRef, i: usize) -> Result<Value, String> {
        match a.data_type() {
            DataType::FixedSizeBinary(_) => self.value(a.as_fixed_size_binary().value(i)),
            DataType::Binary => self.value(a.as_binary::<i32>().value(i)),
            DataType::LargeBinary => self.value(a.as_binary::<i64>().value(i)),
            DataType::BinaryView => self.value(a.as_binary_view().value(i)),
            other => Err(format!("DuckDB's opaque type held as {other}")),
        }
    }

    /// The value DuckDB's bytes `raw` hold.
    pub fn value(self, raw: &[u8]) -> Result<Value, String> {
        let short = || format!("{self:?} held in {} bytes", raw.len());
        Ok(match self {
            Kind::HugeInt => Value::Int(i128::from_le_bytes(raw.try_into().map_err(|_| short())?)),
            Kind::UHugeInt => {
                let v = u128::from_le_bytes(raw.try_into().map_err(|_| short())?);
                match i128::try_from(v) {
                    Ok(v) => Value::Int(v),
                    Err(_) => Value::BigInt(v.to_string()),
                }
            }
            Kind::VarInt => {
                // A three-byte header (sign in its top bit, set for a non-negative value), then the
                // magnitude big-endian; a negative value has every byte inverted.
                if raw.len() < 3 {
                    return Err("a varint shorter than its header".into());
                }
                let negative = raw[0] & 0x80 == 0;
                let digits: Vec<u8> = raw[3..].iter().map(|b| if negative { !b } else { *b }).collect();
                let mut text = big_be_decimal(&digits);
                if negative && text != "0" {
                    text.insert(0, '-');
                }
                Value::Text(text)
            }
            Kind::Bit => {
                // The first byte counts the padding bits that open the bit string.
                let pad = *raw.first().unwrap_or(&0) as usize;
                let mut bits = String::with_capacity(raw.len().saturating_sub(1) * 8);
                for b in raw.iter().skip(1) {
                    for k in (0..8).rev() {
                        bits.push(if b >> k & 1 == 1 { '1' } else { '0' });
                    }
                }
                Value::Text(bits.get(pad..).unwrap_or("").to_string())
            }
            Kind::TimeTz => {
                // micros << 24 | (16h - 1s - offset)
                let packed = u64::from_le_bytes(raw.try_into().map_err(|_| short())?);
                Value::TimeTz((packed >> 24) as i64, (16 * 3600 - 1) - (packed & 0xFF_FFFF) as i32)
            }
        })
    }
}

/// A TIMETZ's text: PostgreSQL's (timetz_out), or with `iso` as JSON writes a time at any depth
/// (serialize.temporal_text), its offset's minutes always there. 24:00:00, which Python's time
/// cannot hold, is PostgreSQL's text under either, as a row holds it (duckdb_arrow._timetz).
#[allow(dead_code)] // each crate that reads this module in writes it in its own forms
pub fn timetz_text(us: i64, offset: i32, iso: bool) -> String {
    let secs = us / 1_000_000;
    let mut out = format!("{:02}:{:02}:{:02}", secs / 3600, secs / 60 % 60, secs % 60);
    if us % 1_000_000 != 0 {
        out.push_str(format!(".{:06}", us % 1_000_000).trim_end_matches('0'));
    }
    let a = offset.unsigned_abs();
    out.push_str(&format!("{}{:02}", if offset < 0 { '-' } else { '+' }, a / 3600));
    if a % 3600 != 0 || (iso && us < DAY_US) {
        out.push_str(&format!(":{:02}", a / 60 % 60));
    }
    if a % 60 != 0 {
        out.push_str(&format!(":{:02}", a % 60));
    }
    out
}

/// The decimal digits of a big-endian unsigned magnitude.
fn big_be_decimal(be: &[u8]) -> String {
    let mut limbs: Vec<u32> = vec![0]; // base 10^9, least significant first
    for &byte in be {
        let mut carry = byte as u64;
        for limb in limbs.iter_mut() {
            let v = (*limb as u64) * 256 + carry;
            *limb = (v % 1_000_000_000) as u32;
            carry = v / 1_000_000_000;
        }
        while carry > 0 {
            limbs.push((carry % 1_000_000_000) as u32);
            carry /= 1_000_000_000;
        }
    }
    let mut out = limbs.last().copied().unwrap_or(0).to_string();
    for limb in limbs.iter().rev().skip(1) {
        out.push_str(&format!("{limb:09}"));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_value_is_read_from_duckdbs_bytes() {
        let at = |k: Kind, raw: &[u8]| k.value(raw).unwrap();
        assert_eq!(at(Kind::HugeInt, &(-5i128).to_le_bytes()), Value::Int(-5));
        assert_eq!(at(Kind::UHugeInt, &5u128.to_le_bytes()), Value::Int(5));
        assert_eq!(
            at(Kind::UHugeInt, &u128::MAX.to_le_bytes()),
            Value::BigInt(u128::MAX.to_string())
        );
        assert_eq!(at(Kind::VarInt, &[0x80, 0, 1, 12]), Value::Text("12".into()));
        assert_eq!(at(Kind::VarInt, &[0x7F, 0xFF, 0xFE, !12]), Value::Text("-12".into()));
        assert_eq!(at(Kind::Bit, &[5, 0xFD]), Value::Text("101".into()));
        let packed = (3_723_000_000u64 << 24) | (16 * 3600 - 1 - 7200);
        assert_eq!(
            at(Kind::TimeTz, &packed.to_le_bytes()),
            Value::TimeTz(3_723_000_000, 7200)
        );
        assert!(Kind::HugeInt.value(&[1, 2]).is_err());
    }

    #[test]
    fn a_timetz_is_written_as_postgresql_and_as_json_write_it() {
        assert_eq!(timetz_text(3_723_500_000, 7200, false), "01:02:03.5+02");
        assert_eq!(timetz_text(3_723_500_000, 7200, true), "01:02:03.5+02:00");
        assert_eq!(timetz_text(0, -19_800, false), "00:00:00-05:30");
        assert_eq!(timetz_text(0, 3601, true), "00:00:00+01:00:01");
        assert_eq!(timetz_text(DAY_US, 0, true), "24:00:00+00");
    }
}
