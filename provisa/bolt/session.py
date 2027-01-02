# Copyright (c) 2026 Kenneth Stott
# Canary: 83cf4f75-fddb-45f8-9149-cf1df7e86403
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Bolt session: state machine, auth, query execution, result buffering."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
import re
import time
from dataclasses import dataclass, field
from enum import Enum, auto
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import provisa.bolt.messages as msg
from provisa._encoders.token import role_names
from provisa.auth.access_watch import Unconfirmed
from provisa.auth.models import DIRECTORY_NOT_ASKED, DirectoryUnreachable, OwnerListsUnread
from provisa.auth.held_assignments import NoRoleHeld, may_act_cross_org
from provisa.auth.standing import ReachInForce
from provisa.auth.throttle import LockedOut
from provisa.bolt import answer, kept
from provisa.bolt.messages import notification
from provisa.bolt.packstream import pack_message, pack_records, unpack_fields
from provisa.bolt.websocket import BoltWriter
from provisa.compiler.directives import (
    NO_CACHE_HINT,
    cache_hint_for,
    extract_directives_from_cypher_comments,
)
from provisa.core import handed_failure, model_epochs, request_deadline
from provisa.otel_compat import get_tracer as _get_tracer
from provisa.otel_compat import in_request_span as _in_request_span
from provisa.security.rights import can_act_cross_org, capabilities_for_claims

from provisa.core.statement_warnings import warn
from provisa.cypher.counters import count_unknown_warning, relationship_unread_warning
from provisa.usage.delivery import Answer

if TYPE_CHECKING:
    from provisa._encoders.http_graphql import BoltAnswer, BoltBack, BoltGrants, BoltStop
    from provisa.auth.held_assignments import SignIn
    from provisa.auth.standing import Standing
    from provisa.core.statement_warnings import ServerWarning
    from provisa.pgwire._pipeline import PulledAudit

log = logging.getLogger(__name__)
_tracer = _get_tracer(__name__)

# The most records written at once, between two looks at the request's deadline while a PULL streams
# (REQ-1905).
_DEADLINE_CHECK_ROWS = 256

# The most rows of a kept read's answer taken at once: written to the client before more are.
_KEPT_ROWS = 1024

# How long a driver keeps a routing table: Neo4j's own default (dbms.routing_ttl, 300 seconds).
_ROUTING_TTL_SECONDS = 300

_BOLT_VERSION = "5.4"
_SERVER_AGENT = f"Neo4j/{_BOLT_VERSION} (Provisa)"


# Server→client hint: how long a client should wait for a server response before
# giving up. Federated reads (multi-source, cold Kafka/Iceberg) can be slow, so
# this is generous and configurable via PROVISA_BOLT_RECV_TIMEOUT (seconds).
def _recv_timeout() -> int:
    from provisa.core import settings_registry  # REQ-1913: the operator setting

    return settings_registry.value("bolt.recv_timeout")


# REQ-1393: Neo4j's own code for a rejected-because-throttled login, so a driver reports the
# lockout as a lockout rather than as one more wrong password.
_RATE_LIMIT_CODE = "Neo.ClientError.Security.AuthenticationRateLimit"
_ARGUMENT_ERROR = "Neo.ClientError.Statement.ArgumentError"
# A fault inside Provisa (not a statement the client got wrong): Neo4j's code for it, and a message
# that carries nothing of the server's internals -- those are in the server log.
_INTERNAL_ERROR = "Neo.DatabaseError.General.UnknownError"
#: A worker that cannot confirm the session's access now: a driver tries the statement again.
_UNAVAILABLE = "Neo.TransientError.General.DatabaseUnavailable"
#: The credential the session signed in with has ended: a driver with an auth manager renews it.
_TOKEN_EXPIRED = "Neo.ClientError.Security.TokenExpired"
#: REQ-1523: what the session was authorized for -- its environment -- is over; a driver signs in
#: again on a new connection, and is served what the rule serves it then.
_AUTHORIZATION_EXPIRED = "Neo.ClientError.Security.AuthorizationExpired"
_TERMINATED = "Neo.ClientError.Transaction.Terminated"
_RESULT_ENDED = (
    "the result ended when the roles, lists or attributes this session acts under changed; "
    "run the statement again"
)
_INTERNAL_ERROR_MESSAGE = "An internal error occurred; see the server log."


class _NoAddress(Exception):
    """The client named no address for the routing table, and the deployment has none set."""


def _address_in(routing: Any) -> str | None:
    """The address a driver's routing context says it connected to (``host:port``), or None."""
    address = routing.get("address") if isinstance(routing, dict) else None
    return address if isinstance(address, str) and address else None


def _configured_address() -> str:
    """The address the deployment says its Bolt listener is reached at."""
    from provisa.core import settings_registry

    hostname = settings_registry.resolve("server.hostname")
    if hostname.source == "default":
        raise _NoAddress(
            "No address to route to: the client sent none in its routing context, and "
            "server.hostname (PROVISA_HOSTNAME), the host clients reach this deployment at, is "
            "not set. Set it, or connect with bolt://, which asks for no routing table."
        )
    return f"{hostname.value}:{settings_registry.value('server.bolt_port')}"


def _scheme_of(meta: dict) -> str:
    """The credential presentation the driver declared in HELLO/LOGON.

    Bolt drivers send ``scheme`` alongside the credential — ``basic`` for principal+password,
    ``bearer`` for a token. Neo4j's own default when the field is absent is ``basic``, and every
    driver that omits it is sending a username and password.
    """
    scheme = meta.get("scheme")
    return scheme.lower() if isinstance(scheme, str) and scheme else "basic"


def _bookmark() -> str:
    """A unit of work's bookmark (REQ-802): opaque and new each time. A write is applied as it
    runs and a transaction is a no-op (REQ-883), so a bookmark a client passes back with BEGIN or
    RUN is always already met and is accepted without a wait."""
    import uuid

    return f"provisa:{uuid.uuid4().hex}"


def _is_home(db: Any) -> bool:
    """Whether a RUN's ``db`` is the home database, which names no role (REQ-807)."""
    return not db or db in ("system", "provisa", "neo4j")


def _selectable(app_state: Any, holds: "SignIn") -> "SignIn | None":
    """``holds`` with the roles that exist as compiled contexts alone; None when none does."""
    named = [r for r in holds.may_name if r in app_state.contexts]
    return dataclasses.replace(holds, may_name=named) if named else None


class State(Enum):
    NEGOTIATION = auto()
    AUTHENTICATION = auto()
    READY = auto()
    STREAMING = auto()
    TX_READY = auto()
    TX_STREAMING = auto()
    FAILED = auto()
    DEFUNCT = auto()


@dataclass
class _KeptAnswer:
    """An answer the compiled adapter reads and writes as its rows are pulled (REQ-2404)."""

    answer: "BoltAnswer"
    #: Ends the read of it, from another thread.
    stop: "BoltStop"
    facts: kept.Facts
    #: Whether it is one of those its pool lets wait for their clients (``kept.Facts.half_read``).
    waits: bool = False

    def wait(self) -> bool:
        """Whether it may keep its connection while its client takes its rows."""
        if self.facts.small:
            return False
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            self.waits = self.facts.half_read.acquire(blocking=False)
        return self.waits

    def let_go(self) -> None:
        """It keeps no connection any more: another answer may."""
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            if self.waits:
                self.waits = False
                self.facts.half_read.release()


@dataclass
class _OpenResult:
    """A result of an explicit transaction that a later RUN of it set aside before all its records
    were pulled: its client pulls the rest by its qid (Bolt 4+). Each part is what :class:`_SignIn`
    names so."""

    columns: list[str]
    rows: list[list[Any]] | answer.Records
    redirect: dict | None
    offset: int
    deadline: request_deadline.Deadline | None
    stats: dict[str, Any]
    given: int = 0
    kept: _KeptAnswer | None = None
    owed: "PulledAudit | None" = None
    sending: "Answer | None" = None
    cut: "list[ServerWarning]" = field(default_factory=list)


_OF_A_RESULT = tuple(f.name for f in dataclasses.fields(_OpenResult))


@dataclass
class _SignIn:
    """Everything a connection holds for the person signed in on it: who they are, what they may
    act as and where, and what they have open. It is replaced whole when they leave and before
    anyone else is let in (:meth:`BoltSession._forget_sign_in`), so nothing here is ever read for
    the next person on the connection. What a RUN keeps between messages belongs here."""

    user_id: str | None = None
    # REQ-1266: the org this session's queries route to. Resolved once, lazily, at the first RUN
    # (auth identity is settled by then) and bound around execution via current_org. None → the
    # default-org runtime (single-org deployments).
    org_id: str | None = None
    # REQ-1503, REQ-1596: the environment of that org its queries are served by, resolved with it
    # by HTTP's rule for a request naming none (provisa.api.env_routing.serve_session_env).
    env: str | None = None
    org_resolved: bool = False
    # REQ-1235: the org the presented credential was issued for (a personal access token's),
    # or None for a credential that names no org. It is the only org such a credential opens.
    credential_org: str | None = None
    # The validated identity of a secured session (None unsecured): the principal its RUNs
    # bind attributes and derived roles for (REQ-1382, REQ-2057).
    identity: Any = None
    # REQ-2404: what a secured session signed in under, held against the control plane and the
    # credential's own end before each RUN (None unsecured), and the roles it held that it has
    # since lost: naming one of those is no probe for a role.
    standing: "Standing | None" = None
    lost: frozenset[str] = frozenset()
    # All role_ids the authenticated user holds; each surfaces as a "provisa_<role>" database.
    roles: list[str] = field(default_factory=list)
    # Every role held, one that is no database too: what acting as all of them is counted over
    # (REQ-1528).
    held: tuple[str, ...] = ()
    # REQ-1235, REQ-802: signed in to a multi-tenant deployment, whose roles are held org by
    # org: they are read once the session's org is known (_read_org_roles), by its first RUN.
    roles_unread: bool = False
    # What the home database acts as (REQ-2155): the comma-separated set of every held role,
    # acting as their union; a personal access token's first live scope (REQ-1263).
    default_role: str | None = None
    # Active role for the current tx/run, chosen via the Bolt `db` field. Defaults to roles[0].
    role_id: str | None = None
    # db selected by the most recent BEGIN (explicit-tx path).
    tx_db: str | None = None
    # Buffered result from last RUN: list of column-ordered value lists, or its records as they
    # are sent (REQ-2404)
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] | answer.Records = field(default_factory=list)
    # REQ-1194/REQ-1195: a materialize handle when the last RUN redirected to a sink instead of
    # buffering rows. Surfaced in the trailing PULL SUCCESS metadata — Bolt's side-channel.
    redirect: dict | None = None
    # REQ-670, REQ-2176: what the last RUN wrote, as the trailing summary's ``stats`` (only
    # the counters that are not zero; empty when it changed nothing or a count is unknown).
    stats: dict[str, Any] = field(default_factory=dict)
    # REQ-1905: the request deadline of the RUN in flight — Bolt's own request timeout, ONE
    # for the request: opened when RUN starts executing, held while its records are pulled,
    # ended with the last PULL/DISCARD, a RESET or a failure.
    deadline: request_deadline.Deadline | None = None
    offset: int = 0
    # The records its client was given of it: those a DISCARD passed over are none.
    given: int = 0
    # REQ-2404: the answer, where a kept read gives it; ``rows`` holds none then.
    kept: _KeptAnswer | None = None
    # REQ-074: its audit record, which says how many records its client was given: written once
    # the result ends. None of a kept read's, which records it itself.
    owed: "PulledAudit | None" = None
    # REQ-1174: the records it is sent in, which the RUN's audit records are held for. None of a
    # kept read's, whose record says its own bytes.
    sending: "Answer | None" = None
    # REQ-1949: what the answer says of its row limit, said to a client that read it to its end.
    cut: "list[ServerWarning]" = field(default_factory=list)
    # REQ-2404: the databases this sign-in may read kept reads of, and the number of the model
    # (``model_epochs.current``) they were resolved under.
    grants: "BoltGrants | None" = None
    granted_under: int = 0
    # An explicit transaction's results, each named by the qid its RUN's SUCCESS gave: the one
    # buffered above while open (qid), and those a later RUN set aside unpulled (set_aside).
    # A driver holds several and pulls each by its qid; qids count from 0 at each BEGIN.
    qid: int | None = None
    last_qid: int | None = None  # the transaction's last RUN's: what qid -1 names
    next_qid: int = 0
    set_aside: dict[int, _OpenResult] = field(default_factory=dict)
    # REQ-2404: the qids of those that ended when the roles held or the reach acted under changed:
    # refused by name. ``results_ended``: that is how what was open ended, and no RUN since has
    # opened another.
    ended: set[int] = field(default_factory=set)
    results_ended: bool = False
    # REQ-2219: the lists and attributes the principal acted under when last looked at, and every
    # role a RUN has acted as, a derived one included, whose lists those are.
    reach: ReachInForce = field(default_factory=ReachInForce)
    acted_as: set[str] = field(default_factory=set)


