# Copyright (c) 2026 Kenneth Stott
# Canary: 4dc03feb-a36d-47ac-b57a-bd2a63378ea9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Bringing a materialized view into an environment asks the right to materialize it (REQ-2516).

A merge, a pull and a deploy, and an undo, a redo and an approval, which load a model too, ask the
person who does it for ``materialize_view`` in the environment changed: in the domain of each view
they bring in materialized, make materialized or give another query, and of every table it reads.
Without it the load is refused whole, naming the views and the domains. Each goes through its route
here, over the real store of two environments; only the repository and the rebuild are not real.
"""

# Requirements: REQ-2516, REQ-1490, REQ-1496, REQ-1504, REQ-1547

from __future__ import annotations

import copy
import types
from typing import Any

import pytest
from sqlalchemy import delete, insert

import provisa.api.app as appmod
from provisa.api.admin import environments_router as er
from provisa.api.admin.env_rights import EnvRights
from provisa.api.errors import ApiError
from provisa.codesource.columns import COLUMN_TRANSFORM
from provisa.core import env_approvals, env_files, env_repo
from provisa.core.env_deploy import deploy_tree
from provisa.core.env_project import project
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import domains, registered_tables, sources, tracked_functions
from tests.unit.test_library_tags_stay_with_their_environment import envs  # noqa: F401 -- fixture

ORG = "default"
CODE = "environments.materialize_view_required"
DOORS = ["merge", "pull", "deploy", "undo", "redo", "approve"]

SQL = "SELECT id, status FROM sales.orders"
OTHER_SQL = "SELECT id FROM sales.orders"
FINANCE_SQL = "SELECT id FROM finance.ledger"


def _role(role_id: str, *capabilities: str, within: tuple[str, ...] = ("*",)) -> dict:
    return {
        "id": role_id,
        "capabilities": list(capabilities),
        "domain_access": list(within),
        "own_domain_access": list(within),
    }


#: ``manager`` may do everything to an environment and author views, and not materialize one.
ROLES = {
    r["id"]: r
    for r in (
        _role("manager", "environment_management", "create_view", "table_registration"),
        _role("sales_materializer", "materialize_view", within=("sales",)),
        _role("materializer", "materialize_view"),
    )
}


def _view(sql: str = SQL, name: str = "v_new", **kw: Any) -> dict[str, Any]:
    return {
        "source_id": DERIVED_SOURCE_ID,
        "domain_id": "sales",
        "schema_name": "views",
        "table_name": name,
        "view_sql": sql,
        "materialize": True,
        **kw,
    }


#: What prod holds, and what is brought to it, where that materializes a view.
CHANGES: dict[str, tuple[list[dict], list[dict]]] = {
    "created": ([], [_view()]),
    "made materialized": ([_view(materialize=False)], [_view()]),
    "another query": ([_view()], [_view(OTHER_SQL)]),
}


def _entity_view(kind: str) -> dict[str, Any]:
    """The registration of the entity ``party``'s view of ``kind``, materialized."""
    from provisa.entities.served import VIEW_SCHEMA, entity_view

    view = entity_view(kind, "party")
    return _view(
        name=view.table_name, alias=view.alias, domain_id=view.domain_id, schema_name=VIEW_SCHEMA
    )


def _answers(value: Any) -> Any:
    async def _answer(*_args: Any, **_kwargs: Any) -> Any:
        return value

    return _answer


def _request(role_id: str) -> Any:
    identity = types.SimpleNamespace(user_id="u1", roles=[role_id], acting_roles=[role_id])
    return types.SimpleNamespace(
        headers={},
        state=types.SimpleNamespace(identity=identity, active_org_id=ORG, role=role_id),
    )


