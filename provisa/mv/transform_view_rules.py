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
* A reader narrowed by a mask, a row rule or a hidden column on anything the view reads
  (:func:`narrowing`) reads the stored rows only when the view's definition is in the plain form
  (:func:`plain_outputs`; REQ-2131, amended 2026-12-24): one SELECT over tables and views named
  directly, joined with ON, each output a column or a call with an alias of its own, each column
  one table's under any engine's rule of letter case. Any other form is refused by name
  (:class:`ViewNotPlain`): what is not known to be read rightly is not read.
* That read (:func:`reader_rows`) filters the stored rows with the reader's row rule on each input,
  read over those kept columns, and masks each output computed from a column masked for the reader,
  with that column's mask. A reader nothing narrows reads the stored rows as they are.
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
import itertools
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlglot import Dialect, exp
from sqlglot.errors import ParseError
from sqlglot.generators.postgres import PostgresGenerator
from sqlglot.parsers.postgres import PostgresParser
from sqlglot.tokens import TokenType

from provisa.compiler.sql_types import key_list
from provisa.compiler.view_expand import parsed_view, view_of
from provisa.core.read_refusal import ReadRefused

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.mv.models import MVDefinition

#: Where a kept input column is stored: the input's alias in the definition, then the column.
_RULE_INPUT = "__rule_input_{alias}__{column}"
RULE_INPUT_PREFIX = "__rule_input_"

#: Registered columns, each (table id, registered column name).
Lineage = frozenset[tuple[int, str]]


def rule_input(alias: str, column: str) -> str:
    """The stored table's name for input ``column`` of the input read as ``alias``."""
    return _RULE_INPUT.format(alias=alias, column=column)


class RowRuleUnheld(PermissionError):
    """A row rule on an input of a bitemporal view that no output of its kept history holds the
    column of: the history cannot be read under it (REQ-2131, amended 2026-12-13). Raised under
    the approval hook's filter, it is the hook's filter that cannot be applied to the stored rows
    the view is read from (REQ-203)."""


class ViewNotPlain(RowRuleUnheld):
    """A view read from its stored rows alone, read by a role a rule on what it reads narrows,
    whose definition is not in the plain form those rules can be held on (REQ-2131, amended
    2026-12-24)."""

    def __init__(self, view: str, over: str, why: str) -> None:
        super().__init__(
            f"[V003] This role's rules on {over} cannot filter view {view!r}: it is read from its "
            f"stored rows, and its definition {why}. Under such rules only a plain definition is "
            "read: one SELECT over tables and views named directly, joined with ON, each output a "
            "column or a call with its own alias. Put grouping, ordering or nesting in an ordinary "
            "view on top of it."
        )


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


