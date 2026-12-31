// Python 3.12's `date.fromisoformat` and `datetime.fromisoformat`, as CPython's _datetime module
// parses (Modules/_datetimemodule.c): the forms each accepts, and its words for each it refuses,
// a form it does not know before a field out of its range. A SPARQL binding's value is read as a
// date or a timestamp column by these, as the API caller's flattener reads it (sparql.rs).

use chrono::{Duration, NaiveDate, NaiveDateTime, NaiveTime};

use crate::python::{self, Raised};

const MINYEAR: i32 = 1;
const MAXYEAR: i32 = 9999;

fn invalid(text: &[u8]) -> Raised {
    Raised::value(format!(
        "Invalid isoformat string: {}",
        python::repr_text(text)
    ))
}

/// The byte at `at`, or the NUL C reads past the end.
fn at(text: &[u8], at: usize) -> u8 {
    text.get(at).copied().unwrap_or(0)
}

/// `parse_digits`: `count` ASCII digits from `p`; the number and where they end.
fn digits(text: &[u8], p: usize, count: usize) -> Option<(i64, usize)> {
    let mut value = 0i64;
    for i in 0..count {
        let b = at(text, p + i);
        if !b.is_ascii_digit() {
            return None;
        }
        value = value * 10 + i64::from(b - b'0');
    }
    Some((value, p + count))
}

fn is_leap(year: i64) -> bool {
    year % 4 == 0 && (year % 100 != 0 || year % 400 == 0)
}

fn days_in_month(year: i64, month: i64) -> i64 {
    match month {
        2 if is_leap(year) => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    }
}

/// `iso_to_ymd`: an ISO week date as its day, None where `fromisoformat` refuses it.
fn iso_to_ymd(year: i64, week: i64, day: i64) -> Option<(i64, i64, i64)> {
    if !(i64::from(MINYEAR)..=i64::from(MAXYEAR)).contains(&year) {
        return None;
    }
    let jan1 = NaiveDate::from_ymd_opt(year as i32, 1, 1)?;
    if !(1..53).contains(&week) {
        // A year has 53 weeks when it starts on a Thursday, or a Wednesday in a leap year.
        let first = chrono::Datelike::weekday(&jan1).number_from_monday();
        if !(week == 53 && (first == 4 || (first == 3 && is_leap(year)))) {
            return None;
        }
    }
    if !(1..8).contains(&day) {
        return None;
    }
    // The Monday of week 1: the week holding the year's first Thursday.
    let back = i64::from(chrono::Datelike::weekday(&jan1).num_days_from_monday());
    let monday = if back > 3 {
        jan1 + Duration::days(7 - back)
    } else {
        jan1 - Duration::days(back)
    };
    let date = monday + Duration::days((week - 1) * 7 + day - 1);
    Some((
        i64::from(chrono::Datelike::year(&date)),
        i64::from(chrono::Datelike::month(&date)),
        i64::from(chrono::Datelike::day(&date)),
    ))
}

/// `parse_isoformat_date`: the year, month and day of the date `text` begins with, `len` its
/// length (read only where a week date's day may follow).
fn date_fields(text: &[u8], len: usize) -> Option<(i64, i64, i64)> {
    let (year, mut p) = digits(text, 0, 4)?;
    let separated = at(text, p) == b'-';
    if separated {
        p += 1;
    }
    if at(text, p) == b'W' {
        let (week, after) = digits(text, p + 1, 2)?;
        p = after;
        let mut day = 1;
        if p < len {
            if separated {
                if at(text, p) != b'-' {
                    return None;
                }
                p += 1;
            }
            day = digits(text, p, 1)?.0;
        }
        return iso_to_ymd(year, week, day);
    }
    let (month, mut p) = digits(text, p, 2)?;
    if separated {
        if at(text, p) != b'-' {
            return None;
        }
        p += 1;
    }
    let (day, _) = digits(text, p, 2)?;
    Some((year, month, day))
}

