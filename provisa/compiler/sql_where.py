# Copyright (c) 2026 Kenneth Stott
# Canary: 8dbd2b8b-4354-4af2-a56d-8690d9488a23
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""WHERE/ORDER BY compilation and field-argument helpers for sql_gen.

Leaf layer: turns GraphQL field args into SQL WHERE/ORDER BY fragments and
extracts limit/offset/lateral-force flags. No dependency on sql_gen or
sql_selection.
"""

from __future__ import annotations

import fnmatch as _fnmatch
import re as _re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import sqlglot.expressions as exp
from graphql import (
    BooleanValueNode,
    EnumValueNode,
    FieldNode,
    FloatValueNode,
    IntValueNode,
    ListValueNode,
    ObjectValueNode,
    StringValueNode,
    VariableNode,
)

from provisa.compiler.naming import compiled_operator, compiled_order_direction
from provisa.compiler.params import ParamCollector
from provisa.compiler.sql_literals import sql_literal
from provisa.compiler.sql_types import (
    CompilationContext,
    JoinMeta,
    StatementSources,
    key_list,
)
from provisa.compiler.sql_rewrite import (
    _join_column_expr,
    join_equality,
    join_operand,
    _q,
    _sql_str_literal,
    _table_ref,
)


_VIRTUAL_COLS = frozenset({"_name_", "_domain_"})
#: meta.registered_tables' virtual column: each registration's table name as queried, the value
#: its table's _name_ holds (compiler.context._register_meta_synthetic_joins).
META_QUERY_NAME = "table_query_name"
#: The virtual columns: served with a table to every role that reads it, as GraphQL serves them,
#: and answered by the lowering (sql_rewrite._lower_virtual_columns), never by the source.
SERVED_WITH_EVERY_TABLE = _VIRTUAL_COLS | {META_QUERY_NAME}


def _parameter_of(argument: str, names: Mapping[str, str]) -> str:  # REQ-1986
    """The parameter (its column without ``_nf_``) a native argument fills. The schema names the
    argument by the parameter's alias where it has one, else its own name, and ``_<name>`` when
    ``<name>`` is also one of the field's own (schema_gen ``_build_native_filter_args``): each is
    a name the parameter is bound under (``names``, core.parameters.parameter_names)."""
    from provisa.core.parameters import NF_PREFIX, parameter_column, parameter_name

    column = parameter_column(names, argument)
    if column is None and argument.startswith("_"):
        # ``_<name>``: the name a parameter whose own is one of the field's is offered under.
        column = parameter_column(names, f"{NF_PREFIX}{argument[1:]}")
    if column is None:
        raise ValueError(f"argument {argument!r} is not a parameter of the table")
    return parameter_name({"column_name": column})


def native_args(args: dict, standard: frozenset[str], names: Mapping[str, str]) -> dict:  # REQ-1986
    """A root field's native arguments (a table's parameters, every argument but ``standard``),
    by parameter name. ``names``: every name the table's parameters are bound under
    (``CompilationContext.parameter_names``)."""
    return {_parameter_of(k, names): v for k, v in args.items() if k not in standard}


def native_arg_conditions(api_args: dict, alias: str | None = None) -> list[str]:  # REQ-1986
    """Each parameter (by name, from ``native_args``) as ``_nf_<name> = <literal>`` -- the
    predicate nf_extractor takes back out of the statement before the engine runs it, and the
    SQL/CQL preview shows."""
    conditions = []
    for k, v in api_args.items():
        col = _q(f"_nf_{k}")
        quoted_col = f"{_q(alias)}.{col}" if alias else col
        if isinstance(v, bool):
            lit = "TRUE" if v else "FALSE"
        elif isinstance(v, (int, float)):
            lit = str(v)
        else:
            lit = sql_literal(v, "postgres")
        conditions.append(f"{quoted_col} = {lit}")
    return conditions


# --- Build CompilationContext from SchemaInput ---


def _extract_value(
    node: object,  # object-ok: truly-any GraphQL AST value node
    variables: dict | None,
) -> object:  # object-ok: truly-any payload — GraphQL AST value nodes and Python primitives unified
    """Extract a Python value from a GraphQL AST value node."""
    if isinstance(node, StringValueNode):
        return node.value
    if isinstance(node, IntValueNode):
        return int(node.value)
    if isinstance(node, FloatValueNode):
        return float(node.value)
    if isinstance(node, BooleanValueNode):
        return node.value
    if isinstance(node, EnumValueNode):
        return node.value
    if isinstance(node, ListValueNode):
        return [_extract_value(v, variables) for v in node.values]
    if isinstance(node, ObjectValueNode):
        return {f.name.value: _extract_value(f.value, variables) for f in node.fields}
    if isinstance(node, VariableNode):
        var_name = node.name.value
        if variables and var_name in variables:
            return variables[var_name]
        raise ValueError(f"Variable ${var_name} not provided")
    raise ValueError(f"Unsupported value node type: {type(node).__name__}")


# --- WHERE clause compilation ---


_ISO_DATE_RE = _re.compile(
    r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?)?$"
)


def _timestamp_literal_or_param(
    val: object,  # object-ok: truly-any payload — caller may pass str, int, float, bool, None
    collector,
) -> str:  # object-ok: truly-any payload — caller may pass str, int, float, bool, None
    """Return a TIMESTAMP literal if val is an ISO date, otherwise a parameter.

    Accepts: 2000-01-01, 2000-01-01T00:00:00, 2000-01-01 00:00:00,
             2000-01-01T00:00:00Z, 2000-01-01T00:00:00+05:30
    With timezone → TIMESTAMP '...' WITH TIME ZONE
    Without → TIMESTAMP '...'
    """
    if isinstance(val, str) and _ISO_DATE_RE.match(val):
        normalized = val.replace("T", " ")
        # Check for timezone suffix
        tz_match = _re.search(r"(Z|[+-]\d{2}:?\d{2})$", normalized)
        if tz_match:
            tz = tz_match.group(1)
            base = normalized[: tz_match.start()].strip()
            if tz == "Z":
                tz = "UTC"
            return f"TIMESTAMP '{base} {tz}'"
        return f"TIMESTAMP '{normalized}'"
    return collector.add(val)


# A comparison value that arrives as text for a column whose registered type is one of these
# compares as that type: it is bound and cast to it in the statement. A text literal coerces to
# these implicitly on some engines; a bound text value does not on all (Trino has no varchar to
# timestamp, timestamptz, date or uuid comparison). The cast is the model's typing, so it is
# written in the semantic SQL; the native stage spells it per engine.
_TEXT_BOUND_CASTS = {
    "timestamp": "TIMESTAMP",
    "datetime": "TIMESTAMP",
    "timestamp with time zone": "TIMESTAMPTZ",
    "timestamptz": "TIMESTAMPTZ",
    "date": "DATE",
    "time": "TIME",
    "time with time zone": "TIMETZ",
    "timetz": "TIMETZ",
    "uuid": "UUID",
}
_TYPE_PRECISION_RE = _re.compile(r"\s*\([^)]*\)")
_ISO_T_SEPARATOR_RE = _re.compile(r"^(\d{4}-\d{2}-\d{2})T")


def text_cast(data_type: str | None) -> str | None:
    """The SQL type a text value compared with a column of registered ``data_type`` is cast to,
    or None when the column takes the value as it is (or its type is not known)."""
    if data_type is None:
        return None
    return _TEXT_BOUND_CASTS.get(_TYPE_PRECISION_RE.sub("", data_type.lower()).strip())


def exact_decimal_value(
    val: object,  # object-ok: truly-any payload — caller may pass str, int, float, bool, None
    data_type: str | None,
) -> Any:  # noqa: ANN401 -- the value as given (any filter value), or the Decimal its digits are
    """``val`` as a column of registered ``data_type`` takes it: a sized numeric is served and
    declared as the string of its exact digits (REQ-1961, amended 2026-11-23), and a string sent
    for one is the decimal those digits are, so it compares and writes as a number. Raises
    ValueError for a string that is not a finite decimal."""
    from provisa.core.numeric_type import numeric_size

    if not isinstance(val, str) or data_type is None or numeric_size(data_type) is None:
        return val
    try:
        return decimal_digits(val)
    except ValueError as refused:
        raise ValueError(f"{refused} for a {data_type} column") from None


def decimal_digits(val: str) -> Decimal:
    """The finite decimal the digits of ``val`` spell, as a sized numeric's filter value is read
    (REQ-1961). Raises ValueError for a string that is not a finite decimal."""
    try:
        exact = Decimal(val.strip())
    except InvalidOperation:
        raise ValueError(f"{val!r} is not a number") from None
    if not exact.is_finite():
        raise ValueError(f"{val!r} is not a finite number")
    return exact


def _comparison_value(
    val: object,  # object-ok: truly-any payload — caller may pass str, int, float, bool, None
    collector,
    cast_type: str | None,
) -> str:
    """The SQL a comparison value is compared as: bound and cast to ``cast_type`` when it is text
    for a typed column, else as ``_timestamp_literal_or_param`` reads it."""
    if cast_type is None or not isinstance(val, str):
        return _timestamp_literal_or_param(val, collector)
    if cast_type.startswith("TIMESTAMP"):
        # ISO 8601's 'T' separator is not accepted by every engine's text-to-timestamp cast.
        val = _ISO_T_SEPARATOR_RE.sub(r"\1 ", val)
    return f"CAST({collector.add(val)} AS {cast_type})"


def _compile_virtual_col_filter(
    vv: str,
    filter_obj: dict,
) -> list[str]:
    """Compile filter predicates for a virtual column against its compile-time value."""
    parts: list[str] = []
    for name, val in filter_obj.items():
        op = compiled_operator(name)  # REQ-194: Hasura's _eq is eq
        if op == "eq":
            parts.append("TRUE" if vv == str(val) else "FALSE")
        elif op == "neq":
            parts.append("TRUE" if vv != str(val) else "FALSE")
        elif op == "gt":
            parts.append("TRUE" if vv > str(val) else "FALSE")
        elif op == "gte":
            parts.append("TRUE" if vv >= str(val) else "FALSE")
        elif op == "lt":
            parts.append("TRUE" if vv < str(val) else "FALSE")
        elif op == "lte":
            parts.append("TRUE" if vv <= str(val) else "FALSE")
        elif op == "in":
            parts.append("TRUE" if vv in [str(v) for v in val] else "FALSE")
        elif op == "like":
            pattern = str(val).replace("%", "*").replace("_", "?")
            parts.append("TRUE" if _fnmatch.fnmatch(vv, pattern) else "FALSE")
        elif op == "ilike":  # REQ-2136
            pattern = str(val).lower().replace("%", "*").replace("_", "?")
            parts.append("TRUE" if _fnmatch.fnmatchcase(vv.lower(), pattern) else "FALSE")
        elif op == "is_null":
            parts.append("FALSE")
    return parts


def _compile_column_filter(
    col: str,
    filter_obj: dict,
    collector: ParamCollector,
    data_type: str | None = None,
) -> list[str]:
    """Compile filter predicates for a physical column expression. ``data_type`` is the column's
    registered type when known: a text value compared with a typed column is cast to its type
    (``text_cast``)."""
    cast_type = text_cast(data_type)
    parts: list[str] = []
    for name, val in filter_obj.items():
        op = compiled_operator(name)  # REQ-194: Hasura's _eq is eq
        if op in ("eq", "neq", "gt", "gte", "lt", "lte"):
            val = exact_decimal_value(val, data_type)
        elif op == "in":
            val = [exact_decimal_value(v, data_type) for v in val]
        if op == "eq":
            rhs = _comparison_value(val, collector, cast_type)
            parts.append(f"{col} = {rhs}")
        elif op == "neq":
            rhs = _comparison_value(val, collector, cast_type)
            parts.append(f"{col} != {rhs}")
        elif op == "gt":
            rhs = _comparison_value(val, collector, cast_type)
            parts.append(f"{col} > {rhs}")
        elif op == "gte":
            rhs = _comparison_value(val, collector, cast_type)
            parts.append(f"{col} >= {rhs}")
        elif op == "lt":
            rhs = _comparison_value(val, collector, cast_type)
            parts.append(f"{col} < {rhs}")
        elif op == "lte":
            rhs = _comparison_value(val, collector, cast_type)
            parts.append(f"{col} <= {rhs}")
        elif op == "in":
            placeholders = [
                collector.add(v)
                if cast_type is None or not isinstance(v, str)
                else _comparison_value(v, collector, cast_type)
                for v in val
            ]
            parts.append(f"{col} IN ({', '.join(placeholders)})")
        elif op == "like":
            placeholder = collector.add(val)
            parts.append(f"{col} LIKE {placeholder}")
        elif op == "ilike":  # REQ-2136: LIKE with case ignored, in every engine's SQL
            placeholder = collector.add(val)
            parts.append(f"LOWER({col}) LIKE LOWER({placeholder})")
        elif op == "is_null":
            parts.append(f"{col} IS NULL" if val else f"{col} IS NOT NULL")
        else:
            # A condition this compiler does not know (a relationship's, where none is taken) is
            # refused: dropping it would read wider than asked.
            raise ValueError(f"unsupported condition {op!r} on {col}")
    return parts


def join_exprs(  # REQ-2136
    join_meta: JoinMeta,
    source_alias: str,
    target_alias: str,
    ctx: CompilationContext,
    source_table_id: int,
) -> tuple[str, str]:
    """The two sides of a relationship's join condition: its source's value (a column of
    ``source_alias``, an expression, a constant or a virtual column) and its target's."""
    if join_meta.source_expr is not None:
        src = join_meta.source_expr.replace("{alias}", _q(source_alias))
    elif join_meta.source_constant is not None:
        src = (
            _sql_str_literal(join_meta.source_constant)
            if isinstance(join_meta.source_constant, str)
            else str(join_meta.source_constant)
        )
    elif join_meta.source_column in _VIRTUAL_COLS:
        _svc = (ctx.virtual_columns.get(source_table_id) or {}).get(join_meta.source_column, "")
        src = _sql_str_literal(_svc)
    elif join_meta.source_json_key:
        src = (
            f"CAST({_q(source_alias)}.{_q(join_meta.source_column)} AS JSON)"
            f"->>'{join_meta.source_json_key}'"
        )
    else:
        src = _join_column_expr(
            source_alias,
            join_meta.source_column,
            join_meta.source_column_type,
            join_meta.target_column_type,
        )
    if join_meta.target_expr is not None:
        tgt = join_meta.target_expr.replace("{alias}", _q(target_alias))
    elif join_meta.target_column in _VIRTUAL_COLS:
        _tvc = (ctx.virtual_columns.get(join_meta.target.table_id) or {}).get(
            join_meta.target_column, ""
        )
        tgt = _sql_str_literal(_tvc)
    else:
        tgt = _join_column_expr(
            target_alias,
            join_meta.target_column,
            join_meta.target_column_type,
            join_meta.source_column_type,
        )
    return src, tgt


