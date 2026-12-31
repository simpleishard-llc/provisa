// An address as httpx reads and writes one (0.27's `_urlparse`): what is percent-encoded and what
// is left, dot segments taken out, a default port dropped, a host in IDNA form, and its refusals.

use std::net::{Ipv4Addr, Ipv6Addr};

use crate::python::{repr_text, Raised};

const SUB_DELIMS: &str = "!$&'()*+,;=";
const WHATWG_SAFE: &str = "`{}%|^\\\"";
const LONGEST: usize = 65536;

fn invalid(text: String) -> Raised {
    Raised::new("InvalidURL", text)
}

fn unreserved(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b"-._~".contains(&b)
}

/// Every byte of `text` but the unreserved and `safe` ones as `%XX`.
fn percent_encoded(text: &str, safe: &str, out: &mut String) {
    for b in text.bytes() {
        if unreserved(b) || safe.as_bytes().contains(&b) {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
}

/// `percent_encoded`, each `%XX` already in `text` left as it is.
fn quote(text: &str, safe: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(at) = rest.find('%') {
        let escaped = rest.as_bytes()[at + 1..]
            .iter()
            .take(2)
            .filter(|b| b.is_ascii_hexdigit())
            .count()
            == 2;
        let end = at + if escaped { 0 } else { 1 };
        percent_encoded(&rest[..end], safe, &mut out);
        if escaped {
            out.push_str(&rest[at..at + 3]);
            rest = &rest[at + 3..];
        } else {
            rest = &rest[end..];
        }
    }
    percent_encoded(rest, safe, &mut out);
    out
}

/// `urllib.parse.unquote(text)`.
pub fn unquote(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut at = 0;
    while at < bytes.len() {
        let hex = |i: usize| bytes.get(i).and_then(|b| (*b as char).to_digit(16));
        match (bytes[at], hex(at + 1), hex(at + 2)) {
            (b'%', Some(high), Some(low)) => {
                out.push((high * 16 + low) as u8);
                at += 3;
            }
            (b, ..) => {
                out.push(b);
                at += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// `urllib.parse.quote(text, safe="")`.
pub fn quote_all(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    percent_encoded(text, "", &mut out);
    out
}

/// `urllib.parse.quote_plus(text)`: what a form body holds.
pub fn quote_plus(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    percent_encoded(text, " ", &mut out);
    out.replace(' ', "+")
}

/// A query's parameters, each name with its values, in the order the names came.
pub type Params = Vec<(String, Vec<String>)>;

fn read_params(query: &str) -> Params {
    let mut params: Params = Vec::new();
    for pair in query.split('&').filter(|p| !p.is_empty()) {
        let (name, value) = pair.split_once('=').unwrap_or((pair, ""));
        let read = |text: &str| unquote(&text.replace('+', " "));
        let (name, value) = (read(name), read(value));
        match params.iter_mut().find(|(n, _)| *n == name) {
            Some((_, values)) => values.push(value),
            None => params.push((name, vec![value])),
        }
    }
    params
}

fn write_params(params: &Params) -> String {
    let mut out = String::new();
    for (name, values) in params {
        for value in values {
            if !out.is_empty() {
                out.push('&');
            }
            percent_encoded(name, "", &mut out);
            out.push('=');
            percent_encoded(value, "", &mut out);
        }
    }
    out
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Url {
    pub scheme: String,
    userinfo: String,
    /// The host to reach: lower case, IDNA encoded, an IPv6 address without its brackets.
    pub host: String,
    pub port: Option<u16>,
    path: String,
    query: Option<String>,
    fragment: Option<String>,
}

fn unprintable(text: &str) -> Result<(), Raised> {
    if text.chars().count() > LONGEST {
        return Err(invalid("URL too long".into()));
    }
    match text.chars().enumerate().find(|(_, c)| c.is_ascii_control()) {
        Some((at, c)) => {
            let shown = repr_text(c.to_string().as_bytes());
            Err(invalid(format!(
                "Invalid non-printable ASCII character in URL, {shown} at position {at}."
            )))
        }
        None => Ok(()),
    }
}

fn default_port(scheme: &str) -> Option<u16> {
    match scheme {
        "http" => Some(80),
        "https" => Some(443),
        _ => None,
    }
}

fn encoded_host(host: &str) -> Result<String, Raised> {
    let four = host.split('.').collect::<Vec<_>>();
    if four.len() == 4
        && four
            .iter()
            .all(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()))
    {
        return match host.parse::<Ipv4Addr>() {
            Ok(_) => Ok(host.to_owned()),
            Err(_) => Err(invalid(format!(
                "Invalid IPv4 address: {}",
                repr_text(host.as_bytes())
            ))),
        };
    }
    if let Some(six) = host.strip_prefix('[').and_then(|h| h.strip_suffix(']')) {
        return match six.parse::<Ipv6Addr>() {
            Ok(_) => Ok(six.to_owned()),
            Err(_) => Err(invalid(format!(
                "Invalid IPv6 address: {}",
                repr_text(host.as_bytes())
            ))),
        };
    }
    if host.is_ascii() {
        return Ok(quote(
            &host.to_ascii_lowercase(),
            &format!("{SUB_DELIMS}\"`{{}}%|\\"),
        ));
    }
    idna::domain_to_ascii_strict(&host.to_lowercase()).map_err(|_| {
        invalid(format!(
            "Invalid IDNA hostname: {}",
            repr_text(host.as_bytes())
        ))
    })
}

fn read_port(port: &str, scheme: &str) -> Result<Option<u16>, Raised> {
    if port.is_empty() {
        return Ok(None);
    }
    let port = port
        .parse::<u16>()
        .map_err(|_| invalid(format!("Invalid port: {}", repr_text(port.as_bytes()))))?;
    Ok(Some(port).filter(|p| default_port(scheme) != Some(*p)))
}

fn without_dots(path: &str) -> String {
    let parts: Vec<&str> = path.split('/').collect();
    if !parts.contains(&".") && !parts.contains(&"..") {
        return path.to_owned();
    }
    let mut kept: Vec<&str> = Vec::new();
    for part in parts {
        match part {
            "." => {}
            ".." => {
                if !kept.is_empty() && kept != [""] {
                    kept.pop();
                }
            }
            _ => kept.push(part),
        }
    }
    kept.join("/")
}

impl Url {
    pub fn parse(text: &str) -> Result<Self, Raised> {
        unprintable(text)?;
        let (before, fragment) = text
            .split_once('#')
            .map_or((text, None), |(b, f)| (b, Some(f)));
        let (before, query) = before
            .split_once('?')
            .map_or((before, None), |(b, q)| (b, Some(q)));
        let written = before.split_once(':').filter(|(scheme, _)| {
            let mut letters = scheme.bytes();
            letters.next().is_none_or(|b| b.is_ascii_alphabetic())
                && letters.all(|b| b.is_ascii_alphanumeric() || b"+.-".contains(&b))
        });
        let (scheme, rest) = written.unwrap_or(("", before));
        let (authority, path) = match rest.strip_prefix("//") {
            Some(rest) => rest.split_at(rest.find('/').unwrap_or(rest.len())),
            None => ("", rest),
        };
        let (userinfo, address) = authority.rsplit_once('@').unwrap_or(("", authority));
        let bracketed = if address.starts_with('[') {
            address.rfind(']').map(|end| end + 1)
        } else {
            None
        };
        let (host, port) = address
            .split_at(bracketed.unwrap_or_else(|| address.find(':').unwrap_or(address.len())));
        let host = encoded_host(host)?;
        let port = read_port(port.strip_prefix(':').unwrap_or(port), scheme)?;
        let userinfo = quote(userinfo, &format!("{SUB_DELIMS}:"));
        let scheme = scheme.to_ascii_lowercase();
        let placed = !userinfo.is_empty() || !host.is_empty() || port.is_some();
        if scheme.is_empty() && !placed {
            for start in ["//", ":"] {
                if path.starts_with(start) {
                    return Err(invalid(format!(
                        "Relative URLs cannot have a path starting with '{start}'"
                    )));
                }
            }
        }
        let path = if scheme.is_empty() && !placed {
            path.to_owned()
        } else {
            without_dots(path)
        };
        let safe = format!("{SUB_DELIMS}{WHATWG_SAFE}:/[]@");
        Ok(Self {
            scheme,
            userinfo,
            host,
            port,
            path: quote(&path, &safe),
            query: query.map(|q| quote(q, &format!("{safe}?"))),
            fragment: fragment.map(|f| quote(f, &format!("{safe}?#"))),
        })
    }

    /// The address with `params` in its query, a name it already has taking their values: httpx's
    /// `params`, which writes the whole query again.
    pub fn with_params(mut self, params: &Params) -> Result<Self, Raised> {
        let mut merged = self.query.as_deref().map(read_params).unwrap_or_default();
        for (name, values) in params {
            match merged.iter_mut().find(|(n, _)| n == name) {
                Some(held) => held.1.clone_from(values),
                None => merged.push((name.clone(), values.clone())),
            }
        }
        let query = write_params(&merged);
        if query.len() > LONGEST {
            return Err(invalid("URL component 'query' too long".into()));
        }
        self.query = if merged.is_empty() { None } else { Some(query) };
        self.port = self.port.filter(|p| default_port(&self.scheme) != Some(*p));
        Ok(self)
    }

    /// What a request's `Host` says.
    pub fn netloc(&self) -> String {
        let host = if self.host.contains(':') {
            format!("[{}]", self.host)
        } else {
            self.host.clone()
        };
        self.port
            .map_or(host.clone(), |port| format!("{host}:{port}"))
    }

    /// The port to connect to.
    pub fn reached_port(&self) -> u16 {
        self.port
            .or_else(|| default_port(&self.scheme))
            .unwrap_or(80)
    }

    /// Whether `other`, an address an answer gave, is at this one's own server: its scheme, host
    /// and port. A source's credential goes to no other (provisa/security/next_address.py's rule).
    pub fn same_server(&self, other: &Self) -> bool {
        self.scheme == other.scheme
            && self.host == other.host
            && self.reached_port() == other.reached_port()
    }

    /// Its scheme, host and port alone: what a message may show of an address whose path lets
    /// whoever has it in (`server_of`).
    pub fn server(&self) -> String {
        format!("{}://{}", self.scheme, self.netloc())
    }

    /// `other`'s path and query at this one's own server, no login with them.
    pub fn at_own_server(&self, other: &Self) -> Self {
        Self {
            userinfo: String::new(),
            path: other.path.clone(),
            query: other.query.clone(),
            fragment: None,
            ..self.clone()
        }
    }

    /// What a request asks for: the path and query.
    pub fn target(&self) -> String {
        let path = if self.path.is_empty() {
            "/"
        } else {
            &self.path
        };
        self.query
            .as_ref()
            .map_or_else(|| path.to_owned(), |q| format!("{path}?{q}"))
    }

    /// The user name and password the address carries.
    pub fn login(&self) -> Option<(String, String)> {
        let (user, password) = self
            .userinfo
            .split_once(':')
            .unwrap_or((&self.userinfo, ""));
        let (user, password) = (unquote(user), unquote(password));
        if user.is_empty() && password.is_empty() {
            None
        } else {
            Some((user, password))
        }
    }
}

impl std::fmt::Display for Url {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        if !self.scheme.is_empty() {
            write!(f, "{}:", self.scheme)?;
        }
        let netloc = self.netloc();
        if !self.userinfo.is_empty() {
            write!(f, "//{}@{netloc}", self.userinfo)?;
        } else if !netloc.is_empty() {
            write!(f, "//{netloc}")?;
        }
        f.write_str(&self.path)?;
        if let Some(query) = &self.query {
            write!(f, "?{query}")?;
        }
        if let Some(fragment) = &self.fragment {
            write!(f, "#{fragment}")?;
        }
        Ok(())
    }
}

// -- an address in a message ----------------------------------------------------------------------

/// How the name of a query parameter carrying a credential ends (provisa/core/url_redaction.py).
const CREDENTIAL_ENDINGS: [&str; 12] = [
    "odbcconnect",
    "password",
    "passwd",
    "pwd",
    "token",
    "secret",
    "apikey",
    "accesskey",
    "secretkey",
    "privatekey",
    "accountkey",
    "signature",
];

fn is_credential(segment: &str) -> bool {
    let name = unquote(
        &segment
            .split('=')
            .next()
            .unwrap_or_default()
            .replace('+', " "),
    )
    .to_lowercase();
    let name: String = name.chars().filter(|c| c.is_alphanumeric()).collect();
    name == "key" || name == "sig" || CREDENTIAL_ENDINGS.iter().any(|end| name.ends_with(end))
}

/// `url` as a message names it (`shown_address`): without its login, and without each query
/// parameter whose name says it holds a credential.
pub fn shown_address(url: &str) -> String {
    let start = url.find("://").map_or(0, |i| i + 3);
    let end = url[start..]
        .find(|c: char| c.is_whitespace() || "/?#".contains(c))
        .map_or(url.len(), |i| start + i);
    let login = url[start..end].rfind('@').map_or(start, |i| start + i + 1);
    let url = format!("{}{}", &url[..start], &url[login..]);
    let Some((head, query)) = url.split_once('?') else {
        return url;
    };
    let (query, fragment) = query
        .split_once('#')
        .map_or((query, None), |(q, f)| (q, Some(f)));
    let mut segments: Vec<(String, String)> = Vec::new();
    let mut rest = query;
    let mut separator = "";
    loop {
        let end = rest.find(['&', ';']).unwrap_or(rest.len());
        let piece = &rest[..end];
        let continues = !separator.is_empty() && !separator.contains('&') && !piece.contains('=');
        match segments
            .last_mut()
            .filter(|last| continues && is_credential(&last.1))
        {
            Some(last) => last.1 += &format!("{separator}{piece}"),
            None if !piece.is_empty() => segments.push((separator.to_owned(), piece.to_owned())),
            None => {}
        }
        rest = &rest[end..];
        if rest.is_empty() {
            break;
        }
        let next = rest.find(|c| c != '&' && c != ';').unwrap_or(rest.len());
        (separator, rest) = rest.split_at(next);
    }
    if !segments.iter().any(|(_, s)| is_credential(s)) {
        return url;
    }
    let mut shown = head.to_owned();
    for (i, (separator, segment)) in segments
        .iter()
        .filter(|(_, s)| !is_credential(s))
        .enumerate()
    {
        let joint = if i == 0 {
            "?"
        } else if separator.is_empty() {
            "&"
        } else {
            separator
        };
        shown += joint;
        shown += segment;
    }
    if let Some(fragment) = fragment {
        shown += &format!("#{fragment}");
    }
    shown
}
