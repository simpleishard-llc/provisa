# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c8e1f-6a27-4b93-9e4d-3f1a7c2b8e60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: one table of replica facts per org environment in each worker
(``provisa._encoders.freshness``, rust/ops/freshness), in place of the records the process's
view held. Python's read backstop (``query_residency.ensure_resident``) takes its verdict from
it first, and the verdict is the one the old rule gave; an old copy is served from it only while
the permission Python gave lasts, which the background reader extends while the copy's refresh is
still asked for."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import itertools
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from provisa._encoders import freshness
from provisa.core import model_epochs
from provisa.core.request_context import (
    current_org,
    reset_current_env,
    reset_current_org,
    set_current_env,
    set_current_org,
)
from provisa.federation import replica_state, replica_state_view
from provisa.federation.plan import _needs_prep
from provisa.federation.query_residency import (
    _freshness_state,
    _node,
    is_stale_of,
    replica_rule,
)
from provisa.federation.replica_state import ReplicaRecord, RetryPolicy
from provisa.federation.replica_state_view import ReplicaStateView, view_for
from tests.unit.test_query_residency import (
    STORE,
    _Backend,
    _built,
    _failed_rebuild,
    _key,
    _record,
    _residency,
    _source,
    _state,
    _Runner,
    _table,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def plane(control_plane):
    return control_plane.org()


@pytest.fixture
def wiring(monkeypatch, plane):
    """As test_query_residency's: the config is the registry, the store has one identity, and a
    runner builds what is asked for when kicked."""

    async def _sources(state, conn=None):
        return list(state.config.sources)

    async def _tables(state, conn=None):
        return list(state.config.tables)

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _sources)
    monkeypatch.setattr("provisa.federation.registry_view.registered_tables", _tables)
    monkeypatch.setattr("provisa.federation.replica_builds.store_identity", lambda state: STORE)
    monkeypatch.setattr("provisa.federation.query_residency._BUILD_POLL_S", 0.01)
    runner = _Runner(plane)
    monkeypatch.setattr("provisa.federation.replica_builds.kick", runner.kick)
    return runner


ORG = "org-a"
NOW = 1_000_000.0


def _landed(
    key,
    *,
    age: float | None,
    store: str = STORE,
    state: str = replica_state.IDLE,
    partial: bool = False,
    definition: str = "d1",
) -> ReplicaRecord | None:
    """A record of ``key`` whose copy is ``age`` seconds old at :data:`NOW` (None: never
    built) in ``store``, its build now in ``state``."""
    built = None if age is None else datetime.fromtimestamp(NOW - age, UTC)
    return ReplicaRecord(
        key=key,
        build_state=replica_state.BUILDING if partial else state,
        requested_at=None,
        requested_reason=None,
        build_started_at=None,
        build_holder=None,
        build_method=None,
        rows_copied=1,
        completed_at=built,
        next_refresh_at=None,
        content_hash=None,
        built_store=None if age is None else store,
        last_error="down" if state == replica_state.FAILED else None,
        failed_at=datetime.fromtimestamp(NOW, UTC) if state == replica_state.FAILED else None,
        waiting_on=None,
        definition_hash=definition,
        built_columns=None,
        model_stamp=None,
        load_kind=None,
        retired_at=None,
        build_progress={"first": True, "done": 1, "total": 2} if partial else None,
    )


def _old_rule(source, table, record, *, store, serves, protected, role, now) -> bool:
    """Whether the read backstop's rule before the replica facts (``_stale``) found the replica
    fresh for the reader: the staleness oracle (``is_stale_of``) under the residency plan's own
    decision for a load-protected source (``plan._needs_prep``)."""
    if source.freshness_gate and record is not None and record.partial:
        return False
    state_ = _freshness_state(record, store) if serves else None
    is_stale = is_stale_of(
        [source], {source.id: [table]}, {_node(table): state_}, now, reader_role=role
    )
    resident = state_ is not None and state_["last_refresh_at"] is not None
    return not _needs_prep(source, is_stale, None, now, protected, lambda _sid: resident)


_SIGNALS = {
    # name: (source settings, table settings)
    "ttl": (dict(change_signal="ttl"), dict(cache_ttl=60)),
    "ttl, no table ttl": (dict(change_signal="ttl", cache_ttl=60), dict(cache_ttl=None)),
    "ttl 0": (dict(change_signal="ttl"), dict(cache_ttl=0)),
    "probe": (dict(change_signal="probe"), dict(cache_ttl=60)),
    "ttl_probe": (dict(change_signal="ttl_probe"), dict(cache_ttl=60)),
    "native": (dict(change_signal="native"), dict(cache_ttl=None)),
    "debezium": (dict(change_signal="debezium"), dict(cache_ttl=60)),
    "signal": (dict(change_signal="signal"), dict(cache_ttl=None)),
    "never expires": (dict(change_signal="ttl"), dict(cache_ttl=-1)),
    "gate ttl": (dict(change_signal="ttl", cache_ttl=60, freshness_gate=True), dict(cache_ttl=60)),
    "gate probe": (
        dict(change_signal="probe", cache_ttl=60, freshness_gate=True),
        dict(cache_ttl=60),
    ),
}
_AGES = (None, 0.0, 30.0, 60.0, 61.0, 300.0, 86_400.0 * 30)
_ROLES = ((None, {}), ("analyst", {"analyst": 600}), ("analyst", {"analyst": 10}))
_STATES = (replica_state.IDLE, replica_state.REQUESTED, replica_state.FAILED)
_PROTECTION = ("none", "own", "sibling")
_STORES = ("this", "another", "unfitting")


