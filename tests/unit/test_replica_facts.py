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
it first, and the verdict is the one the old rule gave; an old copy of a source with no freshness
guarantee is served from it while the background reader runs, which asks for the copy's refresh
after (amended 2026-12-24; tests/unit/federation/test_freshness_after_answer.py)."""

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


def _tolerant(key, *, org: str | None = ORG, **source) -> ReplicaStateView:
    """A worker whose background reader runs, and whose model declares ``key`` a table of a source
    with no freshness guarantee (or as ``source`` says)."""
    view = ReplicaStateView()
    view.kept = True
    table = _table(key[0], key[2], schema=key[1])
    view.model_declares(org, key, _source(key[0], **source), table, platform="postgres", stamp=1)
    return view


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


def test_an_unknown_replica_and_a_copy_with_no_permission_are_pythons():
    key = ("src", "public", "t")
    view = _tolerant(key)
    rule = freshness.Rule.timed(60.0)

    def verdict(now=NOW, *, protected=False, store=STORE):
        return view.judge(ORG, key, rule, protected=protected, store=store, now=now)[0]

    assert verdict() == freshness.PYTHON
    # Past its freshness it is the old copy, however long its refresh takes.
    requested = _landed(key, age=600.0, state=replica_state.REQUESTED)
    view.read(ORG, key, requested)
    assert verdict() == verdict(NOW + 0.1) == verdict(NOW + 86_400) == freshness.OLD
    # Warned when the last build failed.
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    view.read(ORG, key, failed)
    assert verdict() == freshness.OLD_WARNED
    # An engine moved to another store since reads nothing of this one's copies.
    assert verdict(protected=True, store="another-store") == freshness.PYTHON
    # A record read with no reader running gives none, and ends the one held.
    view.kept = False
    view.read(ORG, key, requested)
    assert verdict() == freshness.PYTHON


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
    answering.model_declares(ORG, key, source, table, platform="postgres", stamp=1)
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
async def test_a_copy_landed_under_another_filter_is_not_served(wiring, plane):
    """REQ-2062: a widened filter must not answer with rows missing, on a worker where no
    convergence runs."""
    pets = _pets("id")
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets)
    assert (await _residency(state, {"pets-db"})).built == []
    view, org = view_for(state), current_org.get(None)
    filtered = _pets("id")
    filtered.landing_filter = "id > 1"
    view.model_declares(org, _key(pets), _source("pets-db"), filtered, platform="postgres", stamp=2)
    assert not view.serves(org, _key(pets), await _record(plane, pets))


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
    view.model_declares(org, _key(after), _source("pets-db"), after, platform="postgres", stamp=2)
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
async def test_a_kept_for_good_copy_that_lacks_a_column_is_asked_for_by_the_read(wiring, plane):
    """REQ-2031: its first landing is the model's to ask for, and a read of one that has landed
    asks for nothing; but one its model cannot be answered from is not left to a convergence this
    worker never runs."""
    before = _pets("id", cache_ttl=-1)
    state = _state([_source("pets-db")], [before], _Backend(), plane)
    with pytest.raises(replica_state.ReplicaNotLanded):
        await _residency(state, {"pets-db"})
    assert await _record(plane, before) is None
    await _built(plane, before)
    assert (await _residency(state, {"pets-db"})).built == []
    after = _pets("id", "name", cache_ttl=-1)
    wiring.columns[_key(after)] = [_ID, _NAME]
    _reload(state, after, stamp=2)
    assert (await _residency(state, {"pets-db"})).built == [("pets-db", "pets")]
    assert (await _record(plane, after)).model_stamp == 2  # no node behind this model builds it
    assert (await _residency(state, {"pets-db"})).built == []
    _reload(state, _pets("id", cache_ttl=-1), stamp=3)  # a column removed: the copy answers
    assert (await _residency(state, {"pets-db"})).built == []
    assert wiring.built == [_key(after)]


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
    source = _source("pets-db")
    view.model_declares(ORG, key, source, _pets("id"), platform="postgres", stamp=1)
    token = set_current_env("staging")
    try:
        view.model_declares(ORG, key, source, _pets("id", "name"), platform="postgres", stamp=1)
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
    """A worker that has not read the replica's record reads it once; every read is answered from
    the facts, and the background reader's next pass asks for the refresh, once."""
    wiring.hold = True  # the refresh is still running throughout
    requests: list[bool] = []
    real_request = replica_state.request_refreshes

    async def counting(conn, keys, *, retry):
        made = await real_request(conn, keys, retry=retry)
        requests.append(made == 1)
        return made

    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    at = await _expired(plane, pets)
    monkeypatch.setattr("provisa.federation.replica_state.request_refreshes", counting)
    view = view_for(state)
    view.kept = True
    real = view.judge
    verdicts: list[int] = []

    def judge(*args, **kw):
        verdict = real(*args, **kw)
        verdicts.append(verdict[0])
        return verdict

    view.judge = judge
    burst = await asyncio.gather(*[_residency(state, {"pets-db"}) for _ in range(16)])
    assert requests == [] and wiring.kicks == 0
    assert state.tenant_db.acquires == 1  # one record read
    for residency in burst:
        assert abs((residency.replicas_read[_key(pets)] - at).total_seconds()) <= 1e-3
        assert residency.past_freshness == {}
        # REQ-2404: the facts alone judge the next one, as this one: its read is kept.
        [asks] = residency.by_facts
        assert asks.facts is view.facts(current_org.get(None))
        assert (asks.key, asks.rule) == (_key(pets), freshness.Rule.timed(60.0))
        assert (asks.protected, asks.store) == (False, STORE)
    # Every read is answered from the facts: the first once it has read the record, the others
    # at their first look, or at their look under the lock they waited for meanwhile.
    assert verdicts.count(freshness.OLD) == 16 and freshness.FRESH not in verdicts
    verdicts.clear()
    await _residency(state, {"pets-db"})
    assert verdicts == [freshness.OLD] and state.tenant_db.acquires == 1
    for _ in range(3):
        await view.reread(state, everything=False)
        await _residency(state, {"pets-db"})
    assert requests == [True] and wiring.kicks == 1


