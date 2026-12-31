# Copyright (c) 2026 Kenneth Stott
# Canary: 992d9a0e-eb9e-4eec-b844-31cd1d71595a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Materializing a view is a right of its own (REQ-2516).

A save that creates a view materialized, makes one materialized or changes a materialized one's
query needs ``materialize_view`` in the view's domain and in the domain of every table it reads.
Without it nothing is stored and the save waits as a request, which a holder of that right in those
domains decides. The control plane is real; only the build of the view and of the schemas is not.
"""

# Requirements: REQ-2516, REQ-434, REQ-1327, REQ-1318, REQ-1922

from __future__ import annotations

import types
from typing import Any

import pytest
from sqlalchemy import insert, select, update

import provisa.api.app as appmod
from provisa.api.admin.schema_mutation import Mutation
from provisa.api.admin.types import ColumnInput, TableInput
from provisa.api.errors import ApiError
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import (
    creation_requests,
    domains,
    registered_tables,
    sources,
    table_columns,
)
from provisa.security.rights import PLATFORM_RIGHTS, Capability
from tests.unit.table_version import as_read
from tests.unit.test_table_save_atomic import _served, plane  # noqa: F401 -- fixtures

QUEUED = "schema.creation_request_queued"
SQL = "SELECT id, status FROM sales.orders"


def _right() -> Any:
    from provisa.api.admin import materialize_right

    return materialize_right


def _role(*capabilities: str, domains: tuple[str, ...] = ("*",)) -> dict:
    return {
        "capabilities": list(capabilities),
        "domain_access": list(domains),
        "own_domain_access": list(domains),
    }


#: Every right of an organization but the one under test.
_ALL_BUT = sorted({c.value for c in Capability} - PLATFORM_RIGHTS - {"materialize_view"})

ROLES = {
    "editor": _role(*_ALL_BUT),
    "asker": _role("query_development", "materialize_view"),
    "developer": _role("create_view"),
    "sales_developer": _role("create_view", domains=("sales",)),
    "requester": _role("query_development"),
    "registrar": _role("table_registration"),
    "approver": _role("approve_view"),
    "sales_materializer": _role("create_view", "materialize_view", domains=("sales",)),
    "materializer": _role("materialize_view"),
    "org_admin": _role("create_view", "approve_view", "materialize_view", "table_registration"),
}


@pytest.fixture
async def org(plane, monkeypatch):  # noqa: F811 -- the fixture
    """Two domains, ``sales.orders`` and ``finance.ledger``, and the roles above."""
    monkeypatch.setattr(appmod.state, "roles", ROLES, raising=False)

    async def _addressed(_resolver, _org, role_ids):
        return []

    async def _quiet(_state):
        return False

    monkeypatch.setattr("provisa.api.admin.request_queue.resolve_addressees", _addressed)
    monkeypatch.setattr("provisa.api.admin.request_queue._mail_on", _quiet)
    # The table read an edit starts from says what the engine may write; there is no engine here.
    monkeypatch.setattr(appmod.state.federation_engine, "engine", None, raising=False)
    monkeypatch.setattr(
        "provisa.executor.write_capability.table_write_ops", lambda *_a, **_k: frozenset()
    )
    # A request is announced under its org; no org runtime is built here.
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "a")
    async with plane.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="finance"))
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
        for name, domain in (("orders", "sales"), ("ledger", "finance")):
            made = await conn.execute_core(
                insert(registered_tables)
                .values(source_id="pg", domain_id=domain, schema_name="public", table_name=name)
                .returning(registered_tables.c.id)
            )
            table_id = made.scalar_one()
            for column in ("id", "status"):
                await conn.execute_core(
                    insert(table_columns).values(
                        table_id=table_id, domain_id=domain, column_name=column, visible_to=[]
                    )
                )
    return plane


def _as(role: str, user: str | None = None) -> Any:
    identity = types.SimpleNamespace(
        user_id=user or f"{role}-user",
        roles=[role],
        acting_roles=[role],
        email=None,
        display_name=None,
    )
    request = types.SimpleNamespace(
        headers={}, state=types.SimpleNamespace(identity=identity, active_org_id="a", role=role)
    )
    return types.SimpleNamespace(context={"request": request})


def _view(**kw: Any) -> TableInput:
    return TableInput(
        **{
            "source_id": DERIVED_SOURCE_ID,
            "domain_id": "sales",
            "schema_name": "views",
            "table_name": "v_orders",
            "columns": [
                ColumnInput(name="id", data_type="integer", visible_to=[]),
                ColumnInput(name="status", data_type="varchar", visible_to=[]),
            ],
            "view_sql": SQL,
            **kw,
        }
    )


async def _register(role: str, **kw: Any) -> Any:
    return await Mutation().register_table(_as(role), _view(**kw))  # pyright: ignore


async def _update(db: Any, role: str, **kw: Any) -> Any:
    sent = await as_read(db, _view(**kw))
    return await Mutation().update_table(_as(role), sent)  # pyright: ignore


async def _stored(db: Any, name: str = "v_orders") -> dict | None:
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(registered_tables).where(registered_tables.c.table_name == name)
            )
        ).fetchone()
    return None if row is None else dict(row._mapping)


async def _requests(db: Any) -> list[dict]:
    async with db.acquire() as conn:
        rows = (await conn.execute_core(select(creation_requests))).fetchall()
    return [dict(r._mapping) for r in rows]


async def _waiting(db: Any, what: str, where: list[str]) -> dict:
    """The one request, checked to ask for ``what`` of a holder of the right in ``where``."""
    [row] = await _requests(db)
    assert (row["request_type"], row["capability"]) == (
        "materialized_view",
        "materialize_view",
    )
    assert (row["payload"]["_asked"], row["payload"]["_domains"]) == (what, where)
    assert row["status"] == "pending"
    return row


async def _approve(role: str, request_id: int, user: str | None = None) -> Any:
    from provisa.api.admin.creation_requests_router import approve_request

    return await approve_request(request_id, _as(role, user).context["request"])


# -- who may, and what is asked ---------------------------------------------------------------------


async def test_a_plain_view_asks_only_the_right_to_author_it(org):
    result = await _register("developer")
    assert (result.success, result.code == QUEUED) == (True, False), result.message
    assert (await _stored(org))["view_sql"] == SQL
    assert await _requests(org) == []


async def test_a_view_created_materialized_without_the_right_is_a_request(org):
    result = await _register("developer", materialize=True)
    assert result.code == QUEUED
    assert await _stored(org) is None
    row = await _waiting(org, "create", ["sales"])
    # Those who hold the right in the domains it asks, and no holder of approve_view alone.
    assert sorted(row["addressed_roles"]) == [
        "asker",
        "materializer",
        "org_admin",
        "sales_materializer",
    ]


async def test_a_holder_of_the_right_creates_it(org):
    result = await _register("sales_materializer", materialize=True)
    assert result.success and result.code != QUEUED, result.message
    assert (await _stored(org))["materialize"]


async def test_making_a_view_materialized_is_a_request(org):
    await _register("developer")
    result = await _update(org, "developer", materialize=True)
    assert result.code == QUEUED, result.message
    assert not (await _stored(org))["materialize"]
    await _waiting(org, "materialize", ["sales"])


async def test_changing_a_materialized_views_query_is_a_request(org):
    await _register("org_admin", materialize=True)
    changed = "SELECT id, status FROM sales.orders WHERE status = 'x'"
    result = await _update(org, "developer", materialize=True, view_sql=changed)
    assert result.code == QUEUED, result.message
    assert (await _stored(org))["view_sql"] == SQL
    row = await _waiting(org, "query", ["sales"])
    assert row["payload"]["view_sql"] == changed


async def _generated(db: Any) -> dict:
    """``v_orders`` as an entity generates it (REQ-2281), a plain view."""
    await _register("developer")
    async with db.acquire() as conn:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.table_name == "v_orders")
            .values(generated_kind="entity_hub")
        )
    stored = await _stored(db)
    assert stored is not None and stored["generated_kind"] == "entity_hub"
    return stored


async def test_making_a_generated_view_materialized_asks_the_right(org):
    """REQ-2281 leaves whether it is materialized to its steward, so the right is asked."""
    before = await _generated(org)
    result = await _update(org, "developer", materialize=True)
    assert result.code == QUEUED, result.message
    assert await _stored(org) == before
    await _waiting(org, "materialize", ["sales"])


@pytest.mark.parametrize("role", ["developer", "org_admin"])
async def test_a_generated_views_sql_stays_locked_when_it_is_made_materialized(org, role):
    """Whether or not the right is held: refused at once, not left as a request to be approved."""
    before = await _generated(org)
    changed = "SELECT id, status FROM sales.orders WHERE status = 'x'"
    result = await _update(org, role, materialize=True, view_sql=changed)
    assert (result.success, result.code) == (False, "schema.view_sql_from_entities")
    assert await _stored(org) == before
    assert await _requests(org) == []


async def test_an_edit_that_leaves_the_query_alone_asks_nothing(org):
    await _register("org_admin", materialize=True)
    result = await _update(org, "developer", materialize=True, description="Orders by status")
    assert result.success and result.code != QUEUED, result.message
    assert (await _stored(org))["description"] == "Orders by status"
    assert await _requests(org) == []


async def test_an_edit_of_a_view_applying_a_transform_asks_for_its_query_alone(org, monkeypatch):
    """It is landed, declared materialized or not (REQ-2131): its description is edited freely, and
    its query is a materialized view's."""
    from provisa.codesource.columns import COLUMN_TRANSFORM
    from provisa.core.schema_org import tracked_functions

    applying = "SELECT id, label(status) AS status FROM sales.orders"
    await _register("org_admin", view_sql=applying)
    assert not (await _stored(org))["materialize"]
    async with org.acquire() as conn:
        await conn.execute_core(
            insert(tracked_functions).values(
                name="label", domain_id="sales", impl_kind=COLUMN_TRANSFORM
            )
        )
    monkeypatch.setattr(
        appmod.state, "column_transforms", {"label": {"name": "label"}}, raising=False
    )
    other = applying + " WHERE id = 1"
    changed = await _update(org, "developer", view_sql=other)
    assert changed.code == QUEUED, changed.message
    await _waiting(org, "query", ["sales"])

    edited = await _update(org, "developer", view_sql=applying, description="Labelled")
    assert edited.success and edited.code != QUEUED, edited.message
    assert (await _stored(org))["description"] == "Labelled"
    assert len(await _requests(org)) == 1


