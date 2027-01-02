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

import threading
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


def _blocks(number: int) -> list[bytes]:
    return [bytes(100) for _ in range(number)]


def test_each_reading_of_what_grew_is_one_pass_over_the_traced_blocks(monkeypatch):
    """Five passes a reading, two of them over the reading before it, were 88 s of a server of
    765 MiB traced: 32 readings outlasted the leak loop's hour (run 51655053875)."""
    passes: list[str] = []
    for walk in ("_group_by", "filter_traces"):
        real = getattr(tracemalloc.Snapshot, walk)

        def _counted(self, *args, _real=real, _walk=walk):
            passes.append(_walk)
            return _real(self, *args)

        monkeypatch.setattr(tracemalloc.Snapshot, walk, _counted)
    last: list = []
    tracemalloc.start(1)
    try:
        for _ in range(3):
            leak_probe._grew(last, 5)
    finally:
        tracemalloc.stop()
    assert len(passes) == 3, passes


def test_a_reading_leaves_out_its_own_blocks_and_the_tracers():
    last: list = []
    tracemalloc.start(1)
    try:
        leak_probe._grew(last, 5)
        kept = _blocks(1_000)
        held, grew = leak_probe._grew(last, 1_000_000)
    finally:
        tracemalloc.stop()
    here = [g for g in grew if g["site"].startswith(__file__)]
    assert len(kept) == 1_000 and sum(g["count_diff"] for g in here) >= 1_000, grew
    assert held >= sum(g["size_diff"] for g in here) >= 100_000
    # What the first reading left for the second is no growth of the program.
    own = (leak_probe.__file__, tracemalloc.__file__, "<unknown>")
    assert not [g for g in grew if g["site"].startswith(own)]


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


class _Passes:
    """The collector as the probe asks it, with how often and about how many objects."""

    def __init__(self):
        self.collector = leak_probe.gc
        self.listed = 0  # how often every object was listed
        self.asked = 0  # how many objects' references were read, one at a time or together

    def __getattr__(self, name):
        return getattr(self.collector, name)

    def get_objects(self):
        self.listed += 1
        return self.collector.get_objects()

    def get_referents(self, *objects):
        self.asked += len(objects)
        return self.collector.get_referents(*objects)

    def get_referrers(self, *objects):
        self.listed += 1  # it goes over the whole heap
        return self.collector.get_referrers(*objects)


def test_a_walk_never_asks_the_collector_what_the_asyncio_module_refers_to(monkeypatch):
    """Before Python 3.12.6 that answer frees the module's kept future iterators again, and the
    next walk or collection never ends: the test above took its process to 65 GB on 3.12.3. Asked
    of a stand-in collector, so a failure is an assertion and not a runner out of memory."""
    import _asyncio

    class Runtime:
        pass

    asked: list[str] = []

    class Collector(_Passes):
        def get_referents(self, *objects):
            if any(o is _asyncio for o in objects):
                asked.append("_asyncio")
                return []
            return super().get_referents(*objects)

    monkeypatch.setattr(leak_probe, "gc", Collector())
    unheld = Runtime()  # no module holds it: the walk goes over all they do, then up from it
    assert leak_probe.holders(unheld)
    assert asked == []


def test_a_widely_held_object_is_traced_in_the_time_one_pass_takes(monkeypatch):
    """Each level of the walk asked the collector about every object found at the last one, and it
    compares each reference of the heap with each of them, so a level of thousands took
    minutes of a long test process (run 49303137468: killed at 300 s)."""
    from provisa.core import held_sizes

    class Runtime:
        pass

    kept = Runtime()
    near = [[kept] for _ in range(4000)]
    far = [[holder] for holder in near]
    heap = [[i, [i]] for i in range(300_000)]
    passes = _Passes()
    monkeypatch.setattr(leak_probe, "gc", passes)
    told = leak_probe.holders(kept, ignore=(near, far))
    assert told[-1].startswith("unseen x") and told[-1].endswith("Runtime"), told
    monkeypatch.setitem(held_sizes.__dict__, "_far_of_test", far)
    chain = leak_probe.holders(kept, ignore=(near,))
    assert chain[:-1] == ["builtins.list"] * 3, chain
    assert chain[-1] == "module provisa.core.held_sizes['_far_of_test']"
    assert heap and passes.listed <= 4, passes.listed
    assert passes.asked <= 4 * len(leak_probe.gc.get_objects())