@pytest.mark.parametrize("signal", list(_SIGNALS))
def test_the_facts_give_the_old_rules_verdict_over_every_combination(signal):
    """Signal x age x role TTL x failure x load protection x store x partial first build: the
    table says fresh exactly where the old rule did, and for a source gated on freshness says
    nothing (Python's own predicate judges it, as before)."""
    source_kw, table_kw = _SIGNALS[signal]
    checked = 0
    for age, (role, role_ttl), build, protection, where, partial in itertools.product(
        _AGES, _ROLES, _STATES, _PROTECTION, _STORES, (False, True)
    ):
        if partial and age is None:
            continue
        source = _source("src", load_protected=protection == "own", **source_kw)
        table = _table("src", "t", **table_kw)
        table.role_ttl = role_ttl
        key = _key(table)
        record = _landed(
            key,
            age=age,
            store="other-store" if where == "another" else STORE,
            state=build,
            partial=partial,
        )
        view = ReplicaStateView()
        if where == "unfitting":
            view.await_definition(ORG, key, "d2")  # the model wants a definition not built yet
        view.read(ORG, key, record)
        # "sibling": the source's read is load-protected by another table the statement reads.
        protected = protection != "none"
        rule = replica_rule(source, table, role)
        verdict, held = view.judge(ORG, key, rule, protected=protected, store=STORE, now=NOW)
        assert held is record
        old = _old_rule(
            source,
            table,
            record,
            store=STORE,
            serves=view.serves(ORG, key, record),
            protected=protected,
            role=role,
            now=NOW,
        )
        case = (signal, age, role, role_ttl, build, protection, where, partial)
        if source.freshness_gate:
            assert verdict == freshness.PYTHON, case
        else:
            assert (verdict == freshness.FRESH) is old, case
            assert verdict in (freshness.FRESH, freshness.PYTHON), case
        checked += 1
    assert checked > 1000


def test_an_unknown_replica_and_a_lapsed_permission_are_pythons():
    view = ReplicaStateView()
    key = ("src", "public", "t")
    rule = freshness.Rule.timed(60.0)
    assert view.judge(ORG, key, rule, protected=False, store=STORE, now=NOW)[0] == freshness.PYTHON
    requested = _landed(key, age=600.0, state=replica_state.REQUESTED)
    view.read(ORG, key, requested)
    view.grant_old_on(ORG, key, requested, warn=False, now=NOW)
    assert (
        view.judge(ORG, key, rule, protected=False, store=STORE, now=NOW + 0.1)[0] == freshness.OLD
    )
    after = NOW + replica_state_view.OLD_S
    assert (
        view.judge(ORG, key, rule, protected=False, store=STORE, now=after)[0] == freshness.PYTHON
    )
    # A warned permission is given on a record whose last build failed.
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    view.read(ORG, key, failed)
    view.grant_old_on(ORG, key, failed, warn=True, now=NOW)
    assert (
        view.judge(ORG, key, rule, protected=False, store=STORE, now=NOW)[0] == freshness.OLD_WARNED
    )
    # An engine moved to another store since reads nothing of this one's copies.
    moved = view.judge(ORG, key, rule, protected=True, store="another-store", now=NOW)
    assert moved[0] == freshness.PYTHON
    # A record read again ends the permission: Python gives the next one.
    view.read(ORG, key, _landed(key, age=600.0, state=replica_state.REQUESTED))
    assert view.judge(ORG, key, rule, protected=False, store=STORE, now=NOW)[0] == freshness.PYTHON


def test_each_org_environment_has_its_own_table():
    view = ReplicaStateView()
    key = ("src", "public", "t")
    view.read(ORG, key, _landed(key, age=1.0))
    token = set_current_env("staging")
    try:
        assert view.known(ORG, key) == (False, None)
    finally:
        reset_current_env(token)
    assert view.known(ORG, key)[0]
    assert view.known("org-b", key) == (False, None)
    view.forget(ORG)
    assert view.known(ORG, key) == (False, None)


_ID, _NAME = ["id", "bigint"], ["name", "text"]
_TYPES = dict([_ID, _NAME])


def _pets(*columns: str, types: dict[str, str | None] | None = None, **kw):
    """The pets table as a model that declares ``columns`` registers it: each model's is a new
    object, as each generation of the registry's copy is."""
    return _table(
        "pets-db",
        "pets",
        columns=[
            SimpleNamespace(
                name=name,
                data_type=(types or _TYPES)[name],
                native_type=None,
                native_filter_type=None,
                embedding=False,
                is_primary_key=name == "id",
            )
            for name in columns
        ],
        **kw,
    )


def _reload(state, table, *, stamp: int) -> None:
    """This worker loads the model at ``stamp``, in which ``table`` stands as given. No
    convergence runs: the worker only answers queries."""
    state.config.tables[:] = [table]
    state.model_stamp = stamp
    state.replica_routes = dataclasses.replace(state.replica_routes)


def test_a_definition_change_on_a_worker_that_only_answers_queries():
    """Convergence runs only in processes that do background work; there it says which standing
    copy cannot answer the model. A worker that only answers queries never hears of it: its reads
    judge the copy by the columns their own model declares. Neither serves a copy that lacks a
    column added to the model until the rebuild lands."""
    key = ("src", "public", "t")
    source = _source("src")
    table = _pets("id", "name", cache_ttl=60)
    rule = replica_rule(source, table, None)
    record = dataclasses.replace(_landed(key, age=1.0, definition="d1"), built_columns=[_ID])
    background, answering = ReplicaStateView(), ReplicaStateView()
    for view in (background, answering):
        view.read(ORG, key, record)
        assert view.serves(ORG, key, record)
    at = model_epochs.current()
    background.await_definition(ORG, key, "d2")
    assert model_epochs.current() != at
    answering.model_declares(ORG, key, table, platform="postgres", stamp=1)
    for view in (background, answering):
        if not view.known(ORG, key)[0]:
            view.read(ORG, key, record)  # the read re-reads the record
        verdict, _held = view.judge(ORG, key, rule, protected=False, store=STORE, now=NOW)
        old = _old_rule(
            source,
            table,
            record,
            store=STORE,
            serves=view.serves(ORG, key, record),
            protected=False,
            role=None,
            now=NOW,
        )
        assert (verdict == freshness.FRESH) is old is False
        # What the compiled adapter reads, which asks the facts alone.
        facts = view.facts(ORG).judge(key, rule, protected=False, store=STORE, now=NOW)
        assert facts[0] == freshness.PYTHON
    # The rebuild of the definition lands: both serve it.
    rebuilt = dataclasses.replace(record, definition_hash="d2", built_columns=[_ID, _NAME])
    for view in (background, answering):
        view.read(ORG, key, rebuilt)
        assert (
            view.judge(ORG, key, rule, protected=False, store=STORE, now=NOW)[0] == freshness.FRESH
        )