async def test_making_a_materialized_view_plain_asks_nothing(org):
    await _register("org_admin", materialize=True)
    result = await _update(org, "developer", materialize=False)
    assert result.success and result.code != QUEUED, result.message
    assert not (await _stored(org))["materialize"]


# -- where it is asked ------------------------------------------------------------------------------


async def test_the_right_is_asked_in_the_domain_of_every_table_it_reads(org):
    joined = "SELECT o.id, o.status FROM sales.orders o JOIN finance.ledger l ON l.id = o.id"
    result = await _register("sales_materializer", materialize=True, view_sql=joined)
    assert result.code == QUEUED
    assert await _stored(org) is None
    row = await _waiting(org, "create", ["finance", "sales"])
    # They may not author a view over finance either, so approving views is asked of its decider too.
    assert row["addressed_roles"] == ["org_admin"]


async def test_a_name_that_is_no_registered_table_is_asked_in_the_domain_it_is_under(org):
    """An entity's hub and a command's rows are read under a domain and are not tables."""
    async with org.acquire() as conn:
        for sql in ("SELECT hub_key FROM entities.party", "SELECT x FROM finance.rates(1)"):
            [named] = await _right().domains_behind(conn, sql)
            assert named == ("entities" if "party" in sql else "finance")


async def test_a_plain_view_beneath_is_read_through(org):
    beneath = await _register(
        "org_admin", table_name="v_ledger", view_sql="SELECT id FROM finance.ledger"
    )
    assert beneath.success, beneath.message
    result = await _register(
        "sales_materializer", materialize=True, view_sql="SELECT id, status FROM views.v_ledger"
    )
    assert result.code == QUEUED
    await _waiting(org, "create", ["finance", "sales"])


