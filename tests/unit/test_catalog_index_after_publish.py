# Copyright (c) 2026 Kenneth Stott
# Canary: f11f8c28-edce-4fcf-99f5-20a11927b1c2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-464: a new source's catalog index walks it as the schema build published it.

Walked before that build (nightly e2e 2026-12-09), the registry read is the one cached for the
previous schema version, which has no new code source: its code's ``@table`` listing found none,
the walk fell to the engine's attach seam, and the attach of a dev-mode code source the build
had not yet named raised (``CodeHost.dev_source``)."""

from __future__ import annotations

import ast
import inspect
import textwrap
from types import SimpleNamespace

import pytest

from provisa.api.admin import schema_mutation
from provisa.api.admin.types import SourceInput


def _create_source_calls() -> list[str]:
    """The names create_source calls, in source order."""
    source = textwrap.dedent(inspect.getsource(schema_mutation.Mutation.create_source))
    tree = ast.parse(source)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    calls.sort(key=lambda n: (n.lineno, n.col_offset))
    return [n.func.id for n in calls]  # type: ignore[union-attr]


def test_create_source_indexes_only_after_the_build_published_the_source():
    calls = _create_source_calls()
    assert "_fire_catalog_indexing" not in calls, (
        "create_source spawns the catalog index itself, before the schema build publishes the "
        "source"
    )
    assert "_publish_and_index" in calls


def _publishing(monkeypatch, register):
    order: list[str] = []

    async def _rebuild():
        order.append("rebuild")

    def _index(state, pool, input):
        order.append(f"index:{input.id}")

    monkeypatch.setattr(schema_mutation, "_rebuild_schemas", _rebuild)
    monkeypatch.setattr(schema_mutation, "_register_table_from_file", register)
    monkeypatch.setattr(schema_mutation, "_fire_catalog_indexing", _index)
    return order


async def test_the_index_is_spawned_after_the_rebuild(monkeypatch):
    async def _never(info, input):
        raise AssertionError("no draft table was asked for")

    order = _publishing(monkeypatch, _never)
    made = SourceInput(id="e2e_python_1", type="python")
    assert await schema_mutation._publish_and_index(SimpleNamespace(context={}), made, None) is None
    assert order == ["rebuild", "index:e2e_python_1"]


async def test_a_draft_table_that_raised_still_indexes_the_source_after_its_rebuild(monkeypatch):
    async def _raises(info, input):
        raise RuntimeError("the file could not be read")

    order = _publishing(monkeypatch, _raises)
    made = SourceInput(id="s", type="csv", register_table_from_file=True, table_domain_id="d")
    with pytest.raises(RuntimeError):
        await schema_mutation._publish_and_index(SimpleNamespace(context={}), made, None)
    assert order == ["rebuild", "index:s"]
