# Copyright (c) 2026 Kenneth Stott
# Canary: 25c97f45-eba4-45e4-885b-a09da287b615
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2149: the leak test reads the process through /debug/leak-probe, which exists only when
PROVISA_LEAK_PROBE=1 -- no deployment sets it, and without it the route is not there at all."""

# Requirements: REQ-2149

from __future__ import annotations

import sys
import tracemalloc

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from provisa.api import leak_probe
from provisa.core import org_forget


def _app() -> FastAPI:
    app = FastAPI()
    leak_probe.mount(app)
    return app


def test_without_the_flag_there_is_no_probe(monkeypatch):
    monkeypatch.delenv(leak_probe.ENV, raising=False)
    assert TestClient(_app()).get("/debug/leak-probe").status_code == 404
    monkeypatch.setenv(leak_probe.ENV, "true")  # only "1" mounts it
    assert TestClient(_app()).get("/debug/leak-probe").status_code == 404


def test_the_app_mounts_the_probe_only_through_the_flag():
    from pathlib import Path

    source = Path(leak_probe.__file__).with_name("app.py").read_text()
    assert "_mount_leak_probe(app)" in source
    assert "/debug/leak-probe" not in source  # the route is the probe module's alone


def test_with_the_flag_it_answers_the_processes_counts_and_what_grew(monkeypatch):
    monkeypatch.setenv(leak_probe.ENV, "1")
    kept: dict[str, int] = {}
    monkeypatch.setattr(org_forget, "_sizes", {"m._forget": lambda: len(kept)})
    client = TestClient(_app())
    tracemalloc.start(5)
    try:
        first = client.get("/debug/leak-probe").json()
        kept["acme"] = 1
        second = client.get("/debug/leak-probe").json()
    finally:
        tracemalloc.stop()
    assert first["org_maps"] == {"m._forget": 0} and second["org_maps"] == {"m._forget": 1}
    assert first["tracing"] and first["grew"] == []  # nothing to compare the first snapshot with
    assert {"tasks", "loops", "threads"} <= set(second)
    assert all(g["size_diff"] > 0 for g in second["grew"]) and second["traced_bytes"] > 0


def test_it_answers_each_process_wide_maps_entries_and_each_pools_connections(monkeypatch):
    from provisa.core import held_sizes
    from provisa.core.sync_pool import BlockingPool

    monkeypatch.setenv(leak_probe.ENV, "1")
    roles: dict[str, int] = {"analyst": 1}
    monkeypatch.setattr(held_sizes, "_sizes", {"nl.schema_matcher": lambda: len(roles)})
    pool = BlockingPool(object, lambda conn: None, minsize=2, maxsize=4, wait_s=1, name="pg-a")
    taken = pool.getconn()
    answer = TestClient(_app()).get("/debug/leak-probe").json()
    pool.putconn(taken)
    pool.closeall()
    assert answer["maps"] == {"nl.schema_matcher": 1}
    assert {"name": "pg-a", "open": 2, "checked_out": 1, "maxsize": 4} in answer["pools"]


def test_the_process_wide_maps_are_registered_at_their_modules_import():
    from provisa.core import held_sizes
    import provisa.core.egress  # noqa: F401
    import provisa.discovery.catalog_cache  # noqa: F401
    import provisa.federation.pgwire_replica  # noqa: F401
    import provisa.nl.schema_matcher  # noqa: F401

    assert {
        "provisa.core.egress._PENDING",
        "provisa.discovery.catalog_cache._COLUMN_FILLS",
        "provisa.federation.pgwire_replica._ENDPOINTS",
        "provisa.federation.pgwire_replica._ENDPOINT_USERS",
        "provisa.nl.schema_matcher._CACHE",
    } <= set(held_sizes.sizes())


def test_it_answers_live_threads_by_name_without_a_workers_number(monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv(leak_probe.ENV, "1")
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="probe-test") as pool:
        started = threading.Barrier(3)
        for _ in range(2):
            pool.submit(started.wait)
        started.wait()
        answer = TestClient(_app()).get("/debug/leak-probe").json()
    assert answer["thread_names"]["probe-test"] == 2
    assert sum(answer["thread_names"].values()) == answer["threads"]


def test_a_named_background_thread_keeps_its_name(monkeypatch):
    import threading

    monkeypatch.setenv(leak_probe.ENV, "1")
    release = threading.Event()
    named = threading.Thread(target=release.wait, name="provisa-bg:probe-test-task", daemon=True)
    named.start()
    try:
        answer = TestClient(_app()).get("/debug/leak-probe").json()
    finally:
        release.set()
        named.join()
    assert answer["thread_names"]["provisa-bg:probe-test-task"] == 1


def test_with_stacks_it_answers_what_each_thread_is_waiting_on(monkeypatch):
    import threading

    monkeypatch.setenv(leak_probe.ENV, "1")
    release = threading.Event()
    waiting = threading.Thread(target=release.wait, name="probe-stack-test", daemon=True)
    waiting.start()
    try:
        answer = TestClient(_app()).get("/debug/leak-probe", params={"stacks": "true"}).json()
    finally:
        release.set()
        waiting.join()
    mine = [t for t in answer["stacks"] if t["name"] == "probe-stack-test"]
    assert len(mine) == 1 and "wait" in mine[0]["stack"][-1]


def test_a_held_reading_compares_with_the_last_reading_not_held(monkeypatch):
    monkeypatch.setenv(leak_probe.ENV, "1")
    client = TestClient(_app())
    kept: list[bytes] = []
    tracemalloc.start(1)
    try:
        client.get("/debug/leak-probe")  # the baseline
        kept.append(b"x" * 400_000)
        client.get("/debug/leak-probe", params={"hold": "true"})
        kept.append(b"y" * 400_000)
        after = client.get("/debug/leak-probe", params={"hold": "true", "top": 50}).json()
    finally:
        tracemalloc.stop()
    here = [g for g in after["grew"] if g["site"].startswith(__file__)]
    # Both blocks, not only the one since the held reading before it.
    assert sum(g["size_diff"] for g in here) >= 800_000, after["grew"]


def test_what_grew_lists_only_growth_when_more_shrank_than_grew(monkeypatch):
    monkeypatch.setenv(leak_probe.ENV, "1")
    client = TestClient(_app())
    tracemalloc.start(1)
    try:
        freed = [bytes(200_000 + i) for i in range(5)]
        client.get("/debug/leak-probe")
        del freed[:]  # a shrink larger than the growth below, so first by size
        kept = b"z" * 50_000
        after = client.get("/debug/leak-probe", params={"top": 1}).json()
    finally:
        tracemalloc.stop()
    assert kept and after["grew"] and all(g["size_diff"] > 0 for g in after["grew"])


def test_a_kept_object_is_named_by_what_keeps_it():
    """REQ-2006: an org runtime no longer served is told with the chain that holds it."""
    from provisa.core import held_sizes

    class Runtime:
        pass

    class Plan:
        def __init__(self, runtime):
            self.runtime = runtime

    kept = Runtime()
    held_sizes.__dict__["_plans_of_test"] = {"acme": Plan(kept)}
    try:
        chain = leak_probe.holders(kept)
    finally:
        del held_sizes.__dict__["_plans_of_test"]
    assert chain[0].endswith("Plan.runtime"), chain
    assert "dict[1]['acme']" in chain and "held_sizes['_plans_of_test']" in chain[-1], chain


def test_an_object_held_where_the_collector_does_not_see_is_told():
    """A running function's variable is no referrer: what it holds is told by its count."""
    import threading

    class Runtime:
        pass

    class Surface:
        def __init__(self, runtime):
            self.runtime = runtime

    go, held = threading.Event(), threading.Event()

    def _hold(box):
        surface = box.pop()
        held.set()
        go.wait()
        del surface

    runtime = Runtime()
    thread = threading.Thread(target=_hold, args=([Surface(runtime)],))
    thread.start()
    held.wait()
    try:
        told = leak_probe.holders(runtime)
    finally:
        go.set()
        thread.join()
    assert any(t.startswith("unseen x1") and t.endswith("Surface") for t in told), told


