# Copyright (c) 2026 Kenneth Stott
# Canary: 2349905f-6321-49e3-b5cf-4d42f4b3e34e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""REQ-1263: a request under a personal access token leaves its owner's profile as their last
sign-in wrote it, on the platform and in the org the token acts in."""

# Requirements: REQ-1263, REQ-1439, REQ-2219

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import delete, select, update

from provisa.auth.middleware import AuthMiddleware
from provisa.auth.models import AuthIdentity
from provisa.auth.pat import PersonalAccessTokenStore
from provisa.core.schema_admin import user_profiles
from provisa.core.schema_org import user_directory

ORG = "default"
WHO = "ada"


class _Owner:
    """A person who signs in, and a token of theirs."""

    def __init__(self, plane: Any) -> None:
        self.platform, self.org = plane.platform, plane.org(ORG)
        self.tokens = PersonalAccessTokenStore(self.platform)

    def _records(self, identity: AuthIdentity, provider: str) -> None:
        middleware = AuthMiddleware(
            None,
            provider=SimpleNamespace(provider_name=provider),  # pyright: ignore[reportArgumentType]
            db_pool=self.org,
            admin_pool=self.platform,
            assignments_source="provisa",
            default_org_id=ORG,
        )
        asyncio.run(middleware._upsert_profile(identity))  # pyright: ignore[reportPrivateUsage]

    def signs_in(self, email: str, *, verified: bool, name: str = "Ada") -> None:
        identity = AuthIdentity(
            user_id=WHO, email=email, email_verified=verified, display_name=name, roles=[]
        )
        self._records(identity, "oauth")

    def presents_token(self) -> AuthIdentity:
        async def _presented() -> AuthIdentity:
            secret, *_ = await self.tokens.issue(
                user_id=WHO, org_id=ORG, name="ci", env_name="prod", scopes=["analyst"]
            )
            return await self.tokens.validate(secret)

        return asyncio.run(_presented())

    def token_request(self, identity: AuthIdentity) -> None:
        self._records(identity, "another")

    def row(self, table: Any) -> dict[str, Any] | None:
        async def _read() -> dict[str, Any] | None:
            pool = self.platform if table is user_profiles else self.org
            async with pool.acquire() as conn:
                found = await conn.execute_core(select(table).where(table.c.user_id == WHO))
                row = found.fetchone()
            return None if row is None else dict(row._mapping)

        return asyncio.run(_read())

    def rows(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """The profile without when its person was last seen, and the org's copy of it."""
        profile, listed = self.row(user_profiles), self.row(user_directory)
        assert profile is not None and listed is not None
        del profile["last_seen"]
        return profile, listed

    def last_seen(self) -> Any:
        profile = self.row(user_profiles)
        assert profile is not None
        return profile["last_seen"]


@pytest.fixture
def owner(control_plane) -> _Owner:
    return _Owner(control_plane)


@pytest.mark.parametrize("verified", [True, False])
def test_a_token_request_leaves_its_owners_profile(owner, verified):
    owner.signs_in("ada@x.test", verified=verified)
    before, seen = owner.rows(), owner.last_seen()
    assert [row["email_verified"] for row in before] == [verified, verified]
    owner.token_request(owner.presents_token())
    assert owner.rows() == before
    assert owner.last_seen() > seen


def test_a_sign_in_during_a_token_request_stands(owner):
    owner.signs_in("ada@old.test", verified=True)
    token = owner.presents_token()
    owner.signs_in("ada@new.test", verified=True, name="Ada L")
    before = owner.rows()
    owner.token_request(token)
    assert owner.rows() == before


def test_an_orgs_copy_from_an_earlier_sign_in_is_left(owner):
    """The owner has since signed in to another org, with another address."""
    owner.signs_in("ada@old.test", verified=True)

    async def _elsewhere() -> None:
        async with owner.platform.acquire() as conn:
            await conn.execute_core(
                update(user_profiles)
                .where(user_profiles.c.user_id == WHO)
                .values(email="ada@new.test", email_verified=False)
            )

    asyncio.run(_elsewhere())
    before = owner.rows()
    owner.token_request(owner.presents_token())
    assert owner.rows() == before


def test_an_org_its_owner_never_signed_in_to_gets_their_name(owner):
    owner.signs_in("ada@x.test", verified=True)

    async def _no_copy() -> None:
        async with owner.org.acquire() as conn:
            await conn.execute_core(delete(user_directory).where(user_directory.c.user_id == WHO))

    asyncio.run(_no_copy())
    owner.token_request(owner.presents_token())
    profile, listed = owner.rows()
    assert (listed["email"], listed["display_name"]) == ("ada@x.test", "Ada")
    assert profile["email_verified"] is True


def test_a_later_sign_in_still_writes_what_it_says(owner):
    owner.signs_in("ada@x.test", verified=True)
    owner.token_request(owner.presents_token())
    owner.signs_in("ada@x.test", verified=False, name="Ada L")
    for row in owner.rows():
        assert (row["email_verified"], row["display_name"]) == (False, "Ada L")