def test_many_kept_objects_are_told_in_the_passes_one_takes(monkeypatch):
    """Runs 51633745189 and 51634207943: each runtime earlier tests had left was walked up from on
    its own, a pass over the heap for each level of each, and the shard hung. However many there
    are, two passes answer, and each is still told with what holds it."""
    import threading

    from provisa.core import held_sizes

    class Runtime:
        pass

    class Surface:
        def __init__(self, *runtimes):
            self.runtimes = runtimes

    go, held = threading.Event(), threading.Event()

    def _hold(surfaces):  # each in a variable of a running function, which no referrer names
        surface = surfaces.pop()
        if surfaces:
            _hold(surfaces)
        else:
            held.set()
            go.wait()
        del surface

    kept = [Runtime() for _ in range(80)]
    monkeypatch.setitem(
        held_sizes.__dict__, "_kept_of_test", {f"org{i}": Surface(kept[i]) for i in range(40)}
    )
    # The last two are one surface's.
    hidden = [Surface(kept[i]) for i in range(40, 78)] + [Surface(*kept[78:])]
    thread = threading.Thread(target=_hold, args=(hidden,))
    thread.start()
    held.wait()
    passes = _Passes()
    monkeypatch.setattr(leak_probe, "gc", passes)
    try:
        told = leak_probe._all_holders(kept, (), threading.Event())
    finally:
        go.set()
        thread.join()
    for i, chain in enumerate(told[:40]):
        assert f"dict[40]['org{i}']" in chain, chain
        assert chain[-1] == "module provisa.core.held_sizes['_kept_of_test']"
    for chain in told[40:]:
        assert chain[1].endswith("Surface.runtimes"), chain
        assert chain[-1].startswith("unseen x1") and chain[-1].endswith("Surface"), chain
    assert passes.listed == 2
    assert passes.asked <= 2 * len(leak_probe.gc.get_objects())


def test_an_object_only_cycles_and_a_hidden_holder_keep_is_told_with_every_hidden_holder():
    """What two running functions hold is told with both, the nearer first, through a cycle."""
    import threading

    class Runtime:
        pass

    class Near:
        def __init__(self, runtime):
            self.runtime = runtime
            runtime.near = self

    class Far:
        def __init__(self, near):
            self.near = near

    go, held = threading.Event(), threading.Barrier(3)

    def _hold(box):
        one = box.pop()
        held.wait()
        go.wait()
        del one

    boxes = [[Near(Runtime())]]
    boxes.append([Far(boxes[0][0])])
    runtimes = [boxes[0][0].runtime]
    threads = [threading.Thread(target=_hold, args=(box,)) for box in boxes]
    for thread in threads:
        thread.start()
    held.wait()
    try:
        (told,) = leak_probe._all_holders(runtimes, (), threading.Event())
    finally:
        go.set()
        for thread in threads:
            thread.join()
    assert [t.rsplit(".", 1)[-1] for t in told if t.startswith("unseen x1: ")] == ["Near", "Far"]
    assert told[0].endswith("Near.runtime") and told[1].endswith("Far.near"), told


def test_an_object_the_collector_lists_no_more_is_still_told_with_what_holds_it(monkeypatch):
    """A collection stops listing a tuple of plain values, which a sample may have taken before."""
    import gc

    from provisa.core import held_sizes

    kept = tuple([1, 2])
    gc.collect()
    assert not gc.is_tracked(kept)
    (told,) = leak_probe._all_holders([kept], (), leak_probe.threading.Event())
    assert told and told[0].startswith("unseen x") and told[0].endswith("builtins.tuple"), told
    monkeypatch.setitem(held_sizes.__dict__, "_pair_of_test", kept)
    assert leak_probe.holders(kept) == ["module provisa.core.held_sizes['_pair_of_test']"]


class _StoppedWalk:
    """A heap that never ends: a walk over it is over only when it stops itself."""

    def __init__(self, monkeypatch):
        import threading

        self.begun, self.ended = threading.Event(), threading.Event()
        monkeypatch.setenv(leak_probe.ENV, "1")
        monkeypatch.setattr(leak_probe, "_runtimes", self._runtimes)

    def _runtimes(self, gone):
        import itertools

        try:
            for _ in leak_probe._looked(itertools.count(), gone):
                self.begun.set()
        finally:
            self.ended.set()


def test_a_probe_whose_client_has_gone_stops(monkeypatch):
    """A probe nobody waited for any more went on walking the heap in its thread, and each one
    after it was slower still. The disconnect is what a server hears of it."""
    import asyncio

    walk = _StoppedWalk(monkeypatch)
    app, sent = _app(), []

    async def _ask():
        asked = iter([{"type": "http.request", "body": b"", "more_body": False}])

        async def _receive():
            for message in asked:
                return message
            await asyncio.to_thread(walk.begun.wait)
            return {"type": "http.disconnect"}

        async def _send(message):
            sent.append(message)

        await app(
            {
                "type": "http",
                "method": "GET",
                "path": "/debug/leak-probe",
                "query_string": b"runtimes=true",
                "headers": [],
            },
            _receive,
            _send,
        )

    asyncio.run(_ask())
    assert walk.ended.wait(30)
    assert sent[0]["status"] == 499


