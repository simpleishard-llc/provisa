# Copyright (c) 2026 Kenneth Stott
# Canary: fd32d7e8-c2ce-49eb-bd3f-9da327a9b412
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2178: a steward links a term to the commands that carry it out. The link is kept with the
term's other links, told with the term, with the command and by term discovery, only to a reader
whose role may call the command, and it grounds nothing."""

# Requirements: REQ-2178

from __future__ import annotations

import types
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from sqlalchemy import delete, insert, select, update

import provisa.api.app as appmod
from provisa.api import search_commands
from provisa.api.admin import glossary_router
from provisa.api.admin.read_rights import reader_for_request
from provisa.api.errors import ApiError
from provisa.core.models import Column, Table
from provisa.core.repositories import function as function_repo
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_commands,
    glossary_terms,
    sources,
    tracked_functions,
    tracked_webhooks,
)
from tests.role_state import RoleState

pytestmark = pytest.mark.asyncio

SCHEMA = "org_default"
REFRESH = "refresh_customer_360"
NOTIFY = "notify_customer"
CLOSE = "close_books"
COMMANDS = {REFRESH: "sales", CLOSE: "finance"}

ROLES = {
    "runner": {
        "id": "runner",
        "capabilities": ["command_execution", "glossary_read", "glossary_rw"],
        "domain_access": ["sales"],
        "own_domain_access": ["sales"],
    },
    "reader": {
        "id": "reader",
        "capabilities": ["glossary_read", "glossary_rw"],
        "domain_access": ["sales"],
        "own_domain_access": ["sales"],
    },
}


def _command(name: str, domain: str) -> dict:
    return {
        "name": name,
        "domain_id": domain,
        "kind": "mutation",
        "visible_to": ["runner"],
        "arguments": [],
    }


def _request(role_id: str) -> Any:
    identity = types.SimpleNamespace(user_id="u1", roles=[role_id], acting_roles=[role_id])
    return cast(
        Any,
        types.SimpleNamespace(
            state=types.SimpleNamespace(identity=identity, active_org_id="acme", role=role_id)
        ),
    )


@pytest.fixture
async def org(control_plane, monkeypatch):
    """Two domains; a command in each and a webhook in sales, all assigned to ``runner``, which
    acts in sales alone; ``reader`` reads the same glossary and may call nothing."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for domain_id in ("sales", "finance"):
            await conn.execute_core(insert(domains).values(id=domain_id))
        for name, domain in COMMANDS.items():
            await conn.execute_core(insert(tracked_functions).values(name=name, domain_id=domain))
        await conn.execute_core(insert(tracked_webhooks).values(name=NOTIFY, domain_id="sales"))
    state = appmod.state
    for name, value in {
        "tenant_db": db,
        "model_db": db,
        "roles": ROLES,
        "tracked_functions": {n: _command(n, d) for n, d in COMMANDS.items()},
        "tracked_webhooks": {NOTIFY: _command(NOTIFY, "sales")},
        "role_build_inputs": {"withdrawn_tables": []},
    }.items():
        monkeypatch.setattr(state, name, value, raising=False)
    monkeypatch.setattr("provisa.core.domain_policy.single_domain", lambda: False)

    async def _pool():
        return db

    async def _notify(org_id: str, reason: str) -> None:
        return None

    monkeypatch.setattr(glossary_router, "_pool", _pool)
    monkeypatch.setattr(glossary_router, "_notify", _notify)
    return db


async def _term(conn: Any, name: str, *, approved: bool = True, domain: str = "sales") -> int:
    term_id = await glossary_repo.create_abstract_term(
        conn, name, definition=f"What {name} means.", domains={domain}
    )
    if approved:
        await glossary_repo.approve_term(conn, term_id, by=None)
    return term_id


