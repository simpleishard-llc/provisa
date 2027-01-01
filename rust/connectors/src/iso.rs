// The ISO 8601 forms Python's `date.fromisoformat` and `datetime.fromisoformat` read, so a value an
// API caller reads with them is read here alike (REQ-2491: a Neo4j source's date and timestamp
// columns, read as api_source.flattener reads them).

use chrono::{Duration as Days, NaiveDate, NaiveDateTime, NaiveTime};

fn digits(text: &str) -> Option<u32> {
    (!text.is_empty() && text.bytes().all(|b| b.is_ascii_digit()))
        .then(|| text.parse().ok())
        .flatten()
}

/// The date of `date.fromisoformat`'s forms: `YYYY-MM-DD`, `YYYYMMDD`, and the ISO week dates
/// `YYYY-Www[-D]`, `YYYYWww[D]`.
pub fn iso_date(text: &str) -> Option<NaiveDate> {
    if !text.is_ascii() {
        return None;
    }
    let year = digits(text.get(..4)?)? as i32;
    let rest = &text[4..];
    let (week, rest) = match rest.strip_prefix("-W").or_else(|| rest.strip_prefix('W')) {
        Some(week) => (true, week),
        None => (false, rest),
    };
    if week {
        let extended = text.as_bytes()[4] == b'-';
        let (week_number, day) = match (extended, rest.len()) {
            (_, 2) => (digits(rest)?, 1),
            (true, 4) if rest.as_bytes()[2] == b'-' => (digits(&rest[..2])?, digits(&rest[3..])?),
            (false, 3) => (digits(&rest[..2])?, digits(&rest[2..])?),
            _ => return None,
        };
        let weekday = match day {
            1 => chrono::Weekday::Mon,
            2 => chrono::Weekday::Tue,
            3 => chrono::Weekday::Wed,
            4 => chrono::Weekday::Thu,
            5 => chrono::Weekday::Fri,
            6 => chrono::Weekday::Sat,
            7 => chrono::Weekday::Sun,
            _ => return None,
        };
        return NaiveDate::from_isoywd_opt(year, week_number, weekday);
    }
    let (month, day) = match rest.len() {
        6 if rest.as_bytes()[0] == b'-' && rest.as_bytes()[3] == b'-' => (&rest[1..3], &rest[4..]),
        4 => (&rest[..2], &rest[2..]),
        _ => return None,
    };
    NaiveDate::from_ymd_opt(year, digits(month)?, digits(day)?)
}

/// The length of the date part of a `datetime.fromisoformat` text.
fn date_length(text: &str) -> usize {
    let b = text.as_bytes();
    if b.len() >= 10 && b[4] == b'-' && b[7] == b'-' {
        return 10;
    }
    if b.len() >= 8 && b[4] == b'-' && b[5] == b'W' {
        return if b.len() >= 10 && b[8] == b'-' { 10 } else { 8 };
    }
    if b.len() >= 5 && b[4] == b'W' {
        return if b.len() >= 8 && b[7].is_ascii_digit() {
            8
        } else {
            7
        };
    }
    8.min(b.len())
}

/// `HH[:MM[:SS[.f]]]` or `HH[MM[SS[.f]]]`, its fraction's first six digits its microseconds.
fn iso_time(text: &str) -> Option<NaiveTime> {
    let (whole, fraction) = match text.find(['.', ',']) {
        Some(at) => (&text[..at], Some(&text[at + 1..])),
        None => (text, None),
    };
    let parts: Vec<&str> = if whole.contains(':') {
        whole.split(':').collect()
    } else {
        whole
            .as_bytes()
            .chunks(2)
            .map(|c| std::str::from_utf8(c).ok())
            .collect::<Option<_>>()?
    };
    if parts.is_empty() || parts.len() > 3 || parts.iter().any(|p| p.len() != 2) {
        return None;
    }
    if fraction.is_some() && parts.len() != 3 {
        return None;
    }
    let field = |i: usize| parts.get(i).map_or(Some(0), |p| digits(p));
    let micros = match fraction {
        None => 0,
        Some(f) if f.is_empty() || !f.bytes().all(|b| b.is_ascii_digit()) => return None,
        Some(f) => {
            let mut six = f.as_bytes()[..f.len().min(6)].to_vec();
            six.resize(6, b'0');
            std::str::from_utf8(&six).ok()?.parse().ok()?
        }
    };
    NaiveTime::from_hms_micro_opt(field(0)?, field(1)?, field(2)?, micros)
}

