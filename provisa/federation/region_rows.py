# Copyright (c) 2026 Kenneth Stott
# Canary: 219f2ddb-f5ba-4cbc-8bc8-b2901b893ce9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a region may keep of the rows it fetches by key (REQ-1865, REQ-1921, REQ-1922).

A row-level table's rows are fetched by key into this region's store. Where the platform declares
regions, that fetch is the region's own work, governed as its administrator
(:mod:`provisa.core.region_admin`): a row the administrator's row rule — resolved with this
node's region — does not admit is never landed here, so a row that may be held only in another
region is neither kept here nor returned from here.

The fetched rows are bound as a relation and governed by the ONE governance stage
(:func:`provisa.compiler.stage2.apply_governance`), as a tracked action's response is
(``api.data.action_governance``); only the row filter decides admission — what the cache holds is
then read under each reader's own rules. The governed statement is evaluated in-process over the
fetched batch, which may be millions of rows, never sent back to a source. A rule that cannot be
evaluated over the batch alone (it reads another relation) refuses the fetch by name: nothing is
landed that was not admitted.
"""

# Requirements: REQ-1865, REQ-1921, REQ-1922

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pyarrow as pa
    import sqlglot.expressions as exp

#: The name the fetched batch is bound under while it is governed.
_RELATION = "region_fetched_rows"


class RowRuleNotEvaluable(RuntimeError):
    """The administrator's row rule on a row-level table cannot be judged over its fetched rows."""

    code = "query.region_row_rule_not_evaluable"

    def __init__(self, table: str, why: str) -> None:
        self.table = table
        self.params = {"table": table}
        super().__init__(
            f"the rows of table {table!r} fetched by key cannot be kept in this region: the "
            f"organisation administrator's row rule on it cannot be judged over them ({why})"
        )


def fetch_rule(state: Any, table: Any) -> exp.Expr | None:
    """The administrator's row rule on ``table`` with this region's values resolved, as a
    PostgreSQL tree a source's own fetch can carry, so a row this region may not keep never
    leaves the source. None with no platform regions, no rule, or a rule that reads another
    relation (no source fetch of this one table can evaluate it; the rows are judged after the
    fetch). Each call's tree is its own."""
    from provisa.core import region_admin

    if not region_admin.governs_region_work():
        return None
    rule = region_admin.row_rule(state, table)
    if rule is None:
        return None
    import sqlglot.expressions as exp

    from provisa.pgwire._pipeline import resolve_settings

    resolved = resolve_settings(rule.copy(), region_admin.session_vars(state))
    if resolved.find(exp.Select) is not None or resolved.find(exp.Table) is not None:
        return None
    return resolved


def fetch_predicate(state: Any, table: Any) -> str | None:
    """:func:`fetch_rule` as PostgreSQL text, for a keyed fetch that carries it as text."""
    rule = fetch_rule(state, table)
    # REQ-913: rendered once, where it leaves: a source's keyed fetch carries PostgreSQL text.
    return None if rule is None else rule.sql(dialect="postgres")


def admit_rows(state: Any, table: Any, data: "pa.Table") -> "pa.Table":
    """The rows of ``data`` (fetched by key for ``table``) this region may keep: all of them with
    no platform regions or no administrator row rule on the table, else those the rule admits."""
    from provisa.core import region_admin

    if not region_admin.governs_region_work() or data.num_rows == 0:
        return data
    rule = region_admin.row_rule(state, table)
    if rule is None:
        return data

    import sqlglot.expressions as exp

    from provisa.compiler.stage2 import GovernanceContext, govern
    from provisa.pgwire._pipeline import resolve_settings

    from provisa.compiler.rls import RuleReadsRowsFunction, RuleTableUnresolved

    names = list(data.column_names)
    gov = GovernanceContext(role_id=region_admin.ROLE)
    gov.table_map[_RELATION] = table.id
    gov.all_columns[table.id] = [(n, "varchar") for n in names]
    gov.visible_columns[table.id] = frozenset(names)
    gov.rls_rules[table.id] = rule
    # REQ-913: the read is built, governed and resolved as a tree, and written once for DuckDB.
    read = exp.select(*(exp.column(n, quoted=True) for n in names)).from_(
        exp.table_(_RELATION, quoted=True)
    )
    try:
        governed = resolve_settings(govern(read, gov), region_admin.session_vars(state))
    except RuleReadsRowsFunction:
        raise  # REQ-1366: refused by name wherever the rule is applied
    except RuleTableUnresolved as exc:
        # Another table the rule reads is no relation of the fetched rows: the rule is named
        # against them alone (stage2._own_rule), and cannot be judged over them.
        raise RowRuleNotEvaluable(table.table_name, str(exc)) from exc
    from provisa.federation.duckdb_backend import LocalEvaluationFailed, evaluate_over_arrow

    local = governed.sql(dialect="duckdb")
    try:
        return evaluate_over_arrow(local, _RELATION, data)
    except LocalEvaluationFailed as exc:
        raise RowRuleNotEvaluable(table.table_name, str(exc)) from exc


def admit_row_dicts(state: Any, table: Any, rows: list[dict]) -> list[dict]:
    """:func:`admit_rows` for rows as dicts (the keyed fetch's shape)."""
    from provisa.core import region_admin

    if not rows or not region_admin.governs_region_work():
        return rows
    if region_admin.row_rule(state, table) is None:
        return rows
    import pyarrow as pa

    return admit_rows(state, table, pa.Table.from_pylist(rows)).to_pylist()
