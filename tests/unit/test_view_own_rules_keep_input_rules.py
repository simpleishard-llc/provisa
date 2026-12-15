# Copyright (c) 2026 Kenneth Stott
# Canary: af8f5c5f-0f38-433d-a934-4d6c152f7af4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule on a table a view reads holds for a reader of the view whose own rules on the view
(a mask on one of its columns, a row rule on it) put its body under governance first.

The view's body is put inside the view's governed relation before the statement is governed
(``view_read._with_own_rules``); the tables of that body are the administrator's, read for the
reader, so the reader's rules on them apply as on a direct read. Each shape below once read every
row of the input in the governed tree the pipeline carries: the insider demo's review queue (a
UNION ALL, one branch grouped, the deal masked) and the churnprod demo's at-risk list (a join,
the email masked, grouped by region)."""

# Requirements: REQ-039, REQ-041

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlglot import exp

from provisa.compiler.sql_validator import READ
from provisa.compiler.stage2 import GovernanceContext, governed_tree
from tests.sql_text import statement_tree
from provisa.mv import view_read
from provisa.security.masking import MaskingRule, MaskType

pytestmark = pytest.mark.unit

MESSAGES, EMPLOYEE, QUEUE = 1, 2, 3
_RULE = "from_address IN (SELECT own_e.email FROM employee AS own_e WHERE own_e.desk = 'fx')"
_ONE = (
    "SELECT m.id AS message_id, e.desk AS reviewer FROM messages AS m "
    "JOIN employee AS e ON e.email = m.from_address"
)
_BODIES = {
    "join": _ONE,
    "union with a grouped branch": f"{_ONE} UNION ALL {_ONE} GROUP BY m.id, e.desk",
}
_READS = {
    "rows": "SELECT message_id, reviewer FROM view_queue",
    "grouped": "SELECT reviewer, COUNT(*) AS n FROM view_queue GROUP BY reviewer",
}
_OWN = {
    "a mask on the view": lambda gov: gov.masking_rules.update(
        {(QUEUE, "reviewer"): (MaskingRule(mask_type=MaskType.constant, value="x"), "varchar")}
    ),
    "a row rule on the view": lambda gov: gov.rls_rules.update({QUEUE: "message_id <> 'M9'"}),
}


def _governed(body: str, read: str, own) -> exp.Expr:
    gov = GovernanceContext()
    gov.table_map = {"messages": MESSAGES, "employee": EMPLOYEE, "view_queue": QUEUE}
    # Each named in full too, as the context is built (stage2.build_governance_context).
    gov.full_names = {tid: ("desk", name) for name, tid in gov.table_map.items()}
    gov.table_map.update({f"desk.{name}": tid for tid, (_, name) in gov.full_names.items()})
    gov.all_columns = {
        MESSAGES: [("id", "varchar"), ("from_address", "varchar")],
        EMPLOYEE: [("email", "varchar"), ("desk", "varchar")],
        QUEUE: [("message_id", "varchar"), ("reviewer", "varchar")],
    }
    gov.rls_rules = {MESSAGES: _RULE}
    own(gov)
    state = SimpleNamespace(mv_registry={}, tables=[], role_build_inputs={"withdrawn_tables": []})
    trees = view_read.semantic_trees(statement_tree(read, READ), {"view_queue": body}, state, gov)
    assert trees is not None
    marked, _validated = trees
    # The pipeline governs the semantic tree itself, never its text (REQ-913).
    return governed_tree(marked, gov)


def _messages_reads(tree: exp.Expr) -> list[exp.Select]:
    """Each SELECT reading the messages table directly."""
    return [
        t.parent_select
        for t in tree.find_all(exp.Table)
        if t.name == "messages" and t.parent_select is not None
    ]


@pytest.mark.parametrize("own", list(_OWN), ids=list(_OWN))
@pytest.mark.parametrize("read", list(_READS), ids=list(_READS))
@pytest.mark.parametrize("body", list(_BODIES), ids=list(_BODIES))
def test_the_input_s_row_rule_holds_through_a_view_with_rules_of_its_own(body, read, own):
    tree = _governed(_BODIES[body], _READS[read], _OWN[own])
    reads = _messages_reads(tree)
    assert reads, tree.sql(dialect="postgres")
    for select in reads:
        where = select.args.get("where")
        assert where is not None and "from_address" in where.sql(), tree.sql(dialect="postgres")
        assert "'fx'" in where.sql(), tree.sql(dialect="postgres")