class BoltSession:
    def __init__(self, writer: BoltWriter, bolt_version: tuple[int, int]) -> None:
        # The connection's own, whoever is signed in on it; everything else is the sign-in's.
        self.writer = writer
        self.bolt_version = bolt_version
        # The address the client connected to, as its HELLO's routing context names it (a driver
        # on neo4j:// sends one, on bolt:// none).
        self.client_address: str | None = None
        self.state = State.AUTHENTICATION
        self._sign_in = _SignIn()

    def _forget_sign_in(self) -> None:
        """Nobody is signed in: every request of the one who was ends, and all that was held for
        them goes with them. Run by LOGOFF, and by a HELLO or LOGON before it reads a credential,
        so a sign-in starts from nothing whether or not a LOGOFF came first (REQ-1235)."""
        self._end_all_requests()
        self._sign_in = _SignIn()
        self.state = State.AUTHENTICATION

    # ── Response helpers ───────────────────────────────────────────────────────

    def _send(self, data: bytes, *, meter: bool = True) -> int:
        """Write one framed Bolt message. Returns bytes put on the wire.

        ``meter=False`` skips the per-call ``report()`` (REQ-1885): a caller that writes many
        messages in a tight loop (row streaming) accumulates the returned byte counts itself and
        reports the batch total once, instead of taking the egress-meter lock per message.
        """
        from provisa.bolt.framing import write_message
        from provisa.core.egress import report

        # REQ-1885: DEBUG, and gated, so a normal successful send costs nothing at production log
        # levels.
        if log.isEnabledFor(logging.DEBUG):
            log.debug("[BOLT] send tag=0x%02X len=%d", data[1] if len(data) >= 2 else 0, len(data))
        n = write_message(self.writer, data)
        if meter:
            # REQ-1452/REQ-1455: metered here rather than at the socket because this is the one
            # seam both Bolt transports (raw TCP and the WebSocket surface) pass through, so
            # neither can be counted twice or missed. Pre-auth messages report no org and are
            # dropped by the meter.
            report(self._sign_in.org_id, n)
        return n

    def send_success(self, meta: dict | None = None) -> None:
        self._send(pack_message(msg.SUCCESS, meta or {}, version=self.bolt_version))

    def send_failure(self, code: str, message: str) -> None:
        # REQ-2087, REQ-2152: every FAILURE's text as a client is told it on any transport --
        # redacted with the bare marker, in the model's names of the session's org.
        from provisa.api.engine_error_names import client_text

        said = client_text(message, self._sign_in.org_id)
        self._send(pack_message(msg.FAILURE, {"code": code, "message": said}))
        self.state = State.FAILED
        self._end_all_requests()

    @staticmethod
    def _settle(
        result: "_SignIn | _OpenResult", *, status: int = 200, to_the_end: bool = False
    ) -> None:
        """``result`` gives no more records: its audit record says how many it gave (REQ-074), and
        a kept read of it that is still open is let go."""
        owed, result.owed = result.owed, None
        if owed is not None:
            owed.done(status, result.given, to_the_end=to_the_end)
        sending, result.sending = result.sending, None
        if sending is not None:
            sending.done()
        open_read, result.kept = result.kept, None
        if open_read is not None:
            open_read.answer.close()
            open_read.let_go()

    def _end_request(self) -> None:
        self._settle(self._sign_in)
        self._sign_in.cut = []
        deadline, self._sign_in.deadline = self._sign_in.deadline, None
        if deadline is not None:
            deadline.stop()
        self._sign_in.qid = None

    def _end_all_requests(self) -> None:
        """The buffered result's request and every one set aside in the transaction end."""
        self._end_request()
        self._sign_in.last_qid = None
        set_aside, self._sign_in.set_aside = self._sign_in.set_aside, {}
        for result in set_aside.values():
            self._settle(result)
            if result.deadline is not None:
                result.deadline.stop()

    def _set_current_aside(self) -> None:
        """The open result of the transaction stays pullable by its qid while another is current."""
        assert self._sign_in.qid is not None
        self._sign_in.set_aside[self._sign_in.qid] = _OpenResult(
            **{name: getattr(self._sign_in, name) for name in _OF_A_RESULT}
        )
        self._sign_in.deadline = self._sign_in.kept = self._sign_in.owed = None
        self._sign_in.sending = None
        self._sign_in.cut = []
        self._sign_in.qid = None

    def _make_way(self) -> None:
        """Another RUN is about to be answered. The open result of a transaction stays pullable by
        its qid; one of an auto-commit RUN that was never drained ends."""
        if self._sign_in.qid is None:
            self._end_request()
        else:
            self._set_current_aside()
        for result in self._sign_in.set_aside.values():
            if result.kept is not None:
                self._read_whole(result.kept, result.deadline)

    @staticmethod
    def _read_whole(open_read: _KeptAnswer, deadline: request_deadline.Deadline | None) -> None:
        """Read what is left of an open answer, to be pulled later: it gives its connection back,
        for the next RUN may want the only one its source has (REQ-2404)."""
        assert deadline is not None  # held until its last record is pulled
        with contextlib.suppress(TimeoutError):  # its own, which a PULL of it is told
            with (
                request_deadline.bound(deadline),
                request_deadline.cancel_on_deadline(open_read.stop.cancel),
            ):
                open_read.answer.read_whole()
        open_read.let_go()

    def _select_result(self, meta: dict) -> bool:
        """Make the result a PULL or DISCARD names by its qid the buffered one. -1, or none, is
        the last RUN's. A qid naming no open result of the transaction is refused."""
        qid = meta.get("qid", -1)
        if qid == -1:
            if self._sign_in.last_qid is None:  # an auto-commit RUN's: the one buffered
                return True
            qid = self._sign_in.last_qid
        if qid in self._sign_in.ended:
            self.send_failure(_TERMINATED, _RESULT_ENDED)
            return False
        if qid == self._sign_in.qid:
            return True
        if qid not in self._sign_in.set_aside:
            self.send_failure("Neo.ClientError.Request.Invalid", f"No open result has qid {qid}")
            return False
        if self._sign_in.qid is not None:
            self._set_current_aside()
        result = self._sign_in.set_aside.pop(qid)
        for name in _OF_A_RESULT:
            setattr(self._sign_in, name, getattr(result, name))
        self._sign_in.qid = qid
        return True

    def _result_done(self) -> None:
        """The buffered result has sent its last record: its request ends, and the transaction
        streams on while a result set aside is still open."""
        self._settle(self._sign_in, to_the_end=True)
        self._end_request()
        if self.state == State.TX_STREAMING:
            self.state = State.TX_STREAMING if self._sign_in.set_aside else State.TX_READY
        else:
            self.state = State.READY

    def _fail_timed_out(self, deadline: request_deadline.Deadline) -> None:
        """REQ-1905: the request outran Bolt's request timeout — a FAILURE naming the transport
        and the setting, and nothing more of its result."""
        self._settle(self._sign_in, status=500)
        self._sign_in.rows = []
        self._sign_in.offset = 0
        self.send_failure(
            "Neo.ClientError.Transaction.TransactionTimedOut", str(deadline.expired_error())
        )

    def send_ignored(self) -> None:
        self._send(pack_message(msg.IGNORED))

    def send_records(
        self, rows: list[list[Any]] | answer.Records, start: int, count: int
    ) -> tuple[int, int]:
        """Write at most ``count`` of ``rows`` from the one at ``start``, each a RECORD in the form
        of the connection's Bolt version. Returns how many, and their bytes on the wire, which the
        caller reports to the egress meter. A row that cannot be written ends them before it, and
        raises when it is the first."""
        if isinstance(rows, answer.Records):
            data, sent = rows.packed(start, count)
        else:
            data, sent = pack_records(rows, start, count, self.bolt_version)
        if log.isEnabledFor(logging.DEBUG):
            log.debug("[BOLT] send records=%d len=%d", sent, len(data))
        self.writer.write(data)
        return sent, len(data)

    # ── Auth ───────────────────────────────────────────────────────────────────

    def _assert_peer_binding(self, principal: str) -> None:  # REQ-1228
        """Bind the TLS client certificate to the principal HELLO/LOGON declares, when configured.

        The certificate is on the asyncio transport underneath the writer. A plaintext or WebSocket
        connection exposes no ``ssl_object``, and the check is then a no-op — mTLS is only wired
        onto the listener when a CA is configured, so there is nothing to bind against.
        """
        from provisa.security.mtls import assert_principal_binding, resolve_client_auth

        auth = resolve_client_auth(
            "PROVISA_BOLT_CLIENT_CA",
            "PROVISA_BOLT_MTLS_MODE",
            "PROVISA_BOLT_MTLS_BIND_PRINCIPAL",
        )
        if auth is None or not auth.bind_principal:
            return
        get_extra_info = getattr(self.writer, "get_extra_info", None)
        ssl_object = get_extra_info("ssl_object") if get_extra_info is not None else None
        peer_cert = ssl_object.getpeercert() if ssl_object is not None else None
        assert_principal_binding(auth, peer_cert, principal)

    async def _resolve_user(
        self, scheme: str, principal: str, credentials: str
    ) -> tuple[str, list[str]] | None:
        """Authenticate on the platform plane (REQ-1266/REQ-1327): the session's org is not known
        until its first RUN names a database, so the credential and the selectable roles are read
        with the deployment org bound, as HTTP's AuthMiddleware reads them."""
        from provisa.api.app import state as app_state
        from provisa.core.request_context import reset_current_org, set_current_org

        token = set_current_org(app_state.org_id)
        try:
            return await self._resolve_platform_user(scheme, principal, credentials)
        finally:
            reset_current_org(token)

    async def _resolve_platform_user(
        self, scheme: str, principal: str, credentials: str
    ) -> tuple[str, list[str]] | None:
        """Return (user_id, role_ids) on success, None on failure (REQ-124, REQ-1263).

        The role set becomes the user's selectable databases (provisa_<role>). Selecting
        a role narrows to that role's domain rights; the user can never exceed this set.

        Bolt used to authenticate under the ``simple`` provider alone and refuse every other
        deployment outright. The credential now goes to whichever provider is configured, chosen
        by the ``scheme`` the driver declared — ``basic`` presents principal+credentials, ``bearer``
        presents a token, and a personal access token is just a bearer credential like any other.
        """
        # An import failure is a server fault, not an auth failure — propagate it.
        from provisa.api.app import state as app_state

        if app_state.auth_config is None:
            from provisa.auth import sign_in_turned_on

            # REQ-120: another worker's setup may have turned it on.
            sign_in_turned_on.confirm_off(app_state)
        if app_state.auth_config is None:
            if getattr(app_state, "auth_middleware_active", False):
                # A real provider is active but its config is absent — misconfiguration.
                # Fail closed: never silently degrade a secured server to no-auth.
                raise RuntimeError("bolt auth_config not configured")
            # Explicit unsecured mode (provider: none / no auth section) — treat as no-auth.
            provider = "none"
        else:
            provider = app_state.auth_config["provider"]
        from provisa.security.meta_role import is_meta_role_id

        # A meta-role is made from roles a session names, never selected by its own id.
        all_roles = [r for r in app_state.contexts if not is_meta_role_id(r)]

        if provider == "none" or not getattr(app_state, "auth_middleware_active", False):
            # No auth — every role is available; default to principal if it names a real role,
            # or a set of roles: unsecured, the set acts as its meta-role, resolved once the
            # session's org is bound (_meta_role), as X-Provisa-Role is on HTTP (REQ-1952).
            ordered = (
                [principal, *[r for r in all_roles if r != principal]]
                if principal and (principal in app_state.contexts or "," in principal)
                else all_roles
            )
            self._sign_in.identity = None
            if not ordered:
                return None
            self._sign_in.default_role = ordered[0]
            return principal or "anonymous", ordered

        from provisa.auth import standing
        from provisa.auth.held_assignments import default_request

        # REQ-2404: before anything of the credential is read.
        began = standing.begin(app_state)
        identity = await self._authenticate(app_state, scheme, principal, credentials)
        if identity is None:
            return None
        began.presented(identity)
        if getattr(app_state, "multitenancy", False):
            self._sign_in.credential_org = identity.active_org_id
            self._sign_in.identity = identity
            self._sign_in.standing = began
            self._sign_in.roles_unread = True
            return identity.user_id, []
        from provisa.api.env_routing import serve_session_env
        from provisa.core.request_context import serving

        # REQ-1503, REQ-1596, REQ-1602: the deployment's one org is known now, and so is the
        # environment the session is served by: the roles are read there, as HTTP reads them.
        # One that cannot serve it refuses the sign-in (EnvironmentRefused).
        env = self._sign_in.env = await serve_session_env(app_state, app_state.org_id, identity)
        with serving(app_state.org_id, env):
            holds = await self._holds_in(
                app_state, began, identity, identity.active_org_id or app_state.org_id, env
            )
            if holds is None:
                return None
            roles = holds.may_name
            self._sign_in.default_role = default_request(app_state, identity, roles[0], roles)
            self._sign_in.held = holds.held
        self._sign_in.credential_org = identity.active_org_id
        self._sign_in.identity = identity
        self._sign_in.standing = began
        return identity.user_id, roles

    @staticmethod
    async def _authenticate(app_state, scheme: str, principal: str, credentials: str):
        """Validate the presented credential against the configured provider, or None.

        ``scheme`` names the presentation, so it selects the validator rather than being trusted:
        a provider that accepts no such presentation refuses the connection instead of having the
        credential retried against a different validator, which would turn one rejection into a
        second guess.
        """
        import base64

        import jwt

        from provisa.auth.models import validator_for_scheme
        from provisa.auth.throttle import throttled
        from provisa.auth.wiring import build_auth_provider

        auth_provider = build_auth_provider(
            app_state.auth_config, admin_pool=getattr(app_state, "admin_db", None)
        )
        validator = validator_for_scheme(auth_provider, scheme)
        if validator is None:
            return None
        if scheme == "basic":
            token = base64.b64encode(f"{principal}:{credentials}".encode()).decode()
        else:
            token = credentials
        try:
            # REQ-1393: counted against the same subject HTTP and pgwire count against, so an
            # account cannot be guessed at by moving between protocols. LockedOut is a
            # PermissionError, so it propagates rather than reading as one more bad password.
            return await throttled(
                validator, token, principal=principal if scheme == "basic" else None
            )
        except (ValueError, jwt.PyJWTError):
            return None

    def _signed_in(self, resolved: tuple[str, list[str]]) -> None:
        self._sign_in.user_id, self._sign_in.roles = resolved
        self._sign_in.role_id = None if self._sign_in.roles_unread else self._sign_in.roles[0]
        self.state = State.READY

    async def _read_org_roles(self, app_state: Any) -> None:
        """The roles the session's principal holds in the org it resolved, read there (REQ-1235,
        REQ-802): what it holds in another org, the deployment's own included, is not held here.
        One that holds none is refused by name (:class:`NoRoleHeld`)."""
        from provisa.auth.held_assignments import default_request
        from provisa.core.request_context import reset_serving, set_serving

        org_id = self._bound_org()
        standing = self._sign_in.standing
        assert standing is not None  # a secured sign-in's, taken before its credential was read
        # REQ-1602: read in the environment the session is served by, where its members'
        # assignments and the roles' compiled contexts are.
        token = set_serving(*self._serving())
        try:
            holds = await self._holds_in(
                app_state, standing, self._sign_in.identity, org_id, self._served_env()
            )
            if holds is None:
                raise NoRoleHeld(self._sign_in.identity.user_id)
            roles = holds.may_name
            self._sign_in.default_role = default_request(
                app_state, self._sign_in.identity, roles[0], roles
            )
        finally:
            reset_serving(token)
        self._sign_in.roles = roles
        self._sign_in.held = holds.held
        self._sign_in.role_id = roles[0]
        self._sign_in.roles_unread = False

    @classmethod
    async def _holds_in(
        cls, app_state: Any, standing: "Standing", identity: Any, org_id: str, env: str
    ) -> "SignIn | None":
        """:meth:`_holds` in ``org_id``, read in ``env`` of it, whose access stamp ``standing``
        takes first (REQ-2404, REQ-1602)."""
        standing.in_org(org_id, env)
        holds = await cls._holds(app_state, identity, org_id)
        if holds is not None:
            standing.until(holds)
        return holds

    @staticmethod
    async def _holds(app_state, identity, org_id: str | None = None) -> "SignIn | None":
        """What this identity holds, and may name: the roles it may select, mapped role first
        (REQ-273, REQ-551). None when there is none.

        The server derives them from the validated identity — the claim-mapped role plus its
        assignments, or a personal access token's scopes its owner still holds, as every transport
        reads them (provisa.auth.held_assignments.sign_in) — and keeps only those that exist
        as compiled contexts. A role the identity does not hold is not
        selectable, whatever database the client names. ``org_id`` is the org they are read in;
        unnamed, the credential's own.
        """
        from provisa.auth.held_assignments import sign_in

        if not app_state.auth_config.get("default_role"):
            # No admin default: an identity matching no mapping rule is refused, not escalated.
            raise RuntimeError("bolt auth requires auth.default_role to be configured")
        try:
            holds = await sign_in(
                app_state, identity, identity.active_org_id if org_id is None else org_id
            )
        except NoRoleHeld:
            # REQ-120, REQ-802: refused by name, as every wire sign-in refuses it (handle_hello).
            raise
        except PermissionError:
            # REQ-1263: a personal access token none of whose scopes its owner still holds.
            return None
        return _selectable(app_state, holds)

    async def may_pull(self) -> bool:
        """Hold the sign-in, and the reach it acts under, before a PULL of an open result, whose
        rows were read as they were when it was run (REQ-2404, REQ-2219). False when the client has
        its answer: the result ended, or the session did."""
        if self.state not in (State.STREAMING, State.TX_STREAMING):
            return True  # there is no result to read: handle_pull says so
        if not await self._admitted(statement=False):
            return False
        self._hold_to_reach()
        if self._sign_in.results_ended:
            self.send_failure(_TERMINATED, _RESULT_ENDED)
            return False
        return True

    def _hold_to_reach(self, *acting: str) -> None:
        """End the open results once a list the principal acts under, or an attribute of theirs, is
        another (REQ-2219, REQ-1382); ``acting``: the role about to be acted as. The session's org
        is resolved."""
        from provisa.api.app import state as app_state
        from provisa.core.request_context import serving
        from provisa.security.meta_role import members_of

        signed_in = self._sign_in
        if signed_in.identity is None:
            return  # unsecured: there is no person to hold a list or an attribute
        for role_id in acting:
            signed_in.acted_as.update(members_of(role_id))
        with serving(*self._serving()):
            if signed_in.reach.moved(
                app_state, signed_in.identity, sorted({*signed_in.roles, *signed_in.acted_as})
            ):
                self._end_open_results()

    async def _admitted(self, *, statement: bool = True) -> bool:
        """Hold what the session signed in under against the control plane's access stamps, in
        memory, before a RUN or a PULL (REQ-2404). One that moved resolves the sign-in again: the
        session goes on with the roles it holds now, or ends. False when the client has its answer.
        ``statement``: it is a RUN, which its environment admits too (REQ-1523)."""
        standing = self._sign_in.standing
        if standing is None:
            return True
        from provisa.auth.standing import EnvironmentEnded, SignInEnded, SignInExpired

        try:
            # REQ-1905: a control plane slow to answer holds the session no longer than a request.
            with request_deadline.request("bolt"):
                if not standing.holds():
                    await self._sign_in_again()
                if statement:
                    await self._admit_in_env()
        except (Unconfirmed, TimeoutError):
            self.send_failure(_UNAVAILABLE, str(Unconfirmed()))
            return False
        except SignInExpired as expired:
            self._end_session(_TOKEN_EXPIRED, str(expired))
            return False
        except EnvironmentEnded as ended:
            self._end_session(_AUTHORIZATION_EXPIRED, str(ended))
            return False
        except SignInEnded:
            self._sign_out()
            return False
        return True

    async def _admit_in_env(self) -> None:
        """Admit the RUN in the environment the session is served by, as HTTP admits a request
        (REQ-1523, REQ-1600): refused once it is deleted or has expired, its idle expiry renewed.
        prod is neither deleted nor expires, and a session that has opened no org yet is served
        none: neither reads anything."""
        from provisa.api.app import state as app_state
        from provisa.auth import standing
        from provisa.core.environments import PROD
        from provisa.core.request_context import reset_serving, set_serving

        signed_in = self._sign_in
        if not signed_in.org_resolved or self._served_env() == PROD:
            return
        assert signed_in.standing is not None  # checked by _admitted
        org_id, env = self._serving()
        token = set_serving(org_id, env)
        try:
            await standing.admit_statement(app_state, signed_in.standing, org_id, env)
        finally:
            reset_serving(token)

    async def _sign_in_again(self) -> None:
        from provisa.api.app import state as app_state
        from provisa.auth import standing
        from provisa.auth.held_assignments import default_request
        from provisa.core.environments import PROD
        from provisa.core.request_context import reset_serving, set_serving

        signed_in = self._sign_in
        # Where the sign-in read them: the credential with the deployment's own org bound
        # (_resolve_user), the roles in the org it opened, or none before it has opened one.
        roles_in, bound = signed_in.identity.active_org_id or app_state.org_id, app_state.org_id
        if getattr(app_state, "multitenancy", False):
            roles_in = bound = None if signed_in.roles_unread else self._bound_org()
        # REQ-1602: roles read are read in the environment the session is served by; none read,
        # none is bound.
        env = PROD if roles_in is None else self._served_env()
        # REQ-1523, REQ-1596: the environment it is served, once it is served one -- a single-tenant
        # session from its HELLO, in the deployment's one org, before its first RUN resolves it.
        served_in = signed_in.org_id if signed_in.org_resolved else None
        if served_in is None and signed_in.env is not None:
            served_in = app_state.org_id
        # The session's own org and environment; before it has opened an org, none is bound.
        token = None if bound is None else set_serving(bound, env)
        try:
            now = await standing.again(
                app_state,
                signed_in.identity,
                org_id=served_in,
                roles_in=roles_in,
                transport="bolt",
                env=signed_in.env,
            )
        finally:
            if token is not None:
                reset_serving(token)
        if now.sign_in is not None:
            assert bound is not None  # the roles were read in an org
            token = set_serving(bound, env)
            try:
                holds = _selectable(app_state, now.sign_in)
                if holds is None:
                    raise standing.SignInEnded
                roles = holds.may_name
                default = default_request(app_state, now.identity, roles[0], roles)
            finally:
                reset_serving(token)
            # A role granted since reads nothing the open results were read as; one taken away does.
            if set(signed_in.roles) - set(roles):
                self._end_open_results()
            signed_in.lost = (signed_in.lost | set(signed_in.roles)) - set(roles)
            signed_in.roles = roles
            signed_in.held = holds.held
            signed_in.role_id = roles[0]
            signed_in.default_role = default
        signed_in.identity = now.identity
        signed_in.standing = now.standing
        signed_in.grants = None  # what it may read is resolved again (REQ-2404)

    def _end_open_results(self) -> None:
        """The results still open were read under roles, lists and attributes the session no longer
        acts under: each ends, and a message naming one is told so (REQ-2404)."""
        signed_in = self._sign_in
        signed_in.grants = None
        signed_in.results_ended = True
        signed_in.ended.update(signed_in.set_aside)
        if signed_in.qid is not None:
            signed_in.ended.add(signed_in.qid)
        self._end_all_requests()
        signed_in.rows, signed_in.offset = [], 0

    def _end_session(self, code: str, message: str) -> None:
        self.send_failure(code, message)
        self.state = State.DEFUNCT

    def _sign_out(self) -> None:
        """The sign-in stands no more: the session ends, the client told nothing of why."""
        from provisa.security import role_probe

        self._end_session("Neo.ClientError.Security.Forbidden", role_probe.NOT_PERMITTED)

    def _bound_org(self) -> str:
        """The org this session resolved (_ensure_org runs before any RUN reaches here)."""
        if self._sign_in.org_id is None:
            raise RuntimeError("bolt session has no org resolved; _ensure_org must run first")
        return self._sign_in.org_id

    def _served_env(self) -> str:
        """The environment this session is served by: resolved with its org (:meth:`_ensure_org`),
        or at sign-in on a single-tenant deployment, whose one org is known then."""
        if self._sign_in.env is None:
            raise RuntimeError("bolt session resolved no environment")
        return self._sign_in.env

    def _serving(self) -> tuple[str, str]:
        """The org and environment this session's work is served by (:meth:`_ensure_org`)."""
        return self._bound_org(), self._served_env()

    def _meta_role(self, app_state: Any, named: str) -> str:
        from provisa.core.request_context import reset_serving, set_serving
        from provisa.security.meta_role import resolve_requested_role

        token = set_serving(*self._serving())
        try:
            # REQ-2057: a derived role the session's identity holds is named like any role.
            identity = self._sign_in.identity
            if identity is None:
                # Unsecured: a declared derived role named in the set is held, taken at its word
                # as the HTTP middleware takes X-Provisa-Role's (REQ-1952, REQ-2057).
                from provisa.auth.derived_roles import declared_derived_roles, named_unsecured

                def named_derived() -> dict[str, str]:
                    return named_unsecured(role_names(named), declared_derived_roles(app_state))[1]

                return resolve_requested_role(
                    app_state, set(self._sign_in.roles), named, named_derived
                )
            from provisa.auth.derived_roles import principal_of

            return resolve_requested_role(
                app_state,
                set(self._sign_in.roles),
                named,
                lambda: principal_of(app_state, identity)[1],
            )
        finally:
            reset_serving(token)

    def _principal_scope(self, app_state: Any, role_id: str, named: str | None) -> Any:
        """REQ-1682/REQ-1382: what a row filter reads for the session's principal during a RUN, as
        on every transport. An unsecured session has no principal: nothing is bound. ``named``: the
        roles the RUN's database names, None for the home database, which names none (REQ-1528)."""
        import contextlib
        import copy

        if self._sign_in.identity is None:
            return contextlib.nullcontext()
        from provisa.auth.derived_roles import principal_scope
        from provisa.auth.held_assignments import settle_acting

        # A session's RUNs may each name another role: each is settled on its own copy.
        running = copy.copy(self._sign_in.identity)
        settle_acting(app_state, running, role_id, named, self._sign_in.held)
        return principal_scope(app_state, running, role_id)

    async def _probed(self, refused: Any, database_org: Any) -> None:  # REQ-2076
        """A role named that the session's principal does not hold: a security event. The session
        ends, and the client is told nothing about the role."""
        from provisa.api.env_routing import EnvironmentRefused
        from provisa.api.org_resolve import OrgResolutionError
        from provisa.auth.standing import EnvironmentEnded
        from provisa.security import role_probe

        if (
            refused.role in self._sign_in.lost
        ):  # held when it signed in: lost, not probed for (REQ-2404)
            self._sign_out()
            return
        try:
            await self._ensure_org(database_org)
        except (OrgResolutionError, EnvironmentRefused, EnvironmentEnded):
            pass  # no org could be bound: the event is still recorded, in the operator's log
        get_extra_info = getattr(self.writer, "get_extra_info", None)
        peer = get_extra_info("peername") if get_extra_info is not None else None
        await role_probe.record(
            role_probe.probe_of(
                self._sign_in.identity,
                refused,
                org_id=self._sign_in.org_id,
                transport="bolt",
                endpoint="RUN",
                client=None if not peer else str(peer[0]),
            )
        )
        self._sign_out()

    def _derived_held(self, app_state: Any) -> Callable[[str], bool]:
        """Whether a name is a derived role this session holds (REQ-2057), read in its bound org:
        signed in, one the identity's attributes give it; unsecured, any the org declares, taken at
        its word as X-Provisa-Role's are on HTTP (REQ-1952) -- what :meth:`_meta_role` resolves."""
        from provisa.auth.derived_roles import declared_derived_roles, named_unsecured
        from provisa.core.request_context import reset_serving, set_serving

        token = set_serving(*self._serving())
        try:
            identity = self._sign_in.identity
            if identity is None:
                declared = declared_derived_roles(app_state)
                return lambda name: bool(named_unsecured([name], declared)[1])
            from provisa.auth.derived_roles import principal_of

            held = principal_of(app_state, identity)[1]
            return lambda name: name in held
        finally:
            reset_serving(token)

    def _resolve_db(
        self, db: Any, derived_held: Callable[[str], bool] | None = None
    ) -> tuple[str, bool] | None:
        """Map a Bolt `db` value to (role_id, include_ops), or None if unauthorized.

        The db name encodes two axes:
          provisa_ops_<role> → role + ops/meta domains included
          provisa_<role>     → role + business domains only (ops/meta excluded)
        Empty / "system" / "provisa" / "neo4j" → default role, business view (REQ-807: neo4j names
        the home database as provisa does; a named alias, not a fallback).
        ``<role>`` may be a comma-separated set of held roles, which acts as their meta-role
        (security/meta_role.py; resolved once the session's org is bound). Every role must be in
        the user's set, or a derived role the session holds (``derived_held``, read once its org
        is bound; None before then: no derived role is known held); anything else → None.
        """
        from provisa.security.meta_role import RoleNotHeld, is_meta_role_id

        if not self._sign_in.roles:
            return None
        if _is_home(db):
            if self._sign_in.default_role is None:
                raise RuntimeError("bolt session holds roles but no home role was resolved")
            return self._sign_in.default_role, False
        for prefix, include_ops in (("provisa_ops_", True), ("provisa_", False)):
            if isinstance(db, str) and db.startswith(prefix):
                named = [r.strip() for r in db[len(prefix) :].split(",") if r.strip()]
                if any(is_meta_role_id(r) for r in named):
                    return None  # a meta-role is never named; the roles it is made of are
                unheld = [
                    r
                    for r in named
                    if r not in self._sign_in.roles
                    and not (derived_held is not None and derived_held(r))
                ]
                if named and unheld:
                    # REQ-2076: a role named that the caller does not hold, not an unknown name.
                    raise RoleNotHeld(unheld[0], set(self._sign_in.roles))
                if named:
                    return ",".join(named), include_ops
                return None
        return None

    # ── Message handlers ───────────────────────────────────────────────────────

    async def handle_hello(self, fields: list[Any]) -> None:
        self._forget_sign_in()
        from provisa.api.env_routing import EnvironmentRefused

        # Bolt 4.x: HELLO carries credentials; Bolt 5.x: HELLO has no credentials (LOGON follows)
        meta: dict = fields[0] if fields and isinstance(fields[0], dict) else {}
        self.client_address = _address_in(meta.get("routing"))
        major, _ = self.bolt_version
        if major < 5:
            # Auth inline with HELLO
            principal = meta.get("principal", "")
            credentials = meta.get("credentials", "")
            try:
                # REQ-1228: a mismatched client certificate is not a credential question, so it is
                # answered before the password is examined and without counting against the throttle.
                self._assert_peer_binding(principal)
            except PermissionError as exc:
                self.send_failure("Neo.ClientError.Security.Unauthorized", str(exc))
                return
            try:
                resolved = await self._resolve_user(_scheme_of(meta), principal, credentials)
            except LockedOut as locked:
                self.send_failure(_RATE_LIMIT_CODE, str(locked))
                return
            except (NoRoleHeld, OwnerListsUnread) as refused:
                self.send_failure("Neo.ClientError.Security.Unauthorized", str(refused))
                return
            except EnvironmentRefused as exc:
                self.send_failure("Neo.ClientError.Security.Forbidden", str(exc))
                return
            except Unconfirmed as exc:
                self.send_failure(_UNAVAILABLE, str(exc))
                return
            except DirectoryUnreachable:
                self.send_failure(_UNAVAILABLE, DIRECTORY_NOT_ASKED)  # REQ-2440
                return
            if resolved is None:
                self.send_failure(
                    "Neo.ClientError.Security.Unauthorized",
                    f"Invalid credentials for principal {principal!r}",
                )
                return
            self._signed_in(resolved)
        # Bolt 5.x: nobody is signed in until LOGON

        self.send_success(
            {
                "server": _SERVER_AGENT,
                "connection_id": "bolt-provisa-1",
                "hints": {"connection.recv_timeout_seconds": _recv_timeout()},
            }
        )

    async def handle_logon(self, fields: list[Any]) -> None:
        self._forget_sign_in()
        from provisa.api.env_routing import EnvironmentRefused

        meta: dict = fields[0] if fields and isinstance(fields[0], dict) else {}
        principal = meta.get("principal", "")
        credentials = meta.get("credentials", "")
        try:
            # REQ-1228: same certificate-to-principal binding HELLO applies on Bolt 4.x.
            self._assert_peer_binding(principal)
        except PermissionError as exc:
            self.send_failure("Neo.ClientError.Security.Unauthorized", str(exc))
            return
        try:
            resolved = await self._resolve_user(_scheme_of(meta), principal, credentials)
        except LockedOut as locked:
            self.send_failure(_RATE_LIMIT_CODE, str(locked))
            return
        except (NoRoleHeld, OwnerListsUnread) as refused:
            # REQ-120, REQ-802: a sign-in holding no role is told so by name, not "Invalid
            # credentials" -- its credential was valid.
            self.send_failure("Neo.ClientError.Security.Unauthorized", str(refused))
            return
        except EnvironmentRefused as exc:
            self.send_failure("Neo.ClientError.Security.Forbidden", str(exc))
            return
        except Unconfirmed as exc:
            self.send_failure(_UNAVAILABLE, str(exc))
            return
        except DirectoryUnreachable:
            self.send_failure(_UNAVAILABLE, DIRECTORY_NOT_ASKED)  # REQ-2440
            return
        if resolved is None:
            self.send_failure(
                "Neo.ClientError.Security.Unauthorized",
                f"Invalid credentials for principal {principal!r}",
            )
            return
        self._signed_in(resolved)
        self.send_success({})

    def handle_undecodable(self, tag: int | None, reason: str) -> None:
        """A message that could not be decoded fails the session like any other failure, so what
        follows is ignored until RESET. One whose tag is HELLO or LOGON was a sign-in: whoever was
        signed in no longer is, as for a sign-in that is refused (REQ-2404)."""
        if tag in (msg.HELLO, msg.LOGON):
            self._forget_sign_in()
        self.send_failure("Neo.ClientError.Request.Invalid", f"Decode error: {reason}")

    def handle_logoff(self) -> None:
        self._forget_sign_in()
        self.send_success({})

    def close(self) -> None:
        """The connection has ended (GOODBYE, the client gone, or the session defunct): a request
        whose records were never pulled ends with it — its deadline stops (REQ-1905)."""
        self._end_all_requests()

    def _graph_session(self, app_state: Any, *, writes: bool) -> Any:
        """REQ-2176: the principal's graph session, bound for one RUN -- ``writes``: the RUN may
        change it, so it is held exclusively -- the one its every other client runs in
        (provisa.api.graph_session), locked as HTTP locks it. An unsecured connection's is the
        anonymous principal's, as an unsecured page's is: there the principal a driver names only
        picks the role. A connection ending leaves it as it was."""
        from provisa.api import graph_session

        user_id, claims = (
            (graph_session.ANONYMOUS, [])
            if self._sign_in.identity is None
            else graph_session.principal(app_state, self._sign_in.identity)
        )
        return graph_session.session_for(app_state, user_id, claims, writes=writes)

    async def _created_databases(self, app_state: Any) -> set[str]:
        """The databases this session's principal created (provisa.bolt.databases), read in its
        graph session in the session's org."""
        from provisa.api import graph_session
        from provisa.bolt import databases
        from provisa.core.request_context import reset_serving, set_serving

        token = set_serving(*self._serving())
        try:
            async with self._graph_session(app_state, writes=False):
                bound = graph_session.bound()
                assert bound is not None
                return databases.created(bound.session)
        finally:
            reset_serving(token)

    def handle_reset(self) -> None:
        self._end_all_requests()
        # The transaction ends, and with it the database its BEGIN named.
        self._sign_in.tx_db = None
        self._sign_in.columns = []
        self._sign_in.rows = []
        self._sign_in.redirect = None
        self._sign_in.offset = 0
        if self.state != State.DEFUNCT:
            self.state = (
                State.READY
                if self._sign_in.role_id or self._sign_in.roles_unread
                else State.AUTHENTICATION
            )
        self.send_success({})

    def handle_begin(self, fields: list[Any]) -> None:
        if self.state == State.FAILED:
            self.send_ignored()
            return
        meta: dict = fields[0] if fields and isinstance(fields[0], dict) else {}
        self._sign_in.tx_db = meta.get("db")
        self._sign_in.next_qid = 0
        self._sign_in.last_qid = None
        self._sign_in.ended = set()
        self.state = State.TX_READY
        self.send_success({})

    def handle_commit(self) -> None:
        if self.state == State.FAILED:
            self.send_ignored()
            return
        self._sign_in.tx_db = None
        self._end_all_requests()
        self.state = State.READY
        self.send_success({"bookmark": _bookmark()})

    def handle_rollback(self) -> None:
        if self.state == State.FAILED:
            self.send_ignored()
            return
        self._sign_in.tx_db = None
        self._end_all_requests()
        self.state = State.READY
        self.send_success({})

    def _requested_org(self) -> str | None:  # REQ-1234
        """The org this connection's TLS SNI hostname named, or None.

        The SSLObject is under the writer's transport, the same place the client certificate is. A
        plaintext or WebSocket connection exposes none, and a driver that dialed an IP address sent
        no servername — both mean no org was requested, which is every connection on a single-org
        deployment.
        """
        from provisa.security.sni import indicated_host, org_from_host

        get_extra_info = getattr(self.writer, "get_extra_info", None)
        ssl_object = get_extra_info("ssl_object") if get_extra_info is not None else None
        return org_from_host(indicated_host(ssl_object))

    async def _member_orgs(self) -> list[str]:
        """The orgs this session's user belongs to (for SHOW DATABASES under multi-tenancy)."""
        from provisa.api.app import state as app_state
        from provisa.core.org_membership import bindable_memberships

        # Called only for an authenticated session on a multi-tenant deployment, which always has
        # a platform plane and a user.
        assert app_state.admin_db is not None and self._sign_in.user_id is not None
        async with app_state.admin_db.acquire() as conn:
            result = await conn.execute_core(bindable_memberships(self._sign_in.user_id))
            return sorted(dict(r._mapping)["org_id"] for r in result.fetchall())

    async def _ensure_org(self, database_org: str | None = None) -> None:
        """Resolve+build this session's org runtime once (REQ-1266).

        Bolt's org request is the hostname the driver dialed, carried in TLS SNI (REQ-1234) — the
        same string an HTTP client puts in ``Host``. It names an org without granting one: an org
        the principal is not a member of is refused below, so the org is still derived from
        membership (REQ-1235: an org nobody named is refused, a lone membership and a cross_org
        principal included -- no implied org). Runs on the event loop, so a plain set/reset around
        handle_run's execution binds it (no thread hop, unlike pgwire).

        REQ-1235: ``database_org`` is the org the database name names (``<org>.provisa_<role>``).
        A session is bound to one org: a later database naming another is refused."""
        from provisa.api.org_resolve import OrgResolutionError

        if self._sign_in.org_resolved:
            if database_org is not None and database_org != self._sign_in.org_id:
                raise OrgResolutionError(
                    f"this session is bound to org {self._sign_in.org_id!r}; "
                    f"open a new session for {database_org!r}"
                )
            return
        from provisa.api.app import state as app_state
        from provisa.api.env_routing import EnvironmentRefused, env_expiry, serve_session_env
        from provisa.api.org_resolve import org_named_by_host_or_database, resolve_session_org
        from provisa.auth.standing import EnvironmentEnded

        if not app_state.multitenancy:
            # A single-tenant deployment has one org, and nothing names it or opens another
            # (REQ-1235): there is no cross-org right to judge, so no holdings are read.
            can_act_any_org = False
        elif self._sign_in.identity is None:
            # Unsecured: the roles a driver names are taken at their word, as the HTTP middleware
            # takes X-Provisa-Role's (REQ-1952); there is no principal to read holdings for.
            can_act_any_org = can_act_cross_org(
                capabilities_for_claims(self._sign_in.roles, app_state.platform_roles)
            )
        else:
            # REQ-1337, REQ-802: the cross_org RIGHT of the roles the principal holds on the
            # platform plane -- never the role name, and never the session's selectable roles.
            can_act_any_org = await may_act_cross_org(app_state, self._sign_in.identity)
        org_id = await resolve_session_org(
            app_state,
            user_id=self._sign_in.user_id,
            can_act_any_org=can_act_any_org,
            requested_org=org_named_by_host_or_database(self._requested_org(), database_org),
            credential_org=self._sign_in.credential_org,
            named_by=(
                "use the database <org>.provisa_<role>, or connect over TLS to the org's own "
                "hostname (<org>.<domain>)"
            ),
        )
        # REQ-1503, REQ-1596: and the environment of it the session is served by. A single-tenant
        # session was served one at its HELLO and read its roles there: served another now, or
        # that one no more, it ends rather than act in this one as those roles (REQ-1523).
        chosen = self._sign_in.env
        try:
            env = await serve_session_env(app_state, org_id, self._sign_in.identity)
        except EnvironmentRefused as gone:
            if chosen is None:
                raise
            raise EnvironmentEnded(str(gone)) from gone
        if chosen is not None and env != chosen:
            raise EnvironmentEnded(
                f"this session was served environment {chosen!r}, and its principal is now "
                f"served {env!r}; sign in again"
            )
        if self._sign_in.standing is not None:
            # REQ-1523: its expiry, which no write announces: past it, the next RUN resolves the
            # environment again (_admitted).
            self._sign_in.standing.serves(await env_expiry(app_state.admin_db, org_id, env))
        self._sign_in.org_id, self._sign_in.env = org_id, env
        self._sign_in.org_resolved = True

    @_in_request_span(_tracer, "bolt.run", transport="bolt")  # REQ-1910
    async def handle_run(self, fields: list[Any]) -> None:
        if self.state != State.FAILED and not await self._admitted():
            return
        await self._run(fields, kept.Ran())

    @_in_request_span(_tracer, "bolt.run", transport="bolt")  # REQ-1910
    async def handle_packed_run(self, message: bytes, asked: "BoltBack | None" = None) -> None:
        """:meth:`handle_run` of a RUN as it was packed: answered from a kept read when it may be
        (REQ-2404), else read and run by Python. ``asked``: what became of it on the lent socket
        (:meth:`lend`), where no kept read answered it: none is asked again."""
        failure = None
        if self.state != State.FAILED:
            if not await self._admitted():
                return
            answered, failure = self._run_kept(message, asked)
            if answered:
                return
        ran = kept.observe(message)
        try:
            fields = unpack_fields(message[2:])
        except Exception as exc:
            log.warning("[BOLT] decode error: %s", exc)
            self.handle_undecodable(msg.RUN, str(exc))
            return
        if failure is None:
            await self._run(fields, ran)
            return
        from provisa.api.http_graphql import failure_of

        # As a compiled adapter hands any request over: the read that failed raises what it failed
        # with, and is not made again.
        with handed_failure.handed(failure[0], failure_of(failure)):
            await self._run(fields, ran)

    def _run_kept(
        self, message: bytes, asked: "BoltBack | None" = None
    ) -> tuple[bool, tuple[Any, ...] | None]:
        """Answer the RUN ``message`` from a read kept for a database Python resolved for this
        sign-in. Whether it did; and when its read failed, how. Nothing was said to the client of
        one it did not answer. ``asked``: as :meth:`handle_packed_run`."""
        signed_in = self._sign_in
        adapter = kept.adapter()
        if adapter is None:
            return False, None
        if signed_in.grants is None:
            log.debug("[BOLT] RUN is Python's: its sign-in's databases are to be resolved")
            return False, None
        if signed_in.granted_under != model_epochs.current():
            log.debug("[BOLT] RUN is Python's: the model moved since its databases were resolved")
            signed_in.grants = None
            return False, None
        # REQ-2219: what it was granted goes with a list or an attribute that moved.
        self._hold_to_reach()
        begins = signed_in.tx_db
        if signed_in.grants is None or not (begins is None or isinstance(begins, str)):
            return False, None
        if asked is not None:
            log.debug("[BOLT] RUN is Python's: %s", asked.why or "its read failed")
            return False, asked.failure
        from provisa._encoders.http_graphql import BoltStop

        self._make_way()
        started = time.monotonic()
        deadline = request_deadline.open_request("bolt")
        stop = BoltStop()
        try:
            with (
                request_deadline.bound(deadline),
                request_deadline.cancel_on_deadline(stop.cancel),
            ):
                answered, why, failure = signed_in.grants.run(
                    adapter,
                    message,
                    begins=begins,
                    major=self.bolt_version[0],
                    left_s=deadline.remaining(),
                    stop=stop,
                    register=self._registered_numbers,
                )
        except TimeoutError:
            deadline.stop()
            return False, (0, "deadline", "", "", [], None)
        except BaseException:
            deadline.stop()
            raise
        if answered is None:
            deadline.stop()
            log.debug("[BOLT] RUN is Python's: %s", why or "its read failed")
            return False, failure
        self._begin_kept(answered, stop, deadline, started)
        return True, None

    def _begin_kept(
        self,
        answered: "BoltAnswer",
        stop: "BoltStop",
        deadline: request_deadline.Deadline,
        started: float,
    ) -> None:
        """A kept read answers the RUN that came at ``started``: its client is told that it began."""
        facts: kept.Facts = answered.facts
        self._observe_kept(facts, answered.rows, started)
        self._sign_in.kept = open_read = _KeptAnswer(answered, stop, facts)
        if answered.rows is None and not open_read.wait():
            self._read_whole(open_read, deadline)  # its client may be long in taking its rows
        warned = [json.loads(said) for said in answered.warnings]
        self._opened(
            facts.fields, [], deadline, [notification(w["code"], w["message"]) for w in warned]
        )

    # ── The lent socket (REQ-2404) ─────────────────────────────────────────────

    def may_lend(self) -> bool:
        """Whether the next messages may be read and answered without Python
        (``rust/ops/http_graphql/src/lent.rs``): nothing is open, and the databases resolved for
        the sign-in are those of the model in force."""
        from provisa.core.environments import PROD

        signed_in = self._sign_in
        return (
            self.state in (State.READY, State.TX_READY)
            and signed_in.grants is not None
            and signed_in.granted_under == model_epochs.current()
            and signed_in.deadline is None
            and not (signed_in.set_aside or signed_in.ended or signed_in.results_ended)
            and (signed_in.tx_db is None or isinstance(signed_in.tx_db, str))
            and signed_in.role_id is not None
            and signed_in.org_resolved
            and self._served_env() == PROD
            and kept.adapter() is not None
        )

    async def lend(self, fd: int, unread: bytes) -> bytes:
        """Have the adapter answer what comes on the connection's socket ``fd``, what was read of
        it (``unread``) first, until a message is Python's. What of it is still to be read: the
        message, from its start, unless it was a RUN, which is answered here. Called where
        :meth:`may_lend` says so, on the connection's thread, whose loop waits meanwhile."""
        from provisa.api.otel_setup import records_runs
        from provisa.auth.standing import Terms
        from provisa.core.limits import request_timeout_for

        signed_in = self._sign_in
        # What is held here was so under the number the adapter looks at with each message.
        self._hold_to_reach()
        standing = signed_in.standing
        terms = Terms(None, None, None) if standing is None else standing.terms()
        adapter, grants = kept.adapter(), signed_in.grants
        if adapter is None or grants is None or terms is None:
            return unread
        back = grants.serve(
            adapter,
            fd,
            unread,
            org=self._bound_org(),
            under=signed_in.granted_under,
            access=terms.access,
            ends=min(
                (e for e in (terms.ends, signed_in.reach.ends) if e is not None), default=None
            ),
            asked_s=terms.asked_s,
            major=self.bolt_version[0],
            timeout_s=request_timeout_for("bolt"),
            traced=records_runs(),
            register=self._registered_numbers,
            in_tx=self.state == State.TX_READY,
            begins=signed_in.tx_db,
            next_qid=signed_in.next_qid,
            last_qid=signed_in.last_qid,
        )
        await self._take_back(back)
        return back.unread

    async def _take_back(self, back: "BoltBack") -> None:
        """The session goes on from where ``back`` says it stands."""
        signed_in = self._sign_in
        self.state = State.TX_READY if back.in_tx else State.READY
        signed_in.tx_db = back.begins
        signed_in.next_qid, signed_in.last_qid = back.next_qid, back.last_qid
        if back.unsent:
            self.writer.write(back.unsent)  # metered as it was written
        if back.run is not None:
            await self.handle_packed_run(back.run, back)
        elif back.answer is not None and not back.told:
            await self._begin_lent(back)
        elif back.answer is not None or back.failure is not None:
            deadline = request_deadline.open_request("bolt", spent=back.spent_s)
            signed_in.deadline, signed_in.qid = deadline, back.qid
            signed_in.columns, signed_in.rows = [], []
            signed_in.offset = signed_in.given = 0
            signed_in.redirect, signed_in.stats = None, {}
            self.state = State.TX_STREAMING if back.in_tx else State.STREAMING
            if back.answer is not None:
                assert back.stop is not None  # given with each answer
                facts: kept.Facts = back.answer.facts
                signed_in.columns = facts.fields
                signed_in.kept = _KeptAnswer(back.answer, back.stop, facts)
            else:
                assert back.failure is not None
                self._fail_read("PULL", deadline, back.failure)

    @_in_request_span(_tracer, "bolt.run", transport="bolt")  # REQ-1910
    async def _begin_lent(self, back: "BoltBack") -> None:
        """A RUN begun on the lent socket, whose client is not told so yet: whether it may wait for
        its client, and what it is told beside its columns, are said here."""
        assert back.answer is not None and back.stop is not None  # _take_back
        deadline = request_deadline.open_request("bolt", spent=back.spent_s)
        self._begin_kept(back.answer, back.stop, deadline, time.monotonic() - back.spent_s)

    def _observe_kept(self, facts: kept.Facts, rows: int | None, started: float) -> None:
        """The facts of a RUN answered from a kept read on its span, and its metrics."""
        from provisa.otel_compat import annotate_request, record_query

        annotate_request(**facts.annotations(self._sign_in.org_id, rows))
        record_query(
            transport="bolt",
            route=facts.route,
            engine=facts.engine,
            status_code=200,
            duration_ms=(time.monotonic() - started) * 1000,
        )

    def _registered_numbers(
        self, nodes: dict[str, tuple[str, dict]], edges: dict[str, tuple[str, dict]]
    ) -> tuple[dict[str, int], dict[str, int]]:
        """The numbers of nodes and relationships a kept read met first (REQ-394). Called on this
        thread, whose loop is running: the control plane is read on another's."""
        from provisa.api.app import state as app_state
        from provisa.core.connection_loop import run_on_own_thread
        from provisa.core.request_context import serving
        from provisa.gql.assembler import registered_numbers

        try:
            with serving(*self._serving()):
                model_db = app_state.model_db  # the served org's: the other thread is bound to none
                return run_on_own_thread(
                    lambda: registered_numbers(nodes, edges, model_db),
                    name="bolt-node-numbers",
                ).result()
        except Exception:
            # The RUN is then Python's, which registers them itself and answers with what fails.
            log.warning("[BOLT] a kept read's nodes were not registered", exc_info=True)
            raise

    async def _run(self, fields: list[Any], ran: kept.Ran) -> None:
        """Python's own answer to a RUN of an admitted session. ``ran``: what it is told of the
        read, for the next RUN like it to be answered without it."""
        cypher: str = fields[0] if fields else ""
        parameters: dict = fields[1] if len(fields) > 1 and isinstance(fields[1], dict) else {}
        extra: dict = fields[2] if len(fields) > 2 and isinstance(fields[2], dict) else {}

        # db selection: autocommit RUN carries `db` in extra; explicit-tx inherits BEGIN's db.
        db = extra.get("db", self._sign_in.tx_db)
        named = db
        # REQ-1235: under multi-tenancy the database name carries the org, <org>.provisa_<role>.
        from provisa.api.app import state as _app_state
        from provisa.api.env_routing import EnvironmentRefused
        from provisa.api.org_resolve import OrgResolutionError
        from provisa.auth.standing import EnvironmentEnded
        from provisa.bolt import databases

        multitenant = bool(getattr(_app_state, "multitenancy", False))
        try:
            database_org, db = select_database(db, multitenancy=multitenant)
        except OrgResolutionError as exc:
            self.send_failure("Neo.ClientError.Database.DatabaseNotFound", str(exc))
            return
        from provisa.security import role_probe
        from provisa.security.meta_role import RoleNotHeld

        derived_held: Callable[[str], bool] | None = None
        if (self._sign_in.roles or self._sign_in.roles_unread) and self.state != State.FAILED:
            # A derived role the session holds is known only in its org (REQ-2057, REQ-1952): the
            # org is resolved before the database's roles are checked.
            try:
                await self._ensure_org(database_org)
            except (OrgResolutionError, EnvironmentRefused) as exc:
                self.send_failure("Neo.ClientError.Security.Forbidden", str(exc))
                return
            except EnvironmentEnded as ended:
                self._end_session(_AUTHORIZATION_EXPIRED, str(ended))
                return
            if self._sign_in.roles_unread:
                try:
                    await self._read_org_roles(_app_state)
                except NoRoleHeld as refused:
                    self.send_failure("Neo.ClientError.Security.Unauthorized", str(refused))
                    return
                except Unconfirmed as exc:
                    self.send_failure(_UNAVAILABLE, str(exc))
                    return
            derived_held = self._derived_held(_app_state)
        home = _is_home(db)
        try:
            resolved = self._resolve_db(db, derived_held) if self._sign_in.roles else None
        except RoleNotHeld as refused:
            await self._probed(refused, database_org)
            return
        if (
            resolved is None
            and self._sign_in.roles
            and self.state != State.FAILED
            and isinstance(db, str)
            and databases.may_be_created(db)
            and db.lower() in await self._created_databases(_app_state)
        ):
            # A database the principal created names its home database (provisa.bolt.databases),
            # until it is dropped: no kept read is found by its name.
            ran.message = None
            resolved, home = self._resolve_db("provisa", derived_held), True

        log.debug(
            "[BOLT] RUN cypher=%r db=%r resolved=%r state=%s",
            cypher,
            db,
            resolved,
            self.state.name,
        )

        if self.state == State.FAILED:
            self.send_ignored()
            return

        if not self._sign_in.roles:
            self.send_failure("Neo.ClientError.Security.Unauthorized", "Not authenticated")
            return

        if resolved is None:
            self.send_failure(
                "Neo.ClientError.Database.DatabaseNotFound",
                f"Database {db!r} does not exist or is not accessible",
            )
            return

        role_id, include_ops = resolved
        named = None if home else role_id

        # REQ-1266: resolve this session's org (once) and bind it around execution so every
        # state.X read below routes to the org's runtime. Ambiguous membership fails the RUN.
        try:
            await self._ensure_org(database_org)
            member_orgs = await self._member_orgs() if multitenant else None
        except (OrgResolutionError, EnvironmentRefused) as exc:
            self.send_failure("Neo.ClientError.Security.Forbidden", str(exc))
            return
        except EnvironmentEnded as ended:
            self._end_session(_AUTHORIZATION_EXPIRED, str(ended))
            return
        # REQ-2076: an IdP-signed principal whose token access to the org is suspended.
        if await role_probe.suspended(self._sign_in.identity, self._sign_in.org_id, "bolt"):
            self._sign_out()
            return

        if "," in role_id or role_id not in self._sign_in.roles:
            # A set of held roles, or a held derived role, acts as their meta-role, built in this
            # session's org.
            try:
                role_id = self._meta_role(_app_state, role_id)
            except RoleNotHeld as refused:
                await self._probed(refused, database_org)
                return
            except PermissionError as exc:
                self.send_failure("Neo.ClientError.Security.Forbidden", str(exc))
                return

        self._hold_to_reach(role_id)

        # REQ-1194/REQ-1195: a caller requests materialization via Bolt transaction metadata — the
        # side-channel that rides RUN's `extra` map without touching the record stream. The handle is
        # surfaced in the trailing PULL SUCCESS metadata.
        from provisa.executor.redirect import (
            delivery_from_request,
            parse_redirect_format,
            redirect_forced,
        )
        from provisa.core.request_context import reset_serving, set_serving
        from provisa.audit.context import ANONYMOUS_USER, audit_identity_scope

        # REQ-1266: the RUN is work for the session's org from here on, in the environment it is
        # served by (REQ-1503); the delivery below reads the org's redirect settings and the
        # role's own, so it is resolved bound.
        _org_token = set_serving(*self._serving())
        try:
            tx_meta = extra.get("tx_metadata") or {}
            _redir_thr = tx_meta.get("provisa_redirect_threshold")
            _redir_fmt = tx_meta.get("provisa_redirect_format")
            try:
                # A format or threshold that cannot be read is refused by name, never defaulted.
                _fmt = parse_redirect_format(str(_redir_fmt)) if _redir_fmt else None
                _rows = int(_redir_thr) if _redir_thr is not None else None
                _asked = str(tx_meta.get("provisa_redirect", "")).lower() == "true"
                delivery = delivery_from_request(
                    force_redirect=redirect_forced(_asked, _fmt, _rows),
                    redirect_format=_fmt,
                    threshold=_rows,
                    role=role_id,
                )
            except ValueError as exc:
                self.send_failure(_ARGUMENT_ERROR, f"invalid redirect metadata: {exc}")
                return
            except PermissionError as exc:
                # REQ-029: a threshold above the operator's.
                self.send_failure("Neo.ClientError.Security.Forbidden", str(exc))
                return

            # REQ-074/REQ-1386: attribute this RUN's governed statements to the authenticated principal.
            # Bolt executes on the event loop (no thread hop), so a plain scope binds it. A connection
            # that named no principal (an unsecured deployment) is audited as the anonymous one.
            sending = Answer()
            _audit_scope = audit_identity_scope(
                self._sign_in.user_id or ANONYMOUS_USER, "bolt", sending
            )
            self._make_way()
            self._sign_in.sending = sending
            shield = request_deadline.shielded()
            deadline = request_deadline.open_request("bolt")
            from provisa.core.statement_warnings import collecting
            from provisa.cypher.counters import counting
            from provisa.cypher.parser import writes_in

            try:
                # CREATE DATABASE / DROP DATABASE (provisa.bolt.databases), or None: any other Cypher.
                admin = databases.parse(cypher)
                # REQ-1350: one collector for the RUN; what its statements' answers say about
                # themselves is sent as notifications with the RUN's SUCCESS.
                with (
                    _audit_scope,
                    self._principal_scope(_app_state, role_id, named),
                    request_deadline.bound(deadline),
                    collecting() as run_warnings,
                    counting() as counted,
                ):
                    # REQ-2176: the RUN is a statement of the principal's graph session; BEGIN, COMMIT
                    # and ROLLBACK frame none over it -- what a RUN wrote is the session's as it ends.
                    async with self._graph_session(
                        _app_state, writes=admin is not None or writes_in(cypher)
                    ):
                        if admin is not None:
                            columns, rows = databases.run(
                                admin,
                                database=db,
                                parameters=parameters,
                                multitenancy=multitenant,
                                org_id=self._sign_in.org_id,
                            )
                            redirect = None
                        else:
                            columns, rows, redirect = await _execute_cypher(
                                cypher,
                                parameters,
                                role_id,
                                include_ops=include_ops,
                                roles=self._sign_in.roles,
                                orgs=member_orgs,
                                deliver=delivery,
                                packed_for=self.bolt_version,
                                ran=ran,
                            )
                            await self._keep(
                                ran,
                                _app_state,
                                role_id,
                                include_ops,
                                named,
                                cypher,
                                parameters,
                                columns,
                            )
                    # The result is ready only now: not handed over once the deadline has passed.
                    deadline.check()
                    # A count the write could not make exactly is no counter at all: said instead.
                    for reason in counted.unknown:
                        warn(count_unknown_warning(cypher, reason))
            except Exception as exc:
                deadline.stop()
                request_deadline.let_go(exc)  # what the interrupted frames held is released now
                _failed(ran, exc)
                if deadline.fired and not deadline.ended_early:
                    # REQ-1905: whatever the RUN failed with, its deadline has passed.
                    self._fail_timed_out(deadline)
                    return
                self._fail("RUN", exc)
                return
            except BaseException:
                # The connection's task was cancelled (or the process is exiting): nobody is answered,
                # and the request ends here, before the session holds its deadline (REQ-1905).
                deadline.stop()
                _failed(ran, None)
                raise
            finally:
                with shield.lock:  # execution is over: this thread is inside no deadline's scope
                    shield.settle()
                    shield.quiesce()
        finally:
            # REQ-1266, REQ-1503: always reset, whatever the RUN raised and wherever.
            reset_serving(_org_token)

        owed = None if ran.plan is None else ran.plan.audit_pulled
        if redirect is not None and owed is not None:
            # REQ-1194: its rows are in the sink, all of them; none is pulled.
            owed.done(200, redirect["row_count"], to_the_end=True)
            owed = None
        self._sign_in.redirect = redirect
        self._sign_in.stats = {} if counted.unknown else counted.stats()
        self._sign_in.owed = owed
        self._sign_in.cut = [w for w in run_warnings if w.code in kept.CUT_CODES]
        said = [
            notification(w.code, w.message) for w in run_warnings if w.code not in kept.CUT_CODES
        ]
        self._opened(columns, rows, deadline, said)

    async def _keep(
        self,
        ran: kept.Ran,
        app_state: Any,
        role_id: str,
        ops: bool,
        database: Any,
        cypher: str,
        parameters: dict,
        columns: list[str],
    ) -> None:
        """Keep the read ``ran`` was answered by, for the next RUN like it (REQ-2404). In the
        RUN's own context."""
        if ran.message is None or not (database is None or isinstance(database, str)):
            return
        from provisa.api import graph_session
        from provisa._encoders.http_graphql import BoltGrants
        from provisa.audit.context import ANONYMOUS_USER

        signed_in = self._sign_in
        if signed_in.grants is None or signed_in.granted_under != ran.under[0]:
            signed_in.grants, signed_in.granted_under = BoltGrants(), ran.under[0]
        identity = signed_in.identity
        caller = kept.Caller(
            org_id=self._bound_org(),
            role_id=role_id,
            user_id=signed_in.user_id or ANONYMOUS_USER,
            graph_user=graph_session.ANONYMOUS
            if identity is None
            else graph_session.principal(app_state, identity)[0],
            database=database,
            ops=ops,
            secured=identity is not None,
        )
        await ran.keep(app_state, caller, cypher, parameters, columns, signed_in.grants)

    def _fail(self, what: str, exc: Exception) -> None:
        """Answer the ``what`` that failed with ``exc``."""
        from provisa.api import graph_session
        from provisa.api.app import state as app_state
        from provisa.bolt.run_failure import client_failure

        refused = client_failure(exc, app_state.federation_engine)
        if refused is not None:
            # A statement refused on purpose, in its own words, as Cypher over HTTP answers
            # it (provisa.bolt.run_failure): the client's to read and fix.
            log.warning("[BOLT] %s refused: %s", what, exc)
            self.send_failure(*refused)
            return
        # Anything else is a fault in Provisa, never the client's mistake: said as one, with
        # no internals, and logged here once with its traceback.
        log.error("[BOLT] %s failed with an internal fault", what, exc_info=exc)
        self.send_failure(
            _INTERNAL_ERROR, graph_session.internal_failure(_INTERNAL_ERROR_MESSAGE, exc)
        )

    def _opened(
        self,
        columns: list[str],
        rows: list[list[Any]] | answer.Records,
        deadline: request_deadline.Deadline,
        notifications: list[dict[str, Any]],
    ) -> None:
        """The RUN is answered: its result is the open one, and the client is told so."""
        self._sign_in.results_ended = False
        self._sign_in.columns = columns
        self._sign_in.rows = rows
        self._sign_in.offset = self._sign_in.given = 0
        self._sign_in.deadline = deadline  # held until the records have been pulled
        if self._sign_in.kept is not None:
            self._sign_in.redirect, self._sign_in.stats = None, {}

        in_tx = self.state in (State.TX_READY, State.TX_STREAMING)
        self.state = State.TX_STREAMING if in_tx else State.STREAMING
        meta: dict = {"fields": columns, "t_first": 0}
        if in_tx:
            self._sign_in.qid, self._sign_in.next_qid = (
                self._sign_in.next_qid,
                self._sign_in.next_qid + 1,
            )
            self._sign_in.last_qid = self._sign_in.qid
            meta["qid"] = self._sign_in.qid
        else:
            self._sign_in.last_qid = None
        note = self._license_nag_notification()  # REQ-1137
        if note is not None:
            notifications.append(note)
        if notifications:
            meta["notifications"] = notifications
        self.send_success(meta)

    def _license_nag_notification(self) -> dict | None:
        """The REQ-1137 license nag as a Bolt SUCCESS-metadata notification, once per connection.

        Returned in the RUN SUCCESS ``notifications`` field — an out-of-band advisory channel that
        Neo4j clients surface without touching the record stream. None when not nagging / already
        emitted for this connection."""
        try:
            from provisa.licensing import emit as _lic_emit

            text = _lic_emit.nag_for_connection(f"bolt:{id(self)}")
        except Exception:  # nag must never break a session (REQ-1137)
            return None
        if not text:
            return None
        return {
            "code": "Provisa.License.TrialExpired",
            "severity": "WARNING",
            "category": "GENERIC",
            "title": "Provisa license",
            "description": text.replace("\n", " "),
        }

    async def pull(self, fields: list[Any]) -> None:
        """:meth:`handle_pull`, of a kept read's answer too, whose records are read as they are
        sent: the client takes some before more are read, so few are held (REQ-2404)."""
        n = self._pulls(fields)
        if n is None:
            return
        if self._sign_in.kept is None:
            self._pull_rows(n)
        else:
            await self._pull_kept(self._sign_in.kept, n)

    def handle_pull(self, fields: list[Any]) -> None:
        n = self._pulls(fields)
        if n is not None:
            self._pull_rows(n)

    def _pulls(self, fields: list[Any]) -> int | None:
        """How many records a PULL asks of the result it names, now the current one; None when the
        client has its answer."""
        if self.state == State.FAILED:
            self.send_ignored()
            return None
        if self.state not in (State.STREAMING, State.TX_STREAMING):
            self.send_failure(
                "Neo.ClientError.Request.Invalid",
                f"Cannot PULL in state {self.state.name}",
            )
            return None

        meta: dict = fields[0] if fields and isinstance(fields[0], dict) else {}
        if not self._select_result(meta):
            return None
        return meta.get("n", -1)

    async def _pull_kept(self, open_read: _KeptAnswer, n: int) -> None:
        deadline = self._sign_in.deadline
        assert deadline is not None  # held until its last record is pulled
        sent = size = 0
        more, cut = True, False
        failure: tuple[Any, ...] | None = None
        try:
            with request_deadline.bound(deadline):
                while more and failure is None:
                    most = _KEPT_ROWS if n == -1 else min(max(n - sent, 0), _KEPT_ROWS)
                    with request_deadline.cancel_on_deadline(open_read.stop.cancel):
                        data, rows, more, cut, failure = open_read.answer.take(most)
                    if data:
                        self.writer.write(data)
                        size += len(data)
                    sent += rows
                    self._sign_in.given += rows
                    if n != -1 and sent >= n:
                        break
                    if more:
                        await self.writer.drain()
        except TimeoutError:
            failure = (0, "deadline", "", "", [], None)
        finally:
            if size:
                from provisa.core.egress import report

                report(self._sign_in.org_id, size)
        if failure is not None:
            self._fail_kept("PULL", open_read, deadline, failure)
            return
        if not more and cut:
            self._say_cut(open_read.facts)
        self._pulled(has_more=more)

    def _say_cut(self, facts: kept.Facts) -> None:
        """REQ-1949: a kept read's answer, given to its end, was cut at its row limit."""
        from provisa.compiler.row_limit import cut_warning

        assert facts.row_limit is not None  # only a limit cuts one
        self._sign_in.cut = [cut_warning(facts.row_limit)]

    def _fail_kept(
        self,
        what: str,
        open_read: _KeptAnswer,
        deadline: request_deadline.Deadline,
        failure: tuple[Any, ...],
    ) -> None:
        """The answer of a kept read ended with ``failure`` after its client was told it began."""
        open_read.answer.expired()  # its record says so, when the read has not said it
        self._fail_read(what, deadline, failure)

    def _fail_read(
        self, what: str, deadline: request_deadline.Deadline, failure: tuple[Any, ...]
    ) -> None:
        """Tell the client how the answer ended, which is recorded."""
        if failure[1] == "deadline":
            self._fail_timed_out(deadline)
            return
        from provisa.api.http_graphql import failure_of
        from provisa.core.request_context import serving

        if failure[1] == "unwritten":
            # Its first rows were written, and a later one holds what only Python writes.
            exc = RuntimeError(f"a kept read's answer ended part way: {failure[3]}")
        else:
            exc = failure_of(failure)()
            if not isinstance(exc, Exception):
                raise exc
        with serving(*self._serving()):  # what a failure is told as is the org's
            self._fail(what, exc)

    def _pull_rows(self, n: int) -> None:
        log.debug(
            "[BOLT] PULL n=%d offset=%d total_rows=%d",
            n,
            self._sign_in.offset,
            len(self._sign_in.rows),
        )
        # REQ-1885: the bytes of a PULL's records are reported in one call below — egress metering
        # (REQ-1452/REQ-1455) is a summed byte count with no per-row granularity requirement, so
        # summing here and reporting once avoids taking the egress-meter lock per write.
        rows_sent = 0
        batch_bytes = 0
        deadline = self._sign_in.deadline
        timed_out = False
        try:
            while self._sign_in.offset < len(self._sign_in.rows):
                count = (
                    _DEADLINE_CHECK_ROWS if n == -1 else min(n - rows_sent, _DEADLINE_CHECK_ROWS)
                )
                if count <= 0:
                    break
                # REQ-1905: the record stream is part of the request. Checked as each run of
                # records starts, so a PULL that arrives late sends none.
                if deadline is not None and deadline.fired:
                    timed_out = True
                    break
                sent, size = self.send_records(self._sign_in.rows, self._sign_in.offset, count)
                batch_bytes += size
                self._sign_in.offset += sent
                self._sign_in.given += sent
                rows_sent += sent
        finally:
            # Reported even on a mid-batch exception, so bytes for rows actually written are never
            # dropped from the meter (matches the prior per-row report-immediately behavior).
            if batch_bytes:
                from provisa.core.egress import report

                report(self._sign_in.org_id, batch_bytes)
                if self._sign_in.sending is not None:
                    self._sign_in.sending.sent(batch_bytes)

        if timed_out and deadline is not None:
            self._fail_timed_out(deadline)
            return

        self._pulled(has_more=self._sign_in.offset < len(self._sign_in.rows))

    def _pulled(self, *, has_more: bool) -> None:
        """A PULL has given the records it asked for."""
        auto_commit = self.state == State.STREAMING
        cut = self._sign_in.cut
        if not has_more:
            self._result_done()
        summary: dict = {"has_more": has_more, "t_last": 0, "type": "r"}
        if not has_more and cut:
            summary["notifications"] = [notification(w.code, w.message) for w in cut]  # REQ-1949
        if not has_more and auto_commit:
            summary["bookmark"] = _bookmark()  # an auto-commit unit of work ends here
        if not has_more and self._sign_in.redirect is not None:
            summary["redirect"] = self._sign_in.redirect  # REQ-1194/REQ-1195
        if not has_more and self._sign_in.stats:
            summary["stats"] = self._sign_in.stats
        self.send_success(summary)

    def handle_discard(self, fields: list[Any]) -> None:
        if self.state == State.FAILED:
            self.send_ignored()
            return
        meta: dict = fields[0] if fields and isinstance(fields[0], dict) else {}
        if not self._select_result(meta):
            return
        n = meta.get("n", -1)
        rows = len(self._sign_in.rows)
        # REQ-1949: a client that leaves the rest is not told whether it was cut.
        left = self._sign_in.kept is not None or self._sign_in.offset < rows
        if n == -1 and left:
            self._settle(self._sign_in)
            self._sign_in.cut = []
        if self._sign_in.kept is not None:
            skipped = self._skip_kept(self._sign_in.kept, n)
            if skipped is None:
                return
            has_more = skipped
        else:
            self._sign_in.offset = rows if n == -1 else min(self._sign_in.offset + n, rows)
            has_more = self._sign_in.offset < rows
        auto_commit = self.state == State.STREAMING
        cut = self._sign_in.cut
        if not has_more:
            self._result_done()
        summary: dict = {"has_more": has_more}
        if not has_more and cut:
            summary["notifications"] = [notification(w.code, w.message) for w in cut]  # REQ-1949
        if not has_more and auto_commit:
            summary["bookmark"] = _bookmark()
        if not has_more and self._sign_in.stats:
            summary["stats"] = self._sign_in.stats
        self.send_success(summary)

    def _skip_kept(self, open_read: _KeptAnswer, n: int) -> bool | None:
        """Pass over ``n`` records of a kept read's answer: whether more are left, or None when it
        failed and the client is told so."""
        deadline = self._sign_in.deadline
        assert deadline is not None  # held until its last record is pulled
        failure: tuple[Any, ...] | None = None
        more, cut, skipped = True, False, 0
        try:
            with (
                request_deadline.bound(deadline),
                request_deadline.cancel_on_deadline(open_read.stop.cancel),
            ):
                while more and failure is None:
                    most = min(max(n - skipped, 0), _KEPT_ROWS)
                    _data, rows, more, cut, failure = open_read.answer.skip(most)
                    skipped += rows
                    if skipped >= n:
                        break
        except TimeoutError:
            failure = (0, "deadline", "", "", [], None)
        if failure is not None:
            self._fail_kept("DISCARD", open_read, deadline, failure)
            return None
        if not more and cut:
            self._say_cut(open_read.facts)
        return more

    def handle_route(self, fields: list[Any]) -> None:
        """ROUTE {routing context} [bookmarks] {db}: this server is the router, the reader and the
        writer, at the address the client connected to. Behind a proxy or a mapped port only the
        client knows the one that works."""
        if self.state == State.FAILED:
            self.send_ignored()
            return
        try:
            # The order is the design's, not a guard against a missing value (REQ-802, #450): the
            # client's own address always works; only a client that names none (a bolt:// HELLO,
            # then a bare ROUTE) is told the deployment's, and with neither the request fails.
            address = (
                _address_in(fields[0] if fields else None)
                or self.client_address
                or _configured_address()
            )
        except _NoAddress as exc:
            self.send_failure("Neo.ClientError.Request.Invalid", str(exc))
            return
        table: dict[str, Any] = {
            "ttl": _ROUTING_TTL_SECONDS,
            "servers": [
                {"addresses": [address], "role": role} for role in ("ROUTE", "READ", "WRITE")
            ],
        }
        database = self._routed_database(fields[2] if len(fields) > 2 else None)
        if database is not None:
            table["db"] = database
        self.send_success({"rt": table})

    @staticmethod
    def _routed_database(extra: Any) -> str | None:
        """The database a routing table is for: the one asked for -- a driver keeps the table under
        the name it is told -- or the home database, which the driver then names in every RUN.
        Under multi-tenancy ``neo4j`` names no org and such a RUN is refused (REQ-1235), so the
        home database is left unnamed there and the driver's RUNs name none, as on bolt://."""
        from provisa.api.app import state as app_state

        asked = extra.get("db") if isinstance(extra, dict) else None
        if asked:
            return asked
        return None if app_state.multitenancy else "neo4j"

    def handle_telemetry(self) -> None:
        self.send_success({})