class _Moves:
    """prod, dev, and every way of bringing dev's model to prod."""

    def __init__(self, prod: Any, dev: Any, platform: Any, monkeypatch: Any) -> None:
        self.prod, self.dev, self.platform = prod, dev, platform
        self.monkeypatch = monkeypatch

    async def hold(self, held: list[dict], brought: list[dict]) -> None:
        for store, views in ((self.prod, held), (self.dev, brought)):
            async with store.acquire() as conn:
                await conn.execute_core(
                    delete(registered_tables).where(
                        registered_tables.c.source_id == DERIVED_SOURCE_ID
                    )
                )
                for view in views:
                    await conn.execute_core(insert(registered_tables).values(**view))
        tree = await self.model(self.dev)
        self.monkeypatch.setattr(env_files, "load", lambda _files: copy.deepcopy(tree))

    async def model(self, store: Any = None) -> dict[str, dict[str, Any]]:
        store = store or self.prod
        async with store.acquire() as conn:
            return await project(conn, store.search_path)

    async def through(self, door: str, role_id: str) -> dict:
        request: Any = _request(role_id)
        if door == "deploy":
            return await er.deploy_into_environment(request, ORG, "prod", er.DeployBody(ref="dev"))
        if door == "undo":
            return await er.undo_environment(request, ORG, "prod")
        if door == "redo":
            return await er.redo_environment(request, ORG, "prod")
        if door == "pull":
            return await er.pull_environment(request, ORG, "prod")
        if door == "merge":
            body = er.MergeBody(from_env="dev", message="done")
            return await er.merge_into_environment(request, ORG, "prod", body)
        asked = await env_approvals.request_merge(
            self.platform, self.prod, ORG, source_env="dev", target_env="prod", requested_by="dev"
        )
        return await er.decide_merge_request(request, ORG, asked["id"], er.DecideBody(approve=True))


@pytest.fixture
async def moves(control_plane, envs, monkeypatch) -> _Moves:  # noqa: F811
    monkeypatch.setattr(appmod.state, "roles", ROLES, raising=False)
    row = {
        "deployed_sha": "b" * 40,
        "redo_sha": "c" * 40,
        "origin_sha": None,
        "deployed_stamp": None,
    }
    for name, value in (
        ("_guard", "u1"),
        ("_guard_decision", "u1"),
        ("_guard_within", "u1"),
        ("get_env", None),
        ("_confined", None),
        ("_known", row),
        ("_member_count", 2),
        ("_remote_of", "https://git.example/acme.git"),
        ("_remotely", None),
        ("_audit", None),
        ("_land", None),
        ("_squash", None),
        ("_refresh", "uncached"),
    ):
        monkeypatch.setattr(er, name, _answers(value))
    prod, dev = envs
    monkeypatch.setattr(er, "_admin_pool", lambda: control_plane.platform)
    monkeypatch.setattr(env_approvals, "is_protected", _answers(False))
    monkeypatch.setattr("provisa.core.env_store.set_position", _answers(None))
    monkeypatch.setattr("provisa.api.admin.orgs_router._org_model_db", _answers(prod))
    synced = {"local": "b" * 40, "remote": "d" * 40, "behind": 1, "diverged": False}
    for name, value in (
        ("resolve_sha", "a" * 40),
        ("files_at", {}),
        ("parent_of", "a" * 40),
        ("step_toward", "c" * 40),
        ("merge_base", None),
        ("sync_state", synced),
    ):
        monkeypatch.setattr(env_repo, name, lambda *_a, _value=value: _value)
    for store in (prod, dev):
        async with store.acquire() as conn:
            for domain in ("sales", "finance", "entities"):
                # The schema of prod seeds the entities domain; dev's is laid out empty.
                await conn.upsert(domains, {"id": domain}, index_elements=["id"], update_columns=[])
            for source, kind in (("pg", "postgresql"), (DERIVED_SOURCE_ID, "derived")):
                await conn.execute_core(insert(sources).values(id=source, type=kind))
            for name, domain in (("orders", "sales"), ("ledger", "finance")):
                await conn.execute_core(
                    insert(registered_tables).values(
                        source_id="pg", domain_id=domain, schema_name="public", table_name=name
                    )
                )
    return _Moves(prod, dev, control_plane.platform, monkeypatch)


async def _refused(moves: _Moves, door: str, role_id: str, *named: str) -> None:
    """``role_id`` is refused through ``door``, told of ``named``, and prod is as it was."""
    before = await moves.model()
    with pytest.raises(ApiError) as refused:
        await moves.through(door, role_id)
    assert (refused.value.status_code, refused.value.code) == (403, CODE)
    assert "'materialize_view'" in refused.value.detail
    for name in named:
        assert name in refused.value.detail
    # Each named as "view (domain, domain)": the text in the reader's language is given both.
    split = [name.removesuffix(")").split(" (") for name in named]
    assert refused.value.params == {
        "views": sorted(view for view, _ in split),
        "domains": sorted({domain for _, within in split for domain in within.split(", ")}),
    }
    assert await moves.model() == before


