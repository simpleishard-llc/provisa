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

- A registered table in FROM, by its SQL name (``domain.table``), with or without an alias, and
  the tables joined to it along approved relationships, however the join is spelled: ON, USING,
  NATURAL, a comma or CROSS JOIN whose WHERE equates the columns, within parentheses or not. A
  subquery, a CTE, a set operation, DISTINCT and a window function have no form.
- JOIN on the columns of an approved relationship: that relationship's field, nested under the
  table it is a field of (an object for a to-one, a list for a one-to-many), holding the joined
  table's columns. The FROM table is the root field where it can be; where a relationship is a
  field of the other table alone, or a LIMIT counts the joined rows, and every join is inner, a
  joined table is. An inner join keeps the rows with a related row (the relationship's condition
  in ``where``); a LEFT join keeps them all. A condition on a joined table is stated within its
  relationship's, and on a list's own ``where``; its ORDER BY keys are the list's ``order_by``, or
  a to-one's within its parent's. A condition of several tables is of the rows each of them is one
  row of. A junction-backed relationship is written as its two joins, and to keep every row of
  one end as a pair (``junction JOIN table ON ... RIGHT JOIN end ON ...``, or the pair within
  parentheses, which ``/data/sql`` does not run), and reads no column of the junction. A
  join no relationship approves and a FULL join have no form.
- An aggregate or a GROUP BY over joined rows, where the joins neither drop nor repeat a row of
  the one table it reads (LEFT joins along to-ones): that table's. An aggregate field's ``where``
  takes no relationship, so over an inner join there is none.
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

- Each reads related rows (REST ``fields``, JSON:API ``include``, a gRPC ``read_mask``) and
  neither filters nor orders by them: a LEFT join of columns alone is stated, an inner join is not.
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
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Mapping
from urllib.parse import urlencode

import sqlglot
from graphql import (
    GraphQLError,
    BooleanValueNode,
    EnumValueNode,
    FloatValueNode,
    GraphQLField,
    GraphQLInputObjectType,
    GraphQLInputType,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLSchema,
    IntValueNode,
    ListValueNode,
    StringValueNode,
    ast_from_value,
    print_ast,
)
from sqlglot import expressions as exp
from sqlglot.errors import ParseError

from provisa.compiler.join_guard import _cast_column
from provisa.compiler.join_guard import _conjuncts as _anded
from provisa.compiler.naming import (
    _to_snake_case,
    active_gql_convention,
    apply_sql_name,
    compiled_logical,
    compiled_operator,
    domain_to_sql_name,
    root_field_variant,
    served_aggregate_field,
)
from provisa.compiler.params import extract_params_comment
from provisa.compiler.sql_rewrite import semantic_table_name
from provisa.compiler.sql_selection import (
    EMPTY_JSON_LIST,
    READ_FIRST,
    READ_KEY,
    READ_ROW,
    READ_ROWS,
    READ_VALUE,
    distinct_order,
    table_key,
)
from provisa.compiler.sql_types import CompilationContext, JoinMeta, TableMeta, key_list

#: The JSON:API page a read may ask for at most (api/jsonapi/pagination.py MAX_PAGE_SIZE).
JSONAPI_MAX_PAGE_SIZE = 1000

#: The MCP tool a SQL read is run by (api/mcp/server.py run_sql; api/mcp/chat.py _TOOLS).
MCP_RUN_SQL = "run_sql"


class NoEquivalent(ValueError):
    """The statement has no equivalent on a surface: ``clause`` is the part of it with none, always
    text the statement has (REQ-2377). None where nothing in it is to blame, as when it lacks
    something: ``reason`` is then a sentence saying so."""

    def __init__(self, clause: str | None, reason: str) -> None:
        super().__init__(reason if clause is None else f"{clause}: {reason}")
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


@dataclass(frozen=True)
class Related:
    """``cond`` of the one row reached along ``links``, each a field of the table before it; no
    ``cond`` where the condition is that there is such a row."""

    links: tuple["JoinedRead", ...]
    cond: "Condition | None"
    sql: str


Condition = Comparison | Junction | Related


@dataclass(frozen=True)
class Aggregate:
    """An aggregate field: ``func`` over ``column`` (physical; None for ``count``)."""

    func: str
    column: str | None
    sql: str


@dataclass(frozen=True)
class OrderKey:
    """An ORDER BY key: a column (``aggregate`` None), or an aggregate of a group-by. ``direction``
    is a GraphQL ``order_by`` value (asc, desc, asc_nulls_first, ...). A column of a joined table
    is ordered by through ``path``, the to-one relationship fields from the rows ordered to its
    table (``meta``)."""

    direction: str
    column: str | None
    aggregate: Aggregate | None
    sql: str
    path: tuple[str, ...] = ()
    meta: TableMeta | None = None


@dataclass(frozen=True)
class HavingTest:
    """A HAVING comparison of an aggregate with a literal."""

    aggregate: Aggregate
    op: str
    value: Any
    sql: str


@dataclass(frozen=True)
class AssumedJoin(JoinMeta):
    """A relationship no one registered, read as if it were (:func:`missing_relationships`).
    ``served`` is the field it would be: one reading its target's rows, as the target's root field
    does, with that field's arguments."""

    served: GraphQLField | None = None


@dataclass(frozen=True)
class JoinedRead:
    """A joined table's read: the field of the approved relationship it is joined along, nested
    under the table that relationship is a field of."""

    field: str
    meta: TableMeta
    #: The name the statement reads the table by, which tells two reads of one field apart.
    name: str
    to_many: bool
    #: Whether the parent's row is joined only with a related row: an inner join, or a LEFT join
    #: whose unmatched rows another clause drops. Within a table a LEFT join nests, it says which
    #: of that table's rows are matched.
    required: bool
    #: The join as written, to name a refusal by.
    sql: str
    columns: tuple[tuple[str, str | None], ...] = ()
    #: What the ON says of the related rows, beside the relationship's own columns.
    on: tuple[Condition, ...] = ()
    where: tuple[Condition, ...] = ()
    order: tuple[OrderKey, ...] = ()
    joins: tuple["JoinedRead", ...] = ()
    #: The name the field is answered under where it is not the relationship's.
    alias: str | None = None
    #: The field of a relationship that is only assumed, which the schema has none for.
    assumed: GraphQLField | None = None
    #: A list's page and its distinct_on (the target's physical columns), as its field's
    #: arguments: read from the statement Provisa writes for the field (:class:`_ShapedReader`).
    limit: int | None = None
    offset: int | None = None
    distinct_on: tuple[str, ...] = ()
    #: The names its fields are answered under, in the order the statement selects them; empty
    #: where its columns come before its joined tables.
    placed: tuple[str, ...] = ()

    @property
    def conditioned(self) -> bool:
        """Whether a WHERE says something of the related rows, or of those related to them."""
        return bool(self.where) or any(j.conditioned for j in self.joins)

    @property
    def filters(self) -> bool:
        """Whether the parent's rows are kept by the related rows."""
        return self.required or self.conditioned

    @property
    def matches_some(self) -> bool:
        """Whether a related row may be one the join does not match."""
        return bool(self.on) or any(j.required for j in self.joins)


@dataclass(frozen=True)
class SqlRead:
    """The read a statement states, over one table and the tables joined to it (``joins``)."""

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
    joins: tuple[JoinedRead, ...] = ()
    #: The text of the clauses held, to name a refusal by.
    where_sql: str = ""
    order_sql: str = ""
    group_by_sql: str = ""
    having_sql: str = ""
    extra: dict[str, str] = field(default_factory=dict)
    #: As :attr:`JoinedRead.placed`.
    placed: tuple[str, ...] = ()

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
    if isinstance(tree, exp.SetOperation):
        raise NoEquivalent(type(tree).__name__.upper(), "a set operation has no single root field")
    if not isinstance(tree, exp.Select):
        raise NoEquivalent(None, "Only a SELECT has an equivalent.")
    if tree.args.get("with_") is not None or tree.args.get("with") is not None:
        raise NoEquivalent("WITH", "a common table expression has no root field")
    if tree.args.get("laterals"):
        raise NoEquivalent(_text(tree.args["laterals"][0]), "LATERAL has no form")
    if tree.args.get("distinct") is not None:
        raise NoEquivalent("DISTINCT", "a root field reads every row")
    for clause in ("qualify", "windows", "prewhere", "connect", "match", "sample"):
        if tree.args.get(clause):
            word = "WINDOW" if clause == "windows" else clause.upper()
            raise NoEquivalent(word, "no root field has this clause")
    pivot = tree.find(exp.Pivot)
    if pivot is not None:  # REQ-2474
        word = "UNPIVOT" if pivot.args.get("unpivot") else "PIVOT"
        raise NoEquivalent(word, "no root field turns rows into columns, or columns into rows")
    window = tree.find(exp.Window)
    if window is not None:
        raise NoEquivalent(_text(window), "a window function has no form")
    for sub in tree.find_all(exp.Subquery, exp.Exists):
        if isinstance(sub, exp.Subquery) and isinstance(sub.this, (exp.Table, exp.Subquery)):
            continue  # a join within parentheses; a SELECT within them is found below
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


def _from_table(select: exp.Select) -> exp.Expr:
    from_ = select.args.get("from_")
    if from_ is None:
        raise NoEquivalent(None, "The statement reads no table, and a root field reads one.")
    return from_.this


def _served_table(table: exp.Expr, ctx: CompilationContext) -> TableMeta:
    """The table the role is served that ``table`` (a FROM or JOIN item) names, or refused."""
    if not isinstance(table, exp.Table) or not isinstance(table.this, exp.Identifier):
        raise NoEquivalent(_text(table), "only a registered table has a root field")
    schema, name = _ident(table.args.get("db")), _ident(table.this)
    if schema is None or name is None:
        raise NoEquivalent(_text(table), "a table is named by its domain and its name")
    meta = _tables_by_sql_name(ctx).get((schema, name))
    if meta is None:
        raise NoEquivalent(_text(table), "no root field serves this table to the role")
    return meta


def _columns_by_sql_name(ctx: CompilationContext, meta: TableMeta) -> dict[str, str]:
    """The table's physical columns by the name a statement gives each, as written and folded."""
    names = {
        sql_name: phys
        for (tid, phys), sql_name in ctx.physical_to_sql.items()
        if tid == meta.table_id
    }
    return {**{sql_name.lower(): phys for sql_name, phys in names.items()}, **names}


class _Reader:
    """Reads one SELECT's clauses against its one table."""

    #: Reads a relationship's condition, where the reader reads one (:class:`_ShapedTable`).
    related: Callable[[exp.Expr], Condition] | None = None

    def __init__(self, select: exp.Select, ctx: CompilationContext) -> None:
        self.select = select
        self.ctx = ctx
        self.table = _from_table(select)
        self.meta = _served_table(self.table, ctx)
        self.qualifiers = {
            _ident(self.table.this),
            *([_ident(self.table.args["alias"].this)] if self.table.alias else []),
        }
        self.sql_to_physical = _columns_by_sql_name(ctx, self.meta)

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
    if isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal) and node.this.is_string:
        # A typed value (the GraphQL compiler writes a timestamp's so): GraphQL states it as its
        # text, typed by the field's own type.
        return node.this.this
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


def _condition(node: exp.Expr, column, related=None) -> Condition:
    """``node`` (a WHERE condition) as a :class:`Condition`; ``column`` names a column, and
    ``related``, where given, reads a relationship's condition (:class:`_ShapedTable`)."""
    sql = _text(node)
    if isinstance(node, exp.Paren):
        return _condition(node.this, column, related)
    if related is not None and isinstance(node, exp.Coalesce):
        return related(node)
    if isinstance(node, (exp.And, exp.Or)):
        kind = "and" if isinstance(node, exp.And) else "or"
        parts: list[Condition] = []
        for side in (node.this, node.expression):
            part = _condition(side, column, related)
            if isinstance(part, Junction) and part.kind == kind:
                parts.extend(part.parts)
            else:
                parts.append(part)
        return Junction(kind, tuple(parts), sql)
    if isinstance(node, exp.Not):
        # NOT x IS NULL is x IS NOT NULL; NOT (...) is the negation written, a _not.
        if isinstance(node.this, exp.Is):
            return _is_null(node.this, column, negate=not node.this.args.get("negate"), sql=sql)
        return Junction("not", (_condition(node.this, column, related),), sql)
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
        subject, pattern = node.this, node.expression
        if op == "like" and isinstance(subject, exp.Lower) and isinstance(pattern, exp.Lower):
            # LOWER(column) LIKE LOWER(pattern): the case-blind match ilike is compiled to.
            op, subject, pattern = "ilike", subject.this, pattern.this
        return Comparison(column(subject), op, _literal(pattern), sql)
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
    """``sql``'s one statement, or :class:`NoEquivalent`. The values its provisa-params directive
    gives its placeholders (REQ-603: the directive a statement Provisa shows carries them) are
    read in their places; a placeholder it gives none is left, and refused where it is read."""
    text, values = extract_params_comment(sql)
    try:
        # REQ-913: client-statement the client's statement text, parsed once where it enters.
        trees = sqlglot.parse(text, read="postgres")
    except ParseError as exc:
        raise NoEquivalent(None, f"The statement does not parse: {exc}") from exc
    statements = [t for t in trees if t is not None]
    if len(statements) != 1:
        raise NoEquivalent(None, "One statement converts at a time.")
    statement = statements[0]
    for placeholder in list(statement.find_all(exp.Parameter)):
        number = placeholder.this
        if isinstance(number, exp.Literal) and not number.is_string:
            index = int(number.this) - 1
            if 0 <= index < len(values):
                placeholder.replace(exp.convert(values[index]))
    return statement