# ── Cypher execution ───────────────────────────────────────────────────────────


def _failed(ran: kept.Ran, exc: Exception | None) -> None:
    """The RUN failed once its read had succeeded (a value of an answer that cannot be written):
    the record held back for its client's pulls says so, and that none was given. ``exc``: None
    when nobody is left to be answered."""
    from provisa.audit.pipeline import failed_status

    owed = None if ran.plan is None else ran.plan.audit_pulled
    if owed is not None:
        owed.done(200 if exc is None else failed_status(exc), 0, to_the_end=False)


def _bolt_label_map(
    ctx: Any, role_id: str, include_ops: bool, app_state: Any, statement: str = ""
) -> Any:
    """Build a CypherLabelMap scoped to the role's domain rights (the hard ceiling).

    include_ops=False additionally drops system/meta/ops domains (the "provisa_<role>"
    business view); include_ops=True keeps them ("provisa_ops_<role>"). The role's
    domain_access is always applied first, so no db name can exceed the role's rights.
    ``statement``: the text the client sent, for the record of a refusal of the role.
    """
    from provisa.api.rest.cypher_plan import GraphModel, kept_label_map
    from provisa.gql.label_map import CypherLabelMap

    model = GraphModel(app_state, role_id, ctx, statement)
    domain_access = model.role["domain_access"]

    def _role_map() -> CypherLabelMap:
        return CypherLabelMap.from_schema(
            ctx,
            domain_access=domain_access,
            all_tables=model.registry.get("tables"),
            masked=model.masked(),
        )

    # REQ-1877: a pure function of the registry — built once per schema generation and kept.
    base = kept_label_map(
        model,
        domain_access=domain_access,
        cross_domain=True,
        business_view=False,
        build=_role_map,
    )
    if include_ops:
        return base
    return kept_label_map(
        model,
        domain_access=domain_access,
        cross_domain=True,
        business_view=True,
        build=lambda: _business_view(base),
    )


