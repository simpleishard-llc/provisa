# Copyright (c) 2026 Kenneth Stott
# Canary: 3e7c1a94-5b2d-4f08-9a61-d84c2e70b513
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A reader's rules on a view applying a column transform (REQ-2131, amended 2026-11-16) or calling
a code command (REQ-2249): both are stored views, read only from their stored tables.

The view is built once and stored, never recomputed per reader, and no transform is called on a
read. So:

* The build keeps, beside the view's columns, every input column a role's row rule on one of the
  view's input tables reads (:func:`with_rule_inputs`), each under a name of its own
  (:func:`rule_input`). Those are columns of the stored table only: the view's registered columns
  are its definition's, so no reader, statement or catalog is offered them.
* A read (:func:`reader_rows`) filters the stored rows with the reader's row rule on each input,
  read over those kept columns, and masks each output whose lineage (:func:`output_lineage`)
  includes a column masked for the reader, with that column's mask. A reader with no row rule on
  an input and no mask on a column an output derives from reads the stored rows as they are.
* A code command's rows are computed from the whole of each table it is given, so each of its
  outputs derives from every column of those tables, and its rows carry no input row's values. A
  reader's rule on such a table is held through that table's registered relationship to the view
  (an EXISTS over the table under the rule, :func:`view_keys`), and an output that is the table's
  relationship key derives from that key column only (amended b0823d303a; REQ-2249: rules apply at
  each hop). A rule on a given table with no relationship to the view is refused by name.
* The kept columns a read filters over are those the stored table holds as built
  (:func:`stored_rule_inputs`), never those the rules name now: a row rule changed since the build
  is refused by name (:class:`ViewAwaitsRuleRebuild`) until the build that follows the change has
  published (:func:`rebuild_for_rules`), never read under the rules before it nor failed by the
  engine.
"""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from provisa.compiler.sql_types import key_list
from provisa.compiler.view_expand import parsed_view, view_of
from provisa.core.read_refusal import ReadRefused

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.mv.bitemporal import AsOf, BitemporalSpec
    from provisa.mv.models import MVDefinition

#: Where a kept input column is stored: the input's alias in the definition, then the column.
_RULE_INPUT = "__rule_input_{alias}__{column}"
RULE_INPUT_PREFIX = "__rule_input_"

#: An output's lineage: the (table id, column name as the definition reads it) it derives from.
Lineage = frozenset[tuple[int, str]]
#: A relation's outputs in order, each its name and lineage; two may have one name.
Outputs = list[tuple[str, Lineage]]


def rule_input(alias: str, column: str) -> str:
    """The stored table's name for input ``column`` of the input read as ``alias``."""
    return _RULE_INPUT.format(alias=alias, column=column)


class RowRuleUnheld(PermissionError):
    """A row rule on an input of a bitemporal view that no output of its kept history holds the
    column of: the history cannot be read under it (REQ-2131, amended 2026-12-13). Raised under
    the approval hook's filter, it is the hook's filter that cannot be applied to the stored rows
    the view is read from (REQ-203)."""


class ViewAwaitsRuleRebuild(ReadRefused):
    """A stored view read by a role whose row rule on one of its inputs reads an input column its
    stored rows do not hold yet: the rule changed since the view was built, and the build that
    follows the change has not published (REQ-2131)."""

    code = "data.view_awaits_rule_rebuild"

    def __init__(self, view: str) -> None:
        super().__init__(
            f"the view {view!r} is being built again for a change to the row rules on its "
            "inputs; this role can read it once that build has published"
        )
        self.params = {"view": view}


