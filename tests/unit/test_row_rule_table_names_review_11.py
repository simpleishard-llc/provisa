# Copyright (c) 2026 Kenneth Stott
# Canary: 8b2e4f61-3c9d-4a7e-b015-6d2c9e7f1a43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Eleventh review probes (REQ-1366, REQ-039): the lowering now lowers every registered table a
name governance ranks is, served or not, to its own physical relation
(sql_rewrite.physical_relations). The V006 check (sql_rewrite.refuse_brought_in) judges a bare
read against the context's tables only (sql_rewrite._registered_relations): a table outside the
role's surface that a later stage brings in -- a view answered from its own SQL, lowered with the
role's context -- now reaches the engine at its physical relation, unjudged."""

# Requirements: REQ-1366, REQ-039

from __future__ import annotations

import pytest
import sqlglot

from provisa.compiler.rls import RLSContext, read_rule
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_10 import entitled  # noqa: F401


def _brought_in(state, body: str) -> None:
    """``body`` as a governed statement a later stage changed (a view answered from its own SQL,
    stored in semantic form): lowered with the analyst's context, then judged by V006, as the
    raw-SQL engine route does (pgwire._pipeline, answered_views)."""
    from provisa.compiler.sql_rewrite import lowered_to_catalog_physical, refuse_brought_in

    ctx = state.contexts["analyst"]
    tree = lowered_to_catalog_physical(sqlglot.parse_one(body, read="postgres"), ctx)
    refuse_brought_in(tree, ctx)


def test_a_served_table_brought_in_bare_is_refused(entitled):  # noqa: F811
    """The control: a table of the analyst's surface a view's SQL reads bare is refused."""
    with pytest.raises(PermissionError, match="V006"):
        _brought_in(entitled.state, "SELECT id FROM sales.payments")


def test_a_table_outside_the_surface_brought_in_bare_is_refused(entitled):  # noqa: F811
    """Domain ent's ``grants`` (physical ``secure.grants``) is registered but outside the
    analyst's surface. Brought in bare by a later stage, it is lowered to ``secure.grants`` and
    must be refused as a served table is: read there, it is read with no row rule, mask or hidden
    column -- rows the analyst may not read."""
    with pytest.raises(PermissionError, match="V006"):
        _brought_in(entitled.state, "SELECT id FROM ent.grants")


def test_a_table_outside_the_surface_brought_in_by_its_physical_name_is_refused(entitled):  # noqa: F811
    """The same table brought in by its physical ``secure.grants``."""
    with pytest.raises(PermissionError, match="V006"):
        _brought_in(entitled.state, "SELECT id FROM secure.grants")


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("said", ["ent.grants", "secure.grants", "grants"])
async def test_the_role_naming_a_table_outside_its_surface_is_refused(entitled, path, said):  # noqa: F811
    """The analyst's own statement naming domain ent's ``grants`` -- now ranked by the lowering --
    is refused, never lowered to ``secure.grants``."""
    entitled.state.rls_contexts["analyst"] = RLSContext({3: read_rule("id > 100")})
    with pytest.raises(PermissionError):
        await _PATHS[path](entitled, f"SELECT id FROM {said}")