def _raw(state, table) -> int:
    """The facts' own verdict on a read of ``table`` now: all the compiled adapter asks."""
    return (
        view_for(state)
        .facts(current_org.get(None))
        .judge(
            _key(table),
            replica_rule(state.config.sources[0], table, None),
            protected=False,
            store=STORE,
            now=time.time(),
        )[0]
    )


@pytest.mark.asyncio
async def test_a_query_only_worker_does_not_serve_a_copy_without_an_added_column(wiring, plane):
    """No convergence runs in this process: the read itself finds that the copy lacks a column its
    model declares, asks for the build and waits for it, as for a replica that is not there."""
    before = _pets("id")
    state = _state([_source("pets-db")], [before], _Backend(), plane)
    await _built(plane, before)
    assert (await _residency(state, {"pets-db"})).built == []
    assert _raw(state, before) == freshness.FRESH

    after = _pets("id", "name")
    wiring.columns[_key(after)] = [_ID, _NAME]
    _reload(state, after, stamp=2)
    assert (await _residency(state, {"pets-db"})).built == [("pets-db", "pets")]
    assert wiring.built == [_key(after)]
    assert _raw(state, after) == freshness.FRESH
    assert (await _residency(state, {"pets-db"})).built == []  # the rebuilt copy is served
    assert wiring.built == [_key(after)]


@pytest.mark.asyncio
async def test_a_retyped_column_is_not_served_and_a_removed_one_is(wiring, plane):
    """The rule convergence keeps (``replica_converge.still_answers``): a column retyped is one
    the copy lacks; one removed leaves a copy that answers all the model can ask."""
    both = _pets("id", "name")
    state = _state([_source("pets-db")], [both], _Backend(), plane)
    await _built(plane, both)
    _reload(state, _pets("id"), stamp=2)
    assert (await _residency(state, {"pets-db"})).built == []
    wiring.columns[_key(both)] = [["id", "text"]]
    _reload(state, _pets("id", types={"id": "text"}), stamp=3)
    assert (await _residency(state, {"pets-db"})).built == [("pets-db", "pets")]


@pytest.mark.asyncio
async def test_a_table_with_a_column_of_no_resolved_type_is_not_judged(wiring, plane):
    """As convergence does: no build can be made of it until its types are resolved."""
    pets = _pets("id")
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets)
    _reload(state, _pets("id", "name", types={"id": "bigint", "name": None}), stamp=2)
    assert (await _residency(state, {"pets-db"})).built == []


@pytest.mark.asyncio
async def test_the_background_reader_never_makes_an_unfitting_copy_fresh(wiring, plane):
    """The adapter asks the facts alone, so what the reader publishes says the copy does not
    fit, whoever read the record."""
    before = _pets("id")
    state = _state([_source("pets-db")], [before], _Backend(), plane)
    await _built(plane, before)
    await _residency(state, {"pets-db"})
    after = _pets("id", "name")
    view, org = view_for(state), current_org.get(None)
    view.model_declares(org, _key(after), after, platform="postgres", stamp=2)
    assert _raw(state, after) == freshness.PYTHON  # at once, before any record is read again
    view.read(org, _key(after), await _record(plane, after))
    await view.reread(state, everything=True)
    assert view.known(org, _key(after))[0] and _raw(state, after) == freshness.PYTHON


@pytest.mark.asyncio
async def test_a_build_of_the_old_columns_that_lands_during_the_wait_is_not_served(wiring, plane):
    """The node that builds had not loaded the model yet: what it lands lacks the column too, so
    the read asks again and is answered by the build that has it."""
    before, after = _pets("id"), _pets("id", "name")
    state = _state([_source("pets-db")], [after], _Backend(), plane)
    await _built(plane, before)
    wiring.columns[_key(after)] = [_ID]
    run = wiring.run

    async def reloads_after_one_build() -> None:
        await run()
        if wiring.built:
            wiring.columns[_key(after)] = [_ID, _NAME]

    wiring.run = reloads_after_one_build
    read = await asyncio.wait_for(_residency(state, {"pets-db"}), 20)
    assert read.built == [("pets-db", "pets")]
    assert (await _record(plane, after)).built_columns == [_ID, _NAME]
    assert wiring.built == [_key(after)] * 2