def _top_scope(node: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``node`` of a row rule is read against the rule's own table, not a subquery's."""
    return node.find_ancestor(exp.Query) is None


def rule_columns(rule: exp.Expr) -> set[str]:  # pyright: ignore[reportPrivateImportUsage]
    """The columns of its table a row rule reads: those outside any subquery of the rule."""
    return {c.name for c in rule.find_all(exp.Column) if _top_scope(c)}


def _projection(select: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether each row of ``select`` is one row of its inputs: a stored row then carries the
    input values a row rule reads. An aggregate, a DISTINCT or a set operation folds input rows
    together, so no input value belongs to its output row."""
    if not isinstance(select, exp.Select):
        return False
    if select.args.get("group") or select.args.get("having") or select.args.get("distinct"):
        return False
    return not any(e.find(exp.AggFunc) for e in select.expressions)


def _relations(select: exp.Select) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    origin = select.args.get("from_")
    found = [origin.this] if origin is not None else []
    return found + [j.this for j in select.args.get("joins") or []]


def rule_inputs(definition: str, table_map: Mapping[str, int]) -> list[tuple[str, int]]:
    """(alias, table id) of each registered table the definition's rows are rows of: a table its
    own FROM or a join reads, when it is a projection (:func:`_projection`). A table read anywhere
    else -- inside a derived table, a subquery, another view -- is none of these."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415

    select = parsed_view(definition)
    if not _projection(select):
        return []
    assert isinstance(select, exp.Select)  # _projection admits only a SELECT
    found: list[tuple[str, int]] = []
    for relation in _relations(select):
        if not isinstance(relation, exp.Table):
            continue
        table_id = table_id_of(relation, table_map)
        if table_id is not None:
            found.append((relation.alias_or_name, table_id))
    return found


def roles_rules(state: Any) -> Callable[[int], list[exp.Expr]]:  # pyright: ignore[reportPrivateImportUsage]
    """Every role's row rule on a table, by its id: what a build keeps the inputs of.

    Read from the generation's stored rule rows (``role_build_inputs``), which name every role's
    rules model-wide, so no role's surface is built to collect them (REQ-1914). A stored role's
    rule on a table is its table rule (compiler.rls.build_rls_context); a meta-role's folds in a
    member's domain rule where the member has none on the table (security.meta_role._rls); every
    role holds a signals table to the reading org (compiler.rls.org_scoped_signals)."""
    from provisa.compiler.rls import (  # noqa: PLC0415
        ORG_SCOPED_SIGNALS_RULE,
        SIGNALS_SOURCE,
        build_rls_context,
    )

    inputs = state.role_build_inputs
    rows = inputs["rls_rules"]
    tables = {t["id"]: t for t in inputs["tables"]}
    contexts = [
        build_rls_context(rows, role_id) for role_id in sorted({r["role_id"] for r in rows})
    ]

    def of(table_id: int) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
        table = tables[table_id]
        domain = table.get("domain_id") or ""
        found = [ctx.rules[table_id] for ctx in contexts if table_id in ctx.rules]
        found += [ctx.domain_rules[domain] for ctx in contexts if domain in ctx.domain_rules]
        if table["source_id"] == SIGNALS_SOURCE:
            found.append(ORG_SCOPED_SIGNALS_RULE)
        # REQ-2281 (amended 2026-12-23): a hub's rows are read without the names of a source the
        # reader does not read, which their own source tells.
        found += [i.keeps() for i in state.entity_held_inputs if i.names and i.table_id == table_id]
        return found

    return of


def kept_inputs(
    definition: str,
    table_map: Mapping[str, int],
    rules_of: Callable[[int], Iterable[exp.Expr]],  # pyright: ignore[reportPrivateImportUsage]
) -> list[tuple[str, int, str]]:
    """(alias, table id, column) of each input column the build keeps: those any role's row rule
    on an input of the definition reads."""
    kept: list[tuple[str, int, str]] = []
    for alias, table_id in rule_inputs(definition, table_map):
        columns: set[str] = set()
        for rule in rules_of(table_id):
            columns |= rule_columns(rule)
        kept += [(alias, table_id, column) for column in sorted(columns)]
    return kept


def with_rule_inputs(definition: str, kept: Collection[tuple[str, int, str]]) -> str:
    """``definition`` with each of the ``kept`` input columns added to its select list under its
    :func:`rule_input` name: the statement a build lands."""
    if not kept:
        return definition
    select = parsed_view(definition)
    assert isinstance(select, exp.Select)  # kept only for a projection (rule_inputs)
    for alias, _, column in kept:
        select = select.select(
            exp.alias_(
                exp.column(column, table=alias, quoted=True), rule_input(alias, column), quoted=True
            ),
            copy=False,
        )
    # Function names as written: a column transform is matched by its registered name.
    return select.sql(dialect="postgres", normalize_functions=False)


# --- lineage --------------------------------------------------------------------------------------


def _same_name(one: str, other: str) -> bool:
    """Whether a store may take the two for one name: equal ignoring letter case."""
    return one.casefold() == other.casefold()


class _Scope:
    """What each name a SELECT reads from stands for: a registered table (its id) or a derived
    relation (its outputs), and how it is joined."""

    def __init__(self) -> None:
        self.tables: dict[str, int] = {}
        self.derived: dict[str, Outputs] = {}
        self.joins: dict[str, exp.Join | None] = {}

    def names(self) -> list[str]:
        """The names read from, in the order the SELECT reads them."""
        return [name for name in self.joins if name in self.tables or name in self.derived]

    def shares(self, holder: str, column: str) -> bool:
        """Whether a star gives ``column`` of ``holder`` as one with the column of that name of
        the relations before it: its join is on the columns named (USING) or all (NATURAL)."""
        join = self.joins[holder]
        if join is None:
            return False
        if (join.args.get("method") or "").upper() == "NATURAL":
            return True
        return any(_same_name(key.name, column) for key in join.args.get("using") or [])


class _Lineage:
    def __init__(
        self,
        table_map: Mapping[str, int],
        columns_of: Callable[[int], list[str]],
        views: Mapping[str, str],
        transforms: Mapping[str, dict],
        commands: Mapping[str, dict],
    ) -> None:
        from provisa.mv.view_read import view_names  # noqa: PLC0415

        self.table_map = table_map
        self.columns_of = columns_of
        self.views = views
        # A semantic definition names a view by its domain as well as by its schema.
        self.view_names = view_names(views, table_map)
        self.transforms = {name.lower(): command for name, command in transforms.items()}
        self.commands = {name.lower(): command for name, command in commands.items()}

    def of_query(
        self,
        query: exp.Expr,
        ctes: Mapping[str, Outputs],  # pyright: ignore[reportPrivateImportUsage]
    ) -> Outputs:
        if isinstance(query, exp.Subquery):
            return self.of_query(query.this, ctes)
        if isinstance(query, exp.SetOperation):
            left = self.of_query(query.left, ctes)
            right = [lineage for _, lineage in self.of_query(query.right, ctes)]
            return [
                (name, lineage | (right[i] if i < len(right) else frozenset()))
                for i, (name, lineage) in enumerate(left)
            ]
        if not isinstance(query, exp.Select):
            return []
        scope, local = self.scope_of(query, ctes)
        return [output for item in query.expressions for output in self._item(item, scope, local)]

    def scope_of(
        self, select: exp.Select, ctes: Mapping[str, Outputs]
    ) -> tuple[_Scope, dict[str, Outputs]]:
        """What each name ``select`` reads from stands for, and the common table expressions it
        may read, its own among them."""
        local = dict(ctes)
        with_ = select.args.get("with_")
        for cte in with_.expressions if with_ is not None else []:
            local[cte.alias_or_name] = self.of_query(cte.this, local)
        return self._scope(select, local), local

    def _of_view(self, view: str) -> Outputs:
        """The lineage of each output of ``view``, read by the definition: what its own body
        computes it from, and the column of the view's registered table it is, whose mask and
        visibility for the reader hold on it as an input's do."""
        outputs = self.of_query(parsed_view(self.views[view]), {})
        from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415

        table_id = view_table_id(view, self.table_map)
        if table_id is None:
            return outputs
        return [(name, lineage | {(table_id, name)}) for name, lineage in outputs]

    def _scope(self, select: exp.Select, ctes: Mapping[str, Outputs]) -> _Scope:
        from provisa.compiler.naming import table_id_of  # noqa: PLC0415

        scope = _Scope()
        for relation in _relations(select):
            alias = relation.alias_or_name
            scope.joins[alias] = relation.parent if isinstance(relation.parent, exp.Join) else None
            if isinstance(relation, exp.Table):
                if (command := _command_of(relation, self.commands)) is not None:
                    scope.derived[alias] = self._command(relation, command)
                elif not relation.db and relation.name in ctes:
                    scope.derived[alias] = ctes[relation.name]
                elif (view := view_of(relation, self.views, self.view_names)) is not None:
                    scope.derived[alias] = self._of_view(view)
                elif (table_id := table_id_of(relation, self.table_map)) is not None:
                    scope.tables[alias] = table_id
            elif isinstance(relation, exp.Subquery):
                scope.derived[alias] = self.of_query(relation.this, ctes)
        return scope

    def _command(self, call: exp.Table, command: dict) -> Outputs:
        """REQ-2249: a code command's rows are computed from the whole of each table it is
        given, so each of its output columns derives from every column of those tables."""
        from provisa.compiler.naming import table_id_of  # noqa: PLC0415
        from provisa.compiler.sql_validator import command_table_arguments  # noqa: PLC0415

        inputs: set[tuple[int, str]] = set()
        for table in command_table_arguments(call, command):
            if (view := view_of(table, self.views, self.view_names)) is not None:
                for _, lineage in self._of_view(view):
                    inputs |= lineage
            elif (table_id := table_id_of(table, self.table_map)) is not None:
                inputs |= {(table_id, column) for column in self.columns_of(table_id)}
        return [(c["name"], frozenset(inputs)) for c in command.get("output_columns") or []]

    def of_column(self, column: exp.Column, scope: _Scope) -> Lineage:
        holders = [column.table] if column.table else scope.names()
        found: set[tuple[int, str]] = set()
        for holder in holders:
            if holder in scope.tables:
                table_id = scope.tables[holder]
                if column.table or len(holders) == 1 or column.name in self.columns_of(table_id):
                    found.add((table_id, column.name))
            elif holder in scope.derived:
                for name, lineage in scope.derived[holder]:
                    if name == column.name:
                        found |= lineage
        return frozenset(found)

    def _expression(
        self,
        node: exp.Expr,
        scope: _Scope,
        ctes: Mapping[str, Outputs],  # pyright: ignore[reportPrivateImportUsage]
    ) -> Lineage:
        found: set[tuple[int, str]] = set()
        for column in node.find_all(exp.Column):
            if column.find_ancestor(exp.Select) is node.find_ancestor(exp.Select):
                found |= self.of_column(column, scope)
        for nested in node.find_all(exp.Subquery):
            for _, lineage in self.of_query(nested.this, ctes):
                found |= lineage
        return frozenset(found)

    def _item(
        self,
        item: exp.Expr,
        scope: _Scope,
        ctes: Mapping[str, Outputs],  # pyright: ignore[reportPrivateImportUsage]
    ) -> Outputs:
        if isinstance(item, exp.Anonymous) and item.name.lower() in self.transforms:
            # REQ-2131: a transform's call stands for its output columns, each computed from all
            # of its inputs.
            inputs = self._expression(item, scope, ctes)
            command = self.transforms[item.name.lower()]
            return [(c["name"], inputs) for c in command["output_columns"]]
        star = item if isinstance(item, exp.Star) else None
        if isinstance(item, exp.Column) and isinstance(item.this, exp.Star):
            star = item
        if star is not None:
            holders = [item.table] if isinstance(item, exp.Column) else scope.names()
            out: Outputs = []
            for holder in holders:
                if holder in scope.tables:
                    table_id = scope.tables[holder]
                    held = [(c, frozenset({(table_id, c)})) for c in self.columns_of(table_id)]
                else:
                    held = scope.derived.get(holder, [])
                for name, lineage in held:
                    before = [i for i, (other, _) in enumerate(out) if _same_name(other, name)]
                    if star is item and before and scope.shares(holder, name):
                        out[before[0]] = (out[before[0]][0], out[before[0]][1] | lineage)
                    else:
                        out.append((name, lineage))
            return out
        return [(item.alias_or_name, self._expression(item, scope, ctes))]


def _command_of(relation: exp.Table, commands: Mapping[str, dict]) -> dict | None:
    """The code command ``relation`` calls (REQ-2249), by ``commands``' lower-cased names."""
    target = relation.this
    if relation.db or not isinstance(target, exp.Anonymous):
        return None
    return commands.get(target.name.lower())


def output_lineage(
    definition: str,
    table_map: Mapping[str, int],
    columns_of: Callable[[int], list[str]],
    views: Mapping[str, str],
    transforms: Mapping[str, dict],
    commands: Mapping[str, dict],
) -> dict[str, Lineage]:
    """Each output column of ``definition`` with the registered columns it is computed from,
    through derived tables, common table expressions and the other ``views`` it reads; a column
    transform's outputs each from all of its inputs (REQ-2131); a code command's each from every
    column of the tables it is given (REQ-2249)."""
    lineage = _Lineage(table_map, columns_of, views, transforms, commands)
    found: dict[str, Lineage] = {}
    for name, derived_from in lineage.of_query(parsed_view(definition), {}):
        found[name] = found.get(name, frozenset()) | derived_from
    return found


def tables_read(
    definition: str,
    table_map: Mapping[str, int],
    views: Mapping[str, str],
    commands: Mapping[str, dict],
    owned: Collection[str] = (),
) -> set[int]:
    """Every registered table ``definition`` reads, anywhere in it, through the other ``views``
    it reads (each view's own table among them: its rules hold on its rows) and as the tables a
    code command it calls is given (REQ-2249). A view among ``owned`` is its own table alone: what
    it reads is the system's (REQ-2282). A CTE is none of them, whatever it is named."""
    from provisa.compiler.cte_utils import physical_tables  # noqa: PLC0415
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.sql_validator import command_table_arguments  # noqa: PLC0415

    from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415
    from provisa.mv.view_read import view_names  # noqa: PLC0415

    lowered = {name.lower(): command for name, command in commands.items()}
    names = view_names(views, table_map)
    found: set[int] = set()
    pending, seen = [definition], set()
    while pending:
        tables = physical_tables(parsed_view(pending.pop()))
        while tables:
            table = tables.pop()
            if (command := _command_of(table, lowered)) is not None:
                tables += command_table_arguments(table, command)
            elif (view := view_of(table, views, names)) is not None:
                if view not in seen:
                    seen.add(view)
                    if view not in owned:
                        pending.append(views[view])
                    if (own := view_table_id(view, table_map)) is not None:
                        found.add(own)
            elif (table_id := table_id_of(table, table_map)) is not None:
                found.add(table_id)
    return found


def stored_beside(
    definition: str,
    table_id: int,
    column: str,
    gov: "GovernanceContext",
    views: Mapping[str, str],
    commands: Mapping[str, dict],
) -> str | None:
    """The output of ``definition`` that holds, in each stored row, ``column`` of the very row of
    table ``table_id`` the rest of the stored row was made from; None when none is known to. It is
    the column as it is, read from that table where the definition reads the table once, each of
    its rows being one row of it (:func:`rule_inputs`): an output of the column's name is not it
    when it is computed, or is another relation's, or another row's (a second read of the table, a
    window)."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.stage2 import registered_name  # noqa: PLC0415

    rows_of = [a for a, tid in rule_inputs(definition, gov.table_map) if tid == table_id]
    select = parsed_view(definition)
    if len(rows_of) != 1 or any(select.find_all(exp.Window)):
        return None
    relations = _relations(select) if isinstance(select, exp.Select) else []
    for table in select.find_all(exp.Table):
        own = any(table is r for r in relations) and table_id_of(table, gov.table_map) == table_id
        read = exp.select("*").from_(table.copy()).sql(dialect="postgres")
        if not own and table_id in tables_read(read, gov.table_map, views, commands):
            return None
    if len(relations) == 1 and isinstance(select.expressions[0], exp.Star):
        return column if len(select.expressions) == 1 else None
    found: list[str] = []
    for item in select.expressions:
        held = item.unalias()
        if (
            isinstance(held, exp.Column)
            and (held.table == rows_of[0] or (not held.table and len(relations) == 1))
            and registered_name(gov, table_id, held.name) == column
        ):
            found.append(item.alias_or_name)
    said = [item.alias_or_name for item in select.expressions]
    return next((name for name in found if said.count(name) == 1), None)


@dataclass(frozen=True)
class _Grouped:
    """A definition that groups the rows of one registered table read directly (REQ-2131, amended
    2026-12-24). ``held``: each group key, a column of the table, with the outputs that are it
    unchanged. Every key has one: rows told apart by a key no reader is shown would tell of it."""

    alias: str
    table_id: int
    held: Mapping[str, tuple[str, ...]]

    @property
    def kept_as(self) -> dict[str, str]:
        """The output each group key is read as."""
        return {column: outputs[0] for column, outputs in self.held.items()}

    def holds(self, rule: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
        """Whether ``rule`` reads group keys the definition outputs and nothing else, so it keeps
        or drops whole groups. A subquery reads another relation, and may read a column of this
        one that :func:`rule_columns` does not tell."""
        return rule.find(exp.Query) is None and rule_columns(rule) <= self.held.keys()

    def keyed(self, key: Collection[str]) -> bool:
        """Whether a history keyed on the outputs ``key`` is keyed on the group's keys, whole: one
        keyed on fewer holds another group's row as the next version of this one's."""
        outputs = {name for names in self.held.values() for name in names}
        return set(key) <= outputs and all(set(names) & set(key) for names in self.held.values())


#: All a grouped definition may be written with: group keys, and COUNT and SUM of plain expressions
#: over the table's columns. A call of anything else may read any table (REQ-2131, amended
#: 2026-12-22), so a form not listed is refused, whatever it is.
_GROUPED_FORMS = frozenset(
    {
        exp.Select, exp.From, exp.Table, exp.TableAlias, exp.Identifier, exp.Where, exp.Group,
        exp.Order, exp.Ordered, exp.Alias, exp.Column, exp.Star, exp.Literal, exp.Boolean, exp.Null,
        exp.Count, exp.Sum, exp.ConcatWs, exp.Case, exp.If, exp.Neg, exp.Paren,
        exp.And, exp.Or, exp.Not, exp.Is, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE,
        exp.Cast, exp.DataType, exp.DataTypeParam,
    }
)  # fmt: skip
#: The types a grouped definition may cast to: PostgreSQL's own, whose casts call no one's function.
_CASTS = frozenset(
    {
        exp.DataType.Type.VARCHAR, exp.DataType.Type.TEXT, exp.DataType.Type.SMALLINT,
        exp.DataType.Type.INT, exp.DataType.Type.BIGINT, exp.DataType.Type.DECIMAL,
        exp.DataType.Type.DATE, exp.DataType.Type.TIMESTAMP,
    }
)  # fmt: skip
#: The types two equal values of which are one value, so a group's key is that of each of its rows.
#: Not among them: an interval ('1 month' is '30 days'), a float (0.0 is -0.0), a numeric (1.0 is
#: 1.00) and a padded character.
_IDENTICAL = frozenset({"smallint", "integer", "bigint", "boolean", "date", "timestamp", "uuid"})
_TEXTS = frozenset({"varchar", "character varying", "text"})
#: The sources whose text compares by its bytes: MySQL's and SQL Server's take 'East' for 'east'.
_TEXT_BY_BYTES = frozenset({"postgresql"})


def _only(node: exp.Expr, *parts: str) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``node`` says nothing but ``parts``."""
    return all(name in parts for name, value in node.args.items() if value)


def _grouped(definition: str, gov: "GovernanceContext") -> _Grouped | None:
    """:class:`_Grouped` of ``definition``: one SELECT over one registered table, written with
    :data:`_GROUPED_FORMS` alone and grouped by plain columns it outputs, its rows neither chosen
    nor computed across groups (no HAVING, DISTINCT, LIMIT, window, ROLLUP or subquery); None for
    any other."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.stage2 import registered_name  # noqa: PLC0415

    select = parsed_view(definition)
    if not isinstance(select, exp.Select) or not _only(
        select, "expressions", "from_", "where", "group", "order"
    ):
        return None
    group, origin = select.args.get("group"), select.args.get("from_")
    if group is None or origin is None or not _only(group, "expressions"):
        return None
    table = origin.this
    if not isinstance(table, exp.Table) or not _only(table, "this", "db", "catalog", "alias"):
        return None
    alias = table.args.get("alias")
    if alias is not None and not _only(alias, "this"):  # its column list renames the table's
        return None
    if any(
        type(node) not in _GROUPED_FORMS
        or (isinstance(node, exp.Select) and node is not select)
        or (isinstance(node, exp.DataType) and node.this not in _CASTS)
        for node in select.walk()
    ):
        return None
    table_id = table_id_of(table, gov.table_map)
    if table_id is None:
        return None
    registered = {name for name, _ in gov.all_columns[table_id]}

    def read_as(node: exp.Expr) -> str | None:  # pyright: ignore[reportPrivateImportUsage]
        """The table's column ``node`` is, as it is."""
        if not isinstance(node, exp.Column) or node.table not in ("", table.alias_or_name):
            return None
        name = registered_name(gov, table_id, node.name)
        return name if name in registered else None

    # A column that is none of the table's is a whole row of it, or nothing it is known to hold.
    if any(read_as(column) is None for column in select.find_all(exp.Column)):
        return None
    if any(not isinstance(item, (exp.Alias, exp.Column)) for item in select.expressions):
        return None  # a store names it by its text
    keys = [read_as(key) for key in group.expressions]
    said = [item.alias_or_name for item in select.expressions]
    held: dict[str, tuple[str, ...]] = {}
    for key in keys:
        if key is None:
            return None
        outputs = tuple(
            item.alias_or_name
            for item in select.expressions
            if read_as(item.unalias()) == key and said.count(item.alias_or_name) == 1
        )
        if not outputs:
            return None
        held[key] = outputs
    return _Grouped(table.alias_or_name, table_id, held)


def _merged_keys(grouped: _Grouped, state: Any) -> list[str]:
    """The group keys two unequal values of which may be one group's (:data:`_IDENTICAL`): the row
    rule sees one value of a group, and would keep or drop the rows of the other by it. Judged by
    every type the model holds of the column: its own, and the source's where recorded."""
    from provisa.core.ir_types import to_ir  # noqa: PLC0415

    [table] = [t for t in state.role_build_inputs["tables"] if t["id"] == grouped.table_id]
    by_bytes = state.source_types[table["source_id"]] in _TEXT_BY_BYTES
    columns = {c["column_name"]: c for c in table["columns"]}

    def identical(spelling: str) -> bool:
        if to_ir(spelling) in _IDENTICAL:
            return True
        return by_bytes and spelling.split("(")[0].strip().lower() in _TEXTS

    merged: list[str] = []
    for name in sorted(grouped.held):
        column = columns[name]
        types = [column["data_type"], column.get("listed_type"), column.get("native_type")]
        if column.get("subtype") or not all(identical(t) for t in types if t is not None):
            merged.append(name)
    return merged


def _refuse_one_name(view: str, outputs: Outputs) -> None:
    """Refuse a history two outputs of which are one name ignoring letter case: a store that tells
    no case apart keeps the second under a name of its own, so a rule or a mask read over the name
    of one may be read over the other's values."""
    said: dict[str, str] = {}
    for name, _ in outputs:
        if name in ("", "*"):  # an expression given no name; a store names it by its text
            continue
        other = said.get(name.casefold())
        if other is not None:
            raise RowRuleUnheld(
                f"[V003] View {view!r} outputs {other!r} and {name!r}, one name to a store that "
                "tells no letter case apart: this role's rules cannot be applied to its stored rows"
            )
        said[name.casefold()] = name


def _refuse_untraced(
    view: str, definition: str, transforms: Mapping[str, dict], commands: Mapping[str, dict]
) -> None:
    """Refuse a history whose definition calls a function that is neither registered nor
    PostgreSQL's own, or one of those that runs SQL it is given: it may read any table, whose rules
    would not be applied (REQ-2131, amended 2026-12-22)."""
    from provisa.pgcatalog_core.pg17 import FUNCTION_RETURNS  # noqa: PLC0415
    from provisa.transpiler.server_functions import (  # noqa: PLC0415
        refused_in_a_governed_statement,
    )

    registered = {name.lower() for name in (*transforms, *commands)}
    for call in parsed_view(definition).find_all(exp.Anonymous):
        name, parent = call.name.lower(), call.parent
        schema = parent.this.name.lower() if isinstance(parent, exp.Dot) else "pg_catalog"
        own = (
            schema == "pg_catalog"
            and name in FUNCTION_RETURNS
            and refused_in_a_governed_statement(name, True) is None
        )
        if not own and name not in registered:
            raise RowRuleUnheld(
                f"[V003] View {view!r} calls {call.name!r}, whose reads cannot be told: this "
                "role's rules on them cannot be applied to its stored rows"
            )


def _refuse_hidden_keys(
    view: str, definition: str, lineage: "_Lineage", gov: "GovernanceContext"
) -> None:
    """Refuse a history that groups by a column masked for the reader and does not output it: its
    rows are one per hidden value, which a masked output would hide and nothing here does."""
    from provisa.compiler.stage2 import registered_name  # noqa: PLC0415

    select = parsed_view(definition)
    group = select.args.get("group") if isinstance(select, exp.Select) else None
    if group is None:
        return
    assert isinstance(select, exp.Select)  # only a SELECT has a GROUP BY
    scope, _ = lineage.scope_of(select, {})
    said = [item.unalias() for item in select.expressions]
    output = {lineage.of_column(item, scope) for item in said if isinstance(item, exp.Column)}
    for key in group.find_all(exp.Column):
        if key.parent is not group and any(key.parent == item for item in said):
            continue  # an expression of it is the key, and the output
        read = lineage.of_column(key, scope)
        masked = any((tid, registered_name(gov, tid, c)) in gov.masking_rules for tid, c in read)
        if read not in output and masked:
            raise PermissionError(
                f"[V003] View {view!r} groups by input {key.name!r}, which this role reads "
                "masked, and does not output it: its stored rows would tell its values apart"
            )


#: What a region's record says of a log every version of which is of the view's definition
#: (``mv_build_state.log_since``); otherwise the time of the first version that is.
LOG_WHOLE = "whole"


def refuse_earlier_definition(
    view: str, spec: "BitemporalSpec", at: "AsOf | None", since: str | None
) -> None:
    """Refuse a narrowed reader's read of the history of ``view`` at a time ``at`` which may answer
    versions recorded under an earlier definition: the reader's rules are read over the columns of
    the definition of now, which those rows do not hold. ``since``: when the first build of the
    definition of now was recorded (:data:`LOG_WHOLE`: every version is of it; None: not known).

    The state of the log at ``since`` and after is the present definition's, so a read of that
    state is answered: the current one, one as recorded since, and one on a valid time that is part
    of the key, which chooses among its keys. A range answers versions replaced since, and a
    recorded time that is the source's says nothing of when a version was built."""
    if at is None or since == LOG_WHOLE:
        return
    began = None if since is None else datetime.fromisoformat(since)

    def recorded_since(instant: "datetime | None") -> bool:
        return instant is None or (began is not None and instant >= began)

    by_append = spec.valid_column is None  # it travels on when each version was recorded
    # Valid time in the key: the latest recorded version of each key is the state's, whichever of
    # its keys the point chooses.
    travels = (
        recorded_since(at.start)
        if by_append
        else at.start is None or (spec.valid_column in spec.key and not at.is_range)
    )
    if travels and (
        at.recorded is None or (spec.source_column is None and recorded_since(at.recorded))
    ):
        return
    readable = (
        "as it is now"
        if began is None or not (by_append or spec.source_column is None)
        else f"as recorded from {began.isoformat()} on"
    )
    raise RowRuleUnheld(
        f"[V003] The history of view {view!r} holds versions of an earlier definition of it, "
        f"which this role's rules cannot be applied to: this role can read it {readable}"
    )


@dataclass(frozen=True)
class _Named:
    """How stored rows made from rows of an entity's hub are read without the names of a source the
    reader does not read (REQ-2281, amended 2026-12-23). ``sources``: the stored columns holding
    each hub row's source; ``chosen``: whether the definition chooses its rows by a name, so the
    rows of a withheld one are withheld, as its absence, or presence, would tell the name."""

    sources: tuple[str, ...]
    chosen: bool


def _named_rows(
    definition: str,
    table_id: int,
    gov: "GovernanceContext",
    views: Mapping[str, str],
    commands: Mapping[str, dict],
    history: bool,
) -> _Named | None:
    """:class:`_Named` of the hub ``table_id``; None where the stored rows cannot tell whose name
    each value of theirs is: they fold its rows together, or are computed from another's."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.stage2 import registered_name  # noqa: PLC0415
    from provisa.entities.governance import NAME_FIELDS, NAMED_BY  # noqa: PLC0415

    aliases = [a for a, tid in rule_inputs(definition, gov.table_map) if tid == table_id]
    select = parsed_view(definition)
    if not aliases or not isinstance(select, exp.Select):
        return None
    relations = _relations(select)
    for table in select.find_all(exp.Table):
        own = any(table is r for r in relations) and table_id_of(table, gov.table_map) == table_id
        read = exp.select("*").from_(table.copy()).sql(dialect="postgres")
        if not own and table_id in tables_read(read, gov.table_map, views, commands):
            return None
    chosen = bool(select.args.get("limit") or select.args.get("offset")) or any(
        j.args.get("using") or (j.args.get("method") or "").upper() == "NATURAL"
        for j in select.args.get("joins") or []
    )
    projected = {id(c) for item in select.expressions for c in item.find_all(exp.Column)}
    for column in select.find_all(exp.Column):
        whole_row = not column.table and column.name in aliases
        if not whole_row and (
            (column.table and column.table not in aliases)
            or registered_name(gov, table_id, column.name) not in NAME_FIELDS
        ):
            continue
        if column.find_ancestor(exp.Window) is not None:
            return None
        if (
            whole_row
            or id(column) not in projected
            or column.find_ancestor(exp.Select) is not select
        ):
            chosen = True
    if not history:
        return _Named(tuple(rule_input(a, NAMED_BY) for a in aliases), chosen)
    beside = stored_beside(definition, table_id, NAMED_BY, gov, views, commands)
    return None if beside is None else _Named((beside,), chosen)


# --- the read -------------------------------------------------------------------------------------


def _reader_filter(
    rule: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    alias: str,
    table_id: int,
    held: str,
    gov: "GovernanceContext",
    kept_as: Mapping[str, str] | None = None,
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """The reader's row ``rule`` on the input read as ``alias``, read over the stored table
    (under ``held``)'s kept columns of it: each the kept input column (:func:`rule_input`), or
    the stored column ``kept_as`` names for it."""
    from provisa.compiler.rls import cast_session_terms, refuse_unresolved_tables  # noqa: PLC0415

    refuse_unresolved_tables(rule)  # REQ-039: a table it names no one registered table by
    pred = rule.copy()
    cast_session_terms(pred, {name: dtype for name, dtype in gov.all_columns.get(table_id, [])})
    for column in list(pred.find_all(exp.Column)):
        if _top_scope(column):
            stored = rule_input(alias, column.name) if kept_as is None else kept_as[column.name]
            column.replace(exp.column(stored, table=held, quoted=True))
    return pred


def command_inputs(
    definition: str, table_map: Mapping[str, int], commands: Mapping[str, dict]
) -> dict[int, str]:
    """Each registered table a code command the definition calls is given (REQ-2249), by its id,
    with the name the definition gives it."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.sql_validator import command_table_arguments  # noqa: PLC0415

    lowered = {name.lower(): command for name, command in commands.items()}
    found: dict[int, str] = {}
    for call in parsed_view(definition).find_all(exp.Table):
        command = _command_of(call, lowered)
        if command is None:
            continue
        for table in command_table_arguments(call, command):
            table_id = table_id_of(table, table_map)
            if table_id is not None:
                found.setdefault(table_id, table.sql(dialect="postgres"))
    return found


def view_keys(
    view_table_id: int, given: Mapping[int, str], relationships: Iterable[dict]
) -> dict[int, tuple[str, str, str]]:
    """(name, its key column, the view's column) of each table in ``given`` that a registered
    relationship joins to the view on one column each, in either direction, or that is an end of
    a junction through the view on one column each (a code resolver set's one relationship,
    REQ-2249: each end joins the view on its key and the junction's column for it)."""
    found: dict[int, tuple[str, str, str]] = {}
    for rel in relationships:
        if rel.get("target_function_name"):
            continue
        if rel.get("via_table_id") is not None:
            if rel["via_table_id"] != view_table_id or rel.get("via_type_column"):
                continue
            for table_id, key, column in (
                (rel["source_table_id"], rel["source_column"], rel["via_source_column"]),
                (rel["target_table_id"], rel["target_column"], rel["via_target_column"]),
            ):
                keys, columns = key_list(key), key_list(column)
                if table_id in given and len(keys) == 1 and len(columns) == 1:
                    found.setdefault(table_id, (given[table_id], keys[0], columns[0]))
            continue
        ends = (rel["source_table_id"], rel["target_table_id"])
        if ends[1] == view_table_id and ends[0] in given:
            table_id, key, column = ends[0], rel["source_column"], rel["target_column"]
        elif ends[0] == view_table_id and ends[1] in given:
            table_id, key, column = ends[1], rel["target_column"], rel["source_column"]
        else:
            continue
        found.setdefault(table_id, (given[table_id], key, column))
    return found


def _related_filter(
    rule: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    name: str,
    table_id: int,
    input_column: str,
    view_column: str,
    held: str,
    gov: "GovernanceContext",
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """EXISTS a row of the table ``name`` under the reader's ``rule`` whose ``input_column`` is
    the stored row's ``view_column``: the reader's rule on that input, held through its
    relationship to the view."""
    from provisa.compiler.rls import cast_session_terms, refuse_unresolved_tables  # noqa: PLC0415

    refuse_unresolved_tables(rule)  # REQ-039: a table it names no one registered table by
    inner = f"__rule_{table_id}"
    pred = rule.copy()
    cast_session_terms(pred, {n: dtype for n, dtype in gov.all_columns.get(table_id, [])})
    for column in list(pred.find_all(exp.Column)):
        if _top_scope(column):
            column.replace(exp.column(column.name, table=inner, quoted=True))
    joined = exp.EQ(
        this=exp.column(input_column, table=inner, quoted=True),
        expression=exp.column(view_column, table=held, quoted=True),
    )
    read = (
        exp.select(exp.Literal.number(1))
        .from_(exp.to_table(name, dialect="postgres").as_(inner))
        .where(exp.and_(joined, pred))
    )
    return exp.Exists(this=read)


def _table_name(table_id: int, gov: "GovernanceContext") -> str:
    """A name the reader's statements give table ``table_id``: its qualified one, else its bare."""
    names = sorted(n for n, tid in gov.table_map.items() if tid == table_id)
    qualified = [n for n in names if "." in n]
    return (qualified or names)[0]


def reader_rows(
    view: str,
    view_table_id: int,
    reference: exp.Table,
    definition: str,
    gov: "GovernanceContext",
    state: Any,
    views: Mapping[str, str],
    commands: Mapping[str, dict],
    stored: frozenset[str] | None,
    *,
    history: bool = False,
    key: Collection[str] = (),
    without: Collection[str] = (),
) -> exp.Select:  # pyright: ignore[reportPrivateImportUsage]
    """The reader's read of stored view ``view``'s rows, through ``reference`` (the view's
    reference in the governed statement, which optimization answers from its stored table): the
    view's own columns, its row rules applied over the kept input columns and each output computed
    from a column masked for it masked with that column's mask, one computed from a column another
    view hides from it refused, as one a base table hides is by the V-rules. A reader whose rules
    narrow none of the view's inputs reads the stored rows as they are. The kept input columns are Provisa's
    own, offered to no reader: every read names the view's columns, so a star over the view
    never reaches them, whatever the reader may see (the build that kept them is governed as the
    administrator).

    ``stored`` is the kept input columns the stored table holds as built
    (:func:`stored_rule_inputs`; None when it is not built), read only when the reader has a row
    rule on an input (:func:`filters_rows`). A rule reading a column the rules keep but the
    stored table does not hold yet is refused by name until the build that keeps it publishes
    (:class:`ViewAwaitsRuleRebuild`).

    A row rule of the reader on a table a code command is given is held through that table's
    registered relationship to the view (:func:`view_keys`). Any other row rule on a table the
    stored rows carry no input values of -- one read inside a derived table or another view, given
    to a code command with no relationship to the view, or read by a view whose rows fold its
    inputs together -- is refused naming the table: those rows cannot be filtered by it.

    ``history``: the stored rows are a bitemporal view's kept history, its business key ``key``
    (REQ-2131, amended 2026-12-13), written with no input column beside the view's own. A row rule on an input is
    read over the view's output that holds its column (:func:`stored_beside`), and refused by
    name where no output does; ``stored`` is not read. A history that groups one table read
    directly (:func:`_grouped`; amended 2026-12-24) is filtered by a rule that reads only group
    keys, since such a rule keeps or drops whole groups, where the history is keyed on those keys
    and equal values of each are one value (:func:`_merged_keys`); any other is refused. One two
    outputs of which are one name ignoring letter case is refused, whatever narrows the reader.
    ``without``: the columns of the view its caller has refused the reader, left out of the read.

    REQ-2281 (amended 2026-12-23): a hub or values table the reader reads every source of whole
    (``governance.read_whole_by``) narrows nothing the stored rows fold together. To any other,
    each value computed from a hub row's name is masked by that row's source, kept beside it
    (:func:`_named_rows`), and a view folding its rows together is refused naming the hub."""
    from provisa.compiler.naming import apply_sql_name  # noqa: PLC0415
    from provisa.compiler.stage2 import registered_name, view_table_ids  # noqa: PLC0415
    from provisa.entities.governance import held_names, read_whole_by  # noqa: PLC0415
    from provisa.security.masking import MaskType, mask_expression  # noqa: PLC0415

    def columns_of(table_id: int) -> list[str]:
        return [name for name, _ in gov.all_columns.get(table_id, [])]

    transforms = getattr(state, "column_transforms", None) or {}
    reading = _Lineage(gov.table_map, columns_of, views, transforms, commands)
    if history:
        _refuse_one_name(view, reading.of_query(parsed_view(definition), {}))
    whole = read_whole_by(state, gov.role_id)
    held = reference.alias_or_name
    # A history keeps no input column beside the view's own (``history``).
    kept = [] if history else kept_inputs(definition, gov.table_map, roles_rules(state))
    kept_set = {(alias, column) for alias, _, column in kept}
    filters: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    filtered: set[int] = set()
    for alias, table_id in rule_inputs(definition, gov.table_map):
        rule = gov.rls_rules.get(table_id)
        if rule is None:
            continue
        columns = sorted(rule_columns(rule))
        if history:
            beside = {
                c: stored_beside(definition, table_id, c, gov, views, commands) for c in columns
            }
            lacking = [c for c, output in beside.items() if output is None]
            if lacking and table_id in whole:
                filtered.add(table_id)
                continue
            if lacking:
                raise RowRuleUnheld(
                    f"[V003] View {view!r} keeps no history of input {', '.join(lacking)} that "
                    f"this role's row rule on its input {alias!r} reads"
                )
            kept_as = {c: output for c, output in beside.items() if output is not None}
            filters.append(_reader_filter(rule, alias, table_id, held, gov, kept_as))
            filtered.add(table_id)
            continue
        missing = [c for c in columns if (alias, c) not in kept_set]
        if missing:
            raise PermissionError(
                f"[V003] View {view!r} is stored without input {', '.join(missing)} that this "
                f"role's row rule on its input {alias!r} reads"
            )
        if stored is None or any(rule_input(alias, c) not in stored for c in columns):
            raise ViewAwaitsRuleRebuild(view)
        filters.append(_reader_filter(rule, alias, table_id, held, gov))
        filtered.add(table_id)
    grouped = _grouped(definition, gov) if history else None
    if grouped is not None and grouped.table_id not in whole:
        rule = gov.rls_rules.get(grouped.table_id)
        if rule is not None:
            merged = _merged_keys(grouped, state)
            why = (
                "it reads more than the group keys the view's kept history holds"
                if not grouped.holds(rule)
                else "its kept history is keyed on other columns than its group keys"
                if not grouped.keyed(key)
                else f"unequal values of its group key {', '.join(merged)} may be one group's"
                if merged
                else None
            )
            if why is not None:
                raise RowRuleUnheld(
                    f"[V003] This role's row rule on table "
                    f"{_table_name(grouped.table_id, gov)!r} cannot filter view {view!r}: {why}"
                )
            filters.append(
                _reader_filter(rule, grouped.alias, grouped.table_id, held, gov, grouped.kept_as)
            )
            filtered.add(grouped.table_id)
    given = command_inputs(definition, gov.table_map, commands)
    keys = view_keys(view_table_id, given, state.relationships)
    for table_id, (name, input_column, view_column) in sorted(keys.items()):
        # REQ-2131 (amended b0823d303a), REQ-2249: a bridge's rows are filtered by the reader's
        # rule on each table its command is given, through that table's relationship to the view.
        rule = gov.rls_rules.get(table_id)
        if rule is not None:
            filters.append(
                _related_filter(rule, name, table_id, input_column, view_column, held, gov)
            )
            filtered.add(table_id)
    inputs = tables_read(definition, gov.table_map, views, commands)
    named: dict[int, _Named] = {}
    for table_id in sorted(inputs - whole):
        if not held_names(gov, table_id):
            continue
        rows = _named_rows(definition, table_id, gov, views, commands, history)
        rule = next(
            (r for (tid, _), (r, _) in gov.masking_rules.items()
             if tid == table_id and r.only_from is not None),
            None,
        )  # fmt: skip
        if rows is None or (rows.chosen and rule is None):
            raise PermissionError(
                f"[V003] This role does not read every source of table "
                f"{_table_name(table_id, gov)!r}, whose rows view {view!r} folds together: its "
                "stored rows cannot tell the names this role is shown"
            )
        if not history and (stored is None or any(s not in stored for s in rows.sources)):
            raise ViewAwaitsRuleRebuild(view)
        named[table_id] = rows
        if rows.chosen and rule is not None:
            filters += [
                exp.In(
                    this=exp.column(source, table=held, quoted=True),
                    expressions=[exp.Literal.string(ref) for ref in rule.only_from or ()],
                )
                if rule.only_from
                else exp.false()
                for source in rows.sources
            ]
    for table_id in sorted(inputs - filtered - whole):
        if table_id in gov.rls_rules:
            raise PermissionError(
                f"[V003] This role's row rule on table {_table_name(table_id, gov)!r} cannot "
                f"filter view {view!r}: "
                "its stored rows carry no values of that table's columns"
            )

    if history:
        _refuse_untraced(view, definition, transforms, commands)
        _refuse_hidden_keys(view, definition, reading, gov)
    lineage = output_lineage(definition, gov.table_map, columns_of, views, transforms, commands)
    for table_id, (_, input_column, view_column) in keys.items():
        # An output that is a given table's relationship key derives from that key column only.
        if (table_id, input_column) in lineage.get(view_column, frozenset()):
            lineage[view_column] = frozenset({(table_id, input_column)})
    read_views = set(view_table_ids(gov.table_map, views).values())

    def hidden(table_id: int, column: str) -> bool:
        """Whether a view the definition reads hides ``column`` from the reader. A base table's
        hidden column is refused by the V-rules, which read the definition down to its tables."""
        visible = gov.visible_columns.get(table_id)
        return table_id in read_views and visible is not None and column not in visible

    items: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    for physical, dtype in gov.all_columns.get(view_table_id, []):
        name = apply_sql_name(physical)
        if name in without:
            continue
        value: exp.Expr = exp.column(name, table=held, quoted=True)  # pyright: ignore[reportPrivateImportUsage]
        derived_from = lineage.get(name, lineage.get(physical, frozenset()))
        for table_id, read_as in sorted(derived_from):
            column = registered_name(gov, table_id, read_as)
            if hidden(table_id, column):
                raise PermissionError(f"[V003] Column {column!r} is not visible to this role")
            members = gov.member_reads.get(table_id)
            if members is not None and column in members.columns:
                if members.resolved(column) is None:
                    raise PermissionError(
                        f"[V003] Column {name!r} of view {view!r} is computed from a column the "
                        "members of this role read differently, row by row, which its stored rows "
                        "cannot tell apart"
                    )
            entry = gov.masking_rules.get((table_id, column))
            if entry is None:
                continue
            rule = entry[0]
            if rule.mask_type == MaskType.fake:
                raise PermissionError(
                    f"[V003] Column {name!r} of view {view!r} is computed from a column this "
                    "role reads faked, which its stored rows cannot fake"
                )
            if rule.only_from is not None:
                for source in named[table_id].sources if table_id in named else ():
                    value = mask_expression(replace(rule, source_column=source), value, dtype)
                continue
            if rule.mask_type == MaskType.by_source:
                # REQ-2281: the mask is chosen by the row's source, a column beside the masked one.
                assert rule.source_column is not None
                beside = stored_beside(
                    definition, table_id, rule.source_column, gov, views, commands
                )
                if beside is None:
                    raise PermissionError(
                        f"[V003] Column {name!r} of view {view!r} is computed from a column this "
                        f"role reads masked by column {rule.source_column!r} beside it, which the "
                        "view's stored rows do not hold"
                    )
                rule = replace(rule, source_column=beside)
            # Each mask over the last: an output computed from several masked columns is
            # masked as every one of them is.
            value = mask_expression(rule, value, dtype)
        items.append(exp.alias_(value, name, quoted=True))
    from provisa.compiler.rls import all_of  # noqa: PLC0415

    stored_table = reference.copy()
    stored_table.set("alias", exp.TableAlias(this=exp.to_identifier(held)))
    read = exp.select(*items).from_(stored_table)
    where = all_of(filters)
    return read if where is None else read.where(where)


def filters_rows(definition: str, gov: "GovernanceContext") -> bool:
    """Whether the reader has a row rule on an input whose values the stored rows of
    ``definition`` keep: the read filters over kept columns, so it reads what the stored table
    holds (:func:`stored_rule_inputs`). So does a reader served an input's rows without some of
    their names (REQ-2281)."""
    from provisa.entities.governance import held_names  # noqa: PLC0415

    return any(
        table_id in gov.rls_rules or held_names(gov, table_id)
        for _, table_id in rule_inputs(definition, gov.table_map)
    )


async def stored_rule_inputs(mv: "MVDefinition", state: Any) -> frozenset[str] | None:
    """The kept input columns ``mv``'s stored table holds, read from the table itself; None when
    it is not built. Held on ``mv`` for the build it read (its ``last_refresh_at``) under the rules
    of the model it read them for (``role_build_inputs``): a build published, or a rule changed,
    reads the table again."""
    key = (mv.last_refresh_at, id(state.role_build_inputs))
    held = mv.stored_rule_inputs
    if held is not None and held[0] == key:
        return held[1]
    from provisa.mv.refresh import _target_columns  # noqa: PLC0415

    columns = await _target_columns(state.federation_engine, mv, f"mv_rule_inputs:{mv.id}")
    if columns is None:
        return None
    kept = frozenset(c for c in columns if c.startswith(RULE_INPUT_PREFIX))
    mv.stored_rule_inputs = (key, kept)
    return kept


async def views_to_rebuild(state: Any) -> list["MVDefinition"]:
    """The stored views (REQ-2131, REQ-2249) built here whose stored tables hold other kept input
    columns than the row rules of the model now name: each must be built again. One not built yet
    is built with the rules in force by its first build.

    A view a domain owns (REQ-2282: its library tables; REQ-2281: its entity views) is never one:
    it is read under its own rules alone, so its build keeps no input column for a reader's."""
    from provisa.compiler.stage2 import context_table_map  # noqa: PLC0415
    from provisa.federation.replica_converge import builds_here  # noqa: PLC0415
    from provisa.compiler.name_binding import NameNotBound  # noqa: PLC0415
    from provisa.mv.view_inputs import model_definition  # noqa: PLC0415
    from provisa.mv.view_read import _owned_reads, _stored_reads, build_of  # noqa: PLC0415
    from provisa.pgwire._pipeline import view_commands  # noqa: PLC0415

    stored_reads = _stored_reads(state) - _owned_reads(state)
    if not stored_reads:
        return []
    table_map = context_table_map(state.view_context)
    rules_of = roles_rules(state)
    found: list["MVDefinition"] = []
    for view in sorted(stored_reads):
        mv = build_of(view, state)
        if mv is None or mv.semantic_sql is None:
            raise RuntimeError(f"stored view {view!r} has no definition registered")
        if not mv.enabled or not builds_here(mv.region):
            continue
        try:
            definition = model_definition(
                view, mv.semantic_sql, state.view_context, view_commands(state)
            )
        except NameNotBound:
            continue  # reported when the model was built: no reader is served it, nor is it built
        kept = kept_inputs(definition, table_map, rules_of)
        needed = frozenset(rule_input(alias, column) for alias, _, column in kept)
        held = await stored_rule_inputs(mv, state)
        if held is not None and held != needed:
            found.append(mv)
    return found


async def rebuild_for_rules(state: Any) -> list[str]:
    """Start a build of each stored view whose kept input columns a change to the row rules
    changed (:func:`views_to_rebuild`), each on a background worker; the ids of those started.
    Until a build publishes, a reader whose rule reads a column it adds is refused by name
    (:class:`ViewAwaitsRuleRebuild`)."""
    from provisa.core.connection_loop import spawn_background  # noqa: PLC0415
    from provisa.mv.refresh import refresh_mv  # noqa: PLC0415

    started: list[str] = []
    for mv in await views_to_rebuild(state):
        spawn_background(
            refresh_mv(
                state.federation_engine,
                mv,
                state.mv_registry,
                store=state.model_db,
                ledger=state.tenant_db,
            ),
            name=f"rule-change build of {mv.id}",
        )
        started.append(mv.id)
    return started
