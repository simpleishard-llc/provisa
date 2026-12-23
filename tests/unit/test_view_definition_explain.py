# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 6d0b3a71-f2c8-4e59-a917-4c8e2b5d0f36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2426: EXPLAIN of a statement that reads a view through its expansion -- a view nested in
another's body among those read -- is refused to a reader not shown that view's definition, on
the pipeline's routing stage every protocol's EXPLAIN reaches. The statement itself still routes."""

# Requirements: REQ-2426

from __future__ import annotations

import dataclasses

import pytest

from provisa.compiler.view_definition import WITHHELD_REASON
from provisa.pgwire import _pipeline
from tests.unit.test_split_read_governed import _Routed, model, routed  # noqa: F401

_HIDDEN_VIEW = 90  # a view the statement reads only through its expansion


@pytest.fixture
def withheld(monkeypatch):
    seen: list[tuple] = []

    def withheld_views(state, role_id):
        seen.append((role_id,))
        return {_HIDDEN_VIEW: WITHHELD_REASON}

    monkeypatch.setattr("provisa.api.view_definitions.withheld_views", withheld_views)
    return seen


async def _governed_reading_the_view():
    governed = await _pipeline.govern_statement("SELECT id FROM s.zones", "analyst")
    # As the pipeline records a view read through its expansion (mv.view_read.expanded_views).
    return dataclasses.replace(governed, views_read=(_HIDDEN_VIEW,))


@pytest.mark.asyncio
async def test_explain_of_a_view_read_through_its_expansion_is_refused(
    model,  # noqa: F811
    routed,  # noqa: F811
    withheld,
):
    governed = await _governed_reading_the_view()
    with pytest.raises(PermissionError, match="outside your access"):
        await _pipeline.route_governed(governed, explain=False, approval_asked=False)
    assert withheld == [("analyst",)]
    assert routed == []  # refused before it is routed


@pytest.mark.asyncio
async def test_the_statement_itself_still_routes(model, routed, withheld):  # noqa: F811
    governed = await _governed_reading_the_view()
    with pytest.raises(_Routed):
        await _pipeline.route_governed(governed, approval_asked=False)
    assert withheld == []  # no EXPLAIN, no question
