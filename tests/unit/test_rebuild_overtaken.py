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
    from provisa.api import startup_seed
    from provisa.api.org_runtime import OrgRuntime

    monkeypatch.setenv("TENANT_DATABASE_URL", control_plane.url)
    made = app_module.AppState()
    made.admin_db = control_plane.platform
    runtime = OrgRuntime(org_id="default")
    runtime.model_db = control_plane.org()
    runtime.tenant_db = control_plane.org()
    made.org_registry.set("default", runtime)
    # startup_seed keeps the state it was imported with: imported first, then given this one too.
    monkeypatch.setattr(app_module, "state", made)
    monkeypatch.setattr(startup_seed, "state", made)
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
    from provisa.api.rest.cypher_plan import GraphModel, TranslationRequest, kept_label_map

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
            GraphModel(state, "hidden", surface.context, surface=surface),
            domain_access=["sales"],
            cross_domain=True,
            business_view=False,
            build=lambda: made,
        )
        return asked.planned_now(lambda _cypher, _params: (made, True)), label_map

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
            exact_decimals=False,
            eligible=True,
            compile_text=lambda _text, _variables: pytest.fail("a document compiles no text"),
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


def _in_a_thread(work, *args) -> Any:
    """``work`` on another thread, as another org's request or build runs."""
    import threading

    thread = threading.Thread(target=work, args=args)
    thread.start()
    return thread


@pytest.mark.parametrize("old, new", ((None, "new"), ("old", None)))
async def test_an_org_dropped_while_the_hook_is_put_in_force_leaves_the_others_with_it(
    old, new
) -> None:
    """Another thread drops org b (an idle engine, an org deleted, a failed build) meanwhile."""
    from provisa.api.org_runtime import OrgRegistry, OrgRuntime

    registry = OrgRegistry()
    for org in "abc":
        registry.set(org, OrgRuntime(org_id=org))
    registry.deploy_approval_hook(old, old)
    dropped: list[int] = []

    def _told() -> None:
        if not dropped:
            dropped.append(1)
            _in_a_thread(registry.invalidate, "b").join()

    model_epochs.watch(_told)
    try:
        registry.deploy_approval_hook(new, new)
    finally:
        model_epochs.watch(None)
    assert dropped and registry.get("b") is None
    assert [registry.get(org).approval_hook for org in "ac"] == [new, new]


@pytest.mark.parametrize("old, new", ((None, "new"), ("old", None)))
@pytest.mark.parametrize("how", ("registered", "renamed"))
async def test_an_org_registered_while_the_hook_is_put_in_force_has_it(how, old, new) -> None:
    from provisa.api.org_runtime import OrgRegistry, OrgRuntime

    registry = OrgRegistry()
    for org in "abc":
        registry.set(org, OrgRuntime(org_id=org))
    registry.deploy_approval_hook(old, old)
    came = OrgRuntime(org_id="d")
    came.approval_hook = came.approval_hook_config = old
    work = (registry.set, "d", came) if how == "registered" else (registry.rename, "b", "d")
    threads: list[Any] = []
    begun: list[int] = []

    def _told() -> None:
        if not begun:
            begun.append(1)
            threads.append(_in_a_thread(*work))

    model_epochs.watch(_told)
    try:
        registry.deploy_approval_hook(new, new)
        threads[0].join()
    finally:
        model_epochs.watch(None)
    assert {registry.get(org).approval_hook for org in registry.all_org_ids()} == {new}
    assert registry.get("d") is not None and (registry.get("b") is None) == (how == "renamed")