def qualify_tables(
    tree: exp.Expr, ctx: CompilationContext, path_map: Mapping[str, Mapping[str, Any]]
) -> None:
    """Each table ``tree`` names by its bare registered name -- as a metric's expansion writes
    them (compiler/metric_expand.py expand_metric_query) -- selected, in place, to its SQL name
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
    joined = _join_reader(select, ctx, path_map)
    if joined is not None:
        return joined.read()
    return _read_rows(select, _Reader(select, ctx), ctx, path_map)


def _join_reader(
    select: exp.Select, ctx: CompilationContext, path_map: Mapping[str, Mapping[str, Any]]
) -> "_JoinReader | None":
    """The reader of ``select``'s joined tables, None where it reads one table."""
    table = _from_table(select)
    if select.args.get("joins") or table.args.get("joins") or isinstance(table, exp.Subquery):
        return _JoinReader(select, ctx, path_map)
    return None


def _read_rows(
    select: exp.Select,
    reader: _Reader,
    ctx: CompilationContext,
    path_map: Mapping[str, Mapping[str, Any]],
) -> SqlRead:
    """The read ``select`` states over ``reader``'s one table."""
    meta = reader.meta
    path = path_map.get(meta.field_name)
    if path is None:
        raise NoEquivalent(_text(reader.table), "no root field serves this table to the role")

    columns: list[tuple[str, str | None]] = []
    aggregates: list[Aggregate] = []
    plain: list[str] = []
    said: dict[str, str] = {}  # a plain column -> its text in the statement
    for item in select.expressions:
        node, alias = (item.this, item.alias) if isinstance(item, exp.Alias) else (item, None)
        if isinstance(node, exp.Star):
            columns.extend((phys, None) for phys in _table_columns(ctx, meta))
            plain.extend(_table_columns(ctx, meta))
            continue
        if isinstance(node, exp.Column) and isinstance(node.this, exp.Star):
            columns.extend((phys, None) for phys in _table_columns(ctx, meta))
            plain.extend(_table_columns(ctx, meta))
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
        said[phys] = _text(node)

    group = select.args.get("group")
    group_by: list[str] = []
    if group is not None:
        for clause in ("grouping_sets", "cube", "rollup"):
            if group.args.get(clause):
                raise NoEquivalent(_text(group), f"{clause.upper()} has no form")
        group_by = [reader.column(g) for g in group.expressions]

    where = select.args.get("where")
    condition = _condition(where.this, reader.column, reader.related) if where is not None else None

    if aggregates or group_by:
        stray = [p for p in plain if p not in group_by]
        if stray:
            # A column a star reads is in the statement as the star.
            raise NoEquivalent(
                said.get(stray[0], "*"), "a column read beside aggregates must be grouped"
            )
        if any(p not in plain for p in group_by):
            assert group is not None  # what group_by is read from
            missing = next(g for g in group.expressions if reader.column(g) not in plain)
            raise NoEquivalent(_text(missing), "a group-by reads each grouped column; select it")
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
        table_name=str(path["path_name"]),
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
        group_by_sql=_text(group) if group is not None else "",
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
        raise NoEquivalent(_text(node), "only comparisons of aggregates, ANDed")
    left, right = node.this, node.expression
    agg = reader.aggregate(left)
    if agg is not None:
        return [HavingTest(agg, op, _literal(right), _text(node))]
    agg = reader.aggregate(right)
    if agg is not None:
        return [HavingTest(agg, _FLIPPED[op], _literal(left), _text(node))]
    raise NoEquivalent(_text(node), "compares no aggregate")


def _table_columns(ctx: CompilationContext, meta: TableMeta) -> list[str]:
    """The table's columns the role reads, physical, in their registered order."""
    return [phys for (tid, phys) in ctx.physical_to_gql if tid == meta.table_id]


# --- Joins ----------------------------------------------------------------------------------------

_NO_RELATIONSHIP = (
    "no approved relationship joins the tables on this condition (for a NATURAL join, every column "
    "both have); join them on the columns of one in ON or USING, or register one on these"
)
_UNMATCHED_ROW = (
    "a relationship to one row takes no condition on the related row, which this join reads as "
    "null where it does not meet one; state the condition in WHERE, or join the table alone"
)


@dataclass(frozen=True)
class _Of:
    """``cond``, a condition on the columns of the statement's table ``table`` alone."""

    table: int
    cond: Condition

    @property
    def sql(self) -> str:
        return self.cond.sql


@dataclass(frozen=True)
class _Spanning:
    """``parts``, conditions of several tables, joined by ``kind`` (and, or)."""

    kind: str
    parts: tuple["_Of | _Spanning", ...]
    sql: str

    def tables(self) -> set[int]:
        out: set[int] = set()
        for part in self.parts:
            out |= {part.table} if isinstance(part, _Of) else part.tables()
        return out


@dataclass
class _JoinedTable:
    """A table the statement reads beside others, and what its clauses say of it."""

    table: exp.Table
    meta: TableMeta
    name: str
    #: The physical column each name denotes.
    by_name: dict[str, str]
    #: The columns a USING merges into the other table's: unqualified, they are that table's.
    merged: set[str] = field(default_factory=set)
    columns: list[tuple[str, str | None]] = field(default_factory=list)
    #: The conditions a row of it meets to be joined, and those every row answered meets.
    on: list[Condition] = field(default_factory=list)
    where: list[Condition] = field(default_factory=list)
    order: list[OrderKey] = field(default_factory=list)
    #: The first of its columns selected or ordered by, as written; "" where none is.
    read_sql: str = ""

    def is_named(self, column: exp.Column) -> bool:
        """Whether ``column``'s qualifier is this table: its alias, which hides its name."""
        if _ident(column.args.get("table")) != self.name:
            return False
        db = column.args.get("db")
        return db is None or (not self.table.alias and _ident(db) == _ident(self.table.args["db"]))


@dataclass(frozen=True)
class _Join:
    """``left`` and ``right`` (tables of the statement, by position) joined on ``pairs`` of their
    physical columns. ``keeps`` is the one an outer join keeps every row of, None for an inner
    join; ``nulls`` the tables an outer join answers nulls of where nothing matches. ``via`` is
    the junction the two are joined through, None where they are joined directly; ``pairs`` is
    then empty."""

    left: int
    right: int
    pairs: frozenset[tuple[str, str]]
    keeps: int | None
    sql: str
    nulls: frozenset[int] = frozenset()
    via: int | None = None

    def other(self, table: int) -> int:
        return self.right if table == self.left else self.left

    def pairs_from(self, table: int) -> frozenset[tuple[str, str]]:
        """``pairs`` with ``table``'s column first."""
        return self.pairs if table == self.left else frozenset((b, a) for a, b in self.pairs)


def _decided(kind: str, parts: Sequence[bool | None]) -> bool | None:
    """SQL's AND or OR of ``parts``, each TRUE, FALSE or NULL."""
    decides = kind == "or"  # TRUE decides an OR, FALSE an AND
    if decides in parts:
        return decides
    return None if None in parts else not decides


def _of_no_row(cond: Condition) -> bool | None:
    """What ``cond`` is of a row that is null in every column: SQL's TRUE, FALSE or NULL."""
    if isinstance(cond, Comparison):
        return bool(cond.value) if cond.op == "is_null" else None
    assert isinstance(cond, Junction)  # a Related is written once the tables are nested
    parts = [_of_no_row(p) for p in cond.parts]
    if cond.kind == "not":
        return None if parts[0] is None else not parts[0]
    return _decided(cond.kind, parts)


def _can_be(said: _Of | _Spanning, nulls: set[int]) -> set[bool | None]:
    """What ``said`` can be of a row null in every column of the tables ``nulls``."""
    if isinstance(said, _Of):
        return {_of_no_row(said.cond)} if said.table in nulls else {True, False, None}
    first, *others = (_can_be(part, nulls) for part in said.parts)
    for other in others:
        first = {_decided(said.kind, (a, b)) for a in first for b in other}
    return first


def _bare(table: exp.Expr) -> str:
    """The text of a FROM or JOIN item, without the joins parsed onto it."""
    alone = table.copy()
    alone.set("joins", None)
    return _text(alone)


def _is_comma(join: exp.Join) -> bool:
    return not any(join.args.get(k) for k in ("on", "using", "kind", "side", "method"))


