# Copyright (c) 2026 Kenneth Stott
# Canary: 5a1e7c93-60bf-4d28-b9f4-2c83d7e610af
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The form a view read from its stored rows alone is defined in, to be read by a role a rule
narrows (REQ-2131, amended 2026-12-24).

Such a view -- a column transform, a code command, a bitemporal history -- answers a reader
narrowed by a mask, a row rule or a hidden column on anything it reads only when its definition is
in the plain form: one SELECT over registered tables and views named directly, joined with ON, each
output a column or a call with an alias of its own, each column one table's under any engine's rule
of letter case. A view it reads, where the reader is narrowed on what that reads, is as plain. A
history may also group one table (:func:`transform_view_rules.grouped_select`) by columns the reader
reads in clear (:func:`transform_view_rules.key_withheld`). Any other form is refused by name
(:class:`ViewNotPlain`): what is not known to be read rightly is not read.

Whether a call can carry a value of a table the definition does not name is judged by one fixed
list of names, :data:`ROW_FUNCTIONS` and :data:`FOLDS`. A function someone made in the build engine
under a name of the list is that engine's administrator's to answer for. A call not on it, a field
read of a row, an operator named by its schema, a type not PostgreSQL's own and a relation no model
registers may each read any table: a definition holding one is refused to a reader narrowed on any
table they are served something of."""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

import functools
import itertools
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlglot import Dialect, exp
from sqlglot.errors import ParseError
from sqlglot.generators.postgres import PostgresGenerator
from sqlglot.parsers.postgres import PostgresParser
from sqlglot.tokens import TokenType

from provisa.compiler.naming import apply_sql_name
from provisa.compiler.view_expand import parsed_view, view_of
from provisa.mv.transform_view_rules import (
    RowRuleUnheld,
    _command_of,
    _key,
    _Lineage,
    _relations,
    _table_name,
    grouped_select,
    key_withheld,
    tables_read,
)
from provisa.pgcatalog_core.pg_text import pg_tokens
from provisa.transpiler.sqlglot_ext import CallsAsWrittenParser

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext

#: The functions a stored view's definition may call that give one value of one row's.
ROW_FUNCTIONS = frozenset(
    """
    abs age btrim cast ceil ceiling char_length coalesce concat concat_ws date_part date_trunc
    embed extract floor greatest initcap least left length lower lpad ltrim make_date md5 mod now
    nullif position power regexp_like regexp_replace replace right round rpad rtrim sign
    split_part sqrt starts_with substr substring to_char to_date to_timestamp trim trunc upper
    """.split()
)
#: Those that give one of several rows' values.
FOLDS = frozenset(
    """
    array_agg avg bool_and bool_or count dense_rank first_value lag last_value lead max min ntile
    rank row_number stddev string_agg sum variance
    """.split()
)


class ViewNotPlain(RowRuleUnheld):
    """A view read from its stored rows alone, read by a role a rule on what it reads narrows,
    whose definition is not in the plain form those rules can be held on."""

    def __init__(self, view: str, over: str, why: str) -> None:
        super().__init__(
            f"[V003] This role's rules on {over} cannot filter view {view!r}: it is read from its "
            f"stored rows, and its definition {why}. Under such rules only a plain definition is "
            "read: one SELECT over tables and views named directly, joined with ON, each output a "
            "column or a call with its own alias. Put grouping, ordering or nesting in an ordinary "
            "view on top of it."
        )


class _NotPlain(Exception):
    """Why a definition is not in the plain form."""


# --- a definition as it is written ----------------------------------------------------------------

#: The calls PostgreSQL writes in a syntax of their own: the function each is a call of.
_SPOKEN_CALLS: dict[type, str] = {
    exp.Trim: "trim", exp.StrPosition: "position", exp.Substring: "substring",
    exp.Cast: "cast", exp.Extract: "extract",
}  # fmt: skip
_SPOKEN = frozenset({"CAST", "EXTRACT", "TRIM", "POSITION", "SUBSTRING"})


# The parser reads each function call as it is written: its name and what it is given. sqlglot's own
# tables read another dialect's function of a name (``ifnull``), or one quoted (``"Upper"``), as the
# PostgreSQL function they take it for, and leave out what it is given beyond that one's arguments.
CallsAsWrittenParser.FUNCTIONS = {}
CallsAsWrittenParser.FUNCTION_PARSERS = {
    name: read for name, read in PostgresParser.FUNCTION_PARSERS.items() if name in _SPOKEN
}
CallsAsWrittenParser.NO_PAREN_FUNCTION_PARSERS = {
    name: read
    for name, read in PostgresParser.NO_PAREN_FUNCTION_PARSERS.items()
    if name in ("ANY", "CASE", "VARIADIC")
}


@functools.lru_cache(maxsize=512)
def _as_written(sql: str) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``sql``, a view's definition, with each call as it is written (:class:`CallsAsWrittenParser`):
    one tree for every read of it, so never changed."""
    tokens = pg_tokens(sql)
    for name, opened in itertools.pairwise(tokens):
        if name.token_type == TokenType.IDENTIFIER and opened.token_type == TokenType.L_PAREN:
            if name.text.upper() in _SPOKEN:
                raise _NotPlain(f'calls "{name.text}", which is none of the functions listed')
    try:
        parser = CallsAsWrittenParser(dialect=Dialect.get_or_raise("postgres"))
        (tree, *more) = [t for t in parser.parse(tokens, sql) if t]
    except ParseError as why:
        raise _NotPlain("is written in a form that is not read") from why
    if more:
        raise _NotPlain("is not one SELECT")
    return tree