async def test_a_build_an_org_is_dropped_under_puts_the_hook_on_every_other_org(
    state, monkeypatch
) -> None:
    """No row of the model moves when the hook alone leaves the configuration file: the config
    watcher finds the runtime current, and would put right nothing this build left out."""
    from provisa.api import app as app_module
    from provisa.api.org_runtime import OrgRuntime
    from provisa.core.config_loader import parse_config_dict

    await _build(state, changed=False, hook=True)
    for org in ("b", "c"):
        state.org_registry.set(org, OrgRuntime(org_id=org))
    kept = state.org_registry.get("c")
    assert kept.approval_hook is state.approval_hook is not None
    real = OrgRuntime.take_approval_hook

    def _take(self, hook, config) -> None:
        real(self, hook, config)
        if self.org_id == "default" and hook is None:
            _in_a_thread(state.org_registry.invalidate, "b").join()

    monkeypatch.setattr(OrgRuntime, "take_approval_hook", _take)
    without = _config(False)
    state.config = parse_config_dict(without)
    await app_module._rebuild_schemas(without, converge=False)
    assert state.org_registry.get("b") is None
    assert await app_module._built_current()
    assert state.approval_hook is None and kept.approval_hook is None


@pytest.mark.parametrize("hooked_before", (True, False))
@pytest.mark.parametrize("moment", ("compiling", "publishing"))
async def test_a_build_begun_on_the_older_config_and_ending_last_keeps_the_newer_hook(
    state, monkeypatch, moment, hooked_before
) -> None:
    """The hook is set, or taken away, and another org's build puts that in force, while this
    org's build, begun before the change, is ``moment``."""
    from provisa.api import app as app_module
    from provisa.api.org_runtime import OrgRuntime
    from provisa.auth.approval_hook import create_hook, load_approval_hook_config
    from provisa.core.config_loader import parse_config_dict

    other = OrgRuntime(org_id="other")
    state.org_registry.set("other", other)
    newer = parse_config_dict(_config(False, hook=not hooked_before))
    config = load_approval_hook_config(newer.auth.approval_hook)
    hook = create_hook(config) if config is not None else None
    threads: list[Any] = []

    def _change() -> None:
        state.config = newer
        state.org_registry.deploy_approval_hook(hook, config)

    def _meanwhile() -> None:
        if not threads:
            threads.append(_in_a_thread(_change))
            threads[0].join(2)  # it ends, or waits until this build's own hook is in force

    if moment == "compiling":
        lower = app_module.lower_view_sql
        monkeypatch.setattr(app_module, "lower_view_sql", lambda st: (lower(st), _meanwhile()))
    else:
        publish = OrgRuntime.publish_model
        monkeypatch.setattr(OrgRuntime, "publish_model", lambda self: (_meanwhile(), publish(self)))
    await _build(state, changed=False, hook=hooked_before)
    threads[0].join()
    for runtime in (other, state._active_runtime()):
        assert runtime.approval_hook is hook
        assert runtime.approval_hook_config == config


async def test_a_build_the_hook_is_set_under_asks_it_for_its_own_tables(state, monkeypatch) -> None:
    from provisa.api import app as app_module
    from provisa.core.config_loader import parse_config_dict

    lower = app_module.lower_view_sql

    def _meanwhile(st: Any) -> None:
        lower(st)
        st.config = parse_config_dict(_config(False, hook=True))

    await _build(state, changed=False, hook=True)  # the org's own row flags the table
    state.config = parse_config_dict(_config(False))
    state.org_registry.deploy_approval_hook(None, None)
    monkeypatch.setattr(app_module, "lower_view_sql", _meanwhile)
    await app_module._rebuild_schemas(_config(False), converge=False)
    assert state.approval_hook is not None
    (table,) = (str(t["id"]) for t in state.tables if t["table_name"] == "orders")
    assert state.table_approval_hooks == {table: True}


def _busy(seconds: float) -> None:
    """Python code running on the thread, where a deadline that has passed is raised."""
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        pass


async def test_a_request_whose_deadline_passes_as_the_hook_is_put_in_force_puts_it_on_every_org() -> (
    None
):
    from provisa.api.org_runtime import OrgRegistry, OrgRuntime
    from provisa.core import request_deadline

    registry = OrgRegistry()
    for org in "abc":
        registry.set(org, OrgRuntime(org_id=org))
    ended: list[BaseException] = []
    told: list[int] = []

    def _told() -> None:
        if not told:
            told.append(1)
            _busy(1)

    def _request() -> None:
        try:
            with request_deadline.within(0.2):
                registry.deploy_approval_hook("new", "new")
                _busy(5)
        except TimeoutError as exc:
            ended.append(exc)

    model_epochs.watch(_told)
    try:
        _in_a_thread(_request).join()
    finally:
        model_epochs.watch(None)
    assert told and ended, "the request ends with its timeout once the hook is in force"
    assert [registry.get(org).approval_hook for org in "abc"] == ["new"] * 3