class _JoinReader:
    """Reads a SELECT whose tables are joined, as the read of one of them with the others nested
    along the approved relationships that join them.

    The joins, however they are spelled, are one tree: its nodes the tables, each edge
    (:class:`_Join`) the equalities of two tables' columns that ON, USING, NATURAL or, of an inner
    join, WHERE states. An outer join a later condition drops the unmatched rows of is an inner
    join (:meth:`_reject_nulls`)."""

    def __init__(
        self,
        select: exp.Select,
        ctx: CompilationContext,
        path_map: Mapping[str, Mapping[str, Any]],
    ) -> None:
        self.select = select
        self.ctx = ctx
        self.path_map = path_map
        self.tables: list[_JoinedTable] = []
        self.joins: list[_Join] = []
        self.spanning: list[_Spanning] = []
        #: Each inner join that names no columns the two sides are joined on: its text, its sides.
        self.unjoined: list[tuple[str, frozenset[int], frozenset[int]]] = []
        before: frozenset[int] = frozenset()
        comma = ""
        item = self._item(_from_table(select))
        for join in select.args.get("joins") or []:
            if not _is_comma(join):
                item = self._join(item, join)
                continue
            # Each item of a comma list is joined whole: its ON names its own tables alone.
            if before:
                self.unjoined.append((comma, before, item))
            before, comma, item = before | item, _text(join), self._item(join.this)
        if before:
            self.unjoined.append((comma, before, item))
        self._read_where()
        self._check_tree()

    # The tables and the joins between them.

    def _item(self, node: exp.Expr) -> frozenset[int]:
        """Reads a FROM or JOIN item, a table or a join within parentheses; answers its tables."""
        if isinstance(node, exp.Subquery):
            if node.args.get("alias") is not None:
                raise NoEquivalent(
                    _bare(node), "a join under an alias has no form; name its tables instead"
                )
            tables = self._item(node.this)
        else:
            tables = frozenset({self._add_table(node)})
        for join in node.args.get("joins") or []:
            tables = self._join(tables, join)
        return tables

    def _add_table(self, table: exp.Expr) -> int:
        meta = _served_table(table, self.ctx)
        assert isinstance(table, exp.Table)  # _served_table refuses any other item
        name = _ident(table.args["alias"].this) if table.alias else _ident(table.this)
        assert name is not None
        if any(t.name == name for t in self.tables):
            raise NoEquivalent(_bare(table), f"another table of the statement is named {name}")
        self.tables.append(_JoinedTable(table, meta, name, _columns_by_sql_name(self.ctx, meta)))
        return len(self.tables) - 1

    def _join(self, left: frozenset[int], join: exp.Join) -> frozenset[int]:
        """Joins the tables ``left`` with ``join``'s; answers them all."""
        sql = _text(join)
        side, kind = (join.side or "").upper(), (join.kind or "").upper()
        method = (join.args.get("method") or "").upper()
        if side == "FULL":
            raise NoEquivalent(
                sql,
                "keeps the unmatched rows of both sides, and a root field reads one table's rows; "
                "use a LEFT JOIN from the table whose rows are all wanted",
            )
        if kind not in ("", "INNER", "OUTER", "CROSS") or method not in ("", "NATURAL"):
            raise NoEquivalent(sql, "only an inner, a LEFT or a RIGHT join has a form")
        right = self._item(join.this)
        both = left | right
        #: (left table, right table) -> the pairs of their columns the join equates.
        pairs: dict[tuple[int, int], set[tuple[str, str]]] = {}
        for name in self._shared(left, right) if method else join.args.get("using") or []:
            named = exp.column(name.copy())
            (a, a_col), (b, b_col) = self._column(named, left), self._column(named, right)
            pairs.setdefault((a, b), set()).add((a_col, b_col))
            dropped, column = (a, a_col) if side == "RIGHT" else (b, b_col)
            self.tables[dropped].merged.add(column)
        within: list[tuple[exp.Expr, int, str, int, str]] = []
        said: list[_Of | _Spanning] = []
        for cond in _anded(join.args.get("on")):
            pair = self._column_pair(cond, both)
            if pair is None:
                said.extend(self._said(cond, both))
                continue
            a, a_col, b, b_col = pair
            if a in left and b in right:
                pairs.setdefault((a, b), set()).add((a_col, b_col))
            elif a in right and b in left:
                pairs.setdefault((b, a), set()).add((b_col, a_col))
            else:
                within.append((cond, a, a_col, b, b_col))
        if side:
            if within:
                raise NoEquivalent(
                    _text(within[0][0]),
                    f"a {side} join's ON joins its two sides; join the tables of one in its own ON",
                )
            if len(pairs) != 1:
                raise NoEquivalent(sql, _NO_RELATIONSHIP)
            (((a, b), columns),) = pairs.items()
            keeps, matched = (a, b) if side == "LEFT" else (b, a)
            nulls = right if side == "LEFT" else left
            self._match(said, matched, nulls, side)
            self.joins.append(_Join(a, b, frozenset(columns), keeps, sql, nulls))
            return both
        for (a, b), columns in pairs.items():
            self._equate(a, b, columns, sql, both)
        for cond, a, a_col, b, b_col in within:
            self._equate(a, b, {(a_col, b_col)}, _text(cond), both)
        if not pairs:
            self.unjoined.append((sql, left, right))
        for each in said:
            self._reject_nulls(each, both)
            if isinstance(each, _Spanning):
                self.spanning.append(each)
            elif self._nullable(each.table, both):
                self.tables[each.table].where.append(each.cond)
            else:
                self.tables[each.table].on.append(each.cond)
        return both

    def _shared(self, left: frozenset[int], right: frozenset[int]) -> list[exp.Identifier]:
        """The column names a NATURAL join joins its sides on: each that both have."""

        def names(tables: frozenset[int]) -> set[str]:
            ids = {self.tables[i].meta.table_id for i in tables}
            return {
                sql_name for (tid, _), sql_name in self.ctx.physical_to_sql.items() if tid in ids
            }

        return [exp.to_identifier(n, quoted=True) for n in sorted(names(left) & names(right))]

    def _match(
        self, said: list[_Of | _Spanning], matched: int, nulls: frozenset[int], side: str
    ) -> None:
        """States ``said``, an outer join's ON beside the columns it joins on, of the rows of
        ``nulls`` it matches; ``matched`` is the one of those tables it is joined to."""
        for each in said:
            if isinstance(each, _Spanning) or each.table not in nulls:
                raise NoEquivalent(
                    each.sql,
                    f"a {side} join keeps the row it is said of, with no related row; state it "
                    "in WHERE to keep only the rows that meet it",
                )
            self._reject_nulls(each, nulls)
        self._joined_on({matched}, nulls)
        for each in said:
            assert isinstance(each, _Of)
            if self._nullable(each.table, nulls):
                raise NoEquivalent(each.sql, "is met with no related row; join its table with JOIN")
            self.tables[each.table].on.append(each.cond)
        filtered = [c.sql for i in sorted(nulls) for c in self.tables[i].where]
        filtered += [s.sql for s in self.spanning if s.tables() <= nulls]
        if filtered:
            raise NoEquivalent(
                filtered[0],
                f"filters joined rows a {side} join is then made with; state it in WHERE",
            )

    def _equate(
        self, a: int, b: int, columns: set[tuple[str, str]], sql: str, among: frozenset[int]
    ) -> None:
        """Joins ``a`` and ``b``, of the tables ``among`` already read together, on ``columns``."""
        self._joined_on({a, b}, among)
        for at, join in enumerate(self.joins):
            if {join.left, join.right} == {a, b}:
                more = columns if join.left == a else {(y, x) for x, y in columns}
                if not more <= join.pairs:
                    self.joins[at] = replace(join, pairs=join.pairs | more, sql=sql)
                return
        self.joins.append(_Join(a, b, frozenset(columns), None, sql))

    # Which outer joins the statement's conditions leave outer.

    def _outer(self, among: frozenset[int]) -> list[tuple[int, set[int]]]:
        """Each outer join (by position) of the tables ``among``, and every table that is null
        where it matches nothing: its own, and those joined to them by an outer join."""
        outer = [
            (at, join)
            for at, join in enumerate(self.joins)
            if join.keeps is not None and join.left in among and join.right in among
        ]
        out: list[tuple[int, set[int]]] = []
        for at, join in outer:
            nulls = set(join.nulls)
            more = True
            while more:
                more = False
                for _, other in outer:
                    if other.keeps in nulls and not other.nulls <= nulls:
                        nulls |= other.nulls
                        more = True
            out.append((at, nulls))
        return out

    def _nullable(self, table: int, among: frozenset[int]) -> bool:
        return any(table in nulls for _, nulls in self._outer(among))

    def _joined_on(self, tables: set[int], among: frozenset[int]) -> None:
        """The rows of ``among`` are joined on columns of ``tables``: a null joins nothing, so an
        outer join that answers one there answers no row by it, and is an inner join."""
        for at, nulls in self._outer(among):
            if nulls & tables:
                self.joins[at] = replace(self.joins[at], keeps=None, nulls=frozenset())

    def _reject_nulls(self, said: _Of | _Spanning, among: frozenset[int]) -> None:
        """The rows of ``among`` are kept by ``said``: an outer join whose unmatched rows never
        meet it is an inner join."""
        for at, nulls in self._outer(among):
            if True not in _can_be(said, nulls):
                self.joins[at] = replace(self.joins[at], keeps=None, nulls=frozenset())

    def _read_where(self) -> None:
        where = self.select.args.get("where")
        every = frozenset(range(len(self.tables)))
        for cond in _anded(where.this) if where is not None else []:
            pair = self._column_pair(cond, every)
            if pair is not None:
                a, a_col, b, b_col = pair
                self._equate(a, b, {(a_col, b_col)}, _text(cond), every)
                continue
            for each in self._said(cond, every):
                self._reject_nulls(each, every)
                if isinstance(each, _Spanning):
                    self.spanning.append(each)
                else:
                    self.tables[each.table].where.append(each.cond)

    def _check_tree(self) -> None:
        """Refuses tables no condition joins, and tables joined in a ring."""
        group = list(range(len(self.tables)))
        ring: _Join | None = None
        for join in self.joins:
            a, b = group[join.left], group[join.right]
            if a == b:
                ring = ring or join
            group = [a if g == b else g for g in group]
        for sql, left, right in self.unjoined:
            if not {group[i] for i in left} & {group[i] for i in right}:
                raise NoEquivalent(
                    sql,
                    "pairs every row of the tables, which no approved relationship does; join "
                    "them in ON or WHERE on the columns of one",
                )
        if ring is not None:
            raise NoEquivalent(
                ring.sql,
                "joins tables the other joins join already, and each table is nested under one "
                "other; leave out the condition the others imply",
            )

    # The columns and the conditions of each table.

    def _column(self, node: exp.Expr, among: frozenset[int] | None = None) -> tuple[int, str]:
        """The table (one of ``among``, or any) ``node`` names a column of, and the physical
        column; or refused."""
        if not isinstance(node, exp.Column) or not isinstance(node.this, exp.Identifier):
            raise NoEquivalent(_text(node), "only a column of a table has a field")
        name = _ident(node.this) or ""
        tables = [(i, t) for i, t in enumerate(self.tables) if among is None or i in among]
        if node.args.get("table") is not None:
            for i, table in tables:
                if table.is_named(node):
                    if name not in table.by_name:
                        raise NoEquivalent(_text(node), "is not a column the role reads")
                    return i, table.by_name[name]
            raise NoEquivalent(_text(node), "names no column of the statement's tables")
        found = [
            (i, t.by_name[name])
            for i, t in tables
            if name in t.by_name and t.by_name[name] not in t.merged
        ]
        if not found:
            raise NoEquivalent(_text(node), "is not a column the role reads")
        if len(found) > 1:
            raise NoEquivalent(_text(node), "is a column of more than one of the tables")
        return found[0]

    def _column_pair(
        self, cond: exp.Expr, among: frozenset[int]
    ) -> tuple[int, str, int, str] | None:
        """``cond`` as an equality of the columns of two tables: each and its column. None for any
        other."""
        if not isinstance(cond, exp.EQ):
            return None
        sides = [_cast_column(side.unnest()) for side in (cond.this, cond.expression)]
        if not all(isinstance(side, exp.Column) for side in sides):
            return None
        (a, a_col), (b, b_col) = (self._column(side, among) for side in sides)
        return None if a == b else (a, a_col, b, b_col)

    def _said(self, cond: exp.Expr, among: frozenset[int]) -> list[_Of | _Spanning]:
        """``cond`` as conditions ANDed, each of one table where it can be."""
        said = self._tree(cond, among, negated=False)
        if isinstance(said, _Spanning) and said.kind == "and":
            return list(said.parts)
        return [said]

    def _tree(self, cond: exp.Expr, among: frozenset[int], *, negated: bool) -> _Of | _Spanning:
        """``cond``, or its negation, as its largest parts that are each of one table. A NOT is
        said of each part, not of their AND or OR: a related row that does not meet a condition is
        not the absence of one that does."""
        of = {self._column(c, among)[0] for c in cond.find_all(exp.Column)}
        whole = exp.Not(this=exp.Paren(this=cond.copy())) if negated else cond
        if len(of) < 2:
            table = of.pop() if of else min(among)
            return _Of(table, _condition(whole, lambda node: self._column(node, among)[1]))
        if isinstance(cond, exp.Paren):
            return self._tree(cond.this, among, negated=negated)
        if isinstance(cond, exp.Not):
            return self._tree(cond.this, among, negated=not negated)
        if isinstance(cond, (exp.And, exp.Or)):
            kind = "and" if isinstance(cond, exp.And) is not negated else "or"
            parts: list[_Of | _Spanning] = []
            for side in (cond.this, cond.expression):
                part = self._tree(side, among, negated=negated)
                same = isinstance(part, _Spanning) and part.kind == kind
                parts.extend(part.parts if isinstance(part, _Spanning) and same else (part,))
            return _Spanning(kind, tuple(parts), _text(whole))
        raise NoEquivalent(
            _text(cond),
            "compares columns of two tables; a where compares a column with a literal value",
        )

    def _read_columns(self) -> dict[str, tuple[int, str]]:
        """Each column selected, added to its table; answers what each name the statement gives
        one denotes, as a bare ORDER BY key reads it. A name given to two denotes neither."""
        given: dict[str, set[tuple[int, str]]] = {}
        for item in self.select.expressions:
            node, alias = (item.this, item.alias) if isinstance(item, exp.Alias) else (item, "")
            if isinstance(node, exp.Star):
                for table in self.tables:
                    self._add_star(table, table.merged, node)
                continue
            if isinstance(node, exp.Column) and isinstance(node.this, exp.Star):
                named = [t for t in self.tables if t.is_named(node)]
                if not named:
                    raise NoEquivalent(_text(node), "names no table of the statement")
                self._add_star(named[0], set(), node)
                continue
            i, phys = self._column(node)
            self.tables[i].columns.append((phys, alias or None))
            self.tables[i].read_sql = self.tables[i].read_sql or _text(node)
            name = _ident(item.args["alias"] if alias else node.this)
            given.setdefault(name or "", set()).add((i, phys))
        return {name: next(iter(of)) for name, of in given.items() if len(of) == 1}

    def _add_star(self, table: _JoinedTable, without: set[str], star: exp.Expr) -> None:
        table.columns.extend(
            (phys, None) for phys in _table_columns(self.ctx, table.meta) if phys not in without
        )
        table.read_sql = table.read_sql or _text(star)

    def _read_order(self, selected: dict[str, tuple[int, str]]) -> list[tuple[int, OrderKey]]:
        """The ORDER BY keys, each with the table its column is of."""
        order = self.select.args.get("order")
        keys: list[tuple[int, OrderKey]] = []
        for ordered in order.expressions if order is not None else []:
            key = ordered.this
            if isinstance(key, exp.Literal):
                raise NoEquivalent(_text(ordered), "a key is named by its column, not its position")
            bare = isinstance(key, exp.Column) and key.args.get("table") is None
            named = selected.get(_ident(key.this) or "") if bare else None
            i, phys = named if named is not None else self._column(key)
            table = self.tables[i]
            table.read_sql = table.read_sql or _text(ordered)
            keys.append(
                (i, OrderKey(_direction(ordered), phys, None, _text(ordered), (), table.meta))
            )
        return keys

    # The read.

    def read(self) -> SqlRead:
        """The statement's read, rooted at its FROM table, or where that has no form at the first
        of the tables joined to it that has one; refused as the FROM table's is where none has."""
        select = self.select
        grouped = select.args.get("group") or select.args.get("having")
        aggregate = select.find(exp.AggFunc) or grouped
        if aggregate is not None:
            return self._read_aggregate(aggregate)
        order = self._read_order(self._read_columns())
        for i, key in order:
            self.tables[i].order.append(key)
        roots = self.roots()
        refused: NoEquivalent | None = None
        for joins in self._ways():
            refused = None  # joined through its junctions, it is refused as that way is
            for root in sorted(roots - {join.via for join in joins}):
                try:
                    return _Nesting(self, joins, order).rooted_at(root)
                except NoEquivalent as exc:
                    refused = refused or exc
        assert refused is not None  # a statement has a way and a root
        raise self._junction_refusal() or refused

    def roots(self) -> frozenset[int]:
        """The tables a read may be rooted at: an outer join answers rows with no row of the
        others."""
        every = frozenset(range(len(self.tables)))
        return every - {table for _, nulls in self._outer(every) for table in nulls}

    def unrelated(self, root: int) -> list[tuple[int, _Join]]:
        """The joins as written that no approved relationship is, read from ``root``: each with
        the table of it nearer the root, which the relationship would be a field of."""
        out: list[tuple[int, _Join]] = []
        reached, waiting = {root}, [root]
        while waiting:
            table = waiting.pop(0)
            for join in self.joins:
                if table not in (join.left, join.right) or join.other(table) in reached:
                    continue
                if next(self.relationships(table, join), None) is None:
                    out.append((table, join))
                reached.add(join.other(table))
                waiting.append(join.other(table))
        return out

    def _read_aggregate(self, clause: exp.Expr) -> SqlRead:
        """The read of an aggregate or a GROUP BY over joined rows: that of the one table it reads,
        where the joins neither drop nor repeat a row of it. An aggregate root field aggregates one
        table's rows, and its ``where`` keeps none by a related row."""
        over = "an aggregate over joined rows has no root field"
        for join in self.joins:
            if join.keeps is None:
                raise NoEquivalent(
                    _text(clause),
                    f"{over}: {join.sql.strip()} keeps the rows with a related row, and an "
                    "aggregate field's where takes no relationship; aggregate a registered view "
                    "of the join",
                )
        nulls = {join.other(join.keeps) for join in self.joins if join.keeps is not None}
        (root,) = set(range(len(self.tables))) - nulls  # a tree of outer joins keeps one table
        nesting = _Nesting(self, self.joins, [])
        nesting.place(root)
        counts = any(
            not isinstance(a, (exp.Min, exp.Max)) for a in self.select.find_all(exp.AggFunc)
        )
        for above in nesting.above.values():
            if counts and above.meta.cardinality == "one-to-many":
                raise NoEquivalent(
                    _text(clause),
                    f"{over}: {above.join.sql.strip()} repeats a row for each related row; "
                    "aggregate a registered view of the join",
                )
        reader = _KeptReader(self, root)
        return _read_rows(self.select, reader, self.ctx, self.path_map)

    def _ways(self) -> Iterator[list[_Join]]:
        """The joins as written; then, where a table is only a junction between two others
        (REQ-1586), with those two joined through it."""
        yield self.joins
        joins = list(self.joins)
        for i, table in enumerate(self.tables):
            through = self._through(joins, i)
            if through is None or table.read_sql:
                continue
            joins = [j for j in joins if i not in (j.left, j.right)] + [through]
        if len(joins) != len(self.joins):
            yield joins

    def _through(self, joins: list[_Join], i: int, *, beside: bool = False) -> _Join | None:
        """The join of the two tables the table ``i`` is a junction between, where an approved
        relationship is it (``beside``: as :meth:`_joins_as`) and it answers the rows of the two
        joins; None where it is not."""
        legs = [j for j in joins if i in (j.left, j.right)]
        if len(legs) != 2 or any(j.via is not None for j in legs):
            return None
        a, b = (j.other(i) for j in legs)
        kept = [j.keeps for j in legs if j.keeps is not None]
        if i in kept or len(kept) > 1 or (kept and self.tables[i].where):
            return None
        sql = " ".join(j.sql for j in legs)
        through = _Join(a, b, frozenset(), kept[0] if kept else None, sql, via=i)
        approved = any(
            any(True for _ in self.relationships(end, through, beside=beside)) for end in (a, b)
        )
        return through if approved else None

    def _beside_type(self, through: _Join) -> list[Condition]:
        """The conditions on the junction beside the one that names the relationship's type."""
        assert through.via is not None
        junction = self.tables[through.via]
        for end in (through.left, through.right):
            for _, meta in self.relationships(end, through, beside=True):
                assert meta.via is not None  # _joins_as: a join through a junction is one's
                typed = (meta.via.type_column, "eq", meta.via.type_value)
                return [
                    c
                    for c in (*junction.on, *junction.where)
                    if not isinstance(c, Comparison) or (c.column, c.op, c.value) != typed
                ]
        raise AssertionError("the join is an approved relationship")

    def _junction_refusal(self) -> NoEquivalent | None:
        """Why two joins through a junction are not the relationship through it; None where the
        statement has none."""
        for i, table in enumerate(self.tables):
            legs = [j for j in self.joins if i in (j.left, j.right)]
            inner = [replace(j, keeps=None, nulls=frozenset()) for j in legs]
            through = self._through(inner, i, beside=True)
            if through is None or all(self._related_directly(j) for j in legs):
                continue
            beside = self._beside_type(through)
            own = table.read_sql or (beside[0].sql if beside else "")
            if own:
                return NoEquivalent(
                    own,
                    f"{table.name} is the junction of a relationship, whose field reads no column "
                    "of it; register the relationships to and from the junction table itself",
                )
            beyond = next((j for j in legs if j.keeps == i), None)
            if beyond is not None:
                return NoEquivalent(
                    beyond.sql,
                    f"keeps a row of {table.name} with no row beyond it, which the relationship "
                    "through it does not read; join the junction to that table first, and RIGHT JOIN the "
                    "table whose rows are all wanted",
                )
        return None

    def _related_directly(self, join: _Join) -> bool:
        return any(any(True for _ in self.relationships(t, join)) for t in (join.left, join.right))

    def relationships(
        self, table: int, join: _Join, *, beside: bool = False
    ) -> Iterator[tuple[str, JoinMeta]]:
        """The approved relationships that are ``join``, each a field of ``table``; ``beside`` as
        :meth:`_joins_as`."""
        source, target = self.tables[table].meta, self.tables[join.other(table)].meta
        for (type_name, name), meta in self.ctx.joins.items():
            if (
                type_name == source.type_name
                and meta.registered
                and meta.target.table_id == target.table_id
                and self._joins_as(table, join, meta, beside=beside)
            ):
                yield name, meta

    def _joins_as(self, table: int, join: _Join, meta: JoinMeta, *, beside: bool) -> bool:
        """Whether the relationship ``meta``, of ``table``, joins on what ``join`` does. One
        computed from its columns (a key within a JSON column) is no equality of them. One through
        a junction reads the rows of its type, so the statement says that of the junction and,
        but for ``beside`` (to name a refusal by), nothing more."""
        if meta.source_json_key or meta.source_expr is not None or meta.target_expr is not None:
            return False
        sources, targets = key_list(meta.source_column), key_list(meta.target_column)
        via = meta.via
        if join.via is None or via is None:
            return (
                join.via is None
                and via is None
                and join.pairs_from(table) == set(zip(sources, targets, strict=True))
            )
        junction = self.tables[join.via]
        legs = {
            leg.other(join.via): leg.pairs_from(leg.other(join.via))
            for leg in self.joins
            if join.via in (leg.left, leg.right)
        }
        held = [
            (c.column, c.op, c.value) if isinstance(c, Comparison) else None
            for c in (*junction.on, *junction.where)
        ]
        typed = [(via.type_column, "eq", via.type_value)] if via.type_column else []
        return (
            via.table.table_id == junction.meta.table_id
            and legs[table] == set(zip(sources, via.source_columns, strict=True))
            and legs[join.other(table)] == set(zip(targets, via.target_columns, strict=True))
            and (all(t in held for t in typed) if beside else held == typed)
        )


