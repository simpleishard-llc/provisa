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
        cache_seconds: 5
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

The groups found join the token's own ``groups`` claim, and from there on nothing tells them
apart: ``role_mapping`` reads them (provisa/auth/role_mapping.py), and a group named
``provisa:<role>:<kind>:<identifier>`` is an entry of an entitlement list
(provisa/entitlements/lists.py). A group no rule maps gives no role, whatever its name.

A directory that cannot be asked raises ``DirectoryUnreachable``, and each transport refuses the
request by name: what the person holds is unknown, so no default role stands in for it.
"""

# Requirements: REQ-2440

from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, replace
from functools import lru_cache

from provisa.auth.ldap_directory import LdapDirectory, LdapSearchSettings
from provisa.auth.models import AuthIdentity, DirectoryUnreachable

log = logging.getLogger(__name__)

#: The claim the groups join: the one the LDAP sign-in gives its own.
GROUPS_CLAIM = "groups"

#: How long an answer holds unless ``cache_seconds`` says otherwise: an access change holds within
#: 5 seconds (REQ-2404).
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


@dataclass(frozen=True)
class _Answer:
    groups: tuple[str, ...]
    #: ``time.monotonic()`` when it stops holding, counted from before the directory was asked.
    ends: float


class DirectoryLookup:
    """One configured directory, and what it last said of each subject."""

    def __init__(self, directory: LdapDirectory, cache_seconds: float) -> None:
        self._directory = directory
        self._cache_seconds = cache_seconds
        # Requests run on their own threads and loops (REQ-1882).
        self._lock = threading.Lock()
        self._answers: dict[str, _Answer] = {}

    async def applied(self, identity: AuthIdentity, *, ask_again: bool = False) -> AuthIdentity:
        """``identity``, whose claims are its token's alone, with its subject's groups among them.
        ``ask_again``: ask the directory whatever it last said."""
        answer = None if ask_again else self._kept(identity.user_id)
        if answer is None:
            ends = time.monotonic() + self._cache_seconds
            try:
                groups = await asyncio.to_thread(self._directory.groups_of, identity.user_id)
            except DirectoryUnreachable as down:
                # The transports tell the client only that the directory was not asked.
                log.warning("directory lookup after token validation failed: %s", down)
                raise
            answer = _Answer(tuple(groups), ends)
            self._keep(identity.user_id, answer)
        proven = identity.proven_until
        if proven is not None:
            # REQ-2404: the compiled path keeps what was resolved no longer than the answer holds.
            proven = min(proven, int(time.time() + answer.ends - time.monotonic()))
        return replace(
            identity,
            raw_claims=_joined(identity.raw_claims, answer.groups),
            proven_until=proven,
            before_directory=identity,
        )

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


def _joined(claims: dict, groups: tuple[str, ...]) -> dict:
    """``claims`` with ``groups`` beside those its own groups claim lists."""
    if not groups:
        return claims
    own = claims.get(GROUPS_CLAIM)
    held = [] if own is None else own if isinstance(own, list) else [own]
    return {**claims, GROUPS_CLAIM: [*held, *(g for g in groups if g not in held)]}


@lru_cache(maxsize=4)
def lookup_for(settings: DirectoryLdapSettings, cache_seconds: float) -> DirectoryLookup:
    """The process's one lookup for these settings: a transport builds its provider for each call,
    and what the directory said must outlive it. A replaced configuration's falls out."""
    return DirectoryLookup(LdapDirectory(settings), cache_seconds)