OVER_FINANCE = "SELECT id FROM finance.ledger"


async def _materialized_over_finance(
    org, name: str, *, older: bool = False, sql: str = OVER_FINANCE
) -> None:
    """Materialized view ``name`` of sales over ``finance.ledger``; ``older``: made before a view
    had rules of its own, so judged by its sources still (REQ-1922)."""
    saved = await _register("org_admin", table_name=name, view_sql=sql, materialize=True)
    assert saved.success, saved.message
    if older:
        async with org.acquire() as conn:
            of_view = select(registered_tables.c.id).where(registered_tables.c.table_name == name)
            await conn.execute_core(
                update(table_columns)
                .where(table_columns.c.table_id.in_(of_view))
                .values(rules_from=None)
            )


async def _told(org, reads: str) -> bool:
    """What a form is told of a sales holder's save of a view reading ``reads``."""
    async with org.acquire() as conn:
        return await _right().becomes_request(
            conn,
            _identity("sales_materializer"),
            appmod.state,
            domain_id="sales",
            view_sql=None,
            view_metrics=None,
            reads=[reads],
            table_id=None,
        )


async def test_an_older_materialized_view_beneath_is_read_through(org):
    """It is judged by its sources, so the right is asked in their domains too."""
    await _materialized_over_finance(org, "v_ledger", older=True)
    over = "SELECT id, status FROM views.v_ledger"
    result = await _register("sales_materializer", materialize=True, view_sql=over)
    assert result.code == QUEUED, result.message
    assert await _stored(org) is None
    await _waiting(org, "create", ["finance", "sales"])
    assert await _told(org, "views.v_ledger") is True


async def test_a_materialized_view_beneath_with_its_own_rules_stands_for_itself(org):
    """REQ-1922: it is severed from its sources' rules, so nothing is asked in their domains."""
    await _materialized_over_finance(org, "v_ledger")
    over = "SELECT id, status FROM views.v_ledger"
    async with org.acquire() as conn:
        assert await _right().domains_behind(conn, over) == {"sales"}
    assert await _told(org, "views.v_ledger") is False
    result = await _register("sales_materializer", materialize=True, view_sql=over)
    assert result.success and result.code != QUEUED, result.message
    assert (await _stored(org))["materialize"]


async def test_a_materialized_view_applying_a_transform_beneath_is_read_through(org):
    """REQ-2131: one is judged by its sources, declared materialized or not."""
    from provisa.codesource.columns import COLUMN_TRANSFORM
    from provisa.core.schema_org import tracked_functions

    applying = "SELECT id, label(id) AS status FROM finance.ledger"
    await _materialized_over_finance(org, "v_ledger", sql=applying)
    async with org.acquire() as conn:
        await conn.execute_core(
            insert(tracked_functions).values(
                name="label", domain_id="sales", impl_kind=COLUMN_TRANSFORM
            )
        )
        behind = await _right().domains_behind(conn, "SELECT id FROM views.v_ledger")
    assert behind == {"finance", "sales"}


async def test_a_view_with_its_own_rules_made_plain_is_read_through_again(org):
    """REQ-1922: a plain view is judged by its sources."""
    await _materialized_over_finance(org, "v_ledger")
    made = await _update(
        org,
        "org_admin",
        table_name="v_ledger",
        view_sql=OVER_FINANCE,
        materialize=False,
    )
    assert made.success and not (await _stored(org, "v_ledger"))["materialize"], made.message
    async with org.acquire() as conn:
        behind = await _right().domains_behind(conn, "SELECT id FROM views.v_ledger")
    assert behind == {"finance", "sales"}


@pytest.mark.parametrize(
    ("declared", "asks"),
    [({"materialize": True}, False), ({"materialize": False}, True)],
)
async def test_an_import_over_a_view_with_its_own_rules_asks_as_it_declares_that_one(
    org, declared, asks
):
    """Stated as it stands it keeps its rules; made plain it is judged by its sources."""
    from provisa.core.config_loader import parse_config_dict

    await _materialized_over_finance(org, "v_ledger")
    raw = _config(materialize=True, view_sql="SELECT id FROM views.v_ledger")
    beneath = {"table": "v_ledger", "view_sql": OVER_FINANCE, **declared}
    raw["tables"].append({**raw["tables"][0], **beneath})
    async with org.acquire() as conn:
        refusal = await _right().config_refusal(
            conn, _identity("sales_materializer"), appmod.state, parse_config_dict(raw)
        )
    if asks:
        assert refusal is not None and "v_new (finance, sales)" in refusal.message
    else:
        assert refusal is None


async def test_a_domains_library_table_beneath_stands_for_its_own_domain(org):
    """It is read under its own rules alone (REQ-2282): the system tables it is built from are
    asked for of nobody."""
    from provisa.reference_library import domain_tables as library

    kind = library.DOCUMENTS
    async with org.acquire() as conn:
        await conn.execute_core(
            insert(registered_tables).values(
                source_id=DERIVED_SOURCE_ID,
                domain_id="sales",
                schema_name=library.VIEW_SCHEMA,
                table_name=library.table_name(kind, "sales"),
                view_sql=library.view_sql(kind, "sales"),
                materialize=True,
            )
        )
        named = f"{library.VIEW_SCHEMA}.{library.table_name(kind, 'sales')}"
        assert await _right().domains_behind(conn, f"SELECT * FROM {named}") == {"sales"}