def _brought(tree: dict[str, dict[str, Any]], name: str = "v_new") -> dict[str, Any]:
    [body] = [b for b in tree.values() if b.get("table_name") == name]
    return body


# -- what asks for it --------------------------------------------------------------------------


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("door", DOORS)
async def test_it_is_asked_of_the_person_who_does_it(moves, door, change):
    held, brought = CHANGES[change]
    await moves.hold(held, brought)

    await _refused(moves, door, "manager", "v_new (sales)")

    await moves.through(door, "sales_materializer")
    landed = _brought(await moves.model())
    assert (landed["view_sql"], landed["materialize"]) == (brought[0]["view_sql"], True)


@pytest.mark.parametrize("door", ["merge", "pull", "deploy"])
async def test_it_is_asked_in_the_domain_of_every_table_the_view_reads(moves, door):
    """Through a plain view the same load brings, too."""
    await moves.hold(
        [],
        [
            _view(FINANCE_SQL, "v_direct"),
            _view(FINANCE_SQL, "v_plain", materialize=False),
            _view("SELECT id FROM sales.v_plain", "v_through"),
            _view(name="v_own"),
        ],
    )

    await _refused(
        moves,
        door,
        "sales_materializer",
        "v_direct (finance, sales)",
        "v_through (finance, sales)",
    )
    with pytest.raises(ApiError) as refused:
        await moves.through(door, "sales_materializer")
    assert "v_own" not in refused.value.detail and "v_plain" not in refused.value.detail

    await moves.through(door, "materializer")
    assert _brought(await moves.model(), "v_through")["materialize"] is True


async def test_a_view_brought_in_retired_is_asked_for_too(moves):
    """Restoring a table asks no right to materialize, so it is asked as the view comes in."""
    await moves.hold([], [_view(retired=True)])
    await _refused(moves, "deploy", "manager", "v_new (sales)")


async def test_a_golden_record_brought_in_materialized_is_asked_for(moves):
    """It is a plain view (REQ-2281), unlike an entity's stored ones."""
    golden = _entity_view("golden")
    await moves.hold([{**golden, "materialize": False}], [golden])
    await _refused(moves, "deploy", "manager", f"{golden['table_name']} (entities, sales)")


async def test_a_view_generated_no_more_is_asked_for_as_a_new_one(moves):
    """REQ-2281: a merge that ends a view's generation makes it a person's own, its SQL the same."""
    entity = {"entity": "party", "made_by": "ann", "made_at": "2026-12-30T10:00:00+00:00"}
    generated = _view(golden_record=entity)
    await moves.hold([generated], [_view()])
    await _refused(moves, "merge", "manager", "v_new (sales)")
    await moves.through("merge", "sales_materializer")
    assert "golden_record" not in _brought(await moves.model())


async def test_a_view_applying_a_column_transform_is_asked_for_undeclared(moves):
    """It is landed, declared materialized or not (REQ-2131), so its registration asks too."""
    for store in (moves.prod, moves.dev):
        async with store.acquire() as conn:
            await conn.execute_core(
                insert(tracked_functions).values(
                    name="label", domain_id="sales", impl_kind=COLUMN_TRANSFORM
                )
            )
    applying = _view("SELECT label(status) AS l FROM sales.orders", materialize=False)
    await moves.hold([], [applying])
    await _refused(moves, "deploy", "manager", "v_new (sales)")
    await moves.hold([applying], [applying])
    await moves.through("deploy", "manager")


async def test_a_merge_scoped_around_the_view_asks_nothing(moves):
    await moves.hold([], [_view()])
    [path] = [p for p in await moves.model() if p.endswith("sales/domain.yaml")]
    body = er.MergeBody(from_env="dev", message="done", selection=[path])
    request: Any = _request("manager")
    assert (await er.merge_into_environment(request, ORG, "prod", body))["applied"] is True