def test_a_widely_held_object_is_traced_in_the_time_one_pass_takes():
    """Each level of the walk asked the collector about every object found at the last one, and it
    compares each reference of the heap with each of them, so a level of thousands took
    minutes of a long test process (run 49303137468: killed at 300 s)."""

    class Runtime:
        pass

    kept = Runtime()
    near = [[kept] for _ in range(4000)]
    far = [[holder] for holder in near]
    heap = [[i, [i]] for i in range(300_000)]
    asked: list[int] = []
    referrers = leak_probe.gc.get_referrers

    class Collector:
        get_objects = staticmethod(leak_probe.gc.get_objects)
        get_referents = staticmethod(leak_probe.gc.get_referents)

        @staticmethod
        def get_referrers(*objects):
            asked.append(len(objects))
            return referrers(*objects)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(leak_probe, "gc", Collector)
        walked, held_by, _ = leak_probe._walk(kept, 3, (near, far))
    found = {id(holder) for holder in walked}
    assert all(id(holder) in found for holder in near + far)
    place = next(i for i, holder in enumerate(walked) if holder is far[0])
    assert walked[held_by[place]] is near[0] and walked[held_by[held_by[place]]] is kept
    assert heap and max(asked) < 1000, asked


def test_runtimes_answers_the_ones_kept_after_they_are_served_no_more(monkeypatch):
    """REQ-2006: a runtime dropped from the registry and still referenced is listed as kept."""
    from provisa.api.app import state
    from provisa.api.org_runtime import OrgRegistry, OrgRuntime

    monkeypatch.setenv(leak_probe.ENV, "1")
    registry = OrgRegistry()
    monkeypatch.setattr(state, "org_registry", registry)
    runtime = OrgRuntime("sbxkeptbytest")
    registry.set("sbxkeptbytest", runtime)
    client = TestClient(_app())
    answer = client.get("/debug/leak-probe?runtimes=true").json()
    assert "sbxkeptbytest/prod" in answer["served"]
    registry.invalidate("sbxkeptbytest")
    answer = client.get("/debug/leak-probe?runtimes=true").json()
    assert "sbxkeptbytest/prod" in [k["org"] for k in answer["kept"]]
    assert answer["objects"] > 0 and answer["collection_s"] > 0
    del runtime
    answer = client.get("/debug/leak-probe?runtimes=true").json()
    assert "sbxkeptbytest/prod" not in [k["org"] for k in answer["kept"]]


