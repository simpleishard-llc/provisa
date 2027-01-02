# Copyright (c) 2026 Kenneth Stott
# Canary: 904fdd9e-fb95-4daf-adf0-29e56059fec4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Lateral-join, aggregate-subquery, and nested-JSON selection builders for sql_gen.

Depends on sql_where (WHERE/ORDER BY + field-arg helpers) and the sql_rewrite/
sql_types leaves; never calls back into sql_gen's root-field compiler.

REQ-913 (amended 2026-12-02): every builder here returns SQLGlot expressions, built with the
expression builders (``exp.column``, ``exp.Select`` ...): the statement is handed to the pipeline
as the tree it is (``CompiledQuery.statement_tree``), never written as text and parsed again. Each
node is built exactly as the PostgreSQL reader (``sql_validator.READ``) reads the SQL the compiler
used to write, so governance sees the same statement.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot.expressions as exp
from graphql import (
    FieldNode,
)

from provisa.compiler.object_columns import StoredNames, stored_name
from provisa.compiler.params import ParamCollector
from provisa.core.numeric_type import numeric_size
from provisa.core.source_type_descriptor import types_with
from provisa.compiler.sql_types import (
    BuiltJson,
    ColumnRef,
    CompilationContext,
    JoinMeta,
    StatementSources,
    TableMeta,
    WhereValues,
    registered_type,
)
from provisa.compiler.conditional_selection import is_emptied
from provisa.compiler.sql_rewrite import (
    travel_arguments,
)

from provisa.compiler.sql_nodes import (
    Hop,
    _source_side,
    _target_side,
    aliased,
    all_of,
    as_,
    col,
    distinct_on,
    empty_json_list,
    ident,
    join_column,
    join_sides,
    json_key,
    json_object,
    key_value,
    left_join,
    param,
    select,
    str_value,
    subquery,
    table_alias,
    table_node,
)
from provisa.compiler.sql_where import (
    _VIRTUAL_COLS,
    _order_items,
    _compile_where,
    _field_args,
    field_arg,
    _has_lateral_force_args,
    _joins_row_level_to_one,
    NonNegativeInt,
    RelationshipConditions,
    junction_hop,
    order_names_relationship,
    where_names_relationship,
)
from provisa.transpiler.json_member import DIGITS, array_kind, member_kind, member_marker
from provisa.transpiler.object_lists import Fields, object_pairs


# --- Nodes ---------------------------------------------------------------------------------


def relation(
    meta: TableMeta,
    use_catalog: bool,
    field_node: FieldNode,
    variables: dict | None,
    alias: str | None = None,
) -> exp.Table:
    """The table ``meta`` names, read at the time its field's ``as_of`` / ``as_recorded`` say
    (REQ-1163, ``sql_rewrite.travel_arguments``: the table called with them), under ``alias``."""
    node = table_node(meta, use_catalog, alias)
    arguments = travel_arguments(field_node, variables)
    if arguments:
        node.set("this", exp.Anonymous(this=node.this, expressions=arguments))
    return node


def star_of(alias: str) -> exp.Column:
    """``"alias".*``."""
    return exp.Column(this=exp.Star(), table=ident(alias))


# --- Row identity (REQ-2405) ---------------------------------------------------------------

#: The columns naming the rows an answer's objects are built of: this and the alias they are read
#: under. The statement carries them; no answer holds them.
ROW_ID = "__provisa_row"


def row_number(order: list[exp.Ordered] | None = None) -> exp.Window:
    """``ROW_NUMBER() OVER ()``: a row's number among those read with it, no value of its own.
    With ``order`` it is the row's place in that order."""
    held = exp.Order(expressions=[o.copy() for o in order]) if order else None
    return exp.Window(this=exp.RowNumber(), order=held, over="OVER")


@dataclass(frozen=True)
class JoinedField:
    """A relationship field joined row by row: the path its rows are answered under, the alias
    they are read under, its cardinality, the lateral join reading them, where one does, and the
    terms of its order_by over the joined rows (#406)."""

    path: str
    alias: str
    cardinality: str
    lateral: exp.Join | None
    order: tuple[exp.Ordered, ...] = ()


def identify_rows(
    fields: list[JoinedField], select_parts: list[exp.Expr], columns: list[ColumnRef]
) -> None:
    """Each joined to-many field's rows identified, in their read and in the selection. Joined
    beside or above another field its rows are repeated by that field's, and each carries its
    number in its parent's list; otherwise every row is another element, and carries that it is
    one (an unmatched LEFT JOIN reads null)."""
    for joined in fields:
        if joined.cardinality != "one-to-many":
            continue
        assert joined.lateral is not None, "a to-many field joined row by row is joined laterally"
        rows = joined.lateral.this.this.this  # LATERAL (rows) alias
        repeated = any(
            other is not joined and not joined.path.startswith(f"{other.path}.") for other in fields
        )
        name = f"{ROW_ID}_{joined.alias}"
        value = row_number() if repeated else exp.Literal.number(1)
        rows.append("expressions", as_(value, name))
        select_parts.append(as_(col(name, joined.alias), name))
        columns.append(
            ColumnRef(
                alias=joined.alias,
                column=name,
                field_name=name,
                nested_in=joined.path,
                cardinality=joined.cardinality,
                row_id="number" if repeated else "row",
            )
        )


def without_row_ids(tree: exp.Expr) -> exp.Expr:
    """A copy of a statement that answers its rows themselves, not objects built of them (a
    result landed in a store): without the row identities it carries (REQ-2405). The number its
    rows are ordered by above a nested list's own order (#406) is the root's place in the answer:
    it is no column of the rows, and they stay in its order."""
    tree = tree.copy()
    placed = {
        order.expressions[0].this.name
        for order in tree.find_all(exp.Order)
        if len(order.expressions) > 1 and order.expressions[0].this.name.startswith(ROW_ID)
    }

    def stays(value: exp.Expr, name: str) -> bool:
        numbers = isinstance(value, exp.Alias) and isinstance(value.this, exp.Window)
        return not name.startswith(ROW_ID) or (numbers and name in placed)

    for read in tree.find_all(exp.Select):
        kept = [e for e in read.expressions if stays(e, e.alias_or_name)]
        if not kept:
            continue  # every field was left out (conditional_selection): a read selects something
        if len(kept) != len(read.expressions):
            read.set("expressions", kept)
        order = read.args.get("order")
        if order is not None:
            terms = [
                o
                for o in order.expressions
                if not o.this.name.startswith(ROW_ID) or o.this.name in placed
            ]
            read.set("order", exp.Order(expressions=terms) if terms else None)
    return tree


# --- Builders ------------------------------------------------------------------------------


#: A value a read of a related row gives to order by, and one carried beside the rows it orders.
READ_ORDER = "_order"
CARRIED_ORDER = "__provisa_order"


