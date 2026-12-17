// Signing in, as PyMySQL 1.2 signs in (pymysql.connections._request_authentication and _auth):
// the server's handshake, the client's answer with the same capability flags, TLS when asked
// for, and each sign-in method PyMySQL has: mysql_native_password, caching_sha2_password (its
// fast path, and its full one over TLS or with the server's RSA key), sha256_password,
// mysql_clear_password and dialog's password prompt. client_ed25519 needs PyNaCl, which Provisa
// does not install, and PyMySQL 1.2's mysql_old_password names a scramble its _auth no longer
// has, so neither driver signs in with those.

use aws_lc_rs::digest::{digest, SHA1_FOR_LEGACY_USE_ONLY, SHA256};
use aws_lc_rs::rsa::{OaepPublicEncryptingKey, PublicEncryptingKey, OAEP_SHA1_MGF1SHA1};

use crate::wire::{put_lenenc, Wire};
use crate::{cr, Error, Opts, Result};

/// pymysql.constants.CLIENT.
pub mod client {
    pub const LONG_PASSWORD: u32 = 1;
    pub const LONG_FLAG: u32 = 1 << 2;
    pub const CONNECT_WITH_DB: u32 = 1 << 3;
    pub const PROTOCOL_41: u32 = 1 << 9;
    pub const SSL: u32 = 1 << 11;
    pub const TRANSACTIONS: u32 = 1 << 13;
    pub const SECURE_CONNECTION: u32 = 1 << 15;
    pub const MULTI_RESULTS: u32 = 1 << 17;
    pub const PLUGIN_AUTH: u32 = 1 << 19;
    pub const CONNECT_ATTRS: u32 = 1 << 20;
    pub const PLUGIN_AUTH_LENENC_CLIENT_DATA: u32 = 1 << 21;
    /// CLIENT.CAPABILITIES: what PyMySQL always asks for.
    pub const CAPABILITIES: u32 = LONG_PASSWORD
        | LONG_FLAG
        | PROTOCOL_41
        | TRANSACTIONS
        | SECURE_CONNECTION
        | MULTI_RESULTS
        | PLUGIN_AUTH
        | PLUGIN_AUTH_LENENC_CLIENT_DATA
        | CONNECT_ATTRS;
}

/// utf8mb4_general_ci: PyMySQL's id for utf8mb4 (pymysql.charset), the connection's charset.
pub const UTF8MB4: u8 = 45;
const MAX_PACKET_LEN: u32 = (1 << 24) - 1;
const SCRAMBLE_LENGTH: usize = 20;

/// What the server said of itself in its handshake.
#[derive(Debug)]
pub struct Handshake {
    pub version: String,
    pub thread_id: u32,
    pub salt: Vec<u8>,
    pub capabilities: u32,
    pub status: u16,
    pub plugin: String,
}

/// The server's initial handshake (pymysql's `_get_server_information`).
pub fn handshake(data: &[u8]) -> Result<Handshake> {
    if data.first() == Some(&0xFF) {
        return Err(crate::conn::server_error(data));
    }
    let short = || Error::malformed("a short handshake");
    let mut i = 1;
    let end = data[i..].iter().position(|b| *b == 0).ok_or_else(short)? + i;
    let version = data[i..end].iter().map(|b| *b as char).collect();
    i = end + 1;
    let thread_id = u32::from_le_bytes(data.get(i..i + 4).ok_or_else(short)?.try_into().unwrap());
    i += 4;
    let mut salt = data.get(i..i + 8).ok_or_else(short)?.to_vec();
    i += 9;
    let mut capabilities = u16::from_le_bytes(data.get(i..i + 2).ok_or_else(short)?.try_into().unwrap()) as u32;
    i += 2;
    let mut status = 0;
    let mut salt_len = 0;
    if data.len() >= i + 6 {
        status = u16::from_le_bytes([data[i + 1], data[i + 2]]);
        capabilities |= (u16::from_le_bytes([data[i + 3], data[i + 4]]) as u32) << 16;
        salt_len = (data[i + 5] as usize).saturating_sub(9).max(12);
        i += 6;
    }
    i += 10;
    if data.len() >= i + salt_len {
        salt.extend_from_slice(&data[i..i + salt_len]);
        i += salt_len;
    }
    i += 1;
    let mut plugin = String::new();
    if capabilities & client::PLUGIN_AUTH != 0 && data.len() >= i {
        let rest = &data[i..];
        let end = rest.iter().position(|b| *b == 0).unwrap_or(rest.len());
        plugin = String::from_utf8_lossy(&rest[..end]).into_owned();
    }
    Ok(Handshake { version, thread_id, salt, capabilities, status, plugin })
}

