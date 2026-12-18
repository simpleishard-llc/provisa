// The MySQL packet layer: a 3-byte length, a sequence number and the payload; a payload of
// 16 MiB - 1 or more is split across packets, the last shorter than that (an empty one when it
// divides evenly). Over TCP, or TLS once the client has asked for it.

use std::io::{self, Read, Write};
use std::net::{Shutdown, TcpStream};
use std::sync::Arc;

use rustls::pki_types::ServerName;
use rustls::{ClientConfig, ClientConnection, RootCertStore, StreamOwned};

use crate::{cr, Error, Result};

/// The largest payload of one packet.
pub const MAX_PAYLOAD: usize = 0xFF_FFFF;

/// The socket, plain or wrapped in TLS.
pub enum Stream {
    Plain(TcpStream),
    Tls(Box<StreamOwned<ClientConnection, TcpStream>>),
    /// Between the two, while the handshake changes it; never read or written.
    Swapping,
}

impl Stream {
    fn tcp(&self) -> Option<&TcpStream> {
        match self {
            Stream::Plain(s) => Some(s),
            Stream::Tls(s) => Some(&s.sock),
            Stream::Swapping => None,
        }
    }
}

impl Read for Stream {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        match self {
            Stream::Plain(s) => s.read(buf),
            Stream::Tls(s) => s.read(buf),
            Stream::Swapping => Err(io::Error::from(io::ErrorKind::NotConnected)),
        }
    }
}

impl Write for Stream {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        match self {
            Stream::Plain(s) => s.write(buf),
            Stream::Tls(s) => s.write(buf),
            Stream::Swapping => Err(io::Error::from(io::ErrorKind::NotConnected)),
        }
    }

    fn flush(&mut self) -> io::Result<()> {
        match self {
            Stream::Plain(s) => s.flush(),
            Stream::Tls(s) => s.flush(),
            Stream::Swapping => Ok(()),
        }
    }
}

/// One connection's packets: a read buffer and the next sequence number.
pub struct Wire {
    stream: Stream,
    buf: Box<[u8]>,
    start: usize,
    end: usize,
    seq: u8,
    out: Vec<u8>,
    secure: bool,
}

const READ_BUFFER: usize = 64 * 1024;

impl Wire {
    pub fn new(socket: TcpStream) -> Self {
        Wire {
            stream: Stream::Plain(socket),
            buf: vec![0u8; READ_BUFFER].into_boxed_slice(),
            start: 0,
            end: 0,
            seq: 0,
            out: Vec::new(),
            secure: false,
        }
    }

    /// Whether the connection is encrypted (PyMySQL's `_secure`): a password may then go in clear.
    pub fn secure(&self) -> bool {
        self.secure
    }

    /// A new command begins its own numbering.
    pub fn reset(&mut self) {
        self.seq = 0;
    }

    /// Wrap the socket in TLS, checking the server's certificate against `trusted` and `host`.
    pub fn start_tls(&mut self, host: &str, trusted: &[Vec<u8>]) -> Result<()> {
        let failed = |e: String| Error::client(cr::SSL_CONNECTION_ERROR, e);
        let mut roots = RootCertStore::empty();
        // An authority of the store rustls cannot parse is one no chain can be checked against,
        // as OpenSSL passes over an entry of its store it cannot read: the rest are used.
        roots.add_parsable_certificates(trusted.iter().map(|der| der.clone().into()));
        let provider = Arc::new(rustls::crypto::aws_lc_rs::default_provider());
        let config = ClientConfig::builder_with_provider(provider)
            .with_safe_default_protocol_versions()
            .map_err(|e| failed(e.to_string()))?
            .with_root_certificates(roots)
            .with_no_client_auth();
        let name = ServerName::try_from(host.to_string()).map_err(|e| failed(e.to_string()))?;
        let tls = ClientConnection::new(Arc::new(config), name).map_err(|e| failed(e.to_string()))?;
        if self.start != self.end {
            return Err(Error::malformed("bytes after the server's handshake, before TLS"));
        }
        let Stream::Plain(socket) = std::mem::replace(&mut self.stream, Stream::Swapping) else {
            return Err(failed("TLS asked for twice".into()));
        };
        let mut stream = StreamOwned::new(tls, socket);
        // The handshake now, so a certificate the store does not trust fails the connect.
        while stream.conn.is_handshaking() {
            stream.conn.complete_io(&mut stream.sock).map_err(|e| failed(e.to_string()))?;
        }
        self.stream = Stream::Tls(Box::new(stream));
        self.secure = true;
        Ok(())
    }