class _KeptReader(_Reader):
    """Reads an aggregate's clauses against the one table of joined ones it aggregates."""

    def __init__(self, joined: _JoinReader, root: int) -> None:
        self.joined = joined
        self.root = root
        self.table = joined.tables[root].table
        self.meta = joined.tables[root].meta

    def column(self, node: exp.Expr) -> str:
        table, phys = self.joined._column(node)
        if table != self.root:
            raise NoEquivalent(
                _text(node),
                f"an aggregate over joined rows reads the columns of {self.joined.tables[self.root].name} "
                "alone; aggregate a registered view of the join",
            )
        return phys


@dataclass(frozen=True)
class _Above:
    """What a nested table is nested by: its parent, the parent's field, and the join it is."""

    parent: int
    field: str
    meta: JoinMeta
    join: _Join

    @property
    def to_many(self) -> bool:
        return self.meta.cardinality == "one-to-many"

    @property
    def required(self) -> bool:
        return self.join.keeps is None


class _Nesting:
    """The read of one way the statement's tables are joined, with one of them the root."""

    def __init__(
        self, reader: _JoinReader, joins: list[_Join], order: list[tuple[int, OrderKey]]
    ) -> None:
        self.reader = reader
        self.joins = joins
        self.order = order
        #: Each nested table's parent and the relationship it is reached by.
        self.above: dict[int, _Above] = {}

    def rooted_at(self, root: int) -> SqlRead:
        select, table = self.reader.select, self.reader.tables[root]
        path = self.reader.path_map.get(table.meta.field_name)
        if path is None:
            raise NoEquivalent(_text(table.table), "no root field serves this table to the role")
        self.place(root)
        keys = self._placed_order()
        spanning = self._placed_conditions()
        limit = _int_literal(select.args.get("limit"), "LIMIT")
        offset = _int_literal(select.args.get("offset"), "OFFSET")
        if any(above.to_many for above in self.above.values()):
            counts = (
                "counts the joined rows; a root field's counts the rows of its table. Read the "
                "many side as the root: an inner join along a relationship registered from it"
            )
            if limit is not None:
                raise NoEquivalent(f"LIMIT {limit}", counts)
            if offset:
                raise NoEquivalent(f"OFFSET {offset}", counts)
        order_node = select.args.get("order")
        where_node = select.args.get("where")
        where: Condition | None = None
        said = (*table.on, *table.where, *spanning.get(root, ()))
        if said:
            # An inner join's ON states a condition of the root's with no WHERE.
            sql = _text(where_node.this) if where_node is not None else self.joins[0].sql
            where = said[0] if len(said) == 1 else Junction("and", said, sql)
        return SqlRead(
            meta=table.meta,
            domain_id=str(path["domain_id"]),
            table_name=str(path["path_name"]),
            columns=tuple(table.columns),
            where=where,
            order=tuple(keys.get(root, ())),
            limit=limit,
            offset=offset,
            joins=self._nested(root, keys, spanning),
            where_sql=_text(where_node) if where_node is not None else "",
            order_sql=_text(order_node) if order_node is not None else "",
        )

    def place(self, table: int, reached_by: _Join | None = None) -> None:
        """Finds the relationship each table joined to ``table`` is nested under it by."""
        for join in self.joins:
            if join is reached_by or table not in (join.left, join.right):
                continue
            child = join.other(table)
            assert join.keeps != child  # an outer join's own rows are nested under no other's
            found = next(self.reader.relationships(table, join), None)
            if found is None:
                if next(self.reader.relationships(child, join), None) is None:
                    raise NoEquivalent(join.sql, _NO_RELATIONSHIP)
                of, here = self.reader.tables[child], self.reader.tables[table]
                raise NoEquivalent(
                    join.sql,
                    f"the approved relationship is a field of {of.name} only; register the "
                    f"inverse relationship, from {_bare(here.table)}",
                )
            self.above[child] = _Above(table, *found, join)
            self.place(child, join)

    def _top(self, table: int) -> tuple[int, list[int]]:
        """The table whose rows ``table``'s is one of each: the root, or a list; and the tables
        from it (left out) to ``table``."""
        path: list[int] = []
        while table in self.above and not self.above[table].to_many:
            path.insert(0, table)
            table = self.above[table].parent
        return table, path

    def _below(self, table: int) -> list[int]:
        return [child for child, above in self.above.items() if above.parent == table]

    def _placed_order(self) -> dict[int, list[OrderKey]]:
        """Each ORDER BY key on the rows it orders: its table's, or where that is one row of
        another's, that other's. A list's rows are ordered within their parent's, so a key of the
        parent's after one of theirs has no form."""
        placed: dict[int, list[OrderKey]] = {}
        for table, key in self.order:
            at, path = self._top(table)
            for step in path:
                matched = self.reader.tables[step].on or any(
                    self.above[child].required for child in self._below(step)
                )
                if matched and not self.above[step].required:
                    raise NoEquivalent(key.sql, _UNMATCHED_ROW)
            if any(at in self._ancestors(listed) for listed in placed):
                raise NoEquivalent(
                    key.sql,
                    "orders the rows a list is nested in after the list's own; order by the "
                    "parent's columns first",
                )
            fields = tuple(self.above[step].field for step in path)
            placed.setdefault(at, []).append(replace(key, path=fields))
        return placed

    def _ancestors(self, table: int) -> list[int]:
        out: list[int] = []
        while table in self.above:
            table = self.above[table].parent
            out.append(table)
        return out

    def _placed_conditions(self) -> dict[int, list[Condition]]:
        """Each condition of several tables on the rows it filters: those each of its tables is
        one row of."""
        placed: dict[int, list[Condition]] = {}
        for said in self.reader.spanning:
            tops = {self._top(table)[0] for table in said.tables()}
            if len(tops) > 1:
                raise NoEquivalent(
                    said.sql,
                    "reads the rows of a list beside those it is nested in, and a where is of one "
                    "table's rows and the one row each is related to; state a condition for each "
                    "table, or register the inverse relationship to read the many side as the root",
                )
            placed.setdefault(tops.pop(), []).append(self._related(said))
        return placed

    def _related(self, said: _Of | _Spanning) -> Condition:
        """``said`` as a condition of the rows its tables are each one row of."""
        if isinstance(said, _Spanning):
            return Junction(said.kind, tuple(self._related(p) for p in said.parts), said.sql)
        _, path = self._top(said.table)
        if not path:
            return said.cond
        links = tuple(self._matched(step) for step in path)
        met = Related(links, said.cond, said.sql)
        outer = any(not self.above[step].required for step in path)
        if not outer or _of_no_row(said.cond) is not True:
            return met
        # The row is kept with no related row too, as its columns are then null.
        unmatched = Junction("not", (Related(links, None, said.sql),), said.sql)
        return Junction("or", (unmatched, met), said.sql)

    def _matched(self, table: int) -> JoinedRead:
        """``table``'s rows its parent's are joined with, whatever is read or filtered of them."""
        above = self.above[table]
        return JoinedRead(
            field=above.field,
            meta=above.meta.target,
            name=self.reader.tables[table].name,
            to_many=above.to_many,
            required=True,
            sql=above.join.sql,
            assumed=above.meta.served if isinstance(above.meta, AssumedJoin) else None,
            on=tuple(self.reader.tables[table].on),
            joins=tuple(self._matched(c) for c in self._below(table) if self.above[c].required),
        )

    def _nested(
        self, table: int, keys: dict[int, list[OrderKey]], spanning: dict[int, list[Condition]]
    ) -> tuple[JoinedRead, ...]:
        return tuple(
            replace(
                self._matched(child),
                required=self.above[child].required,
                columns=tuple(self.reader.tables[child].columns),
                where=(*self.reader.tables[child].where, *spanning.get(child, ())),
                order=tuple(keys.get(child, ())),
                joins=self._nested(child, keys, spanning),
            )
            for child in self._below(table)
        )


# --- Provisa's own GraphQL-shape SQL --------------------------------------------------------------
#
# REQ-2377 (amended 2026-12-26): every statement Provisa writes from a GraphQL query converts back
# to that query. The GraphQL compiler reads a relationship field as one grouped read of its target,
# joined back on its keys (compiler/sql_selection.py grouped_read): ``_key0``.. and the field's
# JSON ``_value``; a to-one, or a list with a page, order or distinct_on, numbers each key's rows
# (``_row``, ``_first``) in a derived table (``_rows``) and keeps the head of them; a list is its
# rows' JSON array, ``[]`` where it has none. Those reads are read here as the nested fields they
# were written from, their arguments as the fields' arguments. The query read is the statement's
# only where it compiles to the statement itself; any other statement -- one edited away from the
# shape, or one written by hand -- is read clause by clause, and refused by name as before.


class _NotShaped(Exception):
    """The statement is not one the GraphQL compiler writes."""


def _shaped(held: bool) -> None:
    if not held:
        raise _NotShaped


def _named_column(node: Any, name: str, table: str | None = None) -> bool:  # object-ok: a node
    """Whether ``node`` is the column ``name`` (of ``table``, where given)."""
    if not isinstance(node, exp.Column) or _ident(node.this) != name:
        return False
    return table is None or _ident(node.args.get("table")) == table


def _read_value(value: exp.Expr) -> tuple[str, bool] | None:
    """The grouped read ``value`` is the field of -- the read's alias -- and whether the field is a
    list (its read is answered ``[]`` for no rows); None where ``value`` is no such field."""
    to_many = False
    if isinstance(value, exp.Coalesce):
        if [e.sql(dialect="postgres") for e in value.expressions] != [EMPTY_JSON_LIST]:
            return None
        value, to_many = value.this, True
    if not _named_column(value, READ_VALUE):
        return None
    read = _ident(value.args.get("table"))
    return (read, to_many) if read is not None else None


def _alias_name(node: exp.Expr) -> str:
    alias = node.args.get("alias")
    name = _ident(alias.this) if isinstance(alias, exp.TableAlias) else None
    _shaped(name is not None)
    assert name is not None
    return name


