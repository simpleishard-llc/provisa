# Copyright (c) 2026 Kenneth Stott
# Canary: b7afdebf-7265-4ccc-8e0b-4df8bb8b06a2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A code source that runs on a remote host (REQ-2098): Provisa's side of the connection.

The host is a container serving the source's code on one port over mutual TLS, through the front
end every built image runs (provisa/codehost/front.py). Provisa dials it -- each Provisa process
its own connections, :data:`~provisa.codesource.worker.CONNECTIONS` of them, each serving one
call at a time, held in its worker pool as a local worker is -- and checks the hello on each as
it checks a local host's.

Trust both ways is set up once, by pairing: the operator gives the source the code the container
printed on its first start, ``<fingerprint>.<secret>``. Provisa connects, checks that the host's
certificate is the one the code names before it sends anything, and sends the secret with the
certificate Provisa presents from then on (:class:`Identity`). The fingerprint is kept as the
host's pin: every later connection is to that certificate and no other.
"""

# Requirements: REQ-2098, REQ-2323
from __future__ import annotations

import datetime
import hashlib
import secrets
import socket
import ssl
import tempfile
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from provisa.codesource.worker import (
    CONNECTIONS,
    START_TIMEOUT_S,
    OnStartFailed,
    Worker,
    WorkerFailed,
    _frame,
    _on_live_worker,
    _read_frame,
    duckdb_bounds,
    refusal,
)

#: The port a remote host's container listens on, fixed in its image (REQ-2098).
HOST_PORT = 7443
#: REQ-2221: how long a host's @on-start function has to finish.
ON_START_TIMEOUT_S = 120.0
#: REQ-2221: how long a host's @health function has to answer.
HEALTH_TIMEOUT_S = 10.0


@dataclass(frozen=True)
class Identity:
    """The certificate and key Provisa presents to a remote host, PEM-encoded."""

    certificate: str
    key: str


def new_identity() -> Identity:
    """A key and a self-signed certificate for Provisa to present to remote hosts."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "provisa")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=3650))
        # A trust anchor of its own: the host keeps it as the one certificate it accepts.
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return Identity(
        certificate=certificate.public_bytes(serialization.Encoding.PEM).decode(),
        key=key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode(),
    )


class PairingRefused(ValueError):
    """The pairing code is not the host's, or the host refused it: named, with why."""


def parse_pairing_code(code: str) -> tuple[str, str]:
    """A pairing code's host fingerprint and secret."""
    fingerprint, _, secret = code.strip().partition(".")
    if (
        len(fingerprint) != 64
        or not secret
        or any(c not in "0123456789abcdef" for c in fingerprint)
    ):
        raise PairingRefused(
            "a pairing code is the line the remote host printed on its first start, "
            "<fingerprint>.<secret>"
        )
    return fingerprint, secret


