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
"no groups" would give the person a default role, or a role's whole default list.
"""

# Requirements: REQ-1265, REQ-2440

from __future__ import annotations

import ssl
from dataclasses import dataclass, field
from typing import ClassVar

from ldap3 import SUBTREE, Connection, Server, Tls
from ldap3.core.exceptions import LDAPException
from ldap3.core.results import RESULT_SUCCESS
from ldap3.utils.conv import escape_filter_chars

from provisa.auth.models import DirectoryUnreachable

# Seconds allowed for the TCP connect and for each directory response.
_CONNECT_TIMEOUT = 10
_RECEIVE_TIMEOUT = 10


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


def first_value(value) -> str | None:
    """An attribute's single value. ldap3 hands back a list for a multi-valued attribute."""
    if isinstance(value, (list, tuple)):
        return str(value[0]) if value else None
    return None if value is None else str(value)


class LdapDirectory:
    """One configured directory. Every method blocks: call it through ``asyncio.to_thread``."""

    def __init__(self, settings: LdapSearchSettings) -> None:
        self._settings = settings
        tls = None
        if settings.start_tls or settings.server_url.lower().startswith("ldaps://"):
            tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=settings.ca_cert_file)
        self._server = Server(settings.server_url, tls=tls, connect_timeout=_CONNECT_TIMEOUT)

    def groups_of(self, name: str) -> list[str]:  # REQ-2440
        """The names of the groups the one entry ``name`` stands for is in; none for a name the
        directory has no entry for."""
        service = self._service_connection()
        try:
            user = self._find_user(service, name)
            return [] if user is None else self._groups(service, user, name)
        finally:
            service.unbind()

    def _connect(self, dn: str, password: str) -> Connection:
        """A connection that has attempted its bind; the caller reads ``bound``."""
        try:
            conn = Connection(
                self._server,
                user=dn,
                password=password,
                receive_timeout=_RECEIVE_TIMEOUT,
                raise_exceptions=False,
            )
            if self._settings.start_tls:
                conn.open()
                if not conn.start_tls():
                    raise LdapUnreachable(f"LDAP StartTLS failed: {conn.result}")
            conn.bind()
        except LDAPException as down:
            raise LdapUnreachable(f"the LDAP directory could not be reached: {down}") from down
        return conn

    def _service_connection(self) -> Connection:
        conn = self._connect(self._settings.bind_dn, self._settings.bind_password)
        if not conn.bound:
            raise LdapUnreachable(
                f"LDAP service account {self._settings.bind_dn!r} could not bind: "
                f"{conn.result.get('description')}"
            )
        return conn

    def _search(
        self, service: Connection, base: str, search_filter: str, attributes: list[str]
    ) -> list[dict]:
        """Every entry the filter matches; :class:`LdapUnreachable` unless the directory completed
        the search, since part of an answer reads like a whole one."""
        try:
            service.search(
                search_base=base,
                search_filter=search_filter,
                search_scope=SUBTREE,
                attributes=attributes,
            )
        except LDAPException as down:
            raise LdapUnreachable(f"the LDAP search under {base!r} failed: {down}") from down
        if service.result["result"] != RESULT_SUCCESS:
            raise LdapUnreachable(
                f"the LDAP search under {base!r} was not completed: "
                f"{service.result.get('description')}"
            )
        return [e for e in service.response or [] if e.get("type") == "searchResEntry"]

    def _user_attributes(self) -> list[str]:
        """The attributes read of a user's own entry."""
        return []

    def _find_user(self, service: Connection, username: str) -> LdapEntry | None:
        s = self._settings
        entries = self._search(
            service,
            s.user_base_dn,
            s.user_filter.replace("{username}", escape_filter_chars(username)),
            self._user_attributes(),
        )
        if not entries:
            return None
        if len(entries) > 1:
            raise LdapUnreachable(
                f"{s.block}.user_filter matched {len(entries)} entries for one username; "
                "it must identify exactly one"
            )
        return LdapEntry(dn=entries[0]["dn"], attributes=dict(entries[0]["attributes"]))

    def _groups(self, service: Connection, user: LdapEntry, username: str) -> list[str]:
        s = self._settings
        if not s.group_base_dn:
            return []
        assert s.group_filter is not None and s.group_name_attribute is not None
        entries = self._search(
            service,
            s.group_base_dn,
            s.group_filter.replace("{user_dn}", escape_filter_chars(user.dn)).replace(
                "{username}", escape_filter_chars(username)
            ),
            [s.group_name_attribute],
        )
        names = (first_value(e["attributes"].get(s.group_name_attribute)) for e in entries)
        return sorted(name for name in names if name)