@dataclass(frozen=True)
class JunctionHop:  # REQ-1586
    """A junction-backed relationship's two hops, as a join emitter writes them: its target rows
    read under ``target_alias`` are joined to the junction's rows (``via_ref``) on ``to_target``
    (and the junction's type, where it carries several), and those junction rows are correlated
    with the source's row on ``to_source``. Each target row is reached once per junction row
    naming it, as Cypher reaches it once per edge. ``joined`` holds exactly when a target row
    was reached: a target key column, never null where the junction's equality matched it."""

    via_ref: str
    to_target: str
    to_source: str
    joined: str
    #: Each junction column the source's row is matched on, with the source's value it equals
    #: (``to_source``'s pairs): the key a grouped read of the target is joined back by.
    source_keys: tuple[tuple[str, str], ...]
    #: The junction's own rows of this relationship's type; None where it carries one type.
    type_filter: str | None = None

    def _on_via(self, condition: str) -> str:
        return condition if self.type_filter is None else f"{condition} AND {self.type_filter}"

    def from_clause(self, target_from: str) -> str:
        """``target_from`` (the target under its alias) with the junction joined to it."""
        return f"{target_from} JOIN {self.via_ref} ON {self._on_via(self.to_target)}"

    def left_joins(self, target_from: str) -> str:
        """The junction left-joined to the source's row, then ``target_from`` to the junction:
        a source row with no junction row keeps its row, as a left join keeps one."""
        return (
            f"LEFT JOIN {self.via_ref} ON {self._on_via(self.to_source)}"
            f" LEFT JOIN {target_from} ON {self.to_target}"
        )


