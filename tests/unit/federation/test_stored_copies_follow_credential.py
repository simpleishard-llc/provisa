# Copyright (c) 2026 Kenneth Stott
# Canary: fe8925b5-ba17-46a5-a9f7-a5adfe4421a2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1914: a stored copy of a source's rows is of the account the source is read as. Pointed at
another account -- another secret named for its password, its auth block or its code's secrets --
a landed copy is built again, and a materialized view built from the source is no longer taken
for its own rows."""

from __future__ import annotations

import pytest

from provisa.core.models import Source
from provisa.federation.replica_converge import _place, converge_replicas
from tests.unit.federation.test_replica_converge import model, plane  # noqa: F401

pytestmark = pytest.mark.unit

_A = {
    "password": "${secret:a}",
    "mapping": {
        "auth": {"type": "bearer", "token": "${secret:a}"},
        "secrets": {"API_KEY": "${secret:a_key}"},
    },
}


def _src(**kw) -> Source:
    fields = {
        "id": "src",
        "type": "postgresql",
        "host": "h",
        "port": 5432,
        "database": "d",
        "username": "a",
        **_A,
    }
    api_place = kw.pop("api_place", "a")
    source = Source(**{**fields, **kw})
    source.api_place = api_place
    return source


@pytest.mark.parametrize(
    "change",
    [
        {"password": "${secret:b}"},
        {"mapping": {**_A["mapping"], "auth": {"type": "bearer", "token": "${secret:b}"}}},
        {"mapping": {**_A["mapping"], "secrets": {"API_KEY": "${env:B_KEY}"}}},
        {"username": "b"},
        {"api_place": "b"},
    ],
    ids=["password", "mapping_auth", "code_secrets", "username", "api_sources_auth"],
)
async def test_landed_copy_rebuilt_for_another_credential(model, change):  # noqa: F811
    key = model.declare("orders", source=_src())
    await converge_replicas(model.state)
    await model.build(key)
    model.declare("orders", source=_src(**change))
    assert (await converge_replicas(model.state)).requested == [key]


async def test_landed_copy_of_an_unchanged_credential_is_not_rebuilt(model):  # noqa: F811
    key = model.declare("orders", source=_src())
    await converge_replicas(model.state)
    await model.build(key)
    model.declare("orders", source=_src())
    assert (await converge_replicas(model.state)).requested == []


def test_a_held_log_read_with_another_login_is_at_another_place():
    """A log a source holds is read as a source of its own (``logs.held.reading``): its login is in
    the settings it is read with."""
    from provisa.logs.held import Held

    def held(login: str) -> Source:
        source = _src(password="", mapping={})
        held_log = Held("postgresql", "audit", {"password": login})
        return source.model_copy(update={"mapping": {"read_as": held_log}})

    assert _place(held("${secret:a}")) != _place(held("${secret:b}"))


def test_the_place_holds_no_value_written_for_a_credential():
    """A value typed in place of a reference is never part of the digest: two such values give one
    place, as a secret rotated under one name does."""
    one = _src(password="hunter22", mapping={"auth": {"type": "bearer", "token": "tok-1"}})
    two = _src(password="swordfish", mapping={"auth": {"type": "bearer", "token": "tok-2"}})
    assert _place(one) == _place(two)


def test_a_source_naming_no_secret_keeps_its_place():
    """The place of a source naming no secret is the digest it always had."""
    import hashlib
    import json

    from provisa.federation.replica_converge import _SOURCE_IDENTITY, _plain

    bare = _src(password="", mapping={}, api_place=None)
    identity = {name: _plain(getattr(bare, name, None)) for name in _SOURCE_IDENTITY}
    assert _place(bare) == hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


# --- materialized views ---------------------------------------------------------------------------


def _moved(state, monkeypatch, **versions) -> None:
    """The connections of the sources ``versions`` names are at those versions (REQ-1914), and the
    model is built again."""
    from provisa.api import app_rebuild

    runtime = state._active_runtime()
    monkeypatch.setattr(runtime, "source_versions_now", {**runtime.source_versions_now, **versions})
    app_rebuild.lower_view_sql(state)


@pytest.fixture
def views(monkeypatch):
    from tests.unit.test_stored_view_readers import model as readers_model

    held = readers_model.__wrapped__(monkeypatch)
    built = next(held)
    state = built.state
    monkeypatch.setattr(state, "runtime_sources", {"pg": {"id": "pg"}}, raising=False)
    monkeypatch.setattr(state._active_runtime(), "source_versions_now", {"pg": 3, "other": 4})
    yield built
    next(held, None)


def test_a_view_over_a_source_that_moved_is_stale(views, monkeypatch):
    """A view read through another view from a source: once the source is pointed elsewhere, its
    stored rows are another definition's, though no SQL changed."""
    from provisa.api import app_rebuild
    from provisa.mv.models import MVStatus
    from tests.unit.test_stored_view_readers import _TOP_SQL

    state = views.state
    mv = views.store("sales.top", definition=_TOP_SQL)
    app_rebuild.lower_view_sql(state)
    assert mv.read_sources == frozenset({"pg"})
    assert mv.status == MVStatus.FRESH and not mv.built_for_another
    _moved(state, monkeypatch, pg=8)
    assert mv.status == MVStatus.STALE and mv.built_for_another


