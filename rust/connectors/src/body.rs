// The bodies of requests and answers: an answer's content decoding and charset, a form, a
// multipart body, a login.

use std::io::{ErrorKind, Read};

use base64::prelude::{Engine, BASE64_STANDARD};
use flate2::read::{DeflateDecoder, GzDecoder, ZlibDecoder};

use crate::python::Raised;
use crate::url::quote_plus;

fn undecoded(error: &std::io::Error) -> Raised {
    let said = match error.kind() {
        ErrorKind::InvalidInput => "incorrect header check".to_owned(),
        _ => error.to_string(),
    };
    Raised::new(
        "DecodingError",
        format!("Error -3 while decompressing data: {said}"),
    )
}

/// All `reader` gives, up to where its data was cut.
fn read(mut reader: impl Read) -> std::io::Result<Vec<u8>> {
    let mut out = Vec::new();
    match reader.read_to_end(&mut out) {
        Err(e) if e.kind() != ErrorKind::UnexpectedEof => Err(e),
        _ => Ok(out),
    }
}

fn gunzipped(body: &[u8]) -> Result<Vec<u8>, Raised> {
    if !body.starts_with(&[0x1f, 0x8b][..body.len().min(2)]) {
        return Err(Raised::new(
            "DecodingError",
            "Error -3 while decompressing data: incorrect header check",
        ));
    }
    // zlib reads the first member alone, and leaves what follows it.
    read(GzDecoder::new(body)).map_err(|e| undecoded(&e))
}

fn inflated(body: &[u8]) -> Result<Vec<u8>, Raised> {
    let wrapped = matches!(body, [a, b, ..] if a & 0x0f == 8 && (u16::from(*a) << 8 | u16::from(*b)) % 31 == 0);
    let out = if wrapped {
        read(ZlibDecoder::new(body))
    } else {
        read(DeflateDecoder::new(body))
    };
    out.map_err(|e| undecoded(&e))
}

fn unzstd(mut body: &[u8]) -> Result<Vec<u8>, Raised> {
    let mut out = Vec::new();
    while !body.is_empty() {
        let refused =
            |e: String| Raised::new("DecodingError", format!("zstd decompressor error: {e}"));
        let mut frame = ruzstd::decoding::StreamingDecoder::new(&mut body)
            .map_err(|e| refused(e.to_string()))?;
        frame.read_to_end(&mut out).map_err(|e| match e.kind() {
            ErrorKind::UnexpectedEof => {
                Raised::new("DecodingError", "Zstandard data is incomplete")
            }
            _ => refused(e.to_string()),
        })?;
    }
    Ok(out)
}

/// `body` decoded as its `Content-Encoding` says, an encoding not known left as it is.
pub fn decoded(mut body: Vec<u8>, encodings: Option<&str>) -> Result<Vec<u8>, Raised> {
    for encoding in encodings.unwrap_or_default().split(',').rev() {
        if body.is_empty() {
            break;
        }
        body = match encoding.trim().to_ascii_lowercase().as_str() {
            "gzip" => gunzipped(&body)?,
            "deflate" => inflated(&body)?,
            "zstd" => unzstd(&body)?,
            _ => body,
        };
    }
    Ok(body)
}

/// `body` as text in the charset `content_type` names, UTF-8 where it names none that is known.
pub fn text(body: &[u8], content_type: Option<&str>) -> String {
    let named = content_type
        .unwrap_or_default()
        .split(';')
        .skip(1)
        .find_map(|parameter| {
            let (name, value) = parameter.split_once('=')?;
            name.trim()
                .eq_ignore_ascii_case("charset")
                .then(|| value.trim().trim_matches(['"', '\'']).to_ascii_lowercase())
        });
    match named.as_deref().unwrap_or("utf-8") {
        "latin-1" | "latin1" | "iso-8859-1" | "iso8859-1" | "l1" => {
            body.iter().map(|b| *b as char).collect()
        }
        "ascii" | "us-ascii" => body
            .iter()
            .map(|b| {
                if b.is_ascii() {
                    *b as char
                } else {
                    char::REPLACEMENT_CHARACTER
                }
            })
            .collect(),
        "utf-8" | "utf8" => String::from_utf8_lossy(body).into_owned(),
        name => match encoding_rs::Encoding::for_label(name.as_bytes()) {
            Some(encoding) => encoding.decode_without_bom_handling(body).0.into_owned(),
            None => String::from_utf8_lossy(body).into_owned(),
        },
    }
}

/// A login as an `Authorization` header holds it.
pub fn basic(user: &str, password: &str) -> String {
    format!(
        "Basic {}",
        BASE64_STANDARD.encode(format!("{user}:{password}"))
    )
}

pub type Fields = Vec<(String, String)>;

/// `fields[name] = value`, as a dict.
pub fn set(fields: &mut Fields, name: String, value: String) {
    match fields.iter_mut().find(|(n, _)| *n == name) {
        Some(held) => held.1 = value,
        None => fields.push((name, value)),
    }
}

/// `fields` form-encoded.
pub fn form(fields: &Fields) -> String {
    let pairs: Vec<String> = fields
        .iter()
        .map(|(n, v)| format!("{}={}", quote_plus(n), quote_plus(v)))
        .collect();
    pairs.join("&")
}

/// A file of a multipart body, named as its field is.
pub struct File {
    pub name: String,
    pub content_type: String,
    pub bytes: Vec<u8>,
}

fn parameter(name: &str) -> String {
    let mut out = String::with_capacity(name.len());
    for c in name.chars() {
        match c {
            '"' => out.push_str("%22"),
            '\\' => out.push_str("\\\\"),
            '\0'..='\x1f' if c != '\x1b' => out.push_str(&format!("%{:02X}", c as u32)),
            _ => out.push(c),
        }
    }
    out
}

/// `fields`, then `files`, as a multipart body, its parts apart by `boundary`.
pub fn multipart(fields: &Fields, files: &[File], boundary: &str) -> Vec<u8> {
    let mut out = Vec::new();
    for (name, value) in fields {
        let head = format!(
            "--{boundary}\r\nContent-Disposition: form-data; name=\"{}\"\r\n\r\n",
            parameter(name)
        );
        out.extend_from_slice(head.as_bytes());
        out.extend_from_slice(value.as_bytes());
        out.extend_from_slice(b"\r\n");
    }
    for file in files {
        let name = parameter(&file.name);
        let kind = if file.name.is_empty() {
            String::new()
        } else {
            format!("Content-Type: {}\r\n", file.content_type)
        };
        let head = format!(
            "--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{name}\"\r\n{kind}\r\n"
        );
        out.extend_from_slice(head.as_bytes());
        out.extend_from_slice(&file.bytes);
        out.extend_from_slice(b"\r\n");
    }
    out.extend_from_slice(format!("--{boundary}--\r\n").as_bytes());
    out
}