async def _table(conn: Any, column: str = "customer_name") -> int:
    table_id = await table_repo.upsert(
        conn,
        Table(
            source_id="pg",
            domain_id="sales",
            schema_name="public",
            table_name="customers",
            columns=[Column(name=column, visible_to=[], data_type="text")],
        ),
    )
    assert table_id is not None
    return table_id


async def _changed(conn: Any, term_id: int) -> datetime:
    return (
        await conn.execute_core(
            select(glossary_terms.c.changed_at).where(glossary_terms.c.id == term_id)
        )
    ).scalar_one()


async def _links(conn: Any) -> list[tuple[int, str]]:
    t = glossary_term_commands
    rows = await conn.execute_core(
        select(t.c.term_id, t.c.command_name).order_by(t.c.term_id, t.c.command_name)
    )
    return [tuple(r) for r in rows.fetchall()]


def _agents_state(db: Any) -> Any:
    return RoleState(
        contexts={r: object() for r in ROLES},
        model_db=db,
        tenant_db=db,
        roles=ROLES,
        tracked_functions={n: _command(n, d) for n, d in COMMANDS.items()},
        tracked_webhooks={NOTIFY: _command(NOTIFY, "sales")},
    )


# --- the link ------------------------------------------------------------------------------------


async def test_a_link_is_told_with_the_term_and_with_the_command(org):
    async with org.acquire() as conn:
        term_id = await _term(conn, "refresh customer 360")
    await glossary_router.link_term_command(_request("runner"), term_id, REFRESH)
    async with org.acquire() as conn:
        term = await glossary_repo.get_term(conn, term_id)
        assert term is not None
        assert term["commands"] == [REFRESH]
        assert term["command_refs"] == []
    of_command = await glossary_router.command_column_terms(_request("runner"), REFRESH)
    assert of_command == {
        "terms": {},
        "carries_out": [{"id": term_id, "name": "refresh customer 360"}],
    }


async def test_writing_and_removing_a_link_sets_changed_at_only_when_it_changes_the_term(org):
    old = datetime(2020, 1, 1, tzinfo=UTC)

    async def back() -> None:
        await conn.execute_core(
            update(glossary_terms).where(glossary_terms.c.id == term_id).values(changed_at=old)
        )

    async with org.acquire() as conn:
        term_id = await _term(conn, "close of day")
        await back()
        kept = await _changed(conn, term_id)
        await glossary_repo.link_command(conn, term_id, REFRESH)
        assert await _changed(conn, term_id) > kept
        await back()
        await glossary_repo.link_command(conn, term_id, REFRESH)
        assert await _changed(conn, term_id) == kept
        assert await _links(conn) == [(term_id, REFRESH)]
        assert await glossary_repo.unlink_command(conn, term_id, REFRESH)
        assert await _changed(conn, term_id) > kept
        await back()
        assert not await glossary_repo.unlink_command(conn, term_id, REFRESH)
        assert await _changed(conn, term_id) == kept


async def test_a_link_grounds_nothing_and_leaves_the_terms_role_and_domains(org):
    async with org.acquire() as conn:
        term_id = await _term(conn, "close of day")
        await glossary_repo.link_command(conn, term_id, CLOSE)
        term = await glossary_repo.get_term(conn, term_id)
        assert term is not None
        assert (term["grounding"], term["is_abstract"]) == ("not_grounded", True)
        assert term["domains"] == ["sales"]
        assert await glossary_repo.term_role(conn, term_id) == "concept"
        assert term_id not in (await glossary_repo.agent_visible(conn)).named


async def test_a_term_that_does_not_exist_takes_no_link(org):
    async with org.acquire() as conn:
        with pytest.raises(glossary_repo.TermNotFound):
            await glossary_repo.link_command(conn, 9999, REFRESH)