def junction_hop(  # REQ-1586
    join_meta: JoinMeta,
    source_alias: str,
    target_alias: str,
    use_catalog: bool,
    sources: StatementSources,
) -> JunctionHop | None:
    """``join_meta``'s two hops through its junction, the junction added to ``sources`` (so it
    is governed and routed as every table the statement reads); None for a relationship with no
    junction. The junction's keys pair positionally with the relationship's own (``key_list``);
    keys of unequal length are a malformed declaration and are refused."""
    via = join_meta.via
    if via is None:
        return None
    sources.add_table(via.table)
    via_alias = f"{target_alias}_via"
    va, ta = _q(via_alias), _q(target_alias)
    target_keys = key_list(join_meta.target_column)
    # REQ-1586: each pair cast as a foreign-key join's columns are (join_equality), where its two
    # types are not implicitly coercible: a keyed entity's integer key against its link row's text.
    to_target = exp.and_(
        *[
            join_equality(
                exp.column(v, table=via_alias, quoted=True),
                via_type,
                exp.column(t, table=target_alias, quoted=True),
                key_type,
            )
            for v, t, (via_type, key_type) in zip(
                via.target_columns, target_keys, via.target_types, strict=True
            )
        ]
    )
    type_filter = None
    if via.type_column:
        if via.type_value is None:
            raise ValueError(
                f"junction {via.table.table_name!r} has type column {via.type_column!r} "
                "but the relationship names no type value"
            )
        type_filter = f"{va}.{_q(via.type_column)} = {_sql_str_literal(via.type_value)}"
    # Each pair's two sides, cast as join_equality casts them, so the grouped read keyed by the
    # junction's side joins back to the source's side as the hop itself joined them.
    source_nodes = [
        (
            join_operand(exp.column(v, table=via_alias, quoted=True), via_type, key_type),
            join_operand(exp.column(s, table=source_alias, quoted=True), key_type, via_type),
        )
        for v, s, (via_type, key_type) in zip(
            via.source_columns,
            key_list(join_meta.source_column),
            via.source_types,
            strict=True,
        )
    ]
    to_source = exp.and_(*[exp.EQ(this=v, expression=s) for v, s in source_nodes])
    return JunctionHop(
        via_ref=f"{_table_ref(via.table, use_catalog)} {va}",
        to_target=to_target.sql(dialect="postgres"),
        to_source=to_source.sql(dialect="postgres"),
        joined=f"{ta}.{_q(target_keys[0])} IS NOT NULL",
        source_keys=tuple(
            (v.sql(dialect="postgres"), s.sql(dialect="postgres")) for v, s in source_nodes
        ),
        type_filter=type_filter,
    )