@pytest.mark.parametrize(
    ("source", "target", "refused"), [("dev", "prod", True), ("prod", "dev", False)]
)
async def test_the_right_is_the_one_held_in_the_environment_changed(
    moves, monkeypatch, source, target, refused
):
    """REQ-1539: the same person materializes in dev, and not in prod."""
    await moves.hold([_view()], [_view(OTHER_SQL)])
    roles = {
        "prod": {"keeper": _role("keeper", "environment_management")},
        "dev": {"keeper": _role("keeper", "environment_management", "materialize_view")},
    }

    async def _rights_in(request: Any, _org_id: str, env: str) -> EnvRights:
        return EnvRights(request.state.identity, roles[env])

    monkeypatch.setattr(er, "_rights_in", _rights_in)
    request: Any = _request("keeper")
    body = er.MergeBody(from_env=source, message="done")
    if refused:
        with pytest.raises(ApiError) as answer:
            await er.merge_into_environment(request, ORG, target, body)
        assert answer.value.code == CODE
    else:
        await er.merge_into_environment(request, ORG, target, body)
        assert _brought(await moves.model(moves.dev))["view_sql"] == SQL


async def test_a_load_handed_nobodys_right_writes_nothing(moves):
    await moves.hold([], [_view()])
    before = await moves.model()
    with pytest.raises(RuntimeError, match="v_new"):
        await deploy_tree(moves.prod, ORG, None, await moves.model(moves.dev), ref="test")
    assert await moves.model() == before


# -- what does not -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("held", "brought"),
    [
        ([], [_view(materialize=False)]),
        ([_view(materialize=False)], [_view(OTHER_SQL, materialize=False)]),
        ([_view()], [_view()]),
        ([_view()], [_view(description="Orders.")]),
        ([_view()], [_view(materialize=False)]),
        ([_view()], []),
    ],
    ids=["plain", "plain changed", "unchanged", "described", "made plain", "absent"],
)
@pytest.mark.parametrize("door", DOORS)
async def test_a_load_that_materializes_nothing_asks_nothing(moves, door, held, brought):
    await moves.hold(held, brought)
    await moves.through(door, "manager")


async def test_what_provisa_generates_asks_nothing(moves):
    """An entity's stored views and a domain's library tables come with the entity and the domain."""
    from provisa.reference_library import domain_tables

    kind = domain_tables.DOCUMENTS
    library = _view(
        domain_tables.view_sql(kind, "sales"),
        domain_tables.table_name(kind, "sales"),
        schema_name=domain_tables.VIEW_SCHEMA,
    )
    await moves.hold([], [library, _entity_view("hub"), _entity_view("values")])
    await moves.through("deploy", "manager")
    for view in (library, _entity_view("hub"), _entity_view("values")):
        assert _brought(await moves.model(), view["table_name"])["materialize"] is True


@pytest.mark.parametrize("door", ["merge", "pull", "deploy"])
async def test_proposing_to_a_protected_environment_asks_nothing(moves, monkeypatch, door):
    """The approval is the write (REQ-1504), so its approver is asked."""
    await moves.hold([], [_view()])
    monkeypatch.setattr(env_approvals, "is_protected", _answers(True))
    answer = await moves.through(door, "manager")
    assert (answer["applied"], answer["requires_approval"]) == (False, True)


async def test_a_refused_approval_leaves_the_request_waiting(moves):
    await moves.hold([], [_view()])
    asked = await env_approvals.request_merge(
        moves.platform, moves.prod, ORG, source_env="dev", target_env="prod", requested_by="dev"
    )
    approve = er.DecideBody(approve=True)
    refusing: Any = _request("manager")
    with pytest.raises(ApiError) as refused:
        await er.decide_merge_request(refusing, ORG, asked["id"], approve)
    assert refused.value.code == CODE
    waiting = await env_approvals.get_request(moves.platform, ORG, asked["id"])
    assert waiting is not None and waiting["state"] == env_approvals.REQUESTED
    holding: Any = _request("materializer")
    decided = await er.decide_merge_request(holding, ORG, asked["id"], approve)
    assert decided["request"]["state"] == env_approvals.APPLIED