async def test_an_entitys_stored_views_beneath_are_read_through(org):
    """Their rules are those of the sources that feed the entity (REQ-2281)."""
    from provisa.entities import served, views

    plan: Any = types.SimpleNamespace(
        entity=types.SimpleNamespace(name="party"), domains=frozenset({"sales"})
    )
    links = "SELECT id AS hub_key, 'party' AS entity FROM pg.public.ledger"
    async with org.acquire() as conn:
        for view, sql in (
            (served.link_table("sales"), links),
            (served.hub_table("party"), views._sql(views.hub_definition(plan))),
            (served.values_table("party"), views._sql(views.values_definition("party"))),
        ):
            await conn.execute_core(
                insert(registered_tables).values(
                    source_id=DERIVED_SOURCE_ID,
                    domain_id="sales" if view.kind == served.LINKS else "entities",
                    schema_name=served.VIEW_SCHEMA,
                    table_name=view.table_name,
                    view_sql=sql,
                    materialize=True,
                )
            )
        behind = {
            view.kind: await _right().domains_behind(conn, f"SELECT * FROM views.{view.table_name}")
            for view in (served.hub_table("party"), served.values_table("party"))
        }
    every = {"entities", "finance", "sales"}
    assert behind == {served.HUB: every, served.VALUES: every}


async def test_an_import_redefining_a_library_table_is_asked_by_what_it_reads(org):
    """What a configuration declares stands for what is stored under its name."""
    from provisa.core.config_loader import parse_config_dict
    from provisa.reference_library import domain_tables as library

    kind = library.DOCUMENTS
    name = library.table_name(kind, "sales")
    async with org.acquire() as conn:
        await conn.execute_core(
            insert(registered_tables).values(
                source_id=DERIVED_SOURCE_ID,
                domain_id="sales",
                schema_name=library.VIEW_SCHEMA,
                table_name=name,
                view_sql=library.view_sql(kind, "sales"),
                materialize=True,
            )
        )
        raw = _config(materialize=True, view_sql=f"SELECT id FROM {library.VIEW_SCHEMA}.{name}")
        plain = {"table": name, "view_sql": "SELECT id FROM finance.ledger", "materialize": False}
        raw["tables"].append({**raw["tables"][0], "schema": library.VIEW_SCHEMA, **plain})
        refusal = await _right().config_refusal(
            conn, _identity("sales_materializer"), appmod.state, parse_config_dict(raw)
        )
    assert refusal is not None and "v_new (finance, sales)" in refusal.message


#: A finance table named in an argument of a function, and a function called under finance.
FINANCE_CALLS = [
    "SELECT id FROM f('finance.ledger')",
    'SELECT id FROM f(\'"finance"."ledger"\')',
    "SELECT id FROM f('\"finance\".ledger')",
    "SELECT id FROM f(' finance.ledger')",
    "SELECT id FROM f('finance . ledger')",
    'SELECT id FROM sales.f(\'"finance"."ledger"\')',
    "SELECT sales.f('finance.ledger') AS id FROM sales.orders",
    "SELECT o.id FROM sales.orders o CROSS JOIN LATERAL f('finance.ledger') l",
    "SELECT o.id FROM sales.orders o CROSS JOIN LATERAL sales.f('finance.ledger') l",
    "SELECT o.id FROM sales.orders o, LATERAL finance.rates(o.id) l",
    "SELECT o.id FROM sales.orders o, LATERAL finance.sum(o.id) l",
    "SELECT finance.rate(id) AS id FROM sales.orders",
]


@pytest.mark.parametrize("sql", FINANCE_CALLS)
async def test_a_call_asks_in_the_same_domains_however_it_is_written(org, sql):
    created = await _register("sales_materializer", materialize=True, view_sql=sql)
    assert created.code == QUEUED, created.message
    assert await _stored(org) is None
    await _waiting(org, "create", ["finance", "sales"])


@pytest.mark.parametrize("sql", FINANCE_CALLS)
async def test_a_query_changed_to_a_call_asks_in_the_same_domains(org, sql):
    held = ["sales_materializer", "developer"]  # authors views everywhere
    await _register("org_admin", materialize=True)
    info = _as("developer")
    info.context["request"].state.identity.roles = held
    info.context["request"].state.identity.acting_roles = held
    sent = await as_read(org, _view(materialize=True, view_sql=sql))
    changed = await Mutation().update_table(info, sent)  # pyright: ignore
    assert changed.code == QUEUED, changed.message
    assert (await _stored(org))["view_sql"] == SQL
    await _waiting(org, "query", ["finance", "sales"])


@pytest.mark.parametrize(
    "given", ["finance.ledger", '"finance"."ledger"', " finance.ledger", "finance . ledger"]
)
async def test_what_a_command_is_built_from_is_what_is_asked_for(org, given):
    """The product's reading of a command's table argument, beside where the right is asked."""
    from provisa.mv.transform_view_rules import command_inputs

    ledger = (await _stored(org, "ledger"))["id"]
    commands = {"f": {"name": "f", "arguments": [{"name": "t", "arg_kind": "table_ref"}]}}
    sql = f"SELECT o.id FROM sales.orders o JOIN f('{given}') t ON t.id = o.id"
    assert ledger in command_inputs(sql, {"finance.ledger": ledger}, commands)
    async with org.acquire() as conn:
        assert await _right().domains_behind(conn, sql) == {"finance", "sales"}


async def test_an_argument_that_names_no_table_asks_nowhere(org):
    sql = "SELECT x FROM sales.orders, f('', ',', 'a\"b', '2026-01-01') AS t(x)"
    async with org.acquire() as conn:
        assert await _right().domains_behind(conn, sql) == {"sales"}