/// `new_date`'s checks, in its order.
fn checked_date(year: i64, month: i64, day: i64) -> Result<NaiveDate, Raised> {
    if !(i64::from(MINYEAR)..=i64::from(MAXYEAR)).contains(&year) {
        return Err(Raised::value(format!("year {year} is out of range")));
    }
    if !(1..=12).contains(&month) {
        return Err(Raised::value("month must be in 1..12"));
    }
    if day < 1 || day > days_in_month(year, month) {
        return Err(Raised::value("day is out of range for month"));
    }
    Ok(NaiveDate::from_ymd_opt(year as i32, month as u32, day as u32).expect("checked"))
}

/// `date.fromisoformat(text)`.
pub fn date(text: &[u8]) -> Result<NaiveDate, Raised> {
    let fields = if matches!(text.len(), 7 | 8 | 10) {
        date_fields(text, text.len())
    } else {
        None
    };
    let (year, month, day) = fields.ok_or_else(|| invalid(text))?;
    checked_date(year, month, day)
}

/// `_find_isoformat_datetime_separator`: where a datetime text's date ends.
fn separator(text: &[u8]) -> Option<usize> {
    let len = text.len();
    if len == 7 {
        return Some(7);
    }
    if at(text, 4) == b'-' {
        if at(text, 5) != b'W' {
            return Some(10);
        }
        if len < 8 {
            return None;
        }
        if len > 8 && at(text, 8) == b'-' {
            if len == 9 {
                return None;
            }
            if len > 10 && at(text, 10).is_ascii_digit() {
                return Some(8);
            }
            return Some(10);
        }
        return Some(8);
    }
    if at(text, 4) == b'W' {
        let mut idx = 7;
        while idx < len && at(text, idx).is_ascii_digit() {
            idx += 1;
        }
        if idx < 9 {
            return Some(idx);
        }
        return Some(if idx % 2 == 0 { 7 } else { 8 });
    }
    Some(8)
}

/// `parse_hh_mm_ss_ff` over `text[from..end]`: the hour, minute, second and microsecond, and
/// whether C reads anything but the string's end where it stops; None where it is no time.
fn time_fields(text: &[u8], from: usize, end: usize) -> Option<([i64; 4], bool)> {
    let mut values = [0i64; 4];
    let mut p = from;
    let mut separated = true;
    for (i, value) in values.iter_mut().take(3).enumerate() {
        let (read, after) = digits(text, p, 2)?;
        *value = read;
        p = after;
        let c = at(text, p);
        p += 1;
        if i == 0 {
            separated = c == b':';
        }
        if p >= end {
            return Some((values, c != 0));
        }
        if separated && c == b':' {
            continue;
        }
        if c == b'.' || c == b',' {
            break;
        }
        if separated {
            return None;
        }
        p -= 1;
    }
    let take = (end - p).min(6);
    if take == 0 {
        // C scales by correction[-1] here, past its table: no valid text reaches it.
        return None;
    }
    let (micro, mut q) = digits(text, p, take)?;
    values[3] = micro * 10i64.pow((6 - take) as u32);
    while at(text, q).is_ascii_digit() {
        q += 1;
    }
    Some((values, at(text, q) != 0))
}

/// A time's fields refused or kept, and its offset: `parse_isoformat_time` over `text[from..]`.
struct Time {
    fields: [i64; 4],
    /// The offset's seconds and microseconds, signed; None for a time with none.
    offset: Option<(i64, i64)>,
}