async def test_a_command_deleted_takes_its_links_and_so_does_a_term_removed(org):
    from provisa.core.repositories.integrity import ObjectRef, remove_parts

    async with org.acquire() as conn:
        day, refresh = await _term(conn, "close of day"), await _term(conn, "refresh")
        for term_id in (day, refresh):
            for name in (REFRESH, NOTIFY):
                await glossary_repo.link_command(conn, term_id, name)
        assert await function_repo.delete_function(conn, REFRESH)
        assert await _links(conn) == [(day, NOTIFY), (refresh, NOTIFY)]
        await remove_parts(conn, ObjectRef("glossary_term", day))
        assert await _links(conn) == [(refresh, NOTIFY)]
        assert await function_repo.delete_webhook(conn, NOTIFY)
        assert await _links(conn) == []


async def test_a_retired_term_keeps_its_link_and_is_not_told_with_the_command(org):
    """Deleting a term retires it (REQ-2248): what it held is its record, its links with it."""
    async with org.acquire() as conn:
        term_id = await _term(conn, "close of day")
        await glossary_repo.link_command(conn, term_id, REFRESH)
        assert await glossary_repo.delete_term(conn, term_id)
        assert await _links(conn) == [(term_id, REFRESH)]
        assert await glossary_repo.terms_of_command(conn, REFRESH) == []


async def test_a_linked_term_that_loses_its_last_column_is_kept_out_of_service(org):
    """The link is a steward's work, as a named expert is: the term is deprecated, not deleted, and
    the column's removal says so first."""
    from provisa.api.admin.column_dependents import _glossary_dependents

    async with org.acquire() as conn:
        table_id = await _table(conn)
        term = await glossary_repo.get_term_by_ref(conn, table_id, "customer_name")
        assert term is not None
        await glossary_repo.link_command(conn, term["id"], REFRESH)
        [told] = await _glossary_dependents(
            conn, table_id, "customer_name", reader_for_request(_request("runner"))
        )
        assert "kept but taken out of service" in told.detail
        await _table(conn, "other")
        kept = await glossary_repo.get_term(conn, term["id"])
        assert kept is not None
        assert kept["deprecated"] and kept["commands"] == [REFRESH]


# --- who may write and read it -------------------------------------------------------------------


async def test_a_steward_links_and_unlinks_a_command_and_a_webhook(org):
    async with org.acquire() as conn:
        term_id = await _term(conn, "refresh customer 360")
    for name in (REFRESH, NOTIFY):
        await glossary_router.link_term_command(_request("runner"), term_id, name)
    shown = await glossary_router.get_term(_request("runner"), term_id)
    assert shown["commands"] == [NOTIFY, REFRESH]
    await glossary_router.unlink_term_command(_request("runner"), term_id, NOTIFY)
    with pytest.raises(ApiError) as gone:
        await glossary_router.unlink_term_command(_request("runner"), term_id, NOTIFY)
    assert (gone.value.status_code, gone.value.code) == (404, "glossary.ref_not_found")
    async with org.acquire() as conn:
        assert await _links(conn) == [(term_id, REFRESH)]


@pytest.mark.parametrize(
    ("role", "command"), [("reader", REFRESH), ("runner", CLOSE), ("runner", "no_such_command")]
)
async def test_a_command_the_steward_may_not_call_is_answered_as_missing(org, role, command):
    async with org.acquire() as conn:
        term_id = await _term(conn, "close of day")
    with pytest.raises(ApiError) as refused:
        await glossary_router.link_term_command(_request(role), term_id, command)
    assert (refused.value.status_code, refused.value.code) == (404, "actions.command_not_found")
    async with org.acquire() as conn:
        assert await _links(conn) == []


async def test_a_term_outside_the_stewards_domains_takes_no_link(org):
    async with org.acquire() as conn:
        term_id = await _term(conn, "close of day", domain="finance")
    with pytest.raises(ApiError) as refused:
        await glossary_router.link_term_command(_request("runner"), term_id, REFRESH)
    assert refused.value.status_code == 403


