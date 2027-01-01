# Copyright (c) 2026 Kenneth Stott
# Canary: aa1a0c48-7afa-4d39-8f13-9d32574d2400
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The macOS sandbox a code source's worker runs in (REQ-1984, REQ-1993).

The worker is started under ``sandbox-exec`` with a profile that denies everything, then allows:
reading the directories named (the code, the runtime, the host program) and the system's own
libraries; writing nothing but ``/dev/null``; running only its runtime; and connecting only to the
egress proxy on loopback and to the minted-token listener (REQ-2226). Its worker's connections are
inherited already connected (REQ-2323), so it connects to no socket file. A host without
``sandbox-exec`` refuses the worker by name (:class:`SandboxUnavailable`). A code source's build
runs under a profile of its own (:func:`build_profile`): it may also write its own directory and
run the toolchain's programs, and connects nowhere -- or, for a dependency install, only to the
install proxy (provisa/codesource/sandbox.py, ``sandboxed_install``)."""

# Requirements: REQ-1984, REQ-1993
from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from provisa.codesource.linux_sandbox import SandboxUnavailable

SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")

#: What every process on macOS reads to start: the loader's cache, the system libraries, locale
#: and time zone data.
_SYSTEM_READ = (
    "/usr/lib",
    "/usr/share/icu",
    "/usr/share/zoneinfo",
    "/System/Library",
    "/System/Volumes/Preboot/Cryptexes",
    "/private/var/db/dyld",
    "/private/var/db/timezone",
    "/Library/Apple/System/Library",
    "/private/etc/ssl",
)


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def framework_app(executable: Path) -> str | None:
    """The program a framework build of Python re-executes as it starts, or None for any other
    executable. A python.org (framework) interpreter's ``bin/python3.X`` is a stub that runs
    ``Resources/Python.app/Contents/MacOS/Python`` of the same framework version; a profile that
    lets only the stub run ends the interpreter before its first line."""
    real = Path(os.path.realpath(executable))
    version = real.parent.parent  # <prefix>/<Name>.framework/Versions/<v>
    framework = version.parent.parent
    if real.parent.name != "bin" or version.parent.name != "Versions":
        return None
    if framework.suffix != ".framework":
        return None
    name = framework.stem
    app = version / "Resources" / f"{name}.app" / "Contents" / "MacOS" / name
    return os.path.realpath(app) if app.is_file() else None


def profile(
    *,
    executable: Path,
    read: Sequence[Path],
    proxy_port: int,
    connect_ports: Sequence[int] = (),
) -> str:
    """The sandbox profile for one worker or one run of a reader. It runs ``executable`` and, for a framework Python, the one program that stub re-executes."""
    readable = [os.path.realpath(p) for p in (*read, executable.parent)]
    runs = [os.path.realpath(executable)]
    app = framework_app(executable)
    if app is not None:
        runs.append(app)
    lines = [
        "(version 1)",
        "(deny default)",
        f"(allow process-exec {' '.join(f'(literal {_quote(r)})' for r in runs)})",
        "(allow signal (target self))",
        "(allow sysctl-read)",
        "(allow file-read-metadata)",
        "(allow file-read*",
        *(f"  (subpath {_quote(p)})" for p in (*_SYSTEM_READ, *readable)),
        # The root directory itself (not what is under it): Node lists it as it starts.
        '  (literal "/") (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random")',
        '  (literal "/dev/dtracehelper"))',
        '(allow file-write-data (literal "/dev/null") (literal "/dev/dtracehelper"))',
        '(allow file-ioctl (literal "/dev/dtracehelper"))',
        "(allow mach-lookup",
        '  (global-name "com.apple.system.notification_center")',
        '  (global-name "com.apple.system.logger"))',
        "(allow ipc-posix-shm-read-data ipc-posix-shm-read-metadata)",
        "(allow system-socket)",
        "(allow network-outbound",
        *(f'  (remote ip "localhost:{port}")' for port in connect_ports),
        f'  (remote ip "localhost:{proxy_port}"))',
    ]
    return "\n".join(lines) + "\n"


def build_profile(
    *,
    tools: Sequence[Path],
    read: Sequence[Path],
    write: Sequence[Path],
    proxy_port: int | None = None,
) -> str:
    """The sandbox profile for one run of a code source's build (go build, cargo build) or of a
    reader that starts one: it reads ``tools`` (the toolchain), ``read`` (the code, the module or
    crate cache) and ``write`` (the build's own directory); it writes only under ``write``; it runs
    programs only from ``tools`` and ``write`` (the compiler's own, a build script cargo compiled);
    and it reaches no network but ``proxy_port`` on loopback, which only a dependency install is
    given."""
    readable = [os.path.realpath(p) for p in (*tools, *read, *write)]
    runnable = [os.path.realpath(p) for p in (*tools, *write)]
    writable = [os.path.realpath(p) for p in write]
    lines = [
        "(version 1)",
        "(deny default)",
        "(allow process-fork)",
        "(allow process-exec",
        *(f"  (subpath {_quote(p)})" for p in runnable),
        ")",
        "(allow signal (target same-sandbox))",
        "(allow sysctl-read)",
        "(allow file-read-metadata)",
        "(allow file-read*",
        *(f"  (subpath {_quote(p)})" for p in (*_SYSTEM_READ, *readable)),
        '  (literal "/") (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random")',
        '  (literal "/dev/dtracehelper"))',
        "(allow file-write*",
        *(f"  (subpath {_quote(p)})" for p in writable),
        '  (literal "/dev/null") (literal "/dev/dtracehelper"))',
        '(allow file-ioctl (literal "/dev/dtracehelper"))',
        "(allow mach-lookup",
        '  (global-name "com.apple.system.notification_center")',
        '  (global-name "com.apple.system.logger"))',
        "(allow ipc-posix-shm-read-data ipc-posix-shm-read-metadata)",
    ]
    if proxy_port is not None:
        lines += [
            "(allow system-socket)",
            f'(allow network-outbound (remote ip "localhost:{proxy_port}"))',
        ]
    return "\n".join(lines) + "\n"


def confined_build_argv(
    argv: Sequence[str],
    *,
    tools: Sequence[Path],
    read: Sequence[Path],
    write: Sequence[Path],
    proxy_port: int | None = None,
) -> list[str]:
    """``argv`` run under the build's sandbox (:func:`build_profile`)."""
    if not SANDBOX_EXEC.is_file():
        raise SandboxUnavailable(f"{SANDBOX_EXEC} is not on this host")
    text = build_profile(tools=tools, read=read, write=write, proxy_port=proxy_port)
    return [str(SANDBOX_EXEC), "-p", text, *argv]


def confined_argv(
    argv: Sequence[str],
    *,
    executable: Path,
    read: Sequence[Path],
    proxy_port: int,
    connect_ports: Sequence[int] = (),
) -> list[str]:
    """``argv`` run under the sandbox."""
    if not SANDBOX_EXEC.is_file():
        raise SandboxUnavailable(f"{SANDBOX_EXEC} is not on this host")
    text = profile(
        executable=executable,
        read=read,
        proxy_port=proxy_port,
        connect_ports=connect_ports,
    )
    return [str(SANDBOX_EXEC), "-p", text, *argv]