def _bolt_domain_access(app_state: Any, role_id: str) -> list[str]:
    """The domain access a Bolt database's graph is scoped to: the selected role's own. A role
    that is not loaded raises — there is no scope to read off a missing role."""
    from provisa.security.rights import require_role

    return require_role(app_state.roles, role_id)["domain_access"]


def _business_view(base: Any) -> Any:
    """``base`` without system/meta/ops-domain nodes (and any relationship touching them).

    from_schema's domain_access only gates cross-domain node addition — it does not filter the
    base node set — so the exclusion happens here, post-build."""
    from provisa.core import domain_policy
    from provisa.gql.label_map import CypherLabelMap

    sys_ids = set(domain_policy.system_domain_ids())
    biz_nodes = {tn: nm for tn, nm in base.nodes.items() if (nm.domain_id or "") not in sys_ids}
    biz_rels = {
        k: rm
        for k, rm in base.relationships.items()
        if rm.source_label in biz_nodes and rm.target_label in biz_nodes
    }
    nodes_by_table: dict[str, list[str]] = {}
    for tn, nm in biz_nodes.items():
        nodes_by_table.setdefault(nm.table_label, []).append(tn)
    biz_domains = {
        dl: [tn for tn in tns if tn in biz_nodes]
        for dl, tns in base.domains.items()
        if any(tn in biz_nodes for tn in tns)
    }
    biz_aliases = {
        rt: [rm for rm in rms if rm.source_label in biz_nodes and rm.target_label in biz_nodes]
        for rt, rms in base.aliases.items()
    }
    biz_aliases = {rt: rms for rt, rms in biz_aliases.items() if rms}
    return CypherLabelMap(
        nodes=biz_nodes,
        relationships=biz_rels,
        domains=biz_domains,
        nodes_by_table=nodes_by_table,
        aliases=biz_aliases,
        unserved=base.unserved,
        role_id=base.role_id,
    )


