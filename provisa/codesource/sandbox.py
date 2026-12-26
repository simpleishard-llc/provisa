# Copyright (c) 2026 Kenneth Stott
# Canary: 65a54b42-16e0-4d65-9cd7-6b8aab148bfc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A worker's host, started inside the operating system's sandbox (REQ-1984, REQ-1993).

Every runtime but Deno (which keeps to its own permissions) is started through here: on macOS
under ``sandbox-exec`` (:mod:`provisa.codesource.macos_sandbox`), on Linux through the Landlock
and seccomp launcher (:mod:`provisa.codesource.linux_sandbox`). On both the worker's connections
are handed down already connected (REQ-2323). Either way it reads only the directories named, writes nothing,
and reaches the network only through the egress proxy. Elsewhere (Windows) a code source is
refused by name: a worker never runs unsandboxed. A Go or Rust source's build and its readers run
in the same sandbox (:func:`sandboxed_build`), reading only the code, the toolchain and the module
or crate cache, writing only the build's own directory, and reaching no network."""

# Requirements: REQ-1984, REQ-1993
from __future__ import annotations

import platform
import sys
import threading
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from provisa.codesource import macos_sandbox
from provisa.codesource.egress import EgressProxy
from provisa.codesource.linux_sandbox import SandboxUnavailable, launcher_argv, nix_store_grant
from provisa.codesource.worker import HostCommand, TableReads

_proxies: dict[frozenset[str], EgressProxy] = {}


def _minted_ports(table_reads: TableReads) -> tuple[int, ...]:
    """REQ-2226: the ports of Provisa's a worker may reach, and no other: the minted-token pgwire
    listener's, or for a host that reads its tables over Arrow Flight the block its calls' minted
    Flight listeners open on (provisa/api/flight/call_listener.py) -- never the main Flight
    server's. A worker only: a reader imports the code to read its types and has no call to read a
    table for."""
    if table_reads == "flight":
        from provisa.api.flight.call_listener import ports

        return ports()
    from provisa.core import settings_registry

    port = settings_registry.value("server.minted_pgwire_port")
    return (port,) if port else ()


_proxies_lock = threading.Lock()


def egress_proxy(allow: Iterable[str]) -> EgressProxy:
    """The process's egress proxy for this allow-list, started on first use."""
    key = frozenset(a.strip().lower() for a in allow if a.strip())
    with _proxies_lock:
        proxy = _proxies.get(key)
        if proxy is None:
            proxy = _proxies[key] = EgressProxy(key)
        return proxy


def _linux_readable(executable: Path, read: Sequence[Path], env: dict[str, str]) -> list[str]:
    """What a Linux worker reads: ``read``, the runtime's directory, and on a Nix host the store
    closure of the runtime, the host program, the loader and nix-ld's libraries."""
    readable = [str(p) for p in (*read, executable.parent)]
    return [*readable, *nix_store_grant(str(executable), readable, env)]


def sandboxed(
    argv: Callable[[str], Sequence[str]],
    *,
    executable: Path,
    read: Sequence[Path],
    env: dict[str, str],
    cwd: Path,
    egress: Iterable[str],
    table_reads: TableReads,
) -> HostCommand:
    """The host command ``argv`` (given its inherited connections' ``fd:N,...``), confined to reading ``read`` and
    the runtime ``executable``'s own directory, with the network only through the egress proxy
    and, for a call given a table (REQ-2226), to the ports its ``table_reads`` reads them over."""
    proxy = egress_proxy(egress)
    env = {**env, **proxy.environment()}
    minted = _minted_ports(table_reads)
    system = platform.system()
    if system == "Darwin":

        def _macos(address: str) -> list[str]:
            return macos_sandbox.confined_argv(
                argv(address),
                executable=executable,
                read=read,
                proxy_port=proxy.port,
                connect_ports=minted,
            )

        return HostCommand(argv=_macos, env=env, cwd=cwd, table_reads=table_reads)
    if system == "Linux":
        readable = _linux_readable(executable, read, env)

        def _linux(address: str) -> list[str]:
            return launcher_argv(
                sys.executable,
                read=readable,
                proxy_port=proxy.port,
                argv=argv(address),
                connect_ports=minted,
            )

        return HostCommand(argv=_linux, env=env, cwd=cwd, table_reads=table_reads)
    raise SandboxUnavailable(f"a code source cannot run on {system}: it has no code-source sandbox")


def sandboxed_once(
    argv: Sequence[str],
    *,
    executable: Path,
    read: Sequence[Path],
    env: dict[str, str],
    egress: Iterable[str],
) -> tuple[list[str], dict[str, str]]:
    """``argv`` and its environment for one confined run with no worker socket (a reader, which
    imports the code to read its types, and importing code is running it)."""
    proxy = egress_proxy(egress)
    env = {**env, **proxy.environment()}
    system = platform.system()
    if system == "Darwin":
        return macos_sandbox.confined_argv(
            argv, executable=executable, read=read, proxy_port=proxy.port
        ), env
    if system == "Linux":
        readable = _linux_readable(executable, read, env)
        return launcher_argv(sys.executable, read=readable, proxy_port=proxy.port, argv=argv), env
    raise SandboxUnavailable(f"a code source cannot run on {system}: it has no code-source sandbox")


def sandboxed_build(
    argv: Sequence[str],
    *,
    executable: Path,
    tools: Sequence[Path],
    read: Sequence[Path],
    write: Sequence[Path],
    env: dict[str, str],
) -> list[str]:
    """``argv`` for one confined run of a code source's build -- ``go build``, ``cargo build``, or
    a reader of its declarations -- with the code's modules or crates already fetched: it reads
    ``tools`` (the toolchain's directories, ``executable``'s among them), ``read`` (the code's
    hashed copy and the module or crate cache) and ``write`` (the build's own directory); writes
    only under ``write``; and reaches no network. A build script, a procedural macro or an
    ``include!`` of the code's runs or reads inside it, so nothing outside the hashed copy reaches
    the binary (REQ-2200, REQ-2227). ``env`` is the environment it runs with (on a Nix host,
    what nix-ld loads it with)."""
    system = platform.system()
    if system == "Darwin":
        return macos_sandbox.confined_build_argv(argv, tools=tools, read=read, write=write)
    if system == "Linux":
        readable = [str(p) for p in (*tools, *read)]
        readable += nix_store_grant(str(executable), readable, env)
        return launcher_argv(
            sys.executable,
            read=readable,
            proxy_port=None,
            argv=argv,
            write=[str(p) for p in write],
        )
    raise SandboxUnavailable(
        f"a code source cannot build on {system}: it has no code-source sandbox"
    )