def test_a_probe_whose_test_timed_out_stops(monkeypatch):
    """A test's time limit is a signal's exception in the main thread: the client's call is
    cancelled there, and the walk in the probe's thread ends with it."""
    import signal
    import threading

    class OutOfTime(Exception):
        pass

    def _time_out(*_):
        raise OutOfTime

    walk = _StoppedWalk(monkeypatch)
    before = signal.signal(signal.SIGUSR1, _time_out)
    main = threading.main_thread().ident
    assert main is not None and threading.current_thread() is threading.main_thread()

    def _signal():
        walk.begun.wait()
        signal.pthread_kill(main, signal.SIGUSR1)

    limit = threading.Thread(target=_signal)
    limit.start()
    try:
        with pytest.raises(OutOfTime):
            TestClient(_app()).get("/debug/leak-probe?runtimes=true")
    finally:
        limit.join()
        signal.signal(signal.SIGUSR1, before)
    assert walk.ended.wait(30)


def test_a_probe_that_waited_for_the_thread_is_not_begun_once_its_client_has_gone(monkeypatch):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from fastapi import HTTPException, Request

    begun = []
    free = threading.Event()

    async def _ask(worker):
        messages = [{"type": "http.request", "body": b"", "more_body": False}]

        async def _receive():
            return messages.pop() if messages else {"type": "http.disconnect"}

        with pytest.raises(HTTPException) as refused:
            await leak_probe._asked(Request({"type": "http"}, _receive), worker, begun.append)
        assert refused.value.status_code == 499

    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(free.wait)
        try:
            asyncio.run(_ask(worker))
        finally:
            free.set()
    assert begun == []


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
    named = f"{__name__}.{Entry.__qualname__}"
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
    client = TestClient(_app())
    walked: list[int] = []
    referrers = leak_probe.gc.get_referrers
    monkeypatch.setattr(
        leak_probe.gc, "get_referrers", lambda *o: walked.append(len(o)) or referrers(*o)
    )
    before = client.get("/debug/leak-probe?objects=count").json()["types"]
    monkeypatch.setitem(held_sizes.__dict__, "_entries_of_test", [Entry() for _ in range(5000)])
    after = client.get("/debug/leak-probe?objects=count").json()["types"]
    named = f"{__name__}.{Entry.__qualname__}"  # a library's type may end in Entry too
    assert after[named] - before.get(named, 0) == 5000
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


def test_runtimes_answers_the_ones_whose_build_is_due_or_running(monkeypatch):
    """REQ-1914: a save is answered before the rebuild it asks for begins, and that build's pass is
    published at its end: until then no pass and no old model says the process is not settled."""
    import asyncio

    from provisa.api import app as app_module
    from provisa.api.org_runtime import OrgRegistry, OrgRuntime
    from provisa.core import config_stamp
    from provisa.core.request_context import reset_current_org, set_current_org

    monkeypatch.setenv(leak_probe.ENV, "1")
    registry = OrgRegistry()
    monkeypatch.setattr(app_module.state, "org_registry", registry)
    stored = {config_stamp.BUILD: 7}

    async def read(_db):
        return dict(stored)

    monkeypatch.setattr(config_stamp, "read", read)
    runtime = OrgRuntime("duebytest")
    runtime.model_db = object()
    runtime.build_stamp = 7
    registry.set("duebytest", runtime)
    client = TestClient(_app())

    def due() -> list[str]:
        return client.get("/debug/leak-probe?runtimes=true").json()["builds_due"]

    assert due() == []
    stored[config_stamp.BUILD] = 8  # saved, and not built yet
    assert due() == ["duebytest/prod"]
    runtime.build_stamp = 8
    assert due() == []

    async def while_it_builds() -> list[str]:
        async with lock:  # its stamp is set before the build ends
            return await asyncio.to_thread(due)

    token = set_current_org("duebytest")
    try:
        lock = app_module._rebuild_lock()
    finally:
        reset_current_org(token)
    assert asyncio.run(while_it_builds()) == ["duebytest/prod"]
    assert due() == []


def test_jobs_that_came_due_together_once_do_not_read_as_growth(monkeypatch):
    """Jobs of a scheduler come due in the same second now and then, more of them than ever
    before: the workers and loops they leave idle are bounded, and no leak (run 51693665469: two
    more read as 13 descriptors, 5 threads and 684,002 B)."""
    from provisa.core.connection_loop import shutdown_background, spawn_background

    monkeypatch.setenv(leak_probe.ENV, "1")
    client = TestClient(_app())
    shutdown_background(timeout=5)
    try:
        before = client.get("/debug/leak-probe").json()
        together = threading.Barrier(6)

        async def _job() -> None:
            together.wait(10)

        for job in [spawn_background(_job(), name="due-together") for _ in range(6)]:
            job.result(10)
        after = client.get("/debug/leak-probe").json()
    finally:
        shutdown_background(timeout=5)
    assert after["loops"] == before["loops"]
    assert after["thread_names"].get("provisa-bg", 0) == 0