    fn fill(&mut self) -> Result<()> {
        if self.start == self.end {
            self.start = 0;
            self.end = 0;
        } else if self.end == self.buf.len() {
            self.buf.copy_within(self.start..self.end, 0);
            self.end -= self.start;
            self.start = 0;
        }
        let n = self.stream.read(&mut self.buf[self.end..]).map_err(|e| Error::lost(&e))?;
        if n == 0 {
            return Err(Error::lost(&io::Error::from(io::ErrorKind::UnexpectedEof)));
        }
        self.end += n;
        Ok(())
    }

    fn take(&mut self, n: usize, into: &mut Vec<u8>) -> Result<()> {
        let mut left = n;
        while left > 0 {
            if self.start == self.end {
                self.fill()?;
            }
            let k = left.min(self.end - self.start);
            into.extend_from_slice(&self.buf[self.start..self.start + k]);
            self.start += k;
            left -= k;
        }
        Ok(())
    }

    fn header(&mut self) -> Result<usize> {
        while self.end - self.start < 4 {
            self.fill()?;
        }
        let h = &self.buf[self.start..self.start + 4];
        let len = h[0] as usize | (h[1] as usize) << 8 | (h[2] as usize) << 16;
        let seq = h[3];
        self.start += 4;
        if seq != self.seq {
            // MariaDB sends its shutdown error numbered 0 (PyMySQL lets that one through).
            let error_first = self.start < self.end && self.buf[self.start] == 0xFF;
            if !(seq == 0 && error_first) {
                return Err(Error::client(
                    cr::MALFORMED_PACKET,
                    format!("Packet sequence number wrong - got {seq} expected {}", self.seq),
                ));
            }
        }
        self.seq = seq.wrapping_add(1);
        Ok(len)
    }

    /// The next payload, appended to `into`; its length.
    pub fn read_into(&mut self, into: &mut Vec<u8>) -> Result<usize> {
        let mut total = 0;
        loop {
            let len = self.header()?;
            self.take(len, into)?;
            total += len;
            if len < MAX_PAYLOAD {
                return Ok(total);
            }
        }
    }

    /// The next payload.
    pub fn read(&mut self) -> Result<Vec<u8>> {
        let mut out = Vec::new();
        self.read_into(&mut out)?;
        Ok(out)
    }

    /// Send `payload` as the next packet (or packets).
    pub fn write(&mut self, payload: &[u8]) -> Result<()> {
        self.out.clear();
        let mut chunks = payload.chunks(MAX_PAYLOAD).peekable();
        let mut last = 0;
        while let Some(chunk) = chunks.next() {
            self.frame(chunk);
            last = chunk.len();
            if chunks.peek().is_none() {
                break;
            }
        }
        if payload.is_empty() || last == MAX_PAYLOAD {
            self.frame(&[]);
        }
        let out = std::mem::take(&mut self.out);
        let sent = self.stream.write_all(&out).and_then(|()| self.stream.flush());
        self.out = out;
        sent.map_err(|e| Error::lost(&e))
    }

    fn frame(&mut self, chunk: &[u8]) {
        let n = chunk.len();
        self.out.extend_from_slice(&[n as u8, (n >> 8) as u8, (n >> 16) as u8, self.seq]);
        self.out.extend_from_slice(chunk);
        self.seq = self.seq.wrapping_add(1);
    }

    /// Close the socket now: a statement still sending is cut off and its server thread sees the
    /// client gone.
    pub fn shut(&self) {
        if let Some(s) = self.stream.tcp() {
            let _ = s.shutdown(Shutdown::Both);
        }
    }
}

/// A length-encoded integer at `at`: its value (None for 0xFB, SQL NULL) and the bytes it took.
pub fn lenenc(data: &[u8], at: usize) -> Result<(Option<u64>, usize)> {
    let first = *data.get(at).ok_or_else(|| Error::malformed("a length past the packet's end"))?;
    let need = |n: usize| -> Result<u64> {
        let bytes = data.get(at + 1..at + 1 + n).ok_or_else(|| Error::malformed("a length past the packet's end"))?;
        Ok(bytes.iter().rev().fold(0u64, |v, b| v << 8 | *b as u64))
    };
    Ok(match first {
        0..=0xFA => (Some(first as u64), 1),
        0xFB => (None, 1),
        0xFC => (Some(need(2)?), 3),
        0xFD => (Some(need(3)?), 4),
        0xFE => (Some(need(8)?), 9),
        0xFF => return Err(Error::malformed("0xFF as a length")),
    })
}

