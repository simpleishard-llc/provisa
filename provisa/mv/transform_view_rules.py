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

import itertools
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from provisa.compiler.cte_utils import (
    RULE_NAME_AS_JUDGED,
    cte_in_scope,
    is_a_group,
    physical_tables,
)
from provisa.compiler.sql_types import key_list
from provisa.compiler.stage2 import ITEMS_NAME
from provisa.compiler.view_expand import parsed_view, view_of
from provisa.core.read_refusal import ReadRefused
from provisa.mv.item_columns import gives_one_column
from provisa.mv.item_names import may_be_an_engine_s, name_given, name_passed_up, named_items

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.mv.bitemporal import AsOf, BitemporalSpec
    from provisa.mv.models import MVDefinition

#: Where a kept input column is stored: the input's alias in the definition, then the column.
_RULE_INPUT = "__rule_input_{alias}__{column}"
RULE_INPUT_PREFIX = "__rule_input_"

#: An output's lineage: the (table id, physical column name) it derives from.
Lineage = frozenset[tuple[int, str]]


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


#: The aggregates of the engines and sources that the parser knows by their name only.
_AGGREGATES_BY_NAME = frozenset(
    """
    approx_most_frequent approx_percentile approx_set arbitrary arg_max_null arg_max_nulls_last
    arg_min_null arg_min_nulls_last bitstring_agg checksum collect_list collect_set combine_aggr
    count_star decimal_average entropy every favg fsum geometric_mean group_concat grouparray
    groupuniqarray histogram histogram_exact json_agg json_agg_strict json_arrayagg
    json_group_array json_group_object json_object_agg json_object_agg_strict
    json_object_agg_unique json_object_agg_unique_strict jsonb_agg jsonb_agg_strict
    jsonb_group_array jsonb_group_object jsonb_object_agg jsonb_object_agg_strict
    jsonb_object_agg_unique jsonb_object_agg_unique_strict kahan_sum kurtosis_pop list listagg
    lttb mad map_agg map_union mean multimap_agg numeric_histogram product quantile_cont
    quantile_disc range_agg range_intersect_agg reduce_agg reservoir_quantile sem set_agg
    st_collect st_union sum_no_overflow sumkahan total uniq variant_group_object wavg
    weighted_avg xmlagg
    """.split()
)