class RelationshipConditions:  # REQ-2136
    """A where's relationship conditions, for a where over ``type_name``'s rows read as
    ``alias``: each a row with a related row matching its own where, compiled to the row's key IN
    the keys of the relationship's target rows matching it (EXISTS through a junction). Every
    target read is added to the statement's ``sources``, and the subquery is governed as the rest
    of the statement is (stage2._govern_selects)."""

    def __init__(
        self,
        ctx: CompilationContext,
        type_name: str,
        use_catalog: bool,
        sources: StatementSources,
        counter: list[int] | None = None,
    ) -> None:
        self.ctx = ctx
        self.type_name = type_name
        self.use_catalog = use_catalog
        self.sources = sources
        # Shared by every level, so each EXISTS reads its target under its own alias.
        self.counter = counter if counter is not None else [0]

    def join(self, field: str) -> JoinMeta | None:
        return self.ctx.joins.get((self.type_name, field))

    def exists(
        self,
        join_meta: JoinMeta,
        where: dict,
        collector: ParamCollector,
        alias: str,
        table_id: int,
    ) -> str:
        self.counter[0] += 1
        inner = f"w{self.counter[0]}"
        target = join_meta.target
        self.sources.add_table(target)
        src, tgt = join_exprs(join_meta, alias, inner, self.ctx, table_id)
        deeper = RelationshipConditions(
            self.ctx, target.type_name, self.use_catalog, self.sources, self.counter
        )
        cond = _compile_where(
            where,
            collector,
            inner,
            self.ctx.virtual_columns.get(target.table_id),
            target.table_id,
            self.ctx.exposed_to_physical,
            deeper,
            self.ctx.aggregate_columns,
        )
        target_from = f"{_table_ref(target, self.use_catalog)} {_q(inner)}"
        # REQ-1586: a junction-backed relationship's related rows are those its junction names.
        hop = junction_hop(join_meta, alias, inner, self.use_catalog, self.sources)
        if hop is not None:
            return (
                f"EXISTS (SELECT 1 FROM {hop.from_clause(target_from)}"
                f" WHERE {hop.to_source} AND ({cond}))"
            )
        # The related rows' keys, not a correlated EXISTS: uncorrelated, PostgreSQL plans the
        # subquery once and hashes it. A correlated EXISTS it plans twice (as EXISTS and as the
        # hashed IN it may become), and each nested condition twice within each, so the ontology
        # view's reach filter (REQ-2174), nested a hop per level, took most of a second to plan at
        # four hops. The same truth as EXISTS: the null keys are left out (an equality never
        # matches them) and a null source key is FALSE (COALESCE), so NOT keeps the row as NOT
        # EXISTS does. ``cond`` is its conditions ANDed (_compile_where), so it needs no parens --
        # each level of nesting is a level of the parser's recursion too.
        return (
            f"COALESCE({src} IN (SELECT {tgt} FROM {target_from}"
            f" WHERE {tgt} IS NOT NULL AND {cond}), FALSE)"
        )