async def test_a_reader_is_told_only_of_what_it_may_read(org):
    async with org.acquire() as conn:
        term_id = await _term(conn, "refresh customer 360")
        hidden = await _term(conn, "ledger upkeep", domain="finance")
        for name in (REFRESH, NOTIFY, CLOSE):
            await glossary_repo.link_command(conn, term_id, name)
        await glossary_repo.link_command(conn, hidden, REFRESH)
    assert (await glossary_router.get_term(_request("runner"), term_id))["commands"] == [
        NOTIFY,
        REFRESH,
    ]
    assert (await glossary_router.get_term(_request("reader"), term_id))["commands"] == []
    told = await glossary_router.command_column_terms(_request("runner"), REFRESH)
    assert [t["id"] for t in told["carries_out"]] == [term_id]


_REGISTRAR = {
    "capabilities": ["command_execution", "table_registration", "view_governance", "glossary_read"],
    "domain_access": ["sales"],
    "own_domain_access": ["sales"],
}


@pytest.mark.parametrize(
    ("role", "told"),
    [
        ("assigned", [REFRESH]),  # and not CLOSE, assigned to it outside its domains
        ("outside", []),
        ("unassigned", []),
        ("no_execution", []),
    ],
)
async def test_a_columns_term_names_only_the_commands_its_reader_may_call(
    org, monkeypatch, role, told
):
    """REQ-1159: the column's term tells of a command's output columns, and REQ-2178 of the
    commands that carry it out, as the term's own detail does."""
    roles = {
        "assigned": _REGISTRAR | {"id": "assigned"},
        "outside": _REGISTRAR | {"id": "outside"},
        "unassigned": _REGISTRAR | {"id": "unassigned"},
        "no_execution": _REGISTRAR
        | {
            "id": "no_execution",
            "capabilities": [c for c in _REGISTRAR["capabilities"] if c != "command_execution"],
        },
    }
    assigned = {REFRESH: ["assigned", "no_execution"], CLOSE: ["assigned", "outside"]}
    monkeypatch.setattr(appmod.state, "roles", roles)
    monkeypatch.setattr(
        appmod.state,
        "tracked_functions",
        {n: _command(n, d) | {"visible_to": assigned[n]} for n, d in COMMANDS.items()},
    )
    async with org.acquire() as conn:
        table_id = await _table(conn)
        term = await glossary_repo.get_term_by_ref(conn, table_id, "customer_name")
        assert term is not None
        for name in COMMANDS:
            await glossary_repo.ground_command_column(conn, term["id"], name, "customer")
            await glossary_repo.link_command(conn, term["id"], name)
    by_ref = await glossary_router.term_for_ref(_request(role), table_id, "customer_name")
    detail = await glossary_router.get_term(_request(role), term["id"])
    for answer in (by_ref, detail):
        assert [r["command_name"] for r in answer["command_refs"]] == told
        assert answer["commands"] == told


# --- term discovery ------------------------------------------------------------------------------


async def test_an_agent_finds_the_command_from_its_approved_term(org):
    """REQ-2178's scenario: the term holds no data, so it is told as not grounded."""
    async with org.acquire() as conn:
        term_id = await _term(conn, "refresh customer 360")
        for name in (REFRESH, CLOSE):
            await glossary_repo.link_command(conn, term_id, name)
    [hit] = await search_commands.search_terms(_agents_state(org), "runner", "refresh customer 360")
    assert [c["name"] for c in hit["commands"]] == [REFRESH]
    assert (hit["id"], hit["status"], hit["grounding"]) == (term_id, "approved", "not_grounded")
    assert (hit["bindings"], hit["paths"]) == ([], [])
    rows = search_commands.terms_to_rows([hit])
    assert isinstance(rows[0]["commands"], str)
    assert search_commands.terms_from_rows(rows) == [hit]


