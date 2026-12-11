# Copyright (c) 2026 Kenneth Stott
# Canary: 90a3d705-c676-43c9-9264-9362eae6f2a1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SQL statement as the equivalent read on the APIs served from GraphQL (REQ-2377): the
statement's syntax tree read as one table's root-field read -- its columns, its condition, its
order, its page, or its aggregates with their grouping -- and that read written as the GraphQL
query, and from it as the REST, JSON:API and gRPC requests each of those surfaces lowers to the
same GraphQL (``api/rest/generator.py rest_read_graphql``, ``api/jsonapi/generator.py``,
``grpc/query_ir.py``).

Each is exact or refused by name: a clause a surface has no form for raises
:class:`NoEquivalent`, naming the clause and why, never a nearby query.

What a statement may hold, and what each clause becomes:

- One registered table in FROM, by its SQL name (``domain.table``), with or without an alias. A
  join, a subquery, a CTE, a set operation, DISTINCT and a window function have no form.
- SELECT: ``*`` or the table's columns (an alias is the GraphQL field's alias), or aggregates --
  ``count(*)``, ``sum``, ``avg``, ``stddev``, ``variance``, ``min``, ``max`` of a column -- with
  the grouped columns. ``count(column)`` counts the column's non-null values, which no aggregate
  field does, so it has none.
- WHERE: comparisons of a column with a literal (``=``, ``<>``, ``<``, ``<=``, ``>``, ``>=``),
  ``IN`` a list, ``LIKE``, ``ILIKE``, ``IS [NOT] NULL``, ``BETWEEN``, joined by AND, OR, NOT: the
  root field's ``where``.
- GROUP BY columns: the ``group_by`` root field's ``by``. ORDER BY a grouped column or an
  aggregate: its ``order_by``. HAVING comparisons of an aggregate with a literal: its ``having``.
- ORDER BY columns, LIMIT and OFFSET literals: the root field's ``order_by``, ``limit``,
  ``offset``.

The derived surfaces take less than GraphQL; each refuses what its request cannot say:

- REST: a filter is each column's comparisons ANDed (``filter``), one per operator; ORDER BY is
  ascending or descending; an aggregate selects each function over the columns ``fields``
  names, and a group-by is ordered by its keys.
- JSON:API: as REST, and a read is a page: a row read needs a LIMIT of at most
  ``MAX_PAGE_SIZE`` and an OFFSET that is a whole number of pages; an aggregate selects each
  function over every column it applies to.
- gRPC: a filter is each column's equality ANDed; a row read has no ORDER BY; an aggregate has no
  filter, and an aggregate or a group-by selects each function over every column it applies to.