def _compile_where(
    where_obj: dict,
    collector: ParamCollector,
    alias: str | None,
    virtual_vals: dict[str, str] | None = None,
    table_id: int | None = None,
    exposed_to_physical: dict | None = None,
    relationships: RelationshipConditions | None = None,
    column_types: dict[int, list[tuple[str, str]]] | None = None,
) -> str:
    """Compile a where input object to a SQL WHERE clause fragment. A relationship's condition is
    compiled only where ``relationships`` is given (a root field's where, its rows aliased);
    elsewhere it is refused, never dropped. ``column_types`` is the context's
    ``aggregate_columns``: each table's columns with their registered types, by which a text value
    compared with a typed column is cast to its type."""
    parts: list[str] = []
    _e2p = exposed_to_physical or {}
    _types = dict(column_types.get(table_id, [])) if column_types and table_id is not None else {}

    for key, value in where_obj.items():
        if key == "_and":
            sub_parts = [
                _compile_where(
                    sub,
                    collector,
                    alias,
                    virtual_vals,
                    table_id,
                    exposed_to_physical,
                    relationships,
                    column_types,
                )
                for sub in value
            ]
            # None to hold: every row (REQ-2136, a where built from a view's state can be empty).
            parts.append(f"({' AND '.join(sub_parts)})" if sub_parts else "TRUE")
            continue
        if key == "_or":
            sub_parts = [
                _compile_where(
                    sub,
                    collector,
                    alias,
                    virtual_vals,
                    table_id,
                    exposed_to_physical,
                    relationships,
                    column_types,
                )
                for sub in value
            ]
            # None of which to hold: no row.
            parts.append(f"({' OR '.join(sub_parts)})" if sub_parts else "FALSE")
            continue

        if key == "_not":
            # Plain SQL NOT, as Hasura's: a comparison with a null stays null and keeps no row.
            inner = _compile_where(
                value,
                collector,
                alias,
                virtual_vals,
                table_id,
                exposed_to_physical,
                relationships,
                column_types,
            )
            parts.append(f"NOT ({inner})")
            continue

        join_meta = relationships.join(key) if relationships is not None else None
        if relationships is not None and join_meta is not None:
            if alias is None or table_id is None:
                raise ValueError(f"relationship condition {key!r} needs its rows aliased")
            parts.append(relationships.exists(join_meta, value, collector, alias, table_id))
            continue

        # Virtual column: resolve at compile time — no physical column exists
        if key in _VIRTUAL_COLS and virtual_vals is not None:
            vv = virtual_vals.get(key, "")
            parts.extend(_compile_virtual_col_filter(vv, value))
            continue

        # Column filter: map GQL name → physical name, then quote
        phys_key = _e2p.get((table_id, key), key) if table_id is not None else key
        col = _q(phys_key) if alias is None else f"{_q(alias)}.{_q(phys_key)}"
        parts.extend(_compile_column_filter(col, value, collector, _types.get(phys_key)))

    return " AND ".join(parts) if parts else "TRUE"


