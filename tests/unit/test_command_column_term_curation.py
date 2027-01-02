# Copyright (c) 2026 Kenneth Stott
# Canary: fd9704f0-f701-4880-b94d-1ebc0accedfd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1593: a term comes off a command's output column, removed or replaced, for the callers who
may put it on one: its author, a steward of its own domain, or the org's glossary owner."""

# Requirements: REQ-1159, REQ-1593

from __future__ import annotations

import types
from typing import Any, cast

import pytest

import provisa.api.app as appmod
from provisa.api.admin import glossary_router
from provisa.api.errors import ApiError
from provisa.core.models import Column, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import tracked_functions, tracked_webhooks
from tests.unit.test_term_command_links import NOTIFY, REFRESH, _term, org  # noqa: F401

pytestmark = pytest.mark.asyncio

COLUMN = "region"
OUTPUTS = [{"name": COLUMN, "type": "varchar"}]
RIGHTS = ["command_execution", "glossary_read", "glossary_rw"]


def _role(role_id: str, domains: list[str], *more: str) -> dict:
    return {
        "id": role_id,
        "capabilities": [*RIGHTS, *more],
        "domain_access": domains,
        "own_domain_access": domains,
    }


ROLES = {
    "sales": _role("sales", ["sales"]),
    "both": _role("both", ["sales", "finance"]),
    "owner": _role("owner", ["sales"], "org_glossary_rw"),
    "finance": _role("finance", ["finance"]),
    # Reads finance and calls its commands, and curates nothing there.
    "finance_reader": _role("finance_reader", ["finance"])
    | {"capabilities": ["command_execution", "glossary_read"]},
}
COMMANDS = pytest.mark.parametrize("command", [REFRESH, NOTIFY], ids=["function", "webhook"])


class _Request:
    """A request of ``user`` acting in ``role`` (``+`` joins several), its JSON body ``body``."""

    def __init__(self, role: str, user: str = "u1", body: dict | None = None) -> None:
        held = role.split("+")
        identity = types.SimpleNamespace(user_id=user, roles=held, acting_roles=held)
        self.state = types.SimpleNamespace(identity=identity, active_org_id="acme", role=held[0])
        self._body = body

    async def json(self) -> dict | None:
        return self._body


async def _put(role: str, command: str, term_id: int) -> dict:
    request = cast(Any, _Request(role, body={"term_id": term_id}))
    return await glossary_router.ground_command_column(request, command, COLUMN)


async def _take_off(role: str, command: str, user: str = "u1") -> dict:
    return await glossary_router.unground_command_column(
        cast(Any, _Request(role, user)), command, COLUMN
    )


@pytest.fixture
async def db(org, monkeypatch):  # noqa: F811
    """The sales function and webhook, each declaring one output column, and the roles above."""
    called = {
        name: {"name": name, "domain_id": "sales", "kind": "mutation", "arguments": []}
        | {"visible_to": list(ROLES)}
        for name in (REFRESH, NOTIFY)
    }
    monkeypatch.setattr(appmod.state, "roles", ROLES)
    monkeypatch.setattr(appmod.state, "tracked_functions", {REFRESH: called[REFRESH]})
    monkeypatch.setattr(appmod.state, "tracked_webhooks", {NOTIFY: called[NOTIFY]})
    async with org.acquire() as conn:
        await conn.execute_core(
            tracked_functions.update()
            .where(tracked_functions.c.name == REFRESH)
            .values(output_columns=OUTPUTS)
        )
        await conn.execute_core(
            tracked_webhooks.update()
            .where(tracked_webhooks.c.name == NOTIFY)
            .values(inline_return_type=OUTPUTS)
        )
    return org


async def _held(db: Any, command: str) -> int | None:
    async with db.acquire() as conn:
        term = (await glossary_repo.command_column_terms(conn, command)).get(COLUMN)
    return None if term is None else term["id"]