"""

# Requirements: REQ-2377

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping
from urllib.parse import urlencode

import sqlglot
from graphql import (
    BooleanValueNode,
    EnumValueNode,
    FloatValueNode,
    IntValueNode,
    ListValueNode,
    StringValueNode,
    GraphQLInputObjectType,
    GraphQLInputType,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLSchema,
    ast_from_value,
    print_ast,
)
from sqlglot import expressions as exp
from sqlglot.errors import ParseError

from provisa.compiler.naming import (
    active_gql_convention,
    compiled_operator,
    domain_to_sql_name,
    root_field_variant,
    served_aggregate_field,
)
from provisa.compiler.sql_rewrite import semantic_table_name
from provisa.compiler.sql_types import CompilationContext, TableMeta

#: The JSON:API page a read may ask for at most (api/jsonapi/pagination.py MAX_PAGE_SIZE).
JSONAPI_MAX_PAGE_SIZE = 1000

#: The MCP tool a SQL read is run by (api/mcp/server.py run_sql; api/mcp/chat.py _TOOLS).
MCP_RUN_SQL = "run_sql"


class NoEquivalent(ValueError):
    """The statement has no equivalent on a surface: ``clause`` is the part with none."""

    def __init__(self, clause: str, reason: str) -> None:
        super().__init__(f"{clause}: {reason}")
        self.clause = clause
        self.reason = reason


# --- The read a statement states ----------------------------------------------------------------


@dataclass(frozen=True)
class Comparison:
    """``column`` (physical) ``op`` ``value``; ``op`` is a where operator (eq, neq, gt, gte, lt,
    lte, in, like, ilike, is_null). ``sql`` is the condition as written, to name it by."""

    column: str
    op: str
    value: Any
    sql: str


@dataclass(frozen=True)
class Junction:
    """``parts`` joined by ``kind`` (and, or), or the one part negated (not)."""

    kind: str
    parts: tuple["Condition", ...]
    sql: str


Condition = Comparison | Junction


@dataclass(frozen=True)
class Aggregate:
    """An aggregate field: ``func`` over ``column`` (physical; None for ``count``)."""

    func: str
    column: str | None
    sql: str


@dataclass(frozen=True)
class OrderKey:
    """An ORDER BY key: a column (``aggregate`` None), or an aggregate of a group-by. ``direction``
    is a GraphQL ``order_by`` value (asc, desc, asc_nulls_first, ...)."""

    direction: str
    column: str | None
    aggregate: Aggregate | None
    sql: str


@dataclass(frozen=True)
class HavingTest:
    """A HAVING comparison of an aggregate with a literal."""

    aggregate: Aggregate
    op: str
    value: Any
    sql: str


@dataclass(frozen=True)
class SqlRead:
    """The read a statement states, over one table."""

    meta: TableMeta
    domain_id: str
    table_name: str
    #: Row read: each selected column (physical) and the name it is selected under, or None.
    columns: tuple[tuple[str, str | None], ...] = ()
    where: Condition | None = None
    order: tuple[OrderKey, ...] = ()
    limit: int | None = None
    offset: int | None = None
    aggregates: tuple[Aggregate, ...] = ()
    group_by: tuple[str, ...] = ()
    having: tuple[HavingTest, ...] = ()
    #: The text of the clauses held, to name a refusal by.
    where_sql: str = ""
    order_sql: str = ""
    group_by_sql: str = ""
    having_sql: str = ""
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def is_aggregate(self) -> bool:
        return bool(self.aggregates) or bool(self.group_by)


_AGGREGATES: dict[type[exp.Expr], str] = {
    exp.Sum: "sum",
    exp.Avg: "avg",
    exp.Stddev: "stddev",
    exp.Variance: "variance",
    exp.Min: "min",
    exp.Max: "max",
}

_COMPARISONS: dict[type[exp.Expr], str] = {
    exp.EQ: "eq",
    exp.NEQ: "neq",
    exp.GT: "gt",
    exp.GTE: "gte",
    exp.LT: "lt",
    exp.LTE: "lte",
}

#: A comparison with its sides swapped (``5 < x`` is ``x > 5``).
_FLIPPED = {"eq": "eq", "neq": "neq", "gt": "lt", "gte": "lte", "lt": "gt", "lte": "gte"}


def _text(node: exp.Expr) -> str:
    return node.sql(dialect="postgres")


def _ident(node: Any) -> str | None:  # object-ok: an identifier node or None
    """The name an identifier denotes: as written when quoted, folded to lower case when not."""
    if not isinstance(node, exp.Identifier):
        return None
    return node.name if node.quoted else node.name.lower()


def _refuse_shape(tree: exp.Expr) -> exp.Select:
    """``tree`` as the one SELECT the module reads, or refused naming the clause it has none for."""
    if isinstance(tree, exp.Union):
        raise NoEquivalent(type(tree).__name__.upper(), "a set operation has no single root field")
    if not isinstance(tree, exp.Select):
        raise NoEquivalent(type(tree).__name__.upper(), "only a SELECT reads")
    if tree.args.get("with_") is not None or tree.args.get("with") is not None:
        raise NoEquivalent("WITH", "a common table expression has no root field")
    if tree.args.get("joins"):
        raise NoEquivalent(_text(tree.args["joins"][0]), "a join has no form on a root field")
    if tree.args.get("laterals"):
        raise NoEquivalent(_text(tree.args["laterals"][0]), "LATERAL has no form")
    if tree.args.get("distinct") is not None:
        raise NoEquivalent("DISTINCT", "a root field reads every row")
    for clause in ("qualify", "windows", "prewhere", "connect", "match", "sample"):
        if tree.args.get(clause):
            raise NoEquivalent(clause.upper(), "no root field has this clause")
    window = tree.find(exp.Window)
    if window is not None:
        raise NoEquivalent(_text(window), "a window function has no form")
    for sub in tree.find_all(exp.Subquery, exp.Exists):
        raise NoEquivalent(_text(sub), "a subquery has no form")
    for nested in tree.find_all(exp.Select):
        if nested is not tree:
            raise NoEquivalent(_text(nested), "a subquery has no form")
    return tree


def _tables_by_sql_name(ctx: CompilationContext) -> dict[tuple[str, str], TableMeta]:
    """Each table the role is served, by its SQL name (schema, table) as identifiers denote it."""
    by_name: dict[tuple[str, str], TableMeta] = {}
    for key, meta in ctx.tables.items():
        if key != meta.field_name:
            continue  # a root-field variant (aggregate, group_by, connection) of a table
        by_name[(domain_to_sql_name(meta.domain_id), semantic_table_name(meta))] = meta
    return by_name


class _Reader:
    """Reads one SELECT's clauses against its one table."""

    def __init__(self, select: exp.Select, ctx: CompilationContext) -> None:
        self.select = select
        self.ctx = ctx
        from_ = select.args.get("from_")
        if from_ is None:
            raise NoEquivalent("FROM", "a statement with no table reads no root field")
        table = from_.this
        if not isinstance(table, exp.Table) or not isinstance(table.this, exp.Identifier):
            raise NoEquivalent(_text(table), "only a registered table has a root field")
        schema, name = _ident(table.args.get("db")), _ident(table.this)
        if schema is None or name is None:
            raise NoEquivalent(_text(table), "a table is named by its domain and its name")
        meta = _tables_by_sql_name(ctx).get((schema, name))
        if meta is None:
            raise NoEquivalent(_text(table), "no root field serves this table to the role")
        self.table = table
        self.meta = meta
        self.qualifiers = {name, *([_ident(table.args["alias"].this)] if table.alias else [])}
        self.sql_to_physical = {
            sql_name.lower(): phys
            for (tid, phys), sql_name in ctx.physical_to_sql.items()
            if tid == meta.table_id
        }
        self.sql_to_physical.update(
            {
                sql_name: phys
                for (tid, phys), sql_name in ctx.physical_to_sql.items()
                if tid == meta.table_id
            }
        )

    def column(self, node: exp.Expr) -> str:
        """The physical column ``node`` names, or refused."""
        if not isinstance(node, exp.Column) or not isinstance(node.this, exp.Identifier):
            raise NoEquivalent(_text(node), "only a column of the table has a field")
        qualifier = _ident(node.args.get("table"))
        if qualifier is not None and qualifier not in self.qualifiers:
            raise NoEquivalent(_text(node), "names no column of the statement's table")
        if node.args.get("db") is not None:
            if _ident(node.args.get("db")) != _ident(self.table.args.get("db")):
                raise NoEquivalent(_text(node), "names no column of the statement's table")
        name = _ident(node.this)
        phys = self.sql_to_physical.get(name) if name is not None else None
        if phys is None:
            raise NoEquivalent(_text(node), "is not a column the role reads")
        return phys

    def aggregate(self, node: exp.Expr) -> Aggregate | None:
        """``node`` as an aggregate field; None when it is no aggregate; refused when it is one
        with no field."""
        if isinstance(node, exp.Count):
            if isinstance(node.this, exp.Star):
                return Aggregate("count", None, _text(node))
            if isinstance(node.this, exp.Distinct):
                raise NoEquivalent(_text(node), "a count of distinct values has no field")
            # A count of a column counts its non-null values: the rows' count where the column
            # holds no null, which graphql_query checks against the row type.
            return Aggregate("count", self.column(node.this), _text(node))
        func = _AGGREGATES.get(type(node))
        if func is not None:
            arg = node.this
            if isinstance(arg, exp.Distinct):
                raise NoEquivalent(_text(node), "an aggregate of distinct values has no field")
            return Aggregate(func, self.column(arg), _text(node))
        if isinstance(node, exp.AggFunc):
            raise NoEquivalent(_text(node), "no aggregate field computes this function")
        return None


