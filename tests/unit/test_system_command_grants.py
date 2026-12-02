# Copyright (c) 2026 Kenneth Stott
# Canary: 10deddf6-a90a-435a-9c9b-1470e8a264cb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1008 (amended 2026-12-02): a system command is granted to roles through the same command
rights as any command. An org's grant is a tracked_functions row of impl_kind ``system_grant``,
named as the command and holding only its roles; the build grants the command as that row says,
else as shipped, and admission (``mutation_authz.command_reachable``) reads that grant. The
definition stays Provisa's: any edit of it is refused."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from provisa.api.app_loaders import read_tracked_commands
from provisa.core.builtin_commands import SYSTEM_GRANT, SystemCommandReadOnly, shipped
from provisa.core.database import Database
from provisa.core.models import Function
from provisa.core.repositories import function as function_repo
from provisa.core.schema_org import tracked_functions
from provisa.security.mutation_authz import command_reachable

COMMAND = "provisa.describe"


def _role(role_id: str) -> dict:
    """A role reaching the meta domain: a read-only catalog command there is reached by that
    reach and its grant, so the grant decides."""
    return {"id": role_id, "capabilities": [], "domain_access": ["meta"]}


async def _served(db: Database) -> dict:
    """The command as the build serves it, read from the model as every surface reads it."""
    async with db.acquire() as conn:
        commands = await read_tracked_commands(conn, [])
    served = [f for f in commands.functions if f["name"] == COMMAND]
    assert len(served) == 1, served
    return served[0]


@pytest.fixture
def db(control_plane) -> Database:
    return control_plane.org()


def test_the_shipped_grant_is_viewer():
    assert shipped(COMMAND)["visible_to"] == ["viewer"]


async def test_without_an_override_the_shipped_grant_applies(db):
    command = await _served(db)
    assert command["visible_to"] == ["viewer"]
    assert command_reachable(command, _role("viewer"))
    assert not command_reachable(command, _role("analyst"))


async def test_an_override_grants_a_role_the_default_did_not(db):
    async with db.acquire() as conn:
        await function_repo.set_system_grant(conn, COMMAND, ["viewer", "analyst"])
    command = await _served(db)
    assert command_reachable(command, _role("analyst"))
    assert command_reachable(command, _role("viewer"))
    # the definition is still the shipped one
    assert command["impl_kind"] == "builtin" and command["system"] is True


async def test_an_override_revokes_a_default_role(db):
    async with db.acquire() as conn:
        await function_repo.set_system_grant(conn, COMMAND, ["analyst"])
    command = await _served(db)
    assert not command_reachable(command, _role("viewer"))
    assert command_reachable(command, _role("analyst"))


async def test_removing_the_override_reverts_to_the_default(db):
    async with db.acquire() as conn:
        await function_repo.set_system_grant(conn, COMMAND, ["analyst"])
        assert await function_repo.remove_system_grant(conn, COMMAND) is True
    command = await _served(db)
    assert command["visible_to"] == ["viewer"]
    assert command_reachable(command, _role("viewer"))
    assert not command_reachable(command, _role("analyst"))


async def test_the_override_row_holds_only_the_grant_and_is_no_command(db):
    async with db.acquire() as conn:
        await function_repo.set_system_grant(conn, COMMAND, ["analyst"])
        await function_repo.set_system_grant(conn, COMMAND, ["analyst", "auditor"])
        rows = [
            dict(r._mapping)
            for r in (
                await conn.execute_core(
                    select(tracked_functions).where(tracked_functions.c.name == COMMAND)
                )
            ).fetchall()
        ]
        commands = await read_tracked_commands(conn, [])
    assert len(rows) == 1
    row = rows[0]
    assert row["impl_kind"] == SYSTEM_GRANT
    assert row["visible_to"] == ["analyst", "auditor"]
    assert (row["source_id"], row["function_name"], row["arguments"], row["binding"]) == (
        "",
        "",
        [],
        {},
    )
    assert [f["name"] for f in commands.functions].count(COMMAND) == 1


class TestDefinitionEditRefused:
    async def test_registering_a_command_of_its_name(self, db):
        async with db.acquire() as conn:
            with pytest.raises(SystemCommandReadOnly):
                await function_repo.upsert_function(
                    conn,
                    Function(
                        name=COMMAND,
                        source_id="",
                        function_name="describe",
                        returns="",
                        domain_id="meta",
                        visible_to=["analyst"],
                    ),
                )

    async def test_a_grant_carrying_a_definition(self, db):
        async with db.acquire() as conn:
            with pytest.raises(SystemCommandReadOnly):
                await function_repo.upsert_function(
                    conn,
                    Function(
                        name=COMMAND,
                        source_id="",
                        function_name="",
                        returns="",
                        domain_id="meta",
                        visible_to=["analyst"],
                        impl_kind=SYSTEM_GRANT,
                        description="rewritten",
                    ),
                )

    async def test_editing_its_columns(self, db):
        async with db.acquire() as conn:
            await function_repo.set_system_grant(conn, COMMAND, ["analyst"])
            with pytest.raises(SystemCommandReadOnly):
                await function_repo.update_function(conn, COMMAND, {"description": "rewritten"})

    async def test_deleting_it(self, db):
        async with db.acquire() as conn:
            with pytest.raises(SystemCommandReadOnly):
                await function_repo.delete_function(conn, COMMAND)

    async def test_a_grant_declared_in_config_saves_only_the_grant(self, db):
        """The configuration form of an override (as a store export writes it) round-trips."""
        async with db.acquire() as conn:
            await function_repo.upsert_function(
                conn,
                Function(
                    name=COMMAND,
                    source_id="",
                    function_name="",
                    returns="",
                    domain_id="meta",
                    visible_to=["analyst"],
                    impl_kind=SYSTEM_GRANT,
                ),
            )
        command = await _served(db)
        assert command["visible_to"] == ["analyst"]
