# Copyright (c) 2026 Kenneth Stott
# Canary: 5c1f1b0e-7f0a-4b7e-8a55-2f9d1c7a2440
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The groups of a token's subject, asked of a directory once the token is validated (REQ-2440).

An enterprise token often carries identity only. The ``auth.directory`` block names the directory
that holds the rest::

    auth:
      provider: oidc
      directory:
        ldap:
          server_url: ldaps://directory.example.com:636
          bind_dn: cn=provisa,ou=services,dc=example,dc=com
          bind_password: ${env:DIRECTORY_BIND_PASSWORD}
          user_base_dn: ou=people,dc=example,dc=com
          user_filter: (uid={username})        # {username} is the token's subject
          group_base_dn: ou=groups,dc=example,dc=com
          group_filter: (member={user_dn})
          group_name_attribute: cn
      role_mapping:
        - {type: contains, claim: groups, value: fraud-analysts, role: analyst}

The subject is the person the directory's entry names only where the entry's own value of the
attribute ``user_filter`` compares is the subject exactly: a directory compares names without regard
to case, spacing or Unicode form, and an identity provider's subjects differ by them. An entry it
matched that cannot be confirmed so (its value differs, the service account may not read it, or the
filter names the attribute by an alias or an OID) refuses the request: read as no entry, it would
take away a narrowing the person has. A subject the directory has no entry of has no groups.

The groups found join the list in the token's own ``groups`` claim, and from there on nothing tells
them apart: ``role_mapping`` reads them (provisa/auth/role_mapping.py), and a group named
``provisa:<role>:<kind>:<identifier>`` is an entry of an entitlement list
(provisa/entitlements/lists.py). A ``groups`` claim that is not a list stays what the token said,
for every rule and for the session attribute it is, and the directory's groups are read beside it.
A group no rule maps gives no role, whatever its name.

A directory that cannot be asked raises ``DirectoryUnreachable``, and each transport refuses the
request by name: what the person holds is unknown, so no default role stands in for it. It says so
in words fit for the caller; which server failed and how is in the log.
"""

# Requirements: REQ-2440

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, replace
from functools import lru_cache

from provisa.auth.ldap_directory import LdapDirectory, LdapSearchSettings
from provisa.auth.models import (
    DIRECTORY_GROUPS_CLAIM,
    DIRECTORY_NOT_ASKED,
    GROUPS_CLAIM,
    AuthIdentity,
    DirectoryUnreachable,
)
from provisa.core import request_deadline

log = logging.getLogger(__name__)

#: How long an answer holds: an access change holds within 5 seconds (REQ-2404).
CACHE_SECONDS = 5.0

#: The most subjects one lookup remembers; the one asked about longest ago gives up its place.
MAX_KEPT = 10_000


@dataclass(frozen=True, kw_only=True)
class DirectoryLdapSettings(LdapSearchSettings):
    """The ``auth.directory.ldap`` block. ``{username}`` in its filters is the token's subject."""

    block = "auth.directory.ldap"

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.group_base_dn:
            raise ValueError(
                f"{self.block} needs group_base_dn, group_filter and group_name_attribute: "
                "the groups are what it is asked for"
            )
        if not self.compared:
            raise ValueError(
                f"{self.block}.user_filter must compare an attribute with {{username}} whole, as "
                "in (uid={username}): the entry's own value is held to the token's subject"
            )


@dataclass(frozen=True)
class _Answer:
    groups: tuple[str, ...]
    #: ``time.monotonic()`` when it stops holding, counted from before the directory was asked.
    ends: float


@dataclass(frozen=True)
class _Asking:
    """The directory being asked of one subject, for every request that waits to hear."""

    ends: float  # the answer's
    groups: Future[tuple[str, ...]]