def _literal(node: exp.Expr) -> Any:  # object-ok: a SQL literal's value (str, int, float, bool)
    """A literal's value, or refused."""
    if isinstance(node, exp.Paren):
        return _literal(node.this)
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal):
        value = _literal(node.this)
        if isinstance(value, (int, float)):
            return -value
    if isinstance(node, exp.Boolean):
        return bool(node.this)
    if isinstance(node, exp.Literal):
        if node.is_string:
            return node.this
        text = str(node.name)
        try:
            return int(text)
        except ValueError:
            return float(text)
    raise NoEquivalent(_text(node), "only a literal value is compared on a root field")


def _int_literal(node: exp.Expr | None, clause: str) -> int | None:
    if node is None:
        return None
    value = node.args.get("expression") if isinstance(node, (exp.Limit, exp.Offset)) else node
    if value is None:
        return None
    lit = _literal(value)
    if not isinstance(lit, int) or isinstance(lit, bool) or lit < 0:
        raise NoEquivalent(f"{clause} {_text(value)}", "takes a whole number")
    return lit


def _condition(node: exp.Expr, column) -> Condition:
    """``node`` (a WHERE condition) as a :class:`Condition`; ``column`` names a column."""
    sql = _text(node)
    if isinstance(node, exp.Paren):
        return _condition(node.this, column)
    if isinstance(node, (exp.And, exp.Or)):
        kind = "and" if isinstance(node, exp.And) else "or"
        parts: list[Condition] = []
        for side in (node.this, node.expression):
            part = _condition(side, column)
            if isinstance(part, Junction) and part.kind == kind:
                parts.extend(part.parts)
            else:
                parts.append(part)
        return Junction(kind, tuple(parts), sql)
    if isinstance(node, exp.Not):
        inner = node.this.this if isinstance(node.this, exp.Paren) else node.this
        if isinstance(inner, exp.Is):
            return _is_null(inner, column, negate=not inner.args.get("negate"), sql=sql)
        return Junction("not", (_condition(node.this, column),), sql)
    op = _COMPARISONS.get(type(node))
    if op is not None:
        left, right = node.this, node.expression
        if isinstance(left, exp.Column):
            return Comparison(column(left), op, _literal(right), sql)
        if isinstance(right, exp.Column):
            return Comparison(column(right), _FLIPPED[op], _literal(left), sql)
        raise NoEquivalent(sql, "a comparison on a root field reads a column")
    if isinstance(node, exp.In):
        if node.args.get("query") is not None or node.args.get("unnest") is not None:
            raise NoEquivalent(sql, "a subquery has no form")
        values = [_literal(v) for v in node.expressions]
        return Comparison(column(node.this), "in", values, sql)
    if isinstance(node, (exp.Like, exp.ILike)):
        if node.args.get("escape") is not None:
            raise NoEquivalent(sql, "ESCAPE has no form")
        op = "like" if isinstance(node, exp.Like) else "ilike"
        return Comparison(column(node.this), op, _literal(node.expression), sql)
    if isinstance(node, exp.Is):
        return _is_null(node, column, negate=bool(node.args.get("negate")), sql=sql)
    if isinstance(node, exp.Between):
        col = column(node.this)
        low = Comparison(col, "gte", _literal(node.args["low"]), sql)
        high = Comparison(col, "lte", _literal(node.args["high"]), sql)
        return Junction("and", (low, high), sql)
    raise NoEquivalent(sql, "no where condition states this")


def _is_null(node: exp.Is, column, *, negate: bool, sql: str) -> Comparison:
    if not isinstance(node.expression, exp.Null):
        raise NoEquivalent(sql, "only IS NULL and IS NOT NULL are tested")
    return Comparison(column(node.this), "is_null", not negate, sql)


def _direction(ordered: exp.Ordered) -> str:
    """An ORDER BY key's GraphQL direction: asc and desc place nulls as PostgreSQL does (last
    ascending, first descending), the others as written."""
    desc = bool(ordered.args.get("desc"))
    nulls_first = bool(ordered.args.get("nulls_first"))
    if desc:
        return "desc" if nulls_first else "desc_nulls_last"
    return "asc_nulls_first" if nulls_first else "asc"


def parse_statement(sql: str) -> exp.Expr:
    """``sql``'s one statement, or :class:`NoEquivalent`."""
    try:
        # REQ-913: client-statement the client's statement text, parsed once where it enters.
        trees = sqlglot.parse(sql, read="postgres")
    except ParseError as exc:
        raise NoEquivalent("the statement", f"does not parse: {exc}") from exc
    statements = [t for t in trees if t is not None]
    if len(statements) != 1:
        raise NoEquivalent("the statement", "one statement converts at a time")
    return statements[0]


def qualify_tables(
    tree: exp.Expr, ctx: CompilationContext, path_map: Mapping[str, Mapping[str, Any]]
) -> None:
    """Each table ``tree`` names by its bare registered name -- as a metric's expansion writes
    them (compiler/metric_expand.py expand_metric_query) -- renamed, in place, to its SQL name
    (``domain.table``); a column qualified by the bare name still binds to it, by alias. A bare
    name that is not exactly one served table's is left as written, and refused when read."""
    served = [
        meta
        for key, meta in ctx.tables.items()
        if key == meta.field_name and meta.field_name in path_map
    ]
    for table in tree.find_all(exp.Table):
        if table.args.get("db") is not None or not isinstance(table.this, exp.Identifier):
            continue
        name = _ident(table.this)
        named = [m for m in served if path_map[m.field_name]["table_name"] == name]
        if len(named) != 1:
            continue
        meta = named[0]
        if not table.alias and name is not None:
            table.set("alias", exp.TableAlias(this=exp.to_identifier(name)))
        table.set("this", exp.to_identifier(semantic_table_name(meta), quoted=True))
        table.set("db", exp.to_identifier(domain_to_sql_name(meta.domain_id), quoted=True))


def read_sql(
    sql: str, ctx: CompilationContext, path_map: Mapping[str, Mapping[str, Any]]
) -> SqlRead:
    """The read ``sql`` states over one table the role is served, or :class:`NoEquivalent`.
    ``path_map`` is the role's REST path map (schema_gen.build_table_path_map): each root field's
    domain and table name."""
    return read_tree(parse_statement(sql), ctx, path_map)