async def _on_column(db: Any, command: str, whose: str) -> int:
    """A term on the command's column: of domain ``whose``, of a finance table's column too
    (``finance table``), or of sales and written by someone else (``another steward``)."""
    async with db.acquire() as conn:
        if whose == "finance table":
            table_id = await table_repo.upsert(
                conn,
                Table(
                    source_id="pg",
                    domain_id="finance",
                    schema_name="public",
                    table_name="ledger",
                    columns=[Column(name="ledger_area", visible_to=[], data_type="text")],
                ),
            )
            assert table_id is not None
            term = await glossary_repo.get_term_by_ref(conn, table_id, "ledger_area")
            assert term is not None
            term_id = term["id"]
        else:
            authored = whose == "another steward"
            term_id = await _term(conn, "area", domain="sales" if authored else whose)
            if authored:
                await glossary_repo.add_expert(conn, term_id, "u2", kind="author")
        await glossary_repo.ground_command_column(conn, term_id, command, COLUMN)
    return term_id


OTHERS = pytest.mark.parametrize("whose", ["finance", "*", "finance table", "another steward"])


@COMMANDS
@OTHERS
async def test_a_steward_does_not_take_off_a_term_it_may_not_put_on(db, command, whose):
    term_id = await _on_column(db, command, whose)
    with pytest.raises(ApiError) as refused:
        await _take_off("sales", command)
    assert refused.value.status_code == 403
    assert await _held(db, command) == term_id


@COMMANDS
@OTHERS
async def test_a_steward_does_not_replace_a_term_it_may_not_put_on(db, command, whose):
    term_id = await _on_column(db, command, whose)
    async with db.acquire() as conn:
        own = await _term(conn, "sales region")
    with pytest.raises(ApiError) as refused:
        await _put("sales", command, own)
    assert refused.value.status_code == 403
    assert await _held(db, command) == term_id


@COMMANDS
@pytest.mark.parametrize(
    ("whose", "role", "user"),
    [
        ("sales", "sales", "u1"),
        ("finance", "both", "u1"),
        ("finance table", "both", "u1"),
        ("*", "owner", "u1"),
        ("another steward", "sales", "u2"),
    ],
)
async def test_the_terms_own_steward_takes_it_off(db, command, whose, role, user):
    await _on_column(db, command, whose)
    assert await _take_off(role, command, user) == {"ok": True}
    assert await _held(db, command) is None


@COMMANDS
async def test_a_steward_puts_on_replaces_and_takes_off_its_own_terms(db, command):
    async with db.acquire() as conn:
        first, second = await _term(conn, "area"), await _term(conn, "zone")
    for term_id in (first, first, second):
        assert await _put("sales", command, term_id) == {"ok": True}
        assert await _held(db, command) == term_id
    assert await _take_off("sales", command) == {"ok": True}
    with pytest.raises(ApiError) as gone:
        await _take_off("sales", command)
    assert (gone.value.status_code, gone.value.code) == (404, "glossary.ref_not_found")


@pytest.fixture
async def finance_command(db, monkeypatch):
    """The sales function moved to finance, its column meaning a term of no declared domain, as
    accepting a classification leaves one: the command's domain is the only one the term has."""
    moved = appmod.state.tracked_functions[REFRESH] | {"domain_id": "finance"}
    monkeypatch.setattr(appmod.state, "tracked_functions", {REFRESH: moved})
    async with db.acquire() as conn:
        await conn.execute_core(
            tracked_functions.update()
            .where(tracked_functions.c.name == REFRESH)
            .values(domain_id="finance")
        )
        term_id = await glossary_repo._find_or_create_term(conn, "tax id", "finance")
        await glossary_repo.ground_command_column(conn, term_id, REFRESH, COLUMN)
    return term_id


async def test_a_term_with_only_the_commands_domain_is_judged_by_it(db, finance_command):
    """Curating sales and reading finance is not curating finance."""
    async with db.acquire() as conn:
        own = await _term(conn, "sales region")
    for act in (
        _take_off("finance_reader+sales", REFRESH),
        _put("finance_reader+sales", REFRESH, own),
    ):
        with pytest.raises(ApiError) as refused:
            await act
        assert (refused.value.status_code, refused.value.code) == (403, "auth.domain_denied")
        assert await _held(db, REFRESH) == finance_command
    assert await _take_off("finance", REFRESH) == {"ok": True}
    assert await _held(db, REFRESH) is None