def select_database(db: Any, *, multitenancy: bool) -> tuple[str | None, Any]:  # REQ-1235
    """Split a Bolt database name into (the org it names, the role database).

    Multi-tenant names carry the org: ``<org>.provisa_<role>``; a bare role database is refused,
    naming the form. The system database (empty, ``system``) names no org. Single-tenant names
    have no org part.
    """
    from provisa.api.org_resolve import OrgResolutionError

    if not isinstance(db, str) or db in ("", "system"):
        return None, db
    org, dot, rest = db.partition(".")
    if not multitenancy:
        if dot:
            raise OrgResolutionError(
                f"database {db!r} does not exist: this deployment has no org part in its "
                "database names"
            )
        return None, db
    if not dot or not org:
        raise OrgResolutionError(f"database {db!r} names no org; use <org>.{db}, e.g. acme.{db}")
    return org, rest


def _show_databases_rows(
    roles: list[str], orgs: list[str] | None = None, created: Any = ()
) -> tuple[list[str], list[list[Any]]]:
    """One database per (view × role): provisa_<role> (business) and provisa_ops_<role>, then each
    database the principal ``created`` (provisa.bolt.databases), a name for the home database.

    REQ-1235: ``orgs`` (multi-tenant) prefixes each with every org the user belongs to; None is a
    single-tenant deployment, whose names have no org part. A created database is the graph
    session's, which is the session's org's: it is named with the first org."""
    cols = [
        "name",
        "type",
        "aliases",
        "access",
        "address",
        "role",
        "writer",
        "requestedStatus",
        "currentStatus",
        "statusMessage",
        "default",
        "home",
        "constituents",
    ]
    default_role = roles[0] if roles else None
    rows: list[list[Any]] = []
    prefixes = [f"{o}." for o in orgs] if orgs is not None else [""]
    home_prefix = prefixes[0] if prefixes else ""

    def row(name: str, is_home: bool) -> list[Any]:
        return [
            name,
            "standard",
            [],
            "read-write",
            "localhost:17687",
            "primary",
            True,
            "online",
            "online",
            "",
            is_home,
            is_home,
            [],
        ]

    for prefix in prefixes:
        for r in roles:
            for name in (f"{prefix}provisa_{r}", f"{prefix}provisa_ops_{r}"):
                rows.append(row(name, name == f"{home_prefix}provisa_{default_role}"))
    rows.extend(row(f"{home_prefix}{name}", False) for name in sorted(created))
    return cols, rows


