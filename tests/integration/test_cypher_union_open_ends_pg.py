# Copyright (c) 2026 Kenneth Stott
# Canary: 09542d35-8993-43e9-affa-8edb4224b04a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2168: each branch of a Cypher UNION returning a node, a relationship or a path answers one
column, whatever labels it names, on real PostgreSQL: the statements of the unit test of the same
name, compiled as a read sent DIRECT to it, and answered with the rows DuckDB answers there."""

# Requirements: REQ-2168, REQ-349, REQ-350

from collections import Counter

import pytest

from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import assemble_rows
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile
from tests.integration.test_cypher_untyped_distinct_pg import (
    _label_map,
    _world,  # noqa: F401 -- the fixture the graph's tables are in
)
from tests.unit.test_cypher_union_open_ends import BRANCHES, said

pytestmark = [pytest.mark.integration]


@pytest.mark.parametrize("union", ["UNION ALL", "UNION"])
@pytest.mark.parametrize("order", [1, -1], ids=["as listed", "reversed"])
@pytest.mark.parametrize("name", BRANCHES)
@pytest.mark.asyncio(loop_scope="session")
async def test_a_union_of_branches_runs_on_postgres(tenant_db, _world, name, order, union):  # noqa: F811
    branches = BRANCHES[name][::order]
    label_map = _label_map(_world)
    query = f" {union} ".join(q for q, _ in branches)
    tree, _, kinds = cypher_to_sql(parse_cypher(query), label_map, {})
    semantic = apply_graph_rewrites(tree, kinds, label_map).sql(dialect="postgres")
    sql = transpile(semantic, "postgres", generated=True, json_build_object=True)
    async with tenant_db.acquire() as conn:
        rows = [dict(r) for r in await conn.fetch(sql)]
    got = Counter(tuple(said(v) for v in row.values()) for row in assemble_rows(rows, kinds))
    first, second = branches[0][1], branches[1][1]
    assert got == (first | second if union == "UNION" else first + second)