@pytest.mark.parametrize("hooked_before", (True, False))
async def test_a_request_whose_deadline_passes_as_its_model_is_published_puts_the_hook_on_every_org(
    state, monkeypatch, hooked_before
) -> None:
    """A configuration upload builds inside its request, whose time ends between its model being
    in force and the hook of that model being on the other orgs."""
    from provisa.api import app as app_module
    from provisa.api import graph_session
    from provisa.api.org_runtime import OrgRuntime
    from provisa.core import request_deadline
    from provisa.core.config_loader import parse_config_dict

    await _build(state, changed=False, hook=hooked_before)
    other = OrgRuntime(org_id="other")
    state.org_registry.set("other", other)
    assert (other.approval_hook is not None) == hooked_before
    publish = OrgRuntime.publish_model

    async def _rest_of_the_build(*_a: Any) -> None:
        _busy(5)

    monkeypatch.setattr(graph_session, "sweep", _rest_of_the_build)
    uploaded = _config(False, hook=not hooked_before)
    state.config = parse_config_dict(uploaded)
    with pytest.raises(TimeoutError), request_deadline.within(60) as deadline:

        def _publish(self: OrgRuntime) -> None:
            publish(self)
            deadline.expire("its time is over")
            _busy(1)

        monkeypatch.setattr(OrgRuntime, "publish_model", _publish)
        await app_module._rebuild_schemas(uploaded, converge=False)
    assert (state.approval_hook is None) == hooked_before
    assert other.approval_hook is state.approval_hook
    assert other.approval_hook_config == state.approval_hook_config


@pytest.mark.parametrize("hooked_before", (True, False))
async def test_a_build_reading_the_settings_while_they_are_reloaded_keeps_the_newer(
    state, monkeypatch, hooked_before
) -> None:
    """A reload sets the new settings, and another org's build puts their hook in force, while the
    default org's build waits on the store with the older ones."""
    from provisa.api import app as app_module
    from provisa.api.org_runtime import OrgRuntime
    from provisa.auth.approval_hook import create_hook, load_approval_hook_config
    from provisa.core.config_loader import parse_config_dict

    other = OrgRuntime(org_id="other")
    state.org_registry.set("other", other)
    state.org_id = "default"
    older, newer = _config(False, hook=hooked_before), _config(False, hook=not hooked_before)
    reloaded = parse_config_dict(newer)
    config = load_approval_hook_config(reloaded.auth.approval_hook)
    hook = create_hook(config) if config is not None else None
    state.raw_config = older
    store_config, read = app_module.store_config, []

    async def _reloaded_meanwhile(raw: dict, conn: Any) -> Any:
        out = await store_config(raw, conn)
        read.append(raw)
        if len(read) == 1:
            state.raw_config, state.config = newer, reloaded
            state.org_registry.deploy_approval_hook(hook, config)
        return out

    monkeypatch.setattr(app_module, "store_config", _reloaded_meanwhile)
    await _build(state, changed=False, hook=hooked_before)
    assert read[0] is older
    assert load_approval_hook_config(state.config.auth.approval_hook) == config
    for runtime in (other, state._active_runtime()):
        assert (runtime.approval_hook is None) == (hook is None)
        assert runtime.approval_hook_config == config


async def test_a_build_reads_the_request_timeouts_holding_no_lock_others_wait_for(
    state, monkeypatch
) -> None:
    """They are operator settings: just after a change, reading them is a read of the store."""
    from provisa.core import limits
    from provisa.security import meta_role

    longest, held = limits.longest_request_timeout, []

    def _read() -> float:
        registry = state.org_registry.approval_hook_lock
        held.append((registry._is_owned(), meta_role._LOCK.locked()))
        return longest()

    monkeypatch.setattr(limits, "longest_request_timeout", _read)
    await _build(state, changed=False)
    assert held and set(held) == {(False, False)}