def read_tree(
    tree: exp.Expr, ctx: CompilationContext, path_map: Mapping[str, Mapping[str, Any]]
) -> SqlRead:
    """:func:`read_sql` of a parsed statement."""
    select = _refuse_shape(tree)
    reader = _Reader(select, ctx)
    meta = reader.meta
    path = path_map.get(meta.field_name)
    if path is None:
        raise NoEquivalent(_text(reader.table), "no root field serves this table to the role")

    columns: list[tuple[str, str | None]] = []
    aggregates: list[Aggregate] = []
    plain: list[str] = []
    for item in select.expressions:
        node, alias = (item.this, item.alias) if isinstance(item, exp.Alias) else (item, None)
        if isinstance(node, exp.Star):
            columns.extend((phys, None) for phys in _table_columns(ctx, meta))
            continue
        if isinstance(node, exp.Column) and isinstance(node.this, exp.Star):
            columns.extend((phys, None) for phys in _table_columns(ctx, meta))
            continue
        agg = reader.aggregate(node)
        if agg is not None:
            aggregates.append(agg)
            continue
        if node.find(exp.AggFunc) is not None:
            raise NoEquivalent(_text(item), "an expression over an aggregate has no field")
        phys = reader.column(node)
        columns.append((phys, alias or None))
        plain.append(phys)

    group = select.args.get("group")
    group_by: list[str] = []
    if group is not None:
        for clause in ("grouping_sets", "cube", "rollup"):
            if group.args.get(clause):
                raise NoEquivalent(_text(group), f"{clause.upper()} has no form")
        group_by = [reader.column(g) for g in group.expressions]

    where = select.args.get("where")
    condition = _condition(where.this, reader.column) if where is not None else None

    if aggregates or group_by:
        stray = [p for p in plain if p not in group_by]
        if stray:
            raise NoEquivalent(stray[0], "a column read beside aggregates must be grouped")
        if any(p not in plain for p in group_by):
            missing = next(p for p in group_by if p not in plain)
            raise NoEquivalent(
                f"GROUP BY {missing}", "a group-by reads each grouped column; select it"
            )
        if not group_by and not aggregates:
            raise NoEquivalent("SELECT", "nothing is read")
    having_node = select.args.get("having")
    having: list[HavingTest] = []
    if having_node is not None:
        if not group_by:
            raise NoEquivalent("HAVING", "is a group-by's condition")
        having = _having(having_node.this, reader)

    order: list[OrderKey] = []
    order_node = select.args.get("order")
    for ordered in order_node.expressions if order_node is not None else []:
        key = ordered.this
        agg = reader.aggregate(key) if group_by or aggregates else None
        if agg is not None:
            order.append(OrderKey(_direction(ordered), None, agg, _text(ordered)))
            continue
        if isinstance(key, exp.Literal):
            raise NoEquivalent(_text(ordered), "a key is named by its column, not its position")
        phys = reader.column(key)
        if (aggregates or group_by) and phys not in group_by:
            raise NoEquivalent(_text(ordered), "a group-by is ordered by its keys or aggregates")
        order.append(OrderKey(_direction(ordered), phys, None, _text(ordered)))

    limit = _int_literal(select.args.get("limit"), "LIMIT")
    offset = _int_literal(select.args.get("offset"), "OFFSET")
    if aggregates and not group_by and (limit is not None or offset is not None or order):
        # One row: a page or an order of it reads the same row.
        if offset:
            raise NoEquivalent(f"OFFSET {offset}", "an aggregate reads one row")
        limit = None
        order = []

    return SqlRead(
        meta=meta,
        domain_id=str(path["domain_id"]),
        table_name=str(path["table_name"]),
        columns=tuple(columns) if not (aggregates or group_by) else (),
        where=condition,
        order=tuple(order),
        limit=limit,
        offset=offset,
        aggregates=tuple(aggregates),
        group_by=tuple(group_by),
        having=tuple(having),
        where_sql=_text(where) if where is not None else "",
        order_sql=_text(order_node) if order_node is not None else "",
        group_by_sql=(
            _text(exp.Group(expressions=[exp.column(p) for p in group_by])) if group_by else ""
        ),
        having_sql=_text(having_node) if having_node is not None else "",
    )


def _having(node: exp.Expr, reader: _Reader) -> list[HavingTest]:
    """A HAVING condition's comparisons, ANDed; anything else refused."""
    if isinstance(node, exp.Paren):
        return _having(node.this, reader)
    if isinstance(node, exp.And):
        return _having(node.this, reader) + _having(node.expression, reader)
    op = _COMPARISONS.get(type(node))
    if op is None:
        raise NoEquivalent(f"HAVING {_text(node)}", "only comparisons of aggregates, ANDed")
    left, right = node.this, node.expression
    agg = reader.aggregate(left)
    if agg is not None:
        return [HavingTest(agg, op, _literal(right), _text(node))]
    agg = reader.aggregate(right)
    if agg is not None:
        return [HavingTest(agg, _FLIPPED[op], _literal(left), _text(node))]
    raise NoEquivalent(f"HAVING {_text(node)}", "compares no aggregate")


def _table_columns(ctx: CompilationContext, meta: TableMeta) -> list[str]:
    """The table's columns the role reads, physical, in their registered order."""
    return [phys for (tid, phys) in ctx.physical_to_gql if tid == meta.table_id]


# --- GraphQL --------------------------------------------------------------------------------------


def _unwrap(t: Any) -> Any:  # object-ok: a GraphQL type wrapper
    while isinstance(t, (GraphQLNonNull, GraphQLList)):
        t = t.of_type
    return t


def _query_fields(schema: GraphQLSchema) -> dict[str, Any]:
    if schema.query_type is None:
        raise NoEquivalent("the statement", "the role's schema has no queries")
    return dict(schema.query_type.fields)


def _gql(ctx: CompilationContext, meta: TableMeta, phys: str) -> str:
    return ctx.physical_to_gql[(meta.table_id, phys)]


def _value(value: Any, type_: GraphQLInputType, clause: str) -> str:  # object-ok: an argument value
    """``value`` printed as a literal of ``type_``, or refused naming ``clause``."""
    try:
        node = ast_from_value(value, type_)
    except (TypeError, ValueError) as exc:
        raise NoEquivalent(clause, f"its value is not of the field's type ({exc})") from exc
    if node is None:
        raise NoEquivalent(clause, "its value is not of the field's type")
    return print_ast(node)


