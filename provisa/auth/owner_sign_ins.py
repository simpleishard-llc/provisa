# Copyright (c) 2026 Kenneth Stott
# Canary: febe6fc4-5df1-4ade-a633-f2a10ca1273b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What each person's last sign-in said that a personal access token of theirs is held to
(REQ-1263, REQ-2219).

A token carries nothing of its owner's identity provider. Where the provider can be asked what the
owner holds now, it is asked when the token is used: an LDAP directory by the login name kept here,
and Firebase beside the claims kept here, since an ID token may carry some its account does not.
Where it cannot (OIDC, OAuth, Keycloak, SAML), the roles and entitlement lists of the owner's last
sign-in are kept here until that sign-in ends; one that carried no list keeps saying so after it
ends, where Provisa holds the roles. One row per person on the platform plane, written where the
credential is validated and read the same, whichever org, environment, server or transport the
sign-in or the token is presented on.

The row is the last sign-in's, the one issued last. An earlier one that said the same and ends later
still signs the owner in, so the row ends with it (:meth:`OwnerSignIns.keep`). It names the settings
the sign-in was read under: read under others, it may say otherwise, so it is no answer.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import and_, not_, or_, select, update

from provisa.core.schema_admin import user_sign_ins

if TYPE_CHECKING:
    from provisa.entitlements.lists import IdpLists

# Requirements: REQ-1263, REQ-2219


@dataclass(frozen=True)
class SignInKept:
    """One person's last sign-in: the name they signed in by, the role claims it carried, the lists
    it carried (None: they were not kept, or could not be read) and the seconds (Unix time) it was
    issued (None: its credential does not say) and ends (None: not kept)."""

    login_name: str | None
    roles: tuple[str, ...]
    lists: IdpLists | None
    issued: int | None
    ends: int | None


def _stored_lists(lists: IdpLists | None) -> dict | None:
    if lists is None:
        return None
    return {role: {kind: list(ids) for kind, ids in kinds.items()} for role, kinds in lists.items()}


def _digest(*said: object) -> str:
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


class OwnerSignIns:
    """The sign-ins kept on the platform control plane."""

    def __init__(self, admin_pool) -> None:
        self._pool = admin_pool

    async def of(
        self, provider: str, user_id: str, read_by: Mapping[str, str | None]
    ) -> SignInKept | None:
        """``user_id``'s last sign-in with ``provider``; None when none is kept that was read under
        ``read_by``, the settings that say what a sign-in carries."""
        t = user_sign_ins
        async with self._pool.acquire() as conn:
            row = (
                await conn.execute_core(
                    select(t.c.login_name, t.c.roles, t.c.lists, t.c.issued_at, t.c.ends_at).where(
                        t.c.user_id == user_id,
                        t.c.provider == provider,
                        t.c.read_by == _digest(dict(read_by)),
                    )
                )
            ).fetchone()
        if row is None:
            return None
        lists = (
            None
            if row.lists is None
            else {
                role: {kind: tuple(ids) for kind, ids in kinds.items()}
                for role, kinds in row.lists.items()
            }
        )
        return SignInKept(
            row.login_name, tuple(row.roles), lists, _second(row.issued_at), _second(row.ends_at)
        )

    async def keep(
        self, provider: str, user_id: str, now: SignInKept, read_by: Mapping[str, str | None]
    ) -> None:
        """Keep ``user_id``'s sign-in ``now``, read under ``read_by``, unless a later one is kept: a
        credential issued before it is still presented until it ends. One that says what the later
        one does moves only its end, on to its own. Written only when it says something new."""
        held = await self.of(provider, user_id, read_by)
        if held is not None and _says_nothing_new(held, now):
            return
        t = user_sign_ins
        issued, ends = _instant(now.issued), _instant(now.ends)
        lists = _stored_lists(now.lists)
        said = {
            "provider": provider,
            "read_by": _digest(dict(read_by)),
            "said": _digest(now.login_name, now.roles, lists),
            "login_name": now.login_name,
            "roles": list(now.roles),
            "lists": lists,
        }
        # Judged by the write: another worker may have kept a later one meanwhile.
        if issued is not None:
            # Of two issued in the same second, the one that carries lists stands.
            earlier = t.c.issued_at < issued if now.lists == {} else t.c.issued_at <= issued
        else:
            earlier = t.c.issued_at.is_not(None)
        unordered = t.c.ends_at.is_(None)
        if ends is not None:
            unordered = or_(unordered, t.c.ends_at <= ends)
        superseded = or_(earlier, and_(t.c.issued_at.is_(None), unordered))
        whose = t.c.user_id == user_id
        read_alike = and_(t.c.provider == provider, t.c.read_by == said["read_by"])
        says_the_same = and_(read_alike, t.c.said == said["said"])
        async with self._pool.acquire() as conn:
            await conn.upsert(
                t,
                {"user_id": user_id, **said, "issued_at": issued, "ends_at": ends},
                index_elements=["user_id"],
                update_columns=[],
            )
            # Its end first, by the row as it stood: once the row says it was issued when this one
            # was, neither is the earlier.
            if ends is not None:
                await conn.execute_core(
                    update(t).where(whose, says_the_same, t.c.ends_at < ends).values(ends_at=ends)
                )
            await conn.execute_core(
                update(t).where(whose, says_the_same, superseded).values(issued_at=issued)
            )
            # Read under other settings, the row still says when the last sign-in was issued: an
            # earlier one does not take its place, and the last, presented again, is read anew.
            read_anew = and_(not_(read_alike), t.c.issued_at == issued)
            await conn.execute_core(
                update(t)
                .where(whose, not_(says_the_same), or_(superseded, read_anew))
                .values(**said, issued_at=issued, ends_at=ends)
            )


def _says_nothing_new(held: SignInKept, now: SignInKept) -> bool:
    """Whether ``held`` stands as it is once ``now``, which says the same, is kept."""
    return (
        (held.login_name, held.roles, held.lists) == (now.login_name, now.roles, now.lists)
        and (now.issued == held.issued or _before(now.issued, held.issued))
        and (now.ends == held.ends or _before(now.ends, held.ends))
    )


def _before(one: int | None, other: int | None) -> bool:
    return one is not None and other is not None and one < other


def _instant(second: int | None) -> datetime.datetime | None:
    return (
        None if second is None else datetime.datetime.fromtimestamp(second, datetime.timezone.utc)
    )


def _second(at: datetime.datetime | None) -> int | None:
    if at is None:
        return None
    # SQLite keeps no time zone: what it reads back is the UTC it was given.
    aware = at if at.tzinfo is not None else at.replace(tzinfo=datetime.timezone.utc)
    return int(aware.timestamp())
