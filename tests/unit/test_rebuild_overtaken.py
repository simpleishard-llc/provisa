# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 893b5501-fca8-4d3a-a484-0f0831d506e5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a request a rebuild overtakes leaves behind it."""

from __future__ import annotations

import asyncio
import contextvars
from typing import Any

import pytest

from provisa.api import rebuild_trace
from provisa.core import model_epochs
from provisa.core.request_context import reset_current_org, set_current_org

ROLES = ("masked", "filtered", "hidden", "gone")
SQL = "SELECT id, ssn FROM sales.orders"
MASK = {"type": "constant", "value": "MASKED"}


def _config(changed: bool, hook: bool = False) -> dict:
    """Before: every role reads ssn unmasked and every row. The change masks it, filters the rows,
    hides the column, or deletes the role."""
    roles = [r for r in ROLES if not (changed and r == "gone")]
    out = {
        "sources": [
            {"id": "crm", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
        ],
        "domains": [{"id": "sales"}],
        "roles": [
            {"id": r, "description": "T.", "capabilities": ["usage"], "domain_access": ["sales"]}
            for r in roles
        ],
        "tables": [
            {
                "source_id": "crm",
                "domain_id": "sales",
                "schema": "public",
                "table": "orders",
                "approval_hook": hook and not changed,
                "columns": [
                    {"name": "id", "data_type": "integer", "visible_to": roles},
                    {
                        "name": "ssn",
                        "data_type": "varchar",
                        "visible_to": [r for r in roles if not (changed and r == "hidden")],
                        "masks": [{"to": ["masked"], "mask": MASK}, {"mask": None}]
                        if changed
                        else [],
                    },
                ],
            }
        ],
        "rls_rules": [
            {"table_id": "orders", "role_id": "filtered", "filter": "id = 7", "description": "T."}
        ]
        if changed
        else [],
    }
    if hook and not changed:
        out["auth"] = {"approval_hook": {"type": "webhook", "url": "http://127.0.0.1:9/x"}}
    return out


async def _nothing() -> None:
    return None


@pytest.fixture
def state(control_plane, monkeypatch):
    from provisa.api import app as app_module
    from provisa.api.org_runtime import OrgRuntime

    monkeypatch.setenv("TENANT_DATABASE_URL", control_plane.url)
    made = app_module.AppState()
    made.admin_db = control_plane.platform
    runtime = OrgRuntime(org_id="default")
    runtime.model_db = control_plane.org()
    runtime.tenant_db = control_plane.org()
    made.org_registry.set("default", runtime)
    monkeypatch.setattr(app_module, "state", made)
    monkeypatch.setattr(
        app_module,
        "_after_answer_steps",
        lambda **_b: dict.fromkeys(rebuild_trace.AFTER_PHASES, _nothing),
    )
    token = set_current_org("default")
    yield made
    model_epochs.watch(None)
    reset_current_org(token)


async def _build(state, *, changed: bool, hook: bool = False) -> None:
    from provisa.api.app import _rebuild_schemas
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.repositories import role as role_repo

    config = parse_config_dict(_config(changed, hook))
    state.config = config
    async with state.model_db.acquire() as conn:
        await apply_config(config, conn)
        if changed:
            await role_repo.delete(conn, "gone")
    await _rebuild_schemas(_config(changed, hook), converge=False)


async def _apart(work) -> None:
    """``work`` as another task, bound to the org and to nothing of the request's."""
    ctx = contextvars.Context()
    ctx.run(set_current_org, "default")
    await asyncio.get_running_loop().create_task(work, context=ctx)


async def _ask(role: str, sql: str = SQL) -> str:
    from provisa.pgwire._pipeline import govern_statement

    try:
        return (await govern_statement(sql, role)).governed_semantic
    except Exception as exc:  # noqa: BLE001 - the answer is what is compared
        return f"refused: {type(exc).__name__}: {exc}"


async def _between_taking_and_keeping(state, role: str) -> tuple[Any, Any]:
    """What a request took of ``role`` before a rebuild, and what one takes after it."""
    from provisa.api.role_surface import role_surface

    await _build(state, changed=False)
    before = role_surface(state, role)
    await _apart(_build(state, changed=True))
    return before, role_surface(state, role)


def _overtaken_once(monkeypatch, state) -> list[int]:
    """The next statement's one await between taking its surface and looking its plan up
    (resolve_trace_scope) is as long as one whole rebuild."""
    from provisa.pgwire import _pipeline

    real = _pipeline.resolve_trace_scope
    ran: list[int] = []

    async def _slow(*a, **k):
        if not ran:
            ran.append(1)
            await _apart(_build(state, changed=True))
        return await real(*a, **k)

    monkeypatch.setattr(_pipeline, "resolve_trace_scope", _slow)
    return ran


@pytest.mark.parametrize("role", ("masked", "filtered", "hidden"))
async def test_no_later_request_is_answered_by_the_plan_of_one_the_rebuild_overtook(
    state, monkeypatch, role
) -> None:
    await _build(state, changed=False)
    ran = _overtaken_once(monkeypatch, state)
    await _ask(role)
    assert ran
    later = await _ask(role)  # begins after the rebuild has ended
    fresh = await _ask(role, SQL + " ")  # the same statement, kept under another text
    assert later == fresh


async def test_no_later_request_skips_a_rule_judged_under_the_model_before(
    state, monkeypatch
) -> None:
    await _build(state, changed=False)
    _overtaken_once(monkeypatch, state)
    where = "SELECT id FROM sales.orders WHERE ssn = '{}'"
    await _ask("masked", where.format("1"))
    later = await _ask("masked", where.format("1") + " ")
    assert later.startswith("refused")


async def test_the_filter_is_refused_on_the_model_after(state) -> None:
    await _build(state, changed=False)
    await _build(state, changed=True)
    assert (await _ask("masked", "SELECT id FROM sales.orders WHERE ssn = '1'")).startswith(
        "refused"
    )


async def test_a_mask_that_replaces_the_approval_hook_is_in_force_when_the_hook_goes(state) -> None:
    import threading

    from provisa.api.role_surface import role_surface
    from provisa.pgwire.governed_plan import role_governance
    from tests.sql_text import apply_governance

    await _build(state, changed=False, hook=True)
    assert state.approval_hook is not None and state.table_approval_hooks
    open_reads: list[str] = []
    busy = threading.local()

    def _request() -> None:
        set_current_org("default")
        text = apply_governance(
            "SELECT id, ssn FROM orders",
            role_governance(state, role_surface(state, "masked"), "masked"),
        )
        if "MASKED" not in text and not (state.approval_hook and state.table_approval_hooks):
            open_reads.append(text)

    def _step() -> None:
        if getattr(busy, "on", False):
            return
        busy.on = True
        try:
            t = threading.Thread(target=contextvars.Context().run, args=(_request,))
            t.start()
            t.join(60)
        finally:
            busy.on = False

    model_epochs.watch(_step)
    try:
        await _build(state, changed=True)
    finally:
        model_epochs.watch(None)
    assert open_reads == []


@pytest.mark.parametrize("role", ("masked", "filtered", "hidden"))
async def test_a_statement_a_compiler_built_leaves_no_plan_of_the_model_before(
    state, monkeypatch, role
) -> None:
    """A statement compiled to the semantic SQL a role may write (Cypher, SPARQL: ``sdl_joins``
    off): the rebuild runs inside the governing of the first one."""
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.pgwire import _pipeline
    from tests.sql_text import entry_statement

    class _Routed(Exception):
        pass

    async def _route(*_a, governed_sql: str, **_k) -> None:
        raise _Routed(governed_sql)

    monkeypatch.setattr(_pipeline, "_route_compiled", _route)

    async def _compiled(sql: str) -> str:
        try:
            await _pipeline._govern_and_route_compiled(
                entry_statement(sql), role, cache_hint=NO_CACHE_HINT, sdl_joins=False
            )
        except _Routed as routed:
            return str(routed)
        except Exception as exc:  # noqa: BLE001 - the answer is what is compared
            return f"refused: {type(exc).__name__}: {exc}"
        raise AssertionError("the statement was never routed")

    await _build(state, changed=False)
    before = await _compiled(SQL + " ORDER BY id")
    real = _pipeline._reject_unbound_writes
    ran: list[int] = []

    async def _slow(*a, **k):
        if not ran:
            ran.append(1)
            await _apart(_build(state, changed=True))
        return await real(*a, **k)

    monkeypatch.setattr(_pipeline, "_reject_unbound_writes", _slow)
    overtaken = await _compiled(SQL)
    assert ran and overtaken.startswith(before.partition(" ORDER BY")[0])  # whole, as it began
    later = await _compiled(SQL)
    fresh = await _compiled(SQL + " ORDER BY id")
    assert later != overtaken
    assert later.partition(" LIMIT")[0] == fresh.partition(" ORDER BY")[0] or later == fresh


async def test_a_role_deleted_while_its_request_waits_is_refused(state, monkeypatch) -> None:
    await _build(state, changed=False)
    ran = _overtaken_once(monkeypatch, state)
    assert (await _ask("gone")).startswith("refused")
    assert ran


async def test_a_prepared_statement_the_rebuild_overtook_is_governed_again(
    state, monkeypatch
) -> None:
    """pgwire holds a statement between its Describe and its Execute."""
    from provisa.pgwire._pipeline import govern_statement, governed_statement_is_current

    await _build(state, changed=False)
    _overtaken_once(monkeypatch, state)
    held = await govern_statement(SQL, "filtered")
    assert "= 7" not in held.governed_semantic
    assert not governed_statement_is_current(held, state)
    again = await govern_statement(SQL, "filtered")
    assert "= 7" in again.governed_semantic and governed_statement_is_current(again, state)


async def test_a_cypher_translation_is_kept_for_the_context_it_was_made_over(state) -> None:
    from provisa.api.rest.cypher_plan import TranslationRequest, kept_label_map

    before, after = await _between_taking_and_keeping(state, "hidden")

    def _made(surface: Any, made: str) -> tuple[Any, Any]:
        asked = TranslationRequest(
            state,
            "hidden",
            context=surface.context,
            surface="http",
            domain_access=["sales"],
            cypher="MATCH (n) RETURN n",
            params={},
        )
        label_map = kept_label_map(
            state,
            "hidden",
            context=surface.context,
            domain_access=["sales"],
            cross_domain=True,
            business_view=False,
            build=lambda: made,
        )
        return asked.planned_now(lambda: (made, True)), label_map

    assert _made(before, "before") == ("before", "before")
    assert _made(after, "after") == ("after", "after")


async def test_a_graphql_plan_is_kept_for_the_surface_it_was_made_over(state) -> None:
    from provisa.api.data.graphql_plan import PlanRequest

    before, after = await _between_taking_and_keeping(state, "hidden")

    def _document(surface: Any, schema: Any, made: str) -> str:
        asked = PlanRequest(
            state,
            role_id="hidden",
            surface=surface,
            schema=schema,
            query="{ a }",
            variables=None,
            eligible=True,
        )
        return asked.document(schema, "{ a }", None, lambda *_a, **_k: made)

    schema = object()  # the same one: what is kept is told apart by the surface too
    assert _document(before, schema, "before") == "before"
    assert _document(after, schema, "after") == "after"


@pytest.mark.parametrize("role, part", (("masked", "masks"), ("filtered", "row_filters")))
async def test_the_record_of_a_request_names_the_rules_it_was_governed_by(
    state, role, part
) -> None:
    from provisa.audit.provenance import enforced_for_request

    before, after = await _between_taking_and_keeping(state, role)
    (table,) = (t["id"] for t in state.tables if t["table_name"] == "orders")
    assert enforced_for_request(state, role, before)((table,))[part] == {}
    assert list(enforced_for_request(state, role, after)((table,))[part]) == [str(table)]


async def test_a_request_is_asked_for_by_the_hook_of_the_model_it_began_on(state) -> None:
    from provisa.api.governed_model import governed_on
    from provisa.api.role_surface import role_surface

    await _build(state, changed=False, hook=True)
    hook, held = state.approval_hook, role_surface(state, "masked")
    with governed_on(state, held, "masked"):
        await _apart(_build(state, changed=True))
        assert state.approval_hook is hook and state.table_approval_hooks
    assert state.approval_hook is None and not state.table_approval_hooks


async def test_the_hook_is_the_deployments_one_build_puts_it_on_every_org(state) -> None:
    from provisa.api.org_runtime import OrgRuntime

    other = OrgRuntime(org_id="other")
    state.org_registry.set("other", other)
    await _build(state, changed=False, hook=True)
    assert other.approval_hook is state.approval_hook is not None
    assert other.approval_hook_config == state.approval_hook_config
    await _build(state, changed=True)
    assert other.approval_hook is None and other.approval_hook_config is None


async def test_a_runtime_registered_after_the_hook_changed_has_the_hook(state) -> None:
    """Another org's runtime is built (its model published) when the deployment's hook is set, and
    then taken away, by this org's build, and is registered after."""
    from provisa.api.org_runtime import OrgRuntime

    for changed in (False, True):
        other = OrgRuntime(org_id="other")
        other.approval_hook = other.approval_hook_config = "before"

        async def _builder(_org: str, changed=changed, other=other) -> OrgRuntime:
            await _build(state, changed=changed, hook=True)
            return other

        await state.org_registry.rebuild("other", _builder)
        assert (state.approval_hook is None) == changed
        assert state.org_registry.get("other") is other
        assert other.approval_hook is state.approval_hook
        assert other.approval_hook_config == state.approval_hook_config


async def test_a_runtime_served_while_its_replacement_is_built_has_the_changed_hook(state) -> None:
    from provisa.api.org_runtime import OrgRuntime

    served = OrgRuntime(org_id="other")
    state.org_registry.set("other", served)

    async def _builder(_org: str) -> OrgRuntime:
        await _build(state, changed=False, hook=True)
        assert state.org_registry.get("other") is served
        assert served.approval_hook is state.approval_hook is not None
        return OrgRuntime(org_id="other")

    await state.org_registry.rebuild("other", _builder)
