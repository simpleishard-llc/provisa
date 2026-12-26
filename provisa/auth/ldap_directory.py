# Copyright (c) 2026 Kenneth Stott
# Canary: 0f7f2a35-1f0c-4c0b-9d0e-6a5b8b8f2440
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An LDAP or Active Directory server, read by a service account: the entry a name stands for and
the groups that entry is in.

One connector for everything that asks a directory about a person: the LDAP sign-in
(provisa/auth/providers/ldap.py, REQ-1265) and the lookup after a token is validated
(provisa/auth/directory_lookup.py, REQ-2440).

A search the directory did not complete is never read as one that found nothing: a server that is
busy, a size limit or a base the account may not read raises :class:`LdapUnreachable`, because
"no groups" would give the person a default role, or a role's whole default list. A group whose name
the account may not read is such an answer, and so is an entry the directory matched with the name
looked up that cannot be confirmed to be that name's own.

The servers asked are the configured ones and no other: the service account's password, and a
person's, goes nowhere a directory points to. A search base that is a referral is that directory's
error; a continuation referral (a part of the tree held elsewhere, which Active Directory names in
most answers from a domain's root) is not followed and is logged once per configuration.

One call is given :data:`CALL_SECONDS` in all, and never more than its request has left, however
slowly the directory answers, or a name server says where it is.
"""

# Requirements: REQ-1265, REQ-2440

from __future__ import annotations

import contextlib
import logging
import re
import socket
import ssl
import threading
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, field
from functools import lru_cache
from typing import ClassVar

from ldap3 import SUBTREE, Connection, Server, Tls
from ldap3.core.exceptions import LDAPException
from ldap3.core.results import RESULT_REFERRAL, RESULT_SUCCESS
from ldap3.utils.conv import escape_filter_chars

from provisa.auth.models import DirectoryUnreachable
from provisa.core import request_deadline

log = logging.getLogger(__name__)

#: Seconds one call may take in all: connecting, securing, binding and every search.
CALL_SECONDS = 10.0

# An assertion of a filter that compares an attribute with the name looked up, whole or between
# fixed text: ``(uid={username})``, ``(userPrincipalName={username}@example.com)``.
_COMPARED = re.compile(r"\(([A-Za-z0-9.;-]+)(?::[^()=]*)?=([^()*\\]*\{username\}[^()*\\]*)\)")


# What a group filter names of the person: both are written in one pass, so a DN that holds the text
# of one is never read as a filter.
_NAMED = re.compile(r"\{(user_dn|username)\}")


class LdapUnreachable(DirectoryUnreachable, RuntimeError):  # REQ-812
    """The directory could not be reached, bound, secured or searched, so it could not be asked: a
    RuntimeError, as a deployment fault is at sign-in."""


@dataclass(frozen=True, kw_only=True)
class LdapSearchSettings:  # REQ-1265, REQ-2440
    """Where a directory is and how a person and their groups are found in it.

    server_url: ``ldap://host:389`` or ``ldaps://host:636``.
    bind_dn / bind_password: the service account that searches for users and groups.
    user_base_dn: the subtree users are searched under.
    user_filter: the search filter for one user; ``{username}`` is the escaped name looked up,
        e.g. ``(uid={username})`` or ``(sAMAccountName={username})``.
    group_base_dn / group_filter / group_name_attribute: set together or not at all. The filter
        takes ``{user_dn}`` and ``{username}``, e.g. ``(member={user_dn})``. Without them no groups
        are read.
    start_tls: upgrade an ``ldap://`` connection with StartTLS before any bind.
    ca_cert_file: a CA bundle for a directory whose certificate the system store does not trust.
    """

    #: The config block the settings are written in, for what a refusal names.
    block: ClassVar[str]

    server_url: str
    bind_dn: str
    bind_password: str = field(repr=False)
    user_base_dn: str
    user_filter: str
    group_base_dn: str | None = None
    group_filter: str | None = None
    group_name_attribute: str | None = None
    start_tls: bool = False
    ca_cert_file: str | None = None

    @property
    def compared(self) -> tuple[tuple[str, str], ...]:  # REQ-2440
        """What ``user_filter`` compares with the name looked up: each attribute, and the value it
        is compared with (``{username}`` in it)."""
        return tuple(_COMPARED.findall(self.user_filter))

    def __post_init__(self) -> None:
        if "{username}" not in self.user_filter:
            raise ValueError(f"{self.block}.user_filter must contain {{username}}")
        group_fields = (self.group_base_dn, self.group_filter, self.group_name_attribute)
        if any(group_fields) and not all(group_fields):
            raise ValueError(
                f"{self.block}.group_base_dn, group_filter and group_name_attribute are set "
                "together or not at all"
            )
        if self.start_tls and self.server_url.lower().startswith("ldaps://"):
            raise ValueError(
                f"{self.block}.start_tls applies to an ldap:// server_url, not ldaps://"
            )


@dataclass(frozen=True)
class LdapEntry:
    dn: str
    attributes: dict
    #: The values as the directory sent them, by attribute name in any case.
    raw_attributes: Mapping[str, list[bytes]]

    def is_named(self, name: str, compared: tuple[tuple[str, str], ...]) -> bool:  # REQ-2440
        """Whether a value of the entry's own is exactly the one compared with ``name``. The
        directory's own match disregards case, spacing and Unicode form."""
        return any(
            value.replace("{username}", name).encode() in self.raw_attributes.get(attribute, ())
            for attribute, value in compared
        )


def first_value(value) -> str | None:
    """An attribute's single value. ldap3 hands back a list for a multi-valued attribute."""
    if isinstance(value, (list, tuple)):
        return str(value[0]) if value else None
    return None if value is None else str(value)


class _Configured(Server):
    """The configured server. Each of its addresses is tried for its share of the time left, so one
    that does not answer leaves time for the next."""

    def _found_addresses(self) -> list[list]:
        """The server's addresses. Nothing ends a name lookup under way, so it has a thread of its
        own, and the call's deadline ends the wait for it."""
        found: Future[list[list]] = Future()
        ended = threading.Event()
        look_up = super().candidate_addresses

        def run() -> None:
            try:
                found.set_result(look_up())
            except BaseException as failed:  # handed to the waiting call, which raises it
                found.set_exception(failed)
            ended.set()

        with request_deadline.cancel_on_deadline(ended.set):
            threading.Thread(target=run, name="ldap-name-lookup", daemon=True).start()
            ended.wait()
        return found.result()

    def candidate_addresses(self) -> Iterator[list]:
        addresses = self._found_addresses()
        for i, address in enumerate(addresses):
            left = _seconds_left()
            self.connect_timeout = left / (len(addresses) - i)
            yield address


def _seconds_left() -> float:
    """What is left of the call's time; its deadline's own error once nothing is."""
    request_deadline.check()
    left = request_deadline.remaining()
    assert left is not None  # every call is made within its budget (within_budget)
    return max(left, 0.001)  # 0 is no limit to a socket


def within_budget[T](call: Callable[[], T]) -> T:
    """``call``, ended after :data:`CALL_SECONDS`, or with its request when that is sooner."""
    request = request_deadline.current()
    try:
        with request_deadline.within(CALL_SECONDS):
            return call()
    except TimeoutError as spent:
        if request is not None and request.fired:
            raise
        raise LdapUnreachable(
            f"the LDAP directory did not finish answering within {CALL_SECONDS:g}s"
        ) from spent


def _asked[T](conn: Connection, what: str, ask: Callable[[], T]) -> T:
    """What ``ask`` gets of the directory over ``conn``. The call's deadline ends the wait by
    ending the connection: a socket's own timeout starts again with each byte."""

    def cut() -> None:
        with contextlib.suppress(OSError):  # not connected: its own timeout ends the connect
            if conn.socket is not None:
                conn.socket.shutdown(socket.SHUT_RDWR)

    with request_deadline.cancel_on_deadline(cut):
        try:
            return ask()
        except LDAPException as down:
            raise LdapUnreachable(f"{what}: {down}") from down


def let_go(conn: Connection) -> None:
    try:
        conn.unbind()
    except LDAPException:
        conn.strategy.close()  # the directory has hung up: there is no session left to end


@lru_cache(maxsize=16)
def _say_not_followed(settings: LdapSearchSettings, base: str) -> None:
    """Said once per configuration: many directories name the same referrals in every answer."""
    log.warning(
        "%s: the directory refers part of %r to another server, which is not asked; what is held "
        "there is not found",
        settings.block,
        base,
    )


class LdapDirectory:
    """One configured directory. Every method blocks: call it through ``asyncio.to_thread``."""

    def __init__(self, settings: LdapSearchSettings) -> None:
        self._settings = settings
        self._tls = None
        if settings.start_tls or settings.server_url.lower().startswith("ldaps://"):
            self._tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=settings.ca_cert_file)
        self._server()  # an address that is none is refused as the configuration is read

    def _server(self) -> Server:
        """The configured server, for one connection: ldap3 keeps on it which address is in use."""
        return _Configured(self._settings.server_url, tls=self._tls)

    def groups_of(self, name: str) -> list[str]:  # REQ-2440
        """The names of the groups the one entry ``name`` stands for is in; none for a name the
        directory has no entry of. An entry it matched whose own name is not ``name`` exactly, or
        cannot be read, raises :class:`LdapUnreachable`: whose it is, is unknown."""
        return within_budget(lambda: self._groups_of(name))

    def _groups_of(self, name: str) -> list[str]:
        compared = self._settings.compared
        attributes = [attribute for attribute, _ in compared]
        service = self._service_connection()
        try:
            user = self._find_user(service, name, attributes)
            if user is None:
                return []
            if not user.is_named(name, compared):
                named = " or ".join(attributes)
                why = (
                    f"its own {named} is not that name exactly"
                    if any(user.raw_attributes.get(attribute) for attribute in attributes)
                    else f"the directory gives the service account no {named} of it"
                )
                raise LdapUnreachable(
                    f"{self._settings.block}.user_filter matched an entry that cannot be confirmed "
                    f"to be the name looked up: {why}"
                )
            return self._groups(service, user, name)
        finally:
            let_go(service)

    def _connect(self, dn: str, password: str) -> Connection:
        """A connection that has attempted its bind; the caller reads ``bound``."""
        conn = Connection(
            self._server(),
            user=dn,
            password=password,
            receive_timeout=max(1, int(_seconds_left())),  # ldap3 takes whole seconds
            raise_exceptions=False,
            auto_referrals=False,
        )
        try:
            _asked(conn, "the LDAP directory could not be reached", lambda: self._bind(conn))
        except BaseException:
            let_go(conn)
            raise
        return conn

    def _bind(self, conn: Connection) -> None:
        if self._settings.start_tls:
            conn.open()
            if not conn.start_tls():
                raise LdapUnreachable(f"LDAP StartTLS failed: {conn.result}")
        try:
            conn.bind()
        except LookupError as unread:
            # ldap3 cannot decode the servers a bind's answer refers to.
            raise LdapUnreachable(
                "the LDAP directory's answer to a bind cannot be read: a referral is one"
            ) from unread
        if conn.result["result"] == RESULT_REFERRAL:
            raise LdapUnreachable("the LDAP directory answered a bind with a referral")

    def _service_connection(self) -> Connection:
        conn = self._connect(self._settings.bind_dn, self._settings.bind_password)
        if not conn.bound:
            refused = conn.result.get("description")
            let_go(conn)
            raise LdapUnreachable(
                f"LDAP service account {self._settings.bind_dn!r} could not bind: {refused}"
            )
        return conn

    def _search(
        self, service: Connection, base: str, search_filter: str, attributes: list[str]
    ) -> list[dict]:
        """Every entry the filter matches; :class:`LdapUnreachable` unless the directory completed
        the search, since part of an answer reads like a whole one."""
        _asked(
            service,
            f"the LDAP search under {base!r} failed",
            lambda: service.search(
                search_base=base,
                search_filter=search_filter,
                search_scope=SUBTREE,
                attributes=attributes,
            ),
        )
        if service.result["result"] != RESULT_SUCCESS:
            raise LdapUnreachable(
                f"the LDAP search under {base!r} was not completed: "
                f"{service.result.get('description')}"
            )
        answer = service.response or []
        if any(e.get("type") == "searchResRef" for e in answer):
            _say_not_followed(self._settings, base)
        return [e for e in answer if e.get("type") == "searchResEntry"]

    def _find_user(
        self, service: Connection, username: str, attributes: list[str]
    ) -> LdapEntry | None:
        """The one entry the directory matches with ``username``, with its ``attributes``."""
        s = self._settings
        entries = self._search(
            service,
            s.user_base_dn,
            s.user_filter.replace("{username}", escape_filter_chars(username)),
            attributes,
        )
        if not entries:
            return None
        if len(entries) > 1:
            raise LdapUnreachable(
                f"{s.block}.user_filter matched {len(entries)} entries for one username; "
                "it must identify exactly one"
            )
        (entry,) = entries
        return LdapEntry(entry["dn"], dict(entry["attributes"]), entry["raw_attributes"])

    def _groups(self, service: Connection, user: LdapEntry, username: str) -> list[str]:
        s = self._settings
        if not s.group_base_dn:
            return []
        assert s.group_filter is not None and s.group_name_attribute is not None
        named = {"user_dn": user.dn, "username": username}
        entries = self._search(
            service,
            s.group_base_dn,
            _NAMED.sub(lambda name: escape_filter_chars(named[name[1]]), s.group_filter),
            [s.group_name_attribute],
        )
        names = []
        for entry in entries:
            value = entry["attributes"].get(s.group_name_attribute)
            held = value if isinstance(value, list) else [value]
            if not held or any(not isinstance(name, str) or not name for name in held):
                raise LdapUnreachable(
                    f"a group under {s.group_base_dn!r} has no {s.group_name_attribute!r} the "
                    f"service account can read ({s.block}.group_name_attribute)"
                )
            names += held  # a group with several names is each of them
        return sorted(set(names))