def test_runtimes_answers_the_models_kept_after_a_rebuild_replaced_them(monkeypatch):
    """REQ-2149: a model in force on no runtime is counted, and the oldest told with its holders."""
    from provisa.api.app import state
    from provisa.api.org_runtime import OrgRegistry, OrgRuntime

    monkeypatch.setenv(leak_probe.ENV, "1")
    registry = OrgRegistry()
    monkeypatch.setattr(state, "org_registry", registry)
    runtime = OrgRuntime("rebuiltbytest")
    registry.set("rebuiltbytest", runtime)
    client = TestClient(_app())
    before = client.get("/debug/leak-probe?runtimes=true").json()["old_models"]
    replaced = [runtime.served_model]
    with runtime.building():
        runtime.publish_model()
    answer = client.get("/debug/leak-probe?runtimes=true").json()
    assert answer["old_models"] == before + 1 and answer["oldest_model_held_by"]
    replaced.clear()
    assert client.get("/debug/leak-probe?runtimes=true").json()["old_models"] == before


def test_the_objects_new_since_they_were_marked_are_told_with_what_holds_them(monkeypatch):
    from provisa.core import held_sizes

    class Entry:
        def __init__(self):
            self.facts = []

    monkeypatch.setenv(leak_probe.ENV, "1")
    client = TestClient(_app())
    client.get("/debug/leak-probe?objects=grown")  # what a first call loads is there already
    assert client.get("/debug/leak-probe?objects=mark").json()["marked"] > 0
    monkeypatch.setitem(held_sizes.__dict__, "_entries_of_test", [Entry() for _ in range(5000)])
    grown = client.get("/debug/leak-probe?objects=grown").json()
    named = next(t for t in grown["types"] if t.endswith("Entry"))
    assert 4500 < grown["types"][named] <= 5000  # a few are at a freed object's address
    assert any("held_sizes['_entries_of_test']" in chain for chain in grown["held_by"]), grown