def test_a_view_is_not_stale_when_a_source_it_does_not_read_moves(views, monkeypatch):
    from provisa.api import app_rebuild
    from provisa.mv.models import MVStatus
    from tests.unit.test_stored_view_readers import _TOP_SQL

    state = views.state
    mv = views.store("sales.top", definition=_TOP_SQL)
    app_rebuild.lower_view_sql(state)
    _moved(state, monkeypatch, other=9)
    assert mv.status == MVStatus.FRESH and not mv.built_for_another


def test_a_materialized_view_declared_on_its_own_is_stale_once_its_source_moved(views, monkeypatch):
    """One that answers no view: its build records the versions it read, and the model built after
    its source moved marks it for rebuild."""
    from provisa.api import app_rebuild
    from provisa.mv.models import MVDefinition, MVStatus
    from provisa.mv.view_read import definition_read

    state = views.state
    sql = "SELECT id, name FROM sales.people"
    mv = MVDefinition(
        id="own",
        source_tables=["people"],
        target_catalog="pg",
        target_schema="mv",
        target_table="mv_own",
        sql=sql,
        semantic_sql=sql,
    )
    state.mv_registry.register(mv)
    app_rebuild.lower_view_sql(state)
    assert mv.read_sources == frozenset({"pg"})
    assert state.mv_registry.mark_refreshed(mv.id, 1, built=definition_read(mv, state))
    _moved(state, monkeypatch, pg=8)
    assert mv.status == MVStatus.STALE and mv.built_for_another


def test_a_build_started_before_its_source_moved_is_of_the_old_versions(views, monkeypatch):
    """The versions a build records are those it started with: a source that moves while it runs
    leaves its rows another definition's."""
    from provisa.api import app_rebuild
    from provisa.mv.models import MVStatus
    from provisa.mv.view_read import definition_read
    from tests.unit.test_stored_view_readers import _TOP_SQL

    state = views.state
    mv = views.store("sales.top", definition=_TOP_SQL)
    app_rebuild.lower_view_sql(state)
    started = definition_read(mv, state)
    _moved(state, monkeypatch, pg=8)
    assert not state.mv_registry.mark_refreshed(mv.id, 1, built=started)
    assert mv.status == MVStatus.STALE


def test_the_fleet_record_tells_a_view_built_before_its_source_moved():
    """The version the region's record holds (``mv_build_state``) is of the sources' versions too,
    so another worker, or this one restarted, takes rows built before the move for another
    definition's; a definition stating none has the version it always had."""
    import hashlib

    from provisa.mv.models import Definition, sources_digest

    before = Definition("sales.top", "SELECT 1", "t", sources_digest(frozenset({"pg"}), {"pg": 3}))
    after = before._replace(sources=sources_digest(frozenset({"pg"}), {"pg": 8}))
    assert before.version != after.version
    # What the view's log is of: its SQL, whatever the versions of its sources.
    own = Definition(after.view, after.sql, after.through).version
    assert before.version.split(":")[0] == after.version.split(":")[0] == own

    legacy = Definition("sales.top", "SELECT 1", "t")
    assert (
        legacy.version == hashlib.sha256(repr(("sales.top", "SELECT 1", "t")).encode()).hexdigest()
    )


# --- code sources named before the model is in force ----------------------------------------------


def _password(reference: str):
    async def _write(conn) -> None:
        from sqlalchemy import update

        from provisa.core.schema_org import sources

        await conn.execute_core(
            update(sources).where(sources.c.id == "crm").values(password_ref=reference)
        )

    return _write


def _read_of_the_source(state) -> str:
    """Whether a request governed by the model in force now, on a thread of its own, may read the
    source ``crm``: ``read``, or ``refused`` while its connection is newer than that model."""
    import contextvars
    import threading

    from provisa.api.errors import SourceBeingRebuilt
    from provisa.api.org_runtime import sources_of
    from provisa.core.request_context import set_current_env, set_current_org

    env = state._active_runtime().env
    done: list[str] = []

    def _run() -> None:
        set_current_org("default")
        set_current_env(None if env == "prod" else env)
        try:
            sources_of(state).refuse_source("crm")
            done.append("read")
        except SourceBeingRebuilt:
            done.append("refused")

    thread = threading.Thread(target=contextvars.Context().run, args=(_run,))
    thread.start()
    thread.join(60)
    assert done, "the request did not end"
    return done[0]