fn time(text: &[u8], from: usize) -> Option<Time> {
    let end = text.len();
    let mut zone = from;
    loop {
        let c = at(text, zone);
        if c == b'Z' || c == b'+' || c == b'-' {
            break;
        }
        zone += 1;
        if zone >= end {
            break;
        }
    }
    let (fields, rest) = time_fields(text, from, zone)?;
    if zone >= end {
        return if rest {
            None
        } else {
            Some(Time {
                fields,
                offset: None,
            })
        };
    }
    if at(text, zone) == b'Z' {
        return if zone + 1 != end {
            None
        } else {
            Some(Time {
                fields,
                offset: Some((0, 0)),
            })
        };
    }
    let sign = if at(text, zone) == b'-' { -1 } else { 1 };
    let (tz, rest) = time_fields(text, zone + 1, end)?;
    if rest {
        return None;
    }
    let seconds = sign * (tz[0] * 3600 + tz[1] * 60 + tz[2]);
    Some(Time {
        fields,
        offset: Some((seconds, sign * tz[3])),
    })
}

/// `repr(timedelta(seconds=seconds, microseconds=micros))`.
fn delta_repr(seconds: i64, micros: i64) -> String {
    let total = seconds * 1_000_000 + micros;
    let day = 86_400 * 1_000_000i64;
    let days = total.div_euclid(day);
    let rest = total.rem_euclid(day);
    let (secs, us) = (rest / 1_000_000, rest % 1_000_000);
    let mut parts = Vec::new();
    if days != 0 {
        parts.push(format!("days={days}"));
    }
    if secs != 0 {
        parts.push(format!("seconds={secs}"));
    }
    if us != 0 {
        parts.push(format!("microseconds={us}"));
    }
    if parts.is_empty() {
        parts.push("0".into());
    }
    format!("datetime.timedelta({})", parts.join(", "))
}