# --- ORDER BY compilation ---


_DIRECTION_SQL = {
    "asc": "ASC",
    "desc": "DESC",
    "asc_nulls_first": "ASC NULLS FIRST",
    "asc_nulls_last": "ASC NULLS LAST",
    "desc_nulls_first": "DESC NULLS FIRST",
    "desc_nulls_last": "DESC NULLS LAST",
}


#: Each direction's reverse, NULLS placement included: a backward page reads its rows this way.
_REVERSED_DIRECTION = {
    "asc": "desc",
    "desc": "asc",
    "asc_nulls_first": "desc_nulls_last",
    "asc_nulls_last": "desc_nulls_first",
    "desc_nulls_first": "asc_nulls_last",
    "desc_nulls_last": "asc_nulls_first",
}


def _compile_order_by(
    order_by_list: list[dict],
    alias: str | None,
    table_id: int | None = None,
    exposed_to_physical: dict | None = None,
    reverse: bool = False,
) -> str:
    """Compile order_by input list to SQL ORDER BY clause.

    Hasura v2 format: each item is {column_name: direction} where direction
    is one of: asc, desc, asc_nulls_first, asc_nulls_last, desc_nulls_first,
    desc_nulls_last. ``reverse`` writes each direction's reverse (REQ-218: a backward page).
    """
    parts: list[str] = []
    _e2p = exposed_to_physical or {}

    def _dir(given: str) -> str:
        direction = compiled_order_direction(given)  # REQ-194: graphql-default's DESC is desc
        return _REVERSED_DIRECTION.get(direction, direction) if reverse else direction

    for item in order_by_list:
        for col_name, direction in item.items():
            if isinstance(direction, dict):
                # Nested relationship order-by: { rel_field: { col: dir } }
                # Flatten one level — qualify with the relationship field name as alias.
                for nested_col, nested_dir in direction.items():
                    sql_dir = _DIRECTION_SQL.get(_dir(nested_dir))
                    if sql_dir is None:
                        raise ValueError(f"Unknown order direction: {nested_dir!r}")
                    parts.append(f"{_q(col_name)}.{_q(nested_col)} {sql_dir}")
                continue
            sql_dir = _DIRECTION_SQL.get(_dir(direction))
            if sql_dir is None:
                raise ValueError(f"Unknown order direction: {direction!r}")
            phys_col = (
                _e2p.get((table_id, col_name), col_name) if table_id is not None else col_name
            )
            col = _q(phys_col) if alias is None else f"{_q(alias)}.{_q(phys_col)}"
            parts.append(f"{col} {sql_dir}")
    return ", ".join(parts)