@pytest.fixture
def rebuilt(control_plane, monkeypatch):
    """The process's state over a control plane of this test's own, its prod environment bound, as
    the real rebuild runs it (test_rebuild_beside_the_model.py)."""
    from types import SimpleNamespace

    from tests.unit.test_rebuild_beside_the_model import state as beside

    held = beside.__wrapped__(SimpleNamespace(param="prod"), control_plane, monkeypatch)
    yield next(held)
    next(held, None)


async def test_no_read_of_a_source_with_another_credential_is_answered_before_its_code_is_named(
    rebuilt, monkeypatch
) -> None:
    """A code source's attach is of the code and credential the last schema build named
    (``codesource.attach.prepare``). A read the new model governs before the build names them would
    be answered as the account before, and kept as the new model's: the build names them before
    its model is in force, while the model before refuses the source."""
    from provisa.codesource import attach
    from tests.unit.test_rebuild_beside_the_model import _build

    state = rebuilt
    monkeypatch.setenv("CRM_A", "a")
    monkeypatch.setenv("CRM_B", "b")
    await _build(state, masked=False, then=_password("${env:CRM_A}"))
    named = attach.prepare
    seen: list[str] = []

    async def _prepare(state) -> None:
        seen.append(_read_of_the_source(state))
        await named(state)

    monkeypatch.setattr(attach, "prepare", _prepare)
    await _build(state, masked=False, then=_password("${env:CRM_B}"))
    assert seen == ["refused"]
    assert _read_of_the_source(state) == "read"


# --- a bitemporal view's history across a source's move -------------------------------------------


@pytest.fixture(params=["refresh", "event loop"])
def history(request, control_plane, monkeypatch):
    """The bitemporal views of test_history_view_rights.py, built by the real refresh, each as its
    region's record keeps it."""
    from tests.unit import test_history_view_rights as rights

    held = rights.model.__wrapped__(monkeypatch)
    built = next(held)
    yield rights.refreshed.__wrapped__(built, control_plane, monkeypatch, request)
    next(held, None)


def _source_at(history, monkeypatch, version: int | None) -> None:
    """The view ``totals`` reads the source ``pg`` at ``version``, as a model build states it; None:
    as one built before the versions of its sources were stated."""
    from provisa.mv.models import sources_digest
    from provisa.mv.view_read import build_of

    state = history.model.state
    mv = build_of("sales.totals", state)
    runtime = state._active_runtime()
    if version is None:
        monkeypatch.setattr(mv, "read_sources", frozenset())
    else:
        monkeypatch.setattr(mv, "read_sources", frozenset({"pg"}))
        monkeypatch.setattr(
            runtime, "source_versions_now", {**runtime.source_versions_now, "pg": version}
        )
        # The model in force is read with the source as it is now.
        monkeypatch.setattr(runtime.model, "sources_at", max(runtime.model.sources_at, version))
    monkeypatch.setattr(
        mv, "sources_at", sources_digest(mv.read_sources, runtime.source_versions_now)
    )


@pytest.mark.parametrize("first", [3, None], ids=["stated", "recorded before sources were"])
async def test_a_history_is_read_before_its_source_moved(history, monkeypatch, first) -> None:
    """A source pointed at another account gives the view's rows another definition, built anew; the
    versions logged before are still of the view's columns, and a narrowed reader reads them."""
    from tests.unit.test_history_view_rights import _COUNTS, _READS, FEB, JAN, MAR, _as_of

    views_model, read = history.model, _READS["totals"]
    _source_at(history, monkeypatch, first)
    await history.first("totals", _COUNTS, JAN)
    _source_at(history, monkeypatch, 8)
    assert await history.build("totals", MAR) is None
    assert await views_model.sql("region_ruled", read, _as_of(FEB)) == [("east", 1)]


async def test_a_history_redefined_with_its_source_moved_is_refused_before_it(
    history, monkeypatch
) -> None:
    from tests.unit.test_history_view_rights import _COUNTS, _OTHERS, _READS, FEB, JAN, MAR, _as_of

    views_model, read = history.model, _READS["totals"]
    _source_at(history, monkeypatch, 3)
    await history.first("totals", _OTHERS["over all"], JAN)
    history.define("totals", _COUNTS)
    _source_at(history, monkeypatch, 8)
    assert await history.build("totals", MAR) is None
    with pytest.raises(PermissionError, match=f"totals.*as recorded from {MAR}"):
        await views_model.sql("region_ruled", read, _as_of(FEB))