/// `datetime.fromisoformat(text)` as the flattener lands it: its wall time, one with an offset
/// moved to UTC (`astimezone(timezone.utc).replace(tzinfo=None)`).
pub fn utc_timestamp(text: &[u8]) -> Result<NaiveDateTime, Raised> {
    if text.len() < 7 || !text.is_ascii() {
        return Err(invalid(text));
    }
    let len = text.len();
    let at_separator = separator(text).ok_or_else(|| invalid(text))?;
    let (year, month, day) = date_fields(text, at_separator).ok_or_else(|| invalid(text))?;
    let parsed = if len > at_separator {
        time(text, at_separator + 1).ok_or_else(|| invalid(text))?
    } else {
        Time {
            fields: [0; 4],
            offset: None,
        }
    };
    if let Some((seconds, micros)) = parsed.offset {
        let total = seconds * 1_000_000 + micros;
        if total.abs() >= 86_400 * 1_000_000 {
            return Err(Raised::value(format!(
                "offset must be a timedelta strictly between -timedelta(hours=24) and \
                 timedelta(hours=24), not {}.",
                delta_repr(seconds, micros)
            )));
        }
    }
    let day = checked_date(year, month, day)?;
    let [hour, minute, second, micro] = parsed.fields;
    for (value, most, name) in [
        (hour, 23, "hour"),
        (minute, 59, "minute"),
        (second, 59, "second"),
    ] {
        if !(0..=most).contains(&value) {
            return Err(Raised::value(format!("{name} must be in 0..{most}")));
        }
    }
    let time =
        NaiveTime::from_hms_micro_opt(hour as u32, minute as u32, second as u32, micro as u32)
            .expect("checked");
    let wall = day.and_time(time);
    let Some((seconds, micros)) = parsed.offset else {
        return Ok(wall);
    };
    let utc = wall - Duration::microseconds(seconds * 1_000_000 + micros);
    let year = chrono::Datelike::year(&utc);
    if !(MINYEAR..=MAXYEAR).contains(&year) {
        return Err(Raised::new("OverflowError", "date value out of range"));
    }
    Ok(utc)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn said(result: Result<impl std::fmt::Debug, Raised>) -> String {
        match result {
            Ok(value) => format!("{value:?}"),
            Err(raised) => raised.said(),
        }
    }

    fn stamp(text: &str) -> String {
        match utc_timestamp(text.as_bytes()) {
            Ok(at) => at.format("%Y-%m-%d %H:%M:%S%.6f").to_string(),
            Err(raised) => raised.said(),
        }
    }

    #[test]
    fn a_date_is_read_in_each_iso_form() {
        assert_eq!(said(date(b"2002-09-24")), "2002-09-24");
        assert_eq!(said(date(b"20020924")), "2002-09-24");
        assert_eq!(said(date(b"2020-W01-1")), "2019-12-30");
        assert_eq!(said(date(b"2020W011")), "2019-12-30");
        assert_eq!(said(date(b"2020-W01")), "2019-12-30");
        assert_eq!(said(date(b"2020-W53-7")), "2021-01-03");
    }

    #[test]
    fn a_date_is_refused_in_pythons_words() {
        let refused = |text: &str| said(date(text.as_bytes()));
        assert!(refused("2002-09-24Z").contains("Invalid isoformat string: '2002-09-24Z'"));
        assert!(refused("2002-9-24").contains("Invalid isoformat string"));
        assert!(refused("2021-W53").contains("Invalid isoformat string"));
        assert!(refused("2002-02-30").contains("day is out of range for month"));
        assert!(refused("2002-13-01").contains("month must be in 1..12"));
        assert!(refused("0000-01-01").contains("year 0 is out of range"));
    }

    #[test]
    fn a_timestamp_is_its_utc_wall_time() {
        assert_eq!(stamp("2002-05-30T09:00:00"), "2002-05-30 09:00:00.000000");
        assert_eq!(stamp("2002-05-30 09:30:10.5"), "2002-05-30 09:30:10.500000");
        assert_eq!(stamp("2002-05-30T09:30:10Z"), "2002-05-30 09:30:10.000000");
        assert_eq!(
            stamp("2002-05-30T09:30:10-06:00"),
            "2002-05-30 15:30:10.000000"
        );
        assert_eq!(
            stamp("2002-05-30T09:30:10+0530"),
            "2002-05-30 04:00:10.000000"
        );
        assert_eq!(stamp("2002-05-30"), "2002-05-30 00:00:00.000000");
        assert_eq!(stamp("2002-05-30T09"), "2002-05-30 09:00:00.000000");
        assert_eq!(stamp("2002-05-30T10.5"), "2002-05-30 10:00:00.500000");
        assert_eq!(
            stamp("2002-05-30T10:00:00,1234567"),
            "2002-05-30 10:00:00.123456"
        );
        assert_eq!(stamp("20020530T10"), "2002-05-30 10:00:00.000000");
        assert_eq!(stamp("2002-W01-10:00"), "2001-12-31 10:00:00.000000");
        assert_eq!(stamp("2002W011T10"), "2001-12-31 10:00:00.000000");
    }

    #[test]
    fn a_timestamp_is_refused_in_pythons_words() {
        assert!(stamp("2002-05-30T24:00:00").contains("hour must be in 0..23"));
        assert!(stamp("2002-05-30T23:60:00").contains("minute must be in 0..59"));
        assert!(stamp("2002-02-30T01:00").contains("day is out of range for month"));
        assert!(stamp("2002-02-30Tx").contains("Invalid isoformat string"));
        assert!(stamp("2002-05-30T").contains("Invalid isoformat string"));
        assert!(stamp("2002-05-30T10:00Z ").contains("Invalid isoformat string"));
        assert!(stamp("2002W0110").contains("Invalid isoformat string"));
        assert!(stamp("someday").contains("Invalid isoformat string"));
        assert!(stamp("2002-05-30T10:00+25:01")
            .contains("not datetime.timedelta(days=1, seconds=3660)."));
        assert!(stamp("2002-05-30T10:00-25:30:15.5")
            .contains("not datetime.timedelta(days=-2, seconds=80984, microseconds=500000)."));
        assert!(stamp("0001-01-01T00:00+01:00").contains("OverflowError: date value out of range"));
    }
}