def test_before_anything_is_marked_nothing_is_grown_however_many_objects_the_process_holds(
    monkeypatch,
):
    """Run 49416069028 (timed out at 300 s): with no mark every object of a long test process
    counted as grown, and what held a sample of them was walked over its whole heap. No mark, no
    growth: the answer is bounded by what it answers, not by the size of the process."""
    monkeypatch.setenv(leak_probe.ENV, "1")
    heap = [[i, [i]] for i in range(300_000)]
    collector = leak_probe.gc
    walked: list[int] = []

    class Collector:
        collect = staticmethod(collector.collect)
        get_objects = staticmethod(collector.get_objects)
        get_referents = staticmethod(collector.get_referents)

        @staticmethod
        def get_referrers(*objects):
            walked.append(len(objects))
            return collector.get_referrers(*objects)

    monkeypatch.setattr(leak_probe, "gc", Collector)
    grown = TestClient(_app()).get("/debug/leak-probe?objects=grown").json()
    assert heap and grown == {"types": {}, "held_by": {}}, grown
    assert walked == []  # no holder is walked


def test_a_returned_functions_frame_is_walked_past_to_what_keeps_it():
    """A frame whose function has returned is no root: the walk ended at one, and told a returned
    Cypher translation's frame as what held an old model, not what held the frame."""
    from provisa.core import held_sizes

    class Model:
        pass

    def _translate(model):
        surface = model  # noqa: F841 - the frame's variable that holds it
        try:
            raise ValueError("refused")
        except ValueError as refused:
            return refused

    kept = Model()
    held_sizes.__dict__["_refusals_of_test"] = [_translate(kept)]
    try:
        chain = leak_probe.holders(kept)
    finally:
        del held_sizes.__dict__["_refusals_of_test"]
    assert not chain[-1].startswith("frame "), chain
    assert "held_sizes['_refusals_of_test']" in chain[-1], chain


def test_a_count_answers_each_types_objects_with_no_walk_to_their_holders(monkeypatch):
    """Two counts taken apart say what grew between them, in the time one pass over the heap takes:
    a walk to the holders of what grew took minutes of a 30-rebuild test (run 49436095425)."""
    from provisa.core import held_sizes

    class Entry:
        pass

    monkeypatch.setenv(leak_probe.ENV, "1")
    # The heap of a whole unit run holds more than the answer's number of types each more numerous
    # than these entries (run 50789508817): hold that here, so the count does not depend on what
    # ran before it in the same process. The answer is then asked for every type, so the entries
    # are in it whatever their rank.
    crowd = [type(f"Crowd{i}", (), {}) for i in range(leak_probe._COUNTED)]
    monkeypatch.setitem(
        held_sizes.__dict__, "_crowd_of_test", [kind() for kind in crowd for _ in range(6000)]
    )
    monkeypatch.setattr(leak_probe, "_COUNTED", sys.maxsize)
    client = TestClient(_app())
    walked: list[int] = []
    referrers = leak_probe.gc.get_referrers
    monkeypatch.setattr(
        leak_probe.gc, "get_referrers", lambda *o: walked.append(len(o)) or referrers(*o)
    )
    before = client.get("/debug/leak-probe?objects=count").json()["types"]
    # The count answers the most numerous types only, so what grew must outnumber the least of
    # them: in a worker that ran other files first, a type of 5000 objects was not among them
    # (run 50789822037). Twice the least leaves room for the other types to grow meanwhile.
    least = min(before.values()) if len(before) == leak_probe._COUNTED else 0
    grew = max(5000, 2 * least)
    monkeypatch.setitem(held_sizes.__dict__, "_entries_of_test", [Entry() for _ in range(grew)])
    after = client.get("/debug/leak-probe?objects=count").json()["types"]
    named = next(t for t in after if t.endswith("Entry"))
    assert after[named] - before.get(named, 0) == grew
    assert not walked