def _key_columns(select: exp.Select, count: int, *, written: bool) -> list[exp.Expr]:
    """The first ``count`` items of ``select``: the read's key columns ``_key0``.., each the
    target's column it is ``written`` as, or the key the rows beneath it answer."""
    items = select.expressions[:count]
    _shaped(len(items) == count)
    held: list[exp.Expr] = []
    for index, item in enumerate(items):
        name = f"{READ_KEY}{index}"
        if written:
            _shaped(isinstance(item, exp.Alias) and item.alias == name)
            held.append(item.this)
        else:
            _shaped(_named_column(item, name))
    return held


class _ShapedTable(_Reader):
    """Reads one table's clauses as the GraphQL compiler writes them: a relationship's condition
    is ``COALESCE(key IN (SELECT the target's key FROM target WHERE key IS NOT NULL AND ...),
    FALSE)`` (compiler/sql_where.py RelationshipConditions)."""

    def __init__(self, select: exp.Select, ctx: CompilationContext) -> None:
        super().__init__(select, ctx)
        self.related = self._related

    def _related(self, node: exp.Expr) -> Condition:
        _shaped(isinstance(node, exp.Coalesce) and len(node.expressions) == 1)
        _shaped(isinstance(node.expressions[0], exp.Boolean) and not node.expressions[0].this)
        test = node.this
        _shaped(isinstance(test, exp.In) and test.args.get("query") is not None)
        query = test.args["query"]
        inner = query.this if isinstance(query, exp.Subquery) else query
        _shaped(isinstance(inner, exp.Select) and len(inner.expressions) == 1)
        key = inner.expressions[0]
        target_table = _from_table(inner)
        _shaped(isinstance(target_table, exp.Table) and not inner.args.get("joins"))
        target = _served_table(target_table, self.ctx)
        _shaped(isinstance(key, exp.Column) and isinstance(test.this, exp.Column))
        where = inner.args.get("where")
        tests = _anded(where.this) if where is not None else []
        _shaped(bool(tests) and isinstance(tests[0], exp.Is))
        _shaped(isinstance(tests[0], exp.Is) and tests[0].this == key)
        relationship = self._relationship(target, key)
        probe = exp.Select(expressions=[exp.Star()])
        probe.set("from_", exp.From(this=target_table.copy()))
        reader = _ShapedTable(probe, self.ctx)
        # An empty condition of the related row is written TRUE.
        rest = [t for t in tests[1:] if not (isinstance(t, exp.Boolean) and t.this)]
        cond = None
        if rest:
            whole = rest[0] if len(rest) == 1 else exp.and_(*(t.copy() for t in rest))
            cond = _condition(whole, reader.column, reader.related)
        name = _alias_name(target_table) if target_table.alias else target.field_name
        link = JoinedRead(
            field=relationship[0],
            meta=target,
            name=name,
            to_many=relationship[1].cardinality == "one-to-many",
            required=True,
            sql=_text(node),
        )
        return Related((link,), cond, _text(node))

    def _relationship(self, target: TableMeta, key: exp.Column) -> tuple[str, JoinMeta]:
        """The relationship of this table to ``target`` whose target column is ``key``."""
        written = _ident(key.this)
        for (type_name, field_name), meta in self.ctx.joins.items():
            if type_name != self.meta.type_name or meta.target.table_id != target.table_id:
                continue
            column = meta.target_column
            if meta.via is None and written in (
                column,
                self.ctx.physical_to_sql.get((target.table_id, column)),
            ):
                return field_name, meta
        raise _NotShaped


class _ShapedReader:
    """Reads a statement the GraphQL compiler wrote as the query it was written from."""

    def __init__(self, ctx: CompilationContext, path_map: Mapping[str, Mapping[str, Any]]) -> None:
        self.ctx = ctx
        self.path_map = path_map

    def read(self, select: exp.Select) -> SqlRead:
        table = _from_table(select)
        _shaped(isinstance(table, exp.Table))
        entries = [(item.alias_or_name, item) for item in select.expressions]
        meta = _served_table(table, self.ctx)
        plain = select.copy()
        plain.set("joins", None)
        columns, joins, placed = self._level(meta, entries, select.args.get("joins") or [])
        plain.set("expressions", columns)
        # What is not read below -- a window, a subquery -- the statement's compile tells.
        root = _read_rows(plain, _ShapedTable(plain, self.ctx), self.ctx, self.path_map)
        _shaped(not root.is_aggregate)
        # A root's column is answered under its GraphQL name, which the statement need not
        # select it by.
        keys = iter(alias or _gql(self.ctx, meta, phys) for phys, alias in root.columns)
        fields = {join.name for join in joins}
        answered = tuple(name if name in fields else next(keys) for name in placed)
        return replace(root, joins=joins, placed=answered)

    def _level(
        self, meta: TableMeta, entries: list[tuple[str, exp.Expr]], joins: list[exp.Join]
    ) -> tuple[list[exp.Expr], tuple[JoinedRead, ...], tuple[str, ...]]:
        """The fields of one table's rows (``entries``, each its answer's name and the item that
        selects it: a JSON object's value, aliased by its key, or a root's own SELECT item): the
        columns as items to read, and each grouped read of ``joins`` as the relationship field it
        reads."""
        reads: dict[str, exp.Join] = {}
        for join in joins:
            _shaped(isinstance(join.this, exp.Subquery))
            reads[_alias_name(join.this)] = join
        columns: list[exp.Expr] = []
        nested: list[JoinedRead] = []
        for name, item in entries:
            found = _read_value(item.unalias())
            if found is None:
                columns.append(item.copy())
                continue
            read_alias, to_many = found
            _shaped(read_alias in reads)
            nested.append(self._field(meta, name, reads.pop(read_alias), to_many))
        _shaped(not reads)
        return columns, tuple(nested), tuple(name for name, _ in entries)

    def _field(self, parent: TableMeta, name: str, join: exp.Join, to_many: bool) -> JoinedRead:
        """The relationship field ``name`` of ``parent``'s rows that the grouped read ``join``
        reads."""
        _shaped(join.side == "LEFT" and not join.kind and isinstance(join.this, exp.Subquery))
        read_alias = _alias_name(join.this)
        grouped = join.this.this
        _shaped(isinstance(grouped, exp.Select))
        outer: list[exp.Expr] = []
        for index, equal in enumerate(_anded(join.args.get("on"))):
            _shaped(isinstance(equal, exp.EQ))
            _shaped(_named_column(equal.this, f"{READ_KEY}{index}", read_alias))
            outer.append(equal.expression)
        count = len(outer)
        _shaped(count > 0)
        source = _from_table(grouped)
        kept: list[exp.Expr] = []
        if isinstance(source, exp.Subquery):
            # The key's rows numbered, and the head of them kept.
            _shaped(_alias_name(source) == READ_ROWS and isinstance(source.this, exp.Select))
            rows = source.this
            _key_columns(grouped, count, written=False)
            value = grouped.expressions[count:]
            _shaped(len(value) == 1 and value[0].alias_or_name == READ_VALUE)
            if to_many:
                listed = value[0].unalias()
                _shaped(isinstance(listed, exp.JSONArrayAgg))
                group = grouped.args.get("group")
                _shaped(group is not None and len(group.expressions) == count)
            else:
                _shaped(_named_column(value[0].unalias(), READ_VALUE))
                _shaped(grouped.args.get("group") is None)
            where = grouped.args.get("where")
            kept = _anded(where.this) if where is not None else []
            values = rows.expressions[count:]
            _shaped(len(values) >= 2 and values[0].alias_or_name == READ_VALUE)
            numbers = values[1:]
        else:
            _shaped(to_many)
            rows = grouped
            values = rows.expressions[count:]
            _shaped(len(values) == 1 and values[0].alias_or_name == READ_VALUE)
            aggregated = values[0].unalias()
            _shaped(isinstance(aggregated, exp.JSONArrayAgg))
            numbers = []
        inner = _key_columns(rows, count, written=True)
        target_table = _from_table(rows)
        _shaped(isinstance(target_table, exp.Table))
        target = _served_table(target_table, self.ctx)
        alias = _alias_name(target_table) if target_table.alias else _ident(target_table.this)
        _shaped(alias is not None)
        assert alias is not None
        json_value = values[0].unalias()
        if isinstance(json_value, exp.JSONArrayAgg):
            json_value = json_value.this
        _shaped(isinstance(json_value, exp.JSONObject))
        entries: list[tuple[str, exp.Expr]] = []
        for pair in json_value.expressions:
            _shaped(isinstance(pair, exp.JSONKeyValue) and isinstance(pair.this, exp.Literal))
            key = pair.this.name
            entries.append((key, exp.alias_(pair.expression.copy(), key, quoted=True)))
        row_joins = rows.args.get("joins") or []
        # A junction-backed relationship reads its target beside its junction (sql_nodes.Hop
        # from_joins): the one table joined beside the reads nested in it.
        junction = [j for j in row_joins if isinstance(j.this, exp.Table)]
        _shaped(len(junction) <= 1)
        reads = [j for j in row_joins if not isinstance(j.this, exp.Table)]
        columns, nested, placed = self._level(target, entries, reads)
        order, distinct = self._numbers(numbers, inner, target, alias)
        probe = exp.Select(expressions=columns or [exp.Star()])
        probe.set("from_", exp.From(this=target_table.copy()))
        if rows.args.get("where") is not None:
            probe.set("where", rows.args["where"].copy())
        if order:
            probe.set("order", exp.Order(expressions=[o.copy() for o in order]))
        reader = _ShapedTable(probe, self.ctx)
        read = _read_rows(probe, reader, self.ctx, self.path_map)
        relationship = self._relationship(parent, name, target, to_many, inner, outer, junction)
        limit, offset = self._page(kept, to_many, bool(distinct), relationship)
        return JoinedRead(
            field=name if relationship[0] == name else relationship[0],
            meta=target,
            name=name,
            to_many=to_many,
            required=False,
            sql=_text(join),
            # Each column under its JSON key: its served name says it with no alias.
            columns=tuple(
                (phys, None if alias == _gql(self.ctx, target, phys) else alias)
                for phys, alias in (read.columns if columns else ())
            ),
            on=(read.where,) if read.where is not None else (),
            order=read.order,
            joins=nested,
            alias=None if relationship[0] == name else name,
            limit=limit,
            offset=offset,
            distinct_on=tuple(reader.column(c) for c in distinct),
            placed=placed,
        )

    def _numbers(
        self, numbers: list[exp.Expr], inner: list[exp.Expr], target: TableMeta, alias: str
    ) -> tuple[list[exp.Ordered], list[exp.Expr]]:
        """The order a key's rows are numbered in, as the field's order_by asked it, and the
        columns of its distinct_on."""
        if not numbers:
            return [], []
        keys = [k.sql(dialect="postgres") for k in inner]

        def window(item: exp.Expr, name: str) -> exp.Window:
            node = item.unalias()
            _shaped(isinstance(node, exp.Window) and item.alias_or_name == name)
            assert isinstance(node, exp.Window)
            return node

        def partition(node: exp.Window) -> list[exp.Expr]:
            return list(node.args.get("partition_by") or [])

        def ordered(node: exp.Window) -> list[exp.Ordered]:
            held = node.args.get("order")
            return list(held.expressions) if held is not None else []

        if len(numbers) == 1:
            row = window(numbers[0], READ_ROW)
            _shaped(isinstance(row.this, exp.RowNumber))
            _shaped([p.sql(dialect="postgres") for p in partition(row)] == keys)
            return ordered(row), []
        _shaped(len(numbers) == 2)
        rank, first = window(numbers[0], READ_ROW), window(numbers[1], READ_FIRST)
        _shaped(isinstance(rank.this, exp.DenseRank) and isinstance(first.this, exp.RowNumber))
        by = partition(first)
        _shaped([p.sql(dialect="postgres") for p in by[: len(keys)]] == keys)
        distinct = by[len(keys) :]
        whole = ordered(first)
        key = table_key(self.ctx, target.table_id, alias)
        spelled = [t.sql(dialect="postgres") for t in whole]
        for size in range(len(whole) + 1):
            try:
                again = distinct_order(distinct, whole[:size], key)
            except ValueError:
                continue  # the distinct columns do not lead this order: no order_by asked it
            if [t.sql(dialect="postgres") for t in again] == spelled:
                return whole[:size], distinct
        raise _NotShaped

    def _page(
        self,
        kept: list[exp.Expr],
        to_many: bool,
        distinct: bool,
        relationship: tuple[str, JoinMeta],
    ) -> tuple[int | None, int | None]:
        """The limit and offset the read's kept rows say (``sql_selection._kept_rows``); the
        relationship's own default limit is none asked."""
        limit: int | None = None
        offset: int | None = None
        first = False
        for test in kept:
            place, bound = test.this, test.expression
            _shaped(isinstance(bound, exp.Literal) and not bound.is_string)
            number = int(bound.this)
            if isinstance(place, exp.Paren):
                place = place.this
            if isinstance(place, exp.Sub):
                _shaped(_named_column(place.this, READ_ROW))
                _shaped(isinstance(place.expression, exp.Literal))
                offset = int(place.expression.this)
                place = place.this
            if _named_column(place, READ_FIRST):
                _shaped(isinstance(test, exp.EQ) and number == 1 and distinct)
                first = True
                continue
            _shaped(_named_column(place, READ_ROW))
            if isinstance(test, exp.EQ):
                _shaped(not to_many and number == 1)
            elif isinstance(test, exp.LTE):
                _shaped(to_many and limit is None)
                limit = number
            else:
                _shaped(isinstance(test, exp.GT) and to_many)
                _shaped(offset is None or offset == number)
                offset = number
        _shaped(first == distinct)
        if limit is not None and limit == relationship[1].default_limit and offset is None:
            limit = None
        return limit, offset

    def _relationship(
        self,
        parent: TableMeta,
        name: str,
        target: TableMeta,
        to_many: bool,
        inner: list[exp.Expr],
        outer: list[exp.Expr],
        junction: list[exp.Join],
    ) -> tuple[str, JoinMeta]:
        """The relationship field of ``parent`` the read is: the one answered under its own name,
        or else the one of ``parent`` to ``target`` on the read's key (or through its junction)."""
        _shaped(len(inner) == len(outer) and all(isinstance(k, exp.Column) for k in inner))
        # The key is named as the statement writes the column, which the role need not read.
        written = _ident(inner[0].this)
        through = _ident(junction[0].this.this) if junction else None
        candidates: list[tuple[str, JoinMeta]] = []
        for (type_name, field_name), meta in self.ctx.joins.items():
            if type_name != parent.type_name or meta.target.table_id != target.table_id:
                continue
            if (meta.cardinality == "one-to-many") != to_many:
                continue
            if meta.via is not None:
                if through != semantic_table_name(meta.via.table):
                    continue
            elif through is not None or len(inner) != 1:
                continue
            else:
                column = meta.target_column
                known = (column, self.ctx.physical_to_sql.get((target.table_id, column)))
                if written not in known:
                    continue
            if field_name == name:
                return field_name, meta
            candidates.append((field_name, meta))
        _shaped(bool(candidates))
        return candidates[0]