def where_names_relationship(  # REQ-2136
    where: object,  # object-ok: truly-any payload — a where argument value of any shape, checked by isinstance inside
    ctx: CompilationContext,
    type_name: str,
) -> bool:
    """Whether ``where`` (a where argument's value) states a relationship's condition, which
    reads the field's rows under an alias."""
    if isinstance(where, list):
        return any(where_names_relationship(w, ctx, type_name) for w in where)
    if not isinstance(where, dict):
        return False
    return any(
        (k in ("_and", "_or", "_not") and where_names_relationship(v, ctx, type_name))
        or (type_name, k) in ctx.joins
        for k, v in where.items()
    )


def _has_joins(field_node: FieldNode, ctx: CompilationContext, type_name: str) -> bool:
    """Check if any selected field is a relationship (requires JOIN)."""
    if not field_node.selection_set:
        return False
    for sel in field_node.selection_set.selections:
        if isinstance(sel, FieldNode):
            if (type_name, sel.name.value) in ctx.joins:
                return True
    return False


# Args a LATERAL join applies when a relationship field is joined row by row.
_LATERAL_FORCE_ARGS = frozenset({"where", "order_by", "offset", "distinct_on"})
# REQ-2174 (A CONNECTED ONTOLOGY GRAPH IS ONE QUERY): the args a grouped read (rel_read) cannot
# apply, so a field taking one is joined row by row. A grouped read applies a limit and a where
# itself: a where no longer joins the field and its ancestors as rows, whose sibling lists
# multiplied one another's rows (a depth-4 ontology neighbourhood never answered).
_GROUPED_READ_REFUSED_ARGS = frozenset({"order_by", "offset", "distinct_on"})