async def test_a_role_that_may_not_call_the_command_is_not_told_of_it(org):
    async with org.acquire() as conn:
        table_id = await _table(conn)
        grounded = await glossary_repo.get_term_by_ref(conn, table_id, "customer_name")
        assert grounded is not None
        await glossary_repo.set_definition(conn, grounded["id"], "Who buys.")
        await glossary_repo.approve_term(conn, grounded["id"], by=None)
        await glossary_repo.link_command(conn, grounded["id"], REFRESH)
        process = await _term(conn, "customer refresh")
        await glossary_repo.link_command(conn, process, REFRESH)
    state = _agents_state(org)
    # Both approved terms are found (REQ-1387), neither naming the command.
    told = await search_commands.search_terms(state, "reader", "customer")
    assert {h["id"]: (h["grounding"], h["commands"]) for h in told} == {
        grounded["id"]: ("grounded", []),
        process: ("not_grounded", []),
    }
    assert REFRESH not in str(told)
    found = await search_commands.search_terms(state, "runner", "customer")
    assert {h["id"]: [c["name"] for c in h["commands"]] for h in found} == {
        grounded["id"]: [REFRESH],
        process: [REFRESH],
    }


async def test_a_link_shows_no_draft_no_withdrawn_term_and_none_of_another_domain(org):
    async with org.acquire() as conn:
        draft = await _term(conn, "refresh draft", approved=False)
        retired = await _term(conn, "refresh retired")
        elsewhere = await _term(conn, "refresh ledger", domain="finance")
        unlinked = await _term(conn, "refresh unlinked")
        for term_id in (draft, retired, elsewhere):
            await glossary_repo.link_command(conn, term_id, REFRESH)
        await glossary_repo.retire_term(conn, retired, reason="merged", successor=None, by=None)
    # The approved term with no link is found on its own account (REQ-1387), naming no command.
    [hit] = await search_commands.search_terms(_agents_state(org), "runner", "refresh")
    assert (hit["id"], hit["commands"]) == (unlinked, [])


async def test_the_limit_counts_only_the_terms_the_caller_may_read(org):
    """A term of another domain, first by name, takes no place of the one the caller reads."""
    async with org.acquire() as conn:
        hidden = await _term(conn, "refresh a ledger", domain="finance")
        read = await _term(conn, "refresh customer 360")
        for term_id in (hidden, read):
            await glossary_repo.link_command(conn, term_id, REFRESH)
    found = await search_commands.search_terms(_agents_state(org), "runner", "refresh", limit=1)
    assert [h["id"] for h in found] == [read]


# --- an environment's tree -----------------------------------------------------------------------


async def test_an_environments_tree_carries_the_link_and_a_deploy_reads_it_back(org):
    from provisa.core.env_deploy import DeployError, _decompose, _existing_ids, _roles_after
    from provisa.core.env_merge import requirements
    from provisa.core.env_project import project

    async with org.acquire() as conn:
        term_id = await _term(conn, "refresh customer 360")
        await glossary_repo.link_command(conn, term_id, REFRESH)
        tree = await project(conn, SCHEMA)
        existing = await _existing_ids(conn, SCHEMA)
        roles = await _roles_after(conn, SCHEMA, tree)
        await conn.execute_core(delete(glossary_term_commands))
    [path] = [p for p, b in tree.items() if b.get("name") == "refresh customer 360"]
    assert tree[path]["commands"] == [{"command_name": REFRESH}]
    assert f"commands/{REFRESH}.yaml" in requirements(path, tree[path], tree)
    assert _decompose(tree, existing, roles)["glossary_term_commands"] == [
        {"term_id": term_id, "command_name": REFRESH}
    ]
    # A command Provisa ships has a file only while the org overrides its grant.
    tree[path]["commands"] = [{"command_name": "provisa.search_terms"}]
    [shipped] = _decompose(tree, existing, roles)["glossary_term_commands"]
    assert shipped["command_name"] == "provisa.search_terms"
    tree[path]["commands"] = [{"command_name": "nothing"}]
    with pytest.raises(DeployError, match="nothing"):
        _decompose(tree, existing, roles)