def _operator(filter_type: Any, op: str, clause: str) -> str:  # object-ok: an input type
    """The name ``filter_type`` spells ``op`` by (``eq``, or a Hasura table's ``_eq``)."""
    if isinstance(filter_type, GraphQLInputObjectType):
        for name in filter_type.fields:
            if compiled_operator(name) == op:
                return name
    raise NoEquivalent(clause, f"the field's filter has no {op}")


def _where_object(
    cond: Condition, where_type: GraphQLInputObjectType, ctx: CompilationContext, meta: TableMeta
) -> dict[str, Any]:
    """``cond`` as the value of a root field's ``where`` argument."""
    if isinstance(cond, Junction):
        parts = [_where_object(p, where_type, ctx, meta) for p in cond.parts]
        if cond.kind == "not":
            return {"_not": parts[0]}
        return {f"_{cond.kind}": parts}
    gql = _gql(ctx, meta, cond.column)
    column_field = where_type.fields.get(gql)
    if column_field is None:
        raise NoEquivalent(cond.sql, f"the table's where has no condition on {gql}")
    filter_type = _unwrap(column_field.type)
    return {gql: {_operator(filter_type, cond.op, cond.sql): cond.value}}


def _argument_type(field_def: Any, name: str, clause: str) -> GraphQLInputType:  # object-ok
    arg = field_def.args.get(name)
    if arg is None:
        raise NoEquivalent(clause, f"the root field takes no {name}")
    return arg.type


def _variant(meta: TableMeta, kind: str) -> str:
    convention = meta.gql_convention or active_gql_convention()
    if kind == "aggregate":
        return served_aggregate_field(meta.field_name, convention, dict(meta.root_fields))
    return root_field_variant(meta.field_name, kind, convention)


def _counts_rows(
    read: SqlRead, schema: GraphQLSchema, ctx: CompilationContext, agg: Aggregate
) -> None:
    """Whether a count of a column counts the rows: where the row type's field for it is
    non-null, the column holds no null. Refused otherwise."""
    assert agg.column is not None
    row_type = _unwrap(_query_fields(schema)[read.meta.field_name].type)
    gql = _gql(ctx, read.meta, agg.column)
    row_field = row_type.fields.get(gql) if isinstance(row_type, GraphQLObjectType) else None
    if row_field is None or not isinstance(row_field.type, GraphQLNonNull):
        raise NoEquivalent(
            agg.sql, f"counts the non-null values of {gql}; the aggregate's count counts rows"
        )


def _aggregate_selection(
    read: SqlRead, schema: GraphQLSchema, ctx: CompilationContext, fields_type: Any
) -> str:  # object-ok: the AggregateFields type
    """The ``aggregate { ... }`` selection the read's aggregates are, each checked against the
    table's aggregate fields."""
    if not isinstance(fields_type, GraphQLObjectType):
        raise NoEquivalent("SELECT", "the table serves no aggregate fields")
    by_func: dict[str, list[str]] = {}
    for agg in read.aggregates:
        if agg.func not in fields_type.fields:
            raise NoEquivalent(agg.sql, f"the table serves no {agg.func} on GraphQL")
        if agg.func == "count":
            if agg.column is not None:
                _counts_rows(read, schema, ctx, agg)
            by_func.setdefault(agg.func, [])
            continue
        assert agg.column is not None  # every aggregate but count reads a column (_Reader)
        gql = _gql(ctx, read.meta, agg.column)
        func_type = _unwrap(fields_type.fields[agg.func].type)
        if not isinstance(func_type, GraphQLObjectType) or gql not in func_type.fields:
            raise NoEquivalent(agg.sql, f"the table serves no {agg.func} of {gql} on GraphQL")
        cols = by_func.setdefault(agg.func, [])
        if gql not in cols:
            cols.append(gql)
    parts = [f if not cols else f"{f} {{ {' '.join(cols)} }}" for f, cols in by_func.items()]
    return " ".join(parts)


def _args(pairs: list[tuple[str, str]]) -> str:
    return f"({', '.join(f'{k}: {v}' for k, v in pairs)})" if pairs else ""


def graphql_query(read: SqlRead, schema: GraphQLSchema, ctx: CompilationContext) -> str:
    """The read as GraphQL query text over the role's schema, or :class:`NoEquivalent`."""
    fields = _query_fields(schema)
    meta = read.meta
    if not read.is_aggregate:
        root = fields.get(meta.field_name)
        if root is None:
            raise NoEquivalent(meta.field_name, "the role is not served the table on GraphQL")
        return (
            "{ "
            + f"{meta.field_name}{_args(_row_args(read, root, ctx))}"
            + (" { " + " ".join(_row_selection(read, ctx)) + " } }")
        )
    if read.group_by:
        name = _variant(meta, "group_by")
        root = fields.get(name)
        if root is None:
            raise NoEquivalent(
                read.group_by_sql,
                "the table serves no group-by on GraphQL",
            )
        row_type = _unwrap(root.type)
        agg_type = _unwrap(row_type.fields["aggregate"].type)
        selection = _aggregate_selection(read, schema, ctx, agg_type)
        # A group-by with no aggregate reads its keys alone.
        aggregate = f" aggregate {{ {selection} }}" if selection else ""
        return (
            "{ "
            + f"{name}{_args(_group_by_args(read, root, ctx))}"
            + (" { groupKey" + aggregate + " } }")
        )
    name = _variant(meta, "aggregate")
    root = fields.get(name)
    if root is None:
        raise NoEquivalent(read.aggregates[0].sql, "the table serves no aggregates on GraphQL")
    result_type = _unwrap(root.type)
    agg_type = _unwrap(result_type.fields["aggregate"].type)
    selection = _aggregate_selection(read, schema, ctx, agg_type)
    args: list[tuple[str, str]] = []
    if read.where is not None:
        args.append(_where_arg(read, root, ctx))
    return "{ " + f"{name}{_args(args)}" + " { aggregate { " + selection + " } } }"


def _row_selection(read: SqlRead, ctx: CompilationContext) -> list[str]:
    out: list[str] = []
    for phys, alias in read.columns:
        gql = _gql(ctx, read.meta, phys)
        out.append(f"{alias}: {gql}" if alias and alias != gql else gql)
    return out