@pytest.mark.asyncio
async def test_a_failed_refresh_is_answered_from_the_facts_with_its_warning(wiring, plane):
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    view_for(state).kept = True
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
async def test_while_the_refresh_runs_the_old_copy_is_served_and_with_the_reader_stopped_it_is_not(
    wiring, plane, monkeypatch
):
    monkeypatch.setattr(replica_state_view, "TICK_S", 0.02)
    monkeypatch.setattr(replica_state_view, "EVERY_TICKS", 5)
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    source = _source("pets-db")
    state = _state([source], [pets], _Backend(), plane)
    await _expired(plane, pets)
    view = view_for(state)
    rule = replica_rule(source, pets, None)

    def verdict() -> int:
        return view.judge(
            current_org.get(None), _key(pets), rule, protected=False, store=STORE, now=time.time()
        )[0]

    reader = await _run_reader(state)
    await asyncio.sleep(0)
    try:
        await _residency(state, {"pets-db"})  # reads the record
        for _ in range(30):
            assert verdict() == freshness.OLD
            await asyncio.sleep(0.1)
        assert (await _record(plane, pets)).build_state == replica_state.REQUESTED
    finally:
        reader.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reader
    assert verdict() == freshness.PYTHON  # stopped, nobody asks for the refresh


@pytest.mark.asyncio
async def test_the_reader_follows_a_completed_refresh_and_asks_for_no_other(wiring, plane):
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    source = _source("pets-db")
    state = _state([source], [pets], _Backend(), plane)
    await _expired(plane, pets)
    view = view_for(state)
    view.kept = True
    await _residency(state, {"pets-db"})
    await view.reread(state, everything=False)  # asks for it
    await _residency(state, {"pets-db"})  # from the old copy, while it is coming
    await wiring.run()  # the refresh lands
    landed = (await _record(plane, pets)).completed_at
    await view.reread(state, everything=True)  # the pass that sees to those already asked for
    assert view.known(current_org.get(None), _key(pets))[1].completed_at == landed
    rule = replica_rule(source, pets, None)
    assert view.judge(
        current_org.get(None), _key(pets), rule, protected=False, store=STORE, now=time.time()
    )[0] == (freshness.FRESH)
    await view.reread(state, everything=True)
    assert wiring.kicks == 1 and (await _record(plane, pets)).build_state == replica_state.IDLE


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
async def test_with_the_control_plane_down_standing_copies_answer_and_timed_ones_by_the_reader(
    wiring, plane
):
    """A copy no age makes stale answers as before. One past its TTL goes to Python where no
    background reader runs, which fails as it does without the facts; where one runs, it is
    answered from (REQ-2404, amended 2026-12-24)."""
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
    # With the reader running, as in a worker, the same record allows its copy to be read.
    org = current_org.get(None)
    record = view.known(org, _key(timed))[1]
    view.kept = True
    view.read(org, _key(timed), record)
    rule = replica_rule(pets_source, timed, None)
    verdict = view.judge(org, _key(timed), rule, protected=False, store=STORE, now=later)[0]
    assert verdict == freshness.OLD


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


