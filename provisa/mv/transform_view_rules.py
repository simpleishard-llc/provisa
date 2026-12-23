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

import functools
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from provisa.compiler.sql_types import key_list
from provisa.compiler.view_expand import parsed_view, view_of
from provisa.core.read_refusal import ReadRefused

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.mv.models import MVDefinition

#: Where a kept input column is stored: the input's alias in the definition, then the column.
_RULE_INPUT = "__rule_input_{alias}__{column}"
RULE_INPUT_PREFIX = "__rule_input_"

#: An output's lineage: the (table id, column name as the definition reads it) it derives from.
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


def _projection(select: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether each row of ``select`` is one row of its inputs: a stored row then carries the
    input values a row rule reads. An aggregate, a DISTINCT or a set operation folds input rows
    together, so no input value belongs to its output row. A window, a LIMIT, an OFFSET or a FETCH
    is computed over every input row, those a reader's row rule removes among them, so its stored
    rows are no projection either: a rule over them is refused, as over an aggregate (REQ-2131)."""
    if not isinstance(select, exp.Select):
        return False
    if select.args.get("group") or select.args.get("having") or select.args.get("distinct"):
        return False
    if select.args.get("limit") is not None or select.args.get("offset") is not None:
        return False  # a FETCH is held as the limit
    return not any(e.find(exp.AggFunc, exp.Window) for e in select.expressions)


def _relations(select: exp.Select) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """Each relation ``select`` reads, in order, one joined inside another's join among them
    (``a JOIN b JOIN c ON ... ON ...``, which sqlglot holds under ``b``)."""
    origin = select.args.get("from_")
    pending = [origin.this] if origin is not None else []
    pending += [j.this for j in select.args.get("joins") or []]
    found: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    while pending:
        relation = pending.pop(0)
        found.append(relation)
        pending = [j.this for j in relation.args.get("joins") or []] + pending
    return found


def rule_inputs(definition: str, table_map: Mapping[str, int]) -> list[tuple[str, int]]:
    """(alias, table id) of each registered table the definition's rows are rows of: a table its
    own FROM or a join reads, when it is a projection (:func:`_projection`), by the name it is read
    by as PostgreSQL folds it. A table read anywhere else -- inside a derived table, a subquery,
    another view -- is none of these, nor one given an alias column list: its columns are read by
    other names."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415

    select = parsed_view(definition)
    if not _projection(select) or untraced_form(select) is not None:
        # A form the trace does not read may choose or fold the rows.
        return []
    assert isinstance(select, exp.Select)  # _projection admits only a SELECT
    found: list[tuple[str, int]] = []
    for relation in _relations(select):
        if not isinstance(relation, exp.Table) or _column_list(relation):
            continue
        table_id = table_id_of(relation, table_map)
        if table_id is not None:
            found.append((_alias_of(relation), table_id))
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

#: A relation's outputs, in order, each by the name it is exposed under with its lineage. A
#: relation may expose a name twice: a reference to it is read as every one of them.
Outputs = list[tuple[str, Lineage]]


#: What the trace reads of each node of a definition whose arguments it reads by name: every
#: argument of the node sqlglot fills in that is not listed is refused (:func:`untraced_form`),
#: so a clause the trace does not know, one a later sqlglot adds among them, is never read as if
#: it were not there. A value expression is no such node: it is read by walking it, every column
#: in it.
_READ: dict[type, frozenset[str]] = {
    exp.Select: frozenset(
        {
            "distinct",
            "expressions",
            "from_",
            "group",
            "having",
            "joins",
            "limit",
            "offset",
            "order",
            "where",
            "windows",
            "with_",
        }
    ),
    **dict.fromkeys(
        (exp.Union, exp.Except, exp.Intersect),
        frozenset({"this", "expression", "distinct", "limit", "offset", "order", "with_"}),
    ),
    exp.Subquery: frozenset({"this", "alias"}),
    exp.From: frozenset({"this"}),
    # ONLY reads the columns of the table it names; ROWS FROM and WITH ORDINALITY are refused by
    # name where they are read (:meth:`_Lineage._source`).
    exp.Table: frozenset({"this", "db", "catalog", "alias", "only", "ordinality", "rows_from"}),
    exp.Join: frozenset({"this", "on", "using", "method", "side", "kind"}),
    exp.Lateral: frozenset({"this", "alias", "ordinality"}),
    exp.Unnest: frozenset({"expressions", "alias", "offset"}),
    exp.Values: frozenset({"expressions", "alias"}),
    exp.TableAlias: frozenset({"this", "columns"}),
    exp.With: frozenset({"expressions", "recursive"}),
    # MATERIALIZED says how a CTE is computed, never what.
    exp.CTE: frozenset({"this", "alias", "materialized"}),
    exp.Star: frozenset(),
    exp.Column: frozenset({"this", "table", "db", "catalog"}),
    exp.Where: frozenset({"this"}),
    exp.Having: frozenset({"this"}),
    exp.Group: frozenset({"expressions"}),
    exp.Distinct: frozenset({"on", "expressions"}),
    exp.Order: frozenset({"this", "expressions"}),
    exp.Ordered: frozenset({"this", "desc", "nulls_first"}),
    exp.Limit: frozenset({"this", "expression", "offset", "limit_options"}),
    exp.Fetch: frozenset({"count", "direction", "limit_options"}),
    exp.Offset: frozenset({"this", "expression"}),
    exp.Window: frozenset({"this", "alias", "partition_by", "order", "spec", "over", "first"}),
    # A statement's own parameter names no column the trace knows (sqlglot reads PostgreSQL's
    # operator ``@ x`` as one).
    exp.Parameter: frozenset(),
    exp.Placeholder: frozenset(),
    exp.SessionParameter: frozenset(),
    exp.Pivot: frozenset(),
}

#: The values read of an argument that says how a join joins: each other one (SEMI, ANTI) gives
#: the join other columns than both its sides'.
_READ_VALUES: dict[tuple[type, str], frozenset[str]] = {
    (exp.Join, "method"): frozenset({"NATURAL", "ASOF"}),
    (exp.Join, "side"): frozenset({"LEFT", "RIGHT", "FULL"}),
    (exp.Join, "kind"): frozenset({"INNER", "OUTER", "CROSS"}),
}

#: Where a ``*`` is read: a select list, ``t.*`` and ``count(*)``.
_STAR_HOLDERS = (exp.Select, exp.Column, exp.Count)

#: Where a bare word is a word of the grammar and no column's name: a unit, a named argument.
_WORD_HOLDERS = (exp.Extract, exp.IntervalSpan, exp.Kwarg)


def _unread_arguments(node: exp.Expr) -> list[str]:  # pyright: ignore[reportPrivateImportUsage]
    """The arguments ``node`` holds that the trace does not read (:data:`_READ`). An argument
    sqlglot leaves out, or holds as None, False or an empty list, is not written."""
    read = _READ.get(type(node))
    if read is None:
        # Another query than those the trace reads: nothing of it is read.
        return ["this"] if isinstance(node, exp.Query) else []
    found: list[str] = []
    for name, value in node.args.items():
        if value is None or value is False or value == []:
            continue
        allowed = _READ_VALUES.get((type(node), name))
        if name not in read or (allowed is not None and str(value).upper() not in allowed):
            found.append(name)
    return found


def untraced_form(tree: exp.Expr) -> str | None:  # pyright: ignore[reportPrivateImportUsage]
    """The first of :func:`untraced_forms`; None when the trace reads every form of ``tree``."""
    return next(untraced_forms(tree), None)


def untraced_forms(tree: exp.Expr) -> Iterator[str]:  # pyright: ignore[reportPrivateImportUsage]
    """Each form in ``tree`` the trace does not read, as a refusal names it: an argument of a node
    it reads by name (:data:`_READ`), a ``*`` or a bare word where neither stands for what it
    knows."""
    for node in tree.walk():
        for unread in _unread_arguments(node):
            if isinstance(node, (exp.Table, exp.Subquery)) and unread == "joins":
                yield "a nested or a parenthesized join"
                continue
            said = unread.strip("_").replace("_", " ").upper()
            yield f"{said} ({type(node).__name__})"
        if isinstance(node, exp.Star) and not isinstance(node.parent, _STAR_HOLDERS):
            yield f"* ({type(node.parent).__name__})"
        if (
            isinstance(node, exp.Var)
            and node.arg_key != "unit"
            and not isinstance(node.parent, _WORD_HOLDERS)
        ):
            yield f"{node.name} ({type(node.parent).__name__})"


def _given_names(select: exp.Select) -> dict[str, list[exp.Alias]]:
    """The items of ``select``'s list by the name each is given, lower-cased, but one that gives a
    column its own name (:func:`_own_column`). PostgreSQL reads that name elsewhere in the SELECT
    as an input column's, or one's of a query around it; an engine with lateral aliases as the
    output's -- DuckDB where no relation of the SELECT has it, ClickHouse before one that has."""
    relations = {_alias_of(relation).lower() for relation in _relations(select)}
    found: dict[str, list[exp.Alias]] = {}
    for item in select.expressions:
        if isinstance(item, exp.Alias) and not _own_column(item, relations):
            found.setdefault(item.alias.lower(), []).append(item)
    return found


def _within(node: exp.Expr, holder: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``node`` is in the tree under ``holder``."""
    current: exp.Expr | None = node  # pyright: ignore[reportPrivateImportUsage]
    while current is not None and current is not holder:
        current = current.parent
    return current is holder


def _own_column(item: exp.Alias, relations: Collection[str]) -> bool:
    """Whether ``item`` gives a column its own name: one read unqualified, or from one of the
    ``relations`` of the SELECT itself."""
    held = item.this
    return (
        isinstance(held, exp.Column)
        and held.name.lower() == item.alias.lower()
        and (not held.table or held.table.lower() in relations)
    )


#: Why a form of :func:`untraced_forms` is refused.
_UNREAD = "a form the trace does not read"


@functools.lru_cache(maxsize=1024)
def _forms_of(definition: str) -> tuple[str, ...]:
    """:func:`untraced_forms` of ``definition``, read once per text."""
    return tuple(untraced_forms(_written_tree(definition)))


@functools.lru_cache(maxsize=4096)
def _refused_form(definition: str) -> tuple[str, str] | None:
    """The form in ``definition`` the trace refuses (:func:`untraced_form`), and why, as a refusal
    says them; None when it reads every one. Read once per text."""
    form = next(iter(_forms_of(definition)), None)
    return None if form is None else (form, _UNREAD)


class ViewOutputUntraced(PermissionError):
    """A stored view whose definition reads a name that resolves to no column it reads: what an
    output computed from it is computed from cannot be traced, so no mask on it can be known to
    hold (REQ-2131). Refused by name, never read unmasked."""

    def __init__(self, view: str, said: str) -> None:
        super().__init__(
            f"[V003] View {view!r} reads {said!r}, which resolves to nothing it reads: what its "
            "outputs are computed from cannot be traced"
        )
        self.params = {"view": view, "name": said}


class ViewRelationUntraced(ViewOutputUntraced):
    """A stored view whose definition reads a relation whose columns are not known by name (a
    function of unknown columns, ``ROWS FROM``, ``WITH ORDINALITY``, a parenthesized join, more
    column names than columns): a name read from it cannot be bound as PostgreSQL binds it, so it
    is refused by name, never bound to an outer relation's column (REQ-2131)."""

    def __init__(self, view: str, said: str, why: str) -> None:
        PermissionError.__init__(
            self,
            f"[V003] View {view!r} reads {said!r}, {why}: what its outputs are computed from "
            "cannot be traced",
        )
        self.params = {"view": view, "name": said}


#: The type name PostgreSQL names a cast's output by, where it differs from the type as written.
_CAST_NAMES: dict[Any, str] = {
    exp.DataType.Type.INT: "int4",
    exp.DataType.Type.BIGINT: "int8",
    exp.DataType.Type.SMALLINT: "int2",
    exp.DataType.Type.FLOAT: "float4",
    exp.DataType.Type.DOUBLE: "float8",
    exp.DataType.Type.BOOLEAN: "bool",
    exp.DataType.Type.DECIMAL: "numeric",
    exp.DataType.Type.CHAR: "bpchar",
}


#: The meta key a function call's name as written is kept under (:func:`_named_view`).
_WRITTEN = "written_name"


#: The meta key of a call's name as the token that calls it writes it, folded as PostgreSQL
#: folds it (:func:`_written_tree`): kept for every call written ``name(...)``, those sqlglot
#: builds by a parser of its own (``initcap`` as Initcap) among them.
_CALLED = "called_name"
#: The meta key of a call's arguments as written (:func:`_written_tree`): each the expression
#: its tokens parse to alone (None where they parse to none, which no overload is known to take);
#: None for a call written in a form of PostgreSQL's grammar (``substring(a FROM 1)``), which
#: calls pg_catalog's function.
_ARGUMENTS = "written_arguments"
#: The meta key of the type of each written argument (:func:`_named_view`): pg_type's oid, or
#: None where the definition does not say it.
_ARGUMENT_TYPES = "argument_types"
#: The meta key of whether a call's last argument is written ``VARIADIC``.
_SPREAD = "variadic_spread"

#: The words a call of these names is written with in a form of PostgreSQL's grammar
#: (gram.y's func_expr_common_subexpr), which always calls pg_catalog's function
#: (SystemFuncName): ``extract(year FROM d)``, ``position('a' IN s)``, ``substring(s FROM 1 FOR
#: 2)``, ``overlay(s PLACING 'x' FROM 1)``, ``normalize(s, NFC)``.
_GRAMMAR_FORMS = {
    "extract": frozenset({"FROM"}),
    "position": frozenset({"IN"}),
    "substring": frozenset({"FROM", "FOR", "SIMILAR"}),
    "overlay": frozenset({"PLACING", "FROM", "FOR"}),
    "normalize": frozenset({"NFC", "NFD", "NFKC", "NFKD"}),
}


def _split_arguments(tokens: list, opened: int) -> list[list]:  # noqa: ANN001
    """The tokens of each argument of the call whose ``(`` is ``tokens[opened]``, split at its
    commas outside any bracket."""
    from sqlglot.tokens import TokenType  # noqa: PLC0415

    opening = (TokenType.L_PAREN, TokenType.L_BRACKET, TokenType.L_BRACE)
    closing = (TokenType.R_PAREN, TokenType.R_BRACKET, TokenType.R_BRACE)
    parts: list[list] = [[]]
    depth = 0
    for token in tokens[opened + 1 :]:
        if token.token_type in closing:
            if depth == 0:
                break
            depth -= 1
        elif token.token_type in opening:
            depth += 1
        elif token.token_type == TokenType.COMMA and depth == 0:
            parts.append([])
            continue
        parts[-1].append(token)
    return [] if parts == [[]] else parts


def _top_level(part: list) -> list[int]:  # noqa: ANN001
    """The index of each token of argument ``part`` outside any bracket."""
    from sqlglot.tokens import TokenType  # noqa: PLC0415

    found, depth = [], 0
    for index, token in enumerate(part):
        if token.token_type in (TokenType.L_PAREN, TokenType.L_BRACKET, TokenType.L_BRACE):
            depth += 1
        elif token.token_type in (TokenType.R_PAREN, TokenType.R_BRACKET, TokenType.R_BRACE):
            depth -= 1
        elif depth == 0:
            found.append(index)
    return found


def _written_arguments(
    name: str, tokens: list, opened: int, definition: str
) -> tuple[tuple[exp.Expr | None, ...] | None, bool]:  # pyright: ignore[reportPrivateImportUsage]
    """The arguments a call of ``name`` whose ``(`` is ``tokens[opened]`` is written with, each
    the expression its tokens parse to alone (:func:`_written_parser`, so a call in it keeps its
    own; None where they parse to none, which no overload is known to take), and
    whether the last is written ``VARIADIC``; None for a form of PostgreSQL's grammar
    (:data:`_GRAMMAR_FORMS`). An aggregate's DISTINCT or ALL and its ORDER BY are no argument;
    ``count(*)`` takes none; a named argument (``a => 1``) is its value."""
    from sqlglot.dialects.postgres import Postgres  # noqa: PLC0415
    from sqlglot.errors import ParseError  # noqa: PLC0415
    from sqlglot.tokens import TokenType  # noqa: PLC0415

    parts = _split_arguments(tokens, opened)
    words = _GRAMMAR_FORMS.get(name)
    if words is not None and any(
        part[index].token_type != TokenType.STRING and part[index].text.upper() in words
        for part in parts
        for index in _top_level(part)
    ):
        return None, False
    spread = False
    written: list[exp.Expr | None] = []  # pyright: ignore[reportPrivateImportUsage]
    for index, part in enumerate(parts):
        if index == 0 and part and part[0].token_type in (TokenType.DISTINCT, TokenType.ALL):
            part = part[1:]
        ordered = [i for i in _top_level(part) if part[i].token_type == TokenType.ORDER_BY]
        if ordered:
            part = part[: ordered[0]]
        if part and part[0].token_type == TokenType.VARIADIC:
            spread, part = True, part[1:]
        if len(part) > 1 and part[1].token_type in (TokenType.FARROW, TokenType.COLON_EQ):
            part = part[2:]
        if [t.token_type for t in part] == [TokenType.STAR]:
            continue  # count(*): pg_proc's count() of no argument
        try:
            parsed = _written_parser()(dialect=Postgres()).parse(part, definition)
        except ParseError:
            # Tokens no expression is read from (a keyword of a form of PostgreSQL's grammar
            # under a name that has none): the call resolves to no overload (:func:`_overloaded`).
            parsed = []
        written.append(parsed[0] if parsed else None)
    return tuple(written), spread


@functools.lru_cache(maxsize=1)
def _written_parser() -> type:
    """PostgreSQL's sqlglot parser, keeping on each call written ``name(...)`` the name and the
    arguments it is written with (:data:`_CALLED`, :data:`_ARGUMENTS`), which the node sqlglot
    builds for it need not keep (``initcap(a, b)`` is Initcap of a alone)."""
    from sqlglot.dialects.postgres import Postgres  # noqa: PLC0415
    from sqlglot.tokens import TokenType  # noqa: PLC0415

    class _WrittenParser(Postgres.Parser):  # type: ignore[misc,valid-type]
        def _parse_function_call(  # noqa: ANN202
            self,
            functions=None,  # noqa: ANN001
            anonymous=False,  # noqa: ANN001
            optional_parens=True,  # noqa: ANN001
            any_token=False,  # noqa: ANN001
        ):
            at = self._index
            call = super()._parse_function_call(functions, anonymous, optional_parens, any_token)
            tokens = self._tokens
            if (
                call is None
                or at + 1 >= len(tokens)
                or tokens[at + 1].token_type != TokenType.L_PAREN
            ):
                return call
            node = call
            while isinstance(node, (exp.Window, exp.Filter, exp.WithinGroup)):
                node = node.this
            written = tokens[at]
            name = (
                written.text if written.token_type == TokenType.IDENTIFIER else written.text.lower()
            )
            node.meta[_CALLED] = name
            node.meta[_ARGUMENTS], node.meta[_SPREAD] = _written_arguments(
                name, tokens, at + 1, self.sql
            )
            return call

    return _WrittenParser


@functools.lru_cache(maxsize=4096)
def _written_tree(definition: str) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``definition`` parsed as :func:`parsed_view` parses it, each call written ``name(...)``
    keeping the name and arguments written (:func:`_written_parser`). Parsed once per text."""
    from sqlglot.dialects.postgres import Postgres  # noqa: PLC0415
    from sqlglot.errors import ParseError  # noqa: PLC0415

    dialect = Postgres()
    # REQ-913: admin-rule a view's definition is the administrator's SQL, read once and cached by its text.
    parsed = _written_parser()(dialect=dialect).parse(dialect.tokenize(definition), definition)
    if not parsed or parsed[0] is None:
        raise ParseError(f"No expression was parsed from '{definition}'")
    # As sqlglot.parse_one reads several statements.
    return exp.Block(expressions=parsed) if len(parsed) > 1 else parsed[0]


def _named_view(definition: str, types: "_Types | None" = None) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``definition`` parsed (:func:`_written_tree`), each function call holding the name it is
    written by, read from the definition at the position sqlglot keeps for the call's name: a
    function's, and a call sqlglot builds as no function (``glob(a, b)`` as Glob); and each call
    written ``name(...)`` the type of each argument it is written with (:data:`_ARGUMENT_TYPES`),
    as ``types`` reads it."""
    from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

    tree = _written_tree(definition).copy()
    named = _built_by_name()[1]
    for call in tree.find_all(exp.Func, *named):
        start, end = call.meta.get("start"), call.meta.get("end")
        if isinstance(start, int) and isinstance(end, int):
            written = definition[start : end + 1]
            quoted = written.startswith('"') and written.endswith('"')
            call.meta[_WRITTEN] = folded_name(exp.to_identifier(written.strip('"'), quoted=quoted))
    read = types if types is not None else _Types()
    read.hold(tree)
    for call in tree.walk():
        if call.meta.get(_ARGUMENTS) is not None:
            call.meta[_ARGUMENT_TYPES] = read.given(call)
    return tree


def _sqlglot_name(function: str) -> str | None:
    """The name sqlglot names an unaliased call of ``function`` by, where it reads the call by a
    parser of its own (``date_part`` as Extract, ``position`` as StrPosition) and keeps no
    position of the name written: what :func:`_figured` names such an output. None when sqlglot
    reads no call of that name as one of its own."""
    call = _parser_calls().get(function.lower())
    return None if call is None else _figured(call)[0]


@functools.lru_cache(maxsize=1)
def _parser_calls() -> dict[str, exp.Func]:
    """Each function name sqlglot's PostgreSQL parser reads by a parser of its own, keeping no
    position of the name written, with a call of it as that parser builds it."""
    import sqlglot  # noqa: PLC0415
    from sqlglot.dialects.postgres import Postgres  # noqa: PLC0415
    from sqlglot.errors import ParseError  # noqa: PLC0415

    found: dict[str, exp.Func] = {}
    for name in Postgres.Parser.FUNCTION_PARSERS:
        for arguments in ("a", "a, b", "a, b, c"):
            try:
                # REQ-913: template a call of a function sqlglot itself names, parsed once.
                call = sqlglot.parse_one(name + "(" + arguments + ")", read="postgres")
            except ParseError:
                continue  # this parser takes another number of arguments: the next is tried
            if isinstance(call, exp.Func) and "start" not in call.meta:
                found[name.lower()] = call
            break
    return found


def _figured(node: exp.Expr) -> tuple[str, int]:  # pyright: ignore[reportPrivateImportUsage]
    """The name PostgreSQL gives an unaliased output (its parser's ``FigureColname``), with how
    strongly: 2 a column's or function's name, 1 a fallback a cast over it overrides, 0 none."""
    from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

    if isinstance(node, exp.Column):
        return (folded_name(node.this), 2) if isinstance(node.this, exp.Identifier) else ("", 0)
    if isinstance(node, exp.Paren):
        return _figured(node.this)
    if isinstance(node, (exp.Cast, exp.TryCast)):
        name, strength = _figured(node.this)
        if strength > 1:
            return name, strength
        kind = node.to.this
        named: str = _CAST_NAMES[kind] if kind in _CAST_NAMES else str(kind.value).lower()
        return named, 1
    if isinstance(node, exp.Window):
        return _figured(node.this)
    if isinstance(node, exp.Subquery):
        query = node.this
        while isinstance(query, exp.SetOperation):
            query = query.left
        if isinstance(query, exp.Select) and query.expressions:
            name = output_name(query.expressions[0])
            return (name, 2) if name != "?column?" else ("", 0)
        return "", 0
    if isinstance(node, exp.Exists):
        return "exists", 2
    if isinstance(node, exp.Case):
        return "case", 1
    if isinstance(node, exp.Array):
        return "array", 2
    if isinstance(node, exp.Anonymous):
        return node.name.lower(), 2
    if _WRITTEN in node.meta:
        # The function's name as the definition writes it (pow, substr, now, glob): PostgreSQL
        # names the output by it, where sqlglot reads the call as one of its own (Pow, Glob).
        return node.meta[_WRITTEN], 2
    if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func):
        return _figured(node.expression)  # a schema-qualified call: named by its function
    if isinstance(node, exp.Binary):
        return "", 0  # an operator, ->> among them (sqlglot reads it as a function)
    if isinstance(node, exp.Func):
        return node.sql_name().lower(), 2
    return "", 0


def output_name(item: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    """The name a select list item gives its output, as PostgreSQL names and folds it: its alias,
    else the name its expression figures (:func:`_figured`), else ``?column?``."""
    from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

    if isinstance(item, exp.Alias):
        return folded_name(item.args.get("alias"))
    return _figured(item)[0] or "?column?"


def _function_name(call: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    """The name of a function read as a relation, as written."""
    if isinstance(call, exp.Unnest):
        return "unnest"
    if isinstance(call, (exp.ExplodingGenerateSeries, exp.GenerateSeries)):
        return "generate_series"
    if isinstance(call, exp.JSONTable):
        return "json_table"
    if isinstance(call, exp.XMLTable):
        return "xmltable"
    if isinstance(call, exp.Anonymous):
        return call.name.lower()
    if isinstance(call, exp.Func):
        return call.sql_name().lower()
    return call.key


def _alias_of(relation: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    """The name ``relation`` is read by in its scope, as PostgreSQL folds it: an unaliased
    function's is the function's name."""
    from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

    alias = relation.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.this is not None:
        return folded_name(alias.this)
    if isinstance(relation, exp.Table) and isinstance(relation.this, exp.Identifier):
        return folded_name(relation.this)
    call = relation.this if isinstance(relation, (exp.Table, exp.Lateral)) else relation
    if isinstance(call, exp.Func):
        return _function_name(call)
    return relation.alias_or_name.lower()


def _column_list(relation: exp.Expr) -> list[exp.Identifier]:  # pyright: ignore[reportPrivateImportUsage]
    """The alias column list ``relation`` is given (``AS s(a, b)``, or a column definition
    list's names, ``AS r(a int, b text)``), empty when none."""
    alias = relation.args.get("alias")
    if not isinstance(alias, exp.TableAlias):
        return []
    return [n.this if isinstance(n, exp.ColumnDef) else n for n in alias.args.get("columns") or []]


def _defines_columns(relation: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``relation`` is given a column definition list: every column of its record."""
    alias = relation.args.get("alias")
    columns = (alias.args.get("columns") or []) if isinstance(alias, exp.TableAlias) else []
    return any(isinstance(n, exp.ColumnDef) for n in columns)


#: Set-returning functions of more than one column, by name: their columns' names.
_FUNCTION_COLUMNS = {
    "json_each": ("key", "value"),
    "jsonb_each": ("key", "value"),
    "json_each_text": ("key", "value"),
    "jsonb_each_text": ("key", "value"),
}

#: Set-returning functions of one column of a scalar type: PostgreSQL names it by the relation's
#: alias, else by the function.
_SCALAR_FUNCTIONS = frozenset(
    {
        "unnest",
        "generate_series",
        "generate_subscripts",
        "json_array_elements",
        "jsonb_array_elements",
        "json_array_elements_text",
        "jsonb_array_elements_text",
        "json_object_keys",
        "jsonb_object_keys",
        "jsonb_path_query",
        "regexp_matches",
        "regexp_split_to_table",
        "string_to_table",
    }
)

#: PostgreSQL's functions its grammar writes, not pg_proc (gram.y's func_expr_common_subexpr, the
#: SQL/JSON aggregates, ``ARRAY(subquery)`` and ``ROW(...)``): each returns one value for each row
#: (or group) it is given. ``json_table`` (PostgreSQL 17's grammar) is read only as a relation,
#: as ``xmltable`` is.
_GRAMMAR_FUNCTIONS = frozenset(
    {
        "coalesce",
        "nullif",
        "greatest",
        "least",
        "xmlconcat",
        "xmlelement",
        "xmlexists",
        "xmlforest",
        "xmlparse",
        "xmlpi",
        "xmlroot",
        "xmlserialize",
        "json",
        "json_array",
        "json_arrayagg",
        "json_exists",
        "json_object",
        "json_objectagg",
        "json_query",
        "json_scalar",
        "json_serialize",
        "json_value",
        "json_table",
        "merge_action",
        "grouping",
        "treat",
        "trim",
        "cast",
        "array",
        "row",
    }
)


@functools.lru_cache(maxsize=1)
def _postgres_functions() -> tuple[frozenset[str], frozenset[str]]:
    """PostgreSQL's own functions, by name: pg_catalog's as PostgreSQL 17's pg_proc lists them,
    and its grammar's. First those none of whose overloads returns a set (``proretset``), then
    every one."""
    from provisa.pgcatalog_core.pg17_procs import PROCS  # noqa: PLC0415
    from provisa.pgcatalog_core.types import PG_CATALOG_OID  # noqa: PLC0415

    # pg_proc's columns: proname, pronamespace at 1 and 2, proretset at 12.
    own = [(row[1], row[12]) for row in PROCS if row[2] == PG_CATALOG_OID]
    sets = {name for name, retset in own if retset}
    every = frozenset(name for name, _ in own) | _GRAMMAR_FUNCTIONS
    return every - sets, every


@functools.lru_cache(maxsize=1)
def _built_by_name() -> tuple[frozenset[type], frozenset[type]]:
    """What sqlglot's PostgreSQL parser builds for a call by name, swept over every name it has a
    builder or a parser of its own for. First the nodes it builds keeping no position of the name
    written for a name PostgreSQL has no function of (``if`` as If, ``max_by`` as ArgMax,
    ``openjson`` as OpenJSON): in a view, such a call is a user-defined function's. A node built
    so for one of PostgreSQL's names too is not (none is, with the sqlglot this is locked to): it
    is that function's, read as PostgreSQL reads it. Then the nodes
    other than a function it builds for a call, keeping the position of the name (``glob`` as
    Glob, ``like`` as Like): such a node is a call, judged by the name written."""
    import sqlglot  # noqa: PLC0415
    from sqlglot.dialects.postgres import Postgres  # noqa: PLC0415
    from sqlglot.errors import ParseError  # noqa: PLC0415

    every = _postgres_functions()[1]
    theirs: set[type] = set()
    ours: set[type] = set()
    named: set[type] = set()
    for name in {*Postgres.Parser.FUNCTIONS, *Postgres.Parser.FUNCTION_PARSERS}:
        for arguments in ("a", "a, b", "a, b, c"):
            try:
                # REQ-913: template a call of a function sqlglot itself names, parsed once.
                select = sqlglot.parse_one(f"SELECT {name}({arguments})", read="postgres")
            except (ParseError, IndexError):
                # This builder takes another number of arguments (a key-value builder, MAP,
                # indexes past the arguments it is given): the next number is tried.
                continue
            call = select.expressions[0] if isinstance(select, exp.Select) else select
            if "start" in call.meta:
                if not isinstance(call, exp.Func):
                    named.add(type(call))
            else:
                (ours if name.lower() in every else theirs).add(type(call))
            break
    return frozenset(theirs - ours), frozenset(named)


def _is_call(node: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``node`` is a call: a function, a node sqlglot built for a call by its name as
    written (:func:`_named_view`), one it builds for a call of a name PostgreSQL has no
    function of, keeping no name (:func:`_built_by_name`), or an operator of the engine's
    (:func:`_engine_syntax`)."""
    if isinstance(node, exp.If) and isinstance(node.parent, exp.Case):
        # A WHEN branch of CASE: PostgreSQL's grammar, which sqlglot holds as If, the node it
        # also builds for a call of ``if(...)``.
        return False
    return (
        isinstance(node, exp.Func)
        or _WRITTEN in node.meta
        or type(node) in _built_by_name()[0]
        or _engine_syntax(node)
    )


#: The names of PostgreSQL 17's own operators: pg_catalog's pg_operator, ``SELECT DISTINCT oprname
#: FROM pg_operator``, with ``!=``, which PostgreSQL's lexer reads as ``<>``. Any other operator is
#: a user's, created by CREATE OPERATOR over a function that may read any table (REQ-2131).
_POSTGRES_OPERATORS = frozenset(
    {
        "!=", "!~", "!~*", "!~~", "!~~*", "#", "##", "#-", "#>", "#>>", "%", "&", "&&", "&<",
        "&<|", "&>", "*", "*<", "*<=", "*<>", "*=", "*>", "*>=", "+", "-", "->", "->>", "-|-",
        "/", "<", "<->", "<<", "<<=", "<<|", "<=", "<>", "<@", "<^", "=", ">", ">=", ">>",
        ">>=", ">^", "?", "?#", "?&", "?-", "?-|", "?|", "?||", "@", "@-@", "@>", "@?", "@@",
        "@@@", "^", "^@", "|", "|&>", "|/", "|>>", "||", "||/", "~", "~*", "~<=~", "~<~", "~=",
        "~>=~", "~>~", "~~", "~~*",
    }
)  # fmt: skip


#: The names sqlglot writes PostgreSQL's own types back by that pg_type does not hold: PostgreSQL's
#: grammar maps each to pg_catalog's type (``int`` to int4, ``double precision`` to float8).
_GRAMMAR_TYPES = frozenset(
    {"bigint", "boolean", "decimal", "double precision", "int", "real", "smallint"}
)


def _type_written(node: exp.DataType) -> str:
    """The name sqlglot writes type ``node`` back by for PostgreSQL, without its length,
    precision or fields, lower-cased: the name the build engine resolves it by (REQ-2131,
    amended 2026-12-22)."""
    if isinstance(node.this, str):
        # A type sqlglot holds by the name written (``regclass``, ``oid``).
        return node.this.lower()
    from sqlglot.dialects.postgres import Postgres  # noqa: PLC0415

    # The PostgreSQL generator's name for the type, else the type's own: no SQL is rendered.
    return str(Postgres.Generator.TYPE_MAPPING.get(node.this, node.this.value)).lower()


def _engine_syntax(node: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``node`` is PostgreSQL's syntax calling a function the engine holds, which may read
    any table (REQ-2131): an operator that is none of PostgreSQL's own (:data:`_POSTGRES_OPERATORS`)
    or is qualified by a schema other than pg_catalog (``OPERATOR(===)``, ``OPERATOR(fx.===)``:
    the function its CREATE OPERATOR names), or a user's type, wherever a type is written -- a
    cast to it or to an array of it, a column definition list's or XMLTABLE's column of it --
    whose cast or input function, or domain's CHECK, the value goes through: a type qualified by a
    schema other than pg_catalog (``fx.mytype``), or named by a name pg_type does not hold
    (``mytype``). sqlglot names some of PostgreSQL's own types as a user's (``pg_lsn``,
    ``tsvector``): pg_type holds those. Every other type is judged by the name sqlglot writes it
    back by (:func:`_type_written`): one pg_type does not hold and PostgreSQL's grammar does not
    map (``hstore``, ``geometry``, ``vector``) is an extension's or a user's."""
    from provisa.compiler.stage2 import folded_name  # noqa: PLC0415
    from provisa.pgcatalog_core.types import OIDS_BY_NAME  # noqa: PLC0415

    if isinstance(node, exp.Operator):
        # sqlglot holds the operator as written: ``fx.===``, ``"FX".===``. An operator's own
        # characters hold no dot.
        written = str(node.args["operator"]).strip()
        schema, _, name = written.rpartition(".")
        schema = schema.strip()
        if schema:
            quoted = schema.startswith('"')
            if folded_name(exp.to_identifier(schema.strip('"'), quoted=quoted)) != "pg_catalog":
                return True
        return name.strip() not in _POSTGRES_OPERATORS
    if not isinstance(node, exp.DataType):
        return False
    if node.this == exp.DType.USERDEFINED:
        kind = node.args.get("kind")
        if isinstance(kind, exp.Dot):
            schema = kind.this
            return not isinstance(schema, exp.Identifier) or folded_name(schema) != "pg_catalog"
        # A type sqlglot keeps as written by its name alone.
        return not isinstance(kind, exp.Identifier) or folded_name(kind) not in OIDS_BY_NAME
    if node.this == exp.DType.ARRAY or isinstance(node.this, exp.Interval):
        # An array is judged by its element's type, a DataType the walk reaches; an interval
        # with its fields (``interval day to second``) is PostgreSQL's interval.
        return False
    return _type_written(node) not in OIDS_BY_NAME and _type_written(node) not in _GRAMMAR_TYPES


def _postgres_call(call: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``call`` is one of PostgreSQL's own functions (:func:`_postgres_functions`),
    unqualified or qualified by pg_catalog. Any other is a function the engine holds, which may
    read any table (REQ-2131)."""
    from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

    if _engine_syntax(call):
        return False
    holder = call.parent
    if isinstance(holder, exp.Dot) and holder.expression is call:
        schema = holder.this
        if not isinstance(schema, exp.Identifier) or folded_name(schema) != "pg_catalog":
            return False
    return _postgres_own(call, _postgres_functions()[1])


def _call_name(call: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    """The name ``call`` is written by, else the one sqlglot names it by. An operator or cast of
    the engine's (:func:`_engine_syntax`) is named as written."""
    if isinstance(call, exp.Operator):
        return str(call.args["operator"])
    if _engine_syntax(call):
        # A type is named as written.
        return call.sql(dialect="postgres")
    return call.meta[_WRITTEN] if _WRITTEN in call.meta else _function_name(call)


def _built_in_relation(table: exp.Table) -> bool:
    """Whether each function ``table`` reads as a relation (its own, or each of ``ROWS FROM``'s)
    is one of PostgreSQL's own: written by a name pg_catalog has (:func:`_postgres_functions`),
    unqualified or qualified by pg_catalog. Any other is a function the engine holds, which may
    read any table (REQ-2131)."""
    calls = table.args.get("rows_from") or [table.this]
    return (
        not table.catalog
        and table.db in ("", "pg_catalog")
        and all(_postgres_own(call, _postgres_functions()[1]) for call in calls)
    )


def _postgres_own(call: exp.Expr, names: Collection[str]) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``call`` is one of PostgreSQL's own functions among ``names``, by the name it is
    written with. A call with no name written is PostgreSQL's syntax (CAST, CASE, EXTRACT,
    UNNEST, an operator), unless sqlglot built it for a name PostgreSQL has no function of
    (:func:`_built_by_name`)."""
    if _WRITTEN not in call.meta:
        return type(call) not in _built_by_name()[0] and _overloaded(call)
    return call.meta[_WRITTEN] in names and _overloaded(call)


#: PostgreSQL 17's implicit casts (pg_cast, castcontext 'i') between the types a view's
#: columns and literals are of, by pg_type's name: what each type is coerced to when a call's
#: overload is chosen (func_select_candidate). The object-identifier aliases (regclass and the
#: like) are named by :data:`_IDENTIFIER_TYPES`.
_IMPLICIT_CASTS: dict[str, frozenset[str]] = {
    "int2": frozenset({"int4", "int8", "float4", "float8", "numeric"}),
    "int4": frozenset({"int8", "float4", "float8", "numeric"}),
    "int8": frozenset({"float4", "float8", "numeric"}),
    "numeric": frozenset({"float4", "float8"}),
    "float4": frozenset({"float8"}),
    "text": frozenset({"bpchar", "varchar", "name", "regclass"}),
    "varchar": frozenset({"text", "bpchar", "name", "regclass"}),
    "bpchar": frozenset({"text", "varchar", "name"}),
    "name": frozenset({"text"}),
    "char": frozenset({"text"}),  # "char", pg_type's one-byte type
    "date": frozenset({"timestamp", "timestamptz"}),
    "timestamp": frozenset({"timestamptz"}),
    "time": frozenset({"interval", "timetz"}),
    "bit": frozenset({"varbit"}),
    "varbit": frozenset({"bit"}),
    "cidr": frozenset({"inet"}),
}

#: oid and its aliases: an integer is coerced to each implicitly, and each to another.
_IDENTIFIER_TYPES = frozenset(
    {
        "oid", "regproc", "regprocedure", "regoper", "regoperator", "regclass", "regtype",
        "regconfig", "regdictionary", "regrole", "regnamespace", "regcollation",
    }
)  # fmt: skip

#: The name sqlglot holds a PostgreSQL type by, where pg_type's differs (and :data:`_CAST_NAMES`
#: does not name it).
_TYPE_NAMES: dict[Any, str] = {
    exp.DataType.Type.VARBINARY: "bytea",
    exp.DataType.Type.BPCHAR: "bpchar",
    exp.DataType.Type.NCHAR: "bpchar",
    exp.DataType.Type.NVARCHAR: "varchar",
}


@functools.lru_cache(maxsize=1)
def _type_oids() -> dict[str, int]:
    """pg_catalog's types by name (pg_type's typname)."""
    from provisa.pgcatalog_core.pg17 import TYPES  # noqa: PLC0415

    return {row[1]: oid for oid, row in TYPES.items() if row[0] == "pg_catalog"}


def _type_oid(node: exp.DataType) -> int | None:  # pyright: ignore[reportPrivateImportUsage]
    """pg_type's oid of type ``node``, or None for a type pg_catalog does not hold."""
    if node.this == exp.DType.ARRAY:
        element = node.expressions[0] if node.expressions else None
        named = _type_oid(element) if isinstance(element, exp.DataType) else None
        return None if named is None else _type_oids().get("_" + _type_name(named))
    if node.this == exp.DType.USERDEFINED:
        kind = node.args.get("kind")
        return _type_oids().get(kind.name.lower()) if isinstance(kind, exp.Identifier) else None
    if isinstance(node.this, str):
        return _type_oids().get(node.this.lower())
    if node.this in _CAST_NAMES:
        return _type_oids().get(_CAST_NAMES[node.this])
    if node.this in _TYPE_NAMES:
        return _type_oids().get(_TYPE_NAMES[node.this])
    return _type_oids().get(str(node.this.value).lower())


def _type_name(oid: int) -> str:
    from provisa.pgcatalog_core.pg17 import TYPES  # noqa: PLC0415

    return TYPES[oid][1]


#: The type of a value whose type pg_catalog does not hold (an extension's or a user's: hstore,
#: a domain): only a parameter taking any value takes it (:func:`_coerced`).
_FOREIGN = -1


@functools.lru_cache(maxsize=512)
def _declared_type(declared: str) -> int:
    """pg_type's oid of a column's declared type (``integer``, ``varchar(255)``, ``text[]``),
    else :data:`_FOREIGN`; one declared none is not known."""
    from sqlglot.errors import ParseError  # noqa: PLC0415

    if not declared:
        return _UNTYPED
    try:
        oid = _type_oid(exp.DataType.build(declared, dialect="postgres", udt=True))
    except (ParseError, ValueError):
        # A type sqlglot cannot read is none pg_catalog holds by name.
        return _FOREIGN
    return _FOREIGN if oid is None else oid


#: The type of an argument the definition does not say: only a parameter taking any value takes
#: it (:func:`_coerced`), so a call of a name PostgreSQL has overloads of by type fits none
#: (REQ-2131, amended 2026-12-22: fail closed).
_UNTYPED = -2
#: The type of a column of a table the caller holds no column types of: it fits any parameter, as
#: the caller asks nothing of it. Every registered table's are held at save and at read; a table
#: that is none is refused as an unknown relation.
_NOT_HELD = -3

#: PostgreSQL's preferred types (pg_type's typispreferred), one to a category: of overloads that
#: each take a call's arguments, one taking the preferred type is chosen (func_select_candidate).
_PREFERRED = frozenset(
    {"bool", "float8", "inet", "interval", "oid", "text", "timestamptz", "varbit"}
)

#: The type of a value written in PostgreSQL's grammar that is no call of pg_proc's.
_GRAMMAR_VALUES: dict[type, str] = {
    exp.Interval: "interval",
    exp.HexString: "bit",
    exp.BitString: "bit",
    exp.National: "bpchar",
    exp.CurrentDate: "date",
    exp.CurrentTime: "timetz",
    exp.CurrentTimestamp: "timestamptz",
    exp.Localtime: "time",
    exp.Localtimestamp: "timestamp",
    exp.CurrentUser: "name",
    exp.SessionUser: "name",
    exp.CurrentSchema: "name",
    exp.CurrentCatalog: "name",
    exp.Extract: "numeric",
    exp.StrPosition: "int4",
    exp.Grouping: "int4",
    exp.MatchAgainst: "bool",
    exp.StartsWith: "bool",
    exp.Distance: "float8",
    exp.JSONExtractScalar: "text",
    exp.JSONBExtractScalar: "text",
    exp.JSONBExtract: "jsonb",
    exp.JSONBDeleteAtPath: "jsonb",
    exp.Tuple: "record",
}

#: The type a function PostgreSQL's grammar writes returns (:data:`_GRAMMAR_FUNCTIONS`), of
#: those that return one whatever they are given.
_GRAMMAR_RETURNS = {
    **dict.fromkeys(
        ("xmlconcat", "xmlelement", "xmlforest", "xmlparse", "xmlpi", "xmlroot"), "xml"
    ),
    **dict.fromkeys(("xmlexists", "json_exists"), "bool"),
    **dict.fromkeys(
        ("json", "json_scalar", "json_array", "json_arrayagg", "json_object", "json_objectagg"),
        "json",
    ),
    **dict.fromkeys(("json_serialize", "json_value", "merge_action"), "text"),
    "json_query": "jsonb",
    "grouping": "int4",
    "row": "record",
}

#: PostgreSQL's numeric types, narrowest first: an arithmetic operator over two of them is the
#: wider's (its operators, and the implicit casts to the wider).
_NUMERIC_ORDER = ("int2", "int4", "int8", "numeric", "float4", "float8")

#: PostgreSQL's operators over dates, times and money, by its sign: the types of each side and
#: of what it returns (pg_operator). An addition and a multiplication are read either way round.
_OPERATORS: dict[type, dict[tuple[str, str], str]] = {
    exp.Add: {
        ("date", "int4"): "date",
        ("date", "interval"): "timestamp",
        ("date", "time"): "timestamp",
        ("date", "timetz"): "timestamptz",
        ("time", "interval"): "time",
        ("timetz", "interval"): "timetz",
        ("timestamp", "interval"): "timestamp",
        ("timestamptz", "interval"): "timestamptz",
        ("interval", "interval"): "interval",
        ("money", "money"): "money",
    },
    exp.Sub: {
        ("date", "date"): "int4",
        ("date", "int4"): "date",
        ("date", "interval"): "timestamp",
        ("time", "time"): "interval",
        ("time", "interval"): "time",
        ("timetz", "interval"): "timetz",
        ("timestamp", "interval"): "timestamp",
        ("timestamptz", "interval"): "timestamptz",
        ("interval", "interval"): "interval",
        ("money", "money"): "money",
        **{
            (left, right): "interval"
            for left in ("date", "timestamp", "timestamptz")
            for right in ("date", "timestamp", "timestamptz")
            if (left, right) != ("date", "date")
        },
        ("jsonb", "text"): "jsonb",
        ("jsonb", "varchar"): "jsonb",
        ("jsonb", "int4"): "jsonb",
        ("jsonb", "_text"): "jsonb",
    },
    exp.Mul: {
        **{("interval", number): "interval" for number in _NUMERIC_ORDER},
        **{("money", number): "money" for number in _NUMERIC_ORDER if number != "numeric"},
    },
    exp.Div: {
        **{("interval", number): "interval" for number in _NUMERIC_ORDER},
        **{("money", number): "money" for number in _NUMERIC_ORDER if number != "numeric"},
        ("money", "money"): "float8",
    },
}


def _not_known(types: Iterable[int | None]) -> int | None:
    """What a value computed from values of ``types`` is of when one of them is not known: not
    known either; None when every one is."""
    held = set(types)
    return next((t for t in (_UNTYPED, _NOT_HELD) if t in held), None)


def _operator_type(node: exp.Expr, left: int | None, right: int | None) -> int:  # pyright: ignore[reportPrivateImportUsage]
    """The type PostgreSQL's arithmetic operator ``node`` returns over ``left`` and ``right``; a
    string literal or NULL (None) is read as of the other side's type."""
    if (unknown := _not_known((left, right))) is not None:
        return unknown
    if (left is None and right is None) or _FOREIGN in (left, right):
        return _UNTYPED
    sides = (left if left is not None else right, right if right is not None else left)
    names = tuple(_type_name(side) for side in sides if side is not None)
    lname, rname = names
    if names == ("jsonb", "jsonb") and right is None and isinstance(node, exp.Sub):
        return _type_oids()["jsonb"]
    if lname in _NUMERIC_ORDER and rname in _NUMERIC_ORDER:
        if isinstance(node, exp.Pow):
            exact = "numeric" in names and not {"float4", "float8"} & set(names)
            return _type_oids()["numeric" if exact else "float8"]
        if lname != rname and {"float4", "float8"} & set(names):
            return _type_oids()["float8"]
        wider = max(_NUMERIC_ORDER.index(lname), _NUMERIC_ORDER.index(rname))
        return _type_oids()[_NUMERIC_ORDER[wider]]
    held = _OPERATORS.get(type(node), {})
    found = held.get((lname, rname))
    if found is None and isinstance(node, (exp.Add, exp.Mul)):
        found = held.get((rname, lname))
    return _UNTYPED if found is None else _type_oids()[found]


def _common_type(types: Iterable[int | None]) -> int | None:
    """The one type PostgreSQL gives values of ``types`` (select_common_type: a CASE's branches,
    COALESCE's arguments, the sides of a set operation); None when each is a string literal or
    NULL."""
    from provisa.pgcatalog_core.pg17 import TYPES  # noqa: PLC0415

    each = list(types)
    if (unknown := _not_known(each)) is not None:
        return unknown
    known = [t for t in each if t is not None]
    if not known:
        return None
    chosen = known[0]
    for other in known[1:]:
        if other == chosen:
            continue
        if _FOREIGN in (other, chosen) or TYPES[other][4] != TYPES[chosen][4]:
            return _UNTYPED
        if (
            TYPES[chosen][1] not in _PREFERRED
            and _coerced(chosen, other)
            and not _coerced(other, chosen)
        ):
            chosen = other
    return chosen


class TableTypes(dict[str, str]):
    """The declared type of each column of a table, by every name a statement reads it by (empty
    for one that declares none); ``exposed``, the names a ``*`` over the table gives its columns,
    in order; ``computed``, the expression of each computed column (REQ-2378)."""

    def __init__(
        self,
        types: Mapping[str, str],
        exposed: Iterable[str],
        computed: Mapping[str, exp.Expr] | None = None,  # pyright: ignore[reportPrivateImportUsage]
    ) -> None:
        super().__init__(types)
        self.exposed = tuple(exposed)
        self.computed = dict(computed or {})


#: A relation's columns, in order, each its name and type; and the type of a name that is none of
#: them, None where the relation has no other column.
_Columns = tuple[list[tuple[str, int | None]], int | None]


class _Types:
    """What each value of a definition is of (pg_type's oid), read as PostgreSQL's parser does:
    by the declared types of the registered tables' columns (``tables``, a table's name,
    lower-cased, to each of its columns' type) and of the outputs of the column ``transforms``
    and code ``commands``. None is a string literal's or NULL's, PostgreSQL's unknown type, which
    fits any parameter; :data:`_FOREIGN`, a type pg_catalog does not hold; :data:`_UNTYPED`, one
    the definition does not say."""

    def __init__(
        self,
        tables: Mapping[str, Mapping[str, str]] | None = None,
        transforms: Mapping[str, dict] | None = None,
        commands: Mapping[str, dict] | None = None,
    ) -> None:
        self.tables = tables or {}
        self.transforms = {name.lower(): c for name, c in (transforms or {}).items()}
        self.commands = {name.lower(): c for name, c in (commands or {}).items()}
        #: The call each argument parsed apart from its tree (:data:`_ARGUMENTS`) is one of.
        self._holder: dict[int, exp.Expr] = {}  # pyright: ignore[reportPrivateImportUsage]
        self._values: dict[int, int | None] = {}
        self._queries: dict[int, _Columns] = {}
        self._open: set[int] = set()
        #: Every tree read (:meth:`hold`).
        self._held: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
        self._computing: dict[tuple[str, str], int | None] = {}

    def hold(self, tree: exp.Expr) -> None:  # pyright: ignore[reportPrivateImportUsage]
        """Hold ``tree`` for as long as this is: its nodes are told by their ids."""
        self._held.append(tree)

    def _around(self, node: exp.Expr) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]
        return node.parent if node.parent is not None else self._holder.get(id(node))

    def _select_of(self, node: exp.Expr) -> exp.Select | None:  # pyright: ignore[reportPrivateImportUsage]
        """The SELECT nearest around ``node``."""
        holder = self._around(node)
        while holder is not None and not isinstance(holder, exp.Select):
            holder = self._around(holder)
        return holder

    # --- relations ---

    def query(self, query: exp.Expr) -> _Columns:  # pyright: ignore[reportPrivateImportUsage]
        """``query``'s outputs. A string literal an output is, is text (PostgreSQL resolves it so
        in a query read as a relation)."""
        outputs, others = self._raw(query)
        text = _type_oids()["text"]
        return [(name, text if held is None else held) for name, held in outputs], others

    def _raw(self, query: exp.Expr) -> _Columns:  # pyright: ignore[reportPrivateImportUsage]
        """``query``'s outputs, a string literal still None."""
        while isinstance(query, exp.Subquery):
            query = query.this
        key = id(query)
        if key in self._queries:
            return self._queries[key]
        if key in self._open:
            return [], _UNTYPED  # a recursive CTE read in itself
        self._open.add(key)
        if isinstance(query, exp.SetOperation):
            found = self._set_operation(query)
        elif isinstance(query, exp.Select):
            found = self._select_list(query)
        elif isinstance(query, exp.Values):
            found = self._listed(query), None
        else:
            found = [], _UNTYPED
        self._open.discard(key)
        self._queries[key] = found
        return found

    def _set_operation(self, query: exp.SetOperation) -> _Columns:
        left, others = self._raw(query.this)
        holder = query.parent
        if isinstance(holder, exp.CTE) and any(
            isinstance(table.this, exp.Identifier)
            and not table.db
            and table.name.lower() == holder.alias_or_name.lower()
            for table in query.expression.find_all(exp.Table)
        ):
            return left, others  # a recursive CTE is typed by its first query alone
        right, right_others = self._raw(query.expression)
        if others is not None or right_others is not None:
            return [], _not_known((others, right_others)) or _UNTYPED
        return [
            (name, _common_type((held, right[i][1])) if i < len(right) else _UNTYPED)
            for i, (name, held) in enumerate(left)
        ], None

    def _listed(self, values: exp.Values) -> list[tuple[str, int | None]]:
        rows = [row.expressions for row in values.expressions if isinstance(row, exp.Tuple)]
        width = min((len(row) for row in rows), default=0)
        return [
            (f"column{i + 1}", _common_type(self.value(row[i]) for row in rows))
            for i in range(width)
        ]

    def _select_list(self, select: exp.Select) -> _Columns:
        found: list[tuple[str, int | None]] = []
        others: int | None = None
        for item in select.expressions:
            if isinstance(item, exp.Star) or (
                isinstance(item, exp.Column) and isinstance(item.this, exp.Star)
            ):
                columns, unlisted = self._starred(select, item)
                found += columns
                others = _not_known((others, unlisted))
            elif _transform_called(item, self.transforms):
                found += self._declared(self.transforms[item.name.lower()])
            else:
                held = item.this if isinstance(item, exp.Alias) else item
                found.append((output_name(item), self.value(held)))
        return found, others

    def _starred(self, select: exp.Select, star: exp.Expr) -> _Columns:  # pyright: ignore[reportPrivateImportUsage]
        """The columns ``star`` of ``select``'s list reads: a USING or NATURAL join's shared ones
        once, first, as :meth:`_Lineage._star` reads them."""
        joins = [None, *(select.args.get("joins") or [])]
        relations = _relations(select)
        if isinstance(star, exp.Column):
            read = [r for r in relations if _alias_of(r).lower() == star.table.lower()]
            return self.relation(read[0], starred=True) if read else ([], _UNTYPED)
        if len(relations) != len(joins):
            return [], _UNTYPED if relations else None
        found: list[tuple[str, int | None]] = []
        others: int | None = None
        for relation, join in zip(relations, joins, strict=True):
            columns, unlisted = self.relation(relation, starred=True)
            others = _not_known((others, unlisted))
            theirs = {name.lower() for name, _ in columns}
            if join is not None and join.args.get("method") == "NATURAL":
                shared = [name.lower() for name, _ in found if name.lower() in theirs]
            else:
                using = join.args.get("using") if join is not None else None
                shared = [name.name.lower() for name in using or []]
            both = [*found, *columns]
            found = [
                *((name, _common_type(t for n, t in both if n.lower() == name)) for name in shared),
                *(column for column in both if column[0].lower() not in shared),
            ]
        return found, others

    def _declared(self, command: Mapping[str, Any]) -> list[tuple[str, int | None]]:
        """A transform's or a command's outputs, each by the type it declares."""
        from provisa.pgcatalog_core.types import IR_TYPES  # noqa: PLC0415

        return [
            (
                c["name"],
                _declared_type(IR_TYPES.get(c["type"], c["type"])) if c.get("type") else _UNTYPED,
            )
            for c in command.get("output_columns") or []
        ]

    def relation(self, relation: exp.Expr, *, starred: bool = False) -> _Columns:  # pyright: ignore[reportPrivateImportUsage]
        """``relation``'s columns under its column list; ``starred``, as a ``*`` reads them."""
        columns, others = self._read(relation, starred)
        if relation.args.get("ordinality"):
            columns = [*columns, ("ordinality", _type_oids()["int8"])]
        alias = relation.args.get("alias")
        given = (alias.args.get("columns") or []) if isinstance(alias, exp.TableAlias) else []
        if any(isinstance(n, exp.ColumnDef) for n in given):
            return [(n.name, self._written(n.args.get("kind"))) for n in given], None
        names = [n.name for n in given]
        if len(names) > len(columns):
            return [(name, others or _UNTYPED) for name in names], None
        return [
            (names[i] if i < len(names) else name, held) for i, (name, held) in enumerate(columns)
        ], others

    def _written(self, kind: Any) -> int:
        """A type as the definition writes it."""
        oid = _type_oid(kind) if isinstance(kind, exp.DataType) else None
        return _FOREIGN if oid is None else oid

    def _read(self, relation: exp.Expr, starred: bool) -> _Columns:  # pyright: ignore[reportPrivateImportUsage]
        if isinstance(relation, exp.Values):
            return self.query(relation)
        read = relation if isinstance(relation, exp.Unnest) else relation.this
        if isinstance(read, (exp.Query, exp.Values)):
            return self.query(read)
        if not isinstance(relation, exp.Table) or not isinstance(read, exp.Identifier):
            if isinstance(relation, exp.Table):
                if relation.args.get("rows_from"):
                    return [], _UNTYPED
                if (command := _command_of(relation, self.commands)) is not None:
                    return self._declared(command), None
            return self._function(read, relation)
        name = relation.name.lower()
        if not relation.db and (cte := self._cte(relation, name)) is not None:
            columns, others = self.query(cte.this)
            names = [n.name for n in _column_list(cte)]
            return [
                (names[i] if i < len(names) else held[0], held[1]) for i, held in enumerate(columns)
            ], others
        key = f"{relation.db}.{relation.name}".lower() if relation.db else name
        if key not in self.tables:
            key = name
        table = self.tables.get(key)
        if table is None or not (isinstance(table, TableTypes) or any(table.values())):
            return [], _NOT_HELD
        if not table:
            return [], _UNTYPED  # registered with no column: none of its types is known
        listed = table.exposed if starred and isinstance(table, TableTypes) else table
        found: list[tuple[str, int | None]] = [
            (column, _declared_type(table[column])) for column in listed
        ]
        if isinstance(table, TableTypes):
            found += [(column, self._table_computed(key, column)) for column in table.computed]
        return found, None

    def _table_computed(self, table: str, column: str) -> int | None:
        """The type of computed column ``column`` of ``table``: its expression's, over the
        table's own columns."""
        at = (table, column)
        if at not in self._computing:
            held = self.tables[table]
            assert isinstance(held, TableTypes)
            self._computing[at] = _UNTYPED  # one read in itself is not worked out
            self._computing[at] = self._computed(
                exp.select(held.computed[column].copy()).from_(
                    exp.table_(*reversed(table.split(".", 1)), quoted=True)
                ),
                None,
            )
        return self._computing[at]

    def _cte(self, relation: exp.Expr, name: str) -> exp.CTE | None:  # pyright: ignore[reportPrivateImportUsage]
        """The CTE named ``name`` a WITH around ``relation`` defines, nearest first."""
        holder = self._around(relation)
        while holder is not None:
            with_ = holder.args.get("with_") if isinstance(holder, exp.Query) else None
            for cte in with_.expressions if isinstance(with_, exp.With) else []:
                if cte.alias_or_name.lower() == name:
                    return cte
            holder = self._around(holder)
        return None

    def _function(self, read: exp.Expr, relation: exp.Expr) -> _Columns:  # pyright: ignore[reportPrivateImportUsage]
        """The columns of a function read as a relation (:meth:`_Lineage._function`)."""
        from provisa.pgcatalog_core.pg17 import TYPES  # noqa: PLC0415

        call = read.expression if isinstance(read, exp.Dot) else read
        name = _function_name(call)
        alias = relation.args.get("alias")
        named = isinstance(alias, exp.TableAlias) and alias.this is not None
        if name in _FUNCTION_COLUMNS:
            text = _type_oids()["text"]
            document = _type_oids()["jsonb" if name.startswith("jsonb") else "json"]
            key, value = _FUNCTION_COLUMNS[name]
            return [(key, text), (value, text if name.endswith("_text") else document)], None
        if name not in _SCALAR_FUNCTIONS:
            return [], _UNTYPED
        if isinstance(call, exp.Unnest):
            arrays = [self.value(array) for array in call.expressions]
            held: list[int | None] = [_element_type(array) for array in arrays]
        else:
            held = [self.value(call)]
        if len(held) != 1:
            return [(name, each) for each in held], None
        returned = held[0]
        if returned is not None and returned > 0 and TYPES[returned][1] == "record":
            returned = _UNTYPED
        return [(_alias_of(relation) if named else name, returned)], None

    # --- values ---

    def column(self, column: exp.Column) -> int | None:
        """The type of ``column``, read in the SELECT around it or, correlated, one around that:
        of the relations' column of its name, a whole row's when it names a relation."""
        name, qualifier = column.name.lower(), column.table.lower()
        select = self._select_of(column)
        while select is not None:
            found: list[int | None] = []
            unlisted: list[int | None] = []
            rows = False
            for relation in _relations(select):
                alias = _alias_of(relation).lower()
                if qualifier and alias != qualifier:
                    continue
                rows = rows or (not qualifier and alias == name)
                columns, others = self.relation(relation)
                held = [t for n, t in columns if n.lower() == name]
                found += held
                if not held and others is not None:
                    unlisted.append(others)
                if qualifier and not held:
                    return others if others is not None else _UNTYPED
            if found:
                # Several: a USING or NATURAL join's shared column.
                return _common_type(found)
            if rows:
                return _type_oids()["record"]
            if unlisted:
                return _not_known(unlisted)
            select = self._select_of(select)
        return _UNTYPED

    def given_elsewhere(self, tree: exp.Expr) -> str | None:  # pyright: ignore[reportPrivateImportUsage]
        """The first name read unqualified in ``tree`` that no relation of a SELECT has and
        another item of its select list is given (:meth:`_Lineage._column` refuses it); None when
        there is none, or a relation's columns are not known."""
        for column in tree.find_all(exp.Column):
            if column.table or isinstance(column.this, exp.Star):
                continue
            name = column.name.lower()
            clause = (
                column.parent if not isinstance(column.parent, exp.Tuple) else column.parent.parent
            )
            select = self._select_of(column)
            if isinstance(clause, (exp.Group, exp.Ordered, exp.Distinct)):
                # A bare name there is the output's in PostgreSQL too (:meth:`_Lineage._clause`).
                select = self._select_of(select) if select is not None else None
            while select is not None:
                relations = _relations(select)
                read = [self.relation(relation) for relation in relations]
                if any(_alias_of(relation).lower() == name for relation in relations) or any(
                    others is not None or name in {n.lower() for n, _ in columns}
                    for columns, others in read
                ):
                    break
                if any(not _within(column, i) for i in _given_names(select).get(name, [])):
                    return column.name
                select = self._select_of(select)
        return None

    def value(self, node: exp.Expr | None) -> int | None:  # pyright: ignore[reportPrivateImportUsage]
        """The type of the value ``node`` computes."""
        if node is None:
            return None
        key = id(node)
        if key not in self._values:
            self._values[key] = _UNTYPED  # a value read in itself is not worked out
            self._values[key] = self._value(node)
        return self._values[key]

    def _common(self, nodes: Iterable[Any]) -> int:
        """The one type of ``nodes``' values, text where each is a string literal."""
        found = _common_type(self.value(n) for n in nodes if isinstance(n, exp.Expr))
        return _type_oids()["text"] if found is None else found

    def _value(self, node: exp.Expr) -> int | None:  # pyright: ignore[reportPrivateImportUsage]
        oids = _type_oids()
        if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func):
            return self.value(node.expression)  # a schema-qualified call
        if _CALLED in node.meta:
            named = node.meta[_CALLED]
            if named not in _GRAMMAR_FUNCTIONS and node.meta[_ARGUMENTS] is not None:
                return self.call(node)
        if isinstance(node, exp.Literal):
            if node.is_string:
                return None
            if not node.this.isdigit():
                # 1.5, 1e3: numeric. A hex, octal or binary integer, or one with underscores: an
                # integer of the width it is read as, at least int4.
                return oids["numeric" if any(c in node.this for c in ".eE") else "int8"]
            number = int(node.this)
            return oids["int4" if number < 2**31 else "int8" if number < 2**63 else "numeric"]
        if isinstance(node, (exp.Null, exp.ByteString, exp.UnicodeString, exp.RawString)):
            return None
        if isinstance(node, (exp.Boolean, exp.Predicate, exp.Connector, exp.Not, exp.Exists)):
            return oids["bool"]
        if isinstance(node, (exp.Cast, exp.TryCast)):
            return self._written(node.to)
        if type(node) in _GRAMMAR_VALUES:
            return oids[_GRAMMAR_VALUES[type(node)]]
        if isinstance(node, exp.Column):
            if isinstance(node.this, exp.Star):
                return oids["record"]
            return self.column(node)
        if isinstance(node, exp.JSONExtract):
            document = self.value(node.this)
            if (unknown := _not_known((document,))) is not None:
                return unknown
            return document if document in (oids["json"], oids["jsonb"]) else _UNTYPED
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Pow)):
            return _operator_type(node, self.value(node.this), self.value(node.expression))
        if isinstance(
            node,
            (
                exp.Paren,
                exp.Neg,
                exp.BitwiseNot,
                exp.Collate,
                exp.Window,
                exp.Filter,
                exp.WithinGroup,
                exp.IgnoreNulls,
                exp.RespectNulls,
            ),
        ):
            return self.value(node.this)
        if isinstance(node, (exp.BitwiseLeftShift, exp.BitwiseRightShift)):
            return self.value(node.this)
        if isinstance(node, (exp.BitwiseAnd, exp.BitwiseOr, exp.BitwiseXor)):
            return _common_type((self.value(node.this), self.value(node.expression)))
        if isinstance(node, exp.DPipe):
            return self._joined(node)
        if isinstance(node, exp.Case):
            branches = [branch.args.get("true") for branch in node.args.get("ifs") or []]
            return self._common([*branches, node.args.get("default")])
        if isinstance(node, (exp.Coalesce, exp.Greatest, exp.Least)):
            return self._common([node.this, *node.expressions])
        if isinstance(node, exp.Nullif):
            return self._common([node.this])
        if isinstance(node, exp.AtTimeZone):
            return self._at_time_zone(self.value(node.this))
        if isinstance(node, exp.Array):
            return self._array(node)
        if isinstance(node, exp.Bracket):
            held = self.value(node.this)
            if held == oids["jsonb"] or any(isinstance(e, exp.Slice) for e in node.expressions):
                return held
            return _element_type(held)
        if isinstance(node, (exp.Query, exp.Values)):
            outputs, others = self._raw(node)
            return outputs[0][1] if len(outputs) == 1 and others is None else _UNTYPED
        if isinstance(node, (exp.Substring, exp.Trim, exp.Overlay, exp.Normalize)):
            # A form of PostgreSQL's grammar: of text, or of bytea or bits as they are.
            held = self.value(node.this)
            if (unknown := _not_known((held,))) is not None:
                return unknown
            if held is None or held in (oids["varchar"], oids["bpchar"], oids["name"]):
                return oids["text"]
            return held if held in (oids["text"], oids["bytea"], oids["bit"]) else _UNTYPED
        named = node.meta.get(_CALLED)
        if named in _GRAMMAR_RETURNS:
            arguments = node.meta[_ARGUMENTS]
            if node.args.get("return_type") or arguments is None or None in arguments:
                return _UNTYPED  # RETURNING, or another clause, says its type
            return oids[_GRAMMAR_RETURNS[named]]
        return _UNTYPED

    def _joined(self, node: exp.DPipe) -> int:
        """``||``'s type: an array's over an array, jsonb's, bytea's and bits' over two, else
        text over a text."""
        from provisa.pgcatalog_core.pg17 import TYPES  # noqa: PLC0415

        oids = _type_oids()
        sides = (self.value(node.this), self.value(node.expression))
        if (unknown := _not_known(sides)) is not None:
            return unknown
        known = [t for t in sides if t is not None]
        for held in known:
            if held != _FOREIGN and TYPES[held][4] == "A":
                return held
        if len(set(known)) == 1:
            only = known[0]
            if only in (oids["jsonb"], oids["bytea"], oids["tsvector"], oids["tsquery"]):
                return only
            if only in (oids["bit"], oids["varbit"]):
                return oids["varbit"]
        if len(known) < 2 or any(t != _FOREIGN and TYPES[t][4] == "S" for t in known):
            return oids["text"]
        return _UNTYPED

    @staticmethod
    def _at_time_zone(held: int | None) -> int:
        oids = _type_oids()
        if (unknown := _not_known((held,))) is not None:
            return unknown
        if held is None or held in (oids["timestamptz"], oids["date"]):
            return oids["timestamp"]
        if held == oids["timestamp"]:
            return oids["timestamptz"]
        return oids["timetz"] if held in (oids["time"], oids["timetz"]) else _UNTYPED

    def _array(self, node: exp.Array) -> int:
        items = node.expressions
        if not items:
            return _UNTYPED
        element = self._common(items)
        if element < 0:
            return element
        name = _type_name(element)
        # An array of arrays is of the same type, a dimension more.
        return element if name.startswith("_") else _type_oids().get("_" + name, _UNTYPED)

    def given(self, call: exp.Expr) -> tuple[int | None, ...]:  # pyright: ignore[reportPrivateImportUsage]
        """The type of each argument ``call`` is written with; one no expression is read from is
        not known."""
        found: list[int | None] = []
        for argument in call.meta[_ARGUMENTS]:
            if argument is None:
                found.append(_UNTYPED)
                continue
            self._holder[id(argument)] = call
            found.append(self.value(argument))
        holder = call.parent
        if isinstance(holder, exp.WithinGroup) and holder.this is call:
            # An ordered-set aggregate's aggregated arguments: pg_proc lists them after its
            # direct ones.
            order = holder.expression
            found += [
                self.value(ordered.this)
                for ordered in (order.expressions if isinstance(order, exp.Order) else [])
            ]
        return tuple(found)

    def call(self, call: exp.Expr) -> int | None:  # pyright: ignore[reportPrivateImportUsage]
        """The type a call of a pg_catalog function returns: that of the overload PostgreSQL
        chooses of those taking its arguments, where one is known to be (a polymorphic result is
        its argument's type). A call of one of Provisa's own is of what its form computes."""
        overloads = _overloads().get(call.meta[_CALLED])
        given = self.given(call)
        if overloads is None:
            return self._expanded(call)
        spread = call.meta.get(_SPREAD, False)
        fitting = _chosen([o for o in overloads if _fits(o, given, spread)], given)
        returned = {_returned(overload, given) for overload in fitting}
        if len(returned) == 1:
            return returned.pop()
        return _NOT_HELD if fitting and _NOT_HELD in given else _UNTYPED

    def _expanded(self, call: exp.Expr) -> int | None:  # pyright: ignore[reportPrivateImportUsage]
        """The type of a call of one of Provisa's own functions (:func:`_polyfill_called`): its
        form's on PostgreSQL, over the call's arguments."""
        from provisa.transpiler import polyfill  # noqa: PLC0415
        from provisa.transpiler.polyfill import notation  # noqa: PLC0415

        if not _polyfill_called(call):
            return _UNTYPED
        applied = polyfill.GRID.read(call, "postgres")
        assert applied is not None  # _polyfill_called
        written = applied.rewritten
        if isinstance(applied.form, str):
            form = notation.replacement(
                applied.form, polyfill.written_in("postgres"), applied.rule.pattern
            )
            written = polyfill.graft(form, applied.bindings)
        if written is None:
            return _UNTYPED
        return self._computed(exp.select(written), call)

    def _computed(self, select: exp.Select, holder: exp.Expr | None) -> int | None:  # pyright: ignore[reportPrivateImportUsage]
        """The type of the one output of ``select``, a statement of Provisa's own making: its
        calls are read as those of a definition are (:func:`_written_tree`)."""
        tree = _written_tree(select.sql(dialect="postgres", normalize_functions=False)).copy()
        self.hold(tree)
        if holder is not None:
            self._holder[id(tree)] = holder
        return self.query(tree)[0][0][1]


def _element_type(array: int | None) -> int | None:
    """The type of an element of ``array``."""
    from provisa.pgcatalog_core.pg17 import TYPES  # noqa: PLC0415

    if array is None or array == _FOREIGN:
        return _UNTYPED
    if array < 0:
        return array
    return TYPES[array][10] if TYPES[array][4] == "A" and TYPES[array][10] else _UNTYPED


_Overload = tuple[tuple[int, ...], int, int, int]


def _chosen(fitting: list[_Overload], given: tuple[int | None, ...]) -> list[_Overload]:
    """The overloads of ``fitting``, each taking ``given``, PostgreSQL's func_select_candidate
    keeps: those matching the most arguments' types exactly, then those taking the preferred type
    of its category for the most that are cast, then, for a string literal, one of a string."""
    from provisa.pgcatalog_core.pg17 import TYPES  # noqa: PLC0415

    def best(score: Callable[[tuple[int, ...]], int]) -> None:
        nonlocal fitting
        scores = [score(overload[0]) for overload in fitting]
        fitting = [o for o, n in zip(fitting, scores, strict=True) if n == max(scores)]

    if len(fitting) < 2:
        return fitting
    best(lambda parameters: sum(t == p for t, p in zip(given, parameters, strict=False)))
    best(
        lambda parameters: sum(
            t == p
            or (
                t is not None and t > 0 and TYPES[p][1] in _PREFERRED and TYPES[p][4] == TYPES[t][4]
            )
            for t, p in zip(given, parameters, strict=False)
        )
    )
    best(
        lambda parameters: sum(
            t is None and TYPES[p][4] == "S" for t, p in zip(given, parameters, strict=False)
        )
    )
    return fitting


def _returned(overload: _Overload, given: tuple[int | None, ...]) -> int:
    """The type ``overload`` returns for arguments ``given``."""
    from provisa.pgcatalog_core.pg17 import TYPES  # noqa: PLC0415

    parameters, _, variadic, result = overload
    if TYPES[result][3] != "p" or TYPES[result][1] == "record":
        return result
    # A polymorphic result: the type of the arguments given its polymorphic parameters.
    every = [*parameters[:-1], *[variadic] * len(given)] if variadic else parameters
    bound = [
        element
        for t, p in zip(given, every, strict=False)
        if t is not None
        and TYPES[p][3] == "p"
        and (element := _element_type(t) if "array" in _pseudo(p) else t) is not None
    ]
    element = _common_type(bound)
    if element is None:
        return _UNTYPED
    wanted = TYPES[result][1]
    if wanted in ("anyelement", "anycompatible") and any("range" in _type_name(p) for p in every):
        return _UNTYPED  # a bound of a range
    if element < 0 or wanted in ("anyelement", "anycompatible", "anynonarray"):
        return element
    if wanted in ("anyarray", "anycompatiblearray"):
        name = _type_name(element)
        return element if name.startswith("_") else _type_oids().get("_" + name, _UNTYPED)
    kind = {"anyrange": "r", "anycompatiblerange": "r", "anyenum": "e"}.get(wanted, "m")
    return element if TYPES[element][3] == kind else _UNTYPED


def _pseudo(parameter: int) -> str:
    """The name of the array pseudo-type ``parameter`` is; empty for another."""
    name = _type_name(parameter)
    return name if name in ("anyarray", "anycompatiblearray") else ""


def _pseudo_takes(held: tuple, pseudo: str) -> bool:
    """Whether pseudo-type ``pseudo`` takes a value of the type pg_type's row ``held`` describes:
    ``"any"`` and ``anyelement`` any; an array's, a range's, a multirange's or an enum's kind
    only that; ``anynonarray`` no array; ``record`` a row. A pseudo-type no SQL value is of
    (``internal``, ``cstring``, ``trigger``) takes none."""
    kind, category = held[3], held[4]
    if pseudo in ("any", "anyelement", "anycompatible"):
        return True
    if pseudo in ("anyarray", "anycompatiblearray"):
        return category == "A"
    if pseudo in ("anynonarray", "anycompatiblenonarray"):
        return category != "A"
    if pseudo in ("anyrange", "anycompatiblerange"):
        return kind == "r"
    if pseudo in ("anymultirange", "anycompatiblemultirange"):
        return kind == "m"
    if pseudo == "anyenum":
        return kind == "e"
    if pseudo == "record":
        return kind == "c"
    return False


def _coerced(given: int, parameter: int) -> bool:
    """Whether a value of type ``given`` is passed to a parameter of type ``parameter``: the same
    type, a pseudo-type taking any (``anyelement``, ``"any"``), or one PostgreSQL casts it to
    implicitly (:data:`_IMPLICIT_CASTS`), an array's element by its own."""
    from provisa.pgcatalog_core.pg17 import TYPES  # noqa: PLC0415

    if given in (parameter, _NOT_HELD):
        return True
    wanted = TYPES[parameter]
    if given == _UNTYPED:
        return wanted[1] in ("any", "anyelement", "anycompatible")
    if given == _FOREIGN:
        # A type pg_catalog does not hold: only a parameter taking any value takes it.
        return wanted[1] in ("any", "anyelement", "anycompatible", "anynonarray")
    held = TYPES[given]
    if wanted[3] == "p":
        return _pseudo_takes(held, wanted[1])
    if held[4] == "A" and wanted[4] == "A" and held[10] and wanted[10]:
        return _coerced(held[10], wanted[10])
    if held[1] in {"int2", "int4", "int8"} | _IDENTIFIER_TYPES and wanted[1] in _IDENTIFIER_TYPES:
        return held[1] != "int2"
    return wanted[1] in _IMPLICIT_CASTS.get(held[1], frozenset())


@functools.lru_cache(maxsize=1)
def _overloads() -> dict[str, tuple[tuple[tuple[int, ...], int, int, int], ...]]:
    """pg_catalog's callable functions (pg_proc's kinds f, a and w) by name: each overload's
    argument types, how many of its last arguments have defaults, its variadic element's type
    (0: none) and its result's type."""
    from provisa.pgcatalog_core.pg17_procs import PROCS  # noqa: PLC0415
    from provisa.pgcatalog_core.types import PG_CATALOG_OID  # noqa: PLC0415

    found: dict[str, list[tuple[tuple[int, ...], int, int, int]]] = {}
    for row in PROCS:
        # pg_proc's columns: proname 1, pronamespace 2, provariadic 6, prokind 8,
        # pronargdefaults 16, prorettype 17, proargtypes 18.
        if row[2] == PG_CATALOG_OID and row[8] in ("f", "a", "w"):
            types = tuple(int(oid) for oid in row[18].split())
            found.setdefault(row[1], []).append((types, row[16], row[6], row[17]))
    return {name: tuple(each) for name, each in found.items()}


def _fits(
    overload: tuple[tuple[int, ...], int, int, int], given: tuple[int | None, ...], spread: bool
) -> bool:
    """Whether a call of ``given`` argument types (None: PostgreSQL's unknown, which fits every
    parameter) resolves to ``overload``: its
    arity, with defaults and a variadic parameter's elements, and each argument coerced to its
    parameter (:func:`_coerced`). A VARIADIC argument (``spread``) is passed as the array."""

    parameters, defaults, variadic, _ = overload
    count = len(parameters)
    if variadic and not spread:
        if len(given) < count:
            return False
        # provariadic: the type of each element (``"any"`` for VARIADIC "any").
        wanted = (*parameters[:-1], *[variadic] * (len(given) - count + 1))
    else:
        if spread and not variadic:
            return False
        if not count - defaults <= len(given) <= count:
            return False
        wanted = parameters[: len(given)]
    return all(t is None or _coerced(t, p) for t, p in zip(given, wanted, strict=True))


def _overloaded(call: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """REQ-2131 (amended 2026-12-22, A USER OVERLOAD IS MATCHED BY ITS SIGNATURE): whether a call
    of one of PostgreSQL's names resolves to pg_catalog's function of that name: some overload
    of it takes the arguments the call is written with, by their number and types
    (:func:`_fits`, each argument's type as :func:`_named_view` reads it). Any other resolves to
    a user's function of that name, which may read any table. A call written in a form of
    PostgreSQL's grammar, or by a name its grammar alone writes (``coalesce``, ``grouping``), is
    pg_catalog's; so is one with no parenthesized arguments (``current_date``) or no call of a
    name (an operator, CASE)."""
    name = call.meta.get(_CALLED)
    arguments = call.meta.get(_ARGUMENTS)
    if name is None or arguments is None or name in _GRAMMAR_FUNCTIONS:
        return True
    overloads = _overloads().get(name)
    if overloads is None:
        # Not one of pg_catalog's names: judged by its name (:func:`_postgres_own`).
        return True
    if any(argument is None for argument in arguments):
        return False  # an argument no expression is read from: no overload is known to take it
    given = call.meta[_ARGUMENT_TYPES]  # every tree a call is judged in is _named_view's
    spread = call.meta.get(_SPREAD, False)
    return any(_fits(overload, given, spread) for overload in overloads)


def _transform_called(call: exp.Expr, transforms: Collection[str]) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``call`` is a registered column transform's (``transforms``, by name): called by
    its name alone, as :meth:`_Lineage._item` reads it. ``other.enrich(x)`` is another schema's
    function, not the transform ``enrich``."""
    return (
        isinstance(call, exp.Anonymous)
        and not isinstance(call.parent, exp.Dot)
        and call.name.lower() in transforms
    )


def _returns_set(call: exp.Expr, transforms: Collection[str]) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``call`` may return a set. Only a call of one of PostgreSQL's own functions none of
    whose overloads returns a set, written by its name unqualified (:func:`_postgres_functions`),
    is known to return one row: any other -- a user-defined function, a schema-qualified one, a
    name written quoted out of its case (``"Upper"``), a function of another dialect sqlglot reads
    as its own (``split``, ``flatten``, ``struct``, ``max_by``) -- may be a user-defined
    set-returning function, so it is taken to return a set (REQ-2131: fail closed). A registered
    column transform's call returns one result per row (REQ-1924), never a set."""
    if isinstance(call, (exp.Explode, exp.Unnest, exp.GenerateSeries, exp.ExplodingGenerateSeries)):
        return True
    if isinstance(call, exp.Operator):
        # An operator's function may return a set (opretset).
        return _engine_syntax(call)
    if not _is_call(call) or _transform_called(call, transforms):
        return False
    return isinstance(call.parent, exp.Dot) or not _postgres_own(call, _postgres_functions()[0])


class _Source:
    """A relation a SELECT reads: its outputs, and the registered table it is (``table_id``),
    whose columns a reference may also name by published or physical name."""

    def __init__(
        self,
        outputs: Outputs,
        table_id: int | None = None,
        physical: list[str] | None = None,
        chosen: Lineage = frozenset(),
        starred: Outputs | None = None,
    ) -> None:
        self.outputs = outputs
        #: Its outputs as a star or a whole-row reference reads them (:meth:`_Lineage._starred`).
        self.starred = outputs if starred is None else starred
        self.table_id = table_id
        self.physical = physical or [name for name, _ in outputs]
        #: What chose its rows (:meth:`_Lineage.rows`): it chooses the rows of a SELECT reading it.
        self.chosen = chosen

    def resolve(self, name: str, quoted: bool, gov: "GovernanceContext") -> str | None:
        """The output a reference reads as ``name``, by the one rule a column's name is resolved
        by (``stage2.column_named``); None when it names none of them."""
        from provisa.compiler.stage2 import column_named, registered_name  # noqa: PLC0415

        physical = name if self.table_id is None else registered_name(gov, self.table_id, name)
        return column_named(
            [(o, p) for (o, _), p in zip(self.outputs, self.physical)], name, quoted, physical
        )

    def of(self, out: str) -> Lineage:
        """The lineage of output ``out``: of every output of that name."""
        return frozenset().union(*(lin for o, lin in self.outputs if o == out))

    def column(self, name: str, quoted: bool, gov: "GovernanceContext") -> Lineage | None:
        """The lineage of the column a reference reads as ``name``; None when it names none."""
        out = self.resolve(name, quoted, gov)
        return None if out is None else self.of(out)

    def whole(self) -> Lineage:
        """The lineage of a whole row of it, read as its star is."""
        return frozenset().union(*(lin for _, lin in self.starred))


#: A column of a scope: the index of its relation among the scope's, and the output's name.
_Key = tuple[int, str]


class _Scope:
    """The relations one SELECT reads, by the name each is read by, in order; ``parent``, the
    scope of the query it is nested in (a correlated reference, a LATERAL item's earlier ones)."""

    def __init__(
        self,
        parent: "_Scope | None",
        given: Mapping[str, list[exp.Alias]] | None = None,
        ctes: "Mapping[str, _Rows] | None" = None,
    ) -> None:
        self.parent = parent
        #: The names its select list gives outputs (:func:`_given_names`), and the CTEs its items
        #: read, which an item is traced by when another reads its name.
        self.given = given or {}
        self.ctes = ctes or {}
        #: The items being traced so: one that reads its own name is no more than it reads.
        self.tracing: set[int] = set()
        self.sources: list[tuple[str, _Source]] = []

    def lineage(self, key: _Key) -> Lineage:
        index, out = key
        return self.sources[index][1].of(out)

    def outputs(self, index: int) -> Outputs:
        """Relation ``index``'s outputs as a star reads them."""
        return list(self.sources[index][1].starred)

    def whole(self, index: int) -> Lineage:
        return self.sources[index][1].whole()


#: A query's outputs, and what chose its rows (:meth:`_Lineage.rows`).
_Rows = tuple[Outputs, Lineage]

#: The table id of a code command's output token (:meth:`_Lineage._command`): no registered
#: table's, so no mask, rule or visibility is ever found for it before it is expanded.
_COMMAND_OUTPUT = -1

#: The table id of the mark a star or a whole-row reference leaves on an output computed from a
#: column of a registered table hidden from the reader (:meth:`_Lineage._starred`): the reader's
#: star does not reach that column, so the output is withheld from it as NULL (REQ-2131, amended
#: 2026-12-22). Its column is ``"<table id>.<column>"``.
_HIDDEN_BY_STAR = -2


class _Lineage:
    def __init__(
        self,
        view: str,
        gov: "GovernanceContext",
        views: Mapping[str, str],
        transforms: Mapping[str, dict],
        commands: Mapping[str, dict],
    ) -> None:
        from provisa.mv.view_read import view_names  # noqa: PLC0415

        self.view = view
        self.gov = gov
        self.table_map = gov.table_map
        #: The type of each value, by the registered tables' columns, which a call's overload is
        #: chosen by.
        self.types = _Types(column_types(gov), transforms, commands)
        self.views = views
        # A semantic definition names a view by its domain as well as by its schema.
        self.view_names = view_names(views, gov.table_map)
        self.transforms = {name.lower(): command for name, command in transforms.items()}
        self.commands = {name.lower(): command for name, command in commands.items()}
        #: Each code command output's token: the tables its call is given, and every column of
        #: theirs it is computed from (REQ-2249).
        self.tokens: list[tuple[frozenset[int], Lineage, str]] = []
        #: The token of each output of each command call, by the call's place (:meth:`_place`)
        #: and the output's name: a call read again (a recursive CTE's next round) is read as the
        #: same outputs.
        self.token_of: dict[tuple[int, tuple[tuple[str | None, int | None], ...], str], str] = {}
        #: Each tree parsed for the trace (:meth:`parsed`), held for as long as the trace: a call
        #: is told by its tree's place here and its path in it (:meth:`_place`).
        self.trees: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
        #: Each view below, read once (:meth:`_of_view`).
        self.of_views: dict[str, _Rows] = {}

    def parsed(self, definition: str) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
        """``definition`` parsed (:func:`_named_view`), held in :attr:`trees`. One holding a form
        the trace does not read is refused by name (:func:`_refused_form`)."""
        if (refused := _refused_form(definition)) is not None:
            raise ViewRelationUntraced(self.view, *refused)
        tree = _named_view(definition, self.types)
        self.trees.append(tree)
        return tree

    def _place(self, node: exp.Expr) -> tuple[int, tuple[tuple[str | None, int | None], ...]]:  # pyright: ignore[reportPrivateImportUsage]
        """Where ``node`` is: its tree's index in :attr:`trees`, and the path to it from that
        tree's root, each step an argument's name and the index in it of a list's item. Unlike
        the address of a node, no other node of any tree the trace reads has it."""
        path: list[tuple[str | None, int | None]] = []
        while node.parent is not None:
            path.append((node.arg_key, node.index))
            node = node.parent
        held = [i for i, tree in enumerate(self.trees) if tree is node]
        if len(held) != 1:
            # Every node the trace reads is of a tree it parsed (parsed): a design guarantee.
            raise RuntimeError(f"[V003] View {self.view!r}: a call read outside its parsed trees")
        return held[0], tuple(reversed(path))

    def columns_of(self, table_id: int) -> list[str]:
        return [name for name, _ in self.gov.all_columns.get(table_id, [])]

    def expand(self, lineage: Lineage) -> Lineage:
        """``lineage`` with each command output's token replaced by the columns it is computed
        from."""
        found: set[tuple[int, str]] = set()
        pending = list(lineage)
        while pending:
            item = pending.pop()
            if item[0] == _COMMAND_OUTPUT:
                pending += self.tokens[int(item[1])][1]
            else:
                found.add(item)
        return frozenset(found)

    def is_command_output(self, lineage: Lineage, table_id: int, name: str) -> bool:
        """Whether ``lineage`` is the output ``name`` of a code command given table ``table_id``
        and nothing else: no other column, no predicate, nothing that chose its rows. Another
        output of the command stored under ``name`` is not (REQ-2131, lead decision a)."""
        if len(lineage) != 1:
            return False
        ((owner, token),) = lineage
        if owner != _COMMAND_OUTPUT:
            return False
        given, _, output = self.tokens[int(token)]
        return table_id in given and output == name

    def _renamed(self, outputs: Outputs, names: list[exp.Identifier], said: str) -> Outputs:  # pyright: ignore[reportPrivateImportUsage]
        """``outputs`` under an alias column list: its names replace the first outputs' in order.
        More names than outputs is refused by name, as PostgreSQL refuses it."""
        from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

        if len(names) > len(outputs):
            raise ViewRelationUntraced(
                self.view, said, f"given {len(names)} column names for {len(outputs)} columns"
            )
        given = [folded_name(name) for name in names]
        renamed = [
            (given[i] if i < len(given) else name, lin) for i, (name, lin) in enumerate(outputs)
        ]
        counted = Counter(name.lower() for name, _ in renamed)
        for name in counted:
            stem, _, number = name.replace(":", "_").rpartition("_")
            if number.isdigit() and counted[stem] > 1:
                # An engine that renames the second ``id`` to ``id_1`` reads it by that name.
                raise ViewRelationUntraced(
                    self.view, name, f"a name the build engine may give a second {stem!r}"
                )
        return renamed

    def require_named_once(self, outputs: Outputs) -> None:
        """Refuse by name a view two of whose ``outputs`` have one name (:func:`_named_twice`):
        which of them a stored column holds is not known."""
        if (twice := _named_twice(name for name, _ in outputs)) is not None:
            raise ViewRelationUntraced(
                self.view, twice, "in whatever letter case the name of two of its outputs"
            )

    def of_query(
        self,
        query: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        ctes: Mapping[str, _Rows],
        outer: _Scope | None,
    ) -> Outputs:
        """``query``'s outputs, each computed from what it reads and from what chose its rows
        (:meth:`rows`)."""
        return self.rows(query, ctes, outer)[0]

    def rows(
        self,
        query: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        ctes: Mapping[str, _Rows],
        outer: _Scope | None,
    ) -> _Rows:
        """``query``'s outputs, and what chose its rows: every column its predicates read (its
        WHERE, its joins' conditions, USING and NATURAL joins' columns, its HAVING), what it groups
        by, every output of a DISTINCT and what DISTINCT ON keeps, what it orders by (it chooses
        rows under a LIMIT, an OFFSET, a FETCH or a DISTINCT ON, and orders the rows a reader of
        the query is given, the stored table's included), the arguments of
        each set-returning call of its select list, every output of both sides of a set operation
        that compares rows, and what chose the rows of each relation it reads. The stored rows
        were chosen over clear values, so each output is computed from all of these as well
        (REQ-2131): an output a predicate relates to a masked value, in any form, carries that
        value's lineage, never a list of equality shapes."""
        if isinstance(query, exp.Subquery):
            return self.rows(query.this, ctes, outer)
        local = dict(ctes)
        with_ = query.args.get("with_")
        recursive = with_ is not None and bool(with_.args.get("recursive"))
        for cte in with_.expressions if with_ is not None else []:
            name = _alias_of(cte)
            local[name] = self._cte(cte, name, local, outer, recursive)
        if isinstance(query, exp.SetOperation):
            left, left_chosen = self.rows(query.left, local, outer)
            right, right_chosen = self.rows(query.right, local, outer)
            merged = [
                (name, lineage | (right[i][1] if i < len(right) else frozenset()))
                for i, (name, lineage) in enumerate(left)
            ]
            compared: Lineage = frozenset()
            if not (isinstance(query, exp.Union) and query.args.get("distinct") is False):
                # INTERSECT, EXCEPT (ALL or not) and UNION without ALL keep or drop a row by
                # comparing every column of both sides: each output is chosen by all of them.
                compared = frozenset().union(*(lin for _, lin in left + right))
            ordered = self._chosen_by_order(query, merged, None, local)
            held = left_chosen | right_chosen | compared | ordered
            return [(n, lin | held) for n, lin in merged], held
        if not isinstance(query, exp.Select):
            raise ViewOutputUntraced(self.view, query.key)
        scope = _Scope(outer, _given_names(query), local)
        for relation in _relations(query):
            scope.sources.append((_alias_of(relation), self._source(relation, local, scope)))
        chosen: set[tuple[int, str]] = set()
        for predicate in _predicates(query):
            chosen |= self._expression(predicate, scope, local)
        for keys in self._joined_on_names(query, scope):
            for key in keys:
                chosen |= scope.lineage(key)
        for _, source in scope.sources:
            chosen |= source.chosen
        raw: Outputs = []
        for item in query.expressions:
            raw += self._item(item, scope, local)
            for call in item.walk():
                if call.find_ancestor(exp.Query) is query and _returns_set(call, self.transforms):
                    # A set-returning call makes as many rows of each input row as its arguments
                    # say: they choose the rows of every output, as one read in FROM does.
                    chosen |= self._expression(call, scope, local)
        chosen |= self._chosen_by_order(query, raw, scope, local)
        held = frozenset(chosen)
        return [(name, lineage | held) for name, lineage in raw], held

    def _chosen_by_order(
        self,
        query: exp.Query,
        raw: Outputs,
        scope: _Scope | None,
        ctes: Mapping[str, _Rows],
    ) -> Lineage:
        """What ``query``'s GROUP BY, DISTINCT ON and ORDER BY read, with its LIMIT and OFFSET:
        each name as PostgreSQL reads it there (:meth:`_clause`). A plain DISTINCT keeps one row
        of each set of values of every output, so it reads all of them. An ORDER BY chooses rows
        under a bound or a DISTINCT ON; elsewhere it is the order a reader of the query is given
        its rows in, which an order-sensitive output keeps (``row_number() OVER ()``,
        ``array_agg`` without ORDER BY). The definition's own is the order its build lands the
        stored rows in, which a read of the stored table with no order of its own is given
        (CREATE TABLE AS, INSERT ... SELECT): it is read there too, though a build strips it
        where it chooses no rows (``refresh._unordered``)."""
        found: set[tuple[int, str]] = set()
        group = query.args.get("group")
        for node in group.expressions if group is not None else []:
            found |= self._clause(node, raw, scope, ctes, output_first=False)
        distinct = query.args.get("distinct")
        on = distinct.args.get("on") if isinstance(distinct, exp.Distinct) else None
        for node in (on.expressions if isinstance(on, exp.Tuple) else [on]) if on else []:
            found |= self._clause(node, raw, scope, ctes, output_first=True)
        if isinstance(distinct, exp.Distinct) and on is None:
            found |= frozenset().union(*(lin for _, lin in raw))
        bounds = [b for b in (query.args.get("limit"), query.args.get("offset")) if b is not None]
        order = query.args.get("order")
        if order is not None:
            for node in order.expressions:
                found |= self._clause(node, raw, scope, ctes, output_first=True)
        for bound in bounds:
            found |= self._expression(bound, scope or _Scope(None), ctes)
        return frozenset(found)

    def _clause(
        self,
        node: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        raw: Outputs,
        scope: _Scope | None,
        ctes: Mapping[str, _Rows],
        *,
        output_first: bool,
    ) -> Lineage:
        """What a GROUP BY, DISTINCT ON or ORDER BY item reads: a position, the output it numbers;
        a bare name, the output of that name or the input column of it -- ORDER BY and DISTINCT ON
        read the output first, GROUP BY the input -- refused by name when it is neither; any other
        expression, the columns it reads."""
        from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

        if isinstance(node, exp.Ordered):
            node = node.this
        if isinstance(node, exp.Literal) and node.is_int:
            position = int(node.name)
            if not 1 <= position <= len(raw):
                raise ViewOutputUntraced(self.view, node.name)
            return raw[position - 1][1]
        if not (
            isinstance(node, exp.Column)
            and isinstance(node.this, exp.Identifier)
            and node.args.get("table") is None
        ):
            if scope is None:
                raise ViewOutputUntraced(self.view, node.sql(dialect="postgres"))
            return self._expression(node, scope, ctes)
        named = [lin for out, lin in raw if out == folded_name(node.this)]
        # GROUP BY reads an input column of the SELECT's own relations before an output, and an
        # output before a column of a query around it.
        own = self._find(node, scope, own=bool(named)) if scope is not None else None
        if named and (output_first or own is None):
            return frozenset().union(*named)
        if own is not None:
            return own.union(*named)  # an engine reads the output of that name first
        raise ViewOutputUntraced(self.view, node.sql(dialect="postgres"))

    def _joined_on_names(self, select: exp.Select, scope: _Scope) -> list[list[_Key]]:
        """Each set of columns a USING or NATURAL join holds equal: the joined relation's column
        of each name it joins on, and those of the relations before it."""
        from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

        groups: list[list[_Key]] = []
        for position, join in enumerate(select.args.get("joins") or []):
            right = position + 1
            if join.args.get("method") == "NATURAL":
                theirs = {name for name, _ in scope.sources[right][1].outputs}
                names = sorted(
                    {n for _, s in scope.sources[:right] for n, _ in s.outputs if n in theirs}
                )
            else:
                names = [folded_name(name) for name in join.args.get("using") or []]
            for name in names:
                # Each name is as PostgreSQL folded it: matched as it is.
                keys = [
                    (index, out)
                    for index, (_, source) in enumerate(scope.sources[: right + 1])
                    if (out := source.resolve(name, True, self.gov)) is not None
                ]
                if len(keys) > 1:
                    groups.append(keys)
        return groups

    def _cte(
        self,
        cte: exp.CTE,
        name: str,
        ctes: dict[str, _Rows],
        outer: _Scope | None,
        recursive: bool,
    ) -> _Rows:
        """A CTE's outputs, under its column list, and what chose its rows. A recursive one's are
        read again over what they were found to be until nothing more is found: each row may be
        computed from any before."""
        names = _column_list(cte)
        if not recursive:
            outputs, chosen = self.rows(cte.this, ctes, outer)
            return self._renamed(outputs, names, name), chosen
        found: _Rows = ([], frozenset())
        if isinstance(cte.this, exp.SetOperation):
            outputs, chosen = self.rows(cte.this.left, ctes, outer)
            found = (self._renamed(outputs, names, name), chosen)
        while True:
            ctes[name] = found
            outputs, chosen = self.rows(cte.this, ctes, outer)
            again = (self._renamed(outputs, names, name), chosen)
            if again == found:
                return found
            found = again

    def _of_view(self, view: str) -> _Rows:
        """The lineage of each output of ``view``, read by the definition: what its own body
        computes it from, and the column of the view's registered table it is, whose mask and
        visibility for the reader hold on it as an input's do; and what chose its rows."""
        from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415

        if view in self.of_views:
            return self.of_views[view]
        outputs, chosen = self.rows(self.parsed(self.views[view]), {}, None)
        self.require_named_once(outputs)
        table_id = view_table_id(view, self.table_map)
        if table_id is None:
            self.of_views[view] = (outputs, chosen)
            return outputs, chosen
        table = self._table(table_id)
        found: Outputs = []
        for name, lineage in outputs:
            # The output's name as PostgreSQL folded it, read against the registered columns.
            own = table.column(name, False, self.gov)
            if own is None:
                raise ViewOutputUntraced(self.view, name)
            found.append((name, lineage | own))
        self.of_views[view] = (found, chosen)
        return found, chosen

    def _table(self, table_id: int) -> _Source:
        """A registered table's columns, each as a relation reading it exposes it (the direct
        read's governed relation, ``stage2.exposed_as``), each computed from itself; a computed
        column (REQ-2378) from the columns its expression reads."""
        from provisa.compiler.stage2 import exposed_as  # noqa: PLC0415

        physical = self.columns_of(table_id)
        outputs: Outputs = [
            (exposed_as(self.gov, table_id, p, None), frozenset({(table_id, p)})) for p in physical
        ]
        own = _Source(list(outputs), table_id, list(physical))
        for name, expression in self.gov.computed_columns.get(table_id, []):
            found: set[tuple[int, str]] = set()
            for column in expression.find_all(exp.Column):
                lineage = own.column(column.name, True, self.gov)
                if lineage is None:
                    raise ViewOutputUntraced(self.view, column.name)
                found |= lineage
            outputs.append((name, frozenset(found)))
            physical.append(name)
        return _Source(outputs, table_id, physical)

    def _starred(self, outputs: Outputs) -> Outputs:
        """A registered table's ``outputs`` as a star or a whole-row reference reads them for the
        reader: each one computed from a column hidden from the reader marked
        (:data:`_HIDDEN_BY_STAR`). A star in a stored view's body reads, for each reader, only the
        columns that reader may see (REQ-2131, amended 2026-12-22)."""
        found: Outputs = []
        for name, lineage in outputs:
            hidden = {
                (_HIDDEN_BY_STAR, f"{table_id}.{column}")
                for table_id, column in lineage
                if (visible := self.gov.visible_columns.get(table_id)) is not None
                and column not in visible
            }
            found.append((name, lineage | hidden))
        return found

    def _source(
        self,
        relation: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        ctes: Mapping[str, _Rows],
        scope: _Scope,
    ) -> _Source:
        """What ``relation`` of the SELECT whose scope is ``scope`` reads, under its column list,
        with what chose its rows. A LATERAL item reads the items before it; any other the queries
        it is nested in."""
        from provisa.compiler.naming import table_id_of  # noqa: PLC0415
        from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

        names = _column_list(relation)
        said = _alias_of(relation)
        read = relation.this
        if relation.args.get("ordinality") and isinstance(read, (exp.Identifier, exp.Subquery)):
            raise ViewRelationUntraced(self.view, said, "read WITH ORDINALITY")
        if isinstance(relation, exp.Lateral):
            inner = relation.this
            if isinstance(inner, exp.Subquery) and isinstance(inner.this, exp.Values):
                return self._function(inner.this, relation, scope, ctes)
            if isinstance(inner, exp.Subquery):
                outputs, chosen = self.rows(inner.this, ctes, scope)
                return _Source(self._renamed(outputs, names, said), chosen=chosen)
            call = inner.expression if isinstance(inner, exp.Dot) else inner
            if not _postgres_call(call):
                # As read in FROM: a function of the engine's may read any table.
                raise ViewOutputUntraced(self.view, _call_name(call))
            return self._function(call, relation, scope, ctes)
        if isinstance(relation, exp.Subquery) and isinstance(relation.this, exp.Values):
            return self._function(relation.this, relation, scope.parent or _Scope(None), ctes)
        if isinstance(relation, exp.Subquery) and not isinstance(relation.this, exp.Query):
            inner_said = said or relation.this.alias_or_name.lower()
            raise ViewRelationUntraced(self.view, inner_said, "a parenthesized join")
        if isinstance(relation, exp.Subquery):
            outputs, chosen = self.rows(relation.this, ctes, scope.parent)
            return _Source(self._renamed(outputs, names, said), chosen=chosen)
        if isinstance(relation, (exp.Unnest, exp.Values)):
            return self._function(relation, relation, scope, ctes)
        if not isinstance(relation, exp.Table):
            raise ViewOutputUntraced(self.view, relation.alias_or_name)
        if relation.args.get("rows_from"):
            raise ViewRelationUntraced(self.view, "ROWS FROM", "whose columns are not known")
        if (command := _command_of(relation, self.commands)) is not None:
            return _Source(self._renamed(self._command(relation, command), names, said))
        if not isinstance(relation.this, exp.Identifier) and not _built_in_relation(relation):
            # A function of the engine's that is none of PostgreSQL's may read any table: what
            # its outputs are computed from is not known, as of an unregistered table.
            raise ViewOutputUntraced(self.view, _function_name(relation.this))
        if not isinstance(relation.this, exp.Identifier):
            # A function read as a relation (generate_series): its rows from its arguments.
            return self._function(relation.this, relation, scope, ctes)
        if not relation.db and (cte := ctes.get(folded_name(relation.this))) is not None:
            return _Source(self._renamed(cte[0], names, said), chosen=cte[1])
        if (view := view_of(relation, self.views, self.view_names)) is not None:
            outputs, chosen = self._of_view(view)
            return _Source(self._renamed(outputs, names, said), chosen=chosen)
        if (table_id := table_id_of(relation, self.table_map)) is not None:
            table = self._table(table_id)
            return _Source(
                self._renamed(table.outputs, names, said),
                table_id,
                table.physical,
                starred=self._renamed(self._starred(table.outputs), names, said),
            )
        raise ViewOutputUntraced(self.view, relation.alias_or_name)

    def _function(
        self,
        call: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        relation: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        scope: _Scope,
        ctes: Mapping[str, _Rows],
    ) -> _Source:
        """A function or VALUES read as ``relation``: each of its columns computed from every
        column its arguments read, named as PostgreSQL names them -- ``columnN`` for VALUES, a
        multi-column function's own names (:data:`_FUNCTION_COLUMNS`), a scalar one's by the
        relation's alias else the function (:data:`_SCALAR_FUNCTIONS`), each of the first renamed
        by the alias column list; a column definition list names them all. A function whose
        columns are not known by name, or read WITH ORDINALITY, is refused by name
        (:class:`ViewRelationUntraced`): a name read from it would otherwise be bound to another
        relation's column."""
        from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

        lineage = self._expression(call, scope, ctes)
        names = _column_list(relation)
        if isinstance(call, exp.Values):
            width = len(call.expressions[0].expressions) if call.expressions else 0
            columns = [(f"column{i + 1}", lineage) for i in range(width)]
            return _Source(self._renamed(columns, names, _alias_of(relation)))
        name = _function_name(call)
        if relation.args.get("ordinality") or (
            isinstance(call, exp.Unnest) and call.args.get("offset")
        ):
            raise ViewRelationUntraced(self.view, name, "read WITH ORDINALITY")
        if _defines_columns(relation):
            return _Source([(folded_name(n), lineage) for n in names], chosen=lineage)
        if name in _FUNCTION_COLUMNS:
            own = list(_FUNCTION_COLUMNS[name])
        elif name in _SCALAR_FUNCTIONS and not (
            isinstance(call, exp.Unnest) and len(call.expressions) != 1
        ):
            alias = relation.args.get("alias")
            named = isinstance(alias, exp.TableAlias) and alias.this is not None
            own = [_alias_of(relation) if named else name]
        else:
            raise ViewRelationUntraced(self.view, name, "a function whose columns are not known")
        # How many rows it returns for each row before it is computed from its arguments too:
        # it chooses the rows of the SELECT reading it (VALUES has as many as it lists).
        return _Source(self._renamed([(c, lineage) for c in own], names, name), chosen=lineage)

    def _command(self, call: exp.Table, command: dict) -> Outputs:
        """REQ-2249: a code command's rows are computed from the whole of each table it is
        given, so each of its output columns derives from every column of those tables. Each
        output is read as a token of its own (:meth:`expand`), so a registered relationship's key
        output is told from any other value holding it (:meth:`is_command_output`)."""
        from provisa.compiler.naming import table_id_of  # noqa: PLC0415
        from provisa.compiler.sql_validator import command_table_arguments  # noqa: PLC0415

        inputs: set[tuple[int, str]] = set()
        given: set[int] = set()
        for table in command_table_arguments(call, command):
            table_id = table_id_of(table, self.table_map)
            if (view := view_of(table, self.views, self.view_names)) is not None:
                for _, lineage in self._of_view(view)[0]:
                    inputs |= lineage
            elif table_id is not None:
                inputs |= {(table_id, column) for column in self.columns_of(table_id)}
            else:
                raise ViewOutputUntraced(self.view, table.name)
            if table_id is not None:
                given.add(table_id)
        outputs: Outputs = []
        place = self._place(call)
        for column in command.get("output_columns") or []:
            key = (*place, column["name"])
            if key not in self.token_of:
                self.token_of[key] = str(len(self.tokens))
                self.tokens.append((frozenset(given), frozenset(inputs), column["name"]))
            outputs.append((column["name"], frozenset({(_COMMAND_OUTPUT, self.token_of[key])})))
        return outputs

    def _find(self, column: exp.Column, scope: _Scope, *, own: bool = False) -> Lineage | None:
        """What ``column`` reads (in ``scope`` alone when ``own``), resolved as PostgreSQL
        resolves it: in the nearest scope with a
        relation of its qualifier, or, unqualified, with a relation having a column of its name
        -- every such relation there, else a relation of its name, read as a whole row. None when
        none of them resolves it."""
        from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

        qualifier = column.args.get("table")
        named = column.this
        star = isinstance(named, exp.Star)
        quoted = isinstance(named, exp.Identifier) and bool(named.quoted)
        current: _Scope | None = scope
        while current is not None:
            if qualifier is not None:
                held = [
                    i for i, (a, _) in enumerate(current.sources) if a == folded_name(qualifier)
                ]
                if held:
                    if star:
                        return current.whole(held[0])
                    out = current.sources[held[0]][1].resolve(column.name, quoted, self.gov)
                    if out is None:
                        return None
                    return current.lineage((held[0], out))
            else:
                found_all = [
                    current.lineage((i, out))
                    for i, (_, source) in enumerate(current.sources)
                    if (out := source.resolve(column.name, quoted, self.gov)) is not None
                ]
                if found_all:
                    return frozenset().union(*found_all)
                rows = [i for i, (a, _) in enumerate(current.sources) if a == folded_name(named)]
                if rows:
                    return current.whole(rows[0])
            current = None if own else current.parent
        return None

    def _column(self, column: exp.Column, scope: _Scope) -> Lineage:
        """What ``column`` reads (:meth:`_find`). A name none of the scopes resolves is refused
        (:class:`ViewOutputUntraced`). One another item of the select list is given
        (:func:`_given_names`) is read as that output too, an engine with lateral aliases reading
        it so; and refused where no relation of the SELECT has it, PostgreSQL then reading it from
        a query around."""
        current: _Scope | None = scope
        while current is not None and column.args.get("table") is None:
            others = [
                item
                for item in current.given.get(column.name.lower(), [])
                if not _within(column, item)
            ]
            own = self._find(column, current, own=True)
            if own is not None:
                return own | self._given_too(others, current)
            if others:
                raise ViewRelationUntraced(
                    self.view, column.name, "a name another output of its select list is given"
                )
            current = current.parent
        found = self._find(column, scope)
        if found is None:
            said = ".".join(p for p in (column.table, column.name) if p)
            raise ViewOutputUntraced(self.view, said)
        return found

    def _given_too(self, items: list[exp.Alias], scope: _Scope) -> Lineage:
        """What ``items`` of the select list of ``scope`` are computed from."""
        found: Lineage = frozenset()
        for item in items:
            if id(item) not in scope.tracing:
                scope.tracing.add(id(item))
                found |= self._expression(item.this, scope, scope.ctes)
                scope.tracing.discard(id(item))
        return found

    def _expression(
        self,
        node: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        scope: _Scope,
        ctes: Mapping[str, _Rows],
    ) -> Lineage:
        """What ``node`` of a SELECT whose scope is ``scope`` reads: each column of that SELECT's
        own, the definition of each named window it is computed over, and of each query nested in
        it (read with this scope as its outer) every output, which carries what chose that query's
        rows (an EXISTS, a scalar subquery's filter)."""
        found: set[tuple[int, str]] = set()
        if isinstance(node, exp.Query):
            # A query standing for a value (= (SELECT ...), IN (SELECT ...)): nested in this scope.
            for _, lineage in self.of_query(node, ctes, scope):
                found |= lineage
            return frozenset(found)
        owner = node.find_ancestor(exp.Query)
        for column in node.find_all(exp.Column):
            if column.find_ancestor(exp.Query) is owner:
                found |= self._column(column, scope)
        for window in node.find_all(exp.Window):
            if window.find_ancestor(exp.Query) is owner:
                found |= self._named_window(window, owner, scope, ctes)
        for nested in node.find_all(exp.Query):
            if nested is not node and nested.parent is not None:
                if nested.parent.find_ancestor(exp.Query) is owner:
                    for _, lineage in self.of_query(nested, ctes, scope):
                        found |= lineage
        return frozenset(found)

    def _named_window(
        self,
        window: exp.Window,
        owner: exp.Expr | None,  # pyright: ignore[reportPrivateImportUsage]
        scope: _Scope,
        ctes: Mapping[str, _Rows],
    ) -> Lineage:
        """What the named window ``window`` is computed over reads (``OVER w``, ``OVER (w ...)``,
        ``WINDOW w2 AS (w ...)``): each window definition of the SELECT it names, in turn, read
        as an inline OVER clause is. A name the SELECT defines no window of is refused by name."""
        from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

        defined = (owner.args.get("windows") or []) if isinstance(owner, exp.Select) else []
        found: set[tuple[int, str]] = set()
        seen: set[str] = set()
        name = window.args.get("alias")
        while isinstance(name, exp.Identifier):
            said = folded_name(name)
            definitions = [w for w in defined if folded_name(w.this) == said]
            if not definitions or said in seen:
                raise ViewOutputUntraced(self.view, said)
            seen.add(said)
            definition = definitions[0]
            for key, value in definition.args.items():
                if key in ("this", "alias") or not isinstance(value, (exp.Expr, list)):  # pyright: ignore[reportPrivateImportUsage]
                    continue
                for part in value if isinstance(value, list) else [value]:
                    if isinstance(part, exp.Expr):  # pyright: ignore[reportPrivateImportUsage]
                        found |= self._expression(part, scope, ctes)
            name = definition.args.get("alias")
        return frozenset(found)

    def _item(
        self,
        item: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
        scope: _Scope,
        ctes: Mapping[str, _Rows],
    ) -> Outputs:
        from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

        if _transform_called(item, self.transforms):
            # REQ-2131: a transform's call stands for its output columns, each computed from all
            # of its inputs.
            inputs = self._expression(item, scope, ctes)
            command = self.transforms[item.name.lower()]
            return [(c["name"], inputs) for c in command["output_columns"]]
        if isinstance(item, exp.Star):
            return self._star(item, scope)
        if isinstance(item, exp.Column) and isinstance(item.this, exp.Star):
            holder = folded_name(item.args.get("table"))
            held = [i for i, (a, _) in enumerate(scope.sources) if a == holder]
            if not held:
                raise ViewOutputUntraced(self.view, f"{item.table}.*")
            return scope.outputs(held[0])
        return [(output_name(item), self._expression(item, scope, ctes))]

    def _star(self, star: exp.Star, scope: _Scope) -> Outputs:
        """The outputs of ``*`` over the SELECT's relations, joined as PostgreSQL joins them: a
        USING or NATURAL join's shared columns once, first, each from both sides."""
        from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

        select = star.find_ancestor(exp.Select)
        joins = list(select.args.get("joins") or []) if select is not None else []
        if not scope.sources:
            return []
        out = scope.outputs(0)
        for index, join in enumerate(joins, start=1):
            theirs_outputs = scope.outputs(index)
            if join.args.get("method") == "NATURAL":
                theirs = {name for name, _ in theirs_outputs}
                shared = [name for name, _ in out if name in theirs]
            else:
                shared = [folded_name(name) for name in join.args.get("using") or []]
            if not shared:
                out += theirs_outputs
                continue
            both = out + theirs_outputs
            merged = [
                (name, frozenset().union(*(lin for o, lin in both if o == name))) for name in shared
            ]
            out = (
                merged
                + [o for o in out if o[0] not in shared]
                + [o for o in theirs_outputs if o[0] not in shared]
            )
        return out


def _predicates(select: exp.Select) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """What chooses a SELECT's rows: its WHERE, each join's condition, its HAVING."""
    found = [select.args.get("where"), select.args.get("having")]
    found += [join.args.get("on") for join in select.args.get("joins") or []]
    return [p for p in found if p is not None]


def _command_of(relation: exp.Table, commands: Mapping[str, dict]) -> dict | None:
    """The code command ``relation`` calls (REQ-2249), by ``commands``' lower-cased names."""
    target = relation.this
    if relation.db or not isinstance(target, exp.Anonymous):
        return None
    return commands.get(target.name.lower())


def lost_form(view: str, written: str, resolved: str) -> ViewRelationUntraced | None:
    """The refusal of ``view`` when its SQL as ``written`` holds a form the trace does not read
    (:func:`untraced_forms`) that its ``resolved`` text, rendered from it, does not: nothing that
    reads the text sees what that form reads, whatever other form is left in it. None when the
    text shows each."""
    lost = Counter(_forms_of(written)) - Counter(_forms_of(resolved))
    return ViewRelationUntraced(view, next(iter(lost)), _UNREAD) if lost else None


def output_lineage(
    view: str,
    definition: str,
    gov: "GovernanceContext",
    views: Mapping[str, str],
    transforms: Mapping[str, dict],
    commands: Mapping[str, dict],
) -> Outputs:
    """Each output column of ``definition`` (of ``view``), in order, with the registered columns
    it is computed from, each resolved as a direct read resolves a column's name
    (``stage2.column_named``): through derived tables, common table expressions, alias column
    lists, LATERAL items, whole-row references and the other ``views`` it reads; a column
    transform's outputs each from all of its inputs (REQ-2131); a code command's each from every
    column of the tables it is given (REQ-2249). A name that resolves to no column is refused
    (:class:`ViewOutputUntraced`)."""
    lineage, outputs = _traced(view, definition, gov, views, transforms, commands)
    # A star's mark is the reader's (:data:`_HIDDEN_BY_STAR`), no column an output is computed from.
    return [
        (name, frozenset(c for c in lineage.expand(found) if c[0] != _HIDDEN_BY_STAR))
        for name, found in outputs
    ]


def _traced(
    view: str,
    definition: str,
    gov: "GovernanceContext",
    views: Mapping[str, str],
    transforms: Mapping[str, dict],
    commands: Mapping[str, dict],
) -> tuple[_Lineage, Outputs]:
    """:func:`output_lineage` with each code command output still its token
    (:meth:`_Lineage.expand`)."""
    lineage = _Lineage(view, gov, views, transforms, commands)
    outputs = lineage.of_query(lineage.parsed(definition), {}, None)
    lineage.require_named_once(outputs)
    return lineage, outputs


def lineage_of(outputs: Outputs, name: str) -> Lineage | None:
    """The lineage of the output a stored column ``name`` is, by the one rule a column's name is
    resolved by: the output of its name as it is, else the one output of its name in any letter
    case, as an engine that keeps an unquoted name's case stores it, else the output of the name
    sqlglot gives a call of the function ``name`` (:func:`_sqlglot_name`); None when no output is
    it. Two outputs that differ only in letter case are not told apart, and are refused."""
    out = _output_named(outputs, name)
    figured = _sqlglot_name(name)
    if out is None and figured is not None:
        # REQ-2131: a call sqlglot reads by a parser of its own keeps no position of its name, so
        # its output is named by sqlglot's name for it (_figured): the stored column PostgreSQL
        # named by the function as written is that output.
        out = _output_named(outputs, figured)
    if out is None:
        return None
    return frozenset().union(*(lin for o, lin in outputs if o == out))


def _output_named(outputs: Outputs, name: str) -> str | None:
    """The output a stored column ``name`` is, by name (:func:`lineage_of`)."""
    from provisa.compiler.stage2 import column_named  # noqa: PLC0415

    cased = {o for o, _ in outputs if o.lower() == name.lower()}
    if name not in cased and len(cased) > 1:
        raise PermissionError(
            f"[V003] Column {name!r} is several outputs of its view's definition, told apart "
            "only by letter case"
        )
    out = column_named([(o, o) for o, _ in outputs], name, True, name)
    return out if out is not None else next(iter(cased), None)


class _ColumnTypes(Mapping[str, TableTypes]):
    """:func:`column_types`, each table's read when it is asked for."""

    def __init__(self, gov: "GovernanceContext") -> None:
        self._gov = gov
        self._ids = {name.lower(): table_id for name, table_id in gov.table_map.items()}
        self._read: dict[int, TableTypes] = {}

    def __iter__(self) -> Iterator[str]:
        return iter(self._ids)

    def __len__(self) -> int:
        return len(self._ids)

    def __getitem__(self, name: str) -> TableTypes:
        table_id = self._ids[name]
        if table_id not in self._read:
            self._read[table_id] = self._table(table_id)
        return self._read[table_id]

    def _table(self, table_id: int) -> TableTypes:
        from provisa.compiler.stage2 import exposed_as  # noqa: PLC0415

        gov = self._gov
        declared = {c: held or "" for c, held in gov.all_columns.get(table_id, [])}
        published = gov.published.get(table_id, {})
        exposed = {c: exposed_as(gov, table_id, c, None) for c in declared}
        types = {c: held or "" for c, held in gov.parameter_columns.get(table_id, [])}
        types |= {said: declared[c] for c, said in exposed.items()}
        types |= {said: declared[held] for said, held in published.items() if held in declared}
        return TableTypes(
            declared | types, exposed.values(), dict(gov.computed_columns.get(table_id, []))
        )


def column_types(gov: "GovernanceContext") -> Mapping[str, TableTypes]:
    """Each registered table's columns' declared types, by the table's names lower-cased and by
    each column's physical and published name (``stage2.registered_name``): what a call's
    arguments are typed by when its overload is chosen (:func:`_overloaded`)."""
    return _ColumnTypes(gov)


def tables_read(
    definition: str,
    table_map: Mapping[str, int],
    views: Mapping[str, str],
    commands: Mapping[str, dict],
    owned: Collection[str] = (),
) -> set[int]:
    """Every registered table ``definition`` reads (:func:`table_reads`)."""
    return set(table_reads(definition, table_map, views, commands, owned))


def _unknown_calls(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    transforms: Collection[str],
    expanded: Callable[[exp.Expr], bool],  # pyright: ignore[reportPrivateImportUsage]
) -> list[str]:
    """The name of each call in ``tree`` (:func:`_named_view`), outside a relation, that is none
    of PostgreSQL's own functions (:func:`_postgres_call`), nor a registered transform's (by
    ``transforms``' lower-cased names), nor ``expanded`` into PostgreSQL's own. One of
    PostgreSQL's names that fits no overload only for want of the type of an argument another
    such call computes is told by that call."""
    found: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    for call in tree.walk():
        relation = call.parent.parent if isinstance(call.parent, exp.Dot) else call.parent
        if (
            _is_call(call)
            and not isinstance(relation, (exp.Table, exp.Lateral))
            and not _postgres_call(call)
            and not _transform_called(call, transforms)
            and not expanded(call)
        ):
            found.append(call)
    return [
        _call_name(call)
        for call in found
        if not (
            call.meta.get(_CALLED) in _overloads()
            and _UNTYPED in (call.meta.get(_ARGUMENT_TYPES) or ())
            and any(other is not call and _within(other, call) for other in found)
        )
    ]


def _polyfill_called(call: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``call`` is one of Provisa's own functions, called by its own name -- no schema
    qualifies it -- that a grid row writes in a form of PostgreSQL's own (REQ-2236): the form,
    over the call's arguments, is what the build engine runs, so the call is PostgreSQL's own
    over its arguments, at save and at read (REQ-2131, amended 2026-12-22, maintainer decision
    of review 9: option a). ``fx.person_name(...)`` is schema fx's function, whatever its name."""
    from provisa.transpiler import polyfill  # noqa: PLC0415

    if isinstance(call.parent, exp.Dot) and call.parent.expression is call:
        return False
    applied = polyfill.GRID.read(call, "postgres")
    return applied is not None and applied.form is not None


def _named_twice(names: Iterable[str]) -> str | None:
    """The first of ``names`` that is an earlier one's in any letter case, lower-cased; None when none is. A
    table holds one column of a name, so the build engine renames a second (``id_1``), under
    whatever name another output may have."""
    seen: set[str] = set()
    for name in names:
        if name.lower() in seen:
            return name.lower()
        seen.add(name.lower())
    return None


def untraced_definition(
    definition: str,
    transforms: Mapping[str, dict],
    commands: Mapping[str, dict],
    columns: Mapping[str, Mapping[str, str]],
) -> str | None:
    """REQ-2131: why what the outputs of view ``definition`` are computed from cannot be traced,
    whoever reads it, naming the form or the name: a form the trace does not read
    (:func:`_refused_form`), a name no relation of a SELECT has and another output of its select
    list is given (:meth:`_Types.given_elsewhere`), or two outputs of one name, a ``*`` read as the columns of the registered tables ``columns`` holds. None when it can
    be. A view it names a reason for is refused when it is defined; one defined before is refused
    to a reader whose rules narrow what it reads."""
    if (refused := _refused_form(definition)) is not None:
        return f"reads {refused[0]!r}, {refused[1]}"
    types = _Types(columns, transforms, commands)
    tree = _written_tree(definition).copy()
    types.hold(tree)
    if (name := types.given_elsewhere(tree)) is not None:
        return f"reads {name!r}, a name another output of its select list is given"
    outputs, _ = types.query(tree)
    twice = _named_twice(name for name, _ in outputs)
    return None if twice is None else f"names two outputs {twice!r}, in whatever letter case"


def unexpressed_calls(
    definition: str,
    transforms: Collection[str],
    commands: Mapping[str, dict],
    columns: Mapping[str, Mapping[str, str]] | None = None,
) -> list[str]:
    """REQ-2131 (amended 2026-12-22, THE NATIVE SQL IS ALWAYS CORRECTLY EXPRESSED): each call in
    view ``definition`` that resolves -- by name, arity and argument types (:func:`_overloaded`,
    each column typed by ``columns``) -- to none of PostgreSQL's own functions or operators once
    Provisa's own polyfills are expanded (REQ-2236, :func:`_polyfill_called`), nor is a
    registered transform's (``transforms``, by name): a call the build engine cannot express.
    A function read as a relation is held to the same, unless it is a code command
    (``commands``, REQ-2249), the one place Provisa runs one; a command called as a value is the
    engine's function of that name. A ``metric('name')`` reference (REQ-1318) is expanded before
    this is asked (``schema_common.check_view_calls``). Read in the definition as written, not
    through the views it reads: each of those was judged when it was defined."""
    held = transforms if isinstance(transforms, Mapping) else {}
    tree = _named_view(definition, _Types(columns, held, commands))
    known = {name.lower() for name in transforms}
    found = _unknown_calls(tree, known, _polyfill_called)
    lowered = {name.lower(): command for name, command in commands.items()}
    for table in tree.find_all(exp.Table):
        if isinstance(table.this, exp.Identifier) or _command_of(table, lowered) is not None:
            continue
        if not _built_in_relation(table):
            found.append(_call_name(table.this))
    for lateral in tree.find_all(exp.Lateral):
        inner = lateral.this
        call = inner.expression if isinstance(inner, exp.Dot) else inner
        if _is_call(call) and not _postgres_call(call):
            found.append(_call_name(call))
    return found


def table_reads(
    definition: str,
    table_map: Mapping[str, int],
    views: Mapping[str, str],
    commands: Mapping[str, dict],
    owned: Collection[str] = (),
    given: bool = True,
    unknown: list[str] | None = None,
    transforms: Collection[str] = (),
    calls: list[str] | None = None,
    columns: Mapping[str, Mapping[str, str]] | None = None,
) -> Counter[int]:
    """Every registered table ``definition`` reads, anywhere in it, through the other ``views``
    it reads (each view's own table among them: its rules hold on its rows) and, unless not
    ``given``, as the tables a code command it calls is given (REQ-2249), each counted as often as
    it is read. A view among ``owned`` is its own table alone: what it reads is the system's
    (REQ-2282). A CTE is none of them, whatever it is named. Each relation that is no registered
    table, view or command, nor a function of PostgreSQL's own (:func:`_built_in_relation`, read
    in FROM or through LATERAL), is named in ``unknown``. Each other call that is none of
    PostgreSQL's own functions (:func:`_postgres_call`) nor a registered transform's (by
    ``transforms``' names) is named in ``calls``: like such a function read as a relation, it may
    read any table (REQ-2131). A call is judged by its arguments' types as well as by its name,
    each column's by ``columns`` (:func:`column_types`)."""
    from provisa.compiler.cte_utils import physical_tables  # noqa: PLC0415
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.sql_validator import command_table_arguments  # noqa: PLC0415

    from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415
    from provisa.mv.view_read import view_names  # noqa: PLC0415

    lowered = {name.lower(): command for name, command in commands.items()}
    transformed = {name.lower() for name in transforms}
    types = _Types(columns, transforms if isinstance(transforms, Mapping) else {}, commands)
    names = view_names(views, table_map)
    found: Counter[int] = Counter()
    pending, seen = [definition], set()
    while pending:
        tree = _named_view(pending.pop(), types)
        for lateral in tree.find_all(exp.Lateral):
            inner = lateral.this
            call = inner.expression if isinstance(inner, exp.Dot) else inner
            if unknown is not None and _is_call(call) and not _postgres_call(call):
                unknown.append(_alias_of(lateral))
        if calls is not None:
            calls += _unknown_calls(tree, transformed, _polyfill_called)
        tables = physical_tables(tree)
        while tables:
            table = tables.pop()
            if (command := _command_of(table, lowered)) is not None:
                if given:
                    tables += command_table_arguments(table, command)
            elif (view := view_of(table, views, names)) is not None:
                if view not in seen:
                    seen.add(view)
                    if view not in owned:
                        pending.append(views[view])
                    if (own := view_table_id(view, table_map)) is not None:
                        found[own] += 1
            elif (table_id := table_id_of(table, table_map)) is not None:
                found[table_id] += 1
            elif unknown is not None and isinstance(table.this, exp.Identifier):
                unknown.append(table.name)
            elif unknown is not None and not _built_in_relation(table):
                unknown.append(_alias_of(table))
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
    from provisa.compiler.stage2 import folded_name  # noqa: PLC0415

    rows_of = [a for a, tid in rule_inputs(definition, gov.table_map) if tid == table_id]
    select = _named_view(definition)
    if len(rows_of) != 1 or any(select.find_all(exp.Window)):
        return None
    relations = _relations(select) if isinstance(select, exp.Select) else []
    for table in select.find_all(exp.Table):
        own = any(table is r for r in relations) and table_id_of(table, gov.table_map) == table_id
        read = exp.select("*").from_(table.copy()).sql(dialect="postgres")
        if not own and table_id in tables_read(read, gov.table_map, views, commands):
            return None
    if untraced_form(select) is not None:
        return None  # a modified star, or another clause that may say what an output holds
    if len(relations) == 1 and isinstance(select.expressions[0], exp.Star):
        return column if len(select.expressions) == 1 else None
    table = _Source(
        [(name, frozenset({(table_id, name)})) for name, _ in gov.all_columns.get(table_id, [])],
        table_id,
    )
    found: list[str] = []
    for item in select.expressions:
        held = item.unalias()
        if not isinstance(held, exp.Column) or not isinstance(held.this, exp.Identifier):
            continue
        qualifier = held.args.get("table")
        if (
            folded_name(qualifier) == rows_of[0] if qualifier is not None else len(relations) == 1
        ) and table.column(held.name, bool(held.this.quoted), gov) == {(table_id, column)}:
            found.append(output_name(item))
    said = [output_name(item) for item in select.expressions]
    return next((name for name in found if said.count(name) == 1), None)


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
) -> exp.Select:  # pyright: ignore[reportPrivateImportUsage]
    """The reader's read of stored view ``view``'s rows, through ``reference`` (the view's
    reference in the governed statement, which optimization answers from its stored table): the
    view's own columns, its row rules applied over the kept input columns and each output computed
    from a column masked for it masked with that column's mask, one computed from a column another
    view hides from it refused, as one a base table hides is by the V-rules where the definition
    names it, and one a star reads from a column hidden from it withheld as NULL of its type (a
    star reads, for each reader, only the columns it may see). A reader whose rules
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

    ``history``: the stored rows are a bitemporal view's kept history (REQ-2131, amended
    2026-12-13), written with no input column beside the view's own. A row rule on an input is
    read over the view's output that holds its column (:func:`stored_beside`), and refused by
    name where no output does; ``stored`` is not read."""
    from provisa.compiler.naming import apply_sql_name  # noqa: PLC0415
    from provisa.compiler.stage2 import view_table_ids  # noqa: PLC0415
    from provisa.security.masking import MaskType, mask_expression, null_of  # noqa: PLC0415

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
    # A table a code command is given reaches the rows through the command (REQ-2249), held above
    # by its relationship to the view; any other read of an input is counted here.
    reads = table_reads(definition, gov.table_map, views, commands, given=False)
    inputs = Counter(table_id for _, table_id in rule_inputs(definition, gov.table_map))
    for table_id in sorted(t for t in inputs if t in gov.rls_rules and reads[t] > inputs[t]):
        # The stored row's input row is filtered; another read of the table is any of its rows.
        raise PermissionError(
            f"[V003] This role's row rule on table {_table_name(table_id, gov)!r} cannot "
            f"filter view {view!r}: it reads that table again, where its stored rows carry no "
            "values of the row it reads"
        )
    for table_id in sorted(tables_read(definition, gov.table_map, views, commands) - filtered):
        if table_id in gov.rls_rules:
            raise PermissionError(
                f"[V003] This role's row rule on table {_table_name(table_id, gov)!r} cannot "
                f"filter view {view!r}: "
                "its stored rows carry no values of that table's columns"
            )

    read_views = set(view_table_ids(gov.table_map, views).values())
    unknown: list[str] = []
    calls: list[str] = []
    read_tables = table_reads(
        definition,
        gov.table_map,
        views,
        commands,
        unknown=unknown,
        transforms=state.column_transforms,
        calls=calls,
        columns=column_types(gov),
    )
    # A table a code command is given (through any view below): the command reads every column
    # of it (REQ-2249), so a column hidden from the reader there narrows the read.
    commanded = {t for t, count in read_tables.items() if count > reads[t]}
    if not _narrows(set(read_tables), bool(unknown or calls), read_views, gov, commanded):
        # REQ-2131: a reader whose rules narrow nothing reads the stored rows as they are; what
        # each output is computed from matters only to a mask, a hidden column or a rule.
        return exp.select(
            *(
                exp.alias_(exp.column(name, table=held, quoted=True), name, quoted=True)
                for name in (apply_sql_name(p) for p, _ in gov.all_columns.get(view_table_id, []))
            )
        ).from_(_stored_as(reference, held))
    if calls:
        # REQ-2131 (lead decision, fail closed): a function that is none of PostgreSQL's nor a
        # registered transform may read any table, so what its result is computed from is not
        # known: a read the reader's rules narrow is refused, as of such a function in FROM.
        raise ViewRelationUntraced(
            view, calls[0], "a function that is none of PostgreSQL's nor a registered transform"
        )
    lineage, traced = _traced(
        view,
        definition,
        gov,
        views,
        state.column_transforms,
        commands,
    )
    outputs: Outputs = []
    for out, found in traced:
        # An output that is a given table's relationship key, exactly the command's output and
        # nothing else, derives from that key column only (REQ-2131, amended b0823d303a).
        key = [
            (table_id, input_column)
            for table_id, (_, input_column, view_column) in sorted(keys.items())
            if out == view_column and lineage.is_command_output(found, table_id, view_column)
        ]
        outputs.append((out, frozenset(key) if key else lineage.expand(found)))

    def hidden(table_id: int, column: str) -> bool:
        """Whether a view the definition reads, or a table a code command is given, hides
        ``column`` from the reader. Any other base table's hidden column is refused by the
        V-rules, which read the definition down to its tables; they judge a command's read as all
        of its table the reader is served, so a column it hides is reached only here."""
        visible = gov.visible_columns.get(table_id)
        return (
            (table_id in read_views or table_id in commanded)
            and visible is not None
            and column not in visible
        )

    items: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    for physical, dtype in gov.all_columns.get(view_table_id, []):
        name = apply_sql_name(physical)
        value: exp.Expr = exp.column(name, table=held, quoted=True)  # pyright: ignore[reportPrivateImportUsage]
        derived_from = lineage_of(outputs, name)
        if derived_from is None:
            derived_from = lineage_of(outputs, physical)
        if derived_from is None:
            raise PermissionError(
                f"[V003] Column {name!r} of view {view!r} is no output of its definition: what "
                "it holds cannot be traced"
            )
        for table_id, column in sorted(derived_from):
            if hidden(table_id, column):
                raise PermissionError(f"[V003] Column {column!r} is not visible to this role")
        if any(table_id == _HIDDEN_BY_STAR for table_id, _ in derived_from):
            # REQ-2131 (amended 2026-12-22, maintainer): the reader's star reads only the columns
            # it may see, so an output computed from one it may not is withheld from it as NULL.
            items.append(exp.alias_(null_of(dtype), name, quoted=True))
            continue
        for table_id, column in sorted(derived_from):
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

    read = exp.select(*items).from_(_stored_as(reference, held))
    where = all_of(filters)
    return read if where is None else read.where(where)


def _stored_as(reference: exp.Table, held: str) -> exp.Table:
    """The view's stored table, read under the name ``held`` its reference has."""
    stored_table = reference.copy()
    stored_table.set("alias", exp.TableAlias(this=exp.to_identifier(held)))
    return stored_table


def _narrows(
    tables: Collection[int],
    unknown: bool,
    read_views: Collection[int],
    gov: "GovernanceContext",
    commanded: Collection[int],
) -> bool:
    """Whether the reader has a row rule, a mask, members reading differently, or a hidden column,
    on any of ``tables`` a definition reads: only then is what a stored view's
    outputs are computed from read (REQ-2131). A definition reading a relation that is no
    registered table, view or command (``unknown``) could be reading one of them by another name:
    any such rule of the reader's, on any table, narrows it, and so does a column hidden from the
    reader on any table: the V-rules refuse a base table's hidden column only where the definition
    names it (:func:`view_read.narrowed`). A table a code command is given (``commanded``) is read
    whole by the command, whose arguments name no column: a column hidden from the reader on it
    narrows the read too."""
    from provisa.mv.view_read import narrowed as table_narrowed  # noqa: PLC0415

    masked = {table_id for table_id, _ in gov.masking_rules}

    def narrowed(table_id: int) -> bool:
        return (
            table_id in gov.rls_rules
            or table_id in masked
            or table_id in gov.member_reads
            or (table_id in read_views and gov.visible_columns.get(table_id) is not None)
        )

    if unknown:
        return any(
            narrowed(t) for t in {*gov.rls_rules, *masked, *gov.member_reads, *read_views}
        ) or any(table_narrowed(t, gov) for t in gov.visible_columns)
    # A column hidden from the reader on any table read narrows it: a star in the definition reads,
    # for the reader, only the columns it may see (REQ-2131, amended 2026-12-22).
    return any(narrowed(table_id) for table_id in tables) or any(
        table_narrowed(t, gov) for t in {*tables, *commanded}
    )


def filters_rows(definition: str, gov: "GovernanceContext") -> bool:
    """Whether the reader has a row rule on an input whose values the stored rows of
    ``definition`` keep: the read filters over kept columns, so it reads what the stored table
    holds (:func:`stored_rule_inputs`)."""
    return any(table_id in gov.rls_rules for _, table_id in rule_inputs(definition, gov.table_map))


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
    is built with the rules in force by its first build."""
    from provisa.compiler.stage2 import context_table_map  # noqa: PLC0415
    from provisa.federation.replica_converge import builds_here  # noqa: PLC0415
    from provisa.mv.view_inputs import model_definition  # noqa: PLC0415
    from provisa.mv.view_read import build_of  # noqa: PLC0415
    from provisa.pgwire._pipeline import view_commands  # noqa: PLC0415

    stored_reads = getattr(state, "stored_view_reads", None) or set()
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
        definition = model_definition(
            view, mv.semantic_sql, state.view_context, view_commands(state)
        )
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