def _compiles_to(
    tree: exp.Expr,
    graphql: str,
    schema: GraphQLSchema,
    ctx: CompilationContext,
    *,
    flat: bool = False,
) -> bool:
    """Whether ``graphql`` compiles to ``tree``: the statement the GraphQL page shows for it
    (api/admin/dev_queries.py) -- compiled before governance, shaped or ``flat``, semantic -- its
    values in their places, as :func:`parse_statement` reads them."""
    from provisa.compiler.parser import parse_query
    from provisa.compiler.sql_gen import compile_query
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.core.domain_policy import without_key_marks

    document = parse_query(schema, graphql, None, ctx=ctx)
    compiled = compile_query(document, ctx, None, flat=flat, row_ids=False)
    if len(compiled) != 1:
        return False
    (one,) = compiled
    shown = make_semantic_sql(one.statement_copy(), ctx)
    for placeholder in list(shown.find_all(exp.Parameter)):
        placeholder.replace(exp.convert(one.params[int(placeholder.this.this) - 1]))
    again = parse_statement(without_key_marks(shown.sql(dialect="postgres")))
    return _ungrouped(again) == _ungrouped(tree)


def _ungrouped(tree: exp.Expr) -> exp.Expr:
    """``tree`` without the parentheses that group its conditions, which its structure states:
    ``a AND b`` and ``(a AND b)`` are one condition."""
    bare = tree.copy()
    for paren in list(bare.find_all(exp.Paren)):
        paren.replace(paren.this)
    return bare


def _shaped_read(
    tree: exp.Expr,
    schema: GraphQLSchema,
    ctx: CompilationContext,
    path_map: Mapping[str, Mapping[str, Any]],
) -> tuple[SqlRead, str] | None:
    """The read and the GraphQL query of a statement the GraphQL compiler wrote from that query;
    None for any other statement. REQ-2377 (amended 2026-12-26) requires the None: a statement
    that is not Provisa's own shape is read clause by clause, and refused there by name."""
    if not isinstance(tree, exp.Select):
        return None
    try:
        read = _ShapedReader(ctx, path_map).read(tree)
        graphql = graphql_query(read, schema, ctx)
    except (_NotShaped, NoEquivalent):
        return None
    return (read, graphql) if _compiles_to(tree, graphql, schema, ctx) else None


def _unprefixed(joins: Sequence[JoinedRead], above: str) -> tuple[JoinedRead, ...]:
    """``joins`` as the fields the plain statement answers them under: each joined column is
    selected as its path of answer names (``breed__name``: ``sql_selection._collect_nested_columns``),
    and its field is answered under the path's name for it."""
    out: list[JoinedRead] = []
    for join in joins:
        lead = f"{above}__" if above else ""
        keys: set[str] = set()
        columns: list[tuple[str, str | None]] = []
        for phys, alias in join.columns:
            _shaped(alias is not None and alias.startswith(lead))
            assert alias is not None
            key, _, column = alias[len(lead) :].partition("__")
            _shaped(bool(key) and bool(column))
            keys.add(key)
            columns.append((phys, column))
        below_keys = {
            alias[len(lead) :].partition("__")[0]
            for below in join.joins
            for _, alias in below.columns
            if alias and alias.startswith(lead)
        }
        found = keys or below_keys
        _shaped(len(found) == 1)
        (key,) = found
        path = f"{lead}{key}"
        out.append(
            replace(
                join,
                columns=tuple(columns),
                alias=None if key == join.field else key,
                name=key,
                joins=_unprefixed(join.joins, path),
            )
        )
    return tuple(out)


def _gql_columns(joins: Sequence[JoinedRead], ctx: CompilationContext) -> tuple[JoinedRead, ...]:
    """Each joined column's answer name dropped where it is the column's own GraphQL name."""
    return tuple(
        replace(
            join,
            columns=tuple(
                (phys, None if alias == _gql(ctx, join.meta, phys) else alias)
                for phys, alias in join.columns
            ),
            joins=_gql_columns(join.joins, ctx),
        )
        for join in joins
    )


def _placed_plain(
    names: list[str], joins: Sequence[JoinedRead], lead: str
) -> tuple[JoinedRead, ...]:
    """Each of ``joins`` with its fields in the order the statement selects them (``names``)."""
    out: list[JoinedRead] = []
    for join in joins:
        path = f"{lead}{join.name}__"
        placed: list[str] = []
        for name in names:
            if not name.startswith(path):
                continue
            key = name[len(path) :].partition("__")[0]
            if key not in placed:
                placed.append(key)
        out.append(
            replace(join, placed=tuple(placed), joins=_placed_plain(names, join.joins, path))
        )
    return tuple(out)


@dataclass
class _Lateral:
    """What a plain statement's LATERAL read of a list says of its rows: the order they are read
    in where it chooses them, its page and its distinct_on (``sql_selection._lateral_join``)."""

    table: exp.Table
    order: list[exp.Ordered]
    limit: int | None
    offset: int | None
    distinct: list[exp.Expr]


def _qualified(node: exp.Expr, alias: str) -> exp.Expr:
    """``node`` with each column that names no table named as ``alias``'s."""
    node = node.copy()
    for column in node.find_all(exp.Column):
        if column.args.get("table") is None and not column.find_ancestor(exp.Select):
            column.set("table", exp.to_identifier(alias, quoted=True))
    return node


def _page(select: exp.Select) -> tuple[int | None, int | None]:
    return _int_literal(select.args.get("limit"), "LIMIT"), _int_literal(
        select.args.get("offset"), "OFFSET"
    )


def _joined_flat(tree: exp.Select) -> tuple[exp.Select, exp.Select | None, dict[str, _Lateral]]:
    """``tree`` with its root's rows read from their table and each LATERAL list joined on its
    relationship's condition, as the plain statement of a query with no page joins them; the
    root's derived rows (filtered, ordered and paged before its lists are joined), and what each
    LATERAL read said of its list's rows, by its alias."""
    flat = tree.copy()
    base: exp.Select | None = None
    source = _from_table(flat)
    if isinstance(source, exp.Subquery):
        base = source.this
        _shaped(isinstance(base, exp.Select) and base.is_star and not base.args.get("joins"))
        assert isinstance(base, exp.Select)
        table = _from_table(base)
        _shaped(isinstance(table, exp.Table) and _alias_name(table) == _alias_name(source))
        flat.set("from_", exp.From(this=table.copy()))
        _shaped(flat.args.get("where") is None)
        if base.args.get("where") is not None:
            flat.set("where", base.args["where"].copy())
    laterals: dict[str, _Lateral] = {}
    for join in flat.args.get("joins") or []:
        lateral = join.this
        if not isinstance(lateral, exp.Lateral):
            continue
        alias = _alias_name(lateral)
        rows = lateral.this.this if isinstance(lateral.this, exp.Subquery) else None
        _shaped(isinstance(rows, exp.Select))
        assert isinstance(rows, exp.Select)
        table = _from_table(rows)
        _shaped(isinstance(table, exp.Table) and _alias_name(table) == alias)
        assert isinstance(table, exp.Table)
        # A junction-backed list reads its target beside its junction (sql_nodes.Hop from_joins).
        beside = rows.args.get("joins") or []
        _shaped(
            all(
                isinstance(j.this, exp.Table) and _alias_name(j.this) == f"{alias}_via"
                for j in beside
            )
        )
        _shaped(len(beside) <= 1 and (rows.is_star or bool(beside)))
        where = rows.args.get("where")
        _shaped(where is not None)
        assert where is not None
        on = _qualified(where.this, alias)
        held = rows.args.get("distinct")
        distinct = [_qualified(c, alias) for c in held.args["on"].expressions] if held else []
        order = rows.args.get("order")
        limit, offset = _page(rows)
        terms = [_qualified(o, alias) for o in order.expressions] if order is not None else []
        _shaped(all(isinstance(t, exp.Ordered) for t in terms))
        laterals[alias] = _Lateral(
            table,
            [t for t in terms if isinstance(t, exp.Ordered)],
            limit,
            offset,
            distinct,
        )
        read: exp.Expr = table.copy()
        if beside:
            read.set("joins", [beside[0].copy()])
            read = exp.Subquery(this=read)
        join.set("this", read)
        join.set("on", on)
    flat.set("joins", _paired_junctions(flat.args.get("joins") or []))
    return flat, base, laterals


def _paired_junctions(joins: list[exp.Join]) -> list[exp.Join]:
    """``joins`` with each junction-backed relationship's two LEFT joins (``sql_nodes.Hop
    left_joins``: the junction, then its target under the junction's name without ``_via``) as
    the one LEFT join of the pair within parentheses, which keeps a row with no related row and
    no junction row of one with no target."""
    out: list[exp.Join] = []
    index = 0
    while index < len(joins):
        join = joins[index]
        after = joins[index + 1] if index + 1 < len(joins) else None
        via = join.this
        if (
            after is not None
            and isinstance(via, exp.Table)
            and isinstance(after.this, exp.Table)
            and join.side == after.side == "LEFT"
            and via.alias
            and after.this.alias
            and _alias_name(via) == f"{_alias_name(after.this)}_via"
        ):
            target = after.this.copy()
            target.set("joins", [exp.Join(this=via.copy(), on=after.args["on"].copy())])
            out.append(
                exp.Join(this=exp.Subquery(this=target), side="LEFT", on=join.args["on"].copy())
            )
            index += 2
            continue
        out.append(join)
        index += 1
    return out


def _order_keys(
    ctx: CompilationContext,
    path_map: Mapping[str, Mapping[str, Any]],
    table: exp.Table,
    terms: Sequence[exp.Ordered],
) -> tuple[OrderKey, ...]:
    """``terms`` as the order of ``table``'s rows (each term a column of it)."""
    if not terms:
        return ()
    probe = exp.Select(expressions=[exp.Star()])
    probe.set("from_", exp.From(this=table.copy()))
    probe.set("order", exp.Order(expressions=[t.copy() for t in terms]))
    return _read_rows(probe, _Reader(probe, ctx), ctx, path_map).order


def _listed(
    joins: Sequence[JoinedRead],
    parent: TableMeta,
    ctx: CompilationContext,
    path_map: Mapping[str, Mapping[str, Any]],
    laterals: Mapping[str, _Lateral],
    ordered: Mapping[str, list[exp.Ordered]],
    tables: Mapping[str, exp.Table],
) -> tuple[JoinedRead, ...]:
    """Each of ``joins`` with what its list's arguments say: its order (the statement orders the
    list's rows by its terms, ``sql_selection.joined_order``, or its LATERAL read chooses them by
    it), its page and its distinct_on."""
    out: list[JoinedRead] = []
    for join in joins:
        lateral = laterals.get(join.name)
        terms = ordered.get(join.name, [])
        kept: dict[str, Any] = {}
        if lateral is not None:
            if lateral.order:
                terms = lateral.order
            reader = _Reader(_select_of(lateral.table), ctx)
            relationship = ctx.joins[(parent.type_name, join.field)]
            limit = lateral.limit
            if limit is not None and limit == relationship.default_limit:
                limit = None
            kept = {
                "limit": limit,
                "offset": lateral.offset,
                "distinct_on": tuple(reader.column(c) for c in lateral.distinct),
            }
        if terms:
            kept["order"] = _order_keys(ctx, path_map, tables[join.name], terms)
        below = _listed(join.joins, join.meta, ctx, path_map, laterals, ordered, tables)
        out.append(replace(join, joins=below, **kept))
    return tuple(out)


def _select_of(table: exp.Table) -> exp.Select:
    probe = exp.Select(expressions=[exp.Star()])
    probe.set("from_", exp.From(this=table.copy()))
    return probe


#: The value a relationship's condition is marked by while the rest of a plain statement is read
#: (:func:`_marked_relationships`); no value a statement compares holds it.
_RELATED_MARK = "\x00related:"


def _marked_relationships(flat: exp.Select) -> dict[str, exp.Expr]:
    """Each relationship's condition in ``flat`` (``COALESCE(key IN (SELECT ...), FALSE)``, as
    :class:`_ShapedTable` reads it) replaced, in place, by its key's comparison with a mark; the
    conditions by their marks."""
    marked: dict[str, exp.Expr] = {}
    for node in list(flat.find_all(exp.Coalesce)):
        test = node.this
        if not (isinstance(test, exp.In) and test.args.get("query") is not None):
            continue
        _shaped(isinstance(test.this, exp.Column) and test.this.args.get("table") is not None)
        mark = f"{_RELATED_MARK}{len(marked)}"
        marked[mark] = node.copy()
        node.replace(exp.EQ(this=test.this.copy(), expression=exp.Literal.string(mark)))
    return marked