async def test_a_call_under_a_domain_asks_there_though_a_table_elsewhere_has_its_name(org):
    async with org.acquire() as conn:
        for sql in ("SELECT x FROM finance.orders(1)", "SELECT finance.orders(1) AS x"):
            assert await _right().domains_behind(conn, sql) == {"finance", "sales"}


# -- the decision -----------------------------------------------------------------------------------


async def test_a_holder_approves_and_the_view_is_created_materialized(org):
    await _register("developer", materialize=True)
    [row] = await _requests(org)
    done = await _approve("materializer", row["id"])
    assert done["status"] == "executed"
    stored = await _stored(org)
    assert (stored["view_sql"], bool(stored["materialize"])) == (SQL, True)


async def test_approve_view_alone_decides_nothing(org):
    await _register("developer", materialize=True)
    [row] = await _requests(org)
    with pytest.raises(ApiError) as refused:
        await _approve("approver", row["id"])
    assert refused.value.status_code == 403
    assert "materialize_view" in str(refused.value.detail)
    assert await _stored(org) is None


async def test_a_holder_in_one_of_the_domains_does_not_decide(org):
    joined = "SELECT o.id, o.status FROM sales.orders o JOIN finance.ledger l ON l.id = o.id"
    await _register("developer", materialize=True, view_sql=joined)
    [row] = await _requests(org)
    with pytest.raises(ApiError) as refused:
        await _approve("sales_materializer", row["id"])
    assert refused.value.status_code == 403
    assert "finance" in str(refused.value.detail)


async def test_a_requester_without_the_right_cannot_approve_their_own(org):
    await _register("developer", materialize=True)
    [row] = await _requests(org)
    with pytest.raises(ApiError) as refused:
        await _approve("developer", row["id"])
    assert refused.value.status_code == 403
    # Nor as a role that decides it and could not make the save: the act is still their own.
    with pytest.raises(ApiError):
        await _approve("materializer", row["id"], user="developer-user")
    assert await _stored(org) is None


async def test_a_requester_given_the_right_since_may_approve_their_own(org):
    await _register("developer", materialize=True)
    [row] = await _requests(org)
    done = await _approve("org_admin", row["id"], user="developer-user")
    assert done["status"] == "executed"


async def test_an_approved_query_change_replaces_the_query(org):
    await _register("org_admin", materialize=True)
    changed = "SELECT id, status FROM sales.orders WHERE status = 'x'"
    await _update(org, "developer", materialize=True, view_sql=changed)
    [row] = await _requests(org)
    done = await _approve("materializer", row["id"])
    assert done["status"] == "executed"
    assert (await _stored(org))["view_sql"] == changed


async def test_an_approved_change_materializes_the_view(org):
    await _register("developer")
    await _update(org, "developer", materialize=True)
    [row] = await _requests(org)
    assert (await _approve("materializer", row["id"]))["status"] == "executed"
    assert (await _stored(org))["materialize"]


async def test_a_change_made_since_the_request_keeps_it_waiting(org):
    """The version the request was made at is still the one stored, or it is refused by name."""
    await _register("org_admin", materialize=True)
    changed = "SELECT id, status FROM sales.orders WHERE status = 'x'"
    await _update(org, "developer", materialize=True, view_sql=changed)
    await _update(org, "org_admin", materialize=True, description="edited since")
    [row] = await _requests(org)
    with pytest.raises(ApiError):
        await _approve("materializer", row["id"])
    assert (await _stored(org))["view_sql"] == SQL
    assert [r["status"] for r in await _requests(org)] == ["pending"]


# -- REQ-1327, amended 2026-11-14 (1) ---------------------------------------------------------------


async def test_query_development_alone_requests_a_view_and_authors_none(org):
    result = await _register("requester")
    assert result.code == QUEUED
    assert await _stored(org) is None
    [row] = await _requests(org)
    assert (row["request_type"], row["capability"]) == ("view", "approve_view")


async def test_a_view_its_author_may_not_author_needs_both_rights_to_materialize(org):
    result = await _register("requester", materialize=True)
    assert result.code == QUEUED
    row = await _waiting(org, "create", ["sales"])
    assert row["addressed_roles"] == ["org_admin"]
    with pytest.raises(ApiError) as refused:
        await _approve("materializer", row["id"])
    assert "approve_view" in str(refused.value.detail)
    assert (await _approve("org_admin", row["id"]))["status"] == "executed"


# -- a request submitted, and what it keeps ---------------------------------------------------------


async def test_what_a_payload_says_of_itself_is_not_believed(org):
    """The notes a request keeps are the server's: one a client sends is dropped."""
    from provisa.api.admin.schema_common import _queue_creation_request

    payload = await _queue_creation_request(_as("developer"), "view", _view(materialize=True))
    assert payload.code == QUEUED
    [row] = await _requests(org)
    assert row["request_type"] == "materialized_view"
    assert row["payload"]["_unauthored"] is True


# -- the other ways in ------------------------------------------------------------------------------


async def test_a_batch_registers_through_the_same_check(org):
    results = await Mutation().register_tables(  # pyright: ignore
        _as("developer"), [_view(), _view(table_name="v_mat", materialize=True)]
    )
    assert (await _stored(org)) is not None and (await _stored(org, "v_mat")) is None
    assert results is not None
    await _waiting(org, "create", ["sales"])


async def test_an_import_names_the_views_and_the_right(org):
    from provisa.core.config_loader import parse_config_dict

    config = parse_config_dict(_config(materialize=True))
    async with org.acquire() as conn:
        refusal = await _right().config_refusal(conn, _identity("developer"), appmod.state, config)
        held = await _right().config_refusal(conn, _identity("org_admin"), appmod.state, config)
        plain = await _right().config_refusal(
            conn, _identity("developer"), appmod.state, parse_config_dict(_config())
        )
    assert (
        refusal is not None
        and "materialize_view" in refusal.message
        and "v_new (sales)" in refusal.message
    )
    assert (held, plain) == (None, None)