class RowOrder:  # REQ-202
    """The order of a list's rows, ``table``'s read under ``alias``: an order_by's terms, and the
    joins reading what they order by of the rows' related objects.

    Each to-one relationship the order_by names is one read of its target, joined for the ordering
    only: one row per join key -- the key and the values ordered by -- so the LEFT JOIN repeats
    none of the list's rows, and one with no related row orders by null. It reads the target as a
    selected field does (``grouped_read``), so governance applies the target's row rules and masks
    to it: a row is never placed by a value its reader is not shown. A relationship of the related
    object is a read nested in that object's."""

    def __init__(
        self,
        ctx: CompilationContext,
        table: TableMeta,
        alias: str,
        use_catalog: bool,
        sources: StatementSources,
    ) -> None:
        self.ctx = ctx
        self.table = table
        self.alias = alias
        self.use_catalog = use_catalog
        self.sources = sources
        self._related: dict[str, tuple[JoinMeta, RowOrder]] = {}
        #: The values the rows are read for, each once (a related object's order alone).
        self._values: list[exp.Expr] = []

    @property
    def _read_alias(self) -> str:
        return f"{self.alias}{READ_ORDER}"

    def terms(self, order_by: object) -> list[exp.Ordered]:  # object-ok: an order_by's value
        """``order_by``'s terms, over the rows with :meth:`joins` joined to them."""
        items = [order_by] if isinstance(order_by, dict) else order_by
        return _order_items(
            items,  # pyright: ignore[reportArgumentType]
            self.alias,
            self.table.table_id,
            self.ctx.exposed_to_physical,
            related=self._related_terms,
            written=self.ctx.written,
        )

    def _related_terms(self, field: str, order_by: dict) -> list[exp.Ordered]:
        if field not in self._related:
            join_meta = self.ctx.joins.get((self.table.type_name, field))
            if join_meta is None or join_meta.cardinality not in ("many-to-one", "one-to-one"):
                raise ValueError(f"order_by {field!r} is no to-one relationship of these rows")
            self.sources.add_table(join_meta.target)
            alias = f"{self.alias}_o{len(self._related) + 1}"
            rows = RowOrder(self.ctx, join_meta.target, alias, self.use_catalog, self.sources)
            self._related[field] = (join_meta, rows)
        _, rows = self._related[field]
        terms = rows.terms(order_by)
        for term in terms:
            if term.this not in rows._values:
                rows._values.append(term.this.copy())
            place = rows._values.index(term.this)
            term.set("this", col(f"{READ_ORDER}{place}", rows._read_alias))
        return terms

    def joins(self) -> list[exp.Join]:
        """The LEFT JOIN of each related object's read."""
        return [self._join(join_meta, rows) for join_meta, rows in self._related.values()]

    def _join(self, join_meta: JoinMeta, rows: RowOrder) -> exp.Join:
        target = table_node(join_meta.target, self.use_catalog, rows.alias)
        hop = junction_hop(
            join_meta,
            self.alias,
            rows.alias,
            self.use_catalog,
            self.sources,
            self.ctx,
            self.table.table_id,
        )
        if hop is not None:
            beside = hop.from_joins()
            keys = [(inner.copy(), outer.copy()) for inner, outer in hop.source_keys]
        else:
            beside = []
            outer, inner = join_sides(
                join_meta, self.alias, rows.alias, self.ctx, self.table.table_id
            )
            keys = [(inner, outer)]
        key_names = [f"{READ_KEY}{i}" for i in range(len(keys))]
        value_names = [f"{READ_ORDER}{i}" for i in range(len(rows._values))]
        first = exp.Window(
            this=exp.RowNumber(), partition_by=[inner.copy() for inner, _ in keys], over="OVER"
        )
        numbered = select(
            [
                *(as_(inner, name) for (inner, _), name in zip(keys, key_names)),
                *(as_(value.copy(), name) for value, name in zip(rows._values, value_names)),
                as_(first, READ_ROW),
            ],
            target,
            joins=[*beside, *rows.joins()],
        )
        read = select(
            [col(name) for name in (*key_names, *value_names)],
            subquery(numbered, READ_ROWS),
            where=exp.EQ(this=col(READ_ROW), expression=exp.Literal.number(1)),
        )
        on = [
            exp.EQ(this=col(name, rows._read_alias), expression=outer)
            for (_, outer), name in zip(keys, key_names)
        ]
        return left_join(subquery(read, rows._read_alias), all_of(on))

    def carried(self, terms: list[exp.Ordered]) -> tuple[list[exp.Expr], list[exp.Ordered]]:
        """The values of ``terms`` read of related objects, as columns the rows carry out of the
        select :meth:`joins` are joined in, and ``terms`` over the rows carrying them."""
        reads = {rows._read_alias for _, rows in self._related.values()}
        columns: list[exp.Expr] = []
        over: list[exp.Ordered] = []
        for term in terms:
            term = term.copy()
            if isinstance(term.this, exp.Column) and term.this.table in reads:
                name = f"{CARRIED_ORDER}{len(columns)}"
                columns.append(as_(term.this.copy(), name))
                term.set("this", col(name, self.alias))
            over.append(term)
        return columns, over


def joined_order(
    field_node: FieldNode,
    join_meta: JoinMeta,
    join_alias: str,
    variables: dict | None,
    ctx: CompilationContext,
    use_catalog: bool,
    sources: StatementSources,
) -> tuple[exp.Ordered, ...]:
    """The terms of a relationship field's order_by over its joined rows. They arrive in no order a
    join promises, so the statement's ORDER BY ends with each ordered field's terms, a field's
    before those of the fields nested in it (#406). What they order by of a related object the
    joined rows carry (``_lateral_join``)."""
    given = field_arg(field_node, "order_by", variables)
    if given is None:
        return ()
    rows = RowOrder(ctx, join_meta.target, join_alias, use_catalog, sources)
    return tuple(rows.carried(rows.terms(given))[1])