class _RelatedConditions:
    """The marked relationship conditions of a plain statement, each read on its table's rows."""

    def __init__(
        self,
        marked: Mapping[str, exp.Expr],
        tables: Mapping[str, exp.Table],
        ctx: CompilationContext,
    ) -> None:
        self.marked = marked
        self.tables = tables
        self.ctx = ctx

    def _read(self, mark: str) -> Condition:
        node = self.marked[mark]
        owner = _ident(node.this.this.args.get("table"))
        _shaped(owner in self.tables)
        assert owner is not None
        probe = exp.Select(expressions=[exp.Star()])
        probe.set("from_", exp.From(this=self.tables[owner].copy()))
        return _ShapedTable(probe, self.ctx)._related(node)

    def swap(self, cond: Condition | None) -> Condition | None:
        if cond is None:
            return None
        if isinstance(cond, Comparison):
            if isinstance(cond.value, str) and cond.value.startswith(_RELATED_MARK):
                return self._read(cond.value)
            return cond
        if isinstance(cond, Junction):
            parts = tuple(self.swap(p) for p in cond.parts)
            return replace(cond, parts=tuple(p for p in parts if p is not None))
        return replace(
            cond, cond=self.swap(cond.cond), links=tuple(self.swapped(j) for j in cond.links)
        )

    def swapped(self, join: JoinedRead) -> JoinedRead:
        def each(conds: tuple[Condition, ...]) -> tuple[Condition, ...]:
            return tuple(c for c in (self.swap(c) for c in conds) if c is not None)

        return replace(
            join,
            on=each(join.on),
            where=each(join.where),
            joins=tuple(self.swapped(j) for j in join.joins),
        )


def _plain_read(
    tree: exp.Expr,
    schema: GraphQLSchema,
    ctx: CompilationContext,
    path_map: Mapping[str, Mapping[str, Any]],
) -> tuple[SqlRead, str] | None:
    """The read and the GraphQL query of a plain statement the GraphQL compiler wrote (``flat``):
    its joined tables read as written, each joined column under its answer's path; a list read
    LATERAL as its arguments; and its order the order asked followed by the root's own columns,
    which the compiler orders a root's rows by (``sql_gen._then_by_root_key``), then each list's.
    None for any other statement, which is read clause by clause (REQ-2377, amended 2026-12-26,
    as :func:`_shaped_read`)."""
    if not isinstance(tree, exp.Select) or not tree.args.get("joins"):
        return None
    try:
        flat, base, laterals = _joined_flat(tree)
        root_table = _from_table(flat)
        _shaped(isinstance(root_table, exp.Table))
        assert isinstance(root_table, exp.Table)
        root_alias = _alias_name(root_table)
        tables = {root_alias: root_table}
        for join in flat.args.get("joins") or []:
            for table in join.this.find_all(exp.Table):
                if table.alias:
                    tables[_alias_name(table)] = table
        ordered: dict[str, list[exp.Ordered]] = {}
        held = flat.args.get("order")
        for term in held.expressions if held is not None else []:
            _shaped(isinstance(term.this, exp.Column))
            owner = _ident(term.this.args.get("table"))
            _shaped(owner in tables)
            assert owner is not None
            ordered.setdefault(owner, []).append(term)
        flat.set("order", None)
        # The statement's own page is the root field's, whatever rows it counts: the compiler
        # pages a plain read's joined rows so (sql_gen: LIMIT over a flat join).
        stated = _page(flat)
        flat.set("limit", None)
        flat.set("offset", None)
        marked = _marked_relationships(flat)
        read = read_tree(flat, ctx, path_map)
        if marked:
            related = _RelatedConditions(marked, tables, ctx)
            read = replace(
                read,
                where=related.swap(read.where),
                joins=tuple(related.swapped(j) for j in read.joins),
            )
        root_terms = ordered.pop(root_alias, [])
        joins = _listed(read.joins, read.meta, ctx, path_map, laterals, ordered, tables)
        joins = _gql_columns(_unprefixed(joins, ""), ctx)
        names = [item.alias_or_name for item in tree.expressions]
        columns = iter(alias or _gql(ctx, read.meta, phys) for phys, alias in read.columns)
        placed: list[str] = []
        for name in names:
            key, joined, _ = name.partition("__")
            if not joined:
                column = next(columns, None)
                _shaped(column is not None)
                assert column is not None
                placed.append(column)
            elif key not in placed:
                placed.append(key)
        read = replace(read, joins=_placed_plain(names, joins, ""), placed=tuple(placed))
        pages: list[tuple[int | None, int | None]] = [stated]
        orders: list[tuple[OrderKey, ...]]
        if base is not None:
            limit, offset = _page(base)
            pages = [(None, offset), (limit, offset)] if limit is not None else [(None, offset)]
            base_order = base.args.get("order")
            terms = list(base_order.expressions) if base_order is not None else []
            orders = [_order_keys(ctx, path_map, root_table, terms)]
        else:
            orders = [
                _order_keys(ctx, path_map, root_table, root_terms[:size])
                for size in range(len(root_terms) + 1)
            ]
    except (_NotShaped, NoEquivalent):
        return None
    for order in orders:
        for limit, offset in pages:
            candidate = replace(read, order=order, limit=limit, offset=offset)
            try:
                graphql = graphql_query(candidate, schema, ctx)
            except (_NotShaped, NoEquivalent):
                continue
            if _compiles_to(tree, graphql, schema, ctx, flat=True):
                return candidate, graphql
    return None


# --- GraphQL --------------------------------------------------------------------------------------


def _unwrap(t: Any) -> Any:  # object-ok: a GraphQL type wrapper
    while isinstance(t, (GraphQLNonNull, GraphQLList)):
        t = t.of_type
    return t


def _query_fields(schema: GraphQLSchema) -> dict[str, Any]:
    if schema.query_type is None:
        raise NoEquivalent(None, "The role's schema has no queries.")
    return dict(schema.query_type.fields)


def _gql(ctx: CompilationContext, meta: TableMeta, phys: str) -> str:
    return ctx.physical_to_gql[(meta.table_id, phys)]


def _value(value: Any, type_: GraphQLInputType, clause: str) -> str:  # object-ok: an argument value
    """``value`` printed as a literal of ``type_``, or refused naming ``clause``."""
    try:
        node = ast_from_value(value, type_)
    except (GraphQLError, TypeError, ValueError) as exc:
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


def _connective(where_type: GraphQLInputObjectType, kind: str, clause: str) -> str:
    """The name ``where_type`` combines conditions by (``_and``, or a PostGraphile table's
    ``and``)."""
    for name in where_type.fields:
        if compiled_logical(name) == f"_{kind}":
            return name
    raise NoEquivalent(clause, f"the table's where has no {kind}")


def _where_object(
    cond: Condition, where_type: GraphQLInputObjectType, ctx: CompilationContext, meta: TableMeta
) -> dict[str, Any]:
    """``cond`` as the value of a root field's ``where`` argument."""
    if isinstance(cond, Related):
        link, further = cond.links[0], cond.links[1:]
        after = (Related(further, cond.cond, cond.sql),) if further else ()
        met = after or ((cond.cond,) if cond.cond is not None else ())
        # The next link says itself that it is matched.
        beside = tuple(j for j in link.joins if not further or j.name != further[0].name)
        related_type = _related_type(link, where_type)
        return {link.field: _related_where(link, (*link.on, *met), beside, related_type, ctx)}
    if isinstance(cond, Junction):
        parts = [_where_object(p, where_type, ctx, meta) for p in cond.parts]
        name = _connective(where_type, cond.kind, cond.sql)
        return {name: parts[0] if cond.kind == "not" else parts}
    gql = _gql(ctx, meta, cond.column)
    column_field = where_type.fields.get(gql)
    if column_field is None:
        raise NoEquivalent(cond.sql, f"the table's where has no condition on {gql}")
    filter_type = _unwrap(column_field.type)
    return {gql: {_operator(filter_type, cond.op, cond.sql): cond.value}}


def _related_type(join: JoinedRead, where_type: GraphQLInputObjectType) -> GraphQLInputObjectType:
    """The ``where`` of the rows ``join`` relates, as a condition of its parent's."""
    related = where_type.fields.get(join.field)
    if join.assumed is not None:
        related = join.assumed.args.get("where")
    related_type = _unwrap(related.type) if related is not None else None
    if not isinstance(related_type, GraphQLInputObjectType):
        raise NoEquivalent(join.sql, "the table's where has no condition on the relationship")
    return related_type


def _related_where(
    join: JoinedRead,
    conditions: Sequence[Condition],
    joins: Sequence[JoinedRead],
    related_type: GraphQLInputObjectType,
    ctx: CompilationContext,
) -> dict[str, Any]:
    """What is said of the rows ``join`` relates. That of a relationship not yet made is checked
    here: its parent's ``where`` has no field of it, so the check of the whole would pass it over."""
    value = _rows_where(conditions, joins, related_type, ctx, join.meta)
    if join.assumed is not None:
        _value(value, related_type, join.sql)
    return value


def _rows_where(
    conditions: Sequence[Condition],
    joins: Sequence[JoinedRead],
    where_type: GraphQLInputObjectType,
    ctx: CompilationContext,
    meta: TableMeta,
) -> dict[str, Any]:
    """The ``where`` of ``meta``'s rows: its own ``conditions``, and for each table joined to it
    whose rows keep them, that relationship's condition -- one, holding all that is said of the
    related row. Empty where every row is kept."""
    parts: list[dict[str, Any]] = []
    for cond in conditions:
        whole = isinstance(cond, Junction) and cond.kind == "and"
        parts.extend(
            _where_object(c, where_type, ctx, meta)
            for c in (cond.parts if isinstance(cond, Junction) and whole else (cond,))
        )
    for join in joins:
        if not join.filters:
            continue
        related_type = _related_type(join, where_type)
        kept = {
            join.field: _related_where(join, (*join.on, *join.where), join.joins, related_type, ctx)
        }
        if not join.required:
            # A LEFT join's row is kept with no related row too, as its columns are then null.
            matched = {
                join.field: _rows_where(
                    join.on, _matching(join.joins), related_type, ctx, join.meta
                )
            }
            unmatched = {_connective(where_type, "not", join.sql): matched}
            kept = {_connective(where_type, "or", join.sql): [unmatched, kept]}
        parts.append(kept)
    if len(parts) < 2:
        return parts[0] if parts else {}
    return {_connective(where_type, "and", (conditions or joins)[0].sql): parts}


def _matching(joins: Sequence[JoinedRead]) -> tuple[JoinedRead, ...]:
    """What ``joins`` say of which rows they are joined to match, without what a WHERE says."""
    return tuple(replace(j, where=(), joins=_matching(j.joins)) for j in joins if j.required)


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
        clause = read.aggregates[0].sql if read.aggregates else read.group_by_sql
        raise NoEquivalent(clause, "the table serves no aggregate fields")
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
            raise NoEquivalent(None, f"The role is not served {read.table_name} on GraphQL.")
        return (
            "{ "
            + f"{meta.field_name}{_args(_row_args(read, root, ctx))}"
            + " { "
            + " ".join(_row_selection(read, _unwrap(root.type), ctx))
            + " } }"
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


def _row_selection(
    read: SqlRead | JoinedRead,
    row_type: Any,  # object-ok: a GraphQL object type
    ctx: CompilationContext,
) -> list[str]:
    """The fields a row read selects of its table, then of each table joined to it. A to-one
    nothing is selected of is left out: it repeats no row, and what keeps the rows by it is in
    the ``where``. A list is not, as each of its rows is a row of the statement's."""
    out: list[tuple[str, str]] = []
    keys: set[str] = set()
    for phys, alias in read.columns:
        gql = _gql(ctx, read.meta, phys)
        keys.add(alias or gql)
        out.append((alias or gql, f"{alias}: {gql}" if alias and alias != gql else gql))
    for join in read.joins:
        field_def = join.assumed or row_type.fields.get(join.field)
        if field_def is None:
            raise NoEquivalent(join.sql, "the role is served no field for the relationship")
        selection = _row_selection(join, _unwrap(field_def.type), ctx)
        if not selection and not join.to_many:
            continue
        if join.matches_some and not join.required and not join.to_many:
            raise NoEquivalent(join.sql, _UNMATCHED_ROW)
        name = join.alias or join.field
        if name in keys:
            # The field is read twice, or a column is selected under its name.
            name = join.name
            if name in keys:
                raise NoEquivalent(join.sql, f"another field is already named {name}")
            if not (name.isascii() and name.isidentifier()):
                raise NoEquivalent(join.sql, f"a GraphQL field cannot be named {name!r}")
        keys.add(name)
        args = _list_args(join, field_def, ctx) if join.to_many else []
        named = join.field if name == join.field else f"{name}: {join.field}"
        out.append((name, f"{named}{_args(args)} {{ {' '.join(selection or ['__typename'])} }}"))
    if read.placed:
        # Only a reader of Provisa's own statements places the fields (_ShapedReader,
        # _plain_read), and it reads them all.
        _shaped(sorted(read.placed) == sorted(key for key, _ in out))
        out.sort(key=lambda item: read.placed.index(item[0]))
    return [text for _, text in out]


def _list_args(
    join: JoinedRead,
    field_def: Any,  # object-ok: a GraphQL field
    ctx: CompilationContext,
) -> list[tuple[str, str]]:
    """The arguments of a one-to-many relationship's field: which related rows, in what order."""
    args: list[tuple[str, str]] = []
    if join.on or join.where or any(j.filters for j in join.joins):
        where_type = _argument_type(field_def, "where", join.sql)
        value = _rows_where(
            (*join.on, *join.where), join.joins, _unwrap(where_type), ctx, join.meta
        )
        args.append(("where", _value(value, where_type, join.sql)))
    if join.order:
        args.append(_order_arg(join.order, field_def, ctx, join.meta, join.sql))
    if join.distinct_on:
        distinct_type = _argument_type(field_def, "distinct_on", join.sql)
        names = [_gql(ctx, join.meta, c) for c in join.distinct_on]
        args.append(("distinct_on", _value(names, distinct_type, join.sql)))
    if join.limit is not None:
        args.append(("limit", str(join.limit)))
    if join.offset is not None:
        args.append(("offset", str(join.offset)))
    return args


def _where_arg(read: SqlRead, root: Any, ctx: CompilationContext) -> tuple[str, str]:  # object-ok
    clause = read.where_sql or read.joins[0].sql
    where_type = _argument_type(root, "where", clause)
    input_type = _unwrap(where_type)
    if not isinstance(input_type, GraphQLInputObjectType):
        raise NoEquivalent(clause, "the root field takes no where")
    conditions = (read.where,) if read.where is not None else ()
    value = _rows_where(conditions, read.joins, input_type, ctx, read.meta)
    return "where", _value(value, where_type, clause)


def _order_arg(
    order: Sequence[OrderKey],
    field_def: Any,  # object-ok: a GraphQL field
    ctx: CompilationContext,
    meta: TableMeta,
    clause: str,
) -> tuple[str, str]:
    """The ``order_by`` of a field's rows; a to-one's column is ordered by within its field."""
    order_type = _argument_type(field_def, "order_by", clause)
    entries: list[dict[str, Any]] = []
    for key in order:
        input_type, above = _unwrap(order_type), meta
        for name in key.path:
            nested = input_type.fields.get(name)
            link = ctx.joins[(above.type_name, name)]
            if isinstance(link, AssumedJoin) and link.served is not None:
                nested = link.served.args.get("order_by")
            if nested is None:
                raise NoEquivalent(key.sql, f"the table is not ordered by its {name}")
            input_type, above = _unwrap(nested.type), link.target
        entry: Any = {_gql(ctx, key.meta or meta, key.column or ""): key.direction}
        for name in reversed(key.path):
            entry = {name: entry}
        entries.append(entry)
    return "order_by", _value(entries, order_type, clause)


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
    if read.where is not None or any(j.filters for j in read.joins):
        args.append(_where_arg(read, root, ctx))
    if read.order:
        args.append(_order_arg(read.order, root, ctx, read.meta, read.order_sql))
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
    if isinstance(cond, Related):
        raise NoEquivalent(cond.sql, f"{surface} filters by the table's own columns only")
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
        if key.path:
            raise NoEquivalent(key.sql, f"{surface} sorts by the table's own columns only")
    return list(read.order)


def _related_reads(
    joins: Sequence[JoinedRead], surface: str, above: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], JoinedRead]]:
    """Each joined table a surface reads columns of, with the relationship fields leading to it;
    refused where the surface would answer other rows than the statement's."""
    seen: set[str] = set()
    for join in joins:
        if join.filters:
            raise NoEquivalent(join.sql, f"{surface} keeps every row, with a related row or not")
        if join.on:
            raise NoEquivalent(join.on[0].sql, f"{surface} filters no related rows")
        if join.order:
            raise NoEquivalent(join.order[0].sql, f"{surface} orders no related rows")
        if join.limit is not None or join.offset or join.distinct_on:
            raise NoEquivalent(join.sql, f"{surface} reads every related row")
        if join.alias is not None:
            raise NoEquivalent(join.sql, f"{surface} names each relationship as served")
        path = (*above, join.field)
        below = list(_related_reads(join.joins, surface, path))
        if not join.columns and not below:
            if join.to_many:
                raise NoEquivalent(
                    join.sql, f"{surface} reads related rows by their fields; none is selected"
                )
            continue
        if join.field in seen:
            raise NoEquivalent(join.sql, f"{surface} reads a relationship once")
        seen.add(join.field)
        yield path, join
        yield from below