def _system_query(
    cypher: str,
    ctx: Any,
    role_id: str,
    include_ops: bool,
    app_state: Any,
    roles: list[str] | None = None,
    orgs: list[str] | None = None,
) -> tuple[list[str], list[list[Any]]] | None:
    """Handle Neo4j Browser system/catalog queries. Return None to fall through."""
    import logging as _logging

    _dbg = _logging.getLogger("uvicorn.error")
    q = cypher.strip()

    q_upper = q.upper()

    # SHOW DATABASES / SHOW DEFAULT DATABASE — one db per (view × role) the user holds.
    if q_upper.startswith("SHOW DATABASE") or q_upper.startswith("SHOW DEFAULT DATABASE"):
        _dbg.warning("[BOLT] _system_query: intercepted SHOW DATABASES roles=%r", roles)
        from provisa.api import graph_session
        from provisa.bolt import databases

        bound = graph_session.bound()
        created = databases.created(bound.session) if bound is not None else set()
        return _show_databases_rows(roles or ([role_id] if role_id else []), orgs, created)

    # SHOW ALIASES
    if q_upper.startswith("SHOW ALIASES"):
        _dbg.warning("[BOLT] _system_query: intercepted SHOW ALIASES")
        return ["name", "database", "location", "url", "user"], []

    # SHOW PROCEDURES / SHOW FUNCTIONS — list registered commands so a Bolt client (Neo4j
    # Browser/Bloom) discovers what `CALL <command>(...)` can invoke, not just run it blind (REQ-1156).
    if q_upper.startswith("SHOW PROCEDURES") or q_upper.startswith("SHOW FUNCTIONS"):
        _dbg.warning("[BOLT] _system_query: intercepted SHOW PROCEDURES/FUNCTIONS")
        return ["name", "description", "signature"], [
            # REQ-1319: the built-in metric procedure is discoverable alongside commands.
            [
                "provisa.metric",
                "Grain-closed read of a registered metric: dimension columns + value",
                "provisa.metric(name :: STRING, dimensions :: LIST OF STRING) :: (ROWS)",
            ],
            *[
                [c["name"], c["description"], _command_signature(c)]
                for c in _list_commands(app_state, role_id)
            ],
        ]

    # SHOW TRANSACTIONS / SHOW SETTINGS / SHOW CONSTRAINTS. SHOW INDEXES is answered
    # before this, by provisa.bolt.fulltext.listing (REQ-2167, REQ-2176).
    if (
        q_upper.startswith("SHOW TRANSACTIONS")
        or q_upper.startswith("SHOW SETTINGS")
        or q_upper.startswith("SHOW CONSTRAINTS")
    ):
        _dbg.warning(
            "[BOLT] _system_query: intercepted SHOW %s", q.split()[1] if len(q.split()) > 1 else ""
        )
        return [], []

    # db.labels / db.relationshipTypes / db.propertyKeys compound query
    if "db.labels()" in q or "db.relationshipTypes()" in q or "db.propertyKeys()" in q:
        label_map = _bolt_label_map(ctx, role_id, include_ops, app_state, q)
        labels = sorted(
            {nm.table_label for nm in label_map.nodes.values()}
            | {nm.domain_label for nm in label_map.nodes.values() if nm.domain_label}
            # REQ-1320: role-tagged tables (modeling_role fact/dimension) additionally
            # expose the star-schema labels Fact / Dimension.
            | {rl for nm in label_map.nodes.values() if (rl := nm.role_label)}
        )
        rel_types = sorted({rm.rel_type for rm in label_map.relationships.values()})
        prop_keys = sorted({prop for nm in label_map.nodes.values() for prop in nm.properties})
        _dbg.warning("[BOLT] _system_query: db.labels=%r rel_types=%r", labels, rel_types)
        rows: list[list[Any]] = []
        if "db.labels()" in q:
            rows.append([{"name": "labels", "data": labels}])
        if "db.relationshipTypes()" in q:
            rows.append([{"name": "relationshipTypes", "data": rel_types}])
        if "db.propertyKeys()" in q:
            rows.append([{"name": "propertyKeys", "data": prop_keys}])
        return ["result"], rows

    # dbms.components() — version info
    if "dbms.components()" in q:
        _dbg.warning("[BOLT] _system_query: intercepted dbms.components()")
        return ["name", "versions", "edition"], [
            ["Neo4j Kernel (Provisa)", ["5.3.0"], "community"],
        ]

    # CALL dbms.showCurrentUser() — Browser uses this to identify the logged-in user
    if "dbms.showCurrentUser()" in q:
        _dbg.warning("[BOLT] _system_query: intercepted dbms.showCurrentUser()")
        return ["username", "roles", "flags"], [[role_id, list(roles or [role_id]), []]]

    # CALL dbms.* catch-all (must be after specific handlers above). The full-text index queries
    # are shipped commands, called as any command is (REQ-2167, provisa.bolt.fulltext).
    if q_upper.startswith("CALL DBMS.") or (
        q_upper.startswith("CALL DB.") and not q_upper.startswith("CALL DB.INDEX.FULLTEXT.QUERY")
    ):
        _dbg.warning("[BOLT] _system_query: intercepted CALL DBMS/DB.*")
        return [], []

    return None