/// A length-encoded string at `at`: its bytes' range (None for NULL) and where the next field starts.
pub fn lenenc_str(data: &[u8], at: usize) -> Result<(Option<(usize, usize)>, usize)> {
    let (len, n) = lenenc(data, at)?;
    let start = at + n;
    match len {
        None => Ok((None, start)),
        Some(len) => {
            let end = start.checked_add(len as usize).filter(|e| *e <= data.len());
            let end = end.ok_or_else(|| Error::malformed("a value past the packet's end"))?;
            Ok((Some((start, end)), end))
        }
    }
}

/// `n` written as a length-encoded integer.
pub fn put_lenenc(out: &mut Vec<u8>, n: u64) {
    match n {
        0..=0xFA => out.push(n as u8),
        0xFB..=0xFFFF => {
            out.push(0xFC);
            out.extend_from_slice(&(n as u16).to_le_bytes());
        }
        0x1_0000..=0xFF_FFFF => {
            out.push(0xFD);
            out.extend_from_slice(&(n as u32).to_le_bytes()[..3]);
        }
        _ => {
            out.push(0xFE);
            out.extend_from_slice(&n.to_le_bytes());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;
    use std::thread;

    #[test]
    fn a_length_encoded_integer_reads_back_what_was_written() {
        for n in [0u64, 250, 251, 0xFFFF, 0x1_0000, 0xFF_FFFF, 0x100_0000, u64::MAX] {
            let mut out = Vec::new();
            put_lenenc(&mut out, n);
            assert_eq!(lenenc(&out, 0).unwrap(), (Some(n), out.len()), "{n}");
        }
        assert_eq!(lenenc(&[0xFB], 0).unwrap(), (None, 1));
        assert!(lenenc(&[0xFC, 1], 0).is_err());
    }

    #[test]
    fn a_string_past_the_packet_is_refused() {
        assert!(lenenc_str(&[5, b'a'], 0).is_err());
        assert_eq!(lenenc_str(&[2, b'a', b'b', 9], 0).unwrap(), (Some((1, 3)), 3));
    }

    fn pair() -> (Wire, TcpStream) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let client = thread::spawn(move || TcpStream::connect(addr).unwrap());
        let (server, _) = listener.accept().unwrap();
        (Wire::new(client.join().unwrap()), server)
    }

    #[test]
    fn a_payload_of_16_mib_or_more_is_split_and_joined_again() {
        let (mut wire, mut server) = pair();
        let payload: Vec<u8> = (0..MAX_PAYLOAD + 10).map(|i| i as u8).collect();
        let sent = payload.clone();
        let echo = thread::spawn(move || {
            let mut got = Vec::new();
            let mut header = [0u8; 4];
            let mut seqs = Vec::new();
            loop {
                server.read_exact(&mut header).unwrap();
                let len = header[0] as usize | (header[1] as usize) << 8 | (header[2] as usize) << 16;
                seqs.push(header[3]);
                let mut part = vec![0u8; len];
                server.read_exact(&mut part).unwrap();
                got.extend_from_slice(&part);
                if len < MAX_PAYLOAD {
                    break;
                }
            }
            assert_eq!(seqs, vec![0, 1]);
            // back, numbered on from the client's
            let mut out = Vec::new();
            for (i, chunk) in got.chunks(MAX_PAYLOAD).enumerate() {
                let n = chunk.len();
                out.extend_from_slice(&[n as u8, (n >> 8) as u8, (n >> 16) as u8, 2 + i as u8]);
                out.extend_from_slice(chunk);
            }
            server.write_all(&out).unwrap();
            got
        });
        wire.write(&sent).unwrap();
        assert_eq!(wire.read().unwrap(), payload);
        assert_eq!(echo.join().unwrap(), payload);
    }

    #[test]
    fn an_exact_multiple_ends_with_an_empty_packet() {
        let (mut wire, mut server) = pair();
        let sent = vec![7u8; MAX_PAYLOAD];
        let reader = thread::spawn(move || {
            let mut all = Vec::new();
            server.read_to_end(&mut all).unwrap();
            all
        });
        wire.write(&sent).unwrap();
        wire.shut();
        let all = reader.join().unwrap();
        assert_eq!(all.len(), 4 + MAX_PAYLOAD + 4);
        assert_eq!(&all[4 + MAX_PAYLOAD..], &[0, 0, 0, 1]);
    }

    #[test]
    fn a_packet_out_of_order_is_refused() {
        let (mut wire, mut server) = pair();
        server.write_all(&[1, 0, 0, 5, 0]).unwrap();
        let Err(Error::Client { code, message }) = wire.read() else { panic!("read out of order") };
        assert_eq!(code, cr::MALFORMED_PACKET);
        assert!(message.contains("got 5 expected 0"), "{message}");
    }
}