@pytest.mark.asyncio
async def test_a_worker_behind_the_model_a_copy_was_built_for_asks_for_no_build(wiring, plane):
    """A newer model removed a column and its build landed; this worker has not loaded it yet. A
    build could give it nothing else, so it asks for none and reads the copy."""
    behind = _pets("id", "name")
    state = _state([_source("pets-db")], [behind], _Backend(), plane)
    await _built(plane, _pets("id"), model_stamp=2)
    assert (await _residency(state, {"pets-db"})).built == []
    assert wiring.kicks == 0 and _raw(state, behind) == freshness.FRESH
    state.model_stamp = 2  # level with it, and the model still declares the column
    wiring.columns[_key(behind)] = [_ID, _NAME]
    assert (await _residency(state, {"pets-db"})).built == [("pets-db", "pets")]


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_a_build_asked_for_by_a_newer_model_says_nothing_of_the_copy_that_stands(
    wiring, plane, failed
):
    """The record carries the stamp its build was asked for under, while its columns are still
    those of the copy before: that copy is judged by this worker's model, however new the stamp."""
    before, after = _pets("id"), _pets("id", "name")
    state = _state([_source("pets-db")], [after], _Backend(), plane)
    state.model_stamp = 2
    await _built(plane, before, model_stamp=1)
    async with plane.acquire() as conn:
        await replica_state.request_build(conn, _key(after), "definition", model_stamp=3)
        if failed:
            now, retry = datetime.now(UTC), RetryPolicy(60, 3600)
            await replica_state.claim(conn, _key(after), holder="test:1", retry=retry, now=now)
            await replica_state.record_failed(conn, _key(after), error="down", now=now)
    record = await _record(plane, after)
    assert (record.model_stamp, record.built_columns) == (3, [_ID])
    if failed:
        with pytest.raises(replica_state.ReplicaBuildFailed, match="down"):
            await _residency(state, {"pets-db"})
        assert _raw(state, after) == freshness.PYTHON
        return
    wiring.columns[_key(after)] = [_ID, _NAME]
    assert (await _residency(state, {"pets-db"})).built == [("pets-db", "pets")]
    assert wiring.built == [_key(after)]  # it joined the build asked for


def test_each_environments_model_judges_its_own_reads():
    view, key = ReplicaStateView(), ("pets-db", "pet_store", "pets")
    record = dataclasses.replace(_landed(key, age=1.0), built_columns=[_ID])
    view.model_declares(ORG, key, _pets("id"), platform="postgres", stamp=1)
    token = set_current_env("staging")
    try:
        view.model_declares(ORG, key, _pets("id", "name"), platform="postgres", stamp=1)
        assert not view.serves(ORG, key, record)
    finally:
        reset_current_env(token)
    assert view.serves(ORG, key, record)


# --- what Python's read backstop does with them -------------------------------------------------


@pytest.mark.asyncio
async def test_a_fresh_replica_is_answered_from_the_facts(wiring, plane):
    pets = _table("pets-db", "pets")
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets)
    first = await _residency(state, {"pets-db"})
    acquires = state.tenant_db.acquires
    seen: list[int] = []
    view = view_for(state)
    real = view.judge

    def judge(*args, **kw):
        verdict = real(*args, **kw)
        seen.append(verdict[0])
        return verdict

    view.judge = judge
    again = await _residency(state, {"pets-db"})
    assert seen == [freshness.FRESH]
    assert again.replicas_read == first.replicas_read
    assert state.tenant_db.acquires == acquires


async def _expired(plane, table, *, seconds: float = 600.0) -> datetime:
    at = datetime.now(UTC) - timedelta(seconds=seconds)
    await _built(plane, table, at=at)
    return at


@pytest.mark.asyncio
async def test_a_burst_at_expiry_asks_once_and_the_rest_are_answered_from_the_facts(
    wiring, plane, monkeypatch
):
    """The first read past the age goes to Python: one record read, one build request; Python
    answers it from the old copy and lets the reads of the next moment do the same, so they are
    answered from the facts, never by Python."""
    wiring.hold = True  # the refresh is still running throughout
    # Long enough that the 15 hand-offs of the lock fall inside it on any host.
    monkeypatch.setattr(replica_state_view, "OLD_S", 5.0)
    requests: list[bool] = []
    real_request = replica_state.request_build

    async def counting(conn, key, reason, **kw):
        made = await real_request(conn, key, reason, **kw)
        requests.append(made)
        return made

    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    at = await _expired(plane, pets)
    monkeypatch.setattr("provisa.federation.replica_state.request_build", counting)
    view = view_for(state)
    real = view.judge
    verdicts: list[int] = []

    def judge(*args, **kw):
        verdict = real(*args, **kw)
        verdicts.append(verdict[0])
        return verdict

    view.judge = judge
    burst = await asyncio.gather(*[_residency(state, {"pets-db"}) for _ in range(16)])
    assert requests == [True]
    assert state.tenant_db.acquires == 1  # one record read; the request was made on it
    for residency in burst:
        assert abs((residency.replicas_read[_key(pets)] - at).total_seconds()) <= 1e-3
        assert residency.past_freshness == {}
        # REQ-2404: the facts alone judge the next one, as this one: its read is kept.
        [asks] = residency.by_facts
        assert asks.facts is view.facts(current_org.get(None))
        assert (asks.key, asks.rule) == (_key(pets), freshness.Rule.timed(60.0))
        assert (asks.protected, asks.store) == (False, STORE)
    # Every read but the first is answered from the facts: at its first look, or at its look
    # under the lock it waited for while the first read the record.
    assert verdicts.count(freshness.OLD) == 15 and freshness.FRESH not in verdicts
    verdicts.clear()
    await _residency(state, {"pets-db"})
    assert verdicts == [freshness.OLD] and state.tenant_db.acquires == 1


