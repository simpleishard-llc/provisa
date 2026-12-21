# Copyright (c) 2026 Kenneth Stott
# Canary: 8d2e5a71-4c3b-4f9e-a6d0-1b7c9e3f5a24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every generate hook a view's build is bound to takes the call the event loop makes.

The loop's view processor (``MVTableProcessor.handle``) calls the hook ``spec_from_config`` bound
to the view with one set of arguments, ``whole`` included when the view is told when it starts.
Each hook -- an entity view's build, a view kept by ``@change``, a bitemporal view, an incremental
view and a recomputed view -- takes that call."""

# Requirements: REQ-2281, REQ-2249, REQ-965, REQ-969, REQ-1162

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any

import pytest

import tests.unit.test_code_resolver_change as change
from provisa.entities import served, views
from provisa.events.handlers import (
    make_mv_bitemporal_generate,
    make_mv_generate,
    make_mv_incremental,
)
from provisa.events.processor import MVTableProcessor
from provisa.mv.change_refresh import change_generate
from provisa.mv.models import MVDefinition

pytestmark = pytest.mark.unit


def _entity_mv() -> MVDefinition:
    return MVDefinition(
        id=served.hub_table("party").mv_id,
        source_tables=[],
        target_catalog="store",
        target_schema="views_store",
        target_table="entity_views_hub_party",
        sql="SELECT 1",
        entity_view=(served.HUB, "party"),
    )


def _processor(generate: Any, *, preprocess: Any = None) -> MVTableProcessor:
    async def started() -> bool:
        return True  # the rows held are of another definition: the view is told to build whole

    return MVTableProcessor(
        "mv.t",
        change_signal="ttl",
        watermark_column=None,
        dependents_of=lambda n: [],
        db=None,
        name="box-1",
        generate=generate,
        on_started=started,
        preprocess=preprocess,
    )


async def _calls() -> list[dict[str, Any]]:
    """The keyword arguments the view processor calls its hook with, with and without a
    preprocess hook."""
    made: list[dict[str, Any]] = []

    async def record(pending: list[dict], **kwargs: Any) -> None:
        del pending
        made.append(kwargs)

    async def preprocess(rows: list[dict], ctx: Any) -> list[dict]:
        del ctx
        return rows

    await _processor(record).handle([], prior_hash=None)
    await _processor(record, preprocess=preprocess).handle([], prior_hash=None)
    return made


async def _unused(*_: Any, **__: Any) -> Any:
    raise AssertionError("a hook is only bound here, never run")


def _hooks() -> dict[str, Any]:
    columns = [("id", "integer")]
    entity = views.generate(SimpleNamespace(), _entity_mv())
    kept = change_generate(change._state(), None, change._mv())
    assert entity is not None and kept is not None
    return {
        "entity view": entity,
        "kept by @change": kept,
        "bitemporal": make_mv_bitemporal_generate(_unused),
        "incremental": make_mv_incremental(
            None,
            schema="s",
            table="t",
            columns=columns,
            sql="SELECT id FROM t",
            run_query=_unused,
            pk_columns=["id"],
        ),
        "recomputed": make_mv_generate(
            None, schema="s", table="t", columns=columns, run_query=_unused
        ),
    }


@pytest.mark.asyncio
async def test_every_generate_hook_takes_the_view_processors_call():
    calls = await _calls()
    assert all("whole" in kwargs for kwargs in calls)
    for name, hook in _hooks().items():
        for kwargs in calls:
            try:
                inspect.signature(hook).bind([], **kwargs)
            except TypeError as refused:
                pytest.fail(
                    f"the {name} hook refuses the view processor's call {kwargs}: {refused}"
                )


@pytest.mark.asyncio
async def test_an_entity_view_told_to_build_whole_is_built(monkeypatch):
    """The nightly failure: an entity view told when it starts was refused its ``whole``."""
    built: list[tuple[str, str]] = []

    async def build(state: Any, kind: str, key: str) -> None:
        del state
        built.append((kind, key))

    async def landed_rows(state: Any, view: Any) -> int:
        del state, view
        return 3

    monkeypatch.setattr(views, "build", build)
    monkeypatch.setattr(views, "landed_rows", landed_rows)
    hook = views.generate(SimpleNamespace(), _entity_mv())
    answer = await _processor(hook).handle([], prior_hash=None)
    assert built == [(served.HUB, "party")]
    assert answer == ("replace", {"rows": 3}, None)