def _lateral_join(
    field_node: FieldNode,
    join_meta: JoinMeta,
    join_alias: str,
    src_expr: exp.Expr,
    collector: ParamCollector,
    variables: dict | None,
    use_catalog: bool,
    exposed_to_physical: dict | None = None,
    relationships: RelationshipConditions | None = None,
    column_types: dict[int, list[tuple[str, str]]] | None = None,
    hop: Hop | None = None,
    array_types: dict[int, dict[str, str]] | None = None,
    postgraphile_tables: frozenset[int] = frozenset(),
    where_values: dict[int, dict[str, WhereValues]] | None = None,
    virtual_columns: dict[int, dict[str, str]] | None = None,
) -> exp.Join:
    """The lateral join reading a relationship field's rows, ordered only where its order_by
    chooses them (a limit, an offset, a distinct_on): the statement's ORDER BY is what the joined
    rows are read in (``joined_order``), and the one sort where every row is read.

    ``relationships`` are the target's: a where stating a relationship's condition is compiled
    to EXISTS correlated with the target's rows, read here under the join's alias (REQ-2136).
    ``column_types`` types the where's comparison values (``sql_where._compile_where``), and
    ``array_types`` its typed array columns' (REQ-2398), ``postgraphile_tables`` the tables whose
    filter combines by PostGraphile's names (REQ-2398), ``where_values`` its enum columns' values
    (REQ-221), ``virtual_columns`` what each table's ``_name_`` and ``_domain_`` hold.
    ``hop`` is a junction-backed relationship's two hops (REQ-1586): the target's rows are those
    its junction rows correlated with the source name, read with the junction beside them, so
    every column of the target is read under the join's alias."""
    args = _field_args(field_node, variables)
    _tid = join_meta.target.table_id
    _e2p = exposed_to_physical or {}

    def written(table_id: int, stored: str) -> str:
        return stored if relationships is None else relationships.ctx.written(table_id, stored)

    # REQ-202: the target's rows are read beside those of the related objects they are ordered by.
    related_order = None
    if order_names_relationship(args.get("order_by")):
        if relationships is None:
            raise ValueError("an order_by a related object's fields needs the compilation context")
        related_order = RowOrder(
            relationships.ctx, join_meta.target, join_alias, use_catalog, relationships.sources
        )
    # Beside another table, a bare column could be that table's: the target's are qualified.
    qualifier = join_alias if hop is not None or related_order is not None else None
    if join_meta.target_expr is not None:
        side = join_meta.target_expr
        if relationships is not None:
            side = relationships.ctx.written_side(_tid, side)
        _lat_tgt_expr = aliased(side, join_alias)
    else:
        _lat_tgt_expr = join_column(
            qualifier,
            written(_tid, join_meta.target_column),
            join_meta.target_column_type,
            join_meta.source_column_type,
        )
    # A where naming a relationship correlates with the target's rows.
    related = (
        relationships is not None
        and "where" in args
        and where_names_relationship(args["where"], relationships.ctx, relationships.type_name)
    )
    # REQ-1163: a target read at its own time keeps it under the join's alias. The rows are always
    # read under it: the star is expanded by its table's alias, and a table with no alias of its
    # own expands under a physical name the statement's FROM no longer holds once it is renamed.
    target = relation(join_meta.target, use_catalog, field_node, variables, join_alias)
    distinct: list[exp.Expr] = []
    if "distinct_on" in args:
        distinct_cols = args["distinct_on"]
        if isinstance(distinct_cols, str):
            distinct_cols = [distinct_cols]
        distinct = [col(written(_tid, _e2p.get((_tid, c), c)), qualifier) for c in distinct_cols]
    star = exp.Star() if qualifier is None else star_of(join_alias)
    if hop is not None:
        joins = hop.from_joins()
        condition = hop.to_source.copy()
    else:
        joins = []
        condition = exp.EQ(this=_lat_tgt_expr, expression=src_expr)
    if "where" in args:
        where = _compile_where(
            args["where"],
            collector,
            join_alias if related else qualifier,
            virtual_columns.get(_tid) if virtual_columns is not None else None,
            _tid,
            exposed_to_physical,
            relationships if related else None,
            column_types,
            array_types,
            postgraphile_tables,
            where_values,
            written,
        )
        condition = exp.And(this=condition, expression=exp.Paren(this=where))
    order: list[exp.Ordered] = []
    if "order_by" in args:
        order_by_val = args["order_by"]
        if isinstance(order_by_val, dict):
            order_by_val = [order_by_val]
        if related_order is not None:
            order = related_order.terms(order_by_val)
            joins += related_order.joins()
        else:
            order = _order_items(
                order_by_val, qualifier, _tid, exposed_to_physical, written=written
            )
    carried = related_order.carried(order)[0] if related_order is not None else []
    if distinct:
        # The key ends the order; only a caller that gives no compilation context names none.
        key = table_key(relationships.ctx, _tid, qualifier) if relationships is not None else []
        order = distinct_order(distinct, order, key)
    limit = None
    limit_value = args.get("limit", join_meta.default_limit)
    if limit_value is not None:
        limit = param(collector, limit_value, NonNegativeInt("limit"))
    offset = None
    if "offset" in args:
        offset = param(collector, args["offset"], NonNegativeInt("offset"))
    rows = select(
        [star, *carried],
        target,
        joins=joins,
        where=condition,
        order=order if limit is not None or offset is not None or distinct else None,
        limit=limit,
        offset=offset,
        distinct=distinct_on(distinct) if distinct else None,
    )
    # As the reader reads ``LATERAL (...) "alias"``: the alias is the lateral's, not its subquery's.
    lateral = exp.Lateral(
        this=exp.Subquery(this=rows), view=False, outer=False, alias=table_alias(join_alias)
    )
    return left_join(lateral, exp.true())


def object_fields(sels, names: StoredNames | None = None) -> Fields:
    """The fields the selections ``sels`` read inside an object column, each by the name ``names``
    says the value holds it under, by the selected one where it says none."""
    fields: Fields = []
    for ss in sels:
        if isinstance(ss, FieldNode):
            held, below = stored_name(names, ss.name.value)
            inside = object_fields(ss.selection_set.selections, below) if ss.selection_set else None
            fields.append((ss.alias.value if ss.alias else ss.name.value, held, inside))
    return fields


def _extract_json_blob_kv(sels, blob_base: exp.Expr) -> list[exp.JSONKeyValue]:
    """KEY/VALUE pairs extracting the selected fields from a JSON blob column, at any depth."""
    return object_pairs(object_fields(sels), blob_base)


def object_value(selections, column: exp.Expr) -> exp.Expr:
    """An object column's value: a JSON object of the fields ``selections`` reads inside it, null
    where the column is, as a row's own object column answers."""
    return exp.Case(
        ifs=[exp.If(this=exp.Is(this=column.copy(), expression=exp.Null()), true=exp.Null())],
        default=json_object(_extract_json_blob_kv(selections, column)),
    )