async def _graph_counts(
    ctx: Any, role_id: str, include_ops: bool, app_state: Any
) -> tuple[int | None, int | None]:
    """Total node/rel counts: sum of per-label count(n) and per-rel-type count(r); None when a
    count in it could not be made (each logged and sent as a warning notification).

    Mirrors /data/graph-counts (REQ-392); view-labels over the same physical rows
    are counted per-label, matching the internal graph browser.
    """

    label_map = _bolt_label_map(ctx, role_id, include_ops, app_state)
    # REQ-1986: a label whose table's metadata states a required parameter gives no count without
    # it, so it and any relationship touching it are left out of the count sweep -- asked of the
    # metadata, never found out by counting. A label whose parameters are all optional is counted
    # as any other.
    node_labels = [nm.label for nm in label_map.nodes.values() if not nm.required_parameters]
    seen: set[str] = set()
    rel_types: list[str] = []
    for rel in label_map.relationships.values():
        src_nm = label_map.nodes.get(rel.source_label)
        tgt_nm = label_map.nodes.get(rel.target_label)
        if (src_nm and src_nm.required_parameters) or (tgt_nm and tgt_nm.required_parameters):
            continue
        if rel.rel_type not in seen:
            seen.add(rel.rel_type)
            rel_types.append(rel.rel_type)

    async def _count(cypher: str) -> int | None:
        """The count, or None when the engine could not make it: logged, and said to the client
        as a warning notification -- never counted as 0 rows."""
        try:
            _cols, rows, _ = await _execute_cypher(cypher, {}, role_id, include_ops=include_ops)
        except (
            Exception
        ) as exc:  # allow-ble: any engine error leaves this one count unknown, said below
            log.warning("[BOLT] graph count not made: %s: %s", cypher, exc)
            warn(count_unknown_warning(cypher, str(exc)))
            return None
        return int(rows[0][0]) if rows and rows[0] else 0

    # Sequential, not asyncio.gather: a native engine (DuckDB) runs on ONE non-reentrant connection,
    # so concurrent count queries race and return sporadic zeros for attached/materialized sources.
    # A total is a total only when every count in it was made: otherwise it is unknown (None).
    node_counts = [await _count(f"MATCH (n:{lbl}) RETURN count(n) AS cnt") for lbl in node_labels]
    rel_counts = [await _count(f"MATCH ()-[r:{rt}]->() RETURN count(r) AS cnt") for rt in rel_types]
    return _sum_known(node_counts), _sum_known(rel_counts)


def _sum_known(counts: list[int | None]) -> int | None:
    """The sum, or None when any count is unknown."""
    return None if None in counts else sum(c for c in counts if c is not None)


async def _impute_relationships(
    parameters: dict, ctx: Any, role_id: str, include_ops: bool, app_state: Any
) -> tuple[list[str], list[list[Any]]]:
    """Impute edges among the Browser's visible nodes (REQ-345), the model's and those of the
    graph session this RUN is bound to (REQ-2176).

    The Browser sends integer node IDs in $existingNodeIds/$newNodeIds; each read
    ``graph_tools_router.imputed_reads`` names runs as any RUN of the connection does, so an
    edge's integer node IDs line up with the nodes already on the Browser canvas.
    """
    from provisa.api.rest.graph_tools_router import imputed_reads

    raw_ids = list(parameters.get("existingNodeIds") or []) + list(
        parameters.get("newNodeIds") or []
    )
    int_ids: list[int] = []
    for v in raw_ids:
        try:
            int_ids.append(int(v))
        except (ValueError, TypeError):
            pass

    label_map = _bolt_label_map(ctx, role_id, include_ops, app_state)
    model, own = await imputed_reads(int_ids, label_map, app_state, "r")

    edges: list[list[Any]] = []
    seen: set[Any] = set()
    for _type, query in [*model, *own]:
        try:
            _cols, rrows, _ = await _execute_cypher(query, {}, role_id, include_ops=include_ops)
        except Exception as exc:  # allow-ble: one relationship unread is said below
            # REQ-392: that relationship's edges are left out with its reason -- logged and sent as
            # a warning notification -- never silently, and never failing the other relationships.
            log.warning("[BOLT] imputed relationship not read: %s: %s", query, exc)
            warn(relationship_unread_warning(query, str(exc)))
            continue
        for row in rrows:
            edge = row[0] if row else None
            if isinstance(edge, dict):
                eid = edge.get("identity")
                if eid not in seen:
                    seen.add(eid)
                    edges.append([edge])
    return ["r"], edges


def _parse_call_arg(tok: str) -> Any:
    """Coerce one CALL argument literal to a Python value (string/number/bool/null)."""
    tok = tok.strip()
    if (tok.startswith("'") and tok.endswith("'")) or (tok.startswith('"') and tok.endswith('"')):
        return tok[1:-1]
    low = tok.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None
    try:
        return int(tok)
    except ValueError:
        try:
            return float(tok)
        except ValueError:
            return tok


def _list_commands(app_state, role_id: str | None) -> list[dict]:
    """Commands visible to *role_id*, for SHOW PROCEDURES discovery (REQ-1156)."""
    from provisa.api.data.action_exec import list_visible_commands

    return list_visible_commands(app_state, role_id, "cypher")


def _command_signature(cmd: dict) -> str:
    """A Neo4j-style procedure signature for a command (REQ-1156): the one Cypher over HTTP
    lists too (cypher/command_call.command_signature), ``:: ()`` for a VOID one (REQ-2001)."""
    from provisa.cypher.command_call import command_signature

    return command_signature(cmd)


async def _maybe_invoke_command_call(
    cypher: str, parameters: dict, role_id: str, app_state
) -> tuple[list[str], list[list[Any]]] | None:
    """If *cypher* is ``CALL <command>(args)``, invoke it (REQ-1156): read by the one Cypher
    command-call reader (cypher/command_call.py, shared with Cypher over HTTP), admitted and bound
    by the shared executor, shaped by its YIELD and RETURN. None falls through to Cypher."""
    from provisa.api.data.action_exec import run_cypher_call
    from provisa.cypher.command_call import parse_command_call

    call = parse_command_call(cypher, parameters or {})
    if call is None:
        return None
    cols, shaped = await run_cypher_call(call, app_state, role_id)
    return cols, [[r.get(c) for c in cols] for r in shaped]