def _read_as(node: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    """The name a relation or an output is read by: its alias, else its own name, as PostgreSQL
    folds it (``AS S`` is ``s``)."""
    from provisa.compiler.cte_utils import folded_identifier  # noqa: PLC0415

    alias = node.args.get("alias")
    named = alias.this if isinstance(alias, exp.TableAlias) else alias
    return folded_identifier(named if named is not None else node.this)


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
            found.append((_read_as(relation), table_id))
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


# --- the plain form -------------------------------------------------------------------------------


def _key(name: str) -> str:
    """One key for every spelling an engine could take for the same name: letter case aside, and
    cut where PostgreSQL cuts a name (63 bytes)."""
    return name.encode()[:63].decode(errors="ignore").casefold()


def _output_key(item: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    return _key(item.alias_or_name)


def _spellings(gov: "GovernanceContext", table_id: int, column: str) -> set[str]:
    """The key of each name a definition may read registered ``column`` by."""
    from provisa.compiler.naming import apply_sql_name  # noqa: PLC0415

    published = gov.published_name.get((table_id, column), column)
    return {_key(column), _key(apply_sql_name(column)), _key(published)}


def _hidden(gov: "GovernanceContext", table_id: int, column: str) -> bool:
    visible = gov.visible_columns.get(table_id)
    return visible is not None and column not in visible


class _Derived(NamedTuple):
    """What a value is computed from: the columns the definition ``read`` by name, and those of
    the tables a code command was ``given``, any of which it may have read."""

    read: Lineage
    given: Lineage

    def __or__(self, other: "_Derived") -> "_Derived":  # type: ignore[override]
        return _Derived(self.read | other.read, self.given | other.given)


_NOTHING = _Derived(frozenset(), frozenset())


class _NotPlain(Exception):
    """Why a definition is not in the plain form."""


#: Calls PostgreSQL's grammar writes as any function is, and pg_proc does not list.
_GRAMMAR_SCALARS = frozenset({"coalesce", "nullif", "greatest", "least"})
_GRAMMAR_CALLS = _GRAMMAR_SCALARS | {"row", "grouping", "xmlforest", "xmlconcat", "json_array"}
#: Those it writes in a syntax of their own: the function each is a call of, and what it is given.
_SPOKEN_CALLS: dict[type, tuple[str, tuple[str, ...]]] = {
    exp.Trim: ("btrim", ("this", "expression")),
    exp.StrPosition: ("position", ("this", "substr")),
    exp.Substring: ("substring", ("this", "start", "length")),
    exp.Overlay: ("overlay", ("this", "expression", "from_", "for_")),
}
_SPOKEN = frozenset(
    {"CAST", "EXTRACT", "TRIM", "POSITION", "SUBSTRING", "OVERLAY", "NORMALIZE", "XMLTABLE"}
    | {"XMLELEMENT", "JSON_TABLE", "JSON_OBJECT", "JSON_OBJECTAGG", "JSON_VALUE"}
)


class _WrittenParser(PostgresParser):
    """PostgreSQL's parser, reading each function call as it is written: its name and what it is
    given. sqlglot's own reads another dialect's function of a name (``ifnull``), or one quoted
    (``"Upper"``), as the PostgreSQL function it takes it for, and leaves out what it is given
    beyond that one's arguments."""

    FUNCTIONS = {}
    FUNCTION_PARSERS = {
        name: read for name, read in PostgresParser.FUNCTION_PARSERS.items() if name in _SPOKEN
    }
    NO_PAREN_FUNCTION_PARSERS = {
        name: read
        for name, read in PostgresParser.NO_PAREN_FUNCTION_PARSERS.items()
        if name in ("ANY", "CASE", "VARIADIC")
    }


@functools.lru_cache(maxsize=512)
def _as_written(sql: str) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``sql``, a view's definition, with each call as it is written (:class:`_WrittenParser`):
    one tree for every read of it, so never changed."""
    dialect = Dialect.get_or_raise("postgres")
    tokens = dialect.tokenize(sql)
    for name, opened in itertools.pairwise(tokens):
        if name.token_type == TokenType.IDENTIFIER and opened.token_type == TokenType.L_PAREN:
            if name.text.upper() in _SPOKEN:
                raise _NotPlain(f'calls "{name.text}", which is no function of PostgreSQL\'s own')
    try:
        (tree, *more) = [t for t in _WrittenParser(dialect=dialect).parse(tokens, sql) if t]
    except ParseError as why:
        raise _NotPlain("is written in a form that is not read") from why
    if more:
        raise _NotPlain("is not one SELECT")
    return tree


def _said(node: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    return node.sql(dialect="postgres", normalize_functions=False)


class _Overload(NamedTuple):
    parameters: tuple[int, ...]
    defaults: int
    variadic: bool
    returns: int
    scalar: bool


@functools.lru_cache(maxsize=1)
def _functions() -> dict[str, list[_Overload]]:
    """pg_catalog's functions by name, as PostgreSQL 17's pg_proc lists them."""
    from provisa.pgcatalog_core.pg17_procs import PROCS  # noqa: PLC0415
    from provisa.pgcatalog_core.types import PG_CATALOG_OID  # noqa: PLC0415

    found: dict[str, list[_Overload]] = {}
    for row in PROCS:
        if row[2] != PG_CATALOG_OID:
            continue
        parameters = tuple(int(oid) for oid in row[18].split())
        scalar = row[8] == "f" and not row[12]
        overload = _Overload(parameters, row[16], bool(row[6]), row[17], scalar)
        found.setdefault(row[1], []).append(overload)
    return found


#: The operators and grammar a plain expression is written with, beside columns, literals, casts
#: and calls. Any node of another class is refused.
_PLAIN_NODES = (
    exp.Identifier, exp.Literal, exp.Boolean, exp.Null, exp.Paren, exp.Not, exp.Neg, exp.And,
    exp.Or, exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE, exp.Is, exp.NullSafeEQ,
    exp.NullSafeNEQ, exp.Like, exp.ILike, exp.Between, exp.Add, exp.Sub, exp.Mul, exp.Div,
    exp.Mod, exp.DPipe, exp.Interval, exp.Var, exp.DataType, exp.DataTypeParam, exp.AtTimeZone,
)  # fmt: skip
#: Those of them that are an operator PostgreSQL calls a function for: such an output is a call.
_OPERATOR_CALLS = (
    exp.Neg, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.DPipe, exp.AtTimeZone, exp.EQ,
    exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE, exp.Like, exp.ILike,
)  # fmt: skip


#: The grammar's calls written with no parentheses that read no more than the clock.
_NOW = (exp.CurrentDate, exp.CurrentTime, exp.CurrentTimestamp, exp.Localtime, exp.Localtimestamp)


def _set(node: exp.Expr) -> set[str]:  # pyright: ignore[reportPrivateImportUsage]
    """The parts ``node`` is written with."""
    return {k for k, v in node.args.items() if v not in (None, False, "") and v != []}


def _only(node: exp.Expr, *parts: str) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """Refuse ``node`` written with any part but ``parts``."""
    names = {"group": "GROUP BY", "order": "ORDER BY", "with_": "WITH", "using": "USING"}
    for part in sorted(_set(node) - {*parts}):
        raise _NotPlain(f"has {names.get(part, part.replace('_', ' ').upper())}")


def _call_of(call: exp.Expr) -> tuple[str, list[exp.Expr]] | None:  # pyright: ignore[reportPrivateImportUsage]
    """The function ``call`` names, as PostgreSQL folds it, and what it gives it, in order; None
    for a node that is no call of a function by name."""
    if isinstance(call, exp.Anonymous):
        quoted = isinstance(call.this, exp.Identifier)
        name = call.name if quoted else call.name.lower()
        return name, [value for given in call.expressions for value in _given_by(given)] + [
            ordered.this
            for within in [call.parent]
            if isinstance(within, exp.WithinGroup) and within.this is call
            for ordered in within.expression.expressions
        ]
    if type(call) not in _SPOKEN_CALLS:
        return None
    name, parts = _SPOKEN_CALLS[type(call)]
    return name, [call.args[part] for part in parts if call.args.get(part) is not None]


def _given_by(argument: exp.Expr) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """The values an ``argument`` gives as it is written: ``DISTINCT a``, ``a ORDER BY b``, ``*``."""
    if isinstance(argument, exp.Star):
        return []
    if isinstance(argument, exp.Distinct):
        return argument.expressions
    if isinstance(argument, exp.Order):
        return _given_by(argument.this)
    return [argument]


def _grammars(call: exp.Expr, names: Collection[str]) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``call`` is of the grammar's ``names``: one quoted is a function's."""
    return (
        isinstance(call, exp.Anonymous)
        and isinstance(call.this, str)
        and (call.name.lower() in names)
    )


def _own_type(kind: exp.DataType) -> bool:
    """Whether a type is PostgreSQL's own: any other's cast is a user's function."""
    from provisa.pgcatalog_core.types import OIDS_BY_NAME  # noqa: PLC0415

    return _type_name(kind) in OIDS_BY_NAME


_TYPE_WORDS = {
    "int": "int4", "integer": "int4", "bigint": "int8", "smallint": "int2", "decimal": "numeric",
    "real": "float4", "double precision": "float8", "double": "float8", "boolean": "bool",
    "char": "bpchar", "string": "text",
}  # fmt: skip


def _type_name(kind: exp.DataType) -> str:
    """The name in PostgreSQL's pg_type of type ``kind``, as sqlglot writes it for PostgreSQL, an
    array by its element's; a type of another schema by both names."""
    if isinstance(kind, (exp.ObjectIdentifier, exp.PseudoType)):  # oid, regclass, record
        return kind.name.lower()
    if _is_array(kind) and kind.expressions:
        return _type_name(kind.expressions[0])
    if isinstance(kind.this, exp.Interval):
        return "interval"
    if kind.this != exp.DType.USERDEFINED:
        name = (PostgresGenerator.TYPE_MAPPING.get(kind.this) or kind.this.value).lower()
        return _TYPE_WORDS.get(name, name)
    named = kind.args["kind"]
    parts = [part.name for part in named.flatten()] if isinstance(named, exp.Dot) else [named]
    names = [part if isinstance(part, str) else part.name for part in parts]
    return ".".join(names[1:] if names[0].lower() == "pg_catalog" else names)


#: Types PostgreSQL turns into one another by itself where a call takes the other, in the order it
#: does: each into any after it in its row.
_FAMILIES = (
    ("int2", "int4", "int8", "numeric", "float4", "float8"),
    ("date", "timestamp", "timestamptz"),
)
#: Those of its polymorphic parameters that take a value of every type.
_ANY_TYPES = frozenset(
    {"any", "anyelement", "anynonarray", "anycompatible", "anycompatiblenonarray"}
)
_TEXTS = frozenset({"text", "varchar", "bpchar", "name", "char"})


def _takes(parameter: str, given: str) -> bool:
    """Whether a function's ``parameter`` takes a value of type ``given``."""
    if parameter == given or parameter in _ANY_TYPES or given == "unknown":
        return True
    if parameter in ("anyarray", "anycompatiblearray"):
        return given.startswith("_")
    if parameter in _TEXTS and given in _TEXTS:
        return True
    return any(
        given in family and parameter in family and family.index(given) <= family.index(parameter)
        for family in _FAMILIES
    )


#: Each column's types, by its key and by its relation's and its own (:func:`_of`): what a call's
#: arguments are judged by; none for a column of a type PostgreSQL has not.
_Types = Mapping[str, Collection[str]]


#: The type of a value whose type is not told: no parameter of one type is known to take it.
_UNTOLD = "?"
_ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.BitwiseAnd, exp.BitwiseOr)
#: The type of each node that is of one, whatever it is given.
_NODE_TYPES: tuple[tuple[tuple[type, ...], frozenset[str]], ...] = (
    ((exp.Null,), frozenset({"unknown"})),
    ((exp.DPipe, exp.JSONExtractScalar), frozenset({"text"})),
    ((exp.Boolean, exp.Predicate, exp.Connector, exp.Not), frozenset({"bool"})),
    ((exp.Extract,), frozenset({"numeric"})),
    ((exp.CurrentDate,), frozenset({"date"})),
    ((exp.CurrentTimestamp,), frozenset({"timestamptz"})),
    ((exp.Localtimestamp,), frozenset({"timestamp"})),
    ((exp.Interval,), frozenset({"interval"})),
)


_OF = "\0"


def _of(relation: str, column: str) -> str:
    return f"{_key(relation)}{_OF}{_key(column)}"


def _types(node: exp.Expr, columns: _Types) -> frozenset[str]:  # pyright: ignore[reportPrivateImportUsage]
    """The types ``node`` may be of: ``unknown`` for a literal PostgreSQL gives the type its place
    asks for, :data:`_UNTOLD` where it is not told here."""
    found = _told(node, columns)
    return frozenset({_UNTOLD} if not found else found)


def _told(node: exp.Expr, columns: _Types) -> Collection[str]:  # pyright: ignore[reportPrivateImportUsage]
    if isinstance(node, exp.Column):
        named = columns.get(_of(node.table, node.name)) if node.table else None
        return columns.get(_key(node.name), ()) if named is None else named
    if isinstance(node, exp.Cast):
        return {
            _array_of(_type_name(kind)) if _is_array(kind := node.args["to"]) else _type_name(kind)
        }
    if isinstance(node, exp.Literal):
        return {"unknown" if node.is_string else "int4" if node.is_int else "numeric"}
    if isinstance(node, (exp.Paren, exp.Neg, exp.Subquery, exp.Window, exp.Filter)):
        return _types(node.this, columns)
    if isinstance(node, exp.Select) and node.expressions:
        return _types(node.expressions[0].unalias(), columns)
    if isinstance(node, exp.Case):
        given = [branch.args["true"] for branch in node.args["ifs"]]
        given += [node.args["default"]] if node.args.get("default") is not None else []
        return _any_of(given, columns)
    if isinstance(node, exp.Array):
        return {_array_of(t) if t != _UNTOLD else t for t in _any_of(node.expressions, columns)}
    if isinstance(node, _ARITHMETIC):
        return _computed_type(_types(node.this, columns), _types(node.expression, columns))
    if _grammars(node, _GRAMMAR_SCALARS):
        return _any_of(node.expressions, columns)
    if _call_of(node) is not None:
        return _returned(node, columns)
    return next((held for kinds, held in _NODE_TYPES if isinstance(node, kinds)), ())


def _returned(call: exp.Expr, columns: _Types) -> set[str]:  # pyright: ignore[reportPrivateImportUsage]
    """The types ``call`` gives a value of: of the function its arguments are of exactly the types
    of, where there is one, as PostgreSQL chooses, and one polymorphic of those it is given."""
    called = _call_of(call)
    assert called is not None  # asked only of a call
    given = [_types(argument, columns) for argument in called[1]]
    fitting = _fitting(call, columns)
    exact = [o for o in fitting if all({_oid_name(p)} == t for p, t in zip(o.parameters, given))]
    found: set[str] = set()
    for overload in exact or fitting:
        returned = _oid_name(overload.returns)
        if not returned.startswith("any"):
            found.add(returned)
            continue
        taken = zip([_oid_name(oid) for oid in overload.parameters], given, strict=False)
        elements = {t.removeprefix("_") for p, types in taken if p.startswith("any") for t in types}
        array = returned.endswith("array") and returned not in _ANY_TYPES
        found |= {_array_of(t) if array and t != _UNTOLD else t for t in elements or {_UNTOLD}}
    return found


def _any_of(nodes: Iterable[exp.Expr], columns: _Types) -> set[str]:  # pyright: ignore[reportPrivateImportUsage]
    """The types a value of one of ``nodes`` may be of."""
    found = {t for node in nodes for t in _types(node, columns)}
    return found - {"unknown"} or found


def _computed_type(left: frozenset[str], right: frozenset[str]) -> frozenset[str]:
    """The types an arithmetic operator gives of two values' types."""
    numbers = frozenset(_FAMILIES[0])
    if left <= numbers and right <= numbers:
        return left | right
    if right == {"interval"} and left <= {"timestamp", "timestamptz", "interval"}:
        return left
    return frozenset()


def _is_array(kind: exp.DataType) -> bool:
    return kind.this == exp.DType.ARRAY


def _array_of(element: str) -> str:
    """pg_type's name of the array of ``element``."""
    return f"_{element}"


@functools.lru_cache(maxsize=1024)
def _oid_name(oid: int) -> str:
    from provisa.pgcatalog_core.pg17 import TYPES  # noqa: PLC0415

    return TYPES[oid][1]


def _fitting(call: exp.Expr, columns: _Types) -> list[_Overload]:  # pyright: ignore[reportPrivateImportUsage]
    """The functions of pg_catalog ``call`` may be, by its name and the number and types of what it
    is given: a call none of them takes is of a user's function of that name (REQ-2131, amended
    2026-12-22)."""
    called = _call_of(call)
    assert called is not None  # asked only of a call
    name, arguments = called
    given = [_types(argument, columns) for argument in arguments]

    def parameters(overload: _Overload) -> list[str]:
        named = [_oid_name(oid) for oid in overload.parameters]
        return named + named[-1:] * (len(given) - len(named)) if overload.variadic else named

    def takes(overload: _Overload) -> bool:
        needed = len(overload.parameters) - (1 if overload.variadic else overload.defaults)
        return needed <= len(given) <= len(parameters(overload)) and (
            overload.variadic
            or all(
                any(_takes(parameter, t) for t in types)
                for parameter, types in zip(parameters(overload), given, strict=False)
            )
        )

    found = [o for o in _functions().get(name, []) if takes(o)]
    # An argument that may be of two types is taken whichever it is of.
    taken = all(
        any(o.variadic or _takes(parameters(o)[at], t) for o in found)
        for at, types in enumerate(given)
        for t in types
    )
    return found if taken else []


def _unknown_call(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    transforms: Collection[str],
    commands: Mapping[str, dict],
    columns: _Types,
) -> str | None:
    """Why ``tree`` may read any table (REQ-2131, amended 2026-12-22): a call it makes of a
    function, operator or type that is neither PostgreSQL's own nor registered. A name no relation
    gives, read of a row (``e.f``, ``(e).f``), is such a call: PostgreSQL reads it as ``f(e)``."""
    from provisa.transpiler.server_functions import (  # noqa: PLC0415
        refused_in_a_governed_statement,
    )

    types = _tree_types(tree, commands, columns)
    pivots = tree.find(exp.Pivot) is not None  # its columns are named by the rows

    def unknown(node: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
        if isinstance(node, exp.Operator):
            return not str(node.args["operator"]).lower().startswith("pg_catalog.")
        if isinstance(node, exp.DataType):
            return not _own_type(node)
        if isinstance(node, exp.Column):
            of_row = bool(node.table) and isinstance(node.this, exp.Identifier)
            return of_row and not pivots and _key(node.name) not in types
        if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Identifier):
            return _key(node.expression.name) not in types
        if (called := _call_of(node)) is None:
            return False
        schema = _call_schema(node)
        if schema not in ("", "pg_catalog"):
            return True
        if not schema and (
            _transform_of(node, transforms) is not None
            or _command_called(node.parent, commands)
            or _grammars(node, _GRAMMAR_CALLS)
        ):
            return False
        if refused_in_a_governed_statement(called[0], True) is not None:
            return True  # it runs SQL it is given, or reads the server's own
        return not _fitting(node, types)

    found = next((node for node in tree.walk() if unknown(node)), None)
    if found is None:
        return None
    if isinstance(found, exp.Column):
        return f"reads {_said(found)}, which is no column of what it reads"
    return f"calls {_said(found)}, which is no function, operator or type of PostgreSQL's own"


def _tree_types(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    commands: Mapping[str, dict],
    columns: _Types,
) -> dict[str, set[str]]:
    """``columns`` with those ``tree`` itself names: the outputs of the code commands it calls, and
    of its nested queries, each of the type of what it is computed from. Two queries of one may
    read two relations by one name, so a column of a nested one is of every type its name has."""
    nested = any(query is not tree for query in tree.find_all(exp.Query))
    types = {n: set(held) for n, held in columns.items() if not (nested and _OF in n)}
    for table in tree.find_all(exp.Table):
        if _command_called(table, commands):
            for column in commands[table.this.name.lower()].get("output_columns") or []:
                types.setdefault(_key(column["name"]), set()).update(_declared(column["type"]))
    for column in tree.find_all(exp.ColumnDef, exp.JSONColumnDef):
        types.setdefault(_key(column.name), set())
    for alias in reversed(list(tree.find_all(exp.Alias, exp.TableAlias))):  # innermost first
        if isinstance(alias, exp.Alias):
            name, value = _key(alias.alias), alias.this
            if name in types or not isinstance(value, exp.Column) or _key(value.name) != name:
                types.setdefault(name, set()).update(_types(value, types))
            continue
        body = alias.parent.this if isinstance(alias.parent, (exp.CTE, exp.Subquery)) else None
        outputs = body.expressions if isinstance(body, exp.Select) else []
        for at, column in enumerate(alias.args.get("columns") or []):
            told = at < len(outputs) and not outputs[at].is_star
            computed = _types(outputs[at].unalias(), types) if told else {_UNTOLD}
            types.setdefault(_key(column.name), set()).update(computed)
            if not nested:
                types[_of(alias.name, column.name)] = {*computed}
    for relation in tree.find_all(exp.Table, exp.Subquery):
        if (row := _key(relation.alias_or_name)) in types:
            types[row].add(_UNTOLD)  # the relation's whole row, read by its name
    return types


def _command_called(node: exp.Expr | None, commands: Collection[str]) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    return (
        isinstance(node, exp.Table)
        and not node.db
        and isinstance(node.this, exp.Anonymous)
        and node.this.name.lower() in commands
    )


def _call_schema(call: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    """The schema ``call`` is written with, as PostgreSQL folds it."""
    from provisa.compiler.cte_utils import folded_identifier  # noqa: PLC0415

    above = call.parent
    if isinstance(above, exp.Table) and above.this is call:
        return folded_identifier(above.args["db"]) if above.args.get("db") else ""
    if isinstance(above, exp.Dot) and above.expression is call:
        named = above.this
        return folded_identifier(named) if isinstance(named, exp.Identifier) else _said(named)
    return ""


def _scalar(tree: exp.Expr) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """Refuse an expression of anything but columns, literals, operators, casts and calls of
    PostgreSQL's own functions of one row that give one value."""
    from provisa.transpiler.server_functions import (  # noqa: PLC0415
        refused_in_a_governed_statement,
    )

    for node in tree.walk():
        if isinstance(node, _PLAIN_NODES):
            continue
        if isinstance(node, exp.Column):
            if _set(node) - {"this", "table"} or not isinstance(node.this, exp.Identifier):
                raise _NotPlain(f"reads {_said(node)}")
            continue
        if isinstance(node, exp.In) and not _set(node) - {"this", "expressions"}:
            continue
        if isinstance(node, (exp.Cast, exp.Extract, *_NOW)) or _grammars(node, _GRAMMAR_SCALARS):
            continue
        said = _said(node)
        called = _call_of(node)
        if called is None:
            raise _NotPlain(f"has {said}, which is neither a column nor a call")
        name, _ = called
        overloads = _functions().get(name, [])
        if not (overloads and all(o.scalar for o in overloads)):
            raise _NotPlain(f"calls {said}, which is no function of one row giving one value")
        if refused_in_a_governed_statement(name, True) is not None:
            raise _NotPlain(f"calls {said}, which reads its server")


def _conditions(select: exp.Select) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """What chooses the rows of a plain ``select``: its WHERE and each join's ON."""
    where = select.args.get("where")
    joins = [join.args["on"] for join in select.args.get("joins") or []]
    return joins if where is None else [where.this, *joins]


def _plain_select(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    transforms: Collection[str],
    commands: Mapping[str, dict],
) -> exp.Select:
    """``tree`` when it is written in the plain form (REQ-2131, amended 2026-12-24): judged by what
    it may hold, so a clause, a relation or an expression not named here is refused."""
    if not isinstance(tree, exp.Select):
        raise _NotPlain("is not one SELECT")
    _only(tree, "expressions", "from_", "joins", "where")
    if tree.args.get("from_") is None:
        raise _NotPlain("reads no table")
    _only(tree.args["from_"], "this")
    for join in tree.args.get("joins") or []:
        _only(join, "this", "on", "side", "kind")
        if join.args.get("on") is None or join.kind not in ("", "INNER", "OUTER"):
            raise _NotPlain("joins without ON")
    relations = _relations(tree)
    for relation in relations:
        if not isinstance(relation, exp.Table):
            raise _NotPlain("reads a nested query or a relation it does not name directly")
        _only(relation, "this", "db", "catalog", "alias")
        if (alias := relation.args.get("alias")) is not None:
            _only(alias, "this")
        if isinstance(relation.this, exp.Identifier):
            continue
        command = _command_of(relation, commands)
        if command is None:
            raise _NotPlain(f"reads {_said(relation)}, which names no table")
        _command_values(relation, command)
    for condition in _conditions(tree):
        _scalar(condition)
    for item in tree.expressions:
        if _transform_of(item, transforms) is not None:
            for argument in item.expressions:
                _scalar(argument)
        elif isinstance(item, exp.Star):
            # A code resolver's bridge (codesource.resolver.call_tree): the command's own outputs.
            _only(item)
            if len(relations) != 1 or isinstance(relations[0].this, exp.Identifier):
                raise _NotPlain("reads * in place of the columns it gives")
        else:
            value = item.unalias().unnest() if isinstance(item, exp.Alias) else item
            _scalar(value)
            called = isinstance(value, _OPERATOR_CALLS) or (
                isinstance(value, exp.Func) and not isinstance(value, exp.Connector)
            )
            if not isinstance(value, exp.Column) and not (called and isinstance(item, exp.Alias)):
                said = _said(item)
                raise _NotPlain(f"gives {said}, which is neither a column nor a call with an alias")
    return tree


def _transform_of(item: exp.Expr, transforms: Collection[str]) -> str | None:  # pyright: ignore[reportPrivateImportUsage]
    """The column transform, of ``transforms`` in lower case, the output ``item`` calls."""
    if not isinstance(item, exp.Anonymous) or not isinstance(item.this, str):
        return None
    return item.name.lower() if item.name.lower() in transforms else None


def _command_values(call: exp.Table, command: dict) -> None:
    """Refuse a code command given, beside the tables it is given, a value read from a row."""
    from provisa.compiler.sql_validator import command_table_arguments  # noqa: PLC0415

    tables = len(command_table_arguments(call, command))
    values = [v for v in call.this.expressions if not (isinstance(v, exp.Literal) and v.is_string)]
    # A table may be given by its bare name, which reads as a column does.
    rows = [v for v in values if v.find(exp.Column, exp.Query) is not None]
    if len(rows) > tables or any(not isinstance(v, exp.Column) for v in rows):
        raise _NotPlain(f"calls {call.this.name} over a value of a row")
    for value in values:
        if value not in rows:
            _scalar(value)


#: A relation of a plain definition: what each of its columns is computed from, by the column's
#: key; None for a key two of its columns share.
_Relation = dict[str, "_Derived | None"]


class _Plain:
    """The outputs of a definition in the plain form, with what each is computed from."""

    def __init__(
        self,
        gov: "GovernanceContext",
        state: Any,
        views: Mapping[str, str],
        commands: Mapping[str, dict],
        as_written: Callable[[str | None], str | None],
    ) -> None:
        from provisa.mv.view_read import _owned_reads, view_names  # noqa: PLC0415

        self.gov, self.state, self.views, self.as_written = gov, state, views, as_written
        self.commands = {name.lower(): command for name, command in commands.items()}
        self.names = view_names(views, gov.table_map)
        self.owned = _owned_reads(state)
        self.transforms = _transforms(state)

    def outputs(
        self, view: str | None, definition: str, keys: Mapping[int, tuple[str, str, str]]
    ) -> dict[str, _Derived]:
        written = self.as_written(view)
        author = None
        if written is not None:
            # The model names a definition's tables anew, and a clause written on one is lost.
            author = _plain_select(_as_written(written), self.transforms, self.commands)
        select = _plain_select(_as_written(definition), self.transforms, self.commands)
        reads = _reads(definition, self.gov.table_map, self.views, self.commands, self.owned)
        types = _column_types(reads.bodies[0].relations, self.gov)
        for tree in [select] if author is None else [author, select]:
            if (why := _unknown_call(tree, self.transforms, self.commands, types)) is not None:
                raise _NotPlain(why)
        relations: dict[str, _Relation] = {}
        for relation in _relations(select):
            alias = _key(relation.alias_or_name)
            if alias in relations:
                raise _NotPlain(f"reads two relations by the name {relation.alias_or_name!r}")
            relations[alias] = self._relation(relation)
        self._backed_keys(select, relations, keys)
        items = select.expressions
        aliased = {
            _output_key(i): self._computed(i.this, relations)
            for i in items
            if isinstance(i, exp.Alias)
        }
        chosen = _NOTHING
        for part in [*items, *_conditions(select)]:
            for column in part.find_all(exp.Column):
                derived = self._column(column, relations)
                if not column.table and aliased.get(_key(column.name), derived) != derived:
                    # Some engines read an output's alias before a table's column.
                    raise _NotPlain(f"reads {column.name!r}, a column and an output's alias")
        for condition in _conditions(select):
            chosen |= self._computed(condition, relations)
        found: dict[str, _Derived] = {}
        for item in items:
            for key, derived in self._item(item, relations).items():
                if key in found:
                    raise _NotPlain(f"gives two outputs named {key!r}")
                found[key] = derived | chosen
        return found

    def _item(self, item: exp.Expr, relations: Mapping[str, _Relation]) -> dict[str, _Derived]:  # pyright: ignore[reportPrivateImportUsage]
        if (transform := _transform_of(item, self.transforms)) is not None:
            # REQ-2131: its call stands for its output columns, each computed from all it reads.
            derived = self._computed(item, relations)
            return {_key(c["name"]): derived for c in self.transforms[transform]["output_columns"]}
        if isinstance(item, exp.Star):
            ((_, relation),) = relations.items()
            return {key: self._one(key, held) for key, held in relation.items()}
        return {_output_key(item): self._computed(item, relations)}

    @staticmethod
    def _one(said: str, held: "_Derived | None") -> _Derived:
        if held is None:
            raise _NotPlain(f"reads {said!r}, which is no one column of what it reads")
        return held

    def _computed(self, node: exp.Expr, relations: Mapping[str, _Relation]) -> _Derived:  # pyright: ignore[reportPrivateImportUsage]
        found = _NOTHING
        for column in node.find_all(exp.Column):
            found |= self._column(column, relations)
        return found

    def _column(self, column: exp.Column, relations: Mapping[str, _Relation]) -> _Derived:
        """What ``column`` is computed from: the one column of the relations its name could be,
        whatever letter case it is written in."""
        key = _key(column.name)
        if column.table:
            held = [relations.get(_key(column.table), {}).get(key)]
        else:
            held = [relation[key] for relation in relations.values() if key in relation]
        return self._one(_said(column), held[0] if len(held) == 1 else None)

    def _backed_keys(
        self,
        select: exp.Select,
        relations: Mapping[str, _Relation],
        keys: Mapping[int, tuple[str, str, str]],
    ) -> None:
        """REQ-2249: a code command's output that is a given table's relationship key, stored
        under the command's own name for it, is that key column alone."""
        columns: dict[str, set[tuple[int, str]]] = {}
        for table_id, (_, input_column, view_column) in keys.items():
            columns.setdefault(_key(view_column), set()).add((table_id, input_column))
        calls = {
            _key(r.alias_or_name): r
            for r in _relations(select)
            if isinstance(r, exp.Table) and isinstance(r.this, exp.Anonymous)
        }
        for key, backing in columns.items():
            for alias in calls:
                for item in select.expressions:
                    value = item.unalias()
                    of_call = isinstance(value, exp.Column) and (
                        _key(value.table) == alias
                        if value.table
                        else [a for a, r in relations.items() if key in r] == [alias]
                    )
                    named = of_call and _key(value.name) == key == _output_key(item)
                    if (named or isinstance(item, exp.Star)) and key in relations[alias]:
                        relations[alias][key] = _Derived(frozenset(), frozenset(backing))

    def _relation(self, relation: exp.Expr) -> _Relation:  # pyright: ignore[reportPrivateImportUsage]
        from provisa.compiler.naming import table_id_of  # noqa: PLC0415
        from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415

        assert isinstance(relation, exp.Table)  # _plain_select admits no other
        said = _said(relation)
        if (command := _command_of(relation, self.commands)) is not None:
            given = _Derived(frozenset(), self._given(relation, command))
            keys = [_key(c["name"]) for c in command.get("output_columns") or []]
            return {key: given if keys.count(key) == 1 else None for key in keys}
        view = view_of(relation, self.views, self.names)
        if view is None:
            table_id = table_id_of(relation, self.gov.table_map)
            below = None
        else:
            table_id = view_table_id(view, self.gov.table_map)
            below = self._below(view)
        if table_id is None:
            raise _NotPlain(f"reads {said}, which is no registered table")
        found: _Relation = {}
        for column, _ in self.gov.all_columns.get(table_id, []):
            derived = _Derived(frozenset({(table_id, column)}), frozenset())
            spelled = _spellings(self.gov, table_id, column)
            if below is not None:
                held = {below[key] for key in spelled if key in below}
                if len(held) != 1:
                    raise _NotPlain(f"reads {said}, which gives no one output {column!r}")
                derived |= held.pop()
            for key in spelled:
                found[key] = derived if found.get(key, derived) == derived else None
        return found

    def _below(self, view: str) -> dict[str, _Derived] | None:
        """The outputs of a view the definition reads, which is read as plainly as the definition
        itself where the reader is narrowed on anything it reads; None where on nothing."""
        definition = self.views[view]
        commands = self.commands
        if view in self.owned or not narrowing(
            definition,
            self.gov,
            self.state,
            self.views,
            commands,
            lambda below: self.as_written(view if below is None else below),
        ):
            return None
        try:
            return self.outputs(view, definition, {})
        except _NotPlain as why:
            raise _NotPlain(f"reads view {view!r}, whose own definition {why}") from why

    def _given(self, call: exp.Table, command: dict) -> Lineage:
        """REQ-2249: a code command's rows are computed from the whole of each table it is given,
        so each of its outputs from every column of those tables, and of what a view given it
        reads."""
        from provisa.compiler.sql_validator import command_table_arguments  # noqa: PLC0415

        found: set[tuple[int, str]] = set()
        for table in command_table_arguments(call, command):
            read = exp.select("*").from_(table).sql(dialect="postgres")
            reads = _reads(read, self.gov.table_map, self.views, self.commands, self.owned)
            if reads.unregistered:
                raise _NotPlain(f"reads {reads.unregistered[0]}, which is no registered table")
            for table_id in reads.tables:
                found |= {(table_id, c) for c, _ in self.gov.all_columns.get(table_id, [])}
        return frozenset(found)


def _transforms(state: Any) -> dict[str, dict]:
    """The registered column transforms, by their lower-cased names."""
    return {name.lower(): command for name, command in state.column_transforms.items()}


def narrowing(
    definition: str,
    gov: "GovernanceContext",
    state: Any,
    views: Mapping[str, str],
    commands: Mapping[str, dict],
    as_written: Callable[[str | None], str | None],
) -> str:
    """What of ``definition``'s reads the role's rules narrow, named for a refusal; empty when
    they narrow none, and its stored rows are read as they are. A mask, a row rule or a hidden
    column narrows a table; on an entity's table every source of which the role reads (REQ-2281)
    its sources' own rules narrow nothing. A relation or a call that cannot be known to read only
    what is governed may read any table, so any table the role is narrowed on is one it reads."""
    from provisa.compiler.rls import ORG_SCOPED_SIGNALS_RULE  # noqa: PLC0415
    from provisa.entities.governance import read_whole_by  # noqa: PLC0415
    from provisa.mv.view_read import _owned_reads, narrowed  # noqa: PLC0415

    reads = _reads(definition, gov.table_map, views, commands, _owned_reads(state))
    whole = read_whole_by(state, gov.role_id)

    def narrows(table_id: int) -> bool:
        if table_id not in whole:
            return narrowed(table_id, gov)
        return any(_hidden(gov, table_id, c) for c, _ in gov.all_columns.get(table_id, [])) or any(
            t == table_id and r.only_from is None for (t, _), (r, _) in gov.masking_rules.items()
        )

    found = sorted(_table_name(t, gov) for t in reads.tables if narrows(t))
    if found:
        return ", ".join(repr(name) for name in found)
    ruled = {t for t, rule in gov.rls_rules.items() if rule != ORG_SCOPED_SIGNALS_RULE}
    ruled |= {t for t, _ in gov.masking_rules} | {
        t
        for t in {*gov.visible_columns, *gov.member_reads}
        if t not in gov.rls_rules and narrowed(t, gov)
    }
    if not ruled:
        return ""
    lowered = {name.lower(): command for name, command in commands.items()}

    def known(body: _Body) -> bool:
        types = _column_types(body.relations, gov)
        try:
            return all(
                _unknown_call(_as_written(text), _transforms(state), lowered, types) is None
                for text in (body.text, as_written(body.view))
                if text is not None
            )
        except _NotPlain:  # not read, so not known to read only what is governed
            return False

    if not reads.unregistered and all(known(body) for body in reads.bodies):
        return ""
    return "tables it may read"


def _column_types(
    relations: Iterable[tuple[str, int]], gov: "GovernanceContext"
) -> dict[str, set[str]]:
    """The types each column of ``relations``, each (its name, its table), is declared."""
    types: dict[str, set[str]] = {}
    for relation, table_id in relations:
        for column, declared in gov.all_columns.get(table_id, []):
            for key in _spellings(gov, table_id, column):
                for name in (key, _of(relation, key)):
                    types.setdefault(name, set()).update(_declared(declared))
    return types


def _declared(declared: str) -> set[str]:
    """The pg_type name of a column's ``declared`` type; none where PostgreSQL has no such type."""
    from provisa.pgcatalog_core.types import OIDS_BY_NAME  # noqa: PLC0415

    try:
        kind = exp.DataType.build(declared, dialect="postgres")
    except ParseError:
        return set()
    name = _type_name(kind)
    if name not in OIDS_BY_NAME:
        return set()
    return {_array_of(name) if _is_array(kind) else name}


def plain_outputs(
    view: str,
    over: str,
    definition: str,
    gov: "GovernanceContext",
    state: Any,
    views: Mapping[str, str],
    commands: Mapping[str, dict],
    keys: Mapping[int, tuple[str, str, str]],
    as_written: Callable[[str | None], str | None],
) -> dict[str, _Derived]:
    """Each output of ``definition``, by its name's key, with the registered columns it is computed
    from: those it reads and those of the conditions that choose the rows. ``definition`` is in the
    plain form (REQ-2131, amended 2026-12-24); :class:`ViewNotPlain` where it is not, for a role
    narrowed ``over`` what it reads. ``keys``: :func:`view_keys`."""
    plain = _Plain(gov, state, views, commands, as_written)
    try:
        outputs = plain.outputs(None, definition, keys)
        joins = parsed_view(definition).args.get("joins") or []
        reads = tables_read(definition, gov.table_map, views, commands, plain.owned)
        if any(join.side for join in joins) and reads & gov.rls_rules.keys():
            # A row the rule removes leaves the other side's row unmatched, not absent.
            raise _NotPlain("has an outer join, which a row rule cannot filter")
    except _NotPlain as why:
        raise ViewNotPlain(view, over, str(why)) from why
    return outputs


def _command_of(relation: exp.Table, commands: Mapping[str, dict]) -> dict | None:
    """The code command ``relation`` calls (REQ-2249), by ``commands``' lower-cased names."""
    target = relation.this
    if relation.db or not isinstance(target, exp.Anonymous):
        return None
    return commands.get(target.name.lower())


class _Body(NamedTuple):
    """The ``text`` of ``view`` (None: the definition itself) and the registered tables it names,
    each (the name it is read by, its id)."""

    view: str | None
    text: str
    relations: list[tuple[str, int]]


class _Reads(NamedTuple):
    """What a definition reads, through the other views it reads: the ``tables`` by id, the
    ``bodies`` it is written as (its own first), and each relation ``unregistered``: no registered table, view,
    code command nor function."""

    tables: set[int]
    bodies: list[_Body]
    unregistered: list[str]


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
    return _reads(definition, table_map, views, commands, owned).tables


def _reads(
    definition: str,
    table_map: Mapping[str, int],
    views: Mapping[str, str],
    commands: Mapping[str, dict],
    owned: Collection[str],
) -> _Reads:
    from provisa.compiler.cte_utils import physical_tables  # noqa: PLC0415
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.sql_validator import command_table_arguments  # noqa: PLC0415

    from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415
    from provisa.mv.view_read import view_names  # noqa: PLC0415

    lowered = {name.lower(): command for name, command in commands.items()}
    names = view_names(views, table_map)
    found = _Reads(set(), [], [])
    pending: list[tuple[str | None, str]] = [(None, definition)]
    seen: set[str] = set()
    while pending:
        body = _Body(*pending.pop(), [])
        found.bodies.append(body)
        tables = physical_tables(parsed_view(body.text))
        while tables:
            table = tables.pop()
            if (command := _command_of(table, lowered)) is not None:
                tables += command_table_arguments(table, command)
            elif (view := view_of(table, views, names)) is not None:
                if view not in seen:
                    seen.add(view)
                    if view not in owned:
                        pending.append((view, views[view]))
                    if (own := view_table_id(view, table_map)) is not None:
                        found.tables.add(own)
                        body.relations.append((table.alias_or_name, own))
            elif (table_id := table_id_of(table, table_map)) is not None:
                found.tables.add(table_id)
                body.relations.append((table.alias_or_name, table_id))
            elif isinstance(table.this, exp.Identifier):
                found.unregistered.append(_said(table))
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
            and (_key(held.table) == _key(rows_of[0]) or (not held.table and len(relations) == 1))
            and registered_name(gov, table_id, held.name) == column
        ):
            found.append(_read_as(item))
    said = [
        item.alias_or_name if isinstance(item, exp.Star) else _output_key(item)
        for item in select.expressions
    ]
    return next((name for name in found if said.count(_key(name)) == 1), None)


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
    as_written: Callable[[str | None], str | None] = lambda _view: None,
) -> exp.Select:  # pyright: ignore[reportPrivateImportUsage]
    """The reader's read of stored view ``view``'s rows, through ``reference`` (the view's
    reference in the governed statement, which optimization answers from its stored table): the
    view's own columns, its row rules applied over the kept input columns and each output computed
    from a column masked for it masked with that column's mask. One computed from a column hidden
    from it is refused; one a code command computed from a table holding such a column is NULL. A
    reader narrowed by anything the view reads (:func:`narrowing`) reads it only when its
    definition is in the plain form (:func:`plain_outputs`), and is refused by name otherwise. A
    reader whose rules narrow none of the view's inputs reads the stored rows as they are. The kept input columns are Provisa's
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

    ``as_written``: the SQL a view's author wrote, by the view's key (None: this view), where it
    is held beside the definition as the model names it: a clause the latter has lost is refused
    from it.

    ``history``: the stored rows are a bitemporal view's kept history (REQ-2131, amended
    2026-12-13), written with no input column beside the view's own. A row rule on an input is
    read over the view's output that holds its column (:func:`stored_beside`), and refused by
    name where no output does; ``stored`` is not read.

    REQ-2281 (amended 2026-12-23): a hub or values table the reader reads every source of whole
    (``governance.read_whole_by``) narrows nothing the stored rows fold together. To any other,
    each value computed from a hub row's name is masked by that row's source, kept beside it
    (:func:`_named_rows`), and a view folding its rows together is refused naming the hub."""
    from provisa.compiler.naming import apply_sql_name  # noqa: PLC0415
    from provisa.entities.governance import held_names, read_whole_by  # noqa: PLC0415
    from provisa.security.masking import MaskingRule, MaskType, mask_expression  # noqa: PLC0415

    whole = read_whole_by(state, gov.role_id)
    held = reference.alias_or_name
    given = command_inputs(definition, gov.table_map, commands)
    keys = view_keys(view_table_id, given, state.relationships)
    over = narrowing(definition, gov, state, views, commands, as_written)
    outputs = (
        plain_outputs(view, over, definition, gov, state, views, commands, keys, as_written)
        if over
        else None
    )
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

    items: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    for physical, dtype in gov.all_columns.get(view_table_id, []):
        name = apply_sql_name(physical)
        value: exp.Expr = exp.column(name, table=held, quoted=True)  # pyright: ignore[reportPrivateImportUsage]
        derived_from = _NOTHING
        if outputs is not None:
            found = {outputs[k] for k in _spellings(gov, view_table_id, physical) if k in outputs}
            if len(found) != 1:
                raise ViewNotPlain(view, over, f"gives no one output for its column {name!r}")
            (derived_from,) = found
        for table_id, column in sorted(derived_from.read | derived_from.given):
            if _hidden(gov, table_id, column):
                if (table_id, column) in derived_from.read:
                    raise PermissionError(f"[V003] Column {column!r} is not visible to this role")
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