/// mysql_native_password: SHA1(password) XOR SHA1(salt + SHA1(SHA1(password))).
pub fn scramble_native(password: &[u8], salt: &[u8]) -> Vec<u8> {
    if password.is_empty() {
        return Vec::new();
    }
    let salt = &salt[..salt.len().min(SCRAMBLE_LENGTH)];
    let s1 = digest(&SHA1_FOR_LEGACY_USE_ONLY, password);
    let s2 = digest(&SHA1_FOR_LEGACY_USE_ONLY, s1.as_ref());
    let mut joined = salt.to_vec();
    joined.extend_from_slice(s2.as_ref());
    let s3 = digest(&SHA1_FOR_LEGACY_USE_ONLY, &joined);
    s1.as_ref().iter().zip(s3.as_ref()).map(|(a, b)| a ^ b).collect()
}

/// caching_sha2_password's fast path: SHA256(password) XOR SHA256(SHA256(SHA256(password)) + salt).
pub fn scramble_sha2(password: &[u8], salt: &[u8]) -> Vec<u8> {
    if password.is_empty() {
        return Vec::new();
    }
    let p1 = digest(&SHA256, password);
    let p2 = digest(&SHA256, p1.as_ref());
    let mut joined = p2.as_ref().to_vec();
    joined.extend_from_slice(salt);
    let p3 = digest(&SHA256, &joined);
    p1.as_ref().iter().zip(p3.as_ref()).map(|(a, b)| a ^ b).collect()
}

/// The password, NUL-terminated and XORed with the salt, encrypted with the server's RSA key
/// (PEM) by OAEP with SHA-1 (pymysql._auth.sha2_rsa_encrypt).
pub fn rsa_encrypt(password: &[u8], salt: &[u8], pem: &[u8]) -> Result<Vec<u8>> {
    let salt = &salt[..salt.len().min(SCRAMBLE_LENGTH)];
    if salt.is_empty() {
        return Err(Error::malformed("an empty salt"));
    }
    let mut message = password.to_vec();
    message.push(0);
    for (i, b) in message.iter_mut().enumerate() {
        *b ^= salt[i % salt.len()];
    }
    let bad = |what: &str| Error::client(cr::AUTH_PLUGIN_CANNOT_LOAD, format!("the server's public key: {what}"));
    let der = pem_body(pem).ok_or_else(|| bad("not PEM"))?;
    let key = PublicEncryptingKey::from_der(&der).map_err(|e| bad(&e.to_string()))?;
    let key = OaepPublicEncryptingKey::new(key).map_err(|e| bad(&e.to_string()))?;
    let mut out = vec![0u8; key.ciphertext_size()];
    let n = key.encrypt(&OAEP_SHA1_MGF1SHA1, &message, &mut out, None).map_err(|e| bad(&e.to_string()))?.len();
    out.truncate(n);
    Ok(out)
}

/// The DER a PEM block holds (its base64 between the BEGIN and END lines).
fn pem_body(pem: &[u8]) -> Option<Vec<u8>> {
    let text = std::str::from_utf8(pem).ok()?;
    let mut inside = false;
    let mut b64 = String::new();
    for line in text.lines() {
        let line = line.trim();
        if line.starts_with("-----BEGIN") {
            inside = true;
        } else if line.starts_with("-----END") {
            break;
        } else if inside {
            b64.push_str(line);
        }
    }
    base64(&b64)
}

fn base64(text: &str) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(text.len() * 3 / 4);
    let (mut acc, mut bits) = (0u32, 0u32);
    for c in text.bytes() {
        let v = match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            b'=' => break,
            _ => return None,
        } as u32;
        acc = acc << 6 | v;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
        }
    }
    Some(out)
}

