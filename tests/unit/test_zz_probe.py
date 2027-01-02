"""Temporary proof for imported-trigger-role-fix-21110; removed in the next commit: the two named
tests with a full collection coming due in the timed window, on a shard's heap as it is and frozen."""

import contextlib
import gc
import time

import pytest

from provisa.vector import text_embedding
from tests.unit import test_text_chunks, test_vector_batches_loaded
from tests.unit.test_vector_batches_loaded import embedded  # noqa: F401

SHARD = 3_400_000  # the objects a shard's worker holds (run 52895909922)


@pytest.fixture(scope="module", autouse=True)
def shard_heap():
    had = len(gc.get_objects())
    ballast = [[i] for i in range(max(0, SHARD - had))]
    print(f"PROBE heap {had} objects, {len(ballast)} added")
    yield
    del ballast


@pytest.fixture(params=["as_it_is", "frozen"])
def collects(request, monkeypatch):
    if request.param == "as_it_is":
        for module in (test_text_chunks, test_vector_batches_loaded):
            monkeypatch.setattr(
                module, "heap_frozen_as_a_ready_worker_freezes_it", contextlib.nullcontext
            )

    def due(target, name):
        real = getattr(target, name)

        def called(*args):
            began = time.perf_counter()
            gc.collect()
            print(f"PROBE {request.param} {name}: collection {time.perf_counter() - began:.3f}s")
            return real(*args)

        monkeypatch.setattr(target, name, called)

    return due


def test_chunks(collects):
    collects(test_text_chunks, "chunks")
    test_text_chunks.TestChunks().test_a_long_run_takes_time_in_step_with_its_length("。", "")


async def test_vectors(collects, embedded):  # noqa: F811
    collects(text_embedding, "_batch")
    await test_vector_batches_loaded.test_the_event_loop_answers_while_a_batch_is_stored(embedded)