def _served_names(
    read: SqlRead | JoinedRead, served: Callable[[str], str], surface: str
) -> list[str]:
    """The read's columns as the surface names them (``served``, of the physical name); refused
    where the statement names one otherwise."""
    for phys, alias in read.columns:
        if alias and alias != served(phys):
            raise NoEquivalent(alias, f"{surface} names each field as served")
    return [served(phys) for phys, _ in read.columns]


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
        clause = ", ".join(a.sql for a in read.aggregates)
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
        names = _served_names(read, lambda p: _gql(ctx, meta, p), surface)
        for path, join in _related_reads(read.joins, surface):
            related = _served_names(join, lambda p, m=join.meta: _gql(ctx, m, p), surface)
            names.extend(".".join((*path, name)) for name in related)
        params.append(("fields", ",".join(names)))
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
        params.extend(_jsonapi_fields(read, surface))
    if not read.is_aggregate or read.group_by:
        params.extend(_jsonapi_page(read, surface))
    query = urlencode(params, safe="[],")
    return f"/data/jsonapi/{read.domain_id}/{read.table_name}" + (f"?{query}" if query else "")


def _jsonapi_fields(read: SqlRead, surface: str) -> list[tuple[str, str]]:
    """The ``fields[<type>]`` of the table and of each related resource, and the ``include``
    naming those: a relationship is a type of its own name (api/jsonapi/generator.py
    _plan_includes)."""
    fields = {read.table_name: _served_names(read, lambda p: p, surface)}
    include: list[str] = []
    if not read.columns:
        raise NoEquivalent(
            None,
            f"{surface} reads at least one column of {read.table_name}, and the statement selects "
            "none.",
        )
    for path, join in _related_reads(read.joins, surface):
        if not join.columns:
            raise NoEquivalent(join.sql, f"{surface} reads a column of each related resource")
        # The spelling JSON:API takes (api/jsonapi/naming.py physical_rel_name).
        names = [apply_sql_name(name) for name in path]
        if names[-1] in fields:
            raise NoEquivalent(join.sql, f"{surface} selects the fields of {names[-1]} once")
        fields[names[-1]] = _served_names(join, lambda p: p, surface)
        include.append(".".join(names))
    params = [("include", ",".join(include))] if include else []
    return params + [(f"fields[{name}]", ",".join(cols)) for name, cols in fields.items()]


def _query_text(value: Any) -> str:  # object-ok: a literal's value
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _jsonapi_page(read: SqlRead, surface: str) -> list[tuple[str, str]]:
    """The page of the statement's rows; the first of them where it reads more than one page holds
    (:func:`jsonapi_first_page`)."""
    if read.limit == 0:
        raise NoEquivalent("LIMIT 0", f"{surface} reads a page of at least 1 row")
    first = jsonapi_first_page(read)
    size = first.rows if first else read.limit
    assert size is not None  # no LIMIT is a first page
    offset = read.offset or 0
    if offset % size:
        raise NoEquivalent(f"OFFSET {offset}", f"{surface} reads whole pages of {size} rows")
    page = [("page[size]", str(size))]
    if offset or (first and not first.linked):  # with no link, the next page is by its number
        page.append(("page[number]", str(offset // size + 1)))
    return page


@dataclass(frozen=True)
class FirstPage:
    """A request answers the first ``rows`` rows alone: the rest are read by following its
    answer's ``links.next`` where it is ``linked``, else by its next ``page[number]`` (a grouped
    answer has no links), up to the statement's own ``limit`` where it has one."""

    rows: int
    limit: int | None
    linked: bool


def jsonapi_first_page(read: SqlRead) -> FirstPage | None:
    """The first page a JSON:API request is, where the statement reads more rows than a page may
    hold: with no LIMIT, or one over the largest page. None where one page holds them all."""
    if read.is_aggregate and not read.group_by:
        return None  # one row
    if read.limit is not None and read.limit <= JSONAPI_MAX_PAGE_SIZE:
        return None
    return FirstPage(JSONAPI_MAX_PAGE_SIZE, read.limit, linked=not read.group_by)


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
    paths = _served_names(read, proto, surface)
    for path, join in _related_reads(read.joins, surface):
        related = _served_names(join, proto, surface)
        # The relation's field: proto_gen.proto_relation_field_name.
        relation = [proto(_to_snake_case(name)) for name in path]
        paths.extend(".".join((*relation, name)) for name in related)
    body["read_mask"] = {"paths": paths}
    # A row read's limit is its page; 0 reads every row (grpc_table_to_graphql).
    if read.limit == 0:
        raise NoEquivalent("LIMIT 0", f"{surface} reads every row for a limit of 0")
    body["limit"] = read.limit if read.limit is not None else 0
    if read.offset:
        body["offset"] = read.offset
    return GrpcRequest(meta.field_name, "", body)


# --- Every surface at once ----------------------------------------------------------------------


@dataclass(frozen=True)
class MissingRelationship:
    """A relationship a statement joins along that no one registered: a field of ``source``, on
    its columns (physical) and ``target``'s, in pairs. ``cardinality`` is None where the tables'
    keys do not settle it."""

    source: TableMeta
    source_columns: tuple[str, ...]
    target: TableMeta
    target_columns: tuple[str, ...]
    cardinality: str | None


def _one_row_each(ctx: CompilationContext, table: TableMeta, columns: Sequence[str]) -> bool:
    """Whether a key of ``table`` is within ``columns``, so their values are of one row."""
    keys = [names for _, names in ctx.unique_constraints.get(table.table_id, [])]
    if table.table_id not in ctx.partial_keys:
        keys.append(ctx.pk_columns.get(table.table_id, []))
    return any(key and set(key) <= set(columns) for key in keys)


def _missing(ctx: CompilationContext, reader: _JoinReader, root: int) -> list[MissingRelationship]:
    """The relationships the statement lacks to be read from ``root``."""
    out: list[MissingRelationship] = []
    for table, join in reader.unrelated(root):
        pairs = sorted(join.pairs_from(table))
        source, target = reader.tables[table].meta, reader.tables[join.other(table)].meta
        sources, targets = tuple(a for a, _ in pairs), tuple(b for _, b in pairs)
        to_one, of_one = _one_row_each(ctx, target, targets), _one_row_each(ctx, source, sources)
        cardinality = None
        if to_one or of_one:
            cardinality = "one-to-many" if not to_one else "one-to-one" if of_one else "many-to-one"
        lacks = MissingRelationship(source, sources, target, targets, cardinality)
        if lacks not in out:
            out.append(lacks)
    return out


def _assuming(
    ctx: CompilationContext,
    schema: GraphQLSchema,
    missing: Sequence[MissingRelationship],
    unsettled: str,
) -> CompilationContext:
    """``ctx`` as if the ``missing`` relationships were registered, each of ``unsettled``
    cardinality where its own is not known."""
    served = _query_fields(schema)
    joins = dict(ctx.joins)
    for m in missing:
        name = f"{m.target.field_name}_{len(joins)}"
        joins[(m.source.type_name, name)] = AssumedJoin(
            source_column=",".join(m.source_columns),
            target_column=",".join(m.target_columns),
            source_column_type="",
            target_column_type="",
            target=m.target,
            cardinality=m.cardinality or unsettled,
            registered=True,
            served=served.get(m.target.field_name),
        )
    return replace(ctx, joins=joins)


def missing_relationships(
    tree: exp.Expr,
    schema: GraphQLSchema,
    ctx: CompilationContext,
    path_map: Mapping[str, Mapping[str, Any]],
) -> tuple[MissingRelationship, ...]:
    """The relationships that would give ``tree``, which has no GraphQL equivalent, one (REQ-2377):
    the fewest it can be read with, those to one row before those to many. Empty where something
    else is in its way too."""
    try:
        reader = _join_reader(_refuse_shape(tree), ctx, path_map)
    except NoEquivalent:
        return ()  # no relationship gives it one: the caller has said why it has none
    if reader is None:
        return ()
    found: list[tuple[MissingRelationship, ...]] = []
    for root in sorted(reader.roots()):
        missing = tuple(_missing(ctx, reader, root))
        if not missing:
            continue
        for unsettled in ("many-to-one", "one-to-many"):
            try:
                _read_as_written(tree, schema, _assuming(ctx, schema, missing, unsettled), path_map)
            except NoEquivalent:
                continue  # the statement has no form with these either
            found.append(missing)
            break
    lists = ("one-to-many", None)
    found.sort(key=lambda each: (len(each), sum(m.cardinality in lists for m in each)))
    return found[0] if found else ()


@dataclass(frozen=True)
class Equivalent:
    """A surface's equivalent of the statement, or why it has none, with the clause to blame where
    there is one (:class:`NoEquivalent`)."""

    query: Any = None  # object-ok: text, or a gRPC/MCP call's JSON
    clause: str | None = None
    reason: str | None = None
    #: Of the GraphQL equivalent: the form of Provisa's own statement it was read from ("shaped"
    #: or "plain", :func:`_shaped_read`, :func:`_plain_read`); None for a statement read as written.
    form: str | None = None
    #: Of the GraphQL equivalent, where there is none: the relationships it lacks, where nothing
    #: else is in its way (:func:`missing_relationships`).
    missing: tuple[MissingRelationship, ...] = ()
    #: Of the JSON:API equivalent: the first page it is, where the statement reads more.
    first_page: FirstPage | None = None

    @staticmethod
    def refused(exc: NoEquivalent, missing: tuple[MissingRelationship, ...] = ()) -> "Equivalent":
        return Equivalent(None, exc.clause, exc.reason, missing=missing)


def _read_as_written(
    tree: exp.Expr,
    schema: GraphQLSchema,
    ctx: CompilationContext,
    path_map: Mapping[str, Mapping[str, Any]],
) -> tuple[SqlRead, str]:
    for cast in tree.find_all(exp.Cast):
        typed = isinstance(cast.this, exp.Literal) and cast.this.is_string
        if typed and cast.find_ancestor(exp.Where, exp.Having, exp.Join) is not None:
            # A typed value converts only where the statement is Provisa's own (its compile
            # checks it): written by hand, the type can say other rows than GraphQL's text.
            raise NoEquivalent(_text(cast), "only a literal value is compared on a root field")
    read = read_tree(tree, ctx, path_map)
    return read, graphql_query(read, schema, ctx)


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
    form: str | None = None
    try:
        own = _shaped_read(tree, schema, ctx, path_map)
        form = "shaped" if own is not None else None
        if own is None:
            own = _plain_read(tree, schema, ctx, path_map)
            form = "plain" if own is not None else None
        read, graphql = own or _read_as_written(tree, schema, ctx, path_map)
    except NoEquivalent as exc:
        missing = missing_relationships(tree, schema, ctx, path_map)
        return {s: Equivalent.refused(exc, missing) for s in GRAPHQL_SURFACES}
    out: dict[str, Equivalent] = {"graphql": Equivalent(graphql, form=form)}
    for surface, build in (("rest", rest_request), ("jsonapi", jsonapi_request)):
        try:
            page = jsonapi_first_page(read) if surface == "jsonapi" else None
            out[surface] = Equivalent(build(read, schema, ctx), first_page=page)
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