/// The sign-in on a connected `wire`, through to the server's OK. Returns the server status the
/// OK carried.
pub fn sign_in(wire: &mut Wire, opts: &Opts, hs: &Handshake) -> Result<u16> {
    let mut flags = client::CAPABILITIES | client::MULTI_RESULTS;
    if opts.database.is_some() {
        flags |= client::CONNECT_WITH_DB;
    }
    if let Some(trusted) = &opts.trusted {
        if hs.capabilities & client::SSL == 0 {
            return Err(Error::client(cr::SSL_CONNECTION_ERROR, "SSL is required but the server doesn't support it"));
        }
        flags |= client::SSL;
        let mut request = Vec::with_capacity(32);
        put_init(&mut request, flags);
        wire.write(&request)?;
        wire.start_tls(&opts.host, trusted)?;
    }
    let mut data = Vec::with_capacity(128);
    put_init(&mut data, flags);
    data.extend_from_slice(opts.user.as_bytes());
    data.push(0);

    let password = &opts.password[..];
    let mut salt = hs.salt.clone();
    let (plugin, response): (&str, Vec<u8>) = match hs.plugin.as_str() {
        "" => ("", scramble_native(password, &salt)),
        "mysql_native_password" => ("mysql_native_password", scramble_native(password, &salt)),
        "caching_sha2_password" => ("caching_sha2_password", scramble_sha2(password, &salt)),
        "sha256_password" => (
            "sha256_password",
            if wire.secure() {
                with_nul(password)
            } else if !password.is_empty() {
                vec![1]
            } else {
                vec![0]
            },
        ),
        _ => ("", Vec::new()),
    };
    if hs.capabilities & client::PLUGIN_AUTH_LENENC_CLIENT_DATA != 0 {
        put_lenenc(&mut data, response.len() as u64);
        data.extend_from_slice(&response);
    } else if hs.capabilities & client::SECURE_CONNECTION != 0 {
        data.push(response.len() as u8);
        data.extend_from_slice(&response);
    } else {
        data.extend_from_slice(&response);
        data.push(0);
    }
    if let Some(db) = &opts.database {
        if hs.capabilities & client::CONNECT_WITH_DB != 0 {
            data.extend_from_slice(db.as_bytes());
            data.push(0);
        }
    }
    if hs.capabilities & client::PLUGIN_AUTH != 0 {
        data.extend_from_slice(plugin.as_bytes());
        data.push(0);
    }
    if hs.capabilities & client::CONNECT_ATTRS != 0 {
        let mut attrs = Vec::new();
        for (k, v) in [("_client_name", "provisa-mysqlexec"), ("_client_version", env!("CARGO_PKG_VERSION"))] {
            put_lenenc(&mut attrs, k.len() as u64);
            attrs.extend_from_slice(k.as_bytes());
            put_lenenc(&mut attrs, v.len() as u64);
            attrs.extend_from_slice(v.as_bytes());
        }
        put_lenenc(&mut data, attrs.len() as u64);
        data.extend_from_slice(&attrs);
    }
    wire.write(&data)?;
    let mut key: Option<Vec<u8>> = None;
    let mut packet = read_checked(wire)?;
    let auth_plugin = hs.plugin.as_str();
    if packet.first() == Some(&0xFE) {
        // An auth switch: the method's name, then its data.
        let rest = &packet[1..];
        let end = rest.iter().position(|b| *b == 0).unwrap_or(rest.len());
        let name = String::from_utf8_lossy(&rest[..end]).into_owned();
        let switch_data = rest.get(end + 1..).unwrap_or(&[]).to_vec();
        if hs.capabilities & client::PLUGIN_AUTH == 0 {
            return Err(Error::client(cr::AUTH_PLUGIN_CANNOT_LOAD, "received unknown auth switch request"));
        }
        packet = switched(wire, &name, &switch_data, password, &mut salt, &mut key)?;
    } else if packet.first() == Some(&0x01) {
        packet = match auth_plugin {
            "caching_sha2_password" => caching_sha2(wire, packet, password, &salt, &mut key)?,
            "sha256_password" => sha256(wire, Some(packet), password, &salt, &mut key)?,
            other => {
                return Err(Error::client(
                    cr::AUTH_PLUGIN_CANNOT_LOAD,
                    format!("Received extra packet for auth method '{other}'"),
                ))
            }
        };
    }
    status_of_ok(&packet)
}

