# Copyright (c) 2026 Kenneth Stott
# Canary: 3f1c9a52-7d0e-4b8a-9c61-2e5f0d4a8b17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Tenth review probes (REQ-1366): governance names a rule's tables by every registered
table's names (build_governance_context's ``tables``), but the lowering
(sql_rewrite.normalized_tables) ranks only the compilation context's tables, the role's surface.
A rule reading a table outside the surface -- an entitlement table the role cannot read -- is
given to the engine as written, its domain name, which the engine resolves in its own catalogs;
where that text is a served table's physical ``schema.table``, the rule reads the served table,
not the one governance and the save-time validator named."""

# Requirements: REQ-1366, REQ-039

from __future__ import annotations

import copy
import dataclasses

import pytest
import sqlglot

from provisa.compiler.rls import RLSContext, read_rule
from provisa.compiler.sql_types import RegisteredTable
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401

#: Table 2, domain sales' payments, is physical ``fin.payments``.
_SERVED = '"fin"."payments"'


def _registered(row: dict) -> RegisteredTable:
    """``row`` as the context build records a registered table (compiler.context._registry): its
    source ``pg`` is catalog ``pg``, and no physical table map names a view for it."""
    return RegisteredTable(
        row["id"], row["domain_id"], row["schema_name"], row["table_name"], "pg", row["table_name"]
    )


@pytest.fixture
def shadow(two):  # noqa: F811
    """``two`` with table 2 (domain sales' payments) stored in physical schema ``fin``, and table
    3 -- domain ``fin``'s ``payments``, physical ``other.payments`` -- registered but in no
    schema of the analyst, who reaches domain sales only."""
    state = two.state
    state.tables[1].update(schema_name="fin")
    hidden = copy.deepcopy(state.tables[1])
    hidden.update(id=3, domain_id="fin", schema_name="other", table_name="payments")
    state.tables.append(hidden)
    ctx = state.contexts["analyst"]
    ctx.tables["payments"] = dataclasses.replace(ctx.tables["payments"], schema_name="fin")
    # Registered, as the context build records every registered table (compiler.context._registry).
    ctx.registry = (*ctx.registry, _registered(hidden))
    state.roles["analyst"]["domain_access"] = ["sales"]
    return two


def _lowered(state, governed: str) -> str:
    from provisa.compiler.sql_rewrite import lowered_to_catalog_physical

    tree = sqlglot.parse_one(governed, read="postgres")
    return lowered_to_catalog_physical(tree, state.contexts["analyst"]).sql(dialect="postgres")


_READS = {
    "a column": "SELECT id FROM fin.payments",
    "a count": "SELECT count(*) FROM fin.payments",
    "a star": "SELECT * FROM fin.payments",
}


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("form", list(_READS))
async def test_a_served_tables_physical_name_is_held_by_its_rule(shadow, path, form):
    """``fin.payments`` is table 2's physical name, and the only name of a table in the analyst's
    surface it can be lowered to: the engine reads table 2, so table 2's rule must hold the read,
    or the read is refused."""
    shadow.state.rls_contexts["analyst"] = RLSContext({2: read_rule("amount > 100")})
    try:
        governed = await _PATHS[path](shadow, _READS[form])
    except PermissionError:  # a refusal is the other acceptable answer
        return
    lowered = _lowered(shadow.state, governed)
    if _SERVED in lowered:
        assert "> 100" in governed, governed


from tests.unit.test_row_rule_table_names_review_9 import collide  # noqa: E402,F401


@pytest.mark.asyncio
@_every_path
async def test_a_bare_name_two_tables_share_is_never_read_ungoverned(collide, path):  # noqa: F811
    """``payments`` is the bare name of domain sales' table 2 and domain hr's table 3 (and a key of
    the analyst's context): it names no one table. The read is refused, or held by a rule."""
    collide.state.rls_contexts["analyst"] = RLSContext(
        {2: read_rule("amount > 100"), 3: read_rule("amount > 200")}
    )
    try:
        governed = await _PATHS[path](collide, "SELECT id FROM payments")
    except PermissionError:  # refused: it names no one table
        return
    assert "> 100" in governed or "> 200" in governed, governed


_HIDDEN = '"other"."payments"'


def test_governance_and_the_validator_name_the_unserved_table(shadow):
    """``fin.payments`` is table 3's domain name and table 2's physical name: governance and the
    save-time validator read it as table 3."""
    from provisa.compiler.stage2 import named_from_meta, rule_table_names

    state = shadow.state
    ctx = state.contexts["analyst"]
    table_map, _ = rule_table_names(
        [named_from_meta(meta) for meta in ctx.tables.values()], state.tables
    )
    assert table_map["fin.payments"] == 3, table_map


@pytest.mark.asyncio
@_every_path
async def test_a_rule_naming_the_unserved_table_reads_that_table(shadow, path):
    """A rule on orders reads ``fin.payments``, which governance and the save-time validator name
    as table 3 (domain fin's, physical ``other.payments``). The engine must read table 3 for it:
    read against table 2, a table the analyst is served, the rule admits the orders whose ids are
    in table 2 -- rows it was written to withhold."""
    from provisa.compiler.rls_validate import validate_rls_predicate
    from tests.unit.rule_naming_fixture import PLAIN_NAMING

    text = "id IN (SELECT id FROM fin.payments)"
    state = shadow.state
    saved = validate_rls_predicate(text, [state.tables[0]], state.tables, naming=PLAIN_NAMING)
    assert saved is None, saved
    state.rls_contexts["analyst"] = RLSContext({1: read_rule(text)})
    governed = await _PATHS[path](shadow, "SELECT id FROM sales.orders")
    lowered = _lowered(state, governed)
    assert _SERVED not in lowered, lowered
    assert _HIDDEN in lowered, lowered


@pytest.fixture
def entitled(two):  # noqa: F811
    """``two`` with table 3 -- domain ``ent``'s ``grants(id)``, physical ``secure.grants`` --
    registered but in no schema of the analyst, who reaches domain sales only: an entitlement
    table a rule reads and the role does not."""
    state = two.state
    grants = copy.deepcopy(state.tables[1])
    grants.update(id=3, domain_id="ent", schema_name="secure", table_name="grants")
    grants["columns"] = [{"column_name": "id", "data_type": "integer", "visible_to": []}]
    state.tables.append(grants)
    ctx = state.contexts["analyst"]
    ctx.registry = (*ctx.registry, _registered(grants))
    state.roles["analyst"]["domain_access"] = ["sales"]
    return two


@pytest.mark.asyncio
@_every_path
async def test_a_rule_reading_a_table_outside_the_surface_reads_it(entitled, path):
    """A rule on orders reads domain ent's ``grants`` by its domain name: the engine reads that
    table's physical ``secure.grants``, or the read is refused -- never the text as written,
    which the engine resolves to whatever ``ent.grants`` is in its own catalogs."""
    from provisa.compiler.rls_validate import validate_rls_predicate
    from tests.unit.rule_naming_fixture import PLAIN_NAMING

    text = "id IN (SELECT id FROM ent.grants)"
    state = entitled.state
    saved = validate_rls_predicate(text, [state.tables[0]], state.tables, naming=PLAIN_NAMING)
    assert saved is None, saved
    state.rls_contexts["analyst"] = RLSContext({1: read_rule(text)})
    governed = await _PATHS[path](entitled, "SELECT id FROM sales.orders")
    lowered = _lowered(state, governed)
    assert '"secure"."grants"' in lowered, lowered
