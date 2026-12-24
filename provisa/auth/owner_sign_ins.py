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
owner holds now, it is asked when the token is used; an LDAP directory is asked by the login name
kept here. Where it cannot (OIDC, OAuth, Keycloak, SAML), the entitlement lists of the owner's last
sign-in are kept here until that sign-in ends. One row per person on the platform plane, read the
same whichever org, environment or transport the token is presented on.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import or_, select, update

from provisa.core.schema_admin import user_sign_ins

if TYPE_CHECKING:
    from provisa.entitlements.lists import IdpLists

# Requirements: REQ-1263, REQ-2219


@dataclass(frozen=True)
class SignInKept:
    """One person's last sign-in: the name they signed in by, the lists it carried (None: they
    were not kept, or could not be read) and the second (Unix time) it ends (None: not kept)."""

    login_name: str | None
    lists: IdpLists | None
    ends: int | None


class OwnerSignIns:
    """The sign-ins kept on the platform control plane."""

    def __init__(self, admin_pool) -> None:
        self._pool = admin_pool

    async def of(self, provider: str, user_id: str) -> SignInKept | None:
        """``user_id``'s last sign-in with ``provider``; None when none is kept."""
        t = user_sign_ins
        async with self._pool.acquire() as conn:
            row = (
                await conn.execute_core(
                    select(t.c.login_name, t.c.lists, t.c.ends_at).where(
                        t.c.user_id == user_id, t.c.provider == provider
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
        return SignInKept(row.login_name, lists, _second(row.ends_at))

    async def keep(self, provider: str, user_id: str, now: SignInKept) -> None:
        """Keep ``user_id``'s sign-in ``now``, unless one that ends later is kept: the owner still
        signs in with that one. Written only when it says something new."""
        kept = await self.of(provider, user_id)
        if kept == now or (kept is not None and _later(kept.ends, now.ends)):
            return
        lists, ends = now.lists, now.ends
        t = user_sign_ins
        values = {
            "provider": provider,
            "login_name": now.login_name,
            "lists": None
            if lists is None
            else {r: {k: list(ids) for k, ids in kinds.items()} for r, kinds in lists.items()},
            "ends_at": None
            if ends is None
            else datetime.datetime.fromtimestamp(ends, datetime.timezone.utc),
        }
        # Judged again by the write: another worker may have kept a later one meanwhile.
        superseded = [t.c.provider != provider, t.c.ends_at.is_(None)]
        if ends is not None:
            superseded.append(t.c.ends_at <= values["ends_at"])
        async with self._pool.acquire() as conn:
            await conn.upsert(
                t,
                {"user_id": user_id, **values},
                index_elements=["user_id"],
                update_columns=[],
            )
            await conn.execute_core(
                update(t).where(t.c.user_id == user_id, or_(*superseded)).values(**values)
            )


def _later(kept: int | None, ends: int | None) -> bool:
    """Whether a kept sign-in ending at ``kept`` outlasts one ending at ``ends``."""
    return kept is not None and ends is not None and kept > ends


def _second(at: datetime.datetime | None) -> int | None:
    if at is None:
        return None
    # SQLite keeps no time zone: what it reads back is the UTC it was given.
    aware = at if at.tzinfo is not None else at.replace(tzinfo=datetime.timezone.utc)
    return int(aware.timestamp())