def _where_arg(read: SqlRead, root: Any, ctx: CompilationContext) -> tuple[str, str]:  # object-ok
    assert read.where is not None
    where_type = _argument_type(root, "where", read.where_sql)
    input_type = _unwrap(where_type)
    if not isinstance(input_type, GraphQLInputObjectType):
        raise NoEquivalent(read.where_sql, "the root field takes no where")
    value = _where_object(read.where, input_type, ctx, read.meta)
    return "where", _value(value, where_type, read.where_sql)


def _page_args(read: SqlRead) -> list[tuple[str, str]]:
    args = []
    if read.limit is not None:
        args.append(("limit", str(read.limit)))
    if read.offset:
        args.append(("offset", str(read.offset)))
    return args


def _row_args(
    read: SqlRead, root: Any, ctx: CompilationContext
) -> list[tuple[str, str]]:  # object-ok
    args: list[tuple[str, str]] = []
    if read.where is not None:
        args.append(_where_arg(read, root, ctx))
    if read.order:
        order_type = _argument_type(root, "order_by", read.order_sql)
        value = [{_gql(ctx, read.meta, k.column or ""): k.direction} for k in read.order]
        args.append(("order_by", _value(value, order_type, read.order_sql)))
    return args + _page_args(read)


def _group_by_args(
    read: SqlRead, root: Any, ctx: CompilationContext
) -> list[tuple[str, str]]:  # object-ok
    meta = read.meta
    clause = read.group_by_sql
    by_type = _argument_type(root, "by", clause)
    args = [("by", _value([_gql(ctx, meta, c) for c in read.group_by], by_type, clause))]
    if read.where is not None:
        args.append(_where_arg(read, root, ctx))
    if read.having:
        having_sql = read.having_sql
        having_type = _argument_type(root, "having", having_sql)
        value: dict[str, Any] = {}
        input_type = _unwrap(having_type)
        for test in read.having:
            agg = test.aggregate
            if agg.column is None:
                filter_type = (
                    _unwrap(input_type.fields[agg.func].type)
                    if agg.func in input_type.fields
                    else None
                )
                if filter_type is None:
                    raise NoEquivalent(test.sql, f"the table's having has no {agg.func}")
                value.setdefault(agg.func, {})[_operator(filter_type, test.op, test.sql)] = (
                    test.value
                )
                continue
            func_field = input_type.fields.get(agg.func)
            gql = _gql(ctx, meta, agg.column)
            func_type = _unwrap(func_field.type) if func_field is not None else None
            if not isinstance(func_type, GraphQLInputObjectType) or gql not in func_type.fields:
                raise NoEquivalent(test.sql, f"the table's having has no {agg.func} of {gql}")
            filter_type = _unwrap(func_type.fields[gql].type)
            ops = value.setdefault(agg.func, {}).setdefault(gql, {})
            ops[_operator(filter_type, test.op, test.sql)] = test.value
        args.append(("having", _value(value, having_type, having_sql)))
    if read.order:
        order_type = _argument_type(root, "order_by", read.order_sql)
        entries: list[dict[str, Any]] = []
        for key in read.order:
            if key.aggregate is None:
                entries.append({"groupKey": {_gql(ctx, meta, key.column or ""): key.direction}})
            elif key.aggregate.column is None:
                entries.append({"aggregate": {key.aggregate.func: key.direction}})
            else:
                col = _gql(ctx, meta, key.aggregate.column)
                entries.append({"aggregate": {key.aggregate.func: {col: key.direction}}})
        args.append(("order_by", _value(entries, order_type, read.order_sql)))
    return args + _page_args(read)


# --- REST, JSON:API, gRPC -----------------------------------------------------------------------

_REST_OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "like", "in"}
_PLAIN_DIRECTIONS = {"asc", "desc"}


def _conjuncts(cond: Condition | None, surface: str, ops: set[str]) -> list[Comparison]:
    """``cond`` as comparisons ANDed, one per column and operator, each of ``ops``; refused
    otherwise."""
    if cond is None:
        return []
    if isinstance(cond, Junction):
        if cond.kind != "and":
            word = "OR" if cond.kind == "or" else "NOT"
            raise NoEquivalent(cond.sql, f"{surface} filters by conditions ANDed, with no {word}")
        out: list[Comparison] = []
        for part in cond.parts:
            out.extend(_conjuncts(part, surface, ops))
    else:
        out = [cond]
    seen: set[tuple[str, str]] = set()
    for c in out:
        if c.op not in ops:
            raise NoEquivalent(c.sql, f"{surface} filters with no {c.op}")
        if (c.column, c.op) in seen:
            raise NoEquivalent(c.sql, f"{surface} takes one {c.op} per field")
        seen.add((c.column, c.op))
    return out


def _plain_order(read: SqlRead, surface: str) -> list[OrderKey]:
    for key in read.order:
        if key.direction not in _PLAIN_DIRECTIONS:
            raise NoEquivalent(key.sql, f"{surface} sorts ascending or descending only")
        if key.aggregate is not None:
            raise NoEquivalent(key.sql, f"{surface} sorts a group-by by its keys only")
    return list(read.order)


def _no_having(read: SqlRead, surface: str) -> None:
    if read.having:
        raise NoEquivalent(read.having_sql, f"{surface} has none")


def _aggregate_funcs(read: SqlRead) -> list[str]:
    funcs: list[str] = []
    for agg in read.aggregates:
        if agg.func not in funcs:
            funcs.append(agg.func)
    return funcs or ["count"]


def _served_pairs(
    read: SqlRead,
    schema: GraphQLSchema,
    ctx: CompilationContext,
    funcs: list[str],
    cols: set[str] | None,
) -> set[tuple[str, str | None]]:
    """The (function, GraphQL column) pairs a surface selects for ``funcs``, each over the columns
    it applies to (``cols``: only those)."""
    fields = _query_fields(schema)
    name = _variant(read.meta, "group_by" if read.group_by else "aggregate")
    root = fields[name]
    holder = _unwrap(root.type)
    agg_type = _unwrap(holder.fields["aggregate"].type)
    pairs: set[tuple[str, str | None]] = set()
    for func in funcs:
        if func == "count":
            pairs.add(("count", None))
            continue
        func_type = _unwrap(agg_type.fields[func].type)
        for col in func_type.fields:
            if cols is None or col in cols:
                pairs.add((func, col))
    return pairs