def _build_rel_json_kv(
    selections,
    ctx: CompilationContext,
    type_name: str,
    table_meta: TableMeta,
    table_alias: str,
    use_catalog: bool,
    alias_counter: int,
    sources: StatementSources,
    variables: dict | None,
    joins: list[exp.Join],
    built: BuiltJson | None = None,
    key_prefix: str = "",
    *,
    collector: ParamCollector,
) -> tuple[list[exp.JSONKeyValue], int]:
    """Build the KEY/VALUE pairs of json_object(KEY k VALUE v, ...) for a relationship.

    Returns (pairs, alias_counter). A nested relationship is its own grouped read
    (``grouped_read``), left-joined to ``table_alias``'s rows by appending to ``joins``; its value is
    the read's column. SQL-standard json_object, which sqlglot transpiles to the engine.
    ``built`` collects what the object holds, and the key paths (under ``key_prefix``) whose value
    is JSON an engine may embed as text: a nested relationship, a declared object -- each always an
    object, an array or null, so a string there is the engine's text of one (REQ-1867,
    ColumnRef.json_text).
    A json or jsonb column is not among them: the engine embeds it as the JSON it is, a JSON
    string included.
    """
    kv_pairs: list[exp.JSONKeyValue] = []
    for sel in selections:
        if not isinstance(sel, FieldNode):
            continue
        name = sel.name.value
        key = sel.alias.value if sel.alias else name
        join_key = (type_name, name)

        if join_key in ctx.joins:
            if not sel.selection_set:
                continue
            sub_join_meta = ctx.joins[join_key]
            sub_alias = f"t{alias_counter}"
            alias_counter += 1
            sources.add_table(sub_join_meta.target)
            sub_src, sub_tgt = join_sides(
                sub_join_meta, table_alias, sub_alias, ctx, table_meta.table_id
            )
            sub_value, sub_join, alias_counter = grouped_read(
                sel,
                sub_join_meta,
                ctx,
                sub_alias,
                sub_src,
                sub_tgt,
                junction_hop(
                    sub_join_meta,
                    table_alias,
                    sub_alias,
                    use_catalog,
                    sources,
                    ctx,
                    table_meta.table_id,
                ),
                use_catalog,
                alias_counter,
                sources,
                variables,
                built=built,
                key_prefix=f"{key_prefix}{key}.",
                collector=collector,
            )
            joins.append(sub_join)
            if built is not None:
                built.text.add(f"{key_prefix}{key}")
            kv_pairs.append(key_value(key, sub_value))
        else:
            if sel.selection_set and (table_meta.table_id, name) in ctx.gql_json_columns:
                value = object_value(sel.selection_set.selections, col(name, table_alias))
                kv_pairs.append(key_value(key, value))
                if built is not None:
                    built.text.add(f"{key_prefix}{key}")
                    built.checked = True
            elif name == "__typename":  # the object's GraphQL type, not a column
                kv_pairs.append(key_value(key, str_value(type_name)))
            else:
                phys_col = ctx.exposed_to_physical.get((table_meta.table_id, name), name)
                sql_col = ctx.physical_to_sql.get((table_meta.table_id, phys_col), phys_col)
                value = json_member(ctx, table_meta, phys_col, col(sql_col, table_alias), built)
                if built is not None and holds_decimals(ctx, table_meta.table_id, phys_col):
                    built.decimals.add(f"{key_prefix}{key}")
                kv_pairs.append(key_value(key, value))

    return kv_pairs, alias_counter


def json_member(
    ctx: CompilationContext,
    table: TableMeta,
    physical: str,
    column: exp.Column,
    built: BuiltJson | None = None,
) -> exp.Expr:
    """``column``, which reads ``table``'s registered ``physical``, as a JSON object's value:
    marked with its type where the engine is to spell it as the top level does
    (``transpiler.json_member``: a decimal, a date, a timestamp, binary, a float ...), so it reads
    alike at every depth and on every engine (REQ-1867, REQ-2171). ``built`` is told its type."""
    data_type = registered_type(ctx, table.table_id, physical)
    if built is not None:
        built.member(data_type)
    array = ctx.array_columns.get(table.table_id, {}).get(physical)
    if array is not None:
        if built is not None and holds_decimals(ctx, table.table_id, physical):
            built.parsed = True
        kind = array_kind(array, exact=ctx.exact_decimals)
        return column if kind is None else member_marker(column, kind)
    named = (table.schema_name.lower(), table.table_name.lower())
    name = physical.lower()
    subtype = ctx.subtype_columns.get(named, {}).get(name) or ctx.read_columns.get(named, {}).get(
        name
    )
    kind = member_kind(data_type, subtype)
    if kind == "numeric" and not ctx.exact_decimals:
        kind = DIGITS  # REQ-2171: the number of its digits, which PostgreSQL writes unformatted
    return column if kind is None else member_marker(column, kind)


def holds_decimals(ctx: CompilationContext, table_id: int, physical: str) -> bool:
    """Whether the registered column is a decimal, or an array of them, whose digits an engine may
    hand over as a string while the answer writes them as a number (REQ-2171: exact decimals off).
    """
    if ctx.exact_decimals:
        return False
    array = ctx.array_columns.get(table_id, {}).get(physical)
    if array is not None:
        return array.split("(", 1)[0].split("[", 1)[0] == "numeric"
    registered = registered_type(ctx, table_id, physical)
    return registered is not None and numeric_size(registered) is not None


def json_decimals(ctx: CompilationContext, table_id: int, physical: str) -> frozenset[str]:
    """ColumnRef.json_decimals of a column answered as the JSON it holds: the value itself, for an
    array of decimals."""
    if (table_id, physical.lower()) not in ctx.json_columns:
        return frozenset()
    return frozenset({""}) if holds_decimals(ctx, table_id, physical) else frozenset()


#: A list field with no rows is [], never null: json_agg of no rows is NULL (#286). Each engine's
#: transpile reads this literal as an empty JSON array (Trino: transpile.py).
EMPTY_JSON_LIST = "CAST('[]' AS JSON)"

#: The columns of a relationship's grouped read (``grouped_read``): its join key, one per key column
#: (_key0, _key1, ...), and the field's JSON value.
READ_KEY = "_key"
READ_VALUE = "_value"
#: The columns a Cypher walk's relations hold JSON objects in (gql.written_walk): the node a walk
#: stands at, the one its last hop left, and that hop's relationship's properties. A JSON object
#: that has one as a member holds it as the JSON it is.
NODE_VALUE = "__node"
NODE_VALUE_FROM = "__node_from"
EDGE_PROPERTIES = "__rel_properties"
JSON_VALUES = frozenset({NODE_VALUE, NODE_VALUE_FROM, EDGE_PROPERTIES})
#: The columns of a walk's rows that hold the keys of its last relationship's two nodes, as text.
EDGE_ENDS = frozenset({"__rel_start", "__rel_end"})
#: What the name of a walk's relation starts with, and the most ways through the model a walk over
#: nodes of several types is written out for (gql.written_walk): past it, it is one recursion. Hops
#: are shared by the ways over them, so cost follows MOST_TAKEN: the demo's walk of 525 ways over
#: 103 relationships took 22 s in CI, and its walk of 3,056 over 161 took 35 s.
WALK = "_traverse_"
MOST_WAYS = 3000
#: The most ways a walk joined flat is looked for over (gql.written_walk.ways_between): each is
#: written there as joins of its own.
MOST_JOINED = 500
#: The most relationships such a walk is written out over, each counted at every hop that may take
#: it. What a walk costs to check and plan follows them, not its ways: one of 64 is an eighth of
#: the request timeout (limits.request_timeout), and one of 200 under half of it.
MOST_TAKEN = 200
#: The rows a walk's relation is written from, by the name it reads them under.
WALKED_ROWS = "_at"


def recursing_walk(tree: exp.Expr) -> bool:
    """Whether ``tree`` holds a Cypher walk over several tables that is one recursion."""
    for cte in tree.find_all(exp.CTE):
        if cte.alias.startswith(WALK):
            read = list(cte.find_all(exp.Table))
            tables = {(t.catalog, t.db, t.name) for t in read if t.db}
            if len(tables) > 1 and any(t.name == cte.alias and not t.db for t in read):
                return True
    return False