def _has_lateral_force_args(field_node: FieldNode) -> bool:
    return any(arg.name.value in _LATERAL_FORCE_ARGS for arg in field_node.arguments)


def _grouped_read_refuses(field_node: FieldNode) -> bool:
    """Whether ``field_node`` takes an argument only a LATERAL join applies."""
    return any(arg.name.value in _GROUPED_READ_REFUSED_ARGS for arg in field_node.arguments)


def _below_takes_lateral_args(
    field_node: FieldNode, ctx: CompilationContext, type_name: str
) -> bool:
    """Whether a relationship field anywhere below ``field_node`` (whose rows are of
    ``type_name``) takes an argument only a LATERAL join applies: the grouped reads (rel_read)
    apply a nested field's limit and where alone, so its ancestors are joined as the first level
    is (#285)."""
    if not field_node.selection_set:
        return False
    for sel in field_node.selection_set.selections:
        if not isinstance(sel, FieldNode):
            continue
        join_meta = ctx.joins.get((type_name, sel.name.value))
        if join_meta is None:
            continue
        if _grouped_read_refuses(sel) or _below_takes_lateral_args(
            sel, ctx, join_meta.target.type_name
        ):
            return True
    return False


def _joins_row_level_to_one(
    field_node: FieldNode, join_meta: JoinMeta, ctx: CompilationContext
) -> bool:
    """Whether the to-one field ``field_node`` reads, itself or down a chain of to-one fields, a
    table replicated row by row. REQ-1915 binds such a table as the target of a JOIN, and key
    pushdown fetches its rows only there, so the field is joined, not aggregated. A to-many field
    keeps its list aggregate and the statement is refused: joined rows collapse equal elements of
    a list (``serialize._serialize_with_one_to_many``)."""
    if join_meta.cardinality == "one-to-many":
        return False
    target = join_meta.target
    if target.table_id in ctx.row_level_tables:
        return True
    if not field_node.selection_set:
        return False
    for sel in field_node.selection_set.selections:
        if isinstance(sel, FieldNode):
            below = ctx.joins.get((target.type_name, sel.name.value))
            if below is not None and _joins_row_level_to_one(sel, below, ctx):
                return True
    return False


def _explicit_limit(field_node: FieldNode, variables: dict | None) -> int | None:
    for arg in field_node.arguments:
        if arg.name.value == "limit":
            val = _extract_value(arg.value, variables)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                return val
    return None


def _extract_non_negative_int(
    value: object,  # object-ok: truly-any payload — validated via isinstance checks inside body
    name: str,
) -> int:  # object-ok: truly-any payload — validated via isinstance checks inside body
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


def _field_args(field_node: FieldNode, variables: dict | None) -> dict:
    return {arg.name.value: _extract_value(arg.value, variables) for arg in field_node.arguments}