def _exact_aggregates(
    read: SqlRead,
    schema: GraphQLSchema,
    ctx: CompilationContext,
    surface: str,
    cols: set[str] | None,
) -> list[str]:
    """The functions a surface is asked for, when what it selects for them is what the read
    selects; refused otherwise."""
    funcs = _aggregate_funcs(read)
    asked = {
        (a.func, _gql(ctx, read.meta, a.column) if a.column and a.func != "count" else None)
        for a in read.aggregates
    }
    if not asked:
        raise NoEquivalent(
            read.group_by_sql,
            f"{surface} selects aggregates beside a group-by's keys; the statement selects none",
        )
    served = _served_pairs(read, schema, ctx, funcs, cols)
    if served != asked:
        extra = sorted(f"{f}({c})" if c else f for f, c in served - asked)
        clause = ", ".join(a.sql for a in read.aggregates) or "count(*)"
        raise NoEquivalent(
            clause,
            f"{surface} selects each function over every column it applies to ({', '.join(extra)})",
        )
    return funcs


def _wire_value(
    read: SqlRead, schema: GraphQLSchema, ctx: CompilationContext, c: Comparison
) -> Any:  # object-ok: a JSON value
    """``c``'s value as the field's filter types it, as JSON: a surface that lowers to GraphQL
    binds it to that type (a decimal column's value is the string of its digits)."""
    root = _query_fields(schema)[read.meta.field_name]
    where_type = _unwrap(_argument_type(root, "where", c.sql))
    gql = _gql(ctx, read.meta, c.column)
    column_field = (
        where_type.fields.get(gql) if isinstance(where_type, GraphQLInputObjectType) else None
    )
    if column_field is None:
        raise NoEquivalent(c.sql, f"the table's where has no condition on {gql}")
    filter_type = _unwrap(column_field.type)
    op_field = filter_type.fields[_operator(filter_type, c.op, c.sql)]
    try:
        node = ast_from_value(c.value, op_field.type)
    except (TypeError, ValueError) as exc:
        raise NoEquivalent(c.sql, f"its value is not of the field's type ({exc})") from exc
    if node is None:
        raise NoEquivalent(c.sql, "its value is not of the field's type")
    return _json_literal(node)


def _json_literal(node: Any) -> Any:  # object-ok: a GraphQL value node and its JSON value
    if isinstance(node, ListValueNode):
        return [_json_literal(v) for v in node.values]
    if isinstance(node, IntValueNode):
        return int(node.value)
    if isinstance(node, FloatValueNode):
        return float(node.value)
    if isinstance(node, BooleanValueNode):
        return node.value
    if isinstance(node, (StringValueNode, EnumValueNode)):
        return node.value
    raise NoEquivalent(print_ast(node), "has no JSON form")


def rest_request(read: SqlRead, schema: GraphQLSchema, ctx: CompilationContext) -> str:
    """The read as a REST request (``GET /data/rest/<domain>/<table>?...``)."""
    surface = "REST"
    _no_having(read, surface)
    meta = read.meta
    params: list[tuple[str, str]] = []
    conjuncts = _conjuncts(read.where, surface, _REST_OPS)
    if conjuncts:
        entries = [
            {
                "field": _gql(ctx, meta, c.column),
                "comparator": c.op,
                "value": _wire_value(read, schema, ctx, c),
            }
            for c in conjuncts
        ]
        params.append(("filter", json.dumps(entries)))
    order = _plain_order(read, surface)
    if order:
        entries = [
            {"field": _gql(ctx, meta, k.column or ""), "direction": k.direction} for k in order
        ]
        params.append(("orderBy", json.dumps(entries)))
    if read.is_aggregate:
        cols = {
            _gql(ctx, meta, a.column) for a in read.aggregates if a.column and a.func != "count"
        }
        funcs = _exact_aggregates(read, schema, ctx, surface, cols)
        params.append(("aggregate", ",".join(funcs)))
        if cols:
            params.append(("fields", ",".join(sorted(cols))))
        if read.group_by:
            params.append(("groupBy", ",".join(read.group_by)))
    else:
        params.append(("fields", ",".join(_gql(ctx, meta, p) for p, _ in read.columns)))
        aliased = [a for p, a in read.columns if a and a != _gql(ctx, meta, p)]
        if aliased:
            raise NoEquivalent(f"AS {aliased[0]}", f"{surface} names each field as served")
    if read.limit is not None and (not read.is_aggregate or read.group_by):
        if read.limit == 0:
            raise NoEquivalent("LIMIT 0", f"{surface} reads a limit of at least 1")
        params.append(("limit", str(read.limit)))
    if read.offset:
        params.append(("offset", str(read.offset)))
    query = urlencode(params)
    return f"GET /data/rest/{read.domain_id}/{read.table_name}" + (f"?{query}" if query else "")


def jsonapi_request(read: SqlRead, schema: GraphQLSchema, ctx: CompilationContext) -> str:
    """The read as a JSON:API request (``/data/jsonapi/<domain>/<table>?...``); its columns are
    named physically, as JSON:API names them."""
    surface = "JSON:API"
    _no_having(read, surface)
    params: list[tuple[str, str]] = []
    for c in _conjuncts(read.where, surface, _REST_OPS):
        if c.op == "in":
            text = [str(v) for v in c.value]
            if any("," in v for v in text):
                raise NoEquivalent(c.sql, f"{surface} separates an IN list's values by commas")
            params.append((f"filter[{c.column}][in]", ",".join(text)))
        else:
            params.append((f"filter[{c.column}][{c.op}]", _query_text(c.value)))
    order = _plain_order(read, surface)
    if order:
        params.append(
            (
                "sort",
                ",".join(("-" if k.direction == "desc" else "") + (k.column or "") for k in order),
            )
        )
    if read.is_aggregate:
        funcs = _exact_aggregates(read, schema, ctx, surface, None)
        params.append(("aggregate", ",".join(funcs)))
        if read.group_by:
            params.append(("groupBy", ",".join(read.group_by)))
    else:
        aliased = [a for p, a in read.columns if a and a != p]
        if aliased:
            raise NoEquivalent(f"AS {aliased[0]}", f"{surface} names each field as served")
        params.append((f"fields[{read.table_name}]", ",".join(p for p, _ in read.columns)))
    if not read.is_aggregate or read.group_by:
        params.extend(_jsonapi_page(read, surface))
    query = urlencode(params, safe="[],")
    return f"/data/jsonapi/{read.domain_id}/{read.table_name}" + (f"?{query}" if query else "")