def is_walk_json(node: exp.Expr) -> bool:
    """Whether ``node`` is a column of a walk's rows that holds a JSON object (JSON_VALUES), or a
    choice between two of them: an end of a relationship its hop may take either way."""
    if isinstance(node, exp.Case):
        chosen = [i.args["true"] for i in node.args["ifs"]]
        return all(is_walk_json(v) for v in (*chosen, node.args.get("default")) if v is not None)
    return isinstance(node, exp.Column) and node.name in JSON_VALUES and node.table == WALKED_ROWS


def is_walk_key(node: exp.Expr) -> bool:
    """Whether ``node`` is a column of a walk's rows that holds a node's key as text (EDGE_ENDS)."""
    return isinstance(node, exp.Column) and node.name in EDGE_ENDS and node.table == WALKED_ROWS


#: A row's place among its key's rows, in a read that keeps the head of each key's rows, and the
#: derived table of those numbered rows.
READ_ROW = "_row"
READ_ROWS = "_rows"
#: A row's place among its key's rows of one distinct_on value: the first is the one kept.
READ_FIRST = "_first"


def empty_list_if_none(value: exp.Expr) -> exp.Coalesce:
    """``COALESCE(value, CAST('[]' AS JSON))``: a list field's value, [] for no rows."""
    return exp.Coalesce(this=value, expressions=[empty_json_list()])


def when_joined(node: exp.Expr, joined: exp.Expr | None) -> exp.Expr:
    """``node`` -- a value a joined row does not hold itself (a list nested in it, a literal) --
    null when no row joined: ``joined`` is its join's condition, null when the row is absent.
    The encoder answers a to-many row of nulls as no element, a to-one as null (J1218)."""
    if joined is None:
        return node
    return exp.Case(ifs=[exp.If(this=joined.copy(), true=node)])


#: A JSON object with no member: the answer of a field whose every selection was left out
#: (``conditional_selection``).
EMPTY_OBJECT = "{}"


def emptied_field(
    key: str,
    nested_in: str | None,
    cardinality: str | None,
    present: exp.Expr | None,
    select_parts: list[exp.Expr],
    columns: list[ColumnRef],
) -> None:
    """The column of a field whose every selection was left out: ``{}`` under ``key`` of the object
    at ``nested_in`` (of ``cardinality``), null where ``present`` does not hold (``when_joined``)."""
    path = key if nested_in is None else f"{nested_in}.{key}"
    name = path.replace(".", "__")
    select_parts.append(as_(when_joined(str_value(EMPTY_OBJECT), present), name))
    columns.append(
        ColumnRef(
            alias=None,
            column=name,
            field_name=key,
            nested_in=nested_in,
            cardinality=cardinality,
            json=True,
        )
    )


def _distinct_columns(
    args: dict, join_meta: JoinMeta, alias: str, ctx: CompilationContext
) -> list[exp.Expr]:
    """The columns a relationship field's distinct_on names, read under ``alias``."""
    given = args.get("distinct_on")
    if given is None:
        return []
    names = [given] if isinstance(given, str) else given
    table_id = join_meta.target.table_id
    return [
        col(ctx.written(table_id, ctx.exposed_to_physical.get((table_id, n), n)), alias)
        for n in names
    ]


def table_key(ctx: CompilationContext, table_id: int, alias: str | None) -> list[exp.Expr]:
    """The table's primary key columns, read under ``alias``; none for a table with no key."""
    return [col(ctx.written(table_id, pk), alias) for pk in ctx.pk_columns[table_id]]


def distinct_order(
    distinct: list[exp.Expr], order: list[exp.Ordered], key: list[exp.Expr]
) -> list[exp.Ordered]:
    """The whole order a distinct_on picks its rows in (REQ-213), whatever form reads it: the
    ``order`` asked for, the ``distinct`` columns it leaves out, then the rows' ``key``, so that
    rows the order ties are told apart and each form keeps the same one. The first terms of
    ``order`` must be the distinct columns, as PostgreSQL requires of a DISTINCT ON."""
    named = {c.sql() for c in distinct}
    terms: dict[str, exp.Ordered] = {}
    for term in order:
        terms.setdefault(term.this.sql(), term)  # a column sorts by its first term alone
    if not set(list(terms)[: len(named)]) <= named:
        raise ValueError("distinct_on columns must be the first columns of order_by")
    for column in [*distinct, *key]:
        terms.setdefault(
            column.sql(), exp.Ordered(this=column.copy(), desc=False, nulls_first=False)
        )
    return list(terms.values())


def _distinct_numbers(
    partition: list[exp.Expr], distinct: list[exp.Expr], order: list[exp.Ordered]
) -> list[exp.Expr]:
    """The numbers of a read that keeps one row per value of ``distinct`` (PostgreSQL's DISTINCT
    ON): each row's place among its key's rows of one value, in ``order`` (``_first``), and the
    value's place among its key's values (``_row``), which the leading terms of ``order`` sort.
    ``order`` is a ``distinct_order``: the distinct columns lead it."""
    leading = order[: len({c.sql() for c in distinct})]

    def ranked(function: exp.Expr, by: list[exp.Expr], terms: list[exp.Ordered]) -> exp.Window:
        held = exp.Order(expressions=[t.copy() for t in terms])
        return exp.Window(
            this=function, partition_by=[b.copy() for b in by], order=held, over="OVER"
        )

    return [
        as_(ranked(exp.DenseRank(), partition, leading), READ_ROW),
        as_(ranked(exp.RowNumber(), [*partition, *distinct], order), READ_FIRST),
    ]


def numbered_distinct(
    read: exp.Select, distinct: list[exp.Expr], order: list[exp.Ordered]
) -> exp.Select:
    """``read``'s rows (unordered, unlimited), one per value of ``distinct``: the first of each in
    ``order`` (a ``distinct_order``), and those in ``order`` too. The rows are numbered where they
    are read, so a column the read does not answer orders them, in a form every engine reads."""
    values = read.expressions
    numbers = _distinct_numbers([], distinct, order)
    kept: list[exp.Expr]
    if read.is_star:
        read.set("expressions", [*values, *numbers])
        kept = [exp.Star()]
    else:
        names = [f"_v{i}" for i in range(len(values))]
        named = list(zip(values, names, strict=True))
        read.set("expressions", [*(as_(v.unalias(), name) for v, name in named), *numbers])
        kept = [as_(col(name), v.output_name or name) for v, name in named]
    return select(
        kept,
        subquery(read, READ_ROWS),
        where=exp.EQ(this=col(READ_FIRST), expression=exp.Literal.number(1)),
        order=[exp.Ordered(this=col(READ_ROW), desc=False, nulls_first=False)],
    )


#: The longest ordered list whose limit is written in its statement (:func:`_kept_rows`).
STATED_LIMIT = 1000