_CALL_METRIC_RE = re.compile(
    r"^\s*CALL\s+provisa\.metric\s*\((.*)\)\s*(?:YIELD\b.*)?;?\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _split_top_level_args(raw: str) -> list[str]:
    """Split a CALL argument string on top-level commas (quotes and [] nesting respected)."""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    for ch in raw:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    if "".join(buf).strip():
        parts.append("".join(buf))
    return [p.strip() for p in parts]


def _parse_metric_dimensions(tok: str) -> list[str]:
    """Coerce the dimensions CALL argument: list literal, single string, or null."""
    tok = tok.strip()
    if not tok or tok.lower() == "null":
        return []
    if tok.startswith("[") and tok.endswith("]"):
        inner = tok[1:-1].strip()
        if not inner:
            return []
        return [str(_parse_call_arg(t)) for t in _split_top_level_args(inner)]
    return [str(_parse_call_arg(tok))]


async def _maybe_invoke_metric_call(
    cypher: str, role_id: str, app_state, ran: kept.Ran | None = None
) -> tuple[list[str], list[list[Any]]] | None:
    """If *cypher* is ``CALL provisa.metric(name, dimensions)``, run the metric read (REQ-1319).

    Builds the semantic addressing form ``SELECT <dims>, value FROM metrics.<name> GROUP BY
    <dims>`` and executes it through the same governed path Cypher-compiled SQL uses
    (_govern_and_route_compiled → _execute_plan), so REQ-1317 expansion, RLS, and masking all
    apply. Returns (columns, rows) or None when the statement is not a provisa.metric CALL.
    An unknown metric — including one not visible to *role_id* — is a hard ValueError.
    """
    m = _CALL_METRIC_RE.match(cypher.strip())
    if m is None:
        return None
    args = _split_top_level_args(m.group(1))
    if not args or len(args) > 2:
        raise ValueError("provisa.metric expects (name :: STRING, dimensions :: LIST OF STRING)")
    name = _parse_call_arg(args[0])
    if not isinstance(name, str):
        raise ValueError(f"provisa.metric: name must be a string, got {name!r}")
    dims = _parse_metric_dimensions(args[1]) if len(args) == 2 else []

    metric = (getattr(app_state, "metrics", {}) or {}).get(name)
    # Visibility is part of existence for the caller — an invisible metric reads as unknown,
    # matching the pgwire catalog's visible_to gate (never leak that the name exists).
    if metric is None or role_id not in metric.visible_to:
        raise ValueError(f"Unknown metric: {name!r}")

    from provisa.compiler.metric_expand import metric_semantic_statement
    from provisa.compiler.params import entry_statement
    from provisa.pgwire._pipeline import _govern_and_route_compiled, _execute_plan

    plan = await _govern_and_route_compiled(
        entry_statement(metric_semantic_statement(name, dims), []),
        role_id,
        buffered=True,
        cache_hint=NO_CACHE_HINT,
        sdl_joins=False,
    )
    if ran is not None:
        ran.pulls(plan)
    result = await _execute_plan(plan)
    return list(result.column_names), [list(row) for row in result.rows]


async def _execute_cypher(
    cypher: str,
    parameters: dict,
    role_id: str,
    include_ops: bool = True,
    roles: list[str] | None = None,
    deliver: Any = None,
    orgs: list[str] | None = None,
    internal: bool = False,
    packed_for: tuple[int, int] | None = None,
    ran: kept.Ran | None = None,
    columnar: Any = None,
) -> tuple[list[str], Any, dict | None]:
    """Run Cypher through the Provisa pipeline; return (columns, rows-of-values, redirect-handle).

    ``packed_for``: the Bolt version of the client whose RUN this is. The rows of a governed read
    may then be its records (``answer.Records``), packed from the engine's batches (REQ-2404); of
    anything else, and with none given, they are values. ``ran``: that RUN, told of the plan whose
    rows its client pulls.

    ``columnar`` (a ``graph_analytics.columnar.Reading`` or None): the rows of a governed read that
    returns no node or relationship itself are then its columns (``columnar.Columns``, REQ-2448).

    ``internal``: a read the graph session's own write makes (REQ-2176), whose nodes and
    relationships keep their graph identities, as a read of a session holding ephemeral objects
    does: neither is registered in the model's ids.

    ``deliver`` (a ``Delivery`` or None) requests the read result be materialized to a sink instead of
    buffered; when it fires the returned rows are empty and the third element is the sink handle. Only
    the read path honours it — catalog/system, command, and write branches never redirect (REQ-1194).
    """
    from provisa.api.app import state as app_state
    from provisa.gql.assembler import (
        answered_columns,
        assemble_rows,
        take_overrun,
        to_serializable,
    )
    from provisa.executor.money_typing import money_digit_rows
    from provisa.cypher.params import CypherParamError, bind_params, collect_param_names
    from provisa.cypher.parser import (
        CypherParseError,
        parse_cypher,
        refuse_multiple_statements,
    )
    from provisa.gql.translator import (
        CypherCrossSourceError,
        CypherTranslateError,
        translate_cypher,
    )
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.mistakes import UnservedHopRefused
    from provisa.graph_analytics import node_numbers
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.pgwire._pipeline import _govern_and_route_compiled, _execute_plan

    ctx = app_state.contexts.get(role_id)
    if ctx is None:
        raise PermissionError("Schema not loaded")

    # One statement per RUN, as Neo4j takes it: "stmt1; stmt2" is refused whole, never run in
    # part. Before every branch below, so a catalog query or a command call is held to it too.
    try:
        refuse_multiple_statements(cypher)
    except CypherParseError as exc:
        raise ValueError(str(exc)) from exc

    # An index listing is every index the principal can use: its graph session's own (REQ-2176)
    # and the role's full-text ones (REQ-2167).
    from provisa.bolt import fulltext
    from provisa.compiler import temp_tables

    listed = await fulltext.listing(cypher, app_state, role_id, session=temp_tables.current())
    if listed is not None:
        return (*listed, None)

    result = _system_query(cypher, ctx, role_id, include_ops, app_state, roles, orgs)
    if result is not None:
        return (*result, None)

    # REQ-1319: `CALL provisa.metric(name, dimensions)` — grain-closed metric read through the
    # same governed path as Cypher-compiled SQL. Checked before command dispatch: the dotted
    # name can never collide with a registered command (command names are bare identifiers).
    metric_rows = await _maybe_invoke_metric_call(cypher, role_id, app_state, ran)
    if metric_rows is not None:
        return (*metric_rows, None)

    # REQ-1156: `CALL <command>(args)` naming a registered command invokes it through the single
    # governed executor and returns its rows — so Bolt/Cypher clients (Neo4j Browser/Bloom) can run
    # a command exactly like GraphQL/SQL. Placed after _system_query so `CALL dbms.*` still wins.
    cmd = await _maybe_invoke_command_call(cypher, parameters, role_id, app_state)
    if cmd is not None:
        return (*cmd, None)

    # Browser sysinfo node/rel totals — compute real counts (matches the internal graph browser).
    _q = cypher.strip()
    if "count(*)" in _q and "'nodes'" in _q and "'relationships'" in _q:
        node_count, rel_count = await _graph_counts(ctx, role_id, include_ops, app_state)
        return (
            ["result"],
            [
                [{"name": "nodes", "data": node_count}],
                [{"name": "relationships", "data": rel_count}],
            ],
            None,
        )

    # Browser auto-complete-relationships probe — impute edges among visible nodes (REQ-345).
    #   MATCH (a)-[r]->(b) WHERE id(a) IN $existingNodeIds AND id(b) IN $newNodeIds RETURN r
    if "$existingNodeIds" in cypher and "$newNodeIds" in cypher:
        return (
            *await _impute_relationships(parameters, ctx, role_id, include_ops, app_state),
            None,
        )

    # REQ-1877: a read this role already translated under this schema generation is not parsed
    # or translated again — only its values are bound. A write is never kept, so a hit is a read.
    from provisa.api.rest.cypher_plan import (
        CypherTranslation,
        TranslationRequest,
        record_unserved_hop,
    )

    # REQ-394: a file's node ids are the engine's own column, never numbered as an answer's.
    landed = deliver is not None and not deliver.over_threshold
    kept = TranslationRequest(
        app_state,
        role_id,
        context=ctx,
        surface=f"bolt{'-ops' if include_ops else ''}{'-landed' if landed else ''}",
        domain_access=_bolt_domain_access(app_state, role_id),
        cypher=cypher,
        params=parameters,
    )
    # REQ-2176: the principal's ephemeral graph. A CREATE the governing rule does not make
    # wholly the governed write is done by the ephemeral layer (its governed parts through the
    # governed write below); a read while the session holds ephemeral objects compiles over the
    # session's overlay and is never kept, its answer being the session's own.
    from provisa.api import graph_session
    from provisa.compiler import temp_tables
    from provisa.ephemeral import read as ephemeral_read
    from provisa.ephemeral import seam

    temp = temp_tables.current()
    if temp is not None:

        async def run_read(query: str, values: dict) -> list[dict]:
            cols, value_rows, _ = await _execute_cypher(
                query,
                values,
                role_id,
                include_ops=include_ops,
                roles=roles,
                orgs=orgs,
                internal=True,
            )
            return [dict(zip(cols, row)) for row in value_rows]

        async def run_write(statement: str, values: dict) -> None:
            await _execute_write_cypher(statement, values, role_id, ctx, include_ops, app_state)

        written_over = _bolt_label_map(ctx, role_id, include_ops, app_state, cypher)
        made = await graph_session.write(
            cypher,
            parameters,
            written_over,
            temp,
            app_state,
            run_read,
            run_write,
        )
        if made is not None:
            # A write followed by reads answers with the rest's rows (REQ-2176).
            return (*await seam.rows_of(made, app_state, temp, written_over), None)
    involved = ephemeral_read.involved(temp)

    sent = cypher
    shared = True  # one found kept is, and translate() says of the one it makes

    # REQ-2404: the translation and whether it is one to keep; None for a write.
    async def translate(cypher: str, parameters: dict) -> tuple[CypherTranslation | None, bool]:
        nonlocal shared
        # Try write path first; fall through to read path if it doesn't parse as a write.
        from provisa.cypher.write_translator import CypherWriteParseError, parse_cypher_write

        # Only the parse decides the path: an error the write itself raises is its answer, never
        # taken for "not a write" and sent on to the read path.
        try:
            parse_cypher_write(cypher)
        except CypherWriteParseError:
            pass
        else:
            return None, False

        model_map = _bolt_label_map(ctx, role_id, include_ops, app_state, sent)
        label_map = seam.label_map(model_map, temp)
        try:
            ast = parse_cypher(cypher, label_map)
        except CypherParseError as exc:
            raise ValueError(str(exc)) from exc

        param_names = collect_param_names(cypher)
        try:
            bind_params(param_names, parameters)
        except CypherParamError as exc:
            raise ValueError(str(exc)) from exc

        try:
            sql_ast, ordered_params, graph_vars, left_out = translate_cypher(
                ast, label_map, parameters
            )
        except UnservedHopRefused as refused:
            await record_unserved_hop(refused, cypher, role_id, app_state)
            raise
        except (CypherCrossSourceError, CypherTranslateError) as exc:
            raise ValueError(str(exc)) from exc

        # REQ-2168: functions named by their Cypher command bindings, as the role may use them.
        from provisa.api.data.cypher_commands import (
            calls_commands,
            expand_functions,
            put_command_rows,
        )

        sql_ast = expand_functions(sql_ast, role_id, app_state)
        sql_ast = apply_graph_rewrites(sql_ast, graph_vars, label_map)
        sql_ast = seam.expand(sql_ast, label_map, model_map, temp)

        # REQ-913: the semantic statement stays the tree the translator built; the pipeline
        # governs it as it is, never a parse of its text.
        semantic = make_semantic_sql(sql_ast, ctx)

        # REQ-2168: a command composed in the statement runs now, as the role, and its rows take
        # its place. Its argument values are in the statement, so it is never kept.
        composed = calls_commands(semantic)
        if composed:
            semantic = await put_command_rows(
                semantic, role_id, app_state, [parameters.get(p) for p in ordered_params]
            )
        # REQ-394: id(n), the number every graph client knows the node by.
        put = await node_numbers.put(
            semantic,
            app_state,
            role_id,
            label_map,
            ordered_params,
            parameters,
            landed=landed,
        )
        made = CypherTranslation(
            semantic=put.tree,
            ordered_params=put.ordered_params,
            param_names=tuple(param_names),
            graph_vars=graph_vars,
            left_out=left_out,  # REQ-2426
            node_ids=put.columns,
        )
        shared = put.kept and not composed
        return made, shared

    translation = (
        (await translate(cypher, parameters))[0] if involved else await kept.planned(translate)
    )
    if translation is None:
        return (
            *await _execute_write_cypher(cypher, parameters, role_id, ctx, include_ops, app_state),
            None,
        )

    graph_vars = translation.graph_vars
    try:
        resolved_params = translation.bind(parameters)
    except CypherParamError as exc:
        raise ValueError(str(exc)) from exc

    # One governed plan, through the one terminal. Bolt is a buffered transport (REQ-1224): the
    # terminal inlines a result under the threshold and lands one over it. A single-source read
    # stays on its source -- the pipeline probes it there, at threshold+1 rows -- so this no longer
    # needs a first, un-buffered pass to keep it off the engine (github.com/simpleishard-llc/provisa/
    # issues/123), nor a DIRECT terminal of its own with its own cache read and write.
    plan = await _govern_and_route_compiled(
        translation.statement(resolved_params),
        role_id,
        # A read whose node ids are numbered as it is answered (REQ-394) is answered inline.
        deliver=deliver if landed or not translation.node_ids else None,
        buffered=not translation.node_ids,
        # REQ-544: the Cypher request's own `// @provisa cache` opt-in.
        cache_hint=cache_hint_for("cypher", cypher),
        # REQ-030: the statement's own `// @provisa route=...` comment.
        steward_hint=extract_directives_from_cypher_comments(cypher).steward_hint,
        # REQ-1897: an opted-in read is looked up in the response cache before it is routed.
        serve_cached=True,
        sdl_joins=False,
        # REQ-2404: Bolt keeps the reads of an engine that lends its connections. A small table
        # such a read joins is read there, its rows not put into the statement (REQ-236).
        keeps_compiled=ran is not None and app_state.federation_engine.lends_reads,
    )
    if ran is not None:
        ran.pulls(plan)
    if columnar is not None and not graph_vars:
        from provisa.graph_analytics.columnar import answered

        found = await answered(plan, app_state, translation, columnar)
        return found.names, found, None
    if packed_for is None or internal or involved:
        result = await _execute_plan(plan)
    else:
        result = await answer.read(
            plan, app_state, translation, packed_for, ran if shared else None
        )
        if isinstance(result, tuple):
            return (*result, None)
    if result.redirect is not None:
        # Materialized to a sink — no records stream; the handle rides the trailing SUCCESS metadata.
        return [], [], result.redirect
    # What the encoder left to Python, or a caller that reads the values themselves.
    raw_rows = take_overrun(await money_digit_rows(result, plan.result_shape))
    assembled = assemble_rows(raw_rows, graph_vars)
    serializable = [to_serializable(r, keep_values=True) for r in assembled]  # REQ-2173

    if not internal:
        over = None
        if involved:
            model_map = _bolt_label_map(ctx, role_id, include_ops, app_state, sent)
            over = seam.label_map(model_map, temp)
        serializable = await seam.identified(serializable, app_state, temp, over)
    serializable = await node_numbers.numbered(serializable, translation.node_ids, app_state)

    # A read of no rows names its columns too, as Cypher over HTTP does (REQ-347).
    columns = list(raw_rows[0].keys()) if raw_rows else answered_columns(list(result.column_names))
    rows = [[row.get(col) for col in columns] for row in serializable]
    return columns, rows, None


async def _execute_write_cypher(
    cypher: str, parameters: dict, role_id: str, ctx: Any, include_ops: bool, app_state: Any
) -> tuple[list[str], list[list[Any]]]:
    from provisa.cypher.params import CypherParamError
    from provisa.cypher.write_translator import (
        CypherWriteParseError,
        WriteTranslator,
        parse_cypher_write,
        written,
    )
    from provisa.api.rest.graph_write import governed_statement

    try:
        write_ast = parse_cypher_write(cypher)
    except CypherWriteParseError as exc:
        raise ValueError(str(exc)) from exc

    label_map = _bolt_label_map(ctx, role_id, include_ops, app_state, cypher)
    translator = WriteTranslator(label_map)

    async def _read(query: str, params: dict) -> tuple[list[str], list[list[Any]]]:
        columns, rows, _ = await _execute_cypher(query, params, role_id, include_ops=include_ops)
        return columns, rows

    async def _write(statement: Any, bound: list) -> tuple[list[str], list[list[Any]], int | None]:
        # The one governed write statement every graph front door makes (REQ-2074).
        result = await governed_statement(statement, bound, role_id, app_state, label_map)
        return result.column_names, [list(row) for row in result.rows], result.rowcount

    try:
        # The run's parameters are bound into the statement ($name → $k): the admission and the
        # source see the values, never their names. A relationship's ends and a RETURN are read
        # as every read is (written).
        return await written(write_ast, translator, parameters, _read, _write)
    except (CypherParamError, CypherWriteParseError) as exc:
        # A write the translator refuses (a label it cannot write, say) is refused in its words.
        raise ValueError(str(exc)) from exc