def test_a_count_answers_a_type_however_many_types_outnumber_it(monkeypatch):
    """Run 50792426391: in the whole unit suite's process more than 60 types each held more than
    5000 objects, so a count of only the most numerous left the grown type out (StopIteration)."""
    from provisa.core import held_sizes

    class Entry:
        pass

    monkeypatch.setenv(leak_probe.ENV, "1")
    client = TestClient(_app())
    many = [type(f"Numerous{i}", (), {}) for i in range(80)]
    monkeypatch.setitem(
        held_sizes.__dict__, "_numerous_of_test", [[t() for _ in range(6000)] for t in many]
    )
    before = client.get("/debug/leak-probe?objects=count").json()["types"]
    monkeypatch.setitem(held_sizes.__dict__, "_entries_of_test", [Entry() for _ in range(5000)])
    after = client.get("/debug/leak-probe?objects=count").json()["types"]
    named = [
        t
        for t in after
        if t.endswith("test_a_count_answers_a_type_however_many_types_outnumber_it.<locals>.Entry")
    ]
    assert len(named) == 1, sorted(after, key=after.get)[:5]
    assert after[named[0]] - before.get(named[0], 0) == 5000


def test_what_grew_of_one_type_is_traced_from_that_type_alone(monkeypatch):
    """The lists a rebuild left were outnumbered by the new model's own objects, so an even sample
    of everything new seldom reached one."""
    from provisa.core import held_sizes

    class Entry:
        pass

    monkeypatch.setenv(leak_probe.ENV, "1")
    client = TestClient(_app())
    client.get("/debug/leak-probe?objects=grown")
    client.get("/debug/leak-probe?objects=mark")
    monkeypatch.setitem(held_sizes.__dict__, "_noise_of_test", [Entry() for _ in range(200_000)])
    monkeypatch.setitem(held_sizes.__dict__, "_kept_of_test", {"k": [[i] for i in range(1000)]})
    named = f"{__name__}.test_what_grew_of_one_type_is_traced_from_that_type_alone.<locals>.Entry"
    grown = client.get(
        "/debug/leak-probe", params={"objects": "grown", "of_type": "builtins.list"}
    ).json()
    assert grown["types"][named] >= 190_000
    assert any("held_sizes['_kept_of_test']" in chain for chain in grown["held_by"]), grown


def test_runtimes_answers_the_after_answer_passes_not_ended(monkeypatch):
    """REQ-2149: what a build makes after its answer (its role surfaces' warm-up) is the model's in
    force; a count taken before it ends is not one of what the process keeps."""
    import asyncio

    from provisa.api import build_after_answer, rebuild_trace

    monkeypatch.setenv(leak_probe.ENV, "1")
    client = TestClient(_app())
    before = client.get("/debug/leak-probe?runtimes=true").json()["after_answer_passes"]

    async def step() -> None:
        return None

    held = build_after_answer.Pass(
        record=rebuild_trace.AfterAnswer(
            runtime="passbytest", org_id="passbytest", env="prod", cause="a test", stamps={}
        ),
        steps={phase: step for phase in rebuild_trace.AFTER_PHASES},
    )
    build_after_answer.publish(held)
    assert client.get("/debug/leak-probe?runtimes=true").json()["after_answer_passes"] == before + 1
    asyncio.run(build_after_answer.run(held))
    assert client.get("/debug/leak-probe?runtimes=true").json()["after_answer_passes"] == before