@pytest.mark.asyncio
async def test_a_failed_refresh_is_answered_from_the_facts_with_its_warning(
    wiring, plane, monkeypatch
):
    # Long enough that no host is too slow for the reads below to fall inside it.
    monkeypatch.setattr(replica_state_view, "OLD_S", 5.0)
    from tests.unit.test_query_residency import _failed_rebuild

    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _expired(plane, pets)
    await _failed_rebuild(plane, pets)
    first = await _residency(state, {"pets-db"})
    acquires = state.tenant_db.acquires
    again = await _residency(state, {"pets-db"})
    assert again.past_freshness == first.past_freshness != {}
    assert len(first.by_facts) == len(again.by_facts) == 1  # kept, its warning with it
    assert state.tenant_db.acquires == acquires
    org = current_org.get(None)  # the org the test binds, if any
    assert (
        view_for(state).judge(
            org,
            _key(pets),
            replica_rule(state.config.sources[0], pets, None),
            protected=False,
            store=STORE,
            now=time.time(),
        )[0]
        == freshness.OLD_WARNED
    )


async def _run_reader(state):
    return asyncio.get_running_loop().create_task(replica_state_view.keep(state))


@pytest.mark.asyncio
async def test_while_the_refresh_runs_the_reader_keeps_the_old_copy_served_and_stopped_it_lapses(
    wiring, plane, monkeypatch
):
    monkeypatch.setattr(replica_state_view, "TICK_S", 0.02)
    monkeypatch.setattr(replica_state_view, "EVERY_TICKS", 5)
    # A permission of a second: a slow tick of the reader on a loaded host still extends it.
    monkeypatch.setattr(replica_state_view, "OLD_S", 1.0)
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    source = _source("pets-db")
    state = _state([source], [pets], _Backend(), plane)
    await _expired(plane, pets)
    await _residency(state, {"pets-db"})  # Python asks for the refresh and gives the permission
    view = view_for(state)
    rule = replica_rule(source, pets, None)

    def verdict() -> int:
        return view.judge(
            current_org.get(None), _key(pets), rule, protected=False, store=STORE, now=time.time()
        )[0]

    reader = await _run_reader(state)
    try:
        for _ in range(30):  # 3 s: three times the permission's own length
            await asyncio.sleep(0.1)
            assert verdict() == freshness.OLD
    finally:
        reader.cancel()
    await asyncio.sleep(replica_state_view.OLD_S + 0.1)
    assert verdict() == freshness.PYTHON  # stopped, the permission lapsed


@pytest.mark.asyncio
async def test_the_reader_follows_a_completed_refresh_and_ends_the_permission(
    wiring, plane, monkeypatch
):
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    source = _source("pets-db")
    state = _state([source], [pets], _Backend(), plane)
    await _expired(plane, pets)
    await _residency(state, {"pets-db"})
    await wiring.run()  # the refresh lands
    landed = (await _record(plane, pets)).completed_at
    view = view_for(state)
    await view.reread(state, everything=False)
    assert view.known(current_org.get(None), _key(pets))[1].completed_at == landed
    rule = replica_rule(source, pets, None)
    assert view.judge(
        current_org.get(None), _key(pets), rule, protected=False, store=STORE, now=time.time()
    )[0] == (freshness.FRESH)
    assert view._table(current_org.get(None)).old(_key(pets)) is None


@pytest.mark.asyncio
async def test_every_worker_follows_a_build_another_node_made(wiring, plane):
    """Two workers read a replica; another node rebuilds it. Each worker's reader re-reads the
    record within its next pass, and its next read is answered from the new build, with no
    read of the record of its own."""
    pets = _table("pets-db", "pets", cache_ttl=3600)
    workers = [_state([_source("pets-db")], [pets], _Backend(), plane) for _ in range(2)]
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=30))
    for state in workers:
        await _residency(state, {"pets-db"})
    await _built(plane, pets)  # another node
    rebuilt = (await _record(plane, pets)).completed_at
    for state in workers:
        await view_for(state).reread(state, everything=True)
        acquires = state.tenant_db.acquires
        residency = await _residency(state, {"pets-db"})
        assert residency.replicas_read[_key(pets)] == rebuilt
        assert state.tenant_db.acquires == acquires


class _Down:
    """A control plane that cannot be reached."""

    acquires = 0

    def acquire(self):
        raise ConnectionRefusedError("control plane down")


@pytest.mark.asyncio
async def test_with_the_control_plane_down_standing_copies_answer_and_timed_ones_go_to_python(
    wiring, plane
):
    pushed = _table("feed-db", "orders", cache_ttl=60)
    timed = _table("pets-db", "pets", cache_ttl=60)
    feed, pets_source = _source("feed-db", change_signal="native"), _source("pets-db")
    state = _state([feed, pets_source], [pushed, timed], _Backend(), plane)
    for t in (pushed, timed):
        await _built(plane, t, at=datetime.now(UTC) - timedelta(seconds=30))
    await _residency(state, {"feed-db", "pets-db"})
    state.tenant_db = _Down()
    view = view_for(state)
    await view.reread(state, everything=True)  # logged; the facts stay as they were
    later = time.time() + 3600
    assert (
        view.judge(
            current_org.get(None),
            _key(pushed),
            replica_rule(feed, pushed, None),
            protected=False,
            store=STORE,
            now=later,
        )[0]
        == freshness.FRESH
    )
    assert (
        view.judge(
            current_org.get(None),
            _key(timed),
            replica_rule(pets_source, timed, None),
            protected=False,
            store=STORE,
            now=later,
        )[0]
        == freshness.PYTHON
    )
    # Python's path fails as it does without the reader.
    with pytest.raises(ConnectionRefusedError):
        await _check_python_fails(state)


async def _check_python_fails(state):
    """A read an hour later, past the timed replica's TTL."""
    real = time.time
    try:
        time.time = lambda: real() + 3600
        await _residency(state, {"feed-db", "pets-db"})
    finally:
        time.time = real