async def test_an_import_of_a_view_applying_a_column_transform_is_asked_undeclared(org):
    """It is landed, declared materialized or not (REQ-2131), as its registration takes it."""
    from provisa.codesource.columns import COLUMN_TRANSFORM
    from provisa.core.config_loader import parse_config_dict
    from provisa.core.schema_org import tracked_functions

    config = parse_config_dict(_config(view_sql="SELECT label(status) AS l FROM sales.orders"))
    async with org.acquire() as conn:
        developer = _identity("developer")
        assert await _right().config_refusal(conn, developer, appmod.state, config) is None
        await conn.execute_core(
            insert(tracked_functions).values(
                name="label", domain_id="sales", impl_kind=COLUMN_TRANSFORM
            )
        )
        refusal = await _right().config_refusal(conn, developer, appmod.state, config)
    assert refusal is not None and "v_new (sales)" in refusal.message


async def test_an_import_asks_for_each_of_two_views_of_one_name(org):
    from provisa.core.config_loader import parse_config_dict

    raw = _config(materialize=True, view_sql="SELECT id FROM finance.ledger")
    raw["tables"].append({**raw["tables"][0], "schema": "views_2", "view_sql": SQL})
    async with org.acquire() as conn:
        refusal = await _right().config_refusal(
            conn, _identity("sales_materializer"), appmod.state, parse_config_dict(raw)
        )
    assert refusal is not None and "v_new (finance, sales)" in refusal.message


async def test_an_import_stating_a_view_as_it_stands_asks_nothing(org):
    from provisa.core.config_loader import parse_config_dict

    await _register("org_admin", table_name="v_new", materialize=True)
    async with org.acquire() as conn:
        assert (
            await _right().config_refusal(
                conn,
                _identity("developer"),
                appmod.state,
                parse_config_dict(_config(materialize=True)),
            )
            is None
        )


async def test_a_declared_materialized_view_of_an_upload_is_asked_too(org):
    from provisa.core.config_loader import parse_config_dict

    entry = {"id": "mv-ledger", "sql": "SELECT id FROM finance.ledger"}
    async with org.acquire() as conn:
        refusal = await _right().config_refusal(
            conn,
            _identity("sales_materializer"),
            appmod.state,
            parse_config_dict(_config()),
            [entry],
        )
    assert refusal is not None and "mv-ledger (finance)" in refusal.message


async def test_a_metric_change_that_rewrites_a_materialized_view_is_refused(org):
    await _register("org_admin", materialize=True)
    stored = await _stored(org)
    async with org.acquire() as conn:
        with pytest.raises(_right().RewriteRefused, match="v_orders"):
            await _right().refuse_rewrites(
                conn, _identity("developer"), appmod.state, {stored["id"]: SQL + " WHERE id = 1"}
            )
        await _right().refuse_rewrites(
            conn, _identity("developer"), appmod.state, {stored["id"]: SQL}
        )


async def test_an_author_refreshes_a_view_of_their_domain(org, monkeypatch):
    await _register("org_admin", materialize=True)
    mv = types.SimpleNamespace(view_table="v_orders", view_schema="views")
    registry = types.SimpleNamespace(get=lambda mv_id: mv if mv_id == "mv" else None)
    monkeypatch.setattr(appmod.state, "mv_registry", registry, raising=False)

    async def _refresh(_state, mv_id, **_kw):
        return {"success": True, "message": mv_id}

    monkeypatch.setattr("provisa.api.data_change_commands.refresh_view", _refresh)
    for role in ("sales_developer", "registrar"):
        assert (await Mutation().refresh_mv(_as(role), "mv")).success  # pyright: ignore
    for role in ("requester", "materializer"):
        with pytest.raises(PermissionError):
            await Mutation().refresh_mv(_as(role), "mv")  # pyright: ignore


async def test_a_client_text_change_is_not_a_query_change():
    stored = {"view_sql": SQL, "materialize": True}
    assert _right().asked(stored, f"  {SQL} ;\n", True) is None
    assert _right().asked(stored, SQL + " LIMIT 1", True) == "query"


def _identity(role: str) -> Any:
    return _as(role).context["request"].state.identity


def _config(**kw: Any) -> dict:
    return {
        "sources": [],
        "domains": [{"id": "sales"}],
        "roles": [],
        "tables": [
            {
                "source_id": DERIVED_SOURCE_ID,
                "domain_id": "sales",
                "schema": "views",
                "table": "v_new",
                "columns": [],
                "view_sql": SQL,
                **kw,
            }
        ],
    }


# -- the other ways in ------------------------------------------------------------------------------


async def test_an_entity_form_asks_the_right(org):
    from provisa.api.admin.types import EntityInput

    made = EntityInput(name="dim_order", source="sales.orders", domain_id="sales", key=["id"])
    result = await Mutation().register_entity(_as("developer"), made)  # pyright: ignore
    assert result.code == "schema.creation_request_queued"
    assert await _stored(org, "dim_order") is None
    await _waiting(org, "create", ["sales"])


async def test_a_fact_form_asks_the_right_and_keeps_its_links_and_measures(org):
    from provisa.api.admin.types import DimRefInput, FactInput, MeasureInput

    made = FactInput(
        name="fact_ledger",
        source="finance.ledger",
        domain_id="sales",
        grain=["account"],
        measures=[MeasureInput(column="amount")],
        dimensions=[DimRefInput(entity="dim_order", via="order_id")],
    )
    result = await Mutation().register_fact(_as("developer"), made)  # pyright: ignore
    assert result.code == "schema.creation_request_queued"
    assert await _stored(org, "fact_ledger") is None
    row = await _waiting(org, "create", ["finance", "sales"])
    kept = row["payload"]["_form"]["input"]
    assert (kept["measures"][0]["column"], kept["dimensions"][0]["entity"]) == (
        "amount",
        "dim_order",
    )