def _said(node: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    return node.sql(dialect="postgres", normalize_functions=False)


def _called(node: exp.Expr) -> str | None:  # pyright: ignore[reportPrivateImportUsage]
    """The function ``node`` names, as PostgreSQL folds it; None for a node that is no call."""
    if isinstance(node, exp.Anonymous):
        return node.name if isinstance(node.this, exp.Identifier) else node.name.lower()
    return _SPOKEN_CALLS.get(type(node))


def _names_call(node: exp.Dot) -> bool:
    """Whether ``node`` is a call written with its schema, and no field read of a row."""
    return isinstance(node.expression, exp.Func)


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
    if kind.this == exp.DType.ARRAY and kind.expressions:
        return _type_name(kind.expressions[0])
    if isinstance(kind.this, exp.Interval):
        return "interval"
    if kind.this != exp.DType.USERDEFINED:
        name = str(PostgresGenerator.TYPE_MAPPING.get(kind.this) or kind.this.value).lower()
        return _TYPE_WORDS.get(name, name)
    named = kind.args["kind"]
    parts = [part.name for part in named.flatten()] if isinstance(named, exp.Dot) else [named]
    names = [part if isinstance(part, str) else part.name for part in parts]
    return ".".join(names[1:] if names[0].lower() == "pg_catalog" else names)


def _unknown_call(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    transforms: Collection[str],
    commands: Mapping[str, dict],
) -> str | None:
    """Why ``tree`` may read a table it does not name: what it calls that is neither on the list
    nor registered. A field read of a row is a call too: PostgreSQL reads ``(e).f`` as ``f(e)``."""
    from provisa.pgcatalog_core.types import OIDS_BY_NAME  # noqa: PLC0415

    def unknown(node: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
        if isinstance(node, exp.Operator):
            return not str(node.args["operator"]).lower().startswith("pg_catalog.")
        if isinstance(node, exp.DataType):  # its cast is the function of whoever made the type
            return _type_name(node) not in OIDS_BY_NAME
        if isinstance(node, exp.Dot):
            return not _names_call(node)
        if isinstance(node, exp.Unnest):
            return True
        if (name := _called(node)) is None:
            return False
        schema = _call_schema(node)
        if not schema and isinstance(node, exp.Anonymous) and isinstance(node.this, str):
            above = node.parent
            if name in transforms or (
                isinstance(above, exp.Table) and _command_of(above, commands) is not None
            ):
                return False
        return schema not in ("", "pg_catalog") or name not in ROW_FUNCTIONS | FOLDS

    for with_ in tree.find_all(exp.With):
        # Engines differ on whether a query of a WITH RECURSIVE reads one given after it, or the
        # table of that name.
        for at, query in enumerate(with_.expressions if with_.recursive else []):
            later = {_key(given.alias) for given in with_.expressions[at + 1 :]}
            if any(not read.db and _key(read.name) in later for read in query.find_all(exp.Table)):
                return "reads a WITH query before it is given"
    found = next((node for node in tree.walk() if unknown(node)), None)
    return None if found is None else f"calls {_said(found)}, which is none of the functions listed"


# --- the plain form -------------------------------------------------------------------------------

#: The operators and grammar a plain expression is written with, beside columns, casts and calls.
#: Any node of another class is refused.
_PLAIN_NODES = (
    exp.Identifier, exp.Literal, exp.Boolean, exp.Null, exp.Paren, exp.Not, exp.Neg, exp.And,
    exp.Or, exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE, exp.Is, exp.NullSafeEQ,
    exp.NullSafeNEQ, exp.Like, exp.ILike, exp.Between, exp.Add, exp.Sub, exp.Mul, exp.Div,
    exp.Mod, exp.DPipe, exp.Interval, exp.Var, exp.DataType, exp.DataTypeParam, exp.AtTimeZone,
    exp.CurrentDate, exp.CurrentTime, exp.CurrentTimestamp, exp.Localtime, exp.Localtimestamp,
)  # fmt: skip
#: Those of them that are an operator PostgreSQL calls a function for: such an output is a call.
_OPERATOR_CALLS = (
    exp.Neg, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.DPipe, exp.AtTimeZone, exp.EQ,
    exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE, exp.Like, exp.ILike,
)  # fmt: skip


def _set(node: exp.Expr) -> set[str]:  # pyright: ignore[reportPrivateImportUsage]
    """The parts ``node`` is written with."""
    return {k for k, v in node.args.items() if v not in (None, False, "") and v != []}


def _only(node: exp.Expr, *parts: str) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """Refuse ``node`` written with any part but ``parts``."""
    names = {"group": "GROUP BY", "order": "ORDER BY", "with_": "WITH", "using": "USING"}
    for part in sorted(_set(node) - {*parts}):
        raise _NotPlain(f"has {names.get(part, part.replace('_', ' ').upper())}")


def _scalar(tree: exp.Expr) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """Refuse an expression of anything but columns, literals, operators, casts and calls of the
    listed functions of one row."""
    for node in tree.walk():
        if isinstance(node, _PLAIN_NODES):
            continue
        if isinstance(node, exp.Column):
            if _set(node) - {"this", "table"} or not isinstance(node.this, exp.Identifier):
                raise _NotPlain(f"reads {_said(node)}")
            continue
        if isinstance(node, exp.In) and not _set(node) - {"this", "expressions"}:
            continue
        if isinstance(node, exp.Dot) and _names_call(node):
            continue  # a call named by PostgreSQL's own schema (_unknown_call), judged as itself
        name = _called(node)
        if name is None:
            raise _NotPlain(f"has {_said(node)}, which is neither a column nor a call")
        if name not in ROW_FUNCTIONS:
            raise _NotPlain(
                f"calls {_said(node)}, which is none of the functions of one row listed"
            )


def conditions(select: exp.Select) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """What chooses the rows of ``select``: its WHERE and each join's ON."""
    where = select.args.get("where")
    joins = [j.args["on"] for j in select.args.get("joins") or [] if j.args.get("on")]
    return joins if where is None else [where.this, *joins]


def _transform_of(item: exp.Expr, transforms: Collection[str]) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether the output ``item`` calls a column transform, of ``transforms`` in lower case."""
    return (
        isinstance(item, exp.Anonymous)
        and isinstance(item.this, str)
        and item.name.lower() in transforms
    )


def _plain_select(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    transforms: Collection[str],
    commands: Mapping[str, dict],
) -> exp.Select:
    """``tree`` when it is written in the plain form: judged by what it may hold, so a clause, a
    relation or an expression not named here is refused."""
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
    for condition in conditions(tree):
        _scalar(condition)
    for item in tree.expressions:
        if _transform_of(item, transforms):
            for argument in item.expressions:
                _scalar(argument)
        elif isinstance(item, exp.Star):
            # A code resolver's bridge (codesource.resolver.call_tree): the command's own outputs.
            _only(item)
            if len(relations) != 1 or isinstance(relations[0].this, exp.Identifier):
                raise _NotPlain("reads * in place of the columns it gives")
        else:
            value = item.unalias().unnest() if isinstance(item, exp.Alias) else item
            call = value.expression if isinstance(value, exp.Dot) else value
            _scalar(value)
            called = isinstance(call, _OPERATOR_CALLS) or (
                isinstance(call, exp.Func) and not isinstance(call, exp.Connector)
            )
            if not isinstance(value, exp.Column) and not (called and isinstance(item, exp.Alias)):
                said = _said(item)
                raise _NotPlain(f"gives {said}, which is neither a column nor a call with an alias")
    return tree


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


# --- the judgement --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reading:
    """A reader (``gov``) of a stored view, the table ``view_id``, and what its definition is read with: the other
    ``views`` and the code ``commands`` it may read, and ``as_written``, the SQL a view's author
    wrote, by the view's key (None: the view read), where it is held beside the definition as the
    model names it: a clause the latter has lost is refused from it. ``history``: the view keeps
    its history. ``expands``: ``transform_view_rules.output_lineage``'s."""

    gov: GovernanceContext
    state: Any
    view_id: int
    views: Mapping[str, str]
    commands: Mapping[str, dict]
    as_written: Callable[[str | None], str | None]
    history: bool
    expands: bool

    @functools.cached_property
    def transforms(self) -> dict[str, dict]:
        return {name.lower(): c for name, c in self.state.column_transforms.items()}

    @functools.cached_property
    def lowered(self) -> dict[str, dict]:
        """The code commands by their lower-cased names."""
        return {name.lower(): command for name, command in self.commands.items()}

    @functools.cached_property
    def owned(self) -> Collection[str]:
        """The views a domain owns, each its own table alone: what it reads is the system's
        (REQ-2282)."""
        from provisa.mv.view_read import _owned_reads  # noqa: PLC0415

        return _owned_reads(self.state)

    @functools.cached_property
    def names(self) -> Mapping[str, str | None]:
        from provisa.mv.view_read import view_names  # noqa: PLC0415

        return view_names(self.views, self.gov.table_map)

    @functools.cached_property
    def whole(self) -> frozenset[int]:
        from provisa.entities.governance import read_whole_by  # noqa: PLC0415

        return read_whole_by(self.state, self.gov.role_id)


def _narrows(table_id: int, reading: Reading) -> bool:
    """Whether a mask, a row rule or a hidden column narrows the reader on table ``table_id``. On
    an entity's table every source of which the role reads (REQ-2281) its sources' rules do not."""
    from provisa.mv.view_read import narrowed  # noqa: PLC0415

    gov = reading.gov
    if table_id not in reading.whole:
        return narrowed(table_id, gov)
    visible = gov.visible_columns.get(table_id)
    return (
        visible is not None
        and any(column not in visible for column, _ in gov.all_columns.get(table_id, []))
    ) or any(t == table_id and r.only_from is None for (t, _), (r, _) in gov.masking_rules.items())


def _narrowed_over(definition: str, reading: Reading) -> str:
    """The tables ``definition`` reads that the reader is narrowed on, named for a refusal."""
    gov = reading.gov
    read = tables_read(definition, gov.table_map, reading.views, reading.commands, reading.owned)
    return ", ".join(sorted(repr(_table_name(t, gov)) for t in read if _narrows(t, reading)))


def narrowed_anywhere(reading: Reading) -> bool:
    """Whether the reader is narrowed on any table they are served something of. The rule that
    holds every role to its own org's signals narrows no role in particular."""
    from provisa.compiler.rls import ORG_SCOPED_SIGNALS_RULE  # noqa: PLC0415
    from provisa.mv.view_read import narrowed  # noqa: PLC0415

    gov = reading.gov
    ruled = {t for t, rule in gov.rls_rules.items() if rule != ORG_SCOPED_SIGNALS_RULE}
    ruled |= {t for t, _ in gov.masking_rules}
    ruled |= {
        t
        for t in {*gov.visible_columns, *gov.member_reads}
        if t not in gov.rls_rules and narrowed(t, gov)
    }
    return any(gov.visible_columns.get(t) != frozenset() for t in ruled)


def _unknown_read(definition: str, reading: Reading) -> str | None:
    """Why ``definition``, or a view it reads, may read a table it does not name."""
    from provisa.compiler.stage2 import stored_view_column, stored_view_names  # noqa: PLC0415

    gov = reading.gov
    views = {view: sql for view, sql in reading.views.items() if view not in reading.owned}
    lineage = _Lineage(
        gov.table_map,
        lambda table_id: stored_view_names(gov, table_id),
        lambda table_id, column: stored_view_column(gov, table_id, column),
        views, reading.transforms, reading.commands, True,
        of_values=False, expands=reading.expands,
    )  # fmt: skip
    lineage.of_definition(definition)
    if lineage.met_unregistered:
        return "reads a table or a column that is not registered"
    bodies = [(None, definition), *((view, views[view]) for view in lineage.read_views)]
    for view, body in bodies:
        for sql in (body, reading.as_written(view)):
            if sql is None:
                continue
            try:
                why = _unknown_call(_as_written(sql), reading.transforms, reading.lowered)
            except _NotPlain as unread:
                return str(unread)
            if why is not None:
                return why
    return None


def narrows(definition: str, reading: Reading) -> bool:
    """Whether the reader is narrowed on what the definition reads, or may read: one narrowed
    anywhere is, by a relation or a call not known to read only what the definition names."""
    return bool(_narrowed_over(definition, reading)) or (
        narrowed_anywhere(reading) and _unknown_read(definition, reading) is not None
    )


def require_plain(view: str, definition: str, reading: Reading) -> list[exp.Select]:
    """Refuse (:class:`ViewNotPlain`) the read of ``view`` by a reader narrowed on what its
    ``definition`` reads, or may read, where that is not in the plain form. Returns the SELECTs
    whose conditions choose the rows such a reader is given: the definition's, and that of each
    view it reads that they are narrowed through; none for a reader nothing narrows."""
    over = _narrowed_over(definition, reading)
    try:
        if over:
            return list(_judged(None, definition, reading))
        if narrowed_anywhere(reading):
            if (why := _unknown_read(definition, reading)) is not None:
                raise _NotPlain(why)
    except _NotPlain as why:
        raise ViewNotPlain(view, over or "tables it may read", str(why)) from why
    return []


def _judged(view: str | None, definition: str, reading: Reading) -> Iterator[exp.Select]:
    """The SELECT of ``definition``, of ``view`` (None: the view read), and of each view it reads
    that the reader is narrowed through; :class:`_NotPlain` where one is not plain."""
    written = reading.as_written(view)
    texts = [definition] if written is None else [written, definition]
    trees = [_as_written(text) for text in texts]
    for tree in trees:
        if (why := _unknown_call(tree, reading.transforms, reading.lowered)) is not None:
            raise _NotPlain(why)
    parsed = parsed_view(definition)
    if view is None and reading.history and all(grouped_select(text) for text in texts):
        assert isinstance(parsed, exp.Select)  # grouped_select admits no other
        why = key_withheld(
            parsed, reading.gov, reading.state, reading.views, reading.commands, reading.expands
        )
        if why is not None:
            raise _NotPlain(why)
        yield parsed
        yield from _below(parsed, reading)
        return
    selects = [_plain_select(tree, reading.transforms, reading.lowered) for tree in trees]
    select = selects[-1]  # as the model names it
    given = _one_meaning(select, reading)
    gov = reading.gov
    if view is None:
        from provisa.mv.bitemporal import READ_COLUMNS  # noqa: PLC0415

        kept = READ_COLUMNS if reading.history else ()  # those every read of a history answers
        for column, _ in gov.all_columns.get(reading.view_id, []):
            if column not in kept and not {_key(column), _key(apply_sql_name(column))} & given:
                raise _NotPlain(f"gives no one output for its column {column!r}")
    read = tables_read(definition, gov.table_map, reading.views, reading.commands, reading.owned)
    if any(j.side for j in select.args.get("joins") or []) and read & gov.rls_rules.keys():
        # A row the rule removes leaves the other side's row unmatched, not absent.
        raise _NotPlain("has an outer join, which a row rule cannot filter")
    assert isinstance(parsed, exp.Select)  # _plain_select admits no other
    yield parsed
    yield from _below(select, reading)


def _below(select: exp.Select, reading: Reading) -> Iterator[exp.Select]:
    """:func:`_judged` of each view ``select`` reads that the reader is narrowed through."""
    for relation in _relations(select):
        assert isinstance(relation, exp.Table)  # no other in a plain or a grouped SELECT
        below = view_of(relation, reading.views, reading.names)
        if below is None or below in reading.owned:
            continue
        if not _narrowed_over(reading.views[below], reading):
            continue
        try:
            yield from _judged(below, reading.views[below], reading)
        except _NotPlain as why:
            raise _NotPlain(f"reads view {below!r}, whose own definition {why}") from why


def _one_meaning(select: exp.Select, reading: Reading) -> set[str]:
    """Refuse a name of the plain ``select`` an engine may read in two ways, or that is none of
    what it reads: each column is one column of one relation, whatever letter case it is in.
    Returns the outputs it gives, by their keys."""
    relations: dict[str, exp.Expr] = {}  # pyright: ignore[reportPrivateImportUsage]
    for relation in _relations(select):
        alias = _key(relation.alias_or_name)
        if alias in relations:
            raise _NotPlain(f"reads two relations by the name {relation.alias_or_name!r}")
        relations[alias] = relation
    items = select.expressions
    aliased = {_key(i.alias): i for i in items if isinstance(i, exp.Alias)}
    for part in [*items, *conditions(select)]:
        for column in part.find_all(exp.Column):
            if column.table:
                named = [r for alias, r in relations.items() if alias == _key(column.table)]
            else:
                named = list(relations.values())
            if sum(_columns_named(relation, column, reading) for relation in named) != 1:
                raise _NotPlain(f"reads {_said(column)}, which is no one column of what it reads")
            output = aliased.get(_key(column.name))
            # Some engines read an output's alias before a table's column, but not in that output.
            if not column.table and output is not None and output is not part:
                value = output.this
                if not isinstance(value, exp.Column) or _key(value.name) != _key(column.name):
                    raise _NotPlain(f"reads {column.name!r}, a column and an output's alias")
    given: set[str] = set()
    for item in items:
        for key in _output_keys(item, relations, reading):
            if key in given:
                raise _NotPlain(f"gives two outputs of one name, {key!r}")
            given.add(key)
    return given


def _output_keys(
    item: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    relations: Mapping[str, exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
    reading: Reading,
) -> list[str]:
    if _transform_of(item, reading.transforms):
        outputs = reading.transforms[item.name.lower()]["output_columns"]
        return [_key(column["name"]) for column in outputs]
    if isinstance(item, exp.Star):  # of one code command (_plain_select)
        ((_, call),) = relations.items()
        assert isinstance(call, exp.Table)
        return _command_columns(call, reading)
    return [_key(item.alias_or_name)]


def _command_columns(call: exp.Table, reading: Reading) -> list[str]:
    from provisa.core.models import queried_name  # noqa: PLC0415

    command = _command_of(call, reading.lowered)
    assert command is not None  # _plain_select admits no other call
    return [_key(queried_name(column)) for column in command.get("output_columns") or []]


def _columns_named(
    relation: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    column: exp.Column,
    reading: Reading,
) -> int:
    """How many columns of ``relation`` the name of ``column`` may be, in any letter case."""
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.stage2 import (  # noqa: PLC0415
        stored_view_column,
        stored_view_names,
        view_table_id,
    )

    assert isinstance(relation, exp.Table)  # _plain_select admits no other
    gov, key = reading.gov, _key(column.name)
    if not isinstance(relation.this, exp.Identifier):
        return _command_columns(relation, reading).count(key)
    view = view_of(relation, reading.views, reading.names)
    table_id = (
        table_id_of(relation, gov.table_map) if view is None else view_table_id(view, gov.table_map)
    )
    if table_id is None:
        raise _NotPlain(f"reads {_said(relation)}, which is no registered table")
    given = stored_view_names(gov, table_id)
    read = stored_view_column(gov, table_id, column)
    found = {c for said, c in given.items() if _key(said) == key and said != column.name}
    if read in given.values():
        found.add(read)
    return len(found)