class DirectoryLookup:
    """One configured directory, and what it last said of each subject."""

    def __init__(self, directory: LdapDirectory) -> None:
        self._directory = directory
        # Requests run on their own threads and loops (REQ-1882).
        self._lock = threading.Lock()
        self._answers: dict[str, _Answer] = {}
        self._asking: dict[str, _Asking] = {}

    async def applied(self, identity: AuthIdentity, *, ask_again: bool = False) -> AuthIdentity:
        """``identity``, whose claims are its token's alone, with its subject's groups among them.
        ``ask_again``: ask the directory whatever it last said."""
        answer = None if ask_again else self._kept(identity.user_id)
        if answer is None:
            asking = self._asked(identity.user_id)
            try:
                answer = _Answer(await _heard(asking.groups), asking.ends)
            except DirectoryUnreachable as down:
                raise DirectoryUnreachable(DIRECTORY_NOT_ASKED) from down
        proven = identity.proven_until
        if proven is not None:
            # REQ-2404: the compiled path keeps what was resolved no longer than the answer holds.
            proven = min(proven, int(time.time() + answer.ends - time.monotonic()))
        return replace(
            identity,
            raw_claims=_joined(identity.raw_claims, answer.groups),
            proven_until=proven,
            before_directory=identity,
            directory_asked_at=answer.ends - CACHE_SECONDS,
        )

    def _asked(self, subject: str) -> _Asking:
        """The directory being asked of ``subject``: one asking serves every request made meanwhile,
        for as long as its answer would hold."""
        with self._lock:
            now = time.monotonic()
            asking = self._asking.get(subject)
            if asking is not None and now < asking.ends:
                return asking
            asking = _Asking(now + CACHE_SECONDS, Future())
            # Before anyone waits: a running future is one no waiter that leaves can cancel.
            asking.groups.set_running_or_notify_cancel()
            # A thread of its own, under no request's deadline: a request that ends sooner takes
            # the answer from no other. The directory's own limit (CALL_SECONDS) ends it.
            context = contextvars.copy_context()
            context.run(request_deadline.unbind)
            threading.Thread(
                target=context.run,
                args=(self._ask, subject, asking),
                name="directory-lookup",
                daemon=True,
            ).start()
            # Once started: a start that fails leaves nothing to wait for.
            self._asking[subject] = asking
            return asking

    def _ask(self, subject: str, asking: _Asking) -> None:
        groups: tuple[str, ...] = ()
        failed: BaseException | None = None
        try:
            groups = tuple(self._directory.groups_of(subject))
            self._keep(subject, _Answer(groups, asking.ends))
        except BaseException as exc:  # handed to every request that waits, which raises it
            if isinstance(exc, DirectoryUnreachable):
                log.warning("directory lookup after token validation failed: %s", exc)
            failed = exc
        with self._lock:
            if self._asking.get(subject) is asking:
                del self._asking[subject]
        if failed is None:
            asking.groups.set_result(groups)
        else:
            asking.groups.set_exception(failed)

    def _kept(self, subject: str) -> _Answer | None:
        with self._lock:
            answer = self._answers.get(subject)
        return answer if answer is not None and time.monotonic() < answer.ends else None

    def _keep(self, subject: str, answer: _Answer) -> None:
        with self._lock:
            held = self._answers.get(subject)
            if held is not None and held.ends > answer.ends:
                return  # asked later than this one was
            self._answers.pop(subject, None)
            if len(self._answers) >= MAX_KEPT:
                del self._answers[next(iter(self._answers))]
            self._answers[subject] = answer


async def _heard(groups: Future[tuple[str, ...]]) -> tuple[str, ...]:
    """What is said of the subject, waited for no longer than the request has left."""
    loop = asyncio.get_running_loop()
    heard = asyncio.wrap_future(groups)

    def give_up() -> None:
        loop.call_soon_threadsafe(heard.cancel)

    try:
        with request_deadline.cancel_on_deadline(give_up):
            await asyncio.wait({heard})
        return heard.result()
    finally:
        heard.cancel()


def _joined(claims: dict, groups: tuple[str, ...]) -> dict:
    """``claims`` with ``groups`` among those its own groups claim lists; beside it, under
    :data:`DIRECTORY_GROUPS_CLAIM`, where that claim is not a list."""
    said = {name: value for name, value in claims.items() if name != DIRECTORY_GROUPS_CLAIM}
    if not groups:
        return said
    own = said.get(GROUPS_CLAIM)
    if own is not None and not isinstance(own, list):
        return {**said, DIRECTORY_GROUPS_CLAIM: list(groups)}
    held = own or []
    return {**said, GROUPS_CLAIM: [*held, *(g for g in groups if g not in held)]}


@lru_cache(maxsize=4)
def lookup_for(settings: DirectoryLdapSettings) -> DirectoryLookup:
    """The process's one lookup for these settings: a transport builds its provider for each call,
    and what the directory said must outlive it. A replaced configuration's falls out."""
    return DirectoryLookup(LdapDirectory(settings))