def test_the_reader_binds_each_org_environment_it_reads():
    seen: list[tuple] = []

    class _Db:
        def acquire(self):
            from provisa.core.request_context import current_env, current_org

            seen.append((current_org.get(None), current_env.get()))
            raise ConnectionRefusedError("down")

    state = type("S", (), {"tenant_db": _Db()})()
    view = view_for(state)
    key = ("src", "public", "t")
    for org, env in (("org-a", None), ("org-b", "staging")):
        tokens = set_current_org(org), set_current_env(env)
        try:
            view.read(org, key, _landed(key, age=1.0))
        finally:
            reset_current_env(tokens[1])
            reset_current_org(tokens[0])
    import provisa.federation.replica_builds as rb

    real = rb.store_identity
    rb.store_identity = lambda state: STORE
    try:
        asyncio.run(view.reread(state, everything=True))
    finally:
        rb.store_identity = real
    assert sorted(seen, key=str) == sorted([("org-a", None), ("org-b", "staging")], key=str)


# --- Second review (N1-N4): permissions land on the record judged; the reader per org environment


def test_a_read_grants_only_onto_the_record_it_judged():
    """N1. A read lets go of the replica's lock before it grants; a record another read
    published meanwhile was never judged by it, and gets no permission from it."""
    view = ReplicaStateView()
    key = ("src", "public", "t")
    rule = freshness.Rule.timed(60.0)
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    view.read(ORG, key, failed)  # read A's publish, under the lock
    retried = dataclasses.replace(failed, build_state=replica_state.REQUESTED)
    view.read(ORG, key, retried)  # read B's, before A's grant
    view.grant_old_on(ORG, key, failed, warn=True, now=NOW)
    assert view._table(ORG).old(key) is None
    assert view.judge(ORG, key, rule, protected=False, store=STORE, now=NOW)[0] == freshness.PYTHON
    # Onto the record it judged, it is granted, with the build state it was given on.
    view.grant_old_on(ORG, key, retried, warn=True, now=NOW)
    assert view._table(ORG).old(key)[1:] == (True, replica_state.REQUESTED)


@pytest.mark.asyncio
async def test_a_warned_grant_racing_the_retry_another_read_published_gives_no_permission(
    wiring, plane, monkeypatch
):
    """N1. Read A finds the refresh FAILED and answers from the old copy with its warning; before
    its grant lands, after the replica's lock, another read publishes the record with the retry
    requested. A's grant does not land on that record, so the reader has nothing to extend, and
    a busy table read live while it builds is read live, as Python reads it."""
    monkeypatch.setattr(
        "provisa.federation.replica_routing.live_while_building", lambda source, table, engine: True
    )
    wiring.hold = True  # the retry stays requested
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _expired(plane, pets)
    await _failed_rebuild(plane, pets)
    view = view_for(state)
    real_grant = view.grant_old_on

    def racing(org_id, key, record, *, warn, now):
        _known, held = view.known(org_id, key)
        if held is not None and held.build_state == replica_state.FAILED:
            # Read B publishes the retry, last_error kept until a build completes.
            retried = dataclasses.replace(held, build_state=replica_state.REQUESTED)
            view.read(org_id, key, retried, by_read=False)
        real_grant(org_id, key, record, warn=warn, now=now)

    view.grant_old_on = racing  # type: ignore[method-assign]
    first = await _residency(state, {"pets-db"})
    view.grant_old_on = real_grant  # type: ignore[method-assign]
    assert first.past_freshness  # FAILED: the old copy with its warning
    assert view._table(current_org.get(None)).old(_key(pets)) is None
    async with plane.acquire() as conn:
        assert await replica_state.request_build(conn, _key(pets), replica_state.REASON_OPERATOR)
    for _ in range(3):
        await asyncio.sleep(0.15)
        await view.reread(state, everything=False)
    from_facts = await _residency(state, {"pets-db"})
    view.forget(current_org.get(None))  # Python decides
    by_python = await _residency(state, {"pets-db"})
    assert _key(pets) not in by_python.replicas_read  # read live while the retry runs
    assert from_facts.replicas_read.keys() == by_python.replicas_read.keys()
    assert from_facts.past_freshness == by_python.past_freshness


def test_a_grant_the_record_does_not_allow_is_refused():
    """N1. An unwarned permission needs a refresh asked for that has not failed; a warned one, a
    failed build that left the copy as it was."""
    view = ReplicaStateView()
    key = ("src", "public", "t")
    idle = _landed(key, age=600.0)
    view.read(ORG, key, idle)
    view.grant_old_on(ORG, key, idle, warn=False, now=NOW)
    view.grant_old_on(ORG, key, idle, warn=True, now=NOW)
    assert view._table(ORG).old(key) is None
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    view.read(ORG, key, failed)
    view.grant_old_on(ORG, key, failed, warn=False, now=NOW)
    assert view._table(ORG).old(key) is None
    mixed = dataclasses.replace(failed, build_progress={"first": False, "wrote": True})
    view.read(ORG, key, mixed)
    view.grant_old_on(ORG, key, mixed, warn=True, now=NOW)
    assert view._table(ORG).old(key) is None


def test_a_warned_permission_is_extended_only_while_the_state_it_was_given_on_holds():
    """N1. The reader compares each record it reads with the build state the warned permission
    was given on, not with the entry it happened to list."""
    key = ("src", "public", "t")
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    retried = dataclasses.replace(failed, build_state=replica_state.REQUESTED)
    view = ReplicaStateView()

    def still(before, record, since):
        return replica_state_view._still_old(
            ORG, key, before, record, STORE, warn=True, since=since, now=NOW, view=view
        )

    assert still(failed, failed, replica_state.FAILED)
    assert not still(retried, retried, replica_state.FAILED)
    assert still(retried, retried, replica_state.REQUESTED)


