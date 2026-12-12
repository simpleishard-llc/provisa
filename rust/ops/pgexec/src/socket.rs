// Waiting on a connection's socket.

use std::io;
use std::time::Duration;

use crate::Wait;

/// What the socket is ready for. An error or a hangup reads as readable and writable: libpq then
/// says what it was.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Ready {
    pub read: bool,
    pub write: bool,
}

#[cfg(unix)]
mod sys {
    pub use libc::{pollfd, POLLIN, POLLOUT};
    pub type Socket = i32;
    /// # Safety
    /// `fd` points to one `pollfd`.
    pub unsafe fn poll(fd: *mut pollfd, timeout_ms: i32) -> i32 {
        libc::poll(fd, 1, timeout_ms)
    }
    pub fn interrupted(e: &std::io::Error) -> bool {
        e.raw_os_error() == Some(libc::EINTR)
    }
}

#[cfg(windows)]
mod sys {
    pub type Socket = usize;
    /// `WSAPOLLFD`.
    #[repr(C)]
    #[allow(non_camel_case_types)]
    pub struct pollfd {
        pub fd: Socket,
        pub events: i16,
        pub revents: i16,
    }
    pub const POLLIN: i16 = 0x0100 | 0x0200;
    pub const POLLOUT: i16 = 0x0010;
    #[link(name = "ws2_32")]
    extern "system" {
        fn WSAPoll(fds: *mut pollfd, n: u32, timeout_ms: i32) -> i32;
    }
    /// # Safety
    /// `fd` points to one `pollfd`.
    pub unsafe fn poll(fd: *mut pollfd, timeout_ms: i32) -> i32 {
        WSAPoll(fd, 1, timeout_ms)
    }
    pub fn interrupted(_: &std::io::Error) -> bool {
        false
    }
}

/// Waits at most `timeout` for the socket; neither ready when the time passed first or a signal
/// arrived.
pub fn wait(socket: i64, what: Wait, timeout: Duration) -> io::Result<Ready> {
    let events = match what {
        Wait::Read => sys::POLLIN,
        Wait::Write => sys::POLLOUT,
        Wait::ReadOrWrite => sys::POLLIN | sys::POLLOUT,
    };
    let mut fd = sys::pollfd {
        fd: socket as sys::Socket,
        events,
        revents: 0,
    };
    // Rounded up: a wait of less than a millisecond is not a busy loop.
    let ms = timeout.as_micros().div_ceil(1000).min(i32::MAX as u128) as i32;
    // SAFETY: one pollfd, on this stack.
    if unsafe { sys::poll(&mut fd, ms) } < 0 {
        let e = io::Error::last_os_error();
        if !sys::interrupted(&e) {
            return Err(e);
        }
        fd.revents = 0;
    }
    let trouble = fd.revents & !events != 0;
    Ok(Ready {
        read: trouble || fd.revents & sys::POLLIN != 0,
        write: trouble || fd.revents & sys::POLLOUT != 0,
    })
}