def _reads_other_rows(node: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``node`` gives a value of rows beside its own: an aggregate or a window. A window
    over a function known by its name only is one; ROW_NUMBER's gives a row's place, and no value
    of another. An aggregate the parser does not know is told by its form or by its name."""
    if isinstance(node, exp.Window):
        return not isinstance(node.this, exp.RowNumber)
    if isinstance(node, exp.Anonymous):
        return node.name.lower() in _AGGREGATES_BY_NAME or any(
            isinstance(given, (exp.Order, exp.Distinct)) for given in node.expressions
        )
    return isinstance(node, (exp.AggFunc, exp.List, exp.Filter, exp.WithinGroup))


def _projection(select: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether each row of ``select`` is one row of its inputs: a stored row then carries the
    input values a row rule reads. An aggregate, a DISTINCT or a set operation folds input rows
    together, so no input value belongs to its output row, and a window gives it the values of
    others (:func:`_reads_other_rows`)."""
    if not isinstance(select, exp.Select):
        return False
    if select.args.get("group") or select.args.get("having") or select.args.get("distinct"):
        return False
    return not any(_reads_other_rows(node) for e in select.expressions for node in e.walk())


def _relations(select: exp.Select) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    origin = select.args.get("from_")
    found = [origin.this] if origin is not None else []
    return found + [j.this for j in select.args.get("joins") or []]


def rule_inputs(definition: str, table_map: Mapping[str, int]) -> list[tuple[str, int]]:
    """(alias, table id) of each registered table the definition's rows are rows of: a table its
    own FROM or a join reads, when it is a projection (:func:`_projection`). A table read anywhere
    else -- inside a derived table, a subquery, another view -- is none of these, nor is one a
    PIVOT or an UNPIVOT reshapes: its rows and columns are not the table's (REQ-039, amended
    2026-12-26), so a rule on it is held by none of the definition's outputs. Nor is one whose
    alias names its columns anew: a column the rule names is another there."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415

    select = parsed_view(definition)
    if not _projection(select):
        return []
    assert isinstance(select, exp.Select)  # _projection admits only a SELECT
    if any(j.args.get("pivots") for j in select.args.get("joins") or []):
        return []  # what the join gives is reshaped, every relation of it
    found: list[tuple[str, int]] = []
    for relation in _relations(select):
        if not isinstance(relation, exp.Table) or relation.args.get("pivots"):
            continue
        if _named_columns(relation):
            continue
        table_id = table_id_of(relation, table_map)
        if table_id is not None:
            found.append((relation.alias_or_name, table_id))
    return found


def reshaped_tables(
    definition: str,
    table_map: Mapping[str, int],
    views: Mapping[str, str],
    commands: Mapping[str, dict],
) -> set[int]:
    """Every registered table whose rows a PIVOT or an UNPIVOT reshapes in ``definition`` or in a
    view it reads, at any depth: what the FROM item it turns reads (:func:`tables_read`), a CTE it
    names read through the CTE's body, and all a join it turns reads. No output of the definition
    is a column of such a table as it is, so no row rule on one is read through it (REQ-039,
    amended 2026-12-26)."""
    from provisa.mv.view_read import view_names  # noqa: PLC0415

    names = view_names(views, table_map)
    found: set[int] = set()
    pending, seen = [definition], set()
    while pending:
        tree = parsed_view(pending.pop())
        for table in physical_tables(tree):
            if (view := view_of(table, views, names)) is not None and view not in seen:
                seen.add(view)
                pending.append(views[view])
        for pivot in tree.find_all(exp.Pivot):
            if pivot.arg_key != "pivots":
                continue  # a PIVOT standing as a statement is refused (served_statements)
            found |= tables_read(_turned_read(pivot), table_map, views, commands)
    return found


def _turned_read(pivot: exp.Pivot) -> str:
    """A statement reading what ``pivot`` turns: the FROM item it follows, or the whole SELECT of
    a join it follows, under every WITH around it, so a CTE it names is read through its body."""
    turned = pivot.parent
    assert turned is not None  # a PIVOT after a relation stands on it
    if isinstance(turned, exp.Join):
        select = turned.find_ancestor(exp.Select)
        assert select is not None  # a join stands in a SELECT
        read = select.copy()
    else:
        read = exp.select("*").from_(turned.copy())
    ctes = [
        cte.copy()
        for scope in _ancestors(turned)
        if (around := scope.args.get("with_")) is not None
        for cte in around.expressions
    ]
    if ctes:
        read.set("with_", exp.With(expressions=ctes))
    return read.sql(dialect="postgres")


def _ancestors(node: exp.Expr) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    found: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    while node.parent is not None:
        node = node.parent
        found.append(node)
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


def with_rule_inputs(
    definition: str,
    kept: Collection[tuple[str, int, str]],
    written: Callable[[int, str], str],
) -> str:
    """``definition`` with each of the ``kept`` input columns added to its select list under its
    :func:`rule_input` name: the statement a build lands. ``written``: the name a definition reads
    the column a table's rule calls so by (``CompilationContext.rule_column_written``)."""
    if not kept:
        return definition
    select = parsed_view(definition)
    keep_rule_inputs(select, kept, written)
    # Function names as written: a column transform is matched by its registered name.
    return select.sql(dialect="postgres", normalize_functions=False)


def keep_rule_inputs(
    select: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    kept: Collection[tuple[str, int, str]],
    written: Callable[[int, str], str],
) -> None:
    """:func:`with_rule_inputs` of a definition's tree, in place."""
    if not kept:
        return
    assert isinstance(select, exp.Select)  # kept only for a projection (rule_inputs)
    for alias, table_id, column in kept:
        select.append(
            "expressions",
            exp.alias_(
                exp.column(written(table_id, column), table=alias, quoted=True),
                rule_input(alias, column),
                quoted=True,
            ),
        )


# --- lineage --------------------------------------------------------------------------------------


#: What stands in a lineage for data no registered table is known to have given: a table no name
#: finds, a function not known that is given nothing. A reader any rule narrows is refused it.
UNPLACED = (-1, "")
_NOTHING: Lineage = frozenset()
#: What stands in a lineage asked for ``marked`` where an expression, and no column as it is, gives
#: the value (REQ-1922).
COMPUTED = (-2, "")
#: What stands in a lineage asked for ``marked`` where the definition names a table, or a column of
#: one, that is not registered: whose rules hold on the value is not known until it is (REQ-1922).
UNREGISTERED = (-3, "")

#: The nodes an expression is written with whose value is of what they hold alone.
_KNOWN_NODES = (
    exp.Binary, exp.Unary, exp.Predicate, exp.Func, exp.Literal, exp.Null, exp.Boolean, exp.Alias,
    exp.Identifier, exp.Var, exp.DataType, exp.DataTypeParam, exp.Interval, exp.Bracket,
    exp.Window, exp.WindowSpec, exp.Filter, exp.WithinGroup, exp.Where, exp.Order, exp.Ordered,
    exp.Distinct, exp.Tuple, exp.Lambda, exp.AtTimeZone, exp.JSONPath, exp.JSONPathPart,
    exp.IgnoreNulls, exp.RespectNulls,
)  # fmt: skip
#: Calls of a function known by its name only, or whose value is of the relation it stands in.
_CALLS_BY_NAME = (exp.Anonymous, exp.AnonymousAggFunc, exp.Columns)
#: The name an engine gives the later of two columns of one name: it, with a number.
_RENUMBERED = re.compile(r"[_:]\d+$")


def _key(name: str) -> str:
    """One key for every spelling an engine may take for the same name: letter case aside, as
    DuckDB matches it, and cut where PostgreSQL cuts it (63 bytes)."""
    return name.encode()[:63].decode(errors="ignore").casefold()


def _said(node: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    """The name the select item or column ``node`` goes by, as PostgreSQL folds an unquoted one:
    the name its rows are stored under. A computed item of a stored view goes by the alias it is
    built with (``item_names.stored_names``)."""
    named = node.args.get("alias") or node
    while isinstance(named, (exp.Cast, exp.Paren, exp.Column, exp.Dot)):
        named = named.expression if isinstance(named, exp.Dot) else named.this
    folds = isinstance(named, exp.Identifier) and not named.quoted
    return node.alias_or_name.lower() if folds else node.alias_or_name


def _folded(name: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    quoted = isinstance(name, exp.Identifier) and name.quoted
    return name.name if quoted else name.name.lower()


_OWN, _PUBLISHED = "own", "published"


@dataclass(frozen=True)
class _Output:
    """One column of a relation. ``certain``: every engine gives it this name; else the name is
    one an engine may give it. ``any_name``: it stands for columns of names not known. ``shared``:
    the join its relation is read by makes one column of it and that of its name before it.
    ``only``: the names a view was read under by the one build that gives it this name, its own
    (:data:`_OWN`) or its published ones (:data:`_PUBLISHED`); "" where every build does."""

    name: str
    lineage: Lineage
    certain: bool = True
    any_name: bool = False
    shared: bool = False
    only: str = ""


@dataclass(frozen=True)
class _Relation:
    """The columns of what a SELECT reads from, and what each derives from. ``ordered``: they are
    in the order the engine has them. ``table_id``: of a registered table or view.
    ``computing``: a recursive query's own rows, before what they derive from is found.
    ``renamed``: the columns of a registered table that a column list names anew, by the names they
    had, which the build reads them by too where no relation beside them has one of that name."""

    outputs: tuple[_Output, ...]
    ordered: bool = True
    table_id: int | None = None
    computing: bool = False
    renamed: tuple[_Output, ...] = ()

    @property
    def everything(self) -> Lineage:
        return _NOTHING.union(*(o.lineage for o in self.outputs))

    @property
    def told(self) -> bool:
        """Whether its columns are known, each in its place."""
        return self.ordered and not any(o.any_name for o in self.outputs)

    def find(self, name: str) -> tuple[Lineage | None, bool]:
        """What its column ``name``, in any letter case, derives from, and whether it surely has
        one of that name; None where it has none."""
        if self.computing:
            return _NOTHING, True
        key, keys = _key(name), [_key(o.name) for o in self.outputs]
        named = [o for o, k in zip(self.outputs, keys) if o.any_name or k == key]
        sure = any(o.certain for o in named)
        loose = [o for o in self.outputs if not o.certain]
        while numbered := _RENUMBERED.search(key):
            key = key[: numbered.start()]
            if keys.count(key) > 1 or any(o.any_name for o in loose):
                return self.everything, sure
        if not sure:
            named += loose + [o for o in self.renamed if _key(o.name) == _key(name)]
        return (_NOTHING.union(*(o.lineage for o in named)) if named else None), sure

    def of(self, *names: str) -> Lineage:
        """What the column that goes by the first of ``names`` found derives from: every column,
        where none of them surely is one's."""
        maybe: list[Lineage] = []
        for name in names:
            found, sure = self.find(name)
            if found is not None:
                if sure:
                    return found
                maybe.append(found)
        return _NOTHING.union(*maybe) if maybe else self.everything


def _open(lineage: Lineage, name: str = "") -> _Relation:
    """A relation whose columns are not known, each derived from ``lineage``."""
    return _Relation((_Output(name, lineage, certain=False, any_name=True),), ordered=False)


@dataclass(frozen=True)
class _Scope:
    """What the names in a SELECT may read: the relations of its FROM, each with the key it is
    read by, and those of the statement around it. ``sure``: every engine reads a name here before
    it looks around the statement. ``merges``: a join makes one column of two. ``named``: the keys
    its own select items are named by, which some engines read too, each with what the items of that
    name derive from; None for one no item before the one being read has. ``unnamed``: what its
    items whose names are not known derive from, once every item is read."""

    items: tuple[tuple[str, _Relation], ...]
    outer: _Scope | None = None
    sure: bool = True
    merges: bool = False
    named: Mapping[str, Lineage | None] = field(default_factory=dict)
    unnamed: Lineage = frozenset()

    def around(self) -> Iterator[_Scope]:
        scope: _Scope | None = self
        while scope is not None:
            yield scope
            scope = scope.outer


@dataclass
class _Within:
    """The queries inside a value: what the columns each gives derive from, named by the value or
    not, as a count, a test or a choice of rows tells of them too, and what its clauses read."""

    lineage: Lineage = frozenset()


def _held_as(columns: Collection[str], outputs: Collection[str]) -> dict[str, str]:
    """The name the rows of a view hold each of its registered ``columns`` by, among the names of
    the ``outputs`` of its definition: the one it is registered under, else that name by the SQL
    convention."""
    from provisa.compiler.naming import apply_sql_name  # noqa: PLC0415

    return {c: c if c in outputs else apply_sql_name(c) for c in columns}


def _or_of(found: _Relation, before: Lineage) -> _Relation:
    """``found``, the columns of a select item, each that an engine may take for the name of an
    item before it that says none derived from ``before`` too: the engine stores that one so."""
    outputs = (
        replace(o, lineage=o.lineage | before) if may_be_an_engine_s(o.name) else o
        for o in found.outputs
    )
    return replace(found, outputs=tuple(outputs))


def _by_column(columns: Collection[str], relation: _Relation) -> dict[str, Lineage]:
    """What each registered column of a view derives from, its definition giving ``relation``. A
    column no output surely goes by the name of is one of those the engine named, or, where there
    is none, may be any."""
    held = _held_as(columns, {o.name for o in relation.outputs})
    return {c: relation.of(name, c) for c, name in held.items()}


class _Lineage:
    """What each output of a definition derives from. A name, an expression or a relation that is
    not placed derives from everything the relations in its sight hold, never from nothing."""

    def __init__(
        self,
        table_map: Mapping[str, int],
        columns_of: Callable[[int], Mapping[str, str]],
        column_read: Callable[[int, exp.Column], str],
        views: Mapping[str, str],
        transforms: Mapping[str, dict],
        commands: Mapping[str, dict],
        given: bool,
        joined_by: Callable[[exp.Column], bool] = lambda _column: False,
        of_values: bool = True,
        expands: bool = True,
        marked: bool = False,
    ) -> None:
        from provisa.mv.view_read import view_names  # noqa: PLC0415

        self.table_map = table_map
        self.columns_of = columns_of
        self.column_read = column_read
        self.views = views
        # A semantic definition names a view by its domain as well as by its schema.
        self.view_names = view_names(views, table_map)
        self.transforms = {name.lower(): command for name, command in transforms.items()}
        self.commands = {name.lower(): command for name, command in commands.items()}
        self.given = given
        self.joined_by = joined_by
        self.marked = marked
        #: Whether a value derives from what every query inside it gives (:meth:`_value`): not where
        #: the columns a condition tests are asked for, which are those it names.
        self.of_values = of_values
        #: Whether an item may be several columns where the view is built (``expands_items``).
        self.expands = expands
        self.chosen: set[tuple[int, str]] = set()  # what every WHERE and HAVING read tests
        self.read_views: dict[str, _Relation] = {}
        #: Whether a name read is of no registered table, or of no column of what it is read of.
        self.met_unregistered = False
        self.computing = 0  # the recursive queries whose rows are being found
        self.within: _Within | None = None  # the queries inside the select item being read
        #: The named queries each query in parentheses reads, by its node.
        self.named_at: dict[int, Mapping[str, _Relation]] = {}
        #: Each column and star of the definition being read that was read, or stands where one
        #: gives no column anything; by node, which is held so that no other takes its id.
        self.accounted: dict[int, exp.Expr] = {}  # pyright: ignore[reportPrivateImportUsage]
        #: What every column and star not accounted for may be of (:meth:`of_definition`).
        self.unread: Lineage = _NOTHING

    # --- what is read ---

    def of_definition(self, definition: str | exp.Expr) -> _Relation:
        """The columns of ``definition``. A column or a star no case here read, wherever it stands,
        is of every column it could mean (:meth:`_may_mean`): a form not known tells more, never
        less. An item of it that says no name, which one read from its stored rows has none of
        (``item_names.stored_names``), has the name an engine is taken to give it."""
        tree = named_items(parsed_view(definition), self.transforms, self.expands)
        held, self.accounted = self.accounted, {}
        found = self.of_query(tree, {})
        accounted, self.accounted = self.accounted, held
        for node in tree.find_all(exp.Column, exp.Star):
            if id(node) not in accounted:
                self.unread |= self._may_mean(node, tree)
        return found

    def _may_mean(self, node: exp.Expr, tree: exp.Expr) -> Lineage:  # pyright: ignore[reportPrivateImportUsage]
        """Every column ``node``, read in no scope known, could be of: those of its name of each
        table ``tree`` reads; every column of them all, where it is a star, or its name is not one
        of theirs alone."""
        tables = [r for t in physical_tables(tree) if (r := self._sighted(t)) is not None]
        names = [exp.Column(this=p.copy()) for p in node.find_all(exp.Identifier)]
        if node.find(exp.Star) is None and not _named_in(tree, [_key(n.name) for n in names]):
            ways = [
                (r.find(_folded(n.this))[0], self._find(r, n)[0]) for r in tables for n in names
            ]
            columns = [found for way in ways for found in way if found is not None]
            if columns:
                return _NOTHING.union(*columns)
        return _NOTHING.union(*(r.everything for r in tables)) or frozenset({UNPLACED})

    def _sighted(self, table: exp.Table) -> _Relation | None:
        """The columns of what ``table`` reads, whatever is in sight of it; None for the rows of
        columns and queries the definition names, each of which is accounted for itself."""
        if (command := _command_of(table, self.commands)) is not None:
            return self._command(table, command, _Scope(()), {})
        if table.name:
            return self._table(table, {})
        if next(table.find_all(exp.Column, exp.Query), None) is not None:
            return None
        return self._relation(table, _Scope(()), {})

    def _account(self, node: exp.Expr, queries: bool = True) -> None:  # pyright: ignore[reportPrivateImportUsage]
        """Take each column and star of ``node`` as accounted for; those of the queries in it only
        where ``queries``."""
        for held in node.walk(prune=lambda n: not queries and isinstance(n, _ROWS)):
            if isinstance(held, (exp.Column, exp.Star)):
                self.accounted[id(held)] = held

    def _account_star(self, item: exp.Expr) -> None:  # pyright: ignore[reportPrivateImportUsage]
        """Take the star ``item`` as accounted for, with the names it leaves out or renames."""
        star = item.this if isinstance(item, exp.Column) else item
        self.accounted |= {id(item): item, id(star): star}
        for option in ("except_", "rename"):
            for named in star.args.get(option) or []:
                self._account(named, queries=False)

    # --- queries ---

    def of_query(
        self,
        query: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        ctes: Mapping[str, _Relation],
        outer: _Scope | None = None,
    ) -> _Relation:
        ctes = self._with(query, ctes, outer)
        if isinstance(query, exp.Subquery):
            if _in_parentheses(query.this):
                self.named_at[id(query)] = ctes
                found = self.of_query(query.this, ctes, outer)
                if self.within is not None:
                    self.within.lineage |= found.everything
                return found
            return self._grouped([query.this], [], ctes, outer)[0]
        if isinstance(query, (exp.SetOperation, exp.Values)):
            if isinstance(query, exp.Values):
                found = self._values(query, ctes, outer)
            else:
                found = self._set_operation(query, ctes, outer)
            # Its clauses read the columns it gives, and may read those around it.
            self._clauses(query, _Scope((("", found),), outer, sure=False), ctes)
            return found
        if isinstance(query, exp.Select):
            scope = self._scope(query, ctes, outer)
            outputs: list[_Output] = []
            ordered = True
            told_no_name = _NOTHING  # what the items before that say no alias derive from
            for item in query.expressions:
                found = self._item(item, query, scope, ctes)
                if name_given(item):
                    told_no_name |= found.everything
                elif told_no_name:
                    found = _or_of(found, told_no_name)
                scope = replace(scope, named=_named_too(scope.named, found))
                outputs += found.outputs
                ordered = ordered and found.told
            unnamed = _NOTHING.union(*(o.lineage for o in outputs if o.any_name or not o.certain))
            scope = replace(scope, unnamed=unnamed)
            for clause in ("where", "having"):
                if (condition := query.args.get(clause)) is not None:
                    self.chosen |= self._tested(condition, scope, ctes)
            if (condition := query.args.get("qualify")) is not None:
                # What it tests chooses the rows, which every column tells of.
                tested = self._tested(condition, scope, ctes)
                if self.of_values:
                    outputs = [replace(o, lineage=o.lineage | tested) for o in outputs]
            self._clauses(query, scope, ctes)
            return _Relation(tuple(outputs), ordered)
        # A write that returns rows, or a form of query not known here.
        scope = _Scope((), outer)
        held = (self._expression(e, scope, ctes) for e in query.iter_expressions())
        return _open(self._unplaced(scope).union(*held))

    def _clauses(
        self,
        query: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        scope: _Scope,
        ctes: Mapping[str, _Relation],
    ) -> None:
        """Read the clauses that order, fold or cut the rows of ``query``, those written after
        parentheses around it too, which read the names it does. An engine may read a named query
        of a clause after parentheses as the one inside them or the one around them: as both."""
        known = [ctes]
        while True:
            for clause in _CLAUSES:
                held = query.args.get(clause)
                for node in held if isinstance(held, list) else [held]:
                    if not isinstance(node, exp.Expr):  # none, or a flag
                        continue
                    for named in known:
                        self._beside(node, scope, named)
            around = query.parent
            if not isinstance(around, exp.Subquery) or not _in_parentheses(query):
                return
            known.append(self.named_at[id(around)])
            query = around

    def _beside(
        self,
        node: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        scope: _Scope,
        ctes: Mapping[str, _Relation],
    ) -> None:
        """Read what stands beside the columns of a query and gives them nothing. Inside a value
        it does: the value tells of the rows it is of. A condition of a query in it is one of the
        definition's wherever it stands."""
        if self.within is None:
            if not self.of_values:
                self._tested(node, scope, ctes)
            self._account(node)
        else:
            tested = self._tested(node, scope, ctes)
            self.within.lineage |= tested  # after what the queries in it added

    def _with(
        self,
        query: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        ctes: Mapping[str, _Relation],
        outer: _Scope | None,
    ) -> Mapping[str, _Relation]:
        """The named queries ``query`` may read: its own beside those around it."""
        with_ = query.args.get("with_")
        if with_ is None:
            return ctes
        local = dict(ctes)
        own = [_folded(cte.args["alias"].this) for cte in with_.expressions]

        def each() -> list[_Relation]:
            for name, cte in zip(own, with_.expressions):
                body = self.of_query(cte.this, local, outer)
                local[name] = self._renamed(body, cte.args["alias"])
            return [local[name] for name in own]

        def settled() -> bool:
            """Whether the queries, each read through the others, came to one answer."""
            before: list[_Relation] = []
            for _round in range(_ROUNDS):
                if (now := each()) == before:
                    return True
                before = now
            return False

        if not with_.args.get("recursive"):
            each()
            return local
        local.update(dict.fromkeys(own, _Relation((), computing=True)))
        self.computing += 1
        found = settled()
        self.computing -= 1
        if not (found and settled()):
            every = _NOTHING.union(*(local[name].everything for name in own))
            local.update(dict.fromkeys(own, _open(every | {UNPLACED})))
        return local

    def _set_operation(
        self, query: exp.SetOperation, ctes: Mapping[str, _Relation], outer: _Scope | None
    ) -> _Relation:
        left = self.of_query(query.this, ctes, outer)
        right = self.of_query(query.expression, ctes, outer)
        by_position = not any(query.args.get(k) for k in ("by_name", "side", "kind", "on"))
        same = len(left.outputs) == len(right.outputs) and left.told and right.told
        if by_position and (same or self.computing):
            beside = [o.lineage for o in right.outputs]
            beside += [_NOTHING] * (len(left.outputs) - len(beside))
            return _Relation(
                tuple(
                    replace(o, lineage=o.lineage | more) for o, more in zip(left.outputs, beside)
                ),
                left.ordered,
            )
        every = left.everything | right.everything
        outputs = left.outputs if by_position else (*left.outputs, *right.outputs)
        return _Relation(tuple(replace(o, lineage=every) for o in outputs), ordered=False)

    def _values(
        self, values: exp.Values, ctes: Mapping[str, _Relation], outer: _Scope | None
    ) -> _Relation:
        scope = _Scope((), outer)
        rows = [
            [
                self._computed(self._expression(value, scope, ctes))
                for value in (row.expressions if isinstance(row, exp.Tuple) else [row])
            ]
            for row in values.expressions
        ]
        return _Relation(
            tuple(
                _Output(f"column{i + 1}", _NOTHING.union(*column), certain=False)
                for i, column in enumerate(zip(*rows))
            )
        )

    # --- relations ---

    def _of_view(self, view: str) -> _Relation:
        """The columns of ``view``, read by the definition: each from what the view's own body
        computes it from, and from the column of the view's registered table it is, whose mask and
        visibility for the reader hold on it as an input's do."""
        if (held := self.read_views.get(view)) is not None:
            return held
        from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415

        # Its body reads none of the queries being computed, and what it derives from is kept.
        computing, self.computing = self.computing, 0
        within, self.within = self.within, None
        body = self.of_definition(self.views[view])
        self.computing, self.within = computing, within
        table_id = view_table_id(view, self.table_map)
        if table_id is not None:
            registered = _by_column(list(self.columns_of(table_id).values()), body)
            of_body = [
                replace(o, lineage=o.lineage | {(table_id, o.name)})
                for o in body.outputs
                if o.name not in registered
            ]
            of_table = [_Output(c, seen | {(table_id, c)}) for c, seen in registered.items()]
            body = _Relation((*of_table, *of_body), ordered=False, table_id=table_id)
        self.read_views[view] = body
        return body

    def _scope(
        self, select: exp.Select, ctes: Mapping[str, _Relation], outer: _Scope | None
    ) -> _Scope:
        items: list[tuple[str, _Relation]] = []
        merges = self._items(_relations(select) + _laterals(select), items, ctes, outer)
        named = {_key(e.alias): None for e in select.expressions if e.alias}
        return _Scope(tuple(items), outer, merges=merges, named=named)

    def _items(
        self,
        relations: Iterable[exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
        items: list[tuple[str, _Relation]],
        ctes: Mapping[str, _Relation],
        outer: _Scope | None,
    ) -> bool:
        """Add each of ``relations``, with those joined to it, to ``items``; whether a join among
        them merges columns."""
        merges = False
        left = len(items)  # where what a join here is to begins
        for relation in relations:
            if isinstance(join := relation.parent, exp.Join):
                method = (join.args.get("method") or "").upper()
                merges = merges or bool(join.args.get("using")) or bool(method)
                if not any(value for name, value in join.args.items() if name != "this"):
                    left = len(items)  # a comma: a join after it is to what follows it alone
            if isinstance(relation, exp.Subquery) and not _in_parentheses(relation.this):
                # Its relations, or, named, one relation of them all.
                inside: list[tuple[str, _Relation]] = []
                beside = _Scope(tuple(items), outer, sure=False)
                group, merged = self._grouped([relation.this], inside, ctes, beside)
                merges = merges or merged
                if relation.alias or relation.args.get("pivots"):
                    inside = [(_key(relation.alias), self._shaped(group, relation))]
                items += inside
            else:
                found = self._relation(relation, _Scope(tuple(items), outer), ctes)
                found = _sharing(self._shaped(found, relation), join, items[left:])
                items.append((_key(relation.alias_or_name), found))
            joined = [j.this for j in relation.args.get("joins") or []]
            merges = self._items(joined, items, ctes, outer) or merges
            if isinstance(join, exp.Join):
                for clause in ("on", "match_condition"):
                    if (condition := join.args.get(clause)) is not None:
                        self._beside(condition, _Scope(tuple(items), outer), ctes)
                if (within := self.within) is not None:
                    for name in join.args.get("using") or []:
                        key = exp.Column(this=name.copy())
                        within.lineage |= self._bare(key, _Scope(tuple(items), outer))
        return merges

    def _grouped(
        self,
        relations: Iterable[exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
        inside: list[tuple[str, _Relation]],
        ctes: Mapping[str, _Relation],
        outer: _Scope | None,
    ) -> tuple[_Relation, bool]:
        """Add each of ``relations``, with those joined to it, to ``inside``: the one relation of
        every column there, and whether a join among them merges columns."""
        merges = self._items(relations, inside, ctes, outer)
        ordered = all(r.told for _, r in inside) and not merges
        return _Relation(tuple(o for _, r in inside for o in r.outputs), ordered), merges

    def _shaped(self, found: _Relation, relation: exp.Expr) -> _Relation:  # pyright: ignore[reportPrivateImportUsage]
        """``found`` as the FROM item ``relation`` gives it: pivoted, and its columns named."""
        for pivot in relation.args.get("pivots") or []:
            self._account(pivot, queries=False)
            found = _open(self._computed(found.everything))
        alias = relation.args.get("alias")
        return self._renamed(found, alias) if isinstance(alias, exp.TableAlias) else found

    def _renamed(self, found: _Relation, alias: exp.TableAlias) -> _Relation:
        """``found`` with its first columns named as the column list of ``alias`` names them."""
        names = [_folded(c) for c in alias.args.get("columns") or []]
        if not names or found.computing:
            return found
        if not found.told or len(names) > len(found.outputs):
            every = found.everything
            return _Relation((*(_Output(n, every) for n in names), *_open(every).outputs))
        listed = found.outputs[: len(names)]
        given = [_Output(n, o.lineage) for n, o in zip(names, listed)]
        renamed = [
            _Output(name, o.lineage, certain=False)
            for o in (listed if found.table_id is not None else ())
            for name in {o.name, *(c for t, c in o.lineage if t == found.table_id)}
        ]
        return _Relation((*given, *found.outputs[len(names) :]), renamed=tuple(renamed))

    def _relation(
        self,
        relation: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        before: _Scope,
        ctes: Mapping[str, _Relation],
    ) -> _Relation:
        """The columns of one FROM item, ``before`` holding those that stand before it."""
        by_name = False  # whether, as a call, it is taken for a table read with arguments
        if isinstance(relation, exp.Table) and isinstance(relation.this, exp.Identifier):
            return self._table(relation, ctes)
        if isinstance(relation, exp.Table):
            if (command := _command_of(relation, self.commands)) is not None:
                return self._command(relation, command, before, ctes)
            if (read := self._given_arguments(relation)) is not None:
                return read
            if not isinstance(relation.this, exp.Expr):  # ROWS FROM (...), or a form not known
                held = (self._expression(e, before, ctes) for e in relation.iter_expressions())
                return _open(self._unplaced(before).union(*held))
            by_name = bool(relation.db)
            relation = relation.this
        if isinstance(relation, exp.Values):
            return self.of_query(relation, ctes, before)
        if isinstance(relation, exp.Subquery):
            # Only some engines show it the items it stands beside without LATERAL.
            return self.of_query(relation, ctes, replace(before, sure=False))
        if isinstance(relation, exp.Lateral) and isinstance(relation.this, exp.Subquery):
            return self.of_query(relation.this, ctes, before)
        of = relation.this if isinstance(relation, exp.Lateral) else relation
        if isinstance(of, exp.Unnest):  # its alias is no part of its value
            values = (self._expression(e, before, ctes) for e in of.expressions)
            return _open(self._computed(_NOTHING.union(*values)))
        found = self._computed(self._expression(of, before, ctes))
        generated = isinstance(of, (exp.GenerateSeries, exp.ExplodingGenerateSeries))
        if not generated and next(of.find_all(exp.Column, exp.Query), None) is None:
            found |= {UNPLACED}  # its rows may be of a table named in no form known here
            by_name = True
        if by_name and isinstance(of, exp.Anonymous):
            found |= self._not_registered()  # no function known: a table read with arguments
        return _open(found)

    def _table(self, table: exp.Table, ctes: Mapping[str, _Relation]) -> _Relation:
        """The CTE, view or registered table ``table`` names: a CTE whose name is written so, else
        what its name finds in any letter case, which engines differ on."""
        from provisa.compiler.naming import table_id_of  # noqa: PLC0415

        found: list[_Relation] = []
        if not table.db:
            named = [n for n in ctes if _key(n) == _key(table.name)]
            if named == [_folded(table.this)]:
                return ctes[named[0]]
            found = [ctes[n] for n in named]
        if (view := view_of(table, self.views, self.view_names)) is not None:
            found.append(self._of_view(view))
        elif (table_id := table_id_of(table, self.table_map)) is not None:
            columns = self.columns_of(table_id).items()
            outputs = tuple(_Output(said, frozenset({(table_id, c)})) for said, c in columns)
            found.append(_Relation(outputs, table_id=table_id))
        if len(found) == 1:
            return found[0]
        every = _NOTHING.union(*(r.everything for r in found))
        return _open(every if found else self._not_registered() | {UNPLACED})

    def _command(
        self, call: exp.Table, command: dict, before: _Scope, ctes: Mapping[str, _Relation]
    ) -> _Relation:
        """REQ-2249: a code command's rows are computed from the whole of each table it is given,
        so each of its output columns derives from every column of those tables, and from whatever
        else it is given."""
        from provisa.compiler.naming import table_id_of  # noqa: PLC0415
        from provisa.compiler.sql_validator import command_table_arguments  # noqa: PLC0415

        inputs: set[tuple[int, str]] = set()
        for table in command_table_arguments(call, command) if self.given else ():
            if (view := view_of(table, self.views, self.view_names)) is not None:
                inputs |= self._of_view(view).everything
                # Its rows, and which there are, tell of every column of what it reads.
                body = self.views[view]
                for read in tables_read(body, self.table_map, self.views, self.commands):
                    inputs |= {(read, c) for c in self.columns_of(read).values()}
            elif (table_id := table_id_of(table, self.table_map)) is not None:
                inputs |= {(table_id, c) for c in self.columns_of(table_id).values()}
        for argument in call.this.expressions if self.given else ():
            if next(argument.find_all(exp.Column, exp.Query), None) is not None:
                inputs |= self._expression(argument, before, ctes)
        if not self.given:
            if not self.of_values:  # for the conditions of the queries it is given
                for query in call.this.find_all(exp.Query):
                    self._expression(query, before, ctes)
            self._account(call.this)
        columns = command.get("output_columns") or []
        lineage = self._computed(frozenset(inputs))
        return _Relation(tuple(_Output(c["name"], lineage) for c in columns))

    def _computed(self, lineage: Lineage) -> Lineage:
        """``lineage`` as that of a value computed from it."""
        return lineage | {COMPUTED} if self.marked else lineage

    def _not_registered(self) -> Lineage:
        """The mark of a table or a column named that is not registered."""
        self.met_unregistered = True
        return frozenset({UNREGISTERED}) if self.marked else _NOTHING

    def _given_arguments(self, relation: exp.Table) -> _Relation | None:
        """The columns of the registered table or view ``relation`` reads with arguments, a search
        table or one read at a time (REQ-1922), asked for ``marked``; None for any other."""
        if not self.marked or not isinstance(relation.this, exp.Anonymous):
            return None
        named = {k: relation.args[k].copy() for k in ("db", "catalog") if relation.args.get(k)}
        found = self._table(exp.Table(this=exp.to_identifier(relation.this.name), **named), {})
        return None if UNPLACED in found.everything else found

    # --- names ---

    def _unplaced(self, scope: _Scope) -> Lineage:
        """What a thing not placed derives from: everything in its sight, and where nothing is,
        what no table is known to have given."""
        every = _NOTHING.union(*(r.everything for s in scope.around() for _, r in s.items))
        every = every.union(
            *(held or _NOTHING for s in scope.around() for held in s.named.values())
        )
        return every if every or self.computing else frozenset({UNPLACED})

    def _find(self, relation: _Relation, column: exp.Column) -> tuple[Lineage | None, bool]:
        """What ``column``, read of ``relation``, derives from (:meth:`_Relation.find`)."""
        if relation.table_id is None:
            return relation.find(_folded(column.this))
        read = self.column_read(relation.table_id, column)
        said, key = _folded(column.this), _key(column.name)
        physical = {c for o in relation.outputs for t, c in o.lineage if t == relation.table_id}
        if relation.ordered:  # a table: the column read, and any whose name differs by its case
            twins = [o.lineage for o in relation.outputs if _key(o.name) == key and o.name != said]
            if read not in physical:
                return (_NOTHING.union(*twins), True) if twins else (None, False)
            return frozenset({(relation.table_id, read)}).union(*twins), True
        # The build read a view under its body's own names, or, where the administrator has a rule
        # on it, under its published ones: derived from both.
        ways = [relation.find(said), relation.find(read)]
        found = [f for f, _ in ways if f is not None]
        return (_NOTHING.union(*found) if found else None), ways[0][1]

    def _column(self, column: exp.Column, scope: _Scope) -> Lineage:
        parts = [column.args[k] for k in ("catalog", "db", "table", "this") if column.args.get(k)]
        if len(parts) == 1:
            return self._bare(column, scope)
        found: set[tuple[int, str]] = set()
        placed = settled = False
        for around in scope.around():
            for name, relation in around.items:
                for part, read in itertools.pairwise(parts):
                    if _key(part.name) != name:
                        continue
                    placed = True
                    held, sure = None, isinstance(read, exp.Star)
                    if not sure:
                        held, sure = self._find(relation, exp.Column(this=read.copy()))
                        if held is None:
                            found |= self._not_registered()
                    found |= relation.everything if held is None else held
                    settled = settled or sure
            if _key(parts[0].name) == ITEMS_NAME and not (settled and around is scope):
                found |= around.named.get(_key(parts[1].name)) or _NOTHING
            if settled and around.sure:
                break
        if placed:
            return frozenset(found)
        # No relation of that name: a field of a column.
        return self._bare(exp.Column(this=parts[0].copy()), scope)

    def _bare(self, column: exp.Column, scope: _Scope) -> Lineage:
        """What an unqualified name reads: a column of the nearest relation that has one, or the
        whole row of one of that name."""
        key = _key(column.name)
        found: set[tuple[int, str]] = set()
        placed = False
        known = False  # whether anything in its sight has, or may have, its name
        for around in scope.around():
            maybe: set[tuple[int, str]] = set()
            here = False
            for _, relation in around.items:
                held, sure = self._find(relation, column)
                known = known or held is not None
                if sure:
                    here = True
                    found |= held or _NOTHING
                elif held is not None:
                    maybe |= held
            if not here or around.merges:
                found |= maybe
            if here and around.sure:
                return frozenset(found)
            rows = [] if here else [r for name, r in around.items if name == key]
            found = found.union(*(r.everything for r in rows))
            # An item before it by that name, which some engines read before they look around.
            item = None if here else around.named.get(key)
            found |= item or _NOTHING
            placed = placed or here or (bool(rows) and key not in around.named)
            known = known or bool(rows) or item is not None
        if placed:
            return frozenset(found)
        if not known and any(s.items for s in scope.around()):
            found |= self._not_registered()
        return frozenset(found) | self._unplaced(scope)

    # --- expressions ---

    def _expression(
        self,
        node: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        scope: _Scope,
        ctes: Mapping[str, _Relation],
    ) -> Lineage:
        if isinstance(node, exp.Column):
            self._account_star(node)
            replaced = node.this.args.get("replace") if isinstance(node.this, exp.Star) else None
            also = (self._expression(e, scope, ctes) for e in replaced or [])
            return self._column(node, scope).union(*also)
        if isinstance(node, (exp.Table, exp.Subquery, exp.Values)):  # with those joined to it
            return self._grouped([node], [], ctes, scope)[0].everything
        if isinstance(node, exp.Query):
            return self.of_query(node, ctes, scope).everything
        found: set[tuple[int, str]] = set()
        if isinstance(node, exp.Star):
            self._account_star(node)
            if isinstance(node.parent, exp.Count):
                return _NOTHING  # a count of rows
            found |= self._unplaced(scope)
        elif isinstance(node, _CALLS_BY_NAME):
            given = next(node.find_all(exp.Column, exp.Query, exp.Star), None)
            if given is None or isinstance(node, exp.Columns):
                found |= self._unplaced(scope)
        elif not isinstance(node, _KNOWN_NODES):
            found |= self._unplaced(scope)
        for held in node.iter_expressions():
            found |= self._expression(held, scope, ctes)
        return frozenset(found)

    def _value(
        self,
        node: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        scope: _Scope,
        ctes: Mapping[str, _Relation],
    ) -> Lineage:
        """What the value ``node`` of a select item derives from: what it names, and what every
        query inside it gives (:class:`_Within`). A source only such a query is read of, and is
        not placed, is not the value's."""
        if not self.of_values:
            return self._expression(node, scope, ctes)
        around, self.within = self.within, _Within()
        found = self._expression(node, scope, ctes)
        inside, self.within = self.within, around
        if around is not None:
            around.lineage |= inside.lineage
        return found | (inside.lineage - {UNPLACED})

    def _name_tested(self, column: exp.Column, scope: _Scope) -> Lineage:
        """What ``column`` of a condition derives from. One that names a select item is read as that
        item where no column has its name, and in a HAVING by some engines before a column; one of a
        relation is no item inside an aggregate of a HAVING (``stage2._aggregated_in_having``)."""
        grouped = isinstance(column.find_ancestor(exp.Having, exp.Query), exp.Having)
        over = column.find_ancestor(exp.AggFunc, exp.Filter, exp.Having)
        if column.table and grouped and isinstance(over, (exp.AggFunc, exp.Filter)):
            return self._column(column, replace(scope, named={}))
        table = _key(column.table)
        here = any(
            self._find(relation, column)[1] for name, relation in scope.items if table in ("", name)
        )
        maybe = _NOTHING  # an item whose name only the engine knows
        if table in ("", ITEMS_NAME) and not here:
            maybe = _NOTHING.union(*(around.unnamed for around in scope.around()))
        item = None if table else scope.named.get(_key(column.name))
        if item is None:
            return self._column(column, scope) | maybe
        if here:
            return self._column(column, scope) | (item if grouped else _NOTHING)
        held = (self._find(r, column)[0] for around in scope.around() for _, r in around.items)
        return item.union(maybe, *(h for h in held if h is not None))

    def _tested(
        self,
        node: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        scope: _Scope,
        ctes: Mapping[str, _Relation],
    ) -> Lineage:
        """What the values ``node`` of a condition tests derive from: those it names, or a query
        in it gives. The key of a registered relationship is none (``joined_by``), nor is what an
        EXISTS selects, where what is selected does not choose the rows (:func:`_chooses_rows`);
        the conditions inside that one are found with its own query."""
        if isinstance(node, exp.Star) and isinstance(node.parent, exp.Count):
            self._account_star(node)
        if isinstance(node, exp.Column):
            self._account_star(node)
            return _NOTHING if self.joined_by(node) else self._name_tested(node, scope)
        if isinstance(node, exp.Columns):
            self._account(node, queries=False)
            return self._unplaced(scope)
        if isinstance(node, (exp.Query, exp.Table, exp.Values)):
            read = self._expression(node, scope, ctes)
            unseen = isinstance(node.parent, exp.Exists) and not _chooses_rows(node)
            return _NOTHING if unseen else read
        return _NOTHING.union(*(self._tested(e, scope, ctes) for e in node.iter_expressions()))

    def of_group_keys(self, select: exp.Select) -> Lineage:
        """What the keys ``select`` groups its rows by derive from, shown by an output of it or not.
        A key that is a number is the output in that place. A bare name that is a column's and an
        output's is taken for both: engines differ on which a GROUP BY reads."""
        ctes = self._with(select, {}, None)
        scope = self._scope(select, ctes, None)
        items: list[Lineage] = []
        for item in select.expressions:
            found = self._item(item, select, scope, ctes)
            scope = replace(scope, named=_named_too(scope.named, found))
            items.append(found.everything)
        starred = any(item.is_star for item in select.expressions)
        derived = _NOTHING
        for key in select.args["group"].expressions:
            place = key.unnest()
            if isinstance(place, exp.Literal) and place.is_int:
                at = int(place.name) - 1
                # A star before it moves the place by as many columns as it gives.
                told = not starred and 0 <= at < len(items)
                derived |= items[at] if told else _NOTHING.union(*items)
            for column in key.find_all(exp.Column):
                derived |= self._name_tested(column, scope)
                if not column.table:
                    derived |= scope.named.get(_key(column.name)) or _NOTHING
        return derived

    def _item(
        self,
        item: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        select: exp.Select,
        scope: _Scope,
        ctes: Mapping[str, _Relation],
    ) -> _Relation:
        """The columns the select item ``item`` gives."""
        lineage = _NOTHING if isinstance(item.unalias(), exp.Column) else self._computed(_NOTHING)
        if select.args.get("windows") and item.find(exp.Window) is not None:
            for window in select.args["windows"]:  # an item may name one: OVER w
                for held in window.iter_expressions():
                    lineage |= self._value(held, scope, ctes)
        if (names := _transformed(item, self.transforms, self.expands)) is not None:
            # REQ-2131: a transform's call stands for its output columns, each computed from all
            # of its inputs.
            lineage = lineage.union(*(self._value(e, scope, ctes) for e in item.expressions))
            return _Relation(tuple(_Output(name, lineage) for name in names))
        if (starred := self._starred(item, scope, ctes)) is not None:
            return starred
        lineage |= self._value(item, scope, ctes)
        if not gives_one_column(item, self.expands):
            return _open(lineage, _said(item) if isinstance(item, exp.Alias) else "")
        certain = isinstance(item, (exp.Alias, exp.Column)) and not name_given(item)
        return _Relation((_Output(_said(item), lineage, certain),))

    def _starred(
        self,
        item: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        scope: _Scope,
        ctes: Mapping[str, _Relation],
    ) -> _Relation | None:
        """The columns of a ``*`` or ``x.*``, less those it leaves out, and those it replaces or
        renames as it gives them; None for any other item, one of no relation in sight, and one
        with such an option over columns not all known by name."""
        star = item.this if isinstance(item, exp.Column) else item
        if not isinstance(star, exp.Star) or star.args.get("ilike"):
            return None
        self._account_star(item)
        covered = scope.items
        if isinstance(item, exp.Column):
            if item.args.get("db") is not None:
                return None
            key = _key(item.table)
            around = (s for s in scope.around() if any(name == key for name, _ in s.items))
            nearest = next(around, None)
            if nearest is None:
                return None
            named = exp.Column(this=item.args["table"].copy())
            nearer = itertools.takewhile(lambda s: s is not nearest, scope.around())
            columns = [self._find(r, named)[0] for s in nearer for _, r in s.items]
            if any(c is not None for c in columns):
                # A nearer relation has a column of that name, whose fields some engines give: of
                # either, and of one further out where no engine must read the nearest.
                either = [c or _NOTHING for c in columns]
                either += [self._column(item, scope)]
                either += [self._value(e.this, scope, ctes) for e in star.args.get("replace") or []]
                return _open(_NOTHING.union(*either))
            if not nearest.sure:
                return None
            covered = tuple((name, r) for name, r in nearest.items if name == key)
        left_out = {_of_star(e) for e in star.args.get("except_") or []}
        renamed = {
            _of_star(e.this): _folded(e.args["alias"]) for e in star.args.get("rename") or []
        }
        replaced = {
            ("", _key(e.alias)): self._value(e.this, scope, ctes)
            for e in star.args.get("replace") or []
        }
        optioned = bool(left_out or renamed or replaced)
        outputs: list[_Output] = []
        for name, relation in covered:
            given = list(relation.outputs)
            if relation.table_id is not None and not relation.ordered:
                # A view, by its published names too.
                anew = {
                    c: said for said, c in self.columns_of(relation.table_id).items() if said != c
                }
                given = [replace(o, only=_OWN) if o.name in anew else o for o in given]
                given += [
                    _Output(said, relation.of(c, said), certain=False, only=_PUBLISHED)
                    for c, said in anew.items()
                ]
            if optioned and not all(o.certain and not o.any_name for o in given):
                return None
            for o in given:
                ways = (("", _key(o.name)), (name, _key(o.name)))
                if any(w in left_out for w in ways):
                    continue
                lineage = next((replaced[w] for w in ways if w in replaced), o.lineage)
                called = next((renamed[w] for w in ways if w in renamed), o.name)
                if o.shared and star is item:
                    before = (i for i, b in enumerate(outputs) if _key(b.name) == _key(called))
                    if (at := next(before, None)) is not None:
                        both = outputs[at].lineage | lineage
                        outputs[at] = replace(outputs[at], lineage=both)
                        continue
                outputs.append(replace(o, name=called, lineage=lineage, shared=False))
        ordered = all(r.told for _, r in covered) and not (scope.merges and len(covered) > 1)
        return _Relation(tuple(outputs), ordered)


def _sharing(
    relation: _Relation,
    join: exp.Expr | None,  # pyright: ignore[reportPrivateImportUsage]
    before: Collection[tuple[str, _Relation]],
) -> _Relation:
    """``relation`` with the columns marked that ``join`` makes one with those of their names of
    the relations ``before`` it: those it names (USING), or all (NATURAL)."""
    if not isinstance(join, exp.Join):
        return relation
    using = {_key(key.name) for key in join.args.get("using") or []}
    natural = (join.args.get("method") or "").upper() == "NATURAL"
    held = {_key(o.name) for _, r in before for o in r.outputs if not o.any_name}
    one = held if natural else held & using
    if not one:
        return relation
    outputs = (replace(o, shared=not o.any_name and _key(o.name) in one) for o in relation.outputs)
    return replace(relation, outputs=tuple(outputs))


def _in_parentheses(body: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether the parentheses around ``body`` hold a query, VALUES among them, which a clause may
    follow; else they hold relations (``cte_utils.is_a_group``)."""
    if isinstance(body, exp.Values):
        return not body.args.get("alias")
    if isinstance(body, exp.Subquery) and not any(
        body.args.get(k) for k in ("alias", "joins", "pivots")
    ):
        return _in_parentheses(body.this)
    return not is_a_group(body)


def _chooses_rows(query: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether what ``query`` selects decides whether it has a row: compared by INTERSECT and its
    like, or made distinct and then skipped."""
    while isinstance(query, exp.Subquery):
        query = query.this
    if isinstance(query, exp.Select):
        return bool(query.args.get("distinct") and query.args.get("offset"))
    return isinstance(query, exp.SetOperation)


def _named_in(tree: exp.Expr, names: Collection[str]) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``tree`` itself may give a column one of ``names``: as an alias, a field, a name of
    a column list, the function it is computed by, or a whole row read by its relation's name."""
    for node in tree.find_all(exp.Identifier, exp.Literal, exp.Func):
        if isinstance(node, exp.Func):
            said = [node.name] if isinstance(node, exp.Anonymous) else node.sql_names()
        elif isinstance(node.parent, exp.Column):
            continue
        elif node.arg_key == "alias" and node.parent is not None and name_passed_up(node.parent):
            continue
        elif len(names) > 1 and isinstance(node.parent, (exp.Table, exp.TableAlias)):
            if node.arg_key != "columns":  # what qualifies one, not what names one
                continue
            said = [node.name]
        else:
            said = [node.name]
        if any(_key(name) in names for name in said):
            return True
    return False


def _of_star(column: exp.Expr) -> tuple[str, str]:  # pyright: ignore[reportPrivateImportUsage]
    """The relation, or "", and the column an option of a star names."""
    return _key(column.text("table")), _key(column.name)


#: The nodes that are rows of their own.
_ROWS = (exp.Query, exp.Values)
#: The clauses of a query that give its columns nothing of what they name.
_CLAUSES = ("distinct", "group", "windows", "order", "limit", "offset")
#: How often a recursive query's columns are followed through it before they are taken to derive
#: from everything it reads.
_ROUNDS = 50


def _transformed(
    item: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    transforms: Mapping[str, dict],
    expands: bool,
) -> list[str] | None:
    """The names of the output columns the select item ``item`` stands for as the call of one of
    the column ``transforms`` (by lower-cased name, REQ-2131); None for any other item."""
    if not isinstance(item, exp.Anonymous) or item.name.lower() not in transforms:
        return None
    if not all(gives_one_column(given, expands) for given in item.expressions):
        return None  # it is given other columns than those its outputs are counted from
    return [c["name"] for c in transforms[item.name.lower()]["output_columns"]]


def _names_of_items(
    select: exp.Select,  # pyright: ignore[reportPrivateImportUsage]
    transforms: Mapping[str, dict],
    expands: bool,
) -> list[tuple[exp.Expr, list[str]]] | None:  # pyright: ignore[reportPrivateImportUsage]
    """Each select item of ``select`` that is no star with the names of the columns it gives; None
    where one is not known to be just those: a store gives a name two outputs share to the first,
    so no output is then known to be stored under its own."""
    lowered = {name.lower(): transform for name, transform in transforms.items()}
    found: list[tuple[exp.Expr, list[str]]] = []  # pyright: ignore[reportPrivateImportUsage]
    for item in select.expressions:
        if item.is_star:
            continue
        names = _transformed(item, lowered, expands)
        if names is None:
            if name_given(item) or not gives_one_column(item, expands):
                return None
            names = [_said(item)]
        found.append((item, names))
    return found


def _named_too(
    named: Mapping[str, Lineage | None], item: _Relation
) -> Mapping[str, Lineage | None]:
    """``named`` with the columns the select item ``item`` gives, for the items after it."""
    more = dict(named)
    for o in item.outputs:
        if o.certain and not o.any_name:
            more[_key(o.name)] = o.lineage | (more.get(_key(o.name)) or _NOTHING)
    return more


def _laterals(select: exp.Select) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    return list(select.args.get("laterals") or [])


def _command_of(relation: exp.Table, commands: Mapping[str, dict]) -> dict | None:
    """The code command ``relation`` calls (REQ-2249), by ``commands``' lower-cased names."""
    target = relation.this
    if relation.db or not isinstance(target, exp.Anonymous):
        return None
    return commands.get(target.name.lower())


def output_lineage(
    definition: str | exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    table_map: Mapping[str, int],
    columns_of: Callable[[int], Mapping[str, str]],
    column_read: Callable[[int, exp.Column], str],
    views: Mapping[str, str],
    transforms: Mapping[str, dict],
    commands: Mapping[str, dict],
    *,
    given: bool = True,
    joined_by: Callable[[exp.Column], bool] = lambda _column: False,
    expands: bool = True,
    marked: bool = False,
) -> _Relation:
    """Each output column of ``definition`` with the registered columns, by their physical names,
    it is computed from (``columns_of``: each name a table's star gives, to its column;
    ``column_read``: the column of a table a reference reads),
    through derived tables, common table expressions and the other ``views`` it reads; a column
    transform's outputs each from all of its inputs (REQ-2131); a code command's each from every
    column of the tables it is given (REQ-2249), or, not ``given``, from none of them. What is not
    placed derives from everything the relations in its sight hold (:class:`_Lineage`), and each
    output from every column a name of the definition that was not read could mean. A key of a
    registered relationship (``joined_by``) relates rows where a clause names it. ``expands``:
    whether an item may be several columns where the view is built (``expands_items``).
    ``marked``: an output some expression computes holds :data:`COMPUTED` beside its columns, and
    one read of a table or a column not registered :data:`UNREGISTERED`."""
    lineage = _Lineage(
        table_map, columns_of, column_read, views, transforms, commands, given, joined_by,
        expands=expands, marked=marked,
    )  # fmt: skip
    found = lineage.of_definition(definition)
    outputs = tuple(replace(o, lineage=o.lineage | lineage.unread) for o in found.outputs)
    return replace(found, outputs=outputs)


def rows_chosen_by(
    definition: str,
    table_map: Mapping[str, int],
    columns_of: Callable[[int], Mapping[str, str]],
    column_read: Callable[[int, exp.Column], str],
    views: Mapping[str, str],
    transforms: Mapping[str, dict],
    commands: Mapping[str, dict],
    joined_by: Callable[[exp.Column], bool],
    expands: bool = True,
) -> Lineage:
    """The registered columns every WHERE and HAVING of ``definition``, and of the other ``views``
    it reads, tests by name, as :func:`output_lineage` finds them; less the keys of registered
    relationships (``joined_by``), whose test relates rows."""
    lineage = _Lineage(
        table_map, columns_of, column_read, views, transforms, commands, False, joined_by, False,
        expands,
    )  # fmt: skip
    lineage.of_definition(definition)
    return frozenset(lineage.chosen)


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
    return set(table_reads(definition, table_map, views, commands, owned))


def table_reads(
    definition: str,
    table_map: Mapping[str, int],
    views: Mapping[str, str],
    commands: Mapping[str, dict],
    owned: Collection[str] = (),
) -> Counter[int]:
    """How many times ``definition`` reads each table :func:`tables_read` names: each reference to
    it, each reference inside a view it reads (once for each read of the view) and each call of a
    command it is given to. What a CTE's body reads is read once for each reference to the CTE
    (:func:`_times_read`)."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.sql_validator import command_table_arguments  # noqa: PLC0415

    from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415
    from provisa.mv.view_read import view_names  # noqa: PLC0415

    lowered = {name.lower(): command for name, command in commands.items()}
    names = view_names(views, table_map)
    of_view: dict[str, Counter[int]] = {}

    def reads(sql: str, within: frozenset[str]) -> Counter[int]:
        found: Counter[int] = Counter()
        tables = _times_read(parsed_view(sql))
        while tables:
            table, times = tables.pop()
            if (command := _command_of(table, lowered)) is not None:
                tables += [(given, times) for given in command_table_arguments(table, command)]
            elif (view := view_of(table, views, names)) is not None:
                if (own := view_table_id(view, table_map)) is not None:
                    found[own] += times
                if view in owned or view in within:
                    continue
                if view not in of_view:
                    of_view[view] = reads(views[view], within | {view})
                found.update({t: n * times for t, n in of_view[view].items()})
            elif (table_id := table_id_of(table, table_map)) is not None:
                found[table_id] += times
        return found

    return reads(definition, frozenset())


def _times_read(tree: exp.Expr) -> list[tuple[exp.Table, int]]:  # pyright: ignore[reportPrivateImportUsage]
    """Each reference of ``tree`` to a relation that is no CTE, with how many times it is read:
    one in a CTE's body, once for each time the CTE is, through the CTEs that read it too. A
    recursive CTE's read of itself is one more, and a body nothing reads counts as written, once."""
    readers: dict[int, list[exp.Table]] = {}
    for table in tree.find_all(exp.Table):
        if (cte := cte_in_scope(table)) is not None:
            readers.setdefault(id(cte), []).append(table)
    counted: dict[int, int] = {}

    def times(table: exp.Table) -> int:
        cte = table.find_ancestor(exp.CTE)
        if cte is None:
            return 1
        if id(cte) not in counted:
            counted[id(cte)] = 1  # what its own body's read of it counts
            counted[id(cte)] = max(1, sum(times(r) for r in readers.get(id(cte), [])))
        return counted[id(cte)]

    return [(table, times(table)) for table in physical_tables(tree)]


def _named_columns(relation: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether the alias of a FROM item names its columns."""
    alias = relation.args.get("alias")
    return isinstance(alias, exp.TableAlias) and bool(alias.args.get("columns"))


def _of_a_relation(
    star: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    relations: Iterable[exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
) -> bool:
    """Whether the item ``star`` stands for the columns of ``relations``, or of one of them, and
    not for the fields of a column."""
    if isinstance(star, exp.Star):
        return True
    if not isinstance(star, exp.Column) or star.args.get("db") is not None:
        return False
    return any(_key(r.alias_or_name) == _key(star.table) for r in relations)


def stored_beside(
    definition: str,
    table_id: int,
    column: str,
    gov: "GovernanceContext",
    views: Mapping[str, str],
    commands: Mapping[str, dict],
    transforms: Mapping[str, dict],
    expands: bool = True,
) -> str | None:
    """The output of ``definition`` that holds, in each stored row, ``column`` of the very row of
    table ``table_id`` the rest of the stored row was made from; None when none is known to. It is
    the column as it is, read from that table where the definition reads the table once, each of
    its rows being one row of it (:func:`rule_inputs`): an output of the column's name is not it
    when it is computed, or is another relation's, or another row's (a second read of the table, a
    window)."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.stage2 import (  # noqa: PLC0415
        rule_column,
        stored_view_column,
        stored_view_names,
        view_table_ids,
    )

    # A view it reads was built under its body's own names, its published ones applied only where
    # the administrator has a rule on it: a column of it is found where both name the one column.
    view_ids = set(view_table_ids(gov.table_map, views).values())
    of_view = table_id in view_ids
    given = stored_view_names(gov, table_id)
    column = rule_column(gov, table_id, column)
    rows_of = [a for a, tid in rule_inputs(definition, gov.table_map) if tid == table_id]
    select = named_items(parsed_view(definition), transforms, expands)
    if len(rows_of) != 1 or any(select.find_all(exp.Window)):
        return None
    if any(
        star.args.get("rename") or star.args.get("replace") for star in select.find_all(exp.Star)
    ):
        return None  # it gives a column's name to another, or to a computed value
    assert isinstance(select, exp.Select)  # rule_inputs finds a row's table in no other
    named = _names_of_items(select, transforms, expands)
    if named is None:
        return None
    relations = _relations(select)
    for table in select.find_all(exp.Table):
        own = (
            any(table is r for r in relations)
            and not table.args.get("pivots")
            and table_id_of(table, gov.table_map) == table_id
        )
        read = exp.select("*").from_(table.copy()).sql(dialect="postgres")
        if not own and table_id in tables_read(read, gov.table_map, views, commands):
            return None
    if len(relations) == 1 and isinstance(select.expressions[0], exp.Star):
        if len(select.expressions) != 1:
            return None
        if of_view:
            return column if given.get(column, column) == column else None
        return next((said for said, c in given.items() if c == column), None)
    starred: set[str] | None = set()  # the names a star gives another column by; None: not told
    stars = [item for item in select.expressions if item.is_star]
    if not all(_of_a_relation(star, relations) for star in stars):
        return None
    if stars:
        for relation in relations:
            other = (
                table_id_of(relation, gov.table_map) if isinstance(relation, exp.Table) else None
            )
            renamed_or_more = (
                _named_columns(relation)
                or relation.args.get("joins")
                or relation.args.get("pivots")
            )
            if other is None or starred is None or other in view_ids or renamed_or_more:
                starred = None
                continue
            names = stored_view_names(gov, other).items()
            starred |= {_key(n) for n, c in names if (other, c) != (table_id, column)}
    found: list[str] = []
    for item in select.expressions:
        held = item.unalias()
        if (
            isinstance(held, exp.Column)
            and (held.table == rows_of[0] or (not held.table and len(relations) == 1))
            and stored_view_column(gov, table_id, held) == column
            and (not of_view or _said(held) == column)
        ):
            found.append(_said(item))
    if starred is None:
        return None
    said = [_key(name) for _, names in named for name in names]
    return next(
        (n for n in found if said.count(_key(n)) == 1 and _key(n) not in starred),
        None,
    )


@dataclass(frozen=True)
class _Grouped:
    """A definition that groups the rows of one registered table read directly (REQ-2131, amended
    2026-12-24). ``held``: each group key, a column of the table, with the outputs that are it
    unchanged. Every key has one: rows told apart by a key no reader is shown would tell of it."""

    alias: str
    table_id: int
    held: Mapping[str, tuple[str, ...]]

    def holds(
        self,
        rule: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        columns: Collection[str],
    ) -> bool:
        """Whether ``rule``, which reads ``columns`` of the table, reads group keys the definition
        outputs and nothing else, so it keeps or drops whole groups. A subquery reads another
        relation, and may read a column of this one that :func:`rule_columns` does not tell."""
        return rule.find(exp.Query) is None and set(columns) <= self.held.keys()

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


def grouped_select(definition: str) -> exp.Select | None:
    """``definition`` where it is one SELECT over one table, written with :data:`_GROUPED_FORMS`
    alone and grouped, its rows neither chosen nor computed across groups (no HAVING, DISTINCT,
    LIMIT, window, ROLLUP or subquery); None for any other."""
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
    return select


def _grouped(definition: str, gov: "GovernanceContext") -> _Grouped | None:
    """:class:`_Grouped` of ``definition``: a :func:`grouped_select` of one registered table,
    grouped by plain columns it outputs; None for any other."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.stage2 import stored_view_column  # noqa: PLC0415

    select = grouped_select(definition)
    if select is None:
        return None
    group, table = select.args["group"], select.args["from_"].this
    table_id = table_id_of(table, gov.table_map)
    if table_id is None:
        return None
    registered = {name for name, _ in gov.all_columns[table_id]}

    def read_as(node: exp.Expr) -> str | None:  # pyright: ignore[reportPrivateImportUsage]
        """The table's column ``node`` is, as it is."""
        if not isinstance(node, exp.Column) or node.table not in ("", table.alias_or_name):
            return None
        name = stored_view_column(gov, table_id, node)
        return name if name in registered else None

    # A column that is none of the table's is a whole row of it, or nothing it is known to hold.
    if any(read_as(column) is None for column in select.find_all(exp.Column)):
        return None
    if any(not isinstance(item, (exp.Alias, exp.Column)) for item in select.expressions):
        return None  # a store names it by its text
    keys = [read_as(key) for key in group.expressions]
    said = [_said(item) for item in select.expressions]
    held: dict[str, tuple[str, ...]] = {}
    for key in keys:
        if key is None:
            return None
        outputs = tuple(
            name
            for item, name in zip(select.expressions, said)
            if read_as(item.unalias()) == key and said.count(name) == 1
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


def _refuse_one_name(view: str, outputs: Iterable[_Output]) -> None:
    """Refuse a history two outputs of which are one name ignoring letter case: a store that tells
    no case apart keeps the second under a name of its own, so a rule or a mask read over the name
    of one may be read over the other's values."""
    told = [o for o in outputs if not o.any_name]
    for build in (_OWN, _PUBLISHED):
        said: dict[str, str] = {}
        for name in (o.name for o in told if o.only in ("", build)):
            if name in ("", "*"):  # an expression given no name; a store names it by its text
                continue
            other = said.get(name.casefold())
            if other is not None:
                raise RowRuleUnheld(
                    f"[V003] View {view!r} outputs {other!r} and {name!r}, one name to a store "
                    "that tells no letter case apart: this role's rules cannot be applied to its "
                    "stored rows"
                )
            said[name.casefold()] = name


def key_withheld(
    select: exp.Select,
    gov: "GovernanceContext",
    state: Any,
    views: Mapping[str, str],
    commands: Mapping[str, dict],
    expands: bool,
) -> str | None:
    """Why the reader is not shown what tells the rows of ``select``, a :func:`grouped_select`,
    apart: a column a key of it derives from that they read masked, or are not served. There is one
    row for each value of a key, with what is counted of it, whatever mask is put over the key. A
    name withheld by its row's source (REQ-2281) is judged by :func:`reader_rows`."""
    lineage = _Lineage(
        *_as_stored("", gov, state, views, commands)[1:], given=True, expands=expands
    )
    for table_id, column in sorted(_with_inputs(lineage.of_group_keys(select), gov)):
        entry = gov.masking_rules.get((table_id, column))
        members = gov.member_reads.get(table_id)
        by_row = (
            members is not None and column in members.columns and members.resolved(column) is None
        )
        if by_row or (entry is not None and entry[0].only_from is None):
            return f"groups its rows by column {column!r}, which this role reads masked"
        visible = gov.visible_columns.get(table_id)
        registered = any(name == column for name, _ in gov.all_columns.get(table_id, []))
        if (table_id, column) in gov.computed_withheld or (
            registered and visible is not None and column not in visible
        ):
            return f"groups its rows by column {column!r}, which is not visible to this role"
    return None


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
    transforms: Mapping[str, dict],
    history: bool,
    expands: bool,
) -> _Named | None:
    """:class:`_Named` of the hub ``table_id``; None where the stored rows cannot tell whose name
    each value of theirs is: they fold its rows together, or are computed from another's."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.stage2 import stored_view_column  # noqa: PLC0415
    from provisa.entities.governance import NAME_FIELDS, NAMED_BY  # noqa: PLC0415

    aliases = [a for a, tid in rule_inputs(definition, gov.table_map) if tid == table_id]
    select = parsed_view(definition)
    if not aliases or not isinstance(select, exp.Select):
        return None
    relations = _relations(select)
    for table in select.find_all(exp.Table):
        own = (
            any(table is r for r in relations)
            and not table.args.get("pivots")
            and table_id_of(table, gov.table_map) == table_id
        )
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
            or stored_view_column(gov, table_id, column) not in NAME_FIELDS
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
    beside = stored_beside(
        definition, table_id, NAMED_BY, gov, views, commands, transforms, expands
    )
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
    from provisa.compiler.governed_relation import mark_read_now  # noqa: PLC0415
    from provisa.compiler.rls import cast_session_terms, refuse_unresolved_tables  # noqa: PLC0415

    refuse_unresolved_tables(rule)  # REQ-039: a table it names no one registered table by
    pred = rule.copy()
    cast_session_terms(pred, {name: dtype for name, dtype in gov.all_columns.get(table_id, [])})
    for column in list(pred.find_all(exp.Column)):
        if _top_scope(column):
            stored = rule_input(alias, column.name) if kept_as is None else kept_as[column.name]
            column.replace(exp.column(stored, table=held, quoted=True))
    return mark_read_now(pred)  # REQ-1893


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


def _names_given(
    relation: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov: "GovernanceContext",
    commands: Mapping[str, dict],
) -> list[str] | None:
    """The names of the columns a FROM item gives that calls one of ``commands`` or reads a
    registered table as it is; None for any other."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.stage2 import stored_view_names  # noqa: PLC0415
    from provisa.core.models import queried_name  # noqa: PLC0415

    if not isinstance(relation, exp.Table) or _named_columns(relation):
        return None
    if relation.args.get("pivots") or relation.args.get("joins"):
        return None
    if (command := _command_of(relation, commands)) is not None:
        return [queried_name(c) for c in command.get("output_columns") or []]
    table_id = table_id_of(relation, gov.table_map)
    return None if table_id is None else list(stored_view_names(gov, table_id))


def _given_to_keyed_call(
    definition: str,
    key: str,
    gov: "GovernanceContext",
    commands: Mapping[str, dict],
    transforms: Mapping[str, dict],
    expands: bool = True,
    itself: bool = False,
) -> set[int]:
    """The registered tables given to the call of a code command whose column the output ``key``
    of ``definition`` is, in each row the column of the very row of the call the rest of the row
    was made from: only then does a filter on ``key`` hold the call's rows. The call is a FROM
    item of the definition itself, a projection (:func:`_projection`), and ``key`` is a column of
    it, or one an inner join or the WHERE keeps equal to a column of it. None (the empty set)
    where that is not told. ``itself``: ``key`` is the call's own column of that name alone."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.sql_validator import command_table_arguments  # noqa: PLC0415

    select = named_items(parsed_view(definition), transforms, expands)
    if not _projection(select):
        return set()
    assert isinstance(select, exp.Select)  # _projection admits only a SELECT
    joins = select.args.get("joins") or []
    if any(j.args.get("pivots") for j in joins):
        return set()  # what the join gives is reshaped, every relation of it
    of_items = _names_of_items(select, transforms, expands)
    if of_items is None:
        return set()
    lowered = {name.lower(): command for name, command in commands.items()}
    relations = _relations(select)

    def read_of(column: exp.Expr) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]
        """The FROM item ``column`` is read of."""
        if not isinstance(column, exp.Column):
            return None
        if column.table:
            found = [r for r in relations if _key(r.alias_or_name) == _key(column.table)]
        elif len(relations) == 1:
            found = relations
        else:
            named = _key(column.name)
            found = [
                r for r in relations
                if named in {_key(n) for n in _names_given(r, gov, lowered) or ()}
            ]  # fmt: skip
        return found[0] if len(found) == 1 else None

    outputs = [(name, item.unalias()) for item, names in of_items for name in names]
    for item in select.expressions:
        if not item.is_star:
            continue
        star = item.this if isinstance(item, exp.Column) else item
        if any(star.args.values()):
            return set()  # it leaves out, replaces or renames columns
        for relation in relations if star is item else [read_of(item)]:
            names = None if relation is None else _names_given(relation, gov, lowered)
            if relation is None or names is None:
                return set()
            outputs += [
                (n, exp.column(n, table=relation.alias_or_name, quoted=True)) for n in names
            ]
    keyed = [value for name, value in outputs if _key(name) == _key(key)]
    if len(keyed) != 1 or not isinstance(keyed[0], exp.Column):
        return set()
    if itself and _key(keyed[0].name) != _key(key):
        return set()

    held = [select.args["where"].this] if select.args.get("where") else []
    held += [
        j.args["on"]
        for j in joins
        if j.args.get("on")
        and not (j.args.get("side") or j.args.get("method"))
        and (j.args.get("kind") or "INNER").upper() == "INNER"
    ]
    same: list[exp.Expr] = [keyed[0]]  # pyright: ignore[reportPrivateImportUsage]
    for condition in () if itself else held:
        plain = condition.unnest()
        for test in plain.flatten() if isinstance(plain, exp.And) else [plain]:
            if not isinstance(test, exp.EQ):
                continue
            for side, other in ((test.this, test.expression), (test.expression, test.this)):
                if (
                    isinstance(side, exp.Column)
                    and _key(side.name) == _key(keyed[0].name)
                    and (of := read_of(side)) is not None
                    and of is read_of(keyed[0])
                ):
                    same.append(other)
    for column in same:
        call = read_of(column)
        if not isinstance(call, exp.Table) or call.args.get("pivots"):
            continue
        if (command := _command_of(call, lowered)) is not None:
            ids = (table_id_of(t, gov.table_map) for t in command_table_arguments(call, command))
            return {table_id for table_id in ids if table_id is not None}
    return set()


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
    from provisa.compiler.governed_relation import mark_read_now  # noqa: PLC0415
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
    return mark_read_now(exp.Exists(this=read))  # REQ-1893


def _table_name(table_id: int, gov: "GovernanceContext") -> str:
    """A name the reader's statements give table ``table_id``: its qualified one, else its bare."""
    names = sorted(n for n, tid in gov.table_map.items() if tid == table_id)
    qualified = [n for n in names if "." in n]
    return (qualified or names)[0]


def _as_stored(
    definition: str,
    gov: "GovernanceContext",
    state: Any,
    views: Mapping[str, str],
    commands: Mapping[str, dict],
) -> tuple[Any, ...]:
    """What :func:`output_lineage` reads ``definition`` by, its names those of its build."""
    from provisa.compiler.stage2 import stored_view_column, stored_view_names  # noqa: PLC0415

    return (
        definition,
        gov.table_map,
        lambda table_id: stored_view_names(gov, table_id),
        lambda table_id, column: stored_view_column(gov, table_id, column),
        views,
        getattr(state, "column_transforms", None) or {},
        commands,
    )


def _with_inputs(lineage: Lineage, gov: "GovernanceContext") -> Lineage:
    """``lineage`` with the columns each computed column in it is computed from (REQ-2378)."""
    return lineage.union(
        (table_id, read.name)
        for table_id, column in lineage
        for name, expression in gov.computed_columns.get(table_id, [])
        if name == column
        for read in expression.find_all(exp.Column)
    )


def _backed_keys(
    definition: str,
    keys: Mapping[int, tuple[str, str, str]],
    gov: "GovernanceContext",
    commands: Mapping[str, dict],
    transforms: Mapping[str, dict],
    expands: bool,
) -> dict[str, set[tuple[int, str]]]:
    """The columns of a stored view that are, as the command gives them, the key of a table its
    call is given, of its relationship ``keys`` (:func:`view_keys`)."""
    backed: dict[str, set[tuple[int, str]]] = {}
    for table_id, (_, input_column, view_column) in keys.items():
        if table_id in _given_to_keyed_call(
            definition, view_column, gov, commands, transforms, expands, itself=True
        ):
            backed.setdefault(view_column, set()).add((table_id, input_column))
    return backed


def _derived_from(
    outputs: Collection[str],
    lineage: _Relation,
    named_lineage: _Relation,
    backed: Mapping[str, set[tuple[int, str]]],
    tested_whole: Lineage,
    gov: "GovernanceContext",
) -> dict[str, Lineage]:
    """The columns each registered column of a stored view (``outputs``) is read under the reader's
    masks of: what it derives from (``lineage``). One that is a given table's relationship key
    (``backed``) derives from that key column only, of what the command is given, and from what the
    definition reads beside it by name (``named_lineage``). Each derives too from what the tests
    that chose the rows read of a command (``tested_whole``)."""
    held_as = _held_as(outputs, {o.name for o in lineage.outputs})
    derived = {c: _with_inputs(seen, gov) for c, seen in _by_column(outputs, lineage).items()}
    by_name = _by_column(outputs, named_lineage)
    for view_column, key_columns in backed.items():
        for c, name in held_as.items():
            if name == view_column and key_columns & derived[c]:
                derived[c] = _with_inputs(by_name[c], gov) | frozenset(key_columns)
    return {c: seen | _with_inputs(tested_whole, gov) for c, seen in derived.items()}


def read_lineage(
    view_table_id: int,
    definition: str,
    gov: "GovernanceContext",
    state: Any,
    views: Mapping[str, str],
    commands: Mapping[str, dict],
    *,
    bodies: Collection[exp.Select],
    expands: bool,
) -> dict[str, Lineage]:  # REQ-259
    """The columns each registered column of a stored view is read under the reader's masks of, as
    :func:`reader_rows` puts them over its rows. ``bodies``: the SELECTs whose conditions choose
    the rows the reader is given (``plain_form.require_plain``)."""
    from provisa.compiler.stage2 import approved_join_key  # noqa: PLC0415

    read_by = _as_stored(definition, gov, state, views, commands)

    def joined_by(column: exp.Column) -> bool:
        return approved_join_key(column, gov)

    given = command_inputs(definition, gov.table_map, commands)
    keys = view_keys(view_table_id, given, state.relationships)
    transforms = getattr(state, "column_transforms", None) or {}
    backed = _backed_keys(definition, keys, gov, commands, transforms, expands)
    _, tested_whole = _tested_by(bodies, read_by, joined_by, expands, backed)
    derived = _derived_from(
        [c for c, _ in gov.all_columns.get(view_table_id, [])],
        # Marked: a name that is no column of what it is read of is known for one.
        output_lineage(*read_by, joined_by=joined_by, expands=expands, marked=True),
        output_lineage(*read_by, given=False, joined_by=joined_by, expands=expands, marked=True),
        backed,
        tested_whole,
        gov,
    )
    return {c: seen - {COMPUTED} for c, seen in derived.items()}


def named_lineage(
    view_table_id: int,
    definition: str | exp.Expr,
    gov: "GovernanceContext",
    state: Any,
    commands: Mapping[str, dict],
) -> dict[str, Lineage]:  # REQ-259
    """The columns each registered column of a view that is expanded derives from, of the tables and
    the views its own SQL reads, each found as governance reads it. Of a name that is no column of
    what it is read of it holds :data:`UNREGISTERED`."""
    from provisa.compiler.stage2 import column_read, exposed_names  # noqa: PLC0415

    def read(table_id: int, column: exp.Column) -> str:
        found = column_read(gov, table_id, column.this)
        return column.name if found is None else found

    found = output_lineage(
        definition,
        gov.table_map,
        lambda table_id: {name: c for c, name in exposed_names(gov, table_id).items()},
        read,
        {},
        getattr(state, "column_transforms", None) or {},
        commands,
        marked=True,
    )
    outputs = [c for c, _ in gov.all_columns.get(view_table_id, [])]
    return {c: seen - {COMPUTED} for c, seen in _by_column(outputs, found).items()}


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
    expands: bool = True,
    as_written: Callable[[str | None], str | None] = lambda _view: None,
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
    and equal values of each are one value (:func:`_merged_keys`); any other is refused. One that
    groups by a column masked for the reader is refused (:func:`key_withheld`). One two
    outputs of which are one name ignoring letter case is refused, whatever narrows the reader.
    ``without``: the columns of the view its caller has refused the reader, left out of the read.
    ``expands``: whether an item of the definition may be several columns where the view is built
    (``item_names.expands_items``).
    ``as_written``: the SQL a view's author wrote (``plain_form.Reading``).

    A reader narrowed on anything the view reads reads it only where its definition is in the plain
    form (``plain_form.require_plain``; amended 2026-12-24), and never where a WHERE or an ON of it,
    or of a view it reads, tests a column masked for the reader or hidden from it: the rows there
    are would tell its values. One that tests what a code command gives is masked as that is.

    REQ-2281 (amended 2026-12-23): a hub or values table the reader reads every source of whole
    (``governance.read_whole_by``) narrows nothing the stored rows fold together. To any other,
    each value computed from a hub row's name is masked by that row's source, kept beside it
    (:func:`_named_rows`), and a view folding its rows together is refused naming the hub."""
    from provisa.compiler.stage2 import (  # noqa: PLC0415
        approved_join_key,
        rule_column,
        view_table_ids,
    )
    from provisa.entities.governance import held_names, read_whole_by  # noqa: PLC0415
    from provisa.mv.plain_form import Reading, narrowed_anywhere, require_plain  # noqa: PLC0415
    from provisa.security.masking import (  # noqa: PLC0415
        MaskingRule,
        MaskType,
        mask_expression,
        withholds,
    )

    reading = Reading(gov, state, view_table_id, views, commands, as_written, history, expands)
    bodies = require_plain(view, definition, reading)
    transforms = getattr(state, "column_transforms", None) or {}
    read_by = _as_stored(definition, gov, state, views, commands)

    def with_inputs(lineage: Lineage) -> Lineage:
        return _with_inputs(lineage, gov)

    def joined_by(column: exp.Column) -> bool:
        return approved_join_key(column, gov)

    lineage = output_lineage(*read_by, joined_by=joined_by, expands=expands)
    if history:
        _refuse_one_name(view, lineage.outputs)
    whole = read_whole_by(state, gov.role_id)
    held = reference.alias_or_name
    # A history keeps no input column beside the view's own (``history``).
    kept = [] if history else kept_inputs(definition, gov.table_map, roles_rules(state))
    kept_set = {(alias, column) for alias, _, column in kept}
    reshaped = sorted(
        t
        for t in reshaped_tables(definition, gov.table_map, views, commands) - whole
        if t in gov.rls_rules
    )
    if reshaped:
        raise RowRuleUnheld(
            f"[V003] This role's row rule on table {_table_name(reshaped[0], gov)!r} cannot "
            f"filter view {view!r}: the view reshapes its rows with a PIVOT or an UNPIVOT"
        )
    filters: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    # Each read of a table its rule filters, counted: a table read beside it a second time (a
    # derived table, a LATERAL, a CTE, a view) is read unfiltered there.
    filtered: Counter[int] = Counter()
    for alias, table_id in rule_inputs(definition, gov.table_map):
        rule = gov.rls_rules.get(table_id)
        if rule is None:
            continue
        columns = sorted(rule_columns(rule))
        if history:
            beside = {
                c: stored_beside(definition, table_id, c, gov, views, commands, transforms, expands)
                for c in columns
            }
            lacking = [c for c, output in beside.items() if output is None]
            if lacking and table_id in whole:
                continue
            if lacking:
                raise RowRuleUnheld(
                    f"[V003] View {view!r} keeps no history of input {', '.join(lacking)} that "
                    f"this role's row rule on its input {alias!r} reads"
                )
            kept_as = {c: output for c, output in beside.items() if output is not None}
            filters.append(_reader_filter(rule, alias, table_id, held, gov, kept_as))
            filtered[table_id] += 1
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
        filtered[table_id] += 1
    grouped = _grouped(definition, gov) if history else None
    if grouped is not None and grouped.table_id not in whole:
        rule = gov.rls_rules.get(grouped.table_id)
        if rule is not None:
            read_as = {c: rule_column(gov, grouped.table_id, c) for c in rule_columns(rule)}
            merged = _merged_keys(grouped, state)
            why = (
                "it reads more than the group keys the view's kept history holds"
                if not grouped.holds(rule, read_as.values())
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
            kept_as = {c: grouped.held[column][0] for c, column in read_as.items()}
            filters.append(
                _reader_filter(rule, grouped.alias, grouped.table_id, held, gov, kept_as)
            )
            filtered[grouped.table_id] += 1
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
            # One relationship ties one read the command is given to the view's key, where the
            # key is that call's column.
            if table_id in _given_to_keyed_call(
                definition, view_column, gov, commands, transforms, expands
            ):
                filtered[table_id] += 1
    reads = table_reads(definition, gov.table_map, views, commands)
    inputs = set(reads)
    named: dict[int, _Named] = {}
    for table_id in sorted(inputs - whole):
        if not held_names(gov, table_id):
            continue
        rows = _named_rows(definition, table_id, gov, views, commands, transforms, history, expands)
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
    for table_id in sorted(inputs - whole):
        if table_id in gov.rls_rules and reads[table_id] > filtered[table_id]:
            raise PermissionError(
                f"[V003] This role's row rule on table {_table_name(table_id, gov)!r} cannot "
                f"filter view {view!r}: "
                + (
                    "it reads that table again where its stored rows carry no values of its columns"
                    if filtered[table_id]
                    else "its stored rows carry no values of that table's columns"
                )
            )

    backed = _backed_keys(definition, keys, gov, commands, transforms, expands)
    tested, tested_whole = _tested_by(bodies, read_by, joined_by, expands, backed)
    chosen = tested | rows_chosen_by(*read_by, joined_by=joined_by, expands=expands)
    for table_id, column in sorted(with_inputs(chosen)):
        # The rows were chosen as they were stored, by the column itself and by no fake of it. A
        # name shown by its source is judged with the rows it is stored in (REQ-2281).
        entry = gov.masking_rules.get((table_id, column))
        if entry and not withholds(entry[0]):
            raise PermissionError(
                f"[V005] Column {column!r} is masked and may not appear in a WHERE, ON or "
                f"HAVING clause of view {view!r}"
            )
    # What the outputs derive from by name: less what a code command is given with a whole table.
    named_lineage = output_lineage(*read_by, given=False, joined_by=joined_by, expands=expands)
    by_name = with_inputs(named_lineage.everything | tested)
    outputs = [c for c, _ in gov.all_columns.get(view_table_id, [])]
    held_as = _held_as(outputs, {o.name for o in lineage.outputs})
    derived = _derived_from(outputs, lineage, named_lineage, backed, tested_whole, gov)
    read_views = set(view_table_ids(gov.table_map, views).values())

    def hidden(table_id: int, column: str) -> bool:
        """Whether a table or view the definition reads hides ``column`` from the reader. The
        V-rules, which read the definition down to its tables, name a column as the reader's own
        surface does, not as the build did. Left to them: a table a code command is given whole,
        no column of which is named, and a name the table registers no column by."""
        if (table_id, column) in gov.computed_withheld:
            return True  # REQ-2278, REQ-2378
        visible = gov.visible_columns.get(table_id)
        if visible is None or column in visible:
            return False
        registered = any(c == column for c, _ in gov.all_columns.get(table_id, []))
        return table_id in read_views or (registered and (table_id, column) in by_name)

    def given_hidden(table_id: int, column: str) -> bool:
        """Whether a table a code command is given whole holds ``column``, hidden from the reader:
        what the command gives may tell its values."""
        visible = gov.visible_columns.get(table_id)
        return (
            visible is not None
            and column not in visible
            and any(c == column for c, _ in gov.all_columns.get(table_id, []))
        )

    for table_id, column in sorted(with_inputs(tested)):
        if hidden(table_id, column):
            raise PermissionError(f"[V003] Column {column!r} is not visible to this role")

    narrowed = bool(bodies) or narrowed_anywhere(reading)
    items: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    for physical, dtype in gov.all_columns.get(view_table_id, []):
        name = held_as[physical]
        if physical in without:
            continue
        value: exp.Expr = exp.column(name, table=held, quoted=True)  # pyright: ignore[reportPrivateImportUsage]
        derived_from = derived[physical]
        if UNPLACED in derived_from and narrowed:
            raise PermissionError(
                f"[V003] Column {name!r} of view {view!r} is computed from what no registered "
                "table is known to have given, which this role's rules cannot be held on"
            )
        for table_id, column in sorted(derived_from):
            if hidden(table_id, column):
                raise PermissionError(f"[V003] Column {column!r} is not visible to this role")
            if given_hidden(table_id, column):
                value = mask_expression(MaskingRule(MaskType.constant, value=None), value, dtype)
                continue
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
                    definition,
                    table_id,
                    rule.source_column,
                    gov,
                    views,
                    commands,
                    transforms,
                    expands,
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
        items.append(exp.alias_(value, physical, quoted=True))
    from provisa.compiler.rls import all_of  # noqa: PLC0415

    stored_table = reference.copy()
    stored_table.set("alias", exp.TableAlias(this=exp.to_identifier(held)))
    read = exp.select(*items).from_(stored_table)
    where = all_of(filters)
    return _read_as_stored(read if where is None else read.where(where), held)


def _tested_by(
    bodies: Iterable[exp.Select],
    read_by: tuple[Any, ...],
    joined_by: Callable[[exp.Column], bool],
    expands: bool,
    backed: Mapping[str, Collection[tuple[int, str]]],
) -> tuple[Lineage, Lineage]:
    """What the WHERE and each ON of ``bodies`` (``plain_form.require_plain``) test: the registered
    columns they read by name, and what is read of a code command, which is of every column of what
    it is given; less the keys of registered relationships (``joined_by``). ``read_by``: what
    :func:`output_lineage` reads a definition by. ``backed``: the keys a command gives by name."""
    from provisa.mv.plain_form import conditions  # noqa: PLC0415

    by_name, whole = _NOTHING, _NOTHING
    for at, body in enumerate(bodies):
        keys = {}
        for item in body.expressions if at == 0 else ():
            if item.is_star or isinstance(item.unalias(), exp.Column):
                said = [*backed] if item.is_star else [n for n in backed if n == _said(item)]
                keys |= {_key(n): (item, backed[n]) for n in said}
        tested: list[exp.Column] = []
        of_rows: list[exp.Column] = []
        for column in (c for test in conditions(body) for c in test.find_all(exp.Column)):
            if joined_by(column):
                continue
            tested.append(column)
            item, key = keys.get(_key(column.name), (None, ()))
            if item is not None and (item.is_star or item.unalias() == column):
                whole |= frozenset(key)
            else:
                of_rows.append(column)
        for columns, given in ((tested, False), (of_rows, True)):
            if not columns:
                continue
            read = body.copy()
            for clause in ("where", "group", "order"):
                read.set(clause, None)
            read.set(
                "expressions",
                [exp.alias_(c.copy(), f"tested_{i}", quoted=True) for i, c in enumerate(columns)],
            )
            found = output_lineage(
                read,
                *read_by[1:],
                given=given,
                expands=expands,
            ).everything
            if given:
                whole |= found
            else:
                by_name |= found
    return by_name, whole - by_name


def _read_as_stored(read: exp.Select, held: str) -> exp.Select:  # pyright: ignore[reportPrivateImportUsage]
    """``read``, each column in it of the stored rows (under ``held``) marked as named by the name
    they hold it under, so the lowering of published names reads none as the column another of the
    view's is published by the name of (REQ-039, REQ-2131)."""
    for column in read.find_all(exp.Column):
        if column.table == held:
            column.meta[RULE_NAME_AS_JUDGED] = True
    return read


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