def test_a_warned_permission_given_on_a_failed_build_ends_with_its_retry_wait(monkeypatch):
    """R1. A read in the retry wait of a failed build answers from the old copy with its warning;
    once the retry is due the next read asks for it, as Python does. The permission a read in the
    wait gives ends with the wait, and the reader extends it no further."""
    monkeypatch.setattr(replica_state, "retry_policy", lambda: RetryPolicy(10.0, 10.0))
    key = ("src", "public", "t")
    failed = _landed(key, age=600.0, state=replica_state.FAILED)  # failed at NOW: due at NOW + 10
    due = NOW + 10.0
    rule = freshness.Rule.timed(60.0)
    view = ReplicaStateView()
    # Given close to the end of the wait: it lasts until the retry is due, not OLD_S past it.
    view.read(ORG, key, failed, read_at=time.monotonic())
    view.grant_old_on(ORG, key, failed, warn=True, now=due - 0.05)
    assert view._table(ORG).old(key)[0] == due
    assert view.judge(ORG, key, rule, protected=False, store=STORE, now=due - 0.01)[0] == (
        freshness.OLD_WARNED
    )
    assert view.judge(ORG, key, rule, protected=False, store=STORE, now=due)[0] == freshness.PYTHON
    # Given once the retry is due: none.
    view.read(ORG, key, failed)
    view.grant_old_on(ORG, key, failed, warn=True, now=due)
    assert view._table(ORG).old(key) is None

    def still(now):
        return replica_state_view._still_old(
            ORG,
            key,
            failed,
            failed,
            STORE,
            warn=True,
            since=replica_state.FAILED,
            now=now,
            view=view,
        )

    assert still(due - 0.01)
    assert not still(due)
    # A failed build is retried at once when nothing says when it failed (request_build).
    unstamped = dataclasses.replace(failed, failed_at=None)
    view.read(ORG, key, unstamped)
    view.grant_old_on(ORG, key, unstamped, warn=True, now=NOW)
    assert view._table(ORG).old(key) is None


class _ReaderPlane:
    def __init__(self):
        self.waits: list = []

    @contextlib.asynccontextmanager
    async def _conn(self):
        from provisa.core import database

        self.waits.append(database._checkout_wait())
        yield object()

    def acquire(self):
        return self._conn()


def _reader_state(monkeypatch):
    monkeypatch.setattr("provisa.federation.replica_builds.store_identity", lambda state: STORE)
    return type("S", (), {"tenant_db": _ReaderPlane()})()


@pytest.mark.asyncio
async def test_the_readers_checkout_waits_no_longer_than_a_permission_lasts(monkeypatch):
    """N4. The reader's control-plane checkout is bounded: a pass that waits longer extends no
    permission."""
    state = _reader_state(monkeypatch)
    view = view_for(state)
    key = ("src", "public", "t")
    view.read(None, key, _landed(key, age=1.0))

    async def read_many(conn, keys):
        return {}

    monkeypatch.setattr(replica_state, "read_many", read_many)
    await view.reread(state, everything=True)
    assert state.tenant_db.waits == [replica_state_view.CHECKOUT_WAIT_S]
    assert replica_state_view.CHECKOUT_WAIT_S <= replica_state_view.OLD_S


def _one_tick(monkeypatch):
    """A monotonic clock that never moves: every publish lands in one tick, as two publishes
    within 15.6 ms do on Windows under Python 3.12 (GetTickCount64)."""
    tick = time.monotonic()
    clock = type("Clock", (), {"time": staticmethod(time.time), "monotonic": lambda: tick})
    monkeypatch.setattr(replica_state_view, "time", clock)


def test_on_one_tick_a_grant_lands_only_on_the_entry_its_read_judged(monkeypatch):
    """R2. Read A judged the failed build and grants after read B published the retry in the
    same tick: the two entries carry one read_at, and A's grant still does not land on B's."""
    _one_tick(monkeypatch)
    monkeypatch.setattr(replica_state, "retry_policy", lambda: RetryPolicy(60.0, 60.0))
    view = ReplicaStateView()
    table = view._table(ORG)
    key = ("src", "public", "t")
    failed = dataclasses.replace(
        _landed(key, age=600.0, state=replica_state.FAILED), failed_at=datetime.now(UTC)
    )
    view.read(ORG, key, failed)
    judged = table.known(key)
    view.read(ORG, key, dataclasses.replace(failed, build_state=replica_state.REQUESTED))
    assert table.known(key)[1] == judged[1]  # one instant
    ReplicaStateView._grant(table, key, judged, warn=True, now=time.time())
    assert table.old(key) is None
    # Onto the entry it judged, the same grant lands: the retry wait has not passed.
    view.read(ORG, key, failed)
    ReplicaStateView._grant(table, key, table.known(key), warn=True, now=time.time())
    assert table.old(key) is not None


@pytest.mark.asyncio
async def test_on_one_tick_the_reader_leaves_an_entry_a_read_published_after_it_listed_it(
    monkeypatch,
):
    """R2, N3. A read publishes a newer record while the reader's statement runs, in the tick
    the reader listed the entry in: the reader's older record does not replace it."""
    _one_tick(monkeypatch)
    state = _reader_state(monkeypatch)
    view = view_for(state)
    key = ("src", "public", "t")
    older = _landed(key, age=600.0, state=replica_state.REQUESTED)
    newer = _landed(key, age=0.0)
    view.read(None, key, older)

    async def read_many(conn, keys):
        view.read(None, key, newer)  # a request's re-read lands while the reader's runs
        return {key: older}

    monkeypatch.setattr(replica_state, "read_many", read_many)
    await view.reread(state, everything=True)
    known, record = view.known(None, key)
    assert known and record is newer


