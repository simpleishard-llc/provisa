# Copyright (c) 2026 Kenneth Stott
# Canary: 8b2e6d14-5c7a-4f39-a0e2-91d3c6b7f458
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table a rule reads outside the role's surface is lowered to its own physical relation
(REQ-1366). Governance names a rule's tables among every registered table; the context records
every registered table (``CompilationContext.registry``), so the lowering ranks a name among the
same tables and reads the table governance named -- on a read and on a write's rules, on the raw
and the compiled path -- never a served table the same text is the physical name of, nor the text
as written."""

# Requirements: REQ-1366, REQ-039, REQ-2074, REQ-2188

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot

from provisa.compiler.rls import RLSContext, read_rule
from provisa.compiler.sql_types import CompilationContext, RegisteredTable
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import _PATHS, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_10 import (  # noqa: F401
    entitled,
    shadow,
)
from tests.unit.test_row_rule_table_names_review_9 import engine_bound
from tests.write_governance import grants_over

#: Each fixture's rule over the table outside the surface, the relation the engine must read for
#: it, and the one it must never read.
_OUTSIDE = {
    "shadow": ("id IN (SELECT id FROM fin.payments)", '"other"."payments"', '"fin"."payments"'),
    "entitled": ("id IN (SELECT id FROM ent.grants)", '"secure"."grants"', '"ent"."grants"'),
}

_WRITES = {
    "update": "UPDATE sales.orders SET note = 'x' WHERE id > 0",
    "delete": "DELETE FROM sales.orders WHERE id > 0",
}


def _writable(p, rule: str, by: str) -> None:
    """``sales.orders`` the analyst may update and delete, each write narrowed by ``rule``: as its
    grant's rows, or as the role's U and D rules."""
    state = p.state
    table = state.tables[0]
    grants = grants_over("analyst", ["id", "region", "note"])
    if by == "grant rows":
        for operation in ("update", "delete"):
            grants[operation]["rows"] = rule
    else:
        state.rls_contexts["analyst"] = RLSContext(
            {}, write_rules={"update": {1: read_rule(rule)}, "delete": {1: read_rule(rule)}}
        )
    table["write_grants"] = list(grants.values())
    table.update(write_ops=["insert", "update", "delete"], write_returns_rows=True)
    table["write_refused_forms"] = []
    state.contexts["analyst"].pk_columns[1] = ["id"]
    state._active_runtime = lambda: SimpleNamespace(mutation_handling="none", kept={})
    role = state.roles["analyst"]
    role["capabilities"] = [*(role.get("capabilities") or []), "write"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PATHS))
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize("op", list(_WRITES))
@pytest.mark.parametrize("fixture", list(_OUTSIDE))
async def test_a_writes_rule_reads_the_table_outside_the_surface(
    fixture, op, by, path, request, monkeypatch
):
    """A write's rule reading a table outside the role's surface: the write is refused (a write's
    rule is read as the role reads, and the role is served no column of that table), or the engine
    reads that table's own physical relation -- never a served table the name is the physical name
    of, nor the name as written."""
    p = request.getfixturevalue(fixture)
    rule, own, never = _OUTSIDE[fixture]
    _writable(p, rule, by)
    try:
        _, lowered = await engine_bound(p, path, _WRITES[op], monkeypatch)
    except PermissionError:  # a refusal is the other acceptable answer
        return
    assert own in lowered, lowered
    assert never not in lowered, lowered


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PATHS))
@pytest.mark.parametrize("op", list(_WRITES))
async def test_a_write_target_named_as_the_unserved_table_never_writes_the_served_one(
    shadow,  # noqa: F811
    op,
    path,
    monkeypatch,
):
    """``fin.payments`` names table 3 (governance and the save-time validator rank its domain name
    above table 2's physical name), which the analyst is not served: a write to it is refused, or
    writes table 3's ``other.payments`` -- never served table 2, stored as ``fin.payments``."""
    _writable(shadow, "id > 0", "grant rows")
    shadow.state.tables[1]["write_grants"] = shadow.state.tables[0]["write_grants"]
    shadow.state.tables[1].update(
        write_ops=["insert", "update", "delete"], write_returns_rows=True, write_refused_forms=[]
    )
    shadow.state.contexts["analyst"].pk_columns[2] = ["id"]
    sql = _WRITES[op].replace("sales.orders", "fin.payments").replace("note = 'x'", "amount = 1")
    try:
        _, lowered = await engine_bound(shadow, path, sql, monkeypatch)
    except (PermissionError, ValueError):  # refused: the table it names is not served
        return
    assert '"other"."payments"' in lowered, lowered
    assert '"fin"."payments"' not in lowered, lowered


@pytest.mark.parametrize("fixture", list(_OUTSIDE))
def test_the_direct_lowering_reads_the_table_outside_the_surface(fixture, request):
    """The DIRECT route's lowering (sql_rewrite.lowered_to_physical) ranks a name as the engine
    lowering does: the table outside the surface, at its physical schema and relation."""
    from provisa.compiler.sql_rewrite import lowered_to_physical

    p = request.getfixturevalue(fixture)
    rule, own, never = _OUTSIDE[fixture]
    tree = sqlglot.parse_one(f"SELECT id FROM sales.orders WHERE {rule}", read="postgres")
    lowered = lowered_to_physical(tree, p.state.contexts["analyst"]).sql(dialect="postgres")
    assert own in lowered, lowered
    assert never not in lowered, lowered


def test_the_registry_places_a_table_where_the_engine_reads_it():
    """The context build records every registered table, served or not, at the catalog and
    relation a served table's ``TableMeta`` is given: the org's catalog for its source, and the
    view the physical table map names for it."""
    from provisa.compiler.context import _registry
    from provisa.compiler.schema_types import SchemaInput

    row = {
        "id": 7,
        "source_id": "ent-pg",
        "domain_id": "ent",
        "schema_name": "secure",
        "table_name": "grants",
        "columns": [],
    }
    si = SchemaInput(
        tables=[row],
        relationships=[],
        column_types={},
        naming_rules=[],
        role={"id": "analyst", "capabilities": [], "domain_access": []},
        domains=[],
        source_catalogs={"ent-pg": "org1_ent_pg"},
        physical_table_map={("ent-pg", "grants"): "grants_view"},
    )
    assert _registry(si) == (
        RegisteredTable(7, "ent", "secure", "grants", "org1_ent_pg", "grants_view", "ent-pg"),
    )


def test_a_name_only_the_registry_holds_is_ranked_to_its_table():
    """``context_relation_names`` ranks the registry's stored names beside the served tables'
    (stage2.relation_names), and ``physical_relations`` places each at its physical relation."""
    from provisa.compiler.sql_rewrite import physical_relations
    from provisa.compiler.stage2 import context_relation_names

    ctx = CompilationContext()
    ctx.registry = (RegisteredTable(7, "ent", "secure", "grants", "cat", "grants_view", "src"),)
    ranked = context_relation_names(ctx)
    assert ranked.table_map["ent.grants"] == 7
    assert ranked.table_map["secure.grants"] == 7
    assert physical_relations(ctx) == {7: ("cat", "secure", "grants_view")}