def _kept_rows(
    args: dict, join_meta: JoinMeta, collector: ParamCollector, *, to_one: bool
) -> list[exp.Expr]:
    """What a read keeps of each key's numbered rows: the field's limit (or the relationship's
    default), its offset and its distinct_on. A to-one keeps one row. The values of a field that
    chooses its rows by more than a limit are bound, as a paged list's change with each read.

    REQ-2404: but the limit of a list that is only ordered, of at most ``STATED_LIMIT`` rows, is
    written in the statement. PostgreSQL takes a bound limit for a tenth of the rows, so it plans a
    short list again on every read; told the limit, it keeps one plan. A longer list's plan depends
    on its parent, and a filtered one's first plans can be slow ones, which each limit would pay."""
    chosen = {"order_by", "offset", "distinct_on"} & args.keys()

    def value(name: str) -> exp.Expr:
        whole = NonNegativeInt(name)
        if not chosen:
            return exp.Literal.number(whole(args[name]))
        if name == "limit" and chosen == {"order_by"} and "where" not in args:
            # Its size decides the form it takes, so it is the statement's own, bound or not.
            number = whole(args[name])
            short = number <= STATED_LIMIT
            return exp.Literal.number(number) if short else param(collector, number)
        return param(collector, args[name], whole)

    kept: list[exp.Expr] = []
    offset = value("offset") if "offset" in args else None
    place: exp.Expr = col(READ_ROW)
    if offset is not None:
        place = exp.Sub(this=place, expression=offset)
    if to_one:
        kept.append(exp.EQ(this=place, expression=exp.Literal.number(1)))
    elif "limit" in args:
        kept.append(exp.LTE(this=place, expression=value("limit")))
    elif join_meta.default_limit is not None:
        kept.append(exp.LTE(this=place, expression=exp.Literal.number(join_meta.default_limit)))
    if offset is not None and not to_one:
        kept.append(exp.GT(this=col(READ_ROW), expression=offset.copy()))
    if "distinct_on" in args:
        kept.append(exp.EQ(this=col(READ_FIRST), expression=exp.Literal.number(1)))
    return kept


#: Floating point types, as a source registers them.
_FLOATING = frozenset({"real", "float", "float4", "float8", "double", "double precision"})
#: The types a floating point value equals two of where they differ: a double equals every bigint
#: and every decimal it rounds to.
_ROUNDED = frozenset(
    {
        "tinyint",
        "smallint",
        "int2",
        "integer",
        "int",
        "int4",
        "bigint",
        "int8",
        "decimal",
        "numeric",
    }
)


def _compared_once(
    inner: exp.Expr, outer: exp.Expr, join_meta: JoinMeta
) -> tuple[exp.Expr, exp.Expr]:
    """A grouped read's key and the parent's value it equals, each a double where the other is
    one and it is a whole number or a decimal (REQ-2404): every engine compares the two as
    doubles, and grouped by its own type two keys that differ would each equal one parent's value,
    which would be answered twice. Grouped as the two compare, each value is one group."""
    kinds = {
        t.lower().split("(")[0].strip()
        for t in (join_meta.target_column_type, join_meta.source_column_type)
    }
    if not (
        isinstance(inner, exp.Column)
        and isinstance(outer, exp.Column)
        and kinds & _FLOATING
        and kinds & _ROUNDED
    ):
        return inner, outer
    return (
        _as_double(inner, join_meta.target_column_type),
        _as_double(outer, join_meta.source_column_type),
    )


def _as_double(side: exp.Expr, column_type: str) -> exp.Expr:
    if column_type.lower().split("(")[0].strip() in _FLOATING:
        return side
    return exp.Cast(this=side, to=exp.DataType.build("DOUBLE"))


def grouped_read(
    sel: FieldNode,
    join_meta: JoinMeta,
    ctx: CompilationContext,
    target_alias: str,
    src_expr: exp.Expr,
    tgt_expr: exp.Expr,
    hop: Hop | None,
    use_catalog: bool,
    alias_counter: int,
    sources: StatementSources,
    variables: dict | None,
    built: BuiltJson | None = None,
    key_prefix: str = "",
    *,
    collector: ParamCollector,
) -> tuple[exp.Expr, exp.Join, int]:
    """A relationship field as one grouped read of its target, joined back by key: every engine
    reads it so, none correlates a subquery with the outer row (#362).

    The read holds one row per join key -- the key and the field's JSON value -- so the LEFT
    JOIN that brings it to the source's rows repeats none of them, and a source row with no
    match reads NULL, as the subquery it replaces did:

    many-to-one, one-to-one → the head of each key's matched rows (ROW_NUMBER, as LIMIT 1
        took one), its json_object.
    one-to-many → json_agg(json_object(...)) of each key's rows; with a list cap (an explicit
        limit or the relationship's default), the first ``n`` of each key's rows (ROW_NUMBER),
        as LIMIT n took them. A key with no rows is no row of the read: the field is [].

    An order_by numbers each key's rows in its order, and the list is aggregated in that of the
    numbers (REQ-2404); an offset keeps the numbers past it; a distinct_on keeps the first row of
    each value (``_distinct_numbers``). So a list is one value of its parent's row whatever it
    takes, and the lists of one parent never multiply one another's rows.

    The governed WHERE of the target moves with the read, as it governs every table reference.
    A junction-backed relationship (REQ-1586) reads its target beside its junction, keyed by the
    junction's source columns. Nested relationships are reads of their own, joined inside this
    one. Returns (the field's value, the LEFT JOIN that reads it, alias_counter)."""
    assert sel.selection_set is not None
    target = relation(join_meta.target, use_catalog, sel, variables, target_alias)
    from_joins: list[exp.Join] = []
    if hop is not None:
        from_joins = hop.from_joins()
        keys = [(inner.copy(), outer.copy()) for inner, outer in hop.source_keys]
    else:
        keys = [_compared_once(tgt_expr, src_expr, join_meta)]
    # REQ-2174: the field's where keeps the target's rows the read groups, as the lateral join
    # applied it; the target's columns are read under its alias (beside the junction and the
    # reads nested in it), and a relationship's condition is an EXISTS correlated with them.
    kept = None
    # An argument given null is one not given.
    args = {k: v for k, v in _field_args(sel, variables).items() if v is not None}
    if "where" in args:
        relationships = RelationshipConditions(
            ctx, join_meta.target.type_name, use_catalog, sources
        )
        related = where_names_relationship(args["where"], ctx, join_meta.target.type_name)
        kept = _compile_where(
            args["where"],
            collector,
            target_alias,
            ctx.virtual_columns.get(join_meta.target.table_id),
            join_meta.target.table_id,
            ctx.exposed_to_physical,
            relationships if related else None,
            ctx.aggregate_columns,
            ctx.array_columns,
            ctx.postgraphile_tables,
            ctx.where_values,
            ctx.written,
        )
    inner_joins: list[exp.Join] = []
    kv_pairs, alias_counter = _build_rel_json_kv(
        sel.selection_set.selections,
        ctx,
        join_meta.target.type_name,
        join_meta.target,
        target_alias,
        use_catalog,
        alias_counter,
        sources,
        variables,
        inner_joins,
        built=built,
        key_prefix=key_prefix,
        collector=collector,
    )
    jbo = json_object(kv_pairs)
    key_names = [f"{READ_KEY}{i}" for i in range(len(keys))]

    def keyed() -> list[exp.Expr]:
        return [as_(inner.copy(), name) for (inner, _), name in zip(keys, key_names)]

    def partition() -> list[exp.Expr]:
        return [inner.copy() for inner, _ in keys]

    def key_columns(table: str | None = None) -> list[exp.Expr]:
        return [col(name, table) for name in key_names]

    def rows_of(values: list[exp.Expr], **parts: object) -> exp.Select:  # object-ok: parts
        return select(
            values,
            target,
            joins=[*from_joins, *inner_joins],
            where=kept,
            **parts,  # pyright: ignore[reportArgumentType]
        )

    order: list[exp.Ordered] = []
    if "order_by" in args:
        ordering = RowOrder(ctx, join_meta.target, target_alias, use_catalog, sources)
        order = ordering.terms(args["order_by"])
        inner_joins += ordering.joins()
    distinct = _distinct_columns(args, join_meta, target_alias, ctx)

    def numbered() -> exp.Select:
        if distinct:
            key = table_key(ctx, join_meta.target.table_id, target_alias)
            numbers = _distinct_numbers(partition(), distinct, distinct_order(distinct, order, key))
        else:
            held = exp.Order(expressions=[o.copy() for o in order]) if order else None
            numbers = [
                as_(
                    exp.Window(
                        this=exp.RowNumber(), partition_by=partition(), order=held, over="OVER"
                    ),
                    READ_ROW,
                )
            ]
        return rows_of([*keyed(), as_(jbo, READ_VALUE), *numbers])

    cardinality = join_meta.cardinality
    to_one = cardinality in ("many-to-one", "one-to-one")
    if not to_one and cardinality != "one-to-many":
        raise ValueError(f"unhandled relationship cardinality {cardinality!r}")
    kept_rows = _kept_rows(args, join_meta, collector, to_one=to_one)
    if to_one:
        read = select(
            [*key_columns(), col(READ_VALUE)],
            subquery(numbered(), READ_ROWS),
            where=all_of(kept_rows),
        )
    elif kept_rows or order or distinct:
        listed: exp.Expr = col(READ_VALUE, READ_ROWS)
        if order or distinct:
            place = exp.Ordered(this=col(READ_ROW, READ_ROWS), desc=False, nulls_first=False)
            listed = exp.Order(this=listed, expressions=[place])
        read = select(
            [*key_columns(), as_(exp.JSONArrayAgg(this=listed), READ_VALUE)],
            subquery(numbered(), READ_ROWS),
            where=all_of(kept_rows) if kept_rows else None,
            group=key_columns(),
        )
    else:
        read = rows_of([*keyed(), as_(exp.JSONArrayAgg(this=jbo), READ_VALUE)], group=partition())
    read_alias = f"{target_alias}_read"
    on = all_of(
        [
            exp.EQ(this=col(name, read_alias), expression=outer)
            for (_, outer), name in zip(keys, key_names)
        ]
    )
    field_value: exp.Expr = col(READ_VALUE, read_alias)
    if cardinality == "one-to-many":
        field_value = empty_list_if_none(field_value)
    return field_value, left_join(subquery(read, read_alias), on), alias_counter