# --- Second review (N1-N4): a permission is of its record; the reader per org environment


def test_a_permission_is_of_the_record_it_is_published_with():
    """N1. Each record is published with the permission it allows, whatever the one before it
    allowed: no read judges a copy by one record and gives its permission to another."""
    key = ("src", "public", "t")
    view = _tolerant(key)
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    # The error lasts until a build completes, and the warning with it.
    retried = dataclasses.replace(failed, build_state=replica_state.REQUESTED)
    for record, warns in ((failed, True), (retried, True), (_landed(key, age=1.0), False)):
        view.read(ORG, key, record)
        assert view._table(ORG).old(key) is warns


@pytest.mark.asyncio
async def test_a_busy_table_whose_retry_runs_is_answered_alike_by_the_facts_and_by_python(
    wiring, plane, monkeypatch
):
    """N1. A table on its replica for being busy whose refresh failed, its retry requested: its
    statement is addressed to the replica (REQ-826), so it is answered from the old copy with its
    warning, as any table of a source with no guarantee (REQ-2404, amended 2026-12-24)."""
    monkeypatch.setattr(
        "provisa.federation.replica_routing.live_while_building", lambda source, table, engine: True
    )
    wiring.hold = True  # the retry stays requested
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _expired(plane, pets)
    await _failed_rebuild(plane, pets)
    view = view_for(state)
    view.kept = True
    first = await _residency(state, {"pets-db"})
    assert first.past_freshness  # FAILED: the old copy with its warning
    async with plane.acquire() as conn:
        assert await replica_state.request_build(conn, _key(pets), replica_state.REASON_OPERATOR)
    await view.reread(state, everything=True)
    from_facts = await _residency(state, {"pets-db"})
    view.kept = False
    view.forget(current_org.get(None))  # Python decides
    by_python = await _residency(state, {"pets-db"})
    assert _key(pets) in by_python.replicas_read
    assert from_facts.replicas_read == by_python.replicas_read
    assert from_facts.past_freshness == by_python.past_freshness == first.past_freshness


def test_a_copy_its_record_does_not_allow_to_be_read_old_gets_no_permission():
    """N1. Not one a failed refresh wrote to in part, none of a feed whose failed fetch refuses
    its reads (REQ-1661: the facts may be older than the failure), and none of a source with the
    freshness guarantee."""
    key = ("src", "public", "t")
    idle = _landed(key, age=600.0)
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    mixed = dataclasses.replace(failed, build_progress={"first": False, "wrote": True})
    rss = {"type": SimpleNamespace(value="rss")}
    for source, record, old in (
        ({}, idle, False),
        ({}, failed, True),
        ({}, mixed, None),
        ({}, None, None),
        (rss, idle, None),
        (rss, failed, None),
        ({"freshness_gate": True}, idle, None),
        ({"freshness_gate": True}, failed, None),
    ):
        view = _tolerant(key, **source)
        view.read(ORG, key, record)
        assert view._table(ORG).old(key) is old, (source, record)


@pytest.mark.asyncio
async def test_the_reader_warns_by_the_record_it_read_last(monkeypatch):
    """N1. The background reader's publish carries the permission of the record it read, not that
    of the entry it listed: the warning comes with a failure, stays while the retry runs and goes
    when a build completes."""
    monkeypatch.setattr(replica_state_view, "RECENT_S", time.time())  # a read at NOW is recent
    state = _reader_state(monkeypatch)
    key = ("src", "public", "t")
    view = _tolerant(key, org=None)
    rule = freshness.Rule.timed(60.0)
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    retried = dataclasses.replace(failed, build_state=replica_state.REQUESTED)
    view.read(None, key, _landed(key, age=600.0, state=replica_state.BUILDING))
    for record, said in (
        (failed, freshness.OLD_WARNED),
        (retried, freshness.OLD_WARNED),
        (_landed(key, age=1.0), freshness.FRESH),
    ):

        async def read_many(conn, keys, record=record):
            return {key: record}

        monkeypatch.setattr(replica_state, "read_many", read_many)
        await view.reread(state, everything=True)
        assert view.judge(None, key, rule, protected=False, store=STORE, now=NOW)[0] == said


