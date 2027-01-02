# Copyright (c) 2026 Kenneth Stott
# Canary: f70d1276-9dbe-453a-874e-409895bf95a0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How a reader reads the text of a column, for deciding how it is searched (REQ-2282).

A column's companion is made from the text as the system reads it, so a column is ranked by meaning
only for a reader of that text itself. ``column_state`` says what the reader's rules on the column's
own table make of it. Two things more are followed here:

- a view's column is read as the columns it is computed from are
  (``transform_view_rules.output_lineage``, the lineage a stored view's masks are applied by), down
  through the views it reads. A view read under its own rules alone (``view_read``: a domain's
  library tables, a view declared materialized with rules of its own, another region's copy) is
  judged by those, and not followed;
- a reader acting as several roles may read a column differently from row to row (REQ-1620). Such a
  column is read as the strictest of them reads it. One that every row reads the same way, a role
  reading every row plainly among them, is read that way.
"""

# Requirements: REQ-2282, REQ-1620

from __future__ import annotations

from functools import cached_property
from typing import TYPE_CHECKING, Any

from sqlglot import exp

if TYPE_CHECKING:
    from provisa.api.mcp.column_state import ColumnState
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.mv.transform_view_rules import Lineage


class TextReader:
    """The reader whose governance context is ``gov``, over the model ``state`` holds."""

    def __init__(self, state: Any, gov: "GovernanceContext") -> None:
        self._state = state
        self._gov = gov

    def reads(self, table_id: int, name: str) -> "ColumnState":
        """How the reader reads the text of the column stored as ``name`` in table ``table_id``:
        ``hidden`` by the table's own grants, else ``masked``, ``faked`` or ``plain``, the
        strictest of its own state and that of each column it is computed from."""
        from provisa.api.mcp.column_state import column_state  # noqa: PLC0415

        own = column_state(self._gov, table_id, name)
        if own in ("hidden", "masked"):
            return own
        itself = frozenset({(table_id, name)})
        states = {own, *map(self._treated, self._with_inputs(itself))}
        if self._narrowed and table_id in self._views_by_table:
            states |= self._behind(table_id, name)
        for state in ("masked", "faked"):
            if state in states:
                return state
        return "plain"

    def computed_from(self, table_id: int, name: str) -> "Lineage":
        """The registered columns, by their stored names, that the column stored as ``name`` in
        table ``table_id`` is computed from, itself among them: of a view read through what it is
        computed from, those its definition names, down through the views it reads."""
        columns = self._with_inputs(frozenset({(table_id, name)}))
        if table_id in self._views_by_table:
            columns |= self._lineage(table_id, name, given=False)
        return columns

    def _treated(self, column: tuple[int, str]) -> "ColumnState":
        """What the reader's masks make of a registered column, by its stored name."""
        from provisa.compiler.rls import PLAIN  # noqa: PLC0415
        from provisa.mv.transform_view_rules import UNPLACED  # noqa: PLC0415
        from provisa.security.masking import MaskType  # noqa: PLC0415

        if column == UNPLACED:
            return "masked"  # of no table known, so no rule can be held on it
        table_id, name = column
        members = self._gov.member_reads.get(table_id)
        if members is not None and name in members.columns and members.resolved(name) is None:
            rules = [rule for rank, rule, _ in members.columns[name] if rank != PLAIN]
        elif column in self._gov.masking_rules:
            rules = [self._gov.masking_rules[column][0]]
        else:
            return "plain"
        faked = all(rule is not None and rule.mask_type == MaskType.fake for rule in rules)
        return "faked" if faked else "masked"

    def _hidden(self, column: tuple[int, str]) -> bool:
        """Whether the reader is not served a registered column, by its stored name."""
        table_id, name = column
        if column in self._gov.computed_withheld:
            return True
        served = self._gov.visible_columns.get(table_id)
        return (
            served is not None
            and name not in served
            and any(c == name for c, _ in self._gov.all_columns.get(table_id, []))
        )

    def _with_inputs(self, lineage: "Lineage") -> "Lineage":
        """``lineage`` with the columns each computed column in it is computed from (REQ-2378)."""
        return lineage.union(
            (table_id, read.name)
            for table_id, column in lineage
            for name, expression in self._gov.computed_columns.get(table_id, [])
            if name == column
            for read in expression.find_all(exp.Column)
        )

    @cached_property
    def _narrowed(self) -> bool:
        """Whether any column is masked, faked or not served to the reader: for any other, a view's
        column is read as it is, whatever it is computed from."""
        gov = self._gov
        return (
            bool(gov.masking_rules or gov.computed_withheld)
            or any(served is not None for served in gov.visible_columns.values())
            or any(m.resolved(c) is None for m in gov.member_reads.values() for c in m.columns)
        )

    @cached_property
    def _followed(self) -> dict[str, str]:
        """Each view read through what it is computed from, by its key, with its definition."""
        from provisa.federation.replica_converge import builds_here  # noqa: PLC0415
        from provisa.mv import view_read  # noqa: PLC0415

        state = self._state
        alone = view_read._owned_reads(state) | view_read._own_rules(state)

        def followed(view: str) -> bool:
            build = view_read.build_of(view, state)
            return view not in alone and (build is None or builds_here(build.region))

        # Plain text by key: a definition that cannot be read stands there as the model holds it,
        # so its columns are of no table known, and the other columns are searched all the same.
        definitions = view_read._definitions(state.view_sql_map, state)
        return {view: sql for view, sql in definitions.items() if followed(view)}

    @cached_property
    def _views_by_table(self) -> dict[int, str]:
        from provisa.compiler.stage2 import view_table_ids  # noqa: PLC0415

        ids = view_table_ids(self._gov.table_map, self._followed)
        return {table_id: view for view, table_id in ids.items()}

    def _behind(self, table_id: int, name: str) -> "set[ColumnState]":
        """How the reader reads each column that column ``name`` of view ``table_id`` is computed
        from."""
        lineage = self._lineage(table_id, name, given=True)
        states: set[ColumnState] = {self._treated(column) for column in lineage}
        # A Class gives a reader nothing for a column its table does not serve (REQ-2163); any
        # other view of one is refused. A table a command is given whole names none of its columns.
        if any(map(self._hidden, lineage)) and any(
            map(self._hidden, self._lineage(table_id, name, given=False))
        ):
            states.add("masked")
        return states

    def _lineage(self, table_id: int, name: str, *, given: bool) -> "Lineage":
        from provisa.compiler.stage2 import (  # noqa: PLC0415
            approved_join_key,
            stored_view_column,
            stored_view_names,
        )
        from provisa.mv.transform_view_rules import _by_column, output_lineage  # noqa: PLC0415
        from provisa.pgwire._pipeline import view_commands  # noqa: PLC0415

        gov = self._gov
        found = output_lineage(
            self._followed[self._views_by_table[table_id]],
            gov.table_map,
            lambda read: stored_view_names(gov, read),
            lambda read, column: stored_view_column(gov, read, column),
            self._followed,
            getattr(self._state, "column_transforms", None) or {},
            view_commands(self._state),
            given=given,
            joined_by=lambda column: approved_join_key(column, gov),
        )
        return self._with_inputs(_by_column([name], found)[name])