def _build_gql_selection(field_name: str, selection_set) -> str:
    """Serialize a GQL field + its selection_set back to a GQL selection string."""

    def _sels(ss) -> str:
        parts = []
        for sel in ss.selections:
            if not isinstance(sel, FieldNode):
                continue
            sn = sel.name.value
            if sel.selection_set:
                parts.append(f"{sn} {{ {_sels(sel.selection_set)} }}")
            else:
                parts.append(sn)
        # A selection left empty is written as the one every object answers: GraphQL writes none.
        return " ".join(parts) if ss.selections else "__typename"

    return f"{field_name} {{ {_sels(selection_set)} }}"


def emit_json_columns(
    sels,
    json_base: exp.Expr,
    col_prefix: str,
    nesting: str,
    table_alias: str | None,
    cardinality: str | None,
    select_parts: list[exp.Expr],
    columns: list[ColumnRef],
) -> None:
    """A GraphQL OBJECT column stored as JSON, its sub-selections expanded recursively via
    ``->`` / ``->>``: one select column per leaf, named by its path."""
    if not sels:
        above, _, key = nesting.rpartition(".")
        held = exp.Not(this=exp.Is(this=json_base.copy(), expression=exp.Null()))
        emptied_field(key, above or None, cardinality, held, select_parts, columns)
        return
    for ss in sels:
        if not isinstance(ss, FieldNode):
            continue
        sn = ss.name.value
        sk = ss.alias.value if ss.alias else sn
        if ss.selection_set:
            emit_json_columns(
                ss.selection_set.selections,
                json_key(json_base.copy(), sn, scalar=False),
                f"{col_prefix}__{sn}",
                f"{nesting}.{sn}",
                table_alias,
                cardinality,
                select_parts,
                columns,
            )
        else:
            col_alias = f"{col_prefix}__{sn}"
            select_parts.append(as_(json_key(json_base.copy(), sn, scalar=True), col_alias))
            columns.append(
                ColumnRef(
                    alias=table_alias,
                    column=col_alias,
                    field_name=sk,
                    nested_in=nesting,
                    cardinality=cardinality,
                )
            )


