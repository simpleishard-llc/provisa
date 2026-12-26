// How long a `Retry-After` asks to wait: a count of seconds, or a date as Python's
// `email.utils.parsedate_to_datetime` reads one.

use std::borrow::Cow;

use chrono::{DateTime, NaiveDate, Utc};

use crate::python;
use crate::value::Value;

const MONTHS: [&str; 24] = [
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
];
const DAYS: [&str; 7] = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const ZONES: [(&str, i64); 12] = [
    ("UT", 0),
    ("UTC", 0),
    ("GMT", 0),
    ("Z", 0),
    ("AST", -400),
    ("ADT", -300),
    ("EST", -500),
    ("EDT", -400),
    ("CST", -600),
    ("CDT", -500),
    ("MST", -700),
    ("MDT", -600),
];
const PACIFIC: [(&str, i64); 2] = [("PST", -800), ("PDT", -700)];

/// The seconds `value` asks for at `now`; None where it names neither a count nor a date.
pub fn asked(value: &str, now: DateTime<Utc>) -> Option<f64> {
    let value = value.trim();
    if !value.is_empty() && value.bytes().all(|b| b.is_ascii_digit()) {
        return value.parse().ok();
    }
    let until = date(value)?;
    Some(((until - now).num_microseconds()? as f64 / 1e6).max(0.0))
}

fn int(text: &str) -> Option<i64> {
    match python::int_of(&Value::Str(Cow::Borrowed(text.as_bytes()))) {
        Ok(Value::Int(i)) => Some(i),
        _ => None,
    }
}

fn date(value: &str) -> Option<DateTime<Utc>> {
    let mut parts: Vec<String> = value.split_whitespace().map(str::to_owned).collect();
    let first = parts.first()?.clone();
    if first.ends_with(',') || DAYS.contains(&first.to_lowercase().as_str()) {
        parts.remove(0);
    } else if let Some(at) = first.rfind(',') {
        parts[0] = first[at + 1..].to_owned();
    }
    if parts.len() == 3 {
        let dashed: Vec<String> = parts[0].split('-').map(str::to_owned).collect();
        if dashed.len() == 3 {
            parts.splice(..1, dashed);
        }
    }
    if parts.len() == 4 {
        let last = parts[3].clone();
        match last
            .find('+')
            .or_else(|| last.find('-'))
            .filter(|at| *at > 0)
        {
            Some(at) => {
                parts.truncate(3);
                parts.extend([last[..at].to_owned(), last[at..].to_owned()]);
            }
            None => parts.push(String::new()),
        }
    }
    parts.truncate(5);
    let [mut day, mut month, mut year, mut time, mut zone] = <[String; 5]>::try_from(parts).ok()?;
    if day.is_empty() || month.is_empty() || year.is_empty() {
        return None;
    }
    let named = |text: &str| MONTHS.iter().position(|m| *m == text.to_lowercase());
    if named(&month).is_none() {
        std::mem::swap(&mut day, &mut month);
    }
    let month = named(&month)? % 12 + 1;
    let without = |text: String| text.strip_suffix(',').map(str::to_owned).unwrap_or(text);
    let day = without(day);
    if year.find(':').is_some_and(|at| at > 0) {
        std::mem::swap(&mut year, &mut time);
    }
    let mut year = without(year);
    if !year.chars().next()?.is_ascii_digit() {
        std::mem::swap(&mut year, &mut zone);
    }
    let time = without(time);
    let mut clock: Vec<&str> = time.split(':').collect();
    if clock.len() == 1 && time.contains('.') {
        clock = time.split('.').collect();
    }
    if clock.len() == 2 {
        clock.push("0");
    }
    let [hour, minute, second] = <[&str; 3]>::try_from(clock).ok()?;
    let mut year = int(&year)?;
    if year < 100 {
        year += if year > 68 { 1900 } else { 2000 };
    }
    let part = |text: &str| u32::try_from(int(text)?).ok();
    let zone = zone.to_uppercase();
    let known = ZONES
        .iter()
        .chain(&PACIFIC)
        .find(|(name, _)| *name == zone)
        .map(|(_, offset)| *offset);
    let offset = known.or_else(|| int(&zone)).unwrap_or(0);
    let seconds = offset.signum() * ((offset.abs() / 100) * 3600 + (offset.abs() % 100) * 60);
    if !(1..=9999).contains(&year) || seconds.abs() >= 86400 {
        return None;
    }
    let stamp = NaiveDate::from_ymd_opt(
        i32::try_from(year).ok()?,
        u32::try_from(month).ok()?,
        part(&day)?,
    )?
    .and_hms_opt(part(hour)?, part(minute)?, part(second)?)?;
    Some(stamp.and_utc() - chrono::Duration::seconds(seconds))
}