async def test_the_forms_are_told_as_the_save_answers(org):
    """The form's question and the save's check are one rule."""
    from provisa.api.admin.schema_query import Query

    ask = Query().materialize_view_becomes_request
    over = "SELECT id FROM finance.ledger"
    for role, sql, waits in (
        ("developer", SQL, True),
        ("sales_materializer", SQL, False),
        ("sales_materializer", over, True),
        ("org_admin", over, False),
        ("asker", SQL, True),  # may materialize it, but not author it (REQ-1327)
    ):
        said = await ask(_as(role), domain_id="sales", view_sql=sql)  # pyright: ignore
        saved = await _register(
            role, table_name=f"v_{role}_{waits}", view_sql=sql, materialize=True
        )
        assert said is waits, (role, sql)
        assert (saved.code == "schema.creation_request_queued") is waits, (role, sql)


async def test_the_admin_mutation_that_carries_out_a_request_asks_the_right_too(org):
    await _register("developer", materialize=True)
    row = await _waiting(org, "create", ["sales"])
    refused = await Mutation().execute_creation_request(_as("approver"), row["id"])  # pyright: ignore
    assert not refused.success and "materialize_view" in refused.message
    assert await _stored(org) is None


async def _command(monkeypatch, command: Any, role: str, **args: Any) -> dict:
    """The one row a built-in command answers ``role``."""

    async def _caller(_state, _role):
        return _as(role).context["request"]

    monkeypatch.setattr("provisa.api.data_change_commands.caller_request", _caller)
    [row] = await command(args, appmod.state, role)
    return row


async def test_the_table_commands_ask_the_right(org, monkeypatch):
    """provisa.register_table and provisa.update_table save as the form does and answer the
    request."""
    import json

    from provisa.api import table_commands

    address = {"source_id": DERIVED_SOURCE_ID, "schema_name": "views", "table_name": "v_orders"}
    columns = json.dumps([{"name": "id", "dataType": "integer", "visibleTo": []}])
    made = await _command(
        monkeypatch,
        table_commands.register_table,
        "editor",
        **address,
        domain_id="sales",
        columns=columns,
        settings=json.dumps({"viewSql": "SELECT id FROM sales.orders", "materialize": True}),
    )
    assert (made["status"], made["code"]) == ("queued", QUEUED)
    assert await _stored(org) is None
    await _waiting(org, "create", ["sales"])


async def test_updating_a_table_by_command_asks_the_right(org, monkeypatch):
    import json

    from provisa.api import table_commands

    await _register("editor")
    changed = await _command(
        monkeypatch,
        table_commands.update_table,
        "editor",
        source_id=DERIVED_SOURCE_ID,
        schema_name="views",
        table_name="v_orders",
        domain_id=None,
        columns=None,
        settings=json.dumps({"materialize": True}),
    )
    assert (changed["status"], changed["code"]) == ("queued", QUEUED)
    assert not (await _stored(org))["materialize"]
    await _waiting(org, "materialize", ["sales"])


async def test_updating_a_view_by_command_asks_the_right(org, monkeypatch):
    from provisa.api import view_commands

    await _register("org_admin", materialize=True)
    changed = await _command(
        monkeypatch,
        view_commands.update_view,
        "editor",
        name="v_orders",
        domain=None,
        sql=SQL + " WHERE id = 1",
        description=None,
        columns=None,
    )
    assert (changed["status"], changed["code"]) == ("queued", QUEUED)
    assert (await _stored(org))["view_sql"] == SQL
    await _waiting(org, "query", ["sales"])


def _proposed() -> dict:
    from provisa.api.admin.schema_common import request_payload

    return request_payload(_view(materialize=True))


async def test_a_proposal_from_chat_is_the_same_kind_of_request(org, monkeypatch):
    """propose_table queues it; register_table_now, for one who authors views, queues it too."""
    from provisa.api.mcp import tools

    monkeypatch.setattr(appmod.state, "contexts", dict.fromkeys(ROLES, object()), raising=False)
    request = _as("requester").context["request"]
    asked = await tools.propose_table(
        appmod.state, "requester", _proposed(), "needed", request=request
    )
    assert asked["status"] == "pending" and "materialize_view" in asked["message"]
    await _waiting(org, "create", ["sales"])
    assert await _stored(org) is None


async def test_registering_from_chat_asks_the_right(org, monkeypatch):
    from provisa.api.mcp import tools

    monkeypatch.setattr(appmod.state, "contexts", dict.fromkeys(ROLES, object()), raising=False)
    request = _as("developer").context["request"]
    offered = await tools.propose_table(
        appmod.state, "developer", _proposed(), "needed", request=request
    )
    assert (offered["status"], offered["capability"]) == ("confirm_required", "create_view")
    made = await tools.register_table_now(
        appmod.state, "developer", _proposed(), "needed", request=request
    )
    assert made["code"] == QUEUED
    assert await _stored(org) is None
    await _waiting(org, "create", ["sales"])


async def test_applying_an_import_asks_the_right(org):
    """The import route itself: refused by name, nothing applied and nothing queued."""
    import yaml

    from provisa.api.admin import import_router

    body = import_router.ImportApplyRequest(config_yaml=yaml.dump(_config(materialize=True)))
    with pytest.raises(ApiError) as refused:
        await import_router.apply_import(body, _as("editor").context["request"])
    assert (refused.value.status_code, refused.value.code) == (
        403,
        "import.materialize_view_required",
    )
    assert refused.value.params == {"views": ["v_new"], "domains": ["sales"]}
    assert await _stored(org, "v_new") is None and await _requests(org) == []