fn put_init(out: &mut Vec<u8>, flags: u32) {
    out.extend_from_slice(&flags.to_le_bytes());
    out.extend_from_slice(&MAX_PACKET_LEN.to_le_bytes());
    out.push(UTF8MB4);
    out.extend_from_slice(&[0u8; 23]);
}

fn with_nul(password: &[u8]) -> Vec<u8> {
    let mut v = password.to_vec();
    v.push(0);
    v
}

/// The next packet; a server error is raised (pymysql's `_read_packet`).
fn read_checked(wire: &mut Wire) -> Result<Vec<u8>> {
    let packet = wire.read()?;
    if packet.first() == Some(&0xFF) {
        return Err(crate::conn::server_error(&packet));
    }
    Ok(packet)
}

fn roundtrip(wire: &mut Wire, data: &[u8]) -> Result<Vec<u8>> {
    wire.write(data)?;
    read_checked(wire)
}

/// The status flags of the OK that ends a sign-in (0 for a packet that is not an OK).
fn status_of_ok(packet: &[u8]) -> Result<u16> {
    if packet.first() != Some(&0x00) {
        return Ok(0);
    }
    let (_, a) = crate::wire::lenenc(packet, 1)?;
    let (_, b) = crate::wire::lenenc(packet, 1 + a)?;
    let at = 1 + a + b;
    Ok(packet.get(at..at + 2).map(|s| u16::from_le_bytes([s[0], s[1]])).unwrap_or(0))
}

fn trimmed(data: &[u8]) -> Vec<u8> {
    data.strip_suffix(&[0]).unwrap_or(data).to_vec()
}

/// pymysql's `_process_auth`, after an auth switch to `name`.
fn switched(
    wire: &mut Wire,
    name: &str,
    data: &[u8],
    password: &[u8],
    salt: &mut Vec<u8>,
    key: &mut Option<Vec<u8>>,
) -> Result<Vec<u8>> {
    let reply = match name {
        "caching_sha2_password" => {
            if password.is_empty() {
                return roundtrip(wire, b"");
            }
            *salt = trimmed(data);
            let packet = roundtrip(wire, &scramble_sha2(password, salt))?;
            return caching_sha2(wire, packet, password, salt, key);
        }
        "sha256_password" => {
            if !wire.secure() {
                *salt = trimmed(data);
            }
            return sha256(wire, None, password, salt, key);
        }
        "mysql_native_password" => scramble_native(password, data),
        "mysql_clear_password" => with_nul(password),
        "dialog" => return dialog(wire, data, password),
        other => {
            return Err(Error::client(
                cr::AUTH_PLUGIN_CANNOT_LOAD,
                format!("Authentication plugin 'b'{other}'' not configured"),
            ))
        }
    };
    roundtrip(wire, &reply)
}

/// pymysql._auth.caching_sha2_password_auth, from its fast path's answer.
fn caching_sha2(
    wire: &mut Wire,
    packet: Vec<u8>,
    password: &[u8],
    salt: &[u8],
    key: &mut Option<Vec<u8>>,
) -> Result<Vec<u8>> {
    if packet.first() != Some(&0x01) {
        // An OK after the fast path (MariaDB, or an empty password) ends it here.
        if packet.first() == Some(&0x00) {
            return Ok(packet);
        }
        return Err(Error::client(cr::AUTH_PLUGIN_CANNOT_LOAD, "caching sha2: Unknown packet for fast auth"));
    }
    match packet.get(1) {
        Some(3) => read_checked(wire),
        Some(4) => {
            if wire.secure() {
                return roundtrip(wire, &with_nul(password));
            }
            if key.is_none() {
                let got = roundtrip(wire, &[2])?;
                if got.first() != Some(&0x01) {
                    return Err(Error::client(cr::AUTH_PLUGIN_CANNOT_LOAD, "caching sha2: Unknown packet for public key"));
                }
                *key = Some(got[1..].to_vec());
            }
            let data = rsa_encrypt(password, salt, key.as_deref().unwrap_or_default())?;
            roundtrip(wire, &data)
        }
        n => Err(Error::client(cr::AUTH_PLUGIN_CANNOT_LOAD, format!("caching sha2: Unknown result for fast auth: {n:?}"))),
    }
}