/// The UTC wall time of a `datetime.fromisoformat` text: a date alone at midnight, a time with
/// an offset (`Z`, `±HH[:MM[:SS[.f]]]`) moved to UTC.
pub fn iso_timestamp(text: &str) -> Option<NaiveDateTime> {
    if !text.is_ascii() {
        return None;
    }
    let length = date_length(text);
    let day = iso_date(text.get(..length)?)?;
    let rest = &text[length..];
    if rest.is_empty() {
        return Some(day.and_time(NaiveTime::MIN));
    }
    let rest = &rest[1..]; // the separator: any one character
    let (time, offset) = match rest.find(['Z', '+', '-']) {
        Some(at) => (&rest[..at], Some(&rest[at..])),
        None => (rest, None),
    };
    let wall = day.and_time(iso_time(time)?);
    let seconds = match offset {
        None => 0,
        Some("Z") => 0,
        Some(offset) => {
            let sign = if offset.starts_with('-') { -1 } else { 1 };
            let given = iso_time(&offset[1..])?;
            sign * i64::from(chrono::Timelike::num_seconds_from_midnight(&given))
        }
    };
    wall.checked_sub_signed(Days::seconds(seconds))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn stamp(text: &str) -> Option<String> {
        iso_timestamp(text).map(|t| t.format("%Y-%m-%d %H:%M:%S%.6f").to_string())
    }

    #[test]
    fn a_date_is_read_in_each_iso_form() {
        let day = |y, m, d| NaiveDate::from_ymd_opt(y, m, d);
        assert_eq!(iso_date("2002-09-24"), day(2002, 9, 24));
        assert_eq!(iso_date("20020924"), day(2002, 9, 24));
        assert_eq!(iso_date("2020-W01-1"), day(2019, 12, 30));
        assert_eq!(iso_date("2020W011"), day(2019, 12, 30));
        assert_eq!(iso_date("2020-W01"), day(2019, 12, 30));
        assert_eq!(iso_date("2002-09-24Z"), None);
        assert_eq!(iso_date("2002-9-24"), None);
        assert_eq!(iso_date("2002-02-30"), None);
    }

    #[test]
    fn a_timestamp_is_its_utc_wall_time() {
        assert_eq!(
            stamp("2002-05-30T09:00:00").as_deref(),
            Some("2002-05-30 09:00:00.000000")
        );
        assert_eq!(
            stamp("2002-05-30 09:30:10.5").as_deref(),
            Some("2002-05-30 09:30:10.500000")
        );
        assert_eq!(
            stamp("2002-05-30T09:30:10Z").as_deref(),
            Some("2002-05-30 09:30:10.000000")
        );
        assert_eq!(
            stamp("2002-05-30T09:30:10-06:00").as_deref(),
            Some("2002-05-30 15:30:10.000000")
        );
        assert_eq!(
            stamp("2002-05-30T09:30:10+0530").as_deref(),
            Some("2002-05-30 04:00:10.000000")
        );
        assert_eq!(
            stamp("2002-05-30").as_deref(),
            Some("2002-05-30 00:00:00.000000")
        );
        assert_eq!(
            stamp("2002-05-30T09").as_deref(),
            Some("2002-05-30 09:00:00.000000")
        );
        assert_eq!(stamp("2002-05-30T24:00:00"), None);
        assert_eq!(stamp("someday"), None);
    }
}