def _query_text(value: Any) -> str:  # object-ok: a literal's value
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _jsonapi_page(read: SqlRead, surface: str) -> list[tuple[str, str]]:
    if read.limit is None:
        raise NoEquivalent(
            "LIMIT", f"{surface} reads one page of at most {JSONAPI_MAX_PAGE_SIZE} rows"
        )
    if read.limit == 0 or read.limit > JSONAPI_MAX_PAGE_SIZE:
        raise NoEquivalent(
            f"LIMIT {read.limit}", f"{surface} reads a page of 1 to {JSONAPI_MAX_PAGE_SIZE} rows"
        )
    offset = read.offset or 0
    if offset % read.limit:
        raise NoEquivalent(f"OFFSET {offset}", f"{surface} reads whole pages of {read.limit} rows")
    page = [("page[size]", str(read.limit))]
    if offset:
        page.append(("page[number]", str(offset // read.limit + 1)))
    return page


@dataclass(frozen=True)
class GrpcRequest:
    """A gRPC call: the root field its method is named from, the method's variant ("",
    Aggregate, GroupBy) and its JSON body."""

    root_field: str
    variant: str
    body: dict[str, Any]


def grpc_request(read: SqlRead, schema: GraphQLSchema, ctx: CompilationContext) -> GrpcRequest:
    """The read as a gRPC call; its fields named as the proto names them (the physical column,
    ``__`` collapsed to ``_``: proto_gen._to_proto_field_name)."""
    surface = "gRPC"
    _no_having(read, surface)

    def proto(phys: str) -> str:
        return phys.replace("__", "_")

    meta = read.meta
    conjuncts = _conjuncts(read.where, surface, {"eq"})
    body: dict[str, Any] = {}
    if read.is_aggregate and not read.group_by:
        if conjuncts:
            raise NoEquivalent(read.where_sql, f"{surface} filters no aggregate")
        body["funcs"] = _exact_aggregates(read, schema, ctx, surface, None)
        return GrpcRequest(meta.field_name, "Aggregate", body)
    if conjuncts:
        body["filter"] = {proto(c.column): _wire_value(read, schema, ctx, c) for c in conjuncts}
    if read.group_by:
        body["by"] = list(read.group_by)
        body["funcs"] = _exact_aggregates(read, schema, ctx, surface, None)
        if read.order:
            body["order_by"] = [
                {"func": "group_key", "column": k.column, "direction": k.direction}
                if k.aggregate is None
                else {
                    "func": k.aggregate.func,
                    **({"column": k.aggregate.column} if k.aggregate.column else {}),
                    "direction": k.direction,
                }
                for k in read.order
            ]
        if read.limit is not None:
            body["limit"] = read.limit
        if read.offset:
            body["offset"] = read.offset
        return GrpcRequest(meta.field_name, "GroupBy", body)
    if read.order:
        raise NoEquivalent(read.order_sql, f"{surface} reads rows in no order")
    aliased = [a for p, a in read.columns if a and a != proto(p)]
    if aliased:
        raise NoEquivalent(f"AS {aliased[0]}", f"{surface} names each field as served")
    body["read_mask"] = {"paths": [proto(p) for p, _ in read.columns]}
    # A row read's limit is its page; 0 reads every row (grpc_table_to_graphql).
    if read.limit == 0:
        raise NoEquivalent("LIMIT 0", f"{surface} reads every row for a limit of 0")
    body["limit"] = read.limit if read.limit is not None else 0
    if read.offset:
        body["offset"] = read.offset
    return GrpcRequest(meta.field_name, "", body)


# --- Every surface at once ----------------------------------------------------------------------


@dataclass(frozen=True)
class Equivalent:
    """A surface's equivalent of the statement, or the clause it has none for and why."""

    query: Any = None  # object-ok: text, or a gRPC/MCP call's JSON
    clause: str | None = None
    reason: str | None = None

    @staticmethod
    def refused(exc: NoEquivalent) -> "Equivalent":
        return Equivalent(None, exc.clause, exc.reason)


#: The surfaces served from GraphQL, in the order they are shown.
GRAPHQL_SURFACES = ("graphql", "rest", "jsonapi", "grpc", "mcp")


def graphql_equivalents(
    tree: exp.Expr,
    sql: str,
    schema: GraphQLSchema,
    ctx: CompilationContext,
    path_map: Mapping[str, Mapping[str, Any]],
) -> dict[str, Equivalent]:
    """The statement's equivalent on GraphQL and on each surface served from it (REQ-2377). Where
    it has no GraphQL equivalent, no surface served from GraphQL has one, for the same reason. MCP
    runs a read with its ``run_sql`` tool, so its equivalent is the statement as written (``sql``)
    under that tool, offered where the GraphQL one is. ``tree`` is the statement read: ``sql``
    parsed, a metric's read expanded and its tables qualified (:func:`qualify_tables`)."""
    try:
        read = read_tree(tree, ctx, path_map)
        graphql = graphql_query(read, schema, ctx)
    except NoEquivalent as exc:
        return {s: Equivalent.refused(exc) for s in GRAPHQL_SURFACES}
    out: dict[str, Equivalent] = {"graphql": Equivalent(graphql)}
    for surface, build in (("rest", rest_request), ("jsonapi", jsonapi_request)):
        try:
            out[surface] = Equivalent(build(read, schema, ctx))
        except NoEquivalent as exc:
            out[surface] = Equivalent.refused(exc)
    try:
        call = grpc_request(read, schema, ctx)
        out["grpc"] = Equivalent(
            {"root_field": call.root_field, "variant": call.variant, "body": call.body}
        )
    except NoEquivalent as exc:
        out["grpc"] = Equivalent.refused(exc)
    out["mcp"] = Equivalent({"tool": MCP_RUN_SQL, "arguments": {"sql": sql}})
    return out