/// pymysql._auth.sha256_password_auth: `packet` the server's answer that carries its key, when
/// one came.
fn sha256(
    wire: &mut Wire,
    packet: Option<Vec<u8>>,
    password: &[u8],
    salt: &[u8],
    key: &mut Option<Vec<u8>>,
) -> Result<Vec<u8>> {
    if wire.secure() {
        return roundtrip(wire, &with_nul(password));
    }
    let mut packet = packet;
    if packet.is_none() && key.is_none() && !password.is_empty() {
        packet = Some(roundtrip(wire, &[1])?);
    }
    if let Some(p) = packet.filter(|p| p.first() == Some(&0x01)) {
        *key = Some(p[1..].to_vec());
    }
    let data = if password.is_empty() {
        Vec::new()
    } else {
        let key = key
            .as_deref()
            .ok_or_else(|| Error::client(cr::AUTH_PLUGIN_CANNOT_LOAD, "Couldn't receive server's public key"))?;
        rsa_encrypt(password, salt, key)?
    };
    roundtrip(wire, &data)
}

/// The dialog method: each "Password: " prompt is answered with the password; any other prompt
/// needs a handler PyMySQL's driver is not given.
fn dialog(wire: &mut Wire, first: &[u8], password: &[u8]) -> Result<Vec<u8>> {
    let mut packet = first.to_vec();
    loop {
        let flag = *packet.first().ok_or_else(|| Error::malformed("an empty dialog prompt"))?;
        let last = flag & 0x01 == 0x01;
        if &packet[1..] != b"Password: " {
            return Err(Error::client(cr::AUTH_PLUGIN_CANNOT_LOAD, "Authentication plugin 'b'dialog'' not configured"));
        }
        packet = roundtrip(wire, &with_nul(password))?;
        if packet.first() == Some(&0x00) || last {
            return Ok(packet);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hex(b: &[u8]) -> String {
        b.iter().map(|x| format!("{x:02x}")).collect()
    }

    // Each against pymysql._auth's own answer for the same inputs.
    const SALT: &[u8] = b"0123456789abcdefghij";

    #[test]
    fn the_native_scramble_is_pymysqls() {
        // pymysql._auth.scramble_native_password(b"provisa", SALT).hex()
        assert_eq!(hex(&scramble_native(b"provisa", SALT)), "55bf9882e7980574cdc7f0f295fe670130899590");
        assert!(scramble_native(b"", SALT).is_empty());
    }

    #[test]
    fn the_sha2_scramble_is_pymysqls() {
        // pymysql._auth.scramble_caching_sha2(b"provisa", SALT).hex()
        assert_eq!(
            hex(&scramble_sha2(b"provisa", SALT)),
            "232fcce052646923939e7f6d005598fd1537af03e10132ba0cc25dfe75f6240c"
        );
    }

    #[test]
    fn a_handshake_gives_its_salt_and_method() {
        let mut data = vec![10];
        data.extend_from_slice(b"8.4.0\0");
        data.extend_from_slice(&7u32.to_le_bytes());
        data.extend_from_slice(&SALT[..8]);
        data.push(0);
        let caps = client::CAPABILITIES | client::SSL | client::CONNECT_WITH_DB;
        data.extend_from_slice(&(caps as u16).to_le_bytes());
        data.push(255);
        data.extend_from_slice(&2u16.to_le_bytes());
        data.extend_from_slice(&((caps >> 16) as u16).to_le_bytes());
        data.push(21);
        data.extend_from_slice(&[0u8; 10]);
        data.extend_from_slice(&SALT[8..]);
        data.push(0);
        data.extend_from_slice(b"caching_sha2_password\0");
        let hs = handshake(&data).unwrap();
        assert_eq!(hs.version, "8.4.0");
        assert_eq!(hs.thread_id, 7);
        assert_eq!(hs.salt, SALT);
        assert_eq!(hs.status, 2);
        assert_eq!(hs.capabilities, caps);
        assert_eq!(hs.plugin, "caching_sha2_password");
    }

    #[test]
    fn pem_reads_to_its_der() {
        let pem = b"-----BEGIN PUBLIC KEY-----\nAAEC\nAwQ=\n-----END PUBLIC KEY-----\n";
        assert_eq!(pem_body(pem).unwrap(), vec![0, 1, 2, 3, 4]);
    }
}