@pytest.mark.asyncio
async def test_a_stalled_re_read_ends_at_the_readers_deadline(monkeypatch):
    """R3. A control plane that takes the reader's statement and then stalls holds the reader
    no longer than its deadline: the pass ends, and the org environment waits as unreachable."""
    from provisa.core import request_deadline

    state = _reader_state(monkeypatch)
    view = view_for(state)
    key = ("src", "public", "t")
    view.read(None, key, _landed(key, age=1.0))
    budgets: list = []

    async def read_many(conn, keys):
        budgets.append(request_deadline.remaining())
        stalled_until = time.monotonic() + 10.0
        while time.monotonic() < stalled_until:
            time.sleep(0.01)  # a blocking statement, as the driver's is
        return {}

    monkeypatch.setattr(replica_state, "read_many", read_many)
    started = time.monotonic()
    await view.reread(state, everything=True)
    took = time.monotonic() - started
    assert budgets and budgets[0] is not None
    assert budgets[0] <= replica_state_view.READ_S
    assert took < replica_state_view.READ_S + 2.0
    assert view._down[(None, None)][2] == "control plane unreachable"


@pytest.mark.asyncio
async def test_each_cause_of_a_failed_re_read_is_said_once_and_a_busy_pool_as_busy(
    monkeypatch, caplog
):
    """N2, N4. A failing org environment is said once per cause, not every pass; a busy pool is
    said to be busy, not unreachable."""
    import logging

    from sqlalchemy.exc import ProgrammingError

    from provisa.core.database import PoolBusy

    state = _reader_state(monkeypatch)
    view = view_for(state)
    key = ("src", "public", "t")
    view.read(None, key, _landed(key, age=1.0))
    monkeypatch.setattr(replica_state_view, "DOWN_FIRST_S", 0.0)
    monkeypatch.setattr(replica_state_view, "DOWN_MAX_S", 0.0)
    raised: list[BaseException] = []

    async def read_many(conn, keys):
        raise raised[-1]

    monkeypatch.setattr(replica_state, "read_many", read_many)
    caplog.set_level(logging.INFO, logger=replica_state_view.__name__)

    def said(text):
        return [r for r in caplog.records if text in r.getMessage()]

    raised.append(ProgrammingError("SELECT", {}, Exception("relation missing")))
    for _ in range(3):
        await view.reread(state, everything=True)
    assert len(said("failed (ProgrammingError)")) == 1
    raised.append(PoolBusy("every connection is checked out"))
    for _ in range(3):
        await view.reread(state, everything=True)
    assert len(said("control plane busy")) == 1
    assert said("unreachable") == []
    raised.append(ConnectionRefusedError("down"))
    for _ in range(3):
        await view.reread(state, everything=True)
    assert len(said("control plane unreachable")) == 1


# --- what a kept read is judged by without Python (REQ-2404) ------------------------------------


@pytest.mark.asyncio
async def test_a_read_more_than_the_facts_decides_names_none_to_judge_it_by(wiring, plane):
    """A source gated on freshness is asked its own predicate on every read (REQ-860)."""
    pets = _table("pets-db", "pets")
    state = _state([_source("pets-db", freshness_gate=True)], [pets], _Backend(), plane)
    await _built(plane, pets)
    residency = await _residency(state, {"pets-db"})
    assert residency.replicas_read and residency.by_facts is None


@pytest.mark.asyncio
async def test_a_read_answered_live_while_its_replica_is_built_is_judged_by_no_facts(
    wiring, plane, monkeypatch
):
    monkeypatch.setattr(
        "provisa.federation.replica_routing.live_while_building", lambda *_args: True
    )
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _expired(plane, pets)
    residency = await _residency(state, {"pets-db"})
    assert residency.replicas_read == {} and residency.by_facts is None


@pytest.mark.asyncio
async def test_the_facts_of_an_org_environment_nobody_rereads_are_retired(monkeypatch):
    """A kept read that holds them is Python's then, however fresh they said its replica was, and
    is kept again with the table the next read makes."""
    view = ReplicaStateView()
    key = ("src", "public", "t")
    view.read(ORG, key, _landed(key, age=1.0))
    held = view.facts(ORG)
    assert not held.retired
    monkeypatch.setattr(replica_state_view, "RECENT_S", -1.0)  # nothing read since
    await view.reread(None, everything=True)
    assert held.retired and view.scopes() == []
    assert view.facts(ORG) is not held and not view.facts(ORG).retired


def test_a_copy_found_not_to_fit_as_its_record_was_published_leaves_no_entry(monkeypatch):
    """Convergence finds so between the judging of the record and its publish: the entry says the
    copy fits, and the adapter reads nothing else, so it is dropped again."""
    view = ReplicaStateView()
    key = ("src", "public", "t")
    real = view.serves

    def overtaken(*asked):
        fits = real(*asked)
        monkeypatch.setattr(view, "serves", real)
        view.await_definition(ORG, key, "d2")
        return fits

    monkeypatch.setattr(view, "serves", overtaken)
    view.read(ORG, key, _landed(key, age=1.0, definition="d1"))
    assert view.known(ORG, key) == (False, None)
    # One known not to fit is held, saying so: the reads that wait for its rebuild read it once.
    view.read(ORG, key, _landed(key, age=1.0, definition="d1"))
    assert view.known(ORG, key)[0]
    rule = freshness.Rule.standing()
    verdict = view.facts(ORG).judge(key, rule, protected=False, store=STORE, now=NOW)[0]
    assert verdict == freshness.PYTHON


def test_the_old_copys_warning_is_cut_where_it_says_the_time():
    from provisa.api.json_response import dumps
    from provisa.federation.query_residency import old_copy_warning, old_copy_warning_around

    key = ("src", 'pub"lic', "caf\u00e9")
    at = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)
    around = old_copy_warning_around(key)
    assert len(around) == 3  # in its params and in its text
    said = dumps(old_copy_warning(key, at).as_dict()).decode()
    assert at.isoformat().join(around) == said