# complexity-gate: allow-cc=32 reason="relocated verbatim from sql_gen.py; CC is the per-selection nested-relationship dispatch (column vs join vs lateral vs agg-subquery); decomposition is separately-tracked debt"
def _collect_nested_columns(
    selections,
    parent_alias: str,
    parent_type_name: str,
    parent_table: TableMeta,
    nesting_path: str,
    ctx: CompilationContext,
    select_parts: list[exp.Expr],
    columns: list[ColumnRef],
    join_clauses: list[exp.Join],
    sources: StatementSources,
    alias_counter: int,
    use_catalog: bool,
    collector: ParamCollector,
    variables: dict | None,
    cardinality: str | None = None,
    flat: bool = False,
    *,
    joined: exp.Expr | None = None,
    joined_fields: list[JoinedField],
) -> tuple[int, bool]:
    """Recursively collect columns and JOINs from nested selections. ``joined`` is the condition
    of the join reading ``parent_alias`` (``when_joined``); None for the root's own rows.
    ``joined_fields`` collects each field joined row by row."""
    has_lateral = False
    for nested_sel in selections:
        if not isinstance(nested_sel, FieldNode):
            continue
        nested_name = nested_sel.name.value
        nested_join_key = (parent_type_name, nested_name)

        if nested_join_key in ctx.joins:
            # This nested field is itself a relationship → add another JOIN
            nested_join_meta = ctx.joins[nested_join_key]
            nested_alias = f"t{alias_counter}"
            alias_counter += 1
            sources.add_table(nested_join_meta.target)

            src_expr = _source_side(nested_join_meta, parent_alias, parent_table.table_id, ctx)
            tgt_expr = _target_side(nested_join_meta, nested_alias, ctx)
            # REQ-1586: a junction-backed relationship reaches its rows through its junction.
            hop = junction_hop(
                nested_join_meta,
                parent_alias,
                nested_alias,
                use_catalog,
                sources,
                ctx,
                parent_table.table_id,
            )
            nested_joined = (
                hop.joined
                if hop is not None
                else exp.EQ(this=tgt_expr.copy(), expression=src_expr.copy())
            )
            nested_key = nested_sel.alias.value if nested_sel.alias else nested_name
            lateral: exp.Join | None = None
            _use_agg = not flat and not _joins_row_level_to_one(nested_sel, nested_join_meta, ctx)
            if (
                nested_join_meta.default_limit is not None or _has_lateral_force_args(nested_sel)
            ) and not _use_agg:
                # Each lateral join repeats its parent's rows: the root is limited before it.
                has_lateral = True
                lateral = _lateral_join(
                    nested_sel,
                    nested_join_meta,
                    nested_alias,
                    src_expr,
                    collector,
                    variables,
                    use_catalog,
                    ctx.exposed_to_physical,
                    RelationshipConditions(
                        ctx, nested_join_meta.target.type_name, use_catalog, sources
                    ),
                    ctx.aggregate_columns,
                    hop,
                    ctx.array_columns,
                    ctx.postgraphile_tables,
                    ctx.where_values,
                    ctx.virtual_columns,
                )
                join_clauses.append(lateral)
            elif _use_agg and nested_sel.selection_set:
                # One JSON value for the field, as at the root: a grouped read nesting its own
                # relationships at any depth (#286, #362).
                _built = BuiltJson()
                json_expr, read_join, alias_counter = grouped_read(
                    nested_sel,
                    nested_join_meta,
                    ctx,
                    nested_alias,
                    src_expr,
                    tgt_expr,
                    hop,
                    use_catalog,
                    alias_counter,
                    sources,
                    variables,
                    built=_built,
                    collector=collector,
                )
                join_clauses.append(read_join)
                json_alias = f"{nesting_path}.{nested_key}".replace(".", "__")
                # A to-one's read is null with its row; a list is [] for none, never null.
                if nested_join_meta.cardinality == "one-to-many":
                    json_expr = when_joined(json_expr, joined)
                select_parts.append(as_(json_expr, json_alias))
                columns.append(
                    ColumnRef(
                        alias=nested_alias,
                        column=json_alias,
                        field_name=nested_key,
                        nested_in=nesting_path,
                        cardinality=cardinality,
                        **_built.stated(),
                    )
                )
            else:
                nested_from = relation(
                    nested_join_meta.target, use_catalog, nested_sel, variables, nested_alias
                )
                if hop is None:
                    join_clauses.append(
                        left_join(nested_from, exp.EQ(this=src_expr, expression=tgt_expr))
                    )
                else:
                    join_clauses.extend(hop.left_joins(nested_from))

            sub_path = f"{nesting_path}.{nested_key}"  # its response key, as the path
            if nested_sel.selection_set and not _use_agg:
                joined_fields.append(
                    JoinedField(
                        sub_path,
                        nested_alias,
                        nested_join_meta.cardinality,
                        lateral,
                        joined_order(
                            nested_sel,
                            nested_join_meta,
                            nested_alias,
                            variables,
                            ctx,
                            use_catalog,
                            sources,
                        ),
                    )
                )
                if is_emptied(nested_sel):
                    emptied_field(
                        nested_key,
                        nesting_path,
                        cardinality,
                        nested_joined,
                        select_parts,
                        columns,
                    )
                alias_counter, _child_lateral = _collect_nested_columns(
                    nested_sel.selection_set.selections,
                    nested_alias,
                    nested_join_meta.target.type_name,
                    nested_join_meta.target,
                    sub_path,
                    ctx,
                    select_parts,
                    columns,
                    join_clauses,
                    sources,
                    alias_counter,
                    use_catalog,
                    collector,
                    variables,
                    cardinality=nested_join_meta.cardinality,
                    flat=flat,
                    joined=nested_joined,
                    joined_fields=joined_fields,
                )
                has_lateral |= _child_lateral
        else:
            # Undeclared OBJECT field on a graphql_remote table — hydrate from remote endpoint
            if (
                nested_sel.selection_set
                and parent_table.source_type in types_with("forwards_nested_selection")
                and (parent_table.table_id, nested_name) not in ctx.gql_json_columns
            ):
                _gql_sel = _build_gql_selection(nested_name, nested_sel.selection_set)
                ctx.gql_json_columns.add((parent_table.table_id, nested_name))
                ctx.gql_remote_extra_selections.setdefault(parent_table.table_name, {})[
                    nested_name
                ] = _gql_sel
            # GQL OBJECT column stored as JSON — expand sub-selections recursively via -> / ->>
            if (
                nested_sel.selection_set
                and (parent_table.table_id, nested_name) in ctx.gql_json_columns
            ):
                emit_json_columns(
                    nested_sel.selection_set.selections,
                    col(nested_name, parent_alias),
                    nested_name,
                    f"{nesting_path}.{nested_name}",
                    parent_alias,
                    None,  # one object of the row, whatever the row's own cardinality
                    select_parts,
                    columns,
                )
                continue
            # Scalar column from the parent join
            nested_response_key = nested_sel.alias.value if nested_sel.alias else nested_name
            nested_phys = ctx.exposed_to_physical.get(
                (parent_table.table_id, nested_name), nested_name
            )
            nested_sql = ctx.physical_to_sql.get((parent_table.table_id, nested_phys), nested_phys)
            if nested_name == "__typename":  # the object's GraphQL type, not a column
                col_expr = when_joined(str_value(parent_type_name), joined)
                nested_sql = nested_response_key
            elif nested_phys in _VIRTUAL_COLS:
                _nvc = (ctx.virtual_columns.get(parent_table.table_id) or {}).get(nested_phys, "")
                col_expr = when_joined(str_value(_nvc), joined)
            else:
                col_expr = col(nested_sql, parent_alias)
            # Named by its response path (edges_out__target_term__id): the statement reads as the
            # answer it is, each level's columns told apart.
            path_alias = f"{nesting_path}.{nested_response_key}".replace(".", "__")
            select_parts.append(as_(col_expr, path_alias))
            columns.append(
                ColumnRef(
                    alias=parent_alias,
                    column=nested_sql,
                    field_name=nested_response_key,
                    nested_in=nesting_path,
                    cardinality=cardinality,
                    json=(parent_table.table_id, nested_phys.lower()) in ctx.json_columns,
                    json_decimals=json_decimals(ctx, parent_table.table_id, nested_phys),
                    integer=(parent_table.table_id, nested_phys.lower()) in ctx.integer_columns,
                    number=(parent_table.table_id, nested_phys.lower()) in ctx.number_columns,
                    data_type=registered_type(ctx, parent_table.table_id, nested_phys),
                )
            )
    return alias_counter, has_lateral