def _context(identity: Identity | None, org_id: str | None = None) -> ssl.SSLContext:
    """A client context that checks the host by its pinned fingerprint, not by a CA: a remote host
    has a self-signed certificate of its own. ``org_id``: whose identity it is (the bound org when
    None)."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # the pin is checked on the certificate itself (_dial)
    if identity is not None:
        # load_cert_chain reads files only: the identity is written to a private directory for
        # the call, in the org's folder (REQ-2323), and removed at once.
        from provisa.core import org_files

        with tempfile.TemporaryDirectory(
            prefix="provisa-remote-", dir=org_files.org_tmp(org_id)
        ) as private:
            cert, key = Path(private) / "c.pem", Path(private) / "k.pem"
            cert.write_text(identity.certificate)
            key.write_text(identity.key)
            key.chmod(0o600)
            context.load_cert_chain(cert, key)
    return context


def _dial(
    address: str,
    port: int,
    pin: str,
    identity: Identity | None,
    timeout: float,
    org_id: str | None = None,
) -> ssl.SSLSocket:
    """A TLS connection to the host whose certificate's fingerprint is ``pin``, refused by name
    when it cannot be reached or is another host. For a held org (``org_id``, the bound org when
    None) the host must resolve to public addresses only, and the address checked is the one
    dialled (REQ-2006, ``sandbox_egress.pin``): the certificate's pin, not its name, says who it
    is."""
    from provisa.security import sandbox_egress

    where = f"{address}:{port}"
    target = sandbox_egress.pin(address, port, org_id)
    try:
        raw = socket.create_connection((target, port), timeout=timeout)
    except OSError as exc:
        raise ConnectionError(f"remote host {where} could not be reached: {exc}") from exc
    try:
        conn = _context(identity, org_id).wrap_socket(raw)
    except (OSError, ssl.SSLError) as exc:
        raw.close()
        raise ConnectionError(f"remote host {where} refused the TLS connection: {exc}") from exc
    der = conn.getpeercert(binary_form=True)
    found = hashlib.sha256(der or b"").hexdigest()
    if not secrets.compare_digest(found, pin):
        conn.close()
        raise ConnectionError(
            f"remote host {where} presented certificate {found}, not the paired {pin}"
        )
    return conn


@dataclass(frozen=True)
class Paired:
    """A paired host: the fingerprint to pin it by, and its certificate (PEM)."""

    pin: str
    certificate: str
    #: REQ-2221: the manifest the host handed over as it paired; None from an image that carries
    #: none (built before REQ-2221).
    manifest: dict | None = None


def pair(
    address: str,
    port: int,
    code: str,
    identity: Identity,
    duckdb: dict[str, int],
    timeout: float = 10.0,
    org_id: str | None = None,
) -> Paired:
    """Pair with the remote host at ``address:port`` using its pairing ``code``: it keeps
    ``identity``'s certificate as Provisa's, and ``duckdb``, the bounds of its DuckDB
    (worker.duckdb_bounds), until a call gives others. The host's fingerprint, to pin, and its
    certificate, read on this dial: what an engine attaching the host verifies it by (REQ-2100),
    so connecting dials no third time for it. ``org_id``: the org pairing it, the bound org when
    None (:func:`_dial`)."""
    fingerprint, secret = parse_pairing_code(code)
    try:
        conn = _dial(address, port, fingerprint, None, timeout, org_id)
    except ConnectionError as exc:
        raise PairingRefused(str(exc)) from exc
    with conn:
        der = conn.getpeercert(binary_form=True)
        assert der is not None  # _dial checked it against the fingerprint
        try:
            conn.sendall(
                _frame(
                    {
                        "op": "pair",
                        "secret": secret,
                        "certificate": identity.certificate,
                        "duckdb": duckdb,
                    }
                )
            )
            answer = _read_frame(conn)
        except OSError as exc:
            # A paired host drops a connection with no certificate unread, which the kernel turns
            # into a reset: the same refusal as a clean close, and which one comes is timing.
            raise PairingRefused(
                f"remote host {address}:{port} refused the pairing: the connection failed: {exc}"
            ) from exc
    if answer is None or answer.get("op") != "paired":
        said = (answer or {}).get("message", "it closed the connection")
        raise PairingRefused(f"remote host {address}:{port} refused the pairing: {said}")
    return Paired(
        pin=fingerprint,
        certificate=ssl.DER_cert_to_PEM_cert(der),
        manifest=answer.get("manifest"),
    )


class RemoteWorker(Worker):
    """A connection to a remote host, in place of a local host process: the same calls, cancels
    and failures, over TLS. Its exports are checked against the ones the source pinned."""

    where_kind = "remote"  # REQ-2106: on a call's stage

    def __init__(
        self,
        source_id: str,
        content_hash: str,
        *,
        address: str,
        port: int,
        pin: str,
        identity: Identity,
        exports: Sequence[str] | None = None,
        setup: Callable[[], dict[str, Any]] | None = None,
        org_id: str | None = None,
    ) -> None:
        # No process to start: the connection is dialled (start).
        super().__init__(source_id, content_hash, command=None)  # pyright: ignore[reportArgumentType]
        self.address = address
        self.port = port
        self._pin = pin
        self._identity = identity
        self._pinned_exports = None if exports is None else sorted(exports)
        #: REQ-2221: what gives the host its setup values; None for a dial that has none to give
        #: (a status probe, a hello check), which leaves @on-start to one that has.
        self._setup = setup
        self._setup_done = threading.Event()
        self._setup_done.set()
        self._setup_failure: str | None = None
        #: REQ-2006: the org whose host this is, held to public destinations on each dial
        #: (:func:`_dial`); None: the org bound where it dials.
        self._org_id = org_id

    @property
    def where(self) -> str:
        return f"{self.address}:{self.port}"

    def _read_context(self, export: str, context: dict | None) -> dict | None:
        """A remote host serves its source's own code, never a built-in whose reads Provisa's
        query compiler writes (REQ-2486, HostCommand.reads): it is given the read context as the
        call gives it. It has no host command (__init__)."""
        return context

    def start(self, timeout: float = START_TIMEOUT_S) -> None:
        conns: list[ssl.SSLSocket] = []
        hello: dict = {}
        try:
            for _ in range(CONNECTIONS):
                try:
                    conn = _dial(
                        self.address, self.port, self._pin, self._identity, timeout, self._org_id
                    )
                except ConnectionError as exc:
                    raise WorkerFailed(self.source_id, str(exc)) from None
                conns.append(conn)
                hello = self._hello_of(conn, timeout)
        except WorkerFailed:
            for conn in conns:
                conn.close()
            raise
        self._attach(list(conns), hello, f"code-remote-{self.source_id}")
        #: REQ-2100: the code's name tables, as the image carries them (provisa/codesource/names.py).
        self.names = dict(hello.get("names") or {})
        if self._setup is not None and hello.get("setup_needed"):
            self._begin_setup()

    def _begin_setup(self) -> None:
        """REQ-2221: give the host its setup values on a thread of its own, so a slow @on-start
        holds no pool lock; every call waits for it (:meth:`ready`)."""
        self._setup_done.clear()
        threading.Thread(
            target=self._run_setup, name=f"code-remote-setup-{self.source_id}", daemon=True
        ).start()

    def _run_setup(self) -> None:
        from provisa.codesource.services import ServiceRefused

        assert self._setup is not None
        try:
            try:
                values = self._setup()
            except (ServiceRefused, ValueError) as unread:
                self._setup_failure = f"its setup values could not be given: {unread}"
                return
            answer = self._exchange({"op": "setup", "values": values}, ON_START_TIMEOUT_S)
            if answer is None:
                self._setup_failure = (
                    f"its @on-start function did not finish within {ON_START_TIMEOUT_S:g}s"
                )
            elif answer.get("failed"):
                self._setup_failure = f"its @on-start function failed: {answer['failed']}"
        finally:
            self._setup_done.set()

    def ready(self) -> None:
        """Wait for the host's @on-start to finish; :class:`OnStartFailed`, naming it, when it
        failed. A host whose @on-start failed stays connected and fails each call this way until
        it restarts, which runs @on-start again."""
        with self.held() as worker:
            assert isinstance(worker, RemoteWorker)  # a remote host's is replaced by its own kind
            worker._wait_setup()

    def _wait_setup(self) -> None:
        self._setup_done.wait()
        if self._setup_failure is not None:
            raise OnStartFailed(self.source_id, self._setup_failure)

    def _open(self) -> Any:
        self._wait_setup()
        return super()._open()

    @_on_live_worker
    def health(self) -> dict[str, Any]:
        """The host's answer to a health call: ``{"status": ...}`` as its @health function gave
        it, or ``{"failed": why}``."""
        self._wait_setup()
        answer = self._exchange({"op": "health"}, HEALTH_TIMEOUT_S)
        if answer is None:
            return {"failed": f"its host {self.where} did not answer within {HEALTH_TIMEOUT_S:g}s"}
        return {k: v for k, v in answer.items() if k not in ("op", "id")}

    def _hello_of(self, conn: ssl.SSLSocket, timeout: float) -> dict:
        """The host's hello on ``conn``, checked: refused by name when it is not this source's."""
        conn.settimeout(timeout)
        try:
            hello = _read_frame(conn)
        except (TimeoutError, OSError):
            hello = None
        if hello is None or hello.get("op") != "hello":
            raise WorkerFailed(self.source_id, f"remote host {self.where} did not say it was ready")
        refused = refusal(hello, self.content_hash) or self._other_exports(hello)
        if refused is not None:
            try:
                conn.sendall(_frame({"op": "refused", "message": refused}))
            except OSError:
                pass  # the host has gone already: the refusal is still raised by name below
            raise WorkerFailed(self.source_id, f"remote host {self.where}: {refused}")
        conn.settimeout(None)
        return hello

    def _call_frame(self, *args: Any, **kwargs: Any) -> dict:
        """REQ-2100: every call to a host carries the operator's DuckDB bounds, which its front
        end applies (and keeps) before the call."""
        return {**super()._call_frame(*args, **kwargs), "duckdb": duckdb_bounds()}

    def _other_exports(self, hello: dict) -> str | None:
        if self._pinned_exports is None:
            return None
        offered = sorted(hello.get("exports") or [])
        if offered == self._pinned_exports:
            return None
        return (
            f"its host offers the exports {offered}, not the {self._pinned_exports} the "
            "source pinned"
        )

    def alive(self) -> bool:
        return self._ended is None and bool(self._lanes)

    def stop(self) -> None:
        self._end("the worker was stopped")
        for lane in self._lanes:
            lane.shut()

    def _said(self) -> str:
        return f" (remote host {self.where})"