async def test_uploading_a_configuration_asks_the_right(org, monkeypatch, tmp_path):
    """The configuration route itself: refused before the file or the model is written."""
    import yaml

    from provisa.api.admin import settings_router

    kept = tmp_path / "provisa.yaml"
    kept.write_text("sources: []\n")
    monkeypatch.setattr(settings_router, "config_path", lambda: kept)
    monkeypatch.setattr(settings_router, "read_config", lambda: {})
    # Whose upload it is belongs to the deployment's administrators; the right is asked of them too.
    monkeypatch.setattr(settings_router, "require_deployment_settings", lambda _request: None)
    request = _as("editor").context["request"]

    async def _body() -> bytes:
        return yaml.dump(_config(materialize=True)).encode()

    request.body = _body
    with pytest.raises(ApiError) as refused:
        await settings_router.upload_config(request)
    assert (refused.value.status_code, refused.value.code) == (
        403,
        "config.materialize_view_required",
    )
    assert refused.value.params == {"views": ["v_new"], "domains": ["sales"]}
    assert kept.read_text() == "sources: []\n"
    assert await _stored(org, "v_new") is None


@pytest.mark.parametrize("way", ["admin", "chat"])
async def test_changing_a_metric_a_materialized_view_is_made_of_asks_the_right(
    org, monkeypatch, way
):
    """The metric's save through each way in: refused, and neither metric nor view changes."""
    from provisa.api.admin._metric_views import compile_view_metrics_sql
    from provisa.api.admin.types import MetricInput
    from provisa.api.mcp import tools
    from provisa.core.models import Column, Metric, Table, ViewMetricsSpec
    from provisa.core.repositories import metric as metric_repo
    from provisa.core.repositories import table as table_repo

    spec = ViewMetricsSpec(metrics=["order_count"], dimensions=[])
    async with org.acquire() as conn:
        await table_repo.upsert(
            conn,
            Table(
                source_id="pg",
                domain_id="sales",
                schema_name="public",
                table_name="orders",
                columns=[Column(name="id", data_type="integer", visible_to=[])],
            ),
        )
        await metric_repo.upsert(conn, Metric(name="order_count", expression="COUNT(orders.id)"))
        view = Table(
            source_id=DERIVED_SOURCE_ID,
            domain_id="sales",
            schema_name="views",
            table_name="v_count",
            columns=[],
            view_metrics=spec,
            materialize=True,
        )
        view.view_sql = await compile_view_metrics_sql(conn, spec)
        await table_repo.upsert(conn, view)
    before = (await _stored(org, "v_count"))["view_sql"]

    changed = "COUNT(DISTINCT orders.id)"
    if way == "admin":
        said = await Mutation().update_metric(  # pyright: ignore
            _as("editor"), MetricInput(name="order_count", expression=changed)
        )
        assert (said.success, said.code) == (False, "schema.metric_rewrites_materialized")
    else:
        monkeypatch.setattr(appmod.state, "contexts", dict.fromkeys(ROLES, object()), raising=False)
        request = _as("editor").context["request"]
        with pytest.raises(_right().RewriteRefused, match="v_count"):
            await tools.upsert_metric(appmod.state, "editor", request, "order_count", changed)
    assert (await _stored(org, "v_count"))["view_sql"] == before
    async with org.acquire() as conn:
        assert (await metric_repo.get(conn, "order_count"))["expression"] == "COUNT(orders.id)"


#: What JSON may give a boolean setting beside true and false.
NOT_BOOLEAN = [1, 0, "true", "yes", ""]


@pytest.mark.parametrize("value", NOT_BOOLEAN)
@pytest.mark.parametrize("way", ["propose_table", "register_table_now"])
async def test_a_setting_from_chat_is_true_or_false(org, monkeypatch, way, value):
    from provisa.api.mcp import tools

    monkeypatch.setattr(appmod.state, "contexts", dict.fromkeys(ROLES, object()), raising=False)
    role = "requester" if way == "propose_table" else "developer"
    request = _as(role).context["request"]
    sent = {**_proposed(), "materialize": value}
    with pytest.raises(ValueError, match="materialize is true or false"):
        await getattr(tools, way)(appmod.state, role, sent, "needed", request=request)
    assert await _stored(org) is None and await _requests(org) == []


@pytest.mark.parametrize("value", NOT_BOOLEAN)
def test_every_boolean_of_a_payload_is_true_or_false(value):
    """As GraphQL takes them: a table's, a column's, a source's and a relationship's."""
    from provisa.api.admin import schema_common as sc

    column = {"name": "id", "visible_to": []}
    source = {"id": "crm", "type": "postgresql"}
    edge = {"id": "r", "source_table_id": "a", "source_column": "b", "cardinality": "many-to-one"}
    for rebuild, payload, named in (
        (sc._rebuild_table_input, {**_proposed(), "mv_incremental": value}, "mv_incremental"),
        (
            sc._rebuild_table_input,
            {**_proposed(), "columns": [{**column, "is_primary_key": value}]},
            "is_primary_key",
        ),
        (sc._rebuild_source_input, {**source, "cache_enabled": value}, "cache_enabled"),
        (sc._rebuild_source_input, {**source, "approval_hook": value}, "approval_hook"),
        (sc._rebuild_relationship_input, {**edge, "materialize": value}, "materialize"),
    ):
        with pytest.raises(TypeError, match=f"{named} is true or false"):
            rebuild(payload)


@pytest.mark.parametrize("value", [True, False])
def test_a_boolean_of_a_payload_is_kept(value):
    from provisa.api.admin.schema_common import _rebuild_table_input

    assert _rebuild_table_input({**_proposed(), "materialize": value}).materialize is value


def test_a_save_and_a_stored_view_are_materialized_by_one_test():
    right = _right()
    for value in (True, 1, "true"):
        assert right.is_materialized(_view(materialize=value))
        assert right.asked(None, SQL, value) == "create"
    for value in (False, None, 0):
        assert not right.is_materialized(_view(materialize=value))
        assert right.asked(None, SQL, value) is None