def test_the_retry_of_a_failed_build_is_asked_for_once_its_wait_is_over(monkeypatch):
    """R1. A read in the retry wait of a failed build is answered from the old copy with its
    warning, and so is one after it; the retry is asked for only once it is due."""
    monkeypatch.setattr(replica_state, "retry_policy", lambda: RetryPolicy(10.0, 10.0))
    key = ("src", "public", "t")
    failed = _landed(key, age=600.0, state=replica_state.FAILED)  # failed at NOW: due at NOW + 10
    due = NOW + 10.0
    rule = freshness.Rule.timed(60.0)
    view = _tolerant(key)
    view.read(ORG, key, failed)
    for now in (due - 0.01, due, due + 600.0):
        assert view.judge(ORG, key, rule, protected=False, store=STORE, now=now)[0] == (
            freshness.OLD_WARNED
        )

    def asks(record, now) -> bool:
        clock = SimpleNamespace(time=lambda: now, monotonic=time.monotonic)
        monkeypatch.setattr(replica_state_view, "time", clock)
        return view._due(ORG, key, record, rule)

    assert not asks(failed, due - 0.01)
    assert asks(failed, due)
    # A failed build is retried at once when nothing says when it failed (request_build).
    assert asks(dataclasses.replace(failed, failed_at=None), NOW)
    # One requested or running is asked for no more, nor one completed since.
    for state in (replica_state.REQUESTED, replica_state.BUILDING):
        assert not asks(dataclasses.replace(failed, build_state=state), due)
    assert not asks(_landed(key, age=1.0), NOW)
    assert asks(_landed(key, age=600.0), NOW)


#: A connection to a control plane that is not PostgreSQL, whose records a test's ``read_many``
#: gives: the reader compares no rows there and reads each record (``replica_state.changed``).
NO_ROWS = SimpleNamespace(capabilities=SimpleNamespace(dialect="sqlite"))


class _ReaderPlane:
    def __init__(self):
        self.waits: list = []

    @contextlib.asynccontextmanager
    async def _conn(self):
        from provisa.core import database

        self.waits.append(database._checkout_wait())
        yield NO_ROWS

    def acquire(self):
        return self._conn()


def _reader_state(monkeypatch):
    monkeypatch.setattr("provisa.federation.replica_builds.store_identity", lambda state: STORE)
    return type("S", (), {"tenant_db": _ReaderPlane()})()


@pytest.mark.asyncio
async def test_the_readers_checkout_wait_is_bounded(monkeypatch):
    """N4. The reader's control-plane checkout is bounded: a busy pool is left to the requests, and
    the pass is given up."""
    state = _reader_state(monkeypatch)
    view = view_for(state)
    key = ("src", "public", "t")
    view.read(None, key, _landed(key, age=1.0))

    async def read_many(conn, keys):
        return {}

    monkeypatch.setattr(replica_state, "read_many", read_many)
    await view.reread(state, everything=True)
    assert state.tenant_db.waits == [replica_state_view.CHECKOUT_WAIT_S]
    assert replica_state_view.CHECKOUT_WAIT_S < replica_state_view.READ_S


def _one_tick(monkeypatch):
    """A monotonic clock that never moves: every publish lands in one tick, as two publishes
    within 15.6 ms do on Windows under Python 3.12 (GetTickCount64)."""
    tick = time.monotonic()
    clock = type("Clock", (), {"time": staticmethod(time.time), "monotonic": lambda: tick})
    monkeypatch.setattr(replica_state_view, "time", clock)


def test_on_one_tick_a_publish_replaces_only_the_entry_it_names(monkeypatch):
    """R2. A read publishes the retry in the tick the reader listed the failed build in: the two
    entries carry one read_at, and the reader's record, with its permission, does not take the
    place of the read's."""
    _one_tick(monkeypatch)
    key = ("src", "public", "t")
    view = _tolerant(key)
    table = view._table(ORG)
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    view.read(ORG, key, failed)
    listed = table.known(key)
    landed = _landed(key, age=1.0)
    view.read(ORG, key, landed)
    assert table.known(key)[1] == listed[1]  # one instant
    view.read(ORG, key, failed, by_read=False, if_seq=listed[2])
    assert table.known(key)[0] is landed and table.old(key) is False
    # In place of the entry it listed, the same publish lands.
    view.read(ORG, key, failed, by_read=False, if_seq=table.known(key)[2])
    assert table.known(key)[0] is failed and table.old(key) is True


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
    residency = await _residency(state, {"pets-db"})
    assert residency.replicas_read == {} and residency.by_facts is None
    # Once it has a copy its reads are addressed to it, and one past its freshness is read so.
    await _expired(plane, pets)
    view_for(state).forget(current_org.get(None))
    residency = await _residency(state, {"pets-db"})
    assert residency.replicas_read.keys() == {_key(pets)} and len(residency.by_facts) == 1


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
