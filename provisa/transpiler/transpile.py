# Copyright (c) 2026 Kenneth Stott
# Canary: 2af8ab62-fcda-4876-9364-1040f6919d99
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SQLGlot-based SQL transpilation (REQ-066, REQ-068).

Supports PG SQL → Trino, and PG SQL → any target dialect for direct execution.
"""

# Requirements: REQ-066, REQ-068, REQ-229

import dataclasses
import functools
import re
from collections.abc import Callable, Sequence
from typing import Any

import sqlglot
from sqlglot.dialects.postgres import Postgres

from provisa.compiler.cte_utils import (
    cte_in_scope,
    names_a_cte_in_scope,
    relation_named,
    relations_of,
    shown_to,
)
from provisa.core.cypher_refusal import (
    LIST_COMPARE_DEPTH,
    LIST_COMPARE_TOO_DEEP,
    RANGE_STEP_ZERO,
)
from provisa.core.pg_error import MARK, raised_text, raising
from provisa.transpiler import (
    bigquery_lists,
    bound_lists,
    clickhouse_case_fold,
    clickhouse_quantified,
    dialects,
    digests,
    distinct_rows,
    duckdb_quantified,
    function_macros,
    json_standard,
    keyword_calls,
    null_order,
    opengauss_bytea_like,
    opengauss_regexp,
    pg_forms_enum,
    pg_forms_geometric,
    pg_forms_type_io,
    pg_functions,
    pg_held_types,
    pg_money,
    pg_syntax,
    quantified_lists,
    row_numbers,
    sqlglot_ext,
    zoned_instants,
)
from provisa.transpiler.bind_style import (
    DOLLAR,
    BindStyle,
    BoundStatement,
    Written,
    bound_text,
    execute_immediate,
    written_once,
)
from provisa.transpiler import catalog_writers  # noqa: F401 -- the driver statements' writers
from provisa.transpiler.metadata_server_forms import SERVER_FORM_RAISE, marked_state
from provisa.transpiler.native_arrays import resolve_native_arrays
from provisa.transpiler.native_json import resolve_native_json
from provisa.transpiler.object_lists import resolve_object_lists
from provisa.transpiler.native_subtype import resolve_reads
from provisa.transpiler import sqlite_direct
from provisa.transpiler.nested_reads import (
    BUILDS_WITH_CALLS,
    COMPUTES_ONCE,
    GROUPED_ONLY,
    of_kept_parents,
    per_parent_row,
)
from provisa.transpiler.duckdb_json_once import json_written_once
from provisa.transpiler.duckdb_merge import once_per_row
from provisa.transpiler.kept_on_tree import kept_on
from provisa.transpiler.pg_forms_json import json_member
from provisa.transpiler.polyfill import ported as polyfill_ported
from provisa.transpiler.polyfill.notation import Refused
from provisa.transpiler.polyfill.regex import ENGINE_PATTERN
from provisa.transpiler.pg_literals import (
    ROOM,
    TIGHT,
    array_inputs,
    duckdb_eras,
    exact_inputs,
    numeric_operands,
    postgres_literals_tree,
)
from provisa.transpiler.pg_input_refusals import refuse_past_inputs
from provisa.transpiler.polyfill.duckdb_literals import refuse_past_stamps
from provisa.transpiler.shortest_steps import STEP_OBJECTS, each_step_read_once, holds_step_object
from provisa.transpiler import row_sample
from provisa.transpiler.row_fields import answered_rows_named
from provisa.transpiler.to_char import to_char_tree
from provisa.transpiler.typed_columns import TYPED_DIALECTS, ColumnTypes, typed
from provisa.transpiler.transpile_correlated import (
    rewrite_correlated_subqueries_for_trino,
)
import sqlglot.expressions as exp


# Valid SQLGlot write dialects for target sources
SUPPORTED_DIALECTS: set[str] = {
    "trino",
    "postgres",
    "mysql",
    "tsql",
    "duckdb",
    "snowflake",
    "bigquery",
    "clickhouse",
    "databricks",  # REQ-987: Databricks as a first-class federation engine (SQLGlot databricks dialect)
    "spark",  # Databricks/Spark SQL variant
}


#: The holes of a call's template (:func:`_called`), which its arguments take.
_ARGUMENT = "provisa_arg_{}_"


#: The hole of an aggregate's ORDER BY in a call's template (:func:`_call_template`).
_ORDER_HOLE = "provisa_order_"


@functools.cache
def _call_template(name: str, arity: int, ordered: bool) -> exp.Expr:
    """A call of ``name`` of ``arity`` holes, read once by PostgreSQL's parser: a function it reads
    by syntax of its own (Parser.FUNCTION_PARSERS: trim, substring, overlay, string_agg ...).
    ``ordered``: the call ends in an aggregate's ORDER BY, which the parser places where the
    function's node holds it (string_agg's round its value, not its delimiter)."""
    holes = ", ".join(_ARGUMENT.format(at) for at in range(arity))
    # REQ-913: template -- the hole of an aggregate's ORDER BY in the call's form.
    order = f" ORDER BY {_ORDER_HOLE}" if ordered else ""
    # REQ-913: template -- a call's form with holes, parsed once per name, arity and order.
    return sqlglot.parse_one(f"{name}({holes}{order})", read="postgres")


def _called(name: str, args: list[exp.Expr]) -> exp.Expr:
    """A call of ``name`` of ``args`` built as PostgreSQL's parser builds one written by name: its
    function's own node (``exp.func``), or, for a function read by syntax of its own, its
    template's (:func:`_call_template`). date_part names its field as a keyword where the
    statement writes it as a literal, as the parser does (``_parse_date_part``)."""
    upper = name.upper()
    if upper == "DATE_PART" and len(args) == 2:  # noqa: PLR2004
        part, value = args
        if isinstance(part, (exp.Column, exp.Literal)):
            part = exp.var(part.name.upper())
        return exp.Extract(this=part, expression=value)
    if upper in Postgres.Parser.FUNCTION_PARSERS:
        # An aggregate's ORDER BY is read as part of the last argument of an Anonymous call
        # (pg_catalog."string_agg"(v, d ORDER BY o)): the template places it as the parser does.
        order = args[-1] if args and isinstance(args[-1], exp.Order) else None
        if order is not None:
            args = [*args[:-1], order.this]
        holes = {_ARGUMENT.format(at): arg for at, arg in enumerate(args)}
        called = _grafted(_call_template(name, len(args), order is not None), **holes)
        if order is not None:
            placed = called.find(exp.Order)
            assert placed is not None, name  # the template was read with its ORDER BY
            placed.set("expressions", [o.copy() for o in order.expressions])
        return called
    return exp.func(name, *args, dialect="postgres")


_WITHIN_GROUP = re.compile(r"\bWITHIN\s+GROUP\b", re.IGNORECASE)


def _within_group_unqualified(said: str, tree: exp.Expr) -> exp.Expr:
    """``tree`` (``said`` its text) with each pg_catalog.f(...) WITHIN GROUP (...) the unqualified call (REQ-2167):
    sqlglot reads the qualified one as a column of table pg_catalog and writes its name quoted and
    upper-cased, pg_catalog."RANK", which names no function. PostgreSQL resolves an unqualified
    built-in in pg_catalog first, so the call is the same."""
    # REQ-913: walk-test, decides only the walk
    if _WITHIN_GROUP.search(said) is None or "pg_catalog" not in said.lower():
        return tree
    misread = [
        c
        for c in tree.find_all(exp.Column)
        if isinstance(c.this, exp.WithinGroup) and c.table.lower() == "pg_catalog"
    ]
    for column in misread:
        call = column.this
        if isinstance(call.this, exp.Anonymous):
            # Built as PostgreSQL's parser builds the call of its name (percentile_cont's own node).
            named = call.this
            call.set("this", _called(named.name.lower(), list(named.expressions)))
        column.replace(call)
    return tree


def transpile_to_trino(
    pg_sql: str | exp.Expr,
    *,
    generated: bool,
    utc_wall: dict[tuple[str, str, str], set[str]] | None = None,
    label_columns: dict[tuple[str, str], set[str]] | None = None,
) -> str:  # REQ-066, REQ-068
    """Transpile PostgreSQL-dialect SQL to Trino SQL. ``generated``: see :func:`transpile`.
    ``utc_wall`` (:func:`rewrite_instants_for_trino`) and ``label_columns``
    (:func:`rewrite_prometheus_labels_for_trino`): the engine's catalogs' own reads, where the
    statement runs on the engine."""
    tree = trino_lowered(
        pg_sql, generated=generated, utc_wall=utc_wall, label_columns=label_columns
    )
    return _written(tree, "trino", identifies("trino"))


def trino_lowered(
    pg_sql: str | exp.Expr,
    *,
    generated: bool,
    utc_wall: dict[tuple[str, str, str], set[str]] | None = None,
    label_columns: dict[tuple[str, str], set[str]] | None = None,
) -> exp.Expr:  # REQ-913
    """:func:`transpile_to_trino`'s tree, every step taken, ready to be written (:func:`written`).
    A tree ``pg_sql`` is this call's and is changed in place."""
    tree, said = _statement(pg_sql)
    if generated:
        tree = each_step_read_once(said, tree, "trino")
    tree = rewrite_correlated_subqueries_for_trino(tree)
    tree, _identify = _lowered(
        tree,
        said,
        "trino",
        pgvector=False,
        quote_identifiers=False,
        column_types=None,
        generated=generated,
        engine_kind=None,
        json_build_object=False,
    )
    tree = _trino_rewrites(tree)
    if utc_wall:
        tree = rewrite_instants_for_trino(tree, utc_wall)
    if label_columns:
        tree = rewrite_prometheus_labels_for_trino(tree, label_columns)
    return tree


def _trino_rewrites(tree: exp.Expr) -> exp.Expr:
    """``tree`` with what Trino has no function of written in its own (REQ-913: tree steps).

    Each is an ``Expression.transform`` or ``find_all`` walk. A Trino Generator TRANSFORMS entry
    (the writer-form mechanism, as semantic_dialect and pg_syntax use for one node's spelling) was
    considered and does not fit: these read a node's context (a COALESCE's default beside a list
    aggregate, a FILTER around one, a JSON object's value) and the routines head and the engine's
    own reads (rewrite_instants_for_trino) read what they wrote, so they run on the tree before
    it is written."""
    tree = row_numbers.unwindowed_laterals(tree)  # REQ-2405
    tree = _rewrite_epoch_of_timestamp_for_trino(tree)
    tree = _every_match_for_trino(tree)
    tree = _rewrite_json_build_object_for_trino(tree)
    tree = _rewrite_json_arrayagg_for_trino(tree)
    tree = _rewrite_empty_json_list_for_trino(tree)
    tree = _nested_json_for_trino(tree)
    tree = _rewrite_regex_backreferences_for_trino(tree)
    tree = _rewrite_json_size_for_trino(tree)
    tree = _parsed_json_items_for_trino(tree)
    return _rewrite_to_json_for_trino(tree)


def _every_match_for_trino(tree: exp.Expr) -> exp.Expr:
    """``tree`` with the 'g' flag taken off each REGEXP_REPLACE a form wrote after the grid's
    regexp_replace row read the statement's own (macaddr8_eq's, REQ-2167): Trino's three-argument
    REGEXP_REPLACE replaces every match, and it has no fourth. The text path dropped it where it
    read Trino's text back (REQ-913)."""
    for node in tree.find_all(exp.RegexpReplace):
        flag = node.args.get("modifiers")
        if isinstance(flag, exp.Literal) and flag.is_string and flag.this == "g":
            node.set("modifiers", None)
    return tree


def _engine_raise(raise_with: str, sqlstate: str, message: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """The engine's own error (``raise_with``: DuckDB's error, Trino's fail) with ``message``, a
    Cypher refusal's, under the mark that tells it is Provisa's (``pg_error.MARK``, REQ-2087)."""
    return exp.Anonymous(
        this=raise_with, expressions=[exp.Literal.string(raised_text(sqlstate, message))]
    )


#: The SQLSTATE each Cypher refusal is raised with, on every engine alike.
_RANGE_REFUSED, _TYPE_REFUSED, _DEPTH_REFUSED = "22023", "42804", "54001"


def _range_step(step: exp.Expression, raise_with: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """range_step(s), a range's step the query computes (expr_visitor): ``s``, or the engine's
    own error (``raise_with``: DuckDB's error, Trino's fail) where it is 0."""
    failed = _engine_raise(raise_with, _RANGE_REFUSED, RANGE_STEP_ZERO)
    return exp.Case(
        ifs=[exp.If(this=exp.EQ(this=step.copy(), expression=exp.Literal.number(0)), true=failed)],
        default=step,
    )


def _type_refused(message: exp.Expression, raise_with: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """type_refused('...'), a value of a kind a function refuses (expr_visitor: openCypher's
    TypeError): the engine's own error (``raise_with``: DuckDB's error, Trino's fail) with the
    message, raised where the branch holding it is reached."""
    return _engine_raise(raise_with, _TYPE_REFUSED, message.name)


def _json_field(value: exp.Expression, key: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """The JSON object ``value``'s field ``key``, null where it has none (Trino, DuckDB)."""
    return exp.Anonymous(
        this="json_extract", expressions=[value.copy(), exp.Literal.string(f"$.{key}")]
    )


def _json_has_keys(
    value: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
    *keys: str,
    field: Callable[[exp.Expression, str], exp.Expression] = _json_field,  # pyright: ignore[reportPrivateImportUsage]
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """True where the JSON object ``value`` holds every one of ``keys`` (read by ``field``)."""
    held = [exp.Not(this=exp.Is(this=field(value, k), expression=exp.Null())) for k in keys]
    return exp.and_(*held)  # pyright: ignore[reportReturnType]


def _json_order_key(
    value: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
    text: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
    *,
    field: Callable[[exp.Expression, str], exp.Expression] = _json_field,  # pyright: ignore[reportPrivateImportUsage]
    number: exp.Expression | None = None,  # pyright: ignore[reportPrivateImportUsage]
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """json_order_key(x), a JSON value's place in openCypher's order (expr_visitor): its kind --
    read from the first character of ``text``, its JSON text, and for an object from its keys --
    then its number, then its text.

    openCypher's orderability (Cypher Manual, "Ordering and comparison of values"; openCypher 9
    spec, "Orderability"), ascending: MAP, NODE, RELATIONSHIP, LIST, PATH, STRING, BOOLEAN,
    NUMBER, then null last. A node, a relationship and a path are each a JSON object, told from a
    map by the keys the result assembler (gql/assembler.py) and the PackStream
    encoder (rust/encoders/packstream, Values::dict) recognise them by. An
    object's field is read by ``field``; ``number`` is the value as a number, null for any other
    kind (by default its TRY_CAST to a double)."""
    first = exp.Anonymous(
        this="substr", expressions=[text, exp.Literal.number(1), exp.Literal.number(1)]
    )
    is_path = _json_has_keys(value, "nodes", "edges", field=field)
    is_rel = _json_has_keys(value, "type", "startNode", "endNode", field=field)
    is_node = exp.and_(
        _json_has_keys(value, "id", "label", "properties", field=field),
        exp.Is(this=field(value, "startNode"), expression=exp.Null()),
    )
    # Packstream tests a node, then a relationship, then a path; a path holds no node's keys.
    as_object = exp.Case(
        ifs=[
            exp.If(this=is_path, true=exp.Literal.number(4)),
            exp.If(this=is_rel, true=exp.Literal.number(2)),
            exp.If(this=is_node, true=exp.Literal.number(1)),
        ],
        default=exp.Literal.number(0),
    )
    ranks = [("[", 3), ('"', 5), ("t", 6), ("f", 6)]
    rank = exp.Case(
        this=first,
        ifs=[
            exp.If(this=exp.Literal.string("{"), true=as_object),
            *(exp.If(this=exp.Literal.string(c), true=exp.Literal.number(r)) for c, r in ranks),
        ],
        default=exp.Literal.number(7),
    )
    if number is None:
        number = exp.TryCast(this=value.copy(), to=exp.DataType.build("DOUBLE"))
    # A list's end before anything after it ([] before ['a'], ['a'] before ['a', 1]).
    ended = exp.Anonymous(
        this="replace",
        expressions=[
            text.copy(),
            exp.Literal.string("]"),
            exp.Anonymous(this="chr", expressions=[exp.Literal.number(1)]),
        ],
    )
    return exp.Anonymous(this="ROW", expressions=[rank, number, ended])


#: json_kind(x): a JSON value's kind as openCypher names it (expr_visitor), from the first
#: character of its JSON text.
_JSON_KIND_BY_FIRST = [
    ('"', "string"),
    ("[", "list"),
    ("{", "map"),
    ("t", "boolean"),
    ("f", "boolean"),
    ("n", "null"),
]


def _json_kind(text: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """json_kind(x), ``x``'s kind read from ``text``, its JSON text: string, list, map, boolean,
    null, else number; null for no value."""
    first = exp.Anonymous(
        this="substr", expressions=[text, exp.Literal.number(1), exp.Literal.number(1)]
    )
    return exp.Case(
        ifs=[
            exp.If(this=exp.Is(this=text.copy(), expression=exp.Null()), true=exp.Null()),
            *(
                exp.If(
                    this=exp.EQ(this=first.copy(), expression=exp.Literal.string(c)),
                    true=exp.Literal.string(k),
                )
                for c, k in _JSON_KIND_BY_FIRST
            ),
        ],
        default=exp.Literal.string("number"),
    )


#: The holes of the json_list_compare and json_items templates, which the call's values take.
_LEFT, _RIGHT, _VALUE = "provisa_left_", "provisa_right_", "provisa_value_"


def _grafted(template: exp.Expr, **values: exp.Expr) -> exp.Expr:
    """A copy of ``template`` with each hole (a column named in ``values``) that value."""
    return template.copy().transform(
        lambda n: values[n.name].copy() if isinstance(n, exp.Column) and n.name in values else n,
        copy=False,
    )


@functools.cache
def _json_list_compare_template(dialect: str) -> exp.Expr:
    """json_list_compare(provisa_left_, provisa_right_) as ``dialect`` computes it, parsed once
    (:func:`_json_list_compare`)."""
    duck = dialect == "duckdb"
    text = "CAST({} AS VARCHAR)" if duck else "json_format({})"
    scalar = "json_extract_string({}, '$')" if duck else "json_extract_scalar({}, '$')"
    items = "CAST({} AS JSON[])" if duck else "CAST({} AS ARRAY(JSON))"
    refuse = "error" if duck else "fail"
    too_deep = raised_text(_DEPTH_REFUSED, LIST_COMPARE_TOO_DEEP)

    def kind(value: str) -> str:
        # REQ-913: template -- authored once per dialect, never of a request's values.
        parsed = sqlglot.parse_one(text.format(value), read=dialect)
        return _json_kind(parsed).sql(dialect=dialect)  # pyright: ignore[reportArgumentType]

    def sign(a: str, b: str) -> str:
        # REQ-913: template -- authored once per dialect, never of a request's values.
        return f"CASE WHEN {a} < {b} THEN -1 WHEN {a} > {b} THEN 1 ELSE 0 END"

    def pair(a: str, b: str, depth: int) -> str:
        """-1, 0, 1, or 2 for a pair that cannot be compared."""
        ka, kb = kind(a), kind(b)
        # REQ-913: template -- authored once per dialect, never of a request's values.
        num = [f"CAST({scalar.format(v)} AS DOUBLE)" for v in (a, b)]
        txt = [scalar.format(v) for v in (a, b)]
        # REQ-913: template -- authored once per dialect, never of a request's values.
        boo = [f"CAST({scalar.format(v)} AS BOOLEAN)" for v in (a, b)]
        if depth == 0:
            # Written over the pair, so the engine does not fold the refusal away before the
            # branch is reached (DuckDB evaluates a constant error() at plan time).
            # REQ-913: template -- authored once per dialect, never of a request's values.
            nested = f"{refuse}('{too_deep}' || substr({text.format(a)}, 1, 0))"
        else:
            nested = lists(a, b, depth)
        # REQ-913: template -- authored once per dialect, never of a request's values.
        return (
            f"CASE WHEN {ka} = 'number' AND {kb} = 'number' THEN {sign(*num)} "
            f"WHEN {ka} = 'string' AND {kb} = 'string' THEN {sign(*txt)} "
            f"WHEN {ka} = 'boolean' AND {kb} = 'boolean' THEN {sign(*boo)} "
            f"WHEN {ka} = 'list' AND {kb} = 'list' THEN {nested} ELSE 2 END"
        )

    def lists(a: str, b: str, depth: int) -> str:
        arr_a, arr_b = items.format(a), items.format(b)
        p, c = f"_p{depth}", f"_c{depth}"
        # REQ-913: template -- authored once per dialect, never of a request's values.
        shorter = (
            f"CASE WHEN len({arr_a}) < len({arr_b}) THEN -1 "
            f"WHEN len({arr_a}) > len({arr_b}) THEN 1 ELSE 0 END"
            if duck
            else f"CASE WHEN cardinality({arr_a}) < cardinality({arr_b}) THEN -1 "
            f"WHEN cardinality({arr_a}) > cardinality({arr_b}) THEN 1 ELSE 0 END"
        )
        body = pair(f"{p}[1]", f"{p}[2]", depth - 1)
        if duck:
            # REQ-913: template -- authored once per dialect, never of a request's values.
            zipped = f"list_zip({arr_a}, {arr_b}, true)"
            # REQ-913: template -- authored once per dialect, never of a request's values.
            decided = (
                f"list_filter(list_transform({zipped}, LAMBDA {p} : {body}), LAMBDA {c} : {c} <> 0)"
            )
            # REQ-913: template -- authored once per dialect, never of a request's values.
            return f"list_extract(list_append({decided}, {shorter}), 1)"
        # REQ-913: template -- authored once per dialect, never of a request's values.
        zipped = (
            f"slice(zip({arr_a}, {arr_b}), 1, least(cardinality({arr_a}), cardinality({arr_b})))"
        )
        # REQ-913: template -- authored once per dialect, never of a request's values.
        decided = f"filter(transform({zipped}, {p} -> {body}), {c} -> {c} <> 0)"
        # REQ-913: template -- authored once per dialect, never of a request's values.
        return f"element_at(concat({decided}, ARRAY[{shorter}]), 1)"

    result = lists(_LEFT, _RIGHT, LIST_COMPARE_DEPTH)
    # REQ-913: template -- parsed once per dialect; its holes take the compared lists.
    return sqlglot.parse_one(f"NULLIF({result}, 2)", read=dialect)


def _json_list_compare(
    left: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
    right: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
    dialect: str,
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """json_list_compare(a, b), two JSON lists compared element by element (expr_visitor;
    openCypher 9, "Comparability and orderability"): -1, 0 or 1, null where the first element
    pair that differs cannot be compared. The first pair that is not equal decides; with every
    common pair equal the shorter list is smaller. A pair compares by value where both are
    numbers, both strings or both booleans, and recurses where both are lists; any other pair
    (two kinds, a null, a map) is incomparable. Each item is read by its own kind, never by one
    cast of the whole array. ``dialect`` is "duckdb" or "trino"."""
    template = _json_list_compare_template(dialect)
    return _grafted(template, **{_LEFT: left, _RIGHT: right})  # pyright: ignore[reportReturnType]


#: json_items(v) on each engine (translator, an UNWIND of a property held as JSON): the items of a
#: JSON list, any other value a list of itself, null an empty list; each item one JSON value.
_JSON_ITEMS = {
    "trino": (
        "CASE WHEN {v} IS NULL THEN CAST(ARRAY[] AS ARRAY(JSON)) "
        "WHEN json_array_length({v}) IS NOT NULL THEN CAST({v} AS ARRAY(JSON)) "
        "ELSE ARRAY[{v}] END"
    ),
    "duckdb": (
        "CASE WHEN {v} IS NULL THEN CAST([] AS JSON[]) "
        "WHEN json_type(CAST({v} AS JSON)) = 'ARRAY' THEN CAST(CAST({v} AS JSON) AS JSON[]) "
        "ELSE [CAST({v} AS JSON)] END"
    ),
    "postgres": (
        "ARRAY(SELECT json_array_elements(CASE WHEN json_typeof({v}) = 'array' THEN {v} "
        "ELSE json_build_array({v}) END) WHERE NOT {v} IS NULL)"
    ),
}


@functools.cache
def _json_items_template(dialect: str) -> exp.Expr:
    """json_items(provisa_value_) as ``dialect`` computes it, parsed once (:data:`_JSON_ITEMS`)."""
    # REQ-913: template -- parsed once per dialect; its hole takes the call's value.
    return sqlglot.parse_one(_JSON_ITEMS[dialect].format(v=f"({_VALUE})"), read=dialect)


def _json_items(
    value: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
    dialect: str,
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """json_items(value) as ``dialect`` computes it (:data:`_JSON_ITEMS`)."""
    return _grafted(_json_items_template(dialect), **{_VALUE: value})  # pyright: ignore[reportReturnType]


def _rewrite_json_size_for_trino(tree: exp.Expr) -> exp.Expr:
    """json_size(x), a JSON value's size (expr_visitor): a list's items, else a string's
    characters, as Trino reads them; and the IR's other JSON functions, in Trino's form."""

    def _sized(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.JSONKeys) or (
            isinstance(node, exp.Anonymous) and node.name.upper() == "JSON_KEYS"
        ):
            # A JSON object's keys (keys() of a map the client gives, expr_visitor).
            value = node.this if isinstance(node, exp.JSONKeys) else node.expressions[0]
            as_map = exp.Cast(
                this=value.copy(), to=exp.DataType.build("MAP(VARCHAR, JSON)", dialect="trino")
            )
            return exp.Anonymous(this="MAP_KEYS", expressions=[as_map])
        if isinstance(node, exp.Anonymous) and node.name.upper() == "RANGE_STEP":
            (step,) = node.expressions
            return _range_step(step, "fail")
        if isinstance(node, exp.Anonymous) and node.name.upper() == "TYPE_REFUSED":
            (message,) = node.expressions
            return _type_refused(message, "fail")
        if isinstance(node, exp.Anonymous) and node.name.upper() == "JSON_ORDER_KEY":
            (value,) = node.expressions
            return _json_order_key(
                value, exp.Anonymous(this="json_format", expressions=[value.copy()])
            )
        if isinstance(node, exp.Anonymous) and node.name.upper() == "JSON_KIND":
            (value,) = node.expressions
            return _json_kind(exp.Anonymous(this="json_format", expressions=[value.copy()]))
        if isinstance(node, exp.Anonymous) and node.name.upper() == "JSON_LIST_COMPARE":
            left, right = node.expressions
            return _json_list_compare(left, right, "trino")
        if isinstance(node, exp.Anonymous) and node.name.upper() == "JSON_ITEMS":
            (value,) = node.expressions
            return _json_items(value, "trino")
        if not (isinstance(node, exp.Anonymous) and node.name.upper() == "JSON_SIZE"):
            return node
        (value,) = node.expressions
        items = exp.Anonymous(this="json_array_length", expressions=[value.copy()])
        text = exp.Anonymous(
            this="json_extract_scalar", expressions=[value.copy(), exp.Literal.string("$")]
        )
        return exp.Coalesce(
            this=items, expressions=[exp.Anonymous(this="length", expressions=[text])]
        )

    return tree.transform(_sized, copy=False)


_BACKREFERENCE = re.compile(r"\\(\\|\d)")


def _rewrite_regex_backreferences_for_trino(tree: exp.Expr) -> exp.Expr:
    """A regexp_replace's replacement names a captured group as PostgreSQL writes it, \\1;
    Trino's writes it $1."""
    for node in tree.find_all(exp.RegexpReplace):
        replacement = node.args.get("replacement")
        if isinstance(replacement, exp.Literal) and replacement.is_string:
            written = _BACKREFERENCE.sub(
                lambda said: said.group() if said.group(1) == "\\" else f"${said.group(1)}",
                replacement.this,
            )
            node.set("replacement", exp.Literal.string(written))
    return tree


def _is_json_list_literal(node: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """'[]' as json: CAST('[]' AS JSON), or JSON_PARSE('[]') as the json forms write a json cast
    of a literal for Trino (pg_forms_json._cast)."""
    if isinstance(node, exp.Cast):
        literal, is_json = node.this, node.to.is_type(exp.DataType.Type.JSON)
    elif isinstance(node, exp.ParseJSON):
        literal, is_json = node.this, True
    else:
        return False
    return is_json and isinstance(literal, exp.Literal) and literal.this == "[]"


def _is_json_text_aggregate(node: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """A list field's aggregate as Trino holds it: json_format(...) text
    (_rewrite_json_arrayagg_for_trino), inline as a subquery, as the value column of the joined
    aggregate it was hoisted to (transpile_correlated: _grel_<n>._val), or as the value column of
    the compiler's grouped read of the field (sql_selection.rel_read: <alias>_read._value)."""
    from provisa.compiler.sql_selection import READ_VALUE

    value = node
    if isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select):
        selects = node.this.selects
        value = selects[0].unalias() if len(selects) == 1 else node
    if isinstance(value, exp.JSONFormat):
        return True
    if not isinstance(value, exp.Column):
        return False
    hoisted = value.name == "_val" and value.table.startswith("_grel_")
    return hoisted or (value.name == READ_VALUE and value.table.endswith("_read"))


def _rewrite_empty_json_list_for_trino(tree: exp.Expr) -> exp.Expr:
    """A list field's empty default (sql_selection.EMPTY_JSON_LIST, CAST('[]' AS JSON)) is
    '[]' for Trino: there the aggregate it defaults is json_format(...) text
    (_rewrite_json_arrayagg_for_trino), and Trino's CAST of text to JSON is a JSON string, not an
    array (#286). Only that default is rewritten: a statement's own json cast of '[]' stays json.
    The json forms have already written the cast as JSON_PARSE('[]') by the time this runs, so
    both forms are read."""

    def _transform(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        if isinstance(node, exp.Coalesce) and _is_json_text_aggregate(node.this):
            for default in node.expressions:
                if _is_json_list_literal(default):
                    default.replace(exp.Literal.string("[]"))
        return node

    return tree.transform(_transform, copy=False)


def _nested_json_for_trino(tree: exp.Expr) -> exp.Expr:
    """A relationship field nested in another's object (sql_selection.grouped_read), or a declared
    object in it, is the JSON it is, not a string of it: Trino holds either as text, which
    JSON_OBJECT embeds as a string unless told FORMAT JSON. So the answer's bytes are the engine's own (REQ-2404).
    So is a node a graph walk's rows hold, in the relationship that names it, and an object a path
    search's step holds (shortest_steps)."""
    from provisa.compiler.sql_selection import is_walk_json

    for pair in tree.find_all(exp.JSONKeyValue):
        value = pair.expression
        read = value.this if isinstance(value, exp.Coalesce) else value
        if (
            isinstance(value, exp.JSONObject)
            or (isinstance(read, exp.Column) and _is_json_text_aggregate(read))
            or holds_step_object(value)
            or is_walk_json(value)
        ):
            pair.set("expression", exp.FormatJson(this=value))
    return tree


def _rewrite_epoch_of_timestamp_for_trino(tree: exp.Expr) -> exp.Expr:
    """PostgreSQL reads the epoch of a timestamp without a time zone as UTC; Trino's TO_UNIXTIME
    reads it in the session's zone, so the same statement gave a different number by the
    coordinator's zone. Read at UTC, as PostgreSQL does: TO_UNIXTIME(WITH_TIMEZONE(ts, 'UTC'))
    (REQ-1494: a faked date or time is the same on every engine and in every zone). An EXTRACT
    of an epoch is the TO_UNIXTIME of its value as a TIMESTAMP, as Trino's generator writes it."""
    scales = {"EPOCH_MILLISECOND": 10**3, "EPOCH_MICROSECOND": 10**6, "EPOCH_NANOSECOND": 10**9}

    def _at_utc(stamp: exp.Expr) -> exp.Expr:
        return exp.Anonymous(this="WITH_TIMEZONE", expressions=[stamp, exp.Literal.string("UTC")])

    for node in list(tree.find_all(exp.Extract)):
        part = node.name
        if not part.startswith("EPOCH"):
            continue
        stamp = exp.cast(node.expression.copy(), to=exp.DataType.Type.TIMESTAMP.into_expr())
        epoch: exp.Expr = exp.TimeToUnix(this=_at_utc(stamp))
        if part in scales:
            epoch = exp.Mul(this=epoch, expression=exp.Literal.number(scales[part]))
        if node is tree:
            return epoch
        node.replace(epoch)
    for node in list(tree.find_all(exp.TimeToUnix)):
        arg = node.this
        if isinstance(arg, exp.Cast) and arg.to.this == exp.DataType.Type.TIMESTAMP:
            arg.replace(_at_utc(arg.copy()))
    return tree


def _utc_wall_outputs(
    select: exp.Select, utc_wall: dict[tuple[str, str, str], set[str]]
) -> dict[str, set[str]]:
    """Each FROM or JOIN item of ``select`` that holds a UTC-wall instant, by its alias, with the
    names it exposes them under: a table's declared columns, or the bare columns a derived table
    passes on from one -- a governed read (REQ-039) is a table inside its relation. A derived
    table's computed or masked output is no longer the column, and is not one of them."""
    outputs: dict[str, set[str]] = {}
    for source in [select.args.get("from_"), *(select.args.get("joins") or [])]:
        item = source.this if source is not None else None
        if isinstance(item, exp.Table) and item.args.get("catalog") is not None:
            key = (item.catalog, item.db.lower(), item.name.lower())
            if key in utc_wall:
                outputs[item.alias_or_name] = utc_wall[key]
        elif isinstance(item, exp.Subquery) and isinstance(item.this, exp.Select):
            inner = item.this
            below = _utc_wall_outputs(inner, utc_wall)
            only = next(iter(below)) if len(below) == 1 else ""
            passed = {
                expression.alias_or_name
                for expression in inner.expressions
                if isinstance(
                    column := (
                        expression.this if isinstance(expression, exp.Alias) else expression
                    ),
                    exp.Column,
                )
                and column.name in below.get(column.table or only, ())
            }
            if passed:
                outputs[item.alias_or_name] = passed
    return outputs


def rewrite_instants_for_trino(
    tree: exp.Expr, utc_wall: dict[tuple[str, str, str], set[str]]
) -> exp.Expr:  # REQ-2050
    """``tree`` with each output column that is an instant Trino reads as a plain TIMESTAMP written as
    ``with_timezone(col, 'UTC')``: the UTC wall time a MySQL-family TIMESTAMP or an Elasticsearch
    date arrives as, carried as the instant it is (trino_connectors.TRINO_INSTANT_AS_TIMESTAMP).

    ``utc_wall`` maps ``(catalog, schema, table)`` to such a table's declared-timestamptz columns
    (trino_connectors.trino_utc_wall_columns). Only the statement's outputs -- the outermost
    SELECT's items, each UNION branch's -- that are a bare column of such a table, directly or
    through a derived table that passes it on: a predicate, a join or an inner query reads the
    column as the connector gives it, so its pushdown stands. In place."""
    selects = [tree] if isinstance(tree, exp.Select) else []
    if isinstance(tree, exp.Union):
        selects = [s for s in tree.find_all(exp.Select) if s.find_ancestor(exp.Select) is None]
    for select in selects:
        sources = [select.args.get("from_")] + list(select.args.get("joins") or [])
        tables = _utc_wall_outputs(select, utc_wall)
        if not tables:
            continue
        only = next(iter(tables)) if len(sources) == 1 else None
        for item in list(select.expressions):
            column = item.this if isinstance(item, exp.Alias) else item
            if not isinstance(column, exp.Column):
                continue
            instants = tables.get(column.table or only or "")
            if not instants or column.name not in instants:
                continue
            zoned = exp.Anonymous(
                this="with_timezone", expressions=[column.copy(), exp.Literal.string("UTC")]
            )
            item.replace(exp.alias_(zoned, item.alias_or_name))
    return tree


def rewrite_prometheus_labels_for_trino(
    tree: exp.Expr, label_columns: dict[tuple[str, str], set[str]]
) -> exp.Expr:  # REQ-1730
    """Rewrite a registered prometheus label column to ``labels['<name>']``.

    Trino's prometheus connector has no table-description mechanism (verified directly against a
    live coordinator: only ``prometheus.uri``/``prometheus.http.additional-headers``/
    ``prometheus.read-timeout`` are real catalog properties) and exposes a FIXED per-metric schema
    — ``labels MAP(VARCHAR,VARCHAR), timestamp, value`` — with no per-label flat columns under any
    configuration. A registered label column (e.g. "job") compiles to a bare identifier everywhere
    else (DuckDB introspects prometheus directly and already exposes it as a flat column), so only
    Trino needs this rewrite — applied here, at the very last physical-SQL step, rather than
    anywhere upstream in the shared governed pipeline.

    ``label_columns`` maps ``(catalog, table)`` — exactly the pairs known to be prometheus,
    populated at registration time — to that table's label column names; every other table's
    columns pass through untouched. A single-table query need not alias its label references; a
    multi-table query needs the label qualified by that table's alias to disambiguate."""
    labelled: dict[int, set[str]] = {}  # each prometheus table read, by identity
    for tbl in tree.find_all(exp.Table):
        catalog = tbl.args.get("catalog")
        if catalog is None:
            continue
        labels = label_columns.get((catalog.name, tbl.name))
        if labels:
            labelled[id(tbl)] = labels
    if not labelled:
        return tree

    def _labels_of(column: exp.Column) -> set[str]:
        """The labels of the prometheus table ``column`` reads: the one it names where it stands
        (every governed relation reads its table by the same name, REQ-039), or, unqualified, the
        one its own SELECT reads."""
        if column.table:
            return labelled.get(id(relation_named(column)), set())
        select = column.find_ancestor(exp.Select)
        found = (
            []
            if select is None
            else [id(t) for t in relations_of(select) if id(t) in labelled and shown_to(t, column)]
        )
        return labelled[found[0]] if len(found) == 1 else set()

    for column in list(tree.find_all(exp.Column)):
        if isinstance(column.parent, exp.Bracket) or column.name not in _labels_of(column):
            continue
        column.replace(
            exp.Bracket(
                this=exp.Column(this=exp.to_identifier("labels"), table=column.args.get("table")),
                expressions=[exp.Literal.string(column.name)],
            )
        )
    return tree


def _is_json_object_text(node: object) -> bool:
    """Whether ``node`` is a JSON object as Trino's JSON_OBJECT answers it, which is text, or that
    object where a condition holds and null elsewhere."""
    if isinstance(node, exp.Case):
        values = [branch.args["true"] for branch in node.args["ifs"]]
        values += [node.args["default"]] if node.args.get("default") is not None else []
        given = [v for v in values if not isinstance(v, exp.Null)]
        return bool(given) and all(_is_json_object_text(v) for v in given)
    return isinstance(node, exp.JSONObject) or (
        isinstance(node, exp.Anonymous) and node.name.upper() == "JSON_OBJECT"
    )


def _parsed_json_items_for_trino(tree: exp.Expr) -> exp.Expr:
    """Each JSON object of a list cast to JSON[] (a path's nodes and relationships, REQ-348) parsed:
    Trino's JSON_OBJECT is text, and its CAST of text to JSON is a JSON string, not the object. An
    item is the object, or a column the statement names one by."""
    lists = [
        cast.this
        for cast in tree.find_all(exp.Cast)
        if isinstance(cast.this, exp.Array)
        and cast.to.this == exp.DataType.Type.ARRAY
        and [t.this for t in cast.to.expressions] == [exp.DataType.Type.JSON]
    ]
    if not lists:
        return tree
    named = {a.alias for a in tree.find_all(exp.Alias) if _is_json_object_text(a.this)}
    named |= STEP_OBJECTS
    for items in lists:
        items.set(
            "expressions",
            [
                exp.ParseJSON(this=item)
                if _is_json_object_text(item)
                or (isinstance(item, exp.Column) and item.name in named)
                else item
                for item in items.expressions
            ],
        )
    return tree


def _rewrite_to_json_for_trino(tree: exp.Expr) -> exp.Expr:
    """Replace to_json(x) with CAST(x AS JSON) for Trino.

    Trino has no to_json; its CAST(x AS JSON) already ENCODES a scalar/struct as a JSON value (the
    same semantics to_json gives on Postgres/DuckDB). The Cypher map-literal path emits to_json so the
    parse-semantics engines (Postgres/DuckDB) encode bare strings correctly; here it maps back to the
    Trino spelling.

    A to_json that is a JSON object's value is its JSON text marked FORMAT JSON: Trino's
    JSON_OBJECT casts a value of type JSON to varchar, which no array or object survives, and reads
    text marked FORMAT JSON as the JSON it holds (REQ-2176: a session node's labels)."""

    def _transform(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        value = node.expression if isinstance(node, exp.JSONKeyValue) else None
        if (
            isinstance(value, exp.Anonymous)
            and value.name.upper() == "TO_JSON"
            and len(value.expressions) == 1
        ):
            encoded = exp.Cast(
                this=value.expressions[0].transform(_transform),
                to=exp.DataType(this=exp.DataType.Type.JSON),
            )
            return exp.JSONKeyValue(
                this=node.this,
                expression=exp.FormatJson(this=exp.JSONFormat(this=encoded, is_json=True)),
            )
        if isinstance(node, exp.Anonymous) and node.name.upper() == "TO_JSON":
            if len(node.expressions) == 1:
                # Recurse into the argument: sqlglot's transform walks pre-order and does not
                # revisit a replaced node's children, so a nested to_json (map literal inside a
                # map literal) would otherwise reach Trino unrewritten.
                return exp.Cast(
                    this=node.expressions[0].transform(_transform),
                    to=exp.DataType(this=exp.DataType.Type.JSON),
                )
        return node

    return tree.transform(_transform, copy=False)


def _rewrite_json_build_object_for_trino(tree: exp.Expr) -> exp.Expr:
    """Replace JSON_BUILD_OBJECT(k, v, ...) with JSON_OBJECT('k': v, ...) for Trino.

    JSONB_BUILD_OBJECT is the same constructor over Postgres' binary JSON type — Trino registers
    neither, and its JSON type is the single one — so both spellings rewrite identically.
    """

    def _transform(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        if isinstance(node, exp.Anonymous) and node.name.upper() in (
            "JSON_BUILD_OBJECT",
            "JSONB_BUILD_OBJECT",
        ):
            exprs = node.expressions
            # Recurse: transform is pre-order and skips a replaced node's children, so a nested
            # json_build_object would survive unrewritten.
            pairs = [
                exp.JSONKeyValue(
                    this=exprs[i].transform(_transform),
                    expression=exprs[i + 1].transform(_transform),
                )
                for i in range(0, len(exprs) - 1, 2)
            ]
            return exp.JSONObject(expressions=pairs)
        return node

    return tree.transform(_transform, copy=False)


def _rewrite_json_arrayagg_for_trino(tree: exp.Expr) -> exp.Expr:
    """Replace JSON_ARRAYAGG(x) with json_format(CAST(ARRAY_AGG(JSON_PARSE(x)) AS JSON)).

    JSONB_AGG is the same aggregate over Postgres' binary JSON type — sqlglot leaves it anonymous
    (json_agg maps to JSON_ARRAYAGG, jsonb_agg does not) and Trino registers neither. A statement's
    own jsonb_agg is refused before this (REQ-2171): json's text is not the spacing of jsonb's.

    Trino 480 does not register json_arrayagg. The json_format wrapper produces
    VARCHAR so the result is safe to embed as a VALUE in JSON_OBJECT (Trino cannot
    coerce a JSON-typed array to varchar, which causes INVALID_CAST_ARGUMENT when
    the aggregate result is used inside an outer json_object(...) call).
    The Python _convert_value layer parses the VARCHAR back to a Python list/dict.
    """

    json_type = exp.DataType(this=exp.DataType.Type.JSON)

    def _list(inner: exp.Expression, where: exp.Expression | None) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # Recurse: transform is pre-order and skips a replaced node's children, so a nested
        # json_arrayagg would survive unrewritten.
        ordered = inner if isinstance(inner, exp.Order) else None
        value = inner.this if ordered is not None else inner
        parsed: exp.Expression = exp.Anonymous(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            this="JSON_PARSE", expressions=[value.transform(_transform)]
        )
        if ordered is not None:
            # json_agg(x ORDER BY k) (an OData expansion's order): array_agg keeps the order.
            parsed = exp.Order(this=parsed, expressions=[e.copy() for e in ordered.expressions])
        collected: exp.Expression = exp.ArrayAgg(this=parsed)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if where is not None:
            # REQ-005's list cap: the filter is the aggregate's, inside the conversion.
            collected = exp.Filter(this=collected, expression=where.transform(_transform))
        return exp.JSONFormat(this=exp.Cast(this=collected, to=json_type.copy()), is_json=True)

    def _transform(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        listed = _list_arg(node.this) if isinstance(node, exp.Filter) else None
        if listed is not None:
            return _list(listed, node.expression)
        inner = _list_arg(node)
        if inner is not None:
            return _list(inner, None)
        return node

    return tree.transform(_transform, copy=False)


def transpile_to_duckdb(pg_sql: str, *, generated: bool) -> str:  # REQ-066, REQ-068
    """Transpile PostgreSQL-dialect SQL to DuckDB SQL. ``generated``: see :func:`transpile`.
    The one render traces the stage (``transpile.duckdb``), a kept statement's too."""
    return _written(duckdb_lowered(pg_sql, generated=generated), "duckdb", identifies("duckdb"))


def duckdb_lowered(pg_sql: str | exp.Expr, *, generated: bool) -> exp.Expr:  # REQ-913
    """:func:`transpile_to_duckdb`'s tree, every step taken, ready to be written
    (:func:`written`). A statement given as text is lowered once and kept (:func:`_duckdb_form`),
    each call handed its own copy; a tree (:func:`duckdb_statement`) is this call's and is changed
    in place."""
    if isinstance(pg_sql, str):
        return _duckdb_form(pg_sql, generated).copy()
    return _duckdb_steps(pg_sql, _text_read(pg_sql), generated)


def duckdb_statement(pg_sql: str) -> exp.Expr:  # REQ-913
    """``pg_sql`` as DuckDB's lowering reads it (:class:`DuckDBInput`)."""
    # REQ-913: client-statement -- the statement as the engine is given it, read once; every step
    # after this reads and writes the tree.
    return sqlglot.parse_one(pg_sql, read=DuckDBInput)


class DuckDBInput(dialects.Postgres):
    """PostgreSQL as a statement for DuckDB is read: to_char and to_hex as the calls they are
    (to_char.CallsKept, pg_functions' _HexKept), which DuckDB's forms of them read."""

    Parser = sqlglot_ext.DuckDBInputParser


sqlglot_ext.DuckDBInputParser.FUNCTIONS = {
    **Postgres.Parser.FUNCTIONS,
    "TO_CHAR": lambda args: exp.Anonymous(this="to_char", expressions=args),
    "TO_HEX": lambda args: exp.Anonymous(this="to_hex", expressions=args),
}


#: What a statement may cast or hold that pg_literals.postgres_literals_tree writes.
_LITERALS_SAID = re.compile(r"::|cast|null", re.IGNORECASE)


@functools.lru_cache(maxsize=2048)
def _duckdb_form(pg_sql: str, generated: bool) -> exp.Expr:
    """``pg_sql`` lowered to DuckDB's tree, derived once: every step is a function of the text and
    its origin (``generated``, see :func:`transpile`) alone. A statement a client repeats reaches
    here on each run, its plan kept or not. A refusal raises and is not kept. The tree kept is
    never handed out: :func:`duckdb_lowered` copies it."""
    return _duckdb_steps(duckdb_statement(pg_sql), pg_sql, generated)


def _duckdb_steps(tree: exp.Expr, said: str, generated: bool) -> exp.Expr:
    """``tree`` (read by :class:`DuckDBInput`) with every DuckDB step taken; ``said`` is the text
    the steps' mention tests read (REQ-913: walk-test)."""
    # REQ-2236: a literal PostgreSQL's input refuses raises its error before any form reads it.
    refuse_past_inputs(said, tree)
    refuse_past_stamps(said, tree)  # REQ-2236: a timestamp past DuckDB's, as its grid row states
    for step in _duckdb_input_steps():
        before = hash(tree)
        tree = step(said, tree)
        said = said_again(tree, said, before)
    # REQ-1908, REQ-2171: an anonymous row the statement answers names its fields f1, f2, ...
    tree = answered_rows_named(tree)
    tree, _identify = _lowered(
        tree,
        said,
        "duckdb",
        pgvector=False,
        quote_identifiers=False,
        column_types=None,
        generated=generated,
        engine_kind=None,
        json_build_object=False,
    )
    # From here every step is of the tree the statement is written from, as DuckDB's. Each is a
    # tree walk, not a DuckDB Generator TRANSFORMS entry: they read a node's context (a FILTER
    # around an aggregate, a list function's arguments) and each reads what the one before wrote.
    tree = _rewrite_json_agg_for_duckdb(tree)
    tree = _null_order_as_key(_rewrite_list_functions_for_duckdb(tree))
    tree = _row_delimited_string_agg(tree)
    tree = pg_functions.after_in(_postgres_semantics_for_duckdb(_lengths_for_duckdb(tree)))
    _posix_zones_for_duckdb(tree)
    tree = tree.transform(duckdb_eras, copy=False)  # REQ-2236: a literal BC
    # REQ-2006: nested JSON objects written once, within a sandbox's memory cap.
    tree = json_written_once(tree)
    _tells_no_mark(said, tree, "duckdb")  # of what these steps wrote
    return tree


def _duckdb_literals(said: str, tree: exp.Expr) -> exp.Expr:
    """:func:`pg_literals.postgres_literals_tree`, walked where ``said`` may hold its work."""
    if _LITERALS_SAID.search(said) is None:  # REQ-913: walk-test, decides only the walk
        return tree
    return postgres_literals_tree(tree)


def _to_char_read(said: str, tree: exp.Expr) -> exp.Expr:
    """:func:`to_char.to_char_tree`, walked where ``said`` calls to_char."""
    if "to_char" not in said.lower():  # REQ-913: walk-test, decides only the walk
        return tree
    return to_char_tree(tree)


def _json_parse_as_cast(said: str, tree: exp.Expr) -> exp.Expr:
    """``tree`` with each JSON_PARSE(x) the statement says the cast it is on PostgreSQL,
    ``CAST(x AS JSON)``, as PostgreSQL writes it: the json forms after read a cast to JSON
    (fakes/read_sql names it so for every engine). Trino's json_parse is its own (REQ-913)."""
    if "json_parse" not in said.lower():  # REQ-913: walk-test, decides only the walk
        return tree
    return tree.transform(
        lambda n: exp.cast(n.this, "JSON") if isinstance(n, exp.ParseJSON) else n, copy=False
    )


def _duckdb_input_steps() -> tuple[Callable[[str, exp.Expr], exp.Expr], ...]:
    """A statement's steps for DuckDB before transpile's own, in order: each reads the text of
    what the one before wrote (REQ-913: walk-test). typed_calls_tree is before_tree's first."""
    return (
        _json_parse_as_cast,
        lambda said, tree: pg_forms_type_io.readable(said, tree),  # REQ-2171
        lambda said, tree: pg_money.lowered_tree(said, tree, "duckdb"),  # REQ-2171
        lambda said, tree: pg_forms_enum.lowered(said, tree, "duckdb"),  # REQ-2171
        pg_functions.readable_tree,
        pg_functions.typed_calls_tree,
        _duckdb_literals,
        _to_char_read,
        _catalog_functions_unqualified,
        pg_functions.readable_tree,
        pg_functions.typed_calls_tree,
        pg_functions.before_tree,
    )


#: string_agg of a delimiter that is no constant, as PostgreSQL appends one: each row's delimiter
#: before its value, the first row's dropped, a NULL value's row skipped and a NULL delimiter none.
#: Of any type both concatenate (text, bytea); DuckDB's own takes a constant delimiter alone.
_ROW_DELIMITED = (
    "list_reduce(list_transform(list(struct_pack(v := _v, d := _d)) FILTER (WHERE _v IS NOT NULL), "
    "(x, i) -> CASE WHEN i = 1 OR x.d IS NULL THEN x.v ELSE x.d || x.v END), (a, b) -> a || b)"
)
#: A text order key as en_US.utf8 orders it (provisa_en_us_key, refused by name for a value it
#: does not read); NULL for a value of any other type, which its own order then decides.
_EN_US_KEY = (
    "CASE WHEN typeof(_o) = 'VARCHAR' THEN provisa_en_us_key(CAST(_o AS VARCHAR), 'string_agg') END"
)


@functools.cache
def _duckdb_template(sql: str) -> exp.Expr:
    """``sql``, one of this module's constant forms, read as DuckDB's once."""
    # REQ-913: template -- a constant form authored as SQL text, parsed once; its holes take nodes.
    return sqlglot.parse_one(sql, read="duckdb")


def _duckdb_form_of(sql: str, **nodes: exp.Expr) -> exp.Expr:
    """``sql`` (a constant form) read as DuckDB's, each column named in ``nodes`` that node."""
    return _grafted(_duckdb_template(sql), **nodes)


def _row_delimited_string_agg(tree: exp.Expr) -> exp.Expr:  # REQ-2167
    """Each string_agg whose delimiter is no constant (a column), as PostgreSQL answers it
    (``_ROW_DELIMITED``), its ORDER BY kept, a text key ordered as en_US.utf8 orders it."""

    def rewrite(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.GroupConcat) or isinstance(node.parent, exp.Filter):
            return node
        delimiter = node.args.get("separator")
        if delimiter is None or delimiter.find(exp.Column) is None:
            return node
        value, order = node.this, None
        if isinstance(value, exp.Order):
            value, order = value.this, value
        if isinstance(value, exp.Distinct):
            return node
        written = _duckdb_form_of(_ROW_DELIMITED, _v=value, _d=delimiter)
        if order is not None:
            listed = written.find(exp.ArrayAgg)  # list(...), as sqlglot reads it
            assert listed is not None
            keys: list[exp.Expr] = []
            for ordered in order.expressions:
                collated = ordered.copy()
                collated.set("this", _duckdb_form_of(_EN_US_KEY, _o=ordered.this))
                keys += [collated, ordered.copy()]
            listed.set("this", exp.Order(this=listed.this, expressions=keys))
        return written

    return tree.transform(rewrite, copy=False)


#: The calls of DuckDB's that take a zone's text, by name: the position of the zone, the number
#: of arguments, and whether PostgreSQL reads a number in it as POSIX does (west of UTC) or as a
#: numeric zone (make_timestamptz's, ISO 8601's: east). timezone()'s zone is the polyfill grid's
#: row (provisa.transpiler.polyfill.zones).
_ZONE_ARGUMENTS = {"make_timestamptz": (6, 7, False)}


def _posix_zones_for_duckdb(tree: exp.Expr) -> None:  # REQ-2167
    """In place: each zone a statement writes as a literal that PostgreSQL reads as a fixed
    offset (``'12'``, ``'+05:30'``) written as the ICU zone of that offset, which DuckDB knows
    (pg_zones); DuckDB has no zone of PostgreSQL's text."""
    # A date_trunc in a zone is written AT TIME ZONE on DuckDB, as AtTimeZone is.
    zones: list[tuple[exp.Expr, bool]] = [
        (node.args["zone"], True)
        for node in tree.find_all(exp.AtTimeZone, exp.TimestampTrunc)
        if node.args.get("zone")
    ]
    for call in tree.find_all(exp.Anonymous):
        at = _ZONE_ARGUMENTS.get(call.name.lower())
        if at is not None and len(call.expressions) == at[1]:
            zones.append((call.expressions[at[0]], at[2]))
    for zone, posix in zones:
        written = zone
        while isinstance(written, exp.Cast):
            written = written.this
        if isinstance(written, exp.Literal) and written.is_string:
            # On a zone's text alone: pg_zones reads every pinned zone's abbreviations at import.
            from provisa.transpiler import pg_zones

            read = pg_zones.icu_fixed_zone if posix else pg_zones.icu_numeric_zone
            icu = read(written.this)
            if icu is not None:
                written.replace(exp.Literal.string(icu))
                continue
            # REQ-2236: a text PostgreSQL reads as no zone raises its 22023, where DuckDB's
            # TIMEZONE raises an error of its own.
            unrecognized = pg_zones.zone_unrecognized(written.this)
            if unrecognized is not None:
                raise unrecognized
    # DuckDB's TIMEZONE(zone, value), as the forms of timezone() write it, of a text PostgreSQL
    # reads as no zone: its 22023 (REQ-2236). Its zone is the form's, not rewritten here.
    for call in tree.find_all(exp.Anonymous):
        if call.name.lower() != "timezone" or len(call.expressions) != 2:  # noqa: PLR2004
            continue
        written = call.expressions[0]
        while isinstance(written, exp.Cast):
            written = written.this
        if isinstance(written, exp.Literal) and written.is_string:
            from provisa.transpiler import pg_zones

            unrecognized = pg_zones.zone_unrecognized(written.this)
            if unrecognized is not None:
                raise unrecognized


def _catalog_functions_unqualified(said: str, tree: exp.Expr) -> exp.Expr:  # REQ-2167
    """A function named in pg_catalog -- ``pg_catalog."abs"(x)``, as psql, pgjdbc and the
    conformance probe name built-ins -- is that function, as PostgreSQL resolves it: written
    unqualified and built as PostgreSQL's parser builds the call by its name (``exp.func``), so a
    function DuckDB spells otherwise is translated as any call of it is. Left as written, it read
    as a column of a relation named pg_catalog. ``said`` is ``tree``'s text."""
    if "pg_catalog" not in said.lower():  # REQ-913: walk-test, decides only the walk
        return tree

    def _call(node: exp.Expr) -> exp.Expr:
        if (
            isinstance(node, exp.Column)
            and isinstance(node.this, exp.WithinGroup)
            and node.table.lower() == "pg_catalog"
        ):
            # sqlglot reads the qualifier of an ordered-set aggregate as a column's table.
            ordered = node.this
            args = [a.copy() for a in ordered.this.expressions]
            called = _called(ordered.this.name, args)
            return exp.WithinGroup(this=called, expression=ordered.expression)
        if not (
            isinstance(node, exp.Dot)
            and isinstance(node.this, exp.Identifier)
            and node.this.name.lower() == "pg_catalog"
            and isinstance(node.expression, exp.Func)
        ):
            return node
        function = node.expression
        if not isinstance(function, exp.Anonymous):
            return function.transform(_call)
        part = function.expressions[0] if len(function.expressions) == 2 else None
        part = part.this if isinstance(part, exp.Cast) else part
        if function.name.lower() == "extract" and isinstance(part, exp.Literal) and part.is_string:
            # extract(text, value), as EXTRACT(field FROM value) reads it: its field a keyword,
            # where date_part's is a text (a numeric's answer, not a float8's).
            value = function.expressions[1].transform(_call)
            return exp.Extract(this=exp.var(part.this), expression=value)
        args = [a.transform(_call) for a in function.expressions]
        return _called(function.name, args)

    return tree.transform(_call)


#: The error a zero divisor raises on DuckDB: PostgreSQL's own, its SQLSTATE 22012 and message
#: (pg_error.raising).
DIVISION_BY_ZERO = "division by zero"


#: What a zero divisor answers on DuckDB: PostgreSQL's 22012, raised by the engine.
# REQ-913: template -- a constant form, parsed once at import.
_DIVISION_REFUSED = sqlglot.parse_one(
    raising("22012", exp.Literal.string(DIVISION_BY_ZERO).sql(dialect="duckdb")), read="duckdb"
)


def _postgres_semantics_for_duckdb(tree: exp.Expr) -> exp.Expr:  # REQ-2167
    """What PostgreSQL says, said on DuckDB where the two differ. A division or remainder by zero
    is PostgreSQL's error: DuckDB answers infinity or NULL, so each divisor is read through a CASE
    that raises PostgreSQL's message on zero (a nonzero literal divisor is left as it is; any
    other is evaluated twice). An integer divided by an integer is an integer, truncated toward
    zero: DuckDB's ``/`` answers a DOUBLE, its ``//`` PostgreSQL's ``/`` (a non-integer operand
    divides exactly). And a set-returning function aliased in FROM with no column list names its
    one column by the alias, as PostgreSQL's does: DuckDB names the row by it."""

    def _guarded(divisor: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        if isinstance(divisor, exp.Literal) and not divisor.is_string and divisor.to_py() != 0:
            return divisor
        return exp.Case(
            ifs=[
                exp.If(
                    this=exp.EQ(this=divisor.copy(), expression=exp.Literal.number(0)),
                    true=_DIVISION_REFUSED.copy(),
                )
            ],
            default=divisor,
        )

    def _transform(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        if isinstance(node, (exp.Div, exp.IntDiv, exp.Mod)):
            node.set("expression", _guarded(node.expression))
        elif isinstance(node, exp.TableAlias) and not node.columns and node.this is not None:
            parent = node.parent
            single = (
                isinstance(parent, exp.Table) and isinstance(parent.this, exp.GenerateSeries)
            ) or (isinstance(parent, exp.Unnest) and len(parent.expressions) == 1)
            if single:
                node.set("columns", [node.this.copy()])
        return node

    tree = tree.transform(_transform, copy=False)
    # After the transform, which does not revisit what a replaced node holds (a / (b / c)).
    for div in list(tree.find_all(exp.Div)):
        div.replace(exp.IntDiv(this=div.this, expression=div.expression))
    return tree


def _lengths_for_duckdb(tree: exp.Expr) -> exp.Expr:
    """PostgreSQL's ``length`` and ``octet_length`` of a bytea, a text or a list as DuckDB computes
    them. DuckDB's ``length`` takes no BLOB and its ``octet_length`` no VARCHAR, and which the
    argument is is known only once DuckDB binds it -- every branch of a CASE is bound whatever
    the argument -- so each is a CASE on ``typeof`` (folded at bind) whose branches read the
    argument through TRY_CAST: a BLOB's byte count, a list's elements, a text's characters
    (``length``) or bytes (``strlen``)."""

    def _try_cast(arg: exp.Expression, to: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        return exp.TryCast(this=arg.copy(), to=exp.DataType.build(to, dialect="duckdb"))

    def _of(arg: exp.Expression, text_fn: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        kind = exp.Anonymous(this="typeof", expressions=[arg.copy()])
        branches = [
            exp.If(
                this=exp.EQ(this=kind, expression=exp.Literal.string("BLOB")),
                true=exp.Anonymous(this="octet_length", expressions=[_try_cast(arg, "BLOB")]),
            )
        ]
        if text_fn == "length":
            branches.append(
                exp.If(
                    this=exp.Like(this=kind.copy(), expression=exp.Literal.string("%[]")),
                    true=exp.Length(this=_try_cast(arg, "VARCHAR[]")),
                )
            )
        text_len = exp.Anonymous(this=text_fn, expressions=[_try_cast(arg, "VARCHAR")])
        return exp.Case(ifs=branches, default=text_len)

    def _transform(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        if isinstance(node, exp.Length) and node.this is not None:
            return _of(node.this.transform(_transform), "length")
        if (
            isinstance(node, exp.Anonymous)
            and node.name.lower() == "octet_length"
            and len(node.expressions) == 1
        ):
            return _of(node.expressions[0].transform(_transform), "strlen")
        return node

    return tree.transform(_transform, copy=False)


#: The targets whose LIKE has no escape character unless one is written (PostgreSQL's is a
#: backslash): each LIKE is given PostgreSQL's explicitly (_like_escape_written).
_LIKE_ESCAPE_WRITTEN = frozenset({"duckdb", "trino"})


# A source whose datetime literal takes no UTC offset: an instant is written as its UTC wall time,
# which the connection's UTC session reads as that instant (REQ-2050, executor/drivers/mysql.py).
_INSTANT_AS_UTC_WALL_TIME = frozenset({"clickhouse", "mysql", "trino", "presto", "athena"})
# The engines whose session is the client's zone (REQ-2171): the wall time is written naming UTC,
# which they read as that instant in every session.
_INSTANT_NAMES_UTC = frozenset({"trino", "presto", "athena"})


def _instants_as_utc(said: str, tree: exp.Expr, target_dialect: str) -> exp.Expr:
    """``tree`` (``said`` its text) with each string literal cast to timestamptz that carries an offset written as
    the same instant in UTC, its offset gone. MariaDB reads ``TIMESTAMP('2024-01-01
    20:04:05-05:00')`` as 20:04:05, five hours early (REQ-2050). On Trino, Presto and Athena,
    whose session is the client's zone, the text names UTC."""
    upper = said.upper()  # REQ-913: walk-test, decides only the walk
    zoned = "TIMESTAMPTZ" in upper or "TIMESTAMP WITH TIME ZONE" in upper
    if target_dialect not in _INSTANT_AS_UTC_WALL_TIME or not zoned:
        return tree
    from datetime import datetime, timezone

    for cast in tree.find_all(exp.Cast):
        literal = cast.this
        if cast.to.this != exp.DataType.Type.TIMESTAMPTZ or not (
            isinstance(literal, exp.Literal) and literal.is_string
        ):
            continue
        try:
            instant = datetime.fromisoformat(literal.this)
        except ValueError:
            continue  # not a date and time (the source refuses it as it is)
        if instant.tzinfo is None:
            continue  # no offset: read in the session's zone, UTC, as written
        utc = instant.astimezone(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
        if target_dialect in _INSTANT_NAMES_UTC:
            utc = f"{utc} UTC"
        literal.replace(exp.Literal.string(utc))
    return tree


def _like_escape_written(said: str, tree: exp.Expr, target_dialect: str) -> exp.Expr:
    """``tree`` (``said`` its text) with each LIKE and ILIKE that has no ESCAPE clause given PostgreSQL's: a
    backslash escapes the character after it. On a target whose LIKE has no escape character
    unless one is written, ``'a%b' LIKE 'a\\%b'`` was false there and true in the dialect the
    statement is in."""
    # REQ-913: walk-test, decides only the walk
    if target_dialect not in _LIKE_ESCAPE_WRITTEN or "LIKE" not in said.upper():
        return tree
    from provisa.codehost.duckdb_sql import escape_likes

    return escape_likes(tree)


_LIKE_SAID = re.compile(r"like\b|~~|\bescape\b", re.IGNORECASE)


def _like_patterns_read(said: str, tree: exp.Expr, target_dialect: str) -> exp.Expr:
    """``tree`` (``said`` its text) with each LIKE pattern in ClickHouse's form, its ESCAPE read (REQ-2167):
    ClickHouse's LIKE has no ESCAPE clause, and its backslash escapes only %, _ and itself."""
    # REQ-913: walk-test, decides only the walk
    if target_dialect != "clickhouse" or _LIKE_SAID.search(said) is None:
        return tree
    from provisa.transpiler import like_patterns

    return like_patterns.written(tree)


def _stamp_inputs_held(said: str, tree: exp.Expr, target_dialect: str) -> exp.Expr:
    """``tree`` (``said`` its text) with each text cast to a timestamp without its offset, as PostgreSQL's input
    drops it (REQ-2167): ClickHouse's cast reads it."""
    # REQ-913: walk-test, decides only the walk
    if target_dialect != "clickhouse" or "TIMESTAMP" not in said.upper():
        return tree
    from provisa.transpiler.polyfill import instants

    return instants.wall_inputs(tree)


def _null_order_as_key(tree: exp.Expr) -> exp.Expr:
    """#294: DuckDB SQL with each ORDER BY key whose nulls come first written as a null-test key
    of its own (codehost.duckdb_sql, the one form every DuckDB answering a statement runs)."""
    from provisa.codehost.duckdb_sql import null_order_as_key

    return null_order_as_key(tree)


#: A Cypher read's list functions as the IR names them (gql/expr_visitor, Trino's names) whose
#: DuckDB function differs in name or arguments.
_DUCKDB_LIST_FUNCTIONS = frozenset(
    {
        "ELEMENT_AT",
        "SLICE",
        "CARDINALITY",
        "ANY_MATCH",
        "ALL_MATCH",
        "NONE_MATCH",
        "SEQUENCE",
        "JSON_SIZE",
        "JSON_ORDER_KEY",
        "JSON_KIND",
        "JSON_LIST_COMPARE",
        "JSON_ITEMS",
        "RANGE_STEP",
        "TYPE_REFUSED",
    }
)


def _three_valued(
    values: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
    decided: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
    then: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
    otherwise: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """A quantifier over predicate ``values`` as Trino's any_match / all_match answer it: ``then``
    where ``decided``, null where a value is null (DuckDB's list_bool_or and list_bool_and skip
    them), else ``otherwise``."""
    has_null = exp.LT(
        this=exp.Anonymous(this="list_count", expressions=[values.copy()]),
        expression=exp.Anonymous(this="len", expressions=[values.copy()]),
    )
    return exp.Case(
        ifs=[exp.If(this=decided, true=then), exp.If(this=has_null, true=exp.Null())],
        default=otherwise,
    )


def _rewrite_list_functions_for_duckdb(tree: exp.Expr) -> exp.Expr:
    """A Cypher read's list functions as DuckDB computes them: a list index ``element_at(l, i)``
    (1-based, negative from the end) is ``list_extract`` and a map key ``element_at(m, 'k')``
    ``map_extract_value`` (DuckDB's element_at is a map's alone, and answers a list of the
    value); ``slice(l, start, length)`` is ``list_slice(l, start, start + length - 1)``; a list's
    ``cardinality`` is ``len``; ``any_match`` / ``all_match`` / ``none_match`` are the list's
    predicate values or'd or and'd, three-valued as Trino's (on an empty list any is false, all
    and none true; a null value with no deciding one answers null);
    ``sequence`` is ``generate_series`` (both inclusive)."""
    if not any(n.name.upper() in _DUCKDB_LIST_FUNCTIONS for n in tree.find_all(exp.Anonymous)):
        return tree

    def _fn(name: str, *args: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        # Built as DuckDB's parser builds a call by its name: a typed node (len, generate_series)
        # to the steps after this one, as it is to DuckDB.
        return exp.func(name, *args, dialect="duckdb")  # pyright: ignore[reportReturnType]

    def _predicates(args: list) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        return _fn("list_transform", *args)

    def _transform(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        if not isinstance(node, exp.Anonymous) or node.name.upper() not in _DUCKDB_LIST_FUNCTIONS:
            return node
        # Recurse first: transform is pre-order and skips a replaced node's children.
        args = [a.transform(_transform) for a in node.expressions]
        name = node.name.upper()
        if name == "ELEMENT_AT":
            key = args[1]
            is_key = isinstance(key, exp.Literal) and key.is_string
            return _fn("map_extract_value" if is_key else "list_extract", *args)
        if name == "SLICE":
            start, length = args[1], args[2]
            end = exp.Sub(
                this=exp.Add(this=start.copy(), expression=length), expression=exp.Literal.number(1)
            )
            return _fn("list_slice", args[0], start, end)
        if name == "CARDINALITY":
            return _fn("len", *args)
        if name == "SEQUENCE":
            return _fn("generate_series", *args)
        if name == "RANGE_STEP":
            (step,) = args
            return _range_step(step, "error")
        if name == "TYPE_REFUSED":
            (message,) = args
            return _type_refused(message, "error")
        if name == "JSON_ORDER_KEY":
            (value,) = args
            return _json_order_key(
                value, exp.Cast(this=value.copy(), to=exp.DataType.build("VARCHAR"))
            )
        if name == "JSON_KIND":
            (value,) = args
            return _json_kind(exp.Cast(this=value.copy(), to=exp.DataType.build("VARCHAR")))
        if name == "JSON_LIST_COMPARE":
            left, right = args
            return _json_list_compare(left, right, "duckdb")
        if name == "JSON_ITEMS":
            (value,) = args
            return _json_items(value, "duckdb")
        if name == "JSON_SIZE":
            # A JSON value's size: a list's items, a string's characters (expr_visitor).
            (value,) = args
            kind = _fn("json_type", value.copy())
            return exp.Case(
                ifs=[
                    exp.If(
                        this=exp.EQ(this=kind, expression=exp.Literal.string("ARRAY")),
                        true=_fn("json_array_length", value.copy()),
                    ),
                    exp.If(
                        this=exp.EQ(this=kind.copy(), expression=exp.Literal.string("VARCHAR")),
                        true=_fn(
                            "length",
                            _fn("json_extract_string", value.copy(), exp.Literal.string("$")),
                        ),
                    ),
                ]
            )
        if name == "ALL_MATCH":
            # A false decides it; otherwise a null leaves it null.
            decided = exp.Not(
                this=exp.Coalesce(
                    this=_fn("list_bool_and", _predicates(args)), expressions=[exp.true()]
                )
            )
            return _three_valued(_predicates(args), decided, exp.false(), exp.true())
        # A true decides any (none is its negation); otherwise a null leaves it null.
        decided = exp.Coalesce(
            this=_fn("list_bool_or", _predicates(args)), expressions=[exp.false()]
        )
        found = _three_valued(_predicates(args), decided, exp.true(), exp.false())
        return found if name == "ANY_MATCH" else exp.Not(this=exp.Paren(this=found))

    return tree.transform(_transform, copy=False)


def _list_arg(node: exp.Expression) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]
    """The value a JSON list aggregate collects, or None for any other node."""
    if (
        isinstance(node, exp.Anonymous)
        and node.name.upper() in ("JSON_ARRAYAGG", "JSON_AGG", "JSONB_AGG")
        and node.expressions
    ):
        return node.expressions[0]
    if isinstance(node, exp.JSONArrayAgg):
        return node.this
    return None


def _json_key(key: exp.Expr) -> exp.Expr:
    """A key of json_build_object, as PostgreSQL makes one of any type: its text. DuckDB's
    json_object takes a VARCHAR key alone."""
    if isinstance(key, exp.Literal) and key.is_string:
        return key
    return exp.cast(key, "VARCHAR")


def _rewrite_json_agg_for_duckdb(tree: exp.Expr) -> exp.Expr:
    """Replace JSON_ARRAYAGG(x) / JSON_AGG(x) / JSONB_AGG(x) with json_group_array(x), and
    JSON_BUILD_OBJECT / JSONB_BUILD_OBJECT with json_object.

    The compiler emits Postgres ``json_agg`` for a one-to-many relationship selection
    (compiler/sql_selection.py:431,438); SQLGlot's DuckDB generator writes that as
    ``JSON_ARRAYAGG``, which DuckDB does not register under any of those three spellings —
    its aggregate is ``json_group_array``. Unrewritten, every nested-relationship query
    fails with "Scalar Function with name json_arrayagg does not exist".

    json_group_array over JSON-typed values nests without re-encoding, so the sibling
    ``json_object`` (which DuckDB does register, in the flat k, v form SQLGlot writes)
    needs no rewrite.
    """

    def _transform(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        listed = _list_arg(node.this) if isinstance(node, exp.Filter) else None
        if listed is not None:
            # json_group_array is a macro, which takes no FILTER: a filtered list is the
            # aggregate it expands to, to_json(list(x)), filtered (REQ-005's list cap).
            filtered = exp.Filter(
                this=exp.Anonymous(
                    this="list", expressions=[json_member(listed.transform(_transform))]
                ),
                expression=node.expression.transform(_transform),
            )
            return exp.Anonymous(this="to_json", expressions=[filtered])
        inner = None
        if (
            isinstance(node, exp.Anonymous)
            and node.name.upper() in ("JSON_ARRAYAGG", "JSON_AGG", "JSONB_AGG")
            and node.expressions
        ):
            inner = node.expressions[0]
        elif isinstance(node, exp.JSONArrayAgg):
            inner = node.this
        if isinstance(inner, exp.Order):
            # An ordered list (REQ-2404), which the macro takes no more than a FILTER.
            ordered = exp.Order(
                this=json_member(inner.this.transform(_transform)),
                expressions=[key.copy() for key in inner.expressions],
            )
            listing = exp.Anonymous(this="list", expressions=[ordered])
            return exp.Anonymous(this="to_json", expressions=[listing])
        if inner is not None:
            # Recurse: transform is pre-order and skips a replaced node's children, so a
            # nested aggregate (a one-to-many inside a one-to-many) would survive unrewritten.
            return exp.Anonymous(
                this="json_group_array", expressions=[json_member(inner.transform(_transform))]
            )
        if isinstance(node, exp.Anonymous) and node.name.upper() in (
            "JSON_BUILD_OBJECT",
            "JSONB_BUILD_OBJECT",
        ):
            # PostgreSQL's constructors (JSONB_ over its binary JSON type) are DuckDB's json_object,
            # which takes the same flat key, value, ... arguments; DuckDB registers neither name.
            pairs = [e.transform(_transform) for e in node.expressions]
            return exp.Anonymous(
                this="json_object",
                expressions=[
                    json_member(e) if i % 2 else _json_key(e) for i, e in enumerate(pairs)
                ],
            )
        # Each value a statement puts in JSON, as PostgreSQL writes it at any depth. A value is
        # set in place, so transform goes on into it for the JSON it holds.
        if isinstance(node, exp.JSONObject):
            for pair in node.expressions:
                if isinstance(pair, exp.JSONKeyValue):
                    pair.set("expression", json_member(pair.expression))
        elif isinstance(node, exp.JSONArray):
            node.set("expressions", [json_member(e) for e in node.expressions])
        elif isinstance(node, exp.JSONObjectAgg) or (
            # REQ-913: json_object_agg as PostgreSQL's parser reads it, or as DuckDB's call
            isinstance(node, exp.Anonymous) and node.name.upper() == "JSON_GROUP_OBJECT"
        ):
            value = node.expressions[1]
            if isinstance(value, exp.Order):  # value ORDER BY ...: the member is the value
                value.set("this", json_member(value.this))
            else:
                value = json_member(value)
            node.set("expressions", [node.expressions[0], value])
        return node

    return tree.transform(_transform, copy=False)


def json_objects_built(tree: exp.Expr) -> exp.Expr:  # REQ-902, REQ-913
    """``tree`` with each JSON_OBJECT('k': v, ...) the flat json_build_object('k', v, ...).

    pg_duckdb's transparent execution path cannot emit PostgreSQL 16 nested-JSON syntax
    (JSON_OBJECT with colon separators); its DuckDB executor rejects the colon form and requires the
    flat json_build_object(k, v) form. json_build_object is valid in BOTH plain PostgreSQL and
    pg_duckdb, so this rewrite is safe for the whole pg engine regardless of which sources a query
    touches (REQ-902). PostgreSQL also types JSON_OBJECT(...) as jsonb when any of its arguments is
    jsonb and as json otherwise, so two JSON values of one column (a Cypher node union's arms, one
    label reading a jsonb column and another none) were of two types, and PostgreSQL refused the
    statement: "UNION could not convert type jsonb to json"; json_build_object is json whatever it
    holds, so a DIRECT PostgreSQL source is sent it too."""

    def _transform(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        if isinstance(node, exp.JSONObject):
            args: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]
            for kv in node.expressions or []:
                if not isinstance(kv, exp.JSONKeyValue):
                    return node  # unexpected shape — leave untouched, fail loud downstream
                args.append(kv.this)
                args.append(kv.expression)
            return exp.Anonymous(this="json_build_object", expressions=args)
        return node

    # JSON_OBJECT nodes nest (a value can be a subquery selecting another JSON_OBJECT); one transform
    # pass rewrites only nodes visited before their parent is replaced, so iterate until none remain.
    while tree.find(exp.JSONObject) is not None:
        tree = tree.transform(_transform)
    return tree


def postgres_try_casts(tree: exp.Expr) -> exp.Expr:  # REQ-778
    """``tree`` for a PostgreSQL server, which has no TRY_CAST: each null-on-failure cast (the
    semantic SQL keeps them, ``semantic_dialect``) is ``CASE WHEN pg_input_is_valid(text, type)
    THEN CAST(...) END`` -- null where the value does not convert. PostgreSQL 16 or later."""

    def _lowered(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.TryCast):
            return node
        # Recurse first: transform is pre-order and skips a replaced node's children (toInteger's
        # TRY_CAST(TRUNC(TRY_CAST(v AS DECIMAL)) AS BIGINT)).
        value = node.this.transform(_lowered)
        valid = exp.Anonymous(
            this="PG_INPUT_IS_VALID",
            expressions=[
                exp.Cast(this=value.copy(), to=exp.DataType.build("TEXT")),
                exp.Literal.string(node.to.sql(dialect="postgres")),
            ],
        )
        operand = value.copy()
        if not any(operand.find_all(exp.Column, exp.Placeholder, exp.Parameter)):
            # A constant's cast is folded when the statement is planned, whatever the CASE
            # decides: PostgreSQL would refuse the value it was asked to test. Its scalar
            # subquery is not folded.
            operand = exp.Subquery(this=exp.select(operand))
        cast = exp.Cast(this=operand, to=node.to.copy())
        return exp.Case(ifs=[exp.If(this=valid, true=cast)])

    return tree.transform(_lowered)


def postgres_respect_nulls(tree: exp.Expr) -> exp.Expr:
    """``tree`` for a PostgreSQL server, which has no RESPECT NULLS: each is left out, as the semantic
    SQL keeps it (``semantic_dialect``). A window function there respects nulls, so it means the
    same without it."""
    return tree.transform(lambda node: node.this if isinstance(node, exp.RespectNulls) else node)


def postgres_empty_arrays(tree: exp.Expr) -> exp.Expr:
    """``tree`` for a PostgreSQL server, which types no empty ARRAY[]: one a COALESCE falls back to
    (collect() of nothing) is '{}', which PostgreSQL reads as the other argument's array type."""

    def _typed(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Coalesce):
            for i, arg in enumerate(node.expressions):
                if isinstance(arg, exp.Array) and not arg.expressions:
                    node.expressions[i] = exp.Literal.string("{}")
        return node

    return tree.transform(_typed)


def postgres_array_filters(tree: exp.Expr) -> exp.Expr:  # REQ-778
    """``tree`` for a PostgreSQL server, which has no FILTER: each filtered list (the semantic SQL
    keeps ``FILTER(l, y -> p)``, ``semantic_dialect``) is ``ARRAY(SELECT y FROM UNNEST(l) AS
    _t(y) WHERE p)``, null for a null ``l`` (as Trino's filter), never the empty list."""

    def _lowered(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.ArrayFilter):
            return node
        cond = node.expression
        if not (isinstance(cond, exp.Lambda) and len(cond.expressions) == 1):
            raise ValueError(f"A filtered list takes one element variable: {node.sql()}")
        var = cond.expressions[0].name
        # Recurse first: transform is pre-order and skips a replaced node's children.
        values = node.this.transform(_lowered)
        filtered = (
            exp.select(var).from_(_pg_unnested(values, var)).where(cond.this.transform(_lowered))
        )
        return _pg_null_list(values, exp.Array(expressions=[filtered]))

    return tree.transform(_lowered)


def postgres_list_ranges(tree: exp.Expr) -> exp.Expr:  # REQ-345
    """``tree`` for a PostgreSQL server, which has no ``sequence``: each list a Cypher range()
    is (gql/translator_helpers names it Trino's ``sequence(start, end[, step])``) is
    ``ARRAY(SELECT generate_series(start, end[, step]))``, inclusive of both ends as range() is.
    PostgreSQL's generate_series returns rows, so they are collected into the list."""

    def _lowered(node: exp.Expr) -> exp.Expr:
        if not (isinstance(node, exp.Anonymous) and node.name.upper() == "SEQUENCE"):
            return node
        # Recurse first: transform is pre-order and skips a replaced node's children.
        args = [a.transform(_lowered) for a in node.expressions]
        series = exp.Anonymous(this="generate_series", expressions=args)
        return exp.Array(expressions=[exp.select(series)])

    return tree.transform(_lowered)


_SEQUENCE_CALLED = re.compile(r"\bsequence\s*\(", re.IGNORECASE)


def _pg_raised(sqlstate: str, message: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """PostgreSQL's error ``sqlstate`` with ``message`` as its own text, where it is reached:
    provisa_raise, which the pg engine installs (pg_runtime), as an integer. It is volatile, so
    it is never folded, and raised, when the statement is planned. The function raises the last
    five of its first argument, so the mark that tells the error is Provisa's (``pg_error.MARK``,
    REQ-2087) is in the message."""
    raised = exp.Anonymous(
        this=SERVER_FORM_RAISE,
        expressions=[
            exp.Literal.string(marked_state(sqlstate)),
            exp.Literal.string(raised_text(sqlstate, message)),
        ],
    )
    return exp.Cast(this=raised, to=exp.DataType.build("INT"))


def _pg_json_text(value: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """A JSON value's JSON text on PostgreSQL, from a json or a jsonb."""
    return exp.Cast(this=value.copy(), to=exp.DataType.build("TEXT"))


def _pg_json(value: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """A JSON value as PostgreSQL's json, from a json or a jsonb."""
    return exp.Cast(this=_pg_json_text(value), to=exp.DataType.build("JSON"))


def _pg_json_scalar(value: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """A JSON scalar's text on PostgreSQL: a string unquoted, a number or boolean as written."""
    return exp.JSONBExtractScalar(
        this=exp.Cast(this=_pg_json_text(value), to=exp.DataType.build("JSONB")),
        expression=exp.Literal.string("{}"),
    )


def _pg_binary(text: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """``text`` compared by its characters' codes, as Trino and DuckDB compare text (and
    openCypher orders strings), never by the database's collation."""
    return exp.Collate(this=text, expression=exp.to_identifier("C", quoted=True))


#: PostgreSQL's collations an engine without collations compares as it does already: the default
#: collation is the engine's own comparison, and "C" and "POSIX" compare by character codes, as
#: Trino, DuckDB and ClickHouse compare text (REQ-2204).
_ENGINE_COLLATIONS = frozenset({"default", "c", "posix"})


def _engine_collation(name: exp.Expr) -> bool:
    """Whether ``name``, a collation's name bare or pg_catalog's, is one of _ENGINE_COLLATIONS."""
    if isinstance(name, exp.Dot):
        if name.this.name.lower() != "pg_catalog":
            return False
        name = name.expression
    return isinstance(name, (exp.Identifier, exp.Var)) and name.name.lower() in _ENGINE_COLLATIONS


def collations_as_compared(tree: exp.Expr) -> exp.Expr:  # REQ-2204
    """``tree`` with each COLLATE of a collation the engine already compares by dropped, for an
    engine with no collations: psql's ``... ~ '^(x)$' COLLATE pg_catalog.default``. Any other
    collation is left as written, for the engine to read or refuse."""

    def compared(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Collate) and _engine_collation(node.expression):
            return node.this
        return node

    return tree.transform(compared)


def _pg_sign(a: exp.Expression, b: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """-1, 0 or 1 as ``a`` is below, equal to or above ``b``."""
    return exp.Case(
        ifs=[
            exp.If(this=exp.LT(this=a, expression=b), true=exp.Literal.number(-1)),
            exp.If(this=exp.GT(this=a.copy(), expression=b.copy()), true=exp.Literal.number(1)),
        ],
        default=exp.Literal.number(0),
    )


def _pg_json_list_compare(
    left: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
    right: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
    depth: int = LIST_COMPARE_DEPTH,
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """json_list_compare(a, b) on PostgreSQL, as _json_list_compare answers it on Trino and
    DuckDB: the first element pair (by position) that is not equal decides, else the shorter list
    is smaller; 2 for a pair that cannot be compared, which the caller reads as null."""
    a, b, z = f"_a{depth}", f"_b{depth}", f"_z{depth}"

    def items(of: str, value: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        listed = exp.Table(
            this=exp.Anonymous(this="json_array_elements", expressions=[_pg_json(value)]),
            ordinality=True,
            alias=exp.TableAlias(
                this=exp.to_identifier(of), columns=[exp.to_identifier("e"), exp.to_identifier("n")]
            ),
        )
        return listed

    def item(of: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        return exp.column("e", table=of)

    ea, eb = item(a), item(b)
    kind_a, kind_b = (_json_kind(_pg_json_text(e)) for e in (ea, eb))

    def both(kind: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        return exp.and_(  # pyright: ignore[reportReturnType]
            exp.EQ(this=kind_a.copy(), expression=exp.Literal.string(kind)),
            exp.EQ(this=kind_b.copy(), expression=exp.Literal.string(kind)),
        )

    def as_(e: exp.Expression, to: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        return exp.Cast(this=_pg_json_scalar(e), to=exp.DataType.build(to))

    if depth == 1:
        nested = _pg_raised(_DEPTH_REFUSED, LIST_COMPARE_TOO_DEEP)
    else:
        nested = _pg_json_list_compare(ea.copy(), eb.copy(), depth - 1)
    pair = exp.Case(
        ifs=[
            exp.If(
                this=both("number"),
                true=_pg_sign(as_(ea, "DOUBLE PRECISION"), as_(eb, "DOUBLE PRECISION")),
            ),
            exp.If(
                this=both("string"),
                true=_pg_sign(_pg_binary(_pg_json_scalar(ea)), _pg_binary(_pg_json_scalar(eb))),
            ),
            exp.If(this=both("boolean"), true=_pg_sign(as_(ea, "BOOLEAN"), as_(eb, "BOOLEAN"))),
            exp.If(this=both("list"), true=nested),
        ],
        default=exp.Literal.number(2),
    )
    decided = (
        exp.select(exp.column("c", table=z))
        .from_(
            exp.select(exp.column("n", table=a), exp.alias_(pair, "c"))
            .from_(items(a, left))
            .join(
                items(b, right),
                on=exp.EQ(this=exp.column("n", table=a), expression=exp.column("n", table=b)),
            )
            .subquery(z)
        )
        .where(exp.NEQ(this=exp.column("c", table=z), expression=exp.Literal.number(0)))
        .order_by(exp.column("n", table=z))
        .limit(1)
    )
    sizes = [
        exp.Anonymous(this="json_array_length", expressions=[_pg_json(v)]) for v in (left, right)
    ]
    return exp.Coalesce(this=exp.Subquery(this=decided), expressions=[_pg_sign(*sizes)])


def _pg_matched(
    name: str,
    values: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
    test: exp.Expression | None,  # pyright: ignore[reportPrivateImportUsage]
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """any_match / all_match / none_match(l[, x -> p]) on PostgreSQL, three-valued as Trino's: on
    an empty list any is false, all and none true; a value that decides answers (a true any, a
    false all); else a null predicate value answers null. A null list is null."""
    if test is None:
        var, predicate = "_x", exp.column("_x")
    else:
        if not (isinstance(test, exp.Lambda) and len(test.expressions) == 1):
            raise ValueError(f"A quantifier takes one element variable: {name}")
        var, predicate = test.expressions[0].name, test.this
    unknown = exp.GT(this=exp.Count(this=exp.Star()), expression=exp.Count(this=predicate.copy()))
    if name == "ALL_MATCH":
        decided = exp.Not(
            this=exp.Coalesce(
                this=exp.Anonymous(this="bool_and", expressions=[predicate.copy()]),
                expressions=[exp.true()],
            )
        )
        then, otherwise = exp.false(), exp.true()
    else:
        decided = exp.Coalesce(
            this=exp.Anonymous(this="bool_or", expressions=[predicate.copy()]),
            expressions=[exp.false()],
        )
        then, otherwise = exp.true(), exp.false()
        if name == "NONE_MATCH":
            then, otherwise = otherwise, then
    answer = exp.Case(
        ifs=[exp.If(this=decided, true=then), exp.If(this=unknown, true=exp.Null())],
        default=otherwise,
    )
    over = exp.select(answer).from_(_pg_unnested(values, var))
    return _pg_null_list(values, exp.Subquery(this=over))


def _pg_unnested(values: exp.Expression, var: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """The list ``values`` as rows of ``var``: UNNEST(l) AS _t(var)."""
    unnest = exp.Unnest(expressions=[values.copy()])
    unnest.set(
        "alias", exp.TableAlias(this=exp.to_identifier("_t"), columns=[exp.to_identifier(var)])
    )
    return unnest


def _pg_null_list(values: exp.Expression, listed: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """``listed``, read from the rows of ``values``, or null for a null list (whose rows are none)."""
    return exp.Case(
        ifs=[exp.If(this=exp.Is(this=values.copy(), expression=exp.Null()), true=exp.Null())],
        default=listed,
    )


def postgres_json_text_lists(tree: exp.Expr) -> exp.Expr:  # REQ-2176
    """A JSON list read as a list of texts (a node's labels, read from its JSON):
    ``CAST(JSON_EXTRACT(v, path) AS VARCHAR[])``, or the JSON_EXTRACT_PATH the PostgreSQL writer
    made of it, in parentheses; Trino and DuckDB cast it as written.
    PostgreSQL casts no json to an array: there it is the list's elements' texts, null for none.
    Read as a list of JSON values (a path's nodes), it is the elements themselves (REQ-2168)."""

    def _listed(node: exp.Expr) -> exp.Expr:
        if not (
            isinstance(node, exp.Cast)
            and isinstance(node.this.unnest(), exp.JSONExtract)
            and node.to.this == exp.DataType.Type.ARRAY
            and (
                node.to.expressions[0].this in exp.DataType.TEXT_TYPES
                or node.to.expressions[0].this == exp.DataType.Type.JSON
            )
        ):
            return node
        value = node.this.unnest()
        as_json = node.to.expressions[0].this == exp.DataType.Type.JSON
        each = "json_array_elements" if as_json else "json_array_elements_text"
        texts = exp.Anonymous(this=each, expressions=[_pg_json(value)])
        return _pg_null_list(value, exp.Array(expressions=[exp.select(texts)]))

    return tree.transform(_listed)


def _pg_reduced(node: exp.Reduce) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """reduce(l, init, (acc, x) -> step, acc -> acc), a fold over a list, on PostgreSQL: a
    recursive scalar subquery from ``init``, each row the next item folded in, the last row's
    accumulator the answer. A null list is null."""
    values, merge, finish = node.this, node.args["merge"], node.args.get("finish")
    if not (isinstance(merge, exp.Lambda) and len(merge.expressions) == 2):
        raise ValueError(f"A fold takes an accumulator and an element variable: {node.sql()}")
    acc, var = (e.name for e in merge.expressions)
    if finish is not None and not (
        isinstance(finish, exp.Lambda)
        and [e.name for e in finish.expressions] == [acc]
        and isinstance(finish.this, (exp.Column, exp.Identifier))
        and finish.this.name == acc
    ):
        raise ValueError(f"A fold's finish is its accumulator: {node.sql()}")
    done = exp.column("_n", table="_r")
    at = exp.Add(this=done, expression=exp.Literal.number(1))
    item = exp.Bracket(this=exp.Paren(this=values.copy()), expressions=[at], offset=1)

    def _read(n: exp.Expr) -> exp.Expr:
        # A lambda's variable is a bare identifier (or an unqualified column) in its body.
        bare = (isinstance(n, exp.Column) and not n.table) or (
            isinstance(n, exp.Identifier)
            and not isinstance(n.parent, (exp.Column, exp.Table, exp.TableAlias, exp.Alias))
            and not (isinstance(n.parent, exp.Dot) and n.arg_key == "expression")
        )
        if bare and n.name == var:
            return item.copy()
        if bare and n.name == acc:
            return exp.column(acc, table="_r")
        return n

    folded = (
        exp.select(at.copy(), merge.this.transform(_read))
        .from_("_r")
        .where(
            exp.LT(
                this=done.copy(),
                expression=exp.Anonymous(this="cardinality", expressions=[values.copy()]),
            )
        )
    )
    rows = exp.union(
        exp.select(exp.Literal.number(0), node.args["initial"].copy()), folded, distinct=False
    )
    named = exp.TableAlias(
        this=exp.to_identifier("_r"), columns=[exp.to_identifier("_n"), exp.to_identifier(acc)]
    )
    last = (
        exp.select(exp.column(acc))
        .from_("_r")
        .order_by(exp.Ordered(this=exp.column("_n"), desc=True))
        .limit(1)
    )
    last.set("with_", exp.With(expressions=[exp.CTE(this=rows, alias=named)], recursive=True))
    return _pg_null_list(values, exp.Subquery(this=last))


def _json_path_key(node: exp.Expr) -> exp.Expr | None:
    """The key a JSON read's path computes, ``'$."' || k || '"'`` (keys() reading each of an
    object's members, gql/expr_context._set_keys): PostgreSQL reads a member by its name."""
    path = node.expression.unnest() if isinstance(node, exp.JSONExtract) else None
    if not (isinstance(path, exp.DPipe) and isinstance(path.this, exp.DPipe)):
        return None
    opened, closed = path.this.this, path.expression
    if not (opened == exp.Literal.string('$."') and closed == exp.Literal.string('"')):
        return None
    return path.this.expression.copy()


def postgres_list_functions(tree: exp.Expr) -> exp.Expr:  # REQ-345
    """``tree`` for a PostgreSQL server, which has none of the list functions a Cypher read names
    (gql/expr_visitor writes Trino's, _rewrite_list_functions_for_duckdb DuckDB's) nor lambdas:

    - ``element_at(l, i)``, 1-based with a negative ``i`` from the end, is ``(l)[i]``, from the
      end ``(l)[cardinality(l) + 1 + i]``; null past either end, as Trino's;
    - ``slice(l, start, length)`` is ``(l)[start:start + length - 1]``;
    - ``transform(l, x -> e)`` is ``ARRAY(SELECT e FROM UNNEST(l) AS _t(x))``, null for a null l;
    - ``any_match`` / ``all_match`` / ``none_match`` aggregate the predicate over the list's
      rows (_pg_matched); ``reduce`` is a recursive fold (_pg_reduced);
    - ``range_step(s)`` is ``s``, raising where it is 0; ``type_refused('m')`` raises ``m`` where
      its branch is reached;
    - ``json_kind``, ``json_size``, ``json_order_key`` and ``json_list_compare`` read a JSON
      value's text, as on the other engines;
    - ``json_keys(v)`` is the list of an object's keys, each read by its name (_json_path_key).

    A map's key (``element_at(m, 'k')``) is not a list's index: it is postgres_maps'."""

    def _lowered(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Case):
            return _refused_branches(node)
        if (key := _json_path_key(node)) is not None:
            return exp.Anonymous(
                this="json_extract_path", expressions=[node.this.transform(_lowered), key]
            )
        if isinstance(node, exp.Transform):
            values = node.this.transform(_lowered)
            fn = node.expression
            if not (isinstance(fn, exp.Lambda) and len(fn.expressions) == 1):
                raise ValueError(f"A projected list takes one element variable: {node.sql()}")
            var = fn.expressions[0].name
            listed = exp.select(fn.this.transform(_lowered)).from_(_pg_unnested(values, var))
            return _pg_null_list(values, exp.Array(expressions=[listed]))
        if isinstance(node, exp.Reduce):
            return _pg_reduced(
                exp.Reduce(
                    **{k: v.transform(_lowered) for k, v in node.args.items() if v is not None}
                )
            )
        if isinstance(node, exp.JSONKeys):
            value = node.this.transform(_lowered)
            named = exp.Anonymous(this="json_object_keys", expressions=[_pg_json(value)])
            return _pg_null_list(value, exp.Array(expressions=[exp.select(named)]))
        if not isinstance(node, exp.Anonymous) or node.name.upper() not in _PG_LIST_FUNCTIONS:
            return node
        # Recurse first: transform is pre-order and skips a replaced node's children.
        args = [a.transform(_lowered) for a in node.expressions]
        name = node.name.upper()
        if name == "ELEMENT_AT":
            values, at = args
            if isinstance(at, exp.Literal) and at.is_string:
                return exp.Anonymous(this=node.name, expressions=args)
            return _pg_element_at(values, at)
        if name == "SLICE":
            values, start, length = args
            end = exp.Sub(
                this=exp.Add(this=start.copy(), expression=length), expression=exp.Literal.number(1)
            )
            return exp.Bracket(
                this=exp.Paren(this=values),
                expressions=[exp.Slice(this=start, expression=end)],
                offset=1,
            )
        if name in ("ANY_MATCH", "ALL_MATCH", "NONE_MATCH"):
            return _pg_matched(name, args[0], args[1] if len(args) > 1 else None)
        if name == "RANGE_STEP":
            (step,) = args
            failed = _pg_raised(_RANGE_REFUSED, RANGE_STEP_ZERO)
            return exp.Case(
                ifs=[
                    exp.If(
                        this=exp.EQ(this=step.copy(), expression=exp.Literal.number(0)), true=failed
                    )
                ],
                default=step,
            )
        if name == "TYPE_REFUSED":
            (message,) = args
            return _pg_raised(_TYPE_REFUSED, message.name)
        if name == "JSON_KIND":
            (value,) = args
            return _json_kind(_pg_json_text(value))
        if name == "JSON_SIZE":
            # A JSON value's size: a list's items, a string's characters (expr_visitor).
            (value,) = args
            kind = _json_kind(_pg_json_text(value))
            return exp.Case(
                ifs=[
                    exp.If(
                        this=exp.EQ(this=kind, expression=exp.Literal.string("list")),
                        true=exp.Anonymous(this="json_array_length", expressions=[_pg_json(value)]),
                    ),
                    exp.If(
                        this=exp.EQ(this=kind.copy(), expression=exp.Literal.string("string")),
                        true=exp.Length(this=_pg_json_scalar(value)),
                    ),
                ]
            )
        if name == "JSON_ORDER_KEY":
            (value,) = args
            text = _pg_json_text(value)
            number = exp.TryCast(this=text.copy(), to=exp.DataType.build("DOUBLE"))
            key = _json_order_key(
                _pg_json(value),
                text,
                field=lambda v, k: exp.Anonymous(
                    this="json_extract_path", expressions=[v.copy(), exp.Literal.string(k)]
                ),
                number=postgres_try_casts(number),  # pyright: ignore[reportArgumentType]
            )
            *ranks, ended = key.expressions
            return exp.Anonymous(this=key.name, expressions=[*ranks, _pg_binary(ended)])
        if name == "JSON_ITEMS":
            (value,) = args
            return _json_items(_pg_json(value), "postgres")
        left, right = args  # JSON_LIST_COMPARE
        return exp.Nullif(this=_pg_json_list_compare(left, right), expression=exp.Literal.number(2))

    def _refused_branches(case: exp.Case) -> exp.Expr:
        """A CASE whose branch is type_refused('m'): PostgreSQL's raise is an integer, which the
        CASE's other branches need not be, so the raise is the branch's test, reached where the
        test holds (CASE WHEN (CASE WHEN test THEN raise = 0 END) THEN NULL ...)."""
        for branch in case.args.get("ifs") or []:
            refused = branch.args.get("true")
            if isinstance(refused, exp.Anonymous) and refused.name.upper() == "TYPE_REFUSED":
                (message,) = refused.expressions
                raised = exp.EQ(
                    this=_pg_raised(_TYPE_REFUSED, message.name), expression=exp.Literal.number(0)
                )
                branch.set("this", exp.Case(ifs=[exp.If(this=branch.this, true=raised)]))
                branch.set("true", exp.Null())
        return case

    return tree.transform(_lowered)


def _pg_element_at(values: exp.Expression, at: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """element_at(l, i) on PostgreSQL: ``(l)[i]``, a negative ``i`` counted from the end."""

    def read(index: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        return exp.Bracket(this=exp.Paren(this=values.copy()), expressions=[index], offset=1)

    size = exp.Anonymous(this="cardinality", expressions=[values.copy()])
    from_end = exp.Add(
        this=exp.Add(this=size, expression=exp.Literal.number(1)), expression=at.copy()
    )
    if isinstance(at, exp.Literal) or (
        isinstance(at, exp.Neg) and isinstance(at.this, exp.Literal)
    ):
        return read(from_end if int(at.to_py()) < 0 else at.copy())
    return exp.Case(
        ifs=[
            exp.If(
                this=exp.LT(this=at.copy(), expression=exp.Literal.number(0)), true=read(from_end)
            )
        ],
        default=read(at.copy()),
    )


def postgres_maps(tree: exp.Expr) -> exp.Expr:  # REQ-345
    """``tree`` for a PostgreSQL server, which has no MAP type: a Cypher map is jsonb.

    - ``MAP(ARRAY[k, ...], ARRAY[v, ...])`` (gql/expr_visitor, each value its JSON) is
      ``JSONB_BUILD_OBJECT(k, v, ...)``;
    - a key's value, ``element_at(m, 'k')``, is ``m -> 'k'``, null where the map has no such key;
      read as JSON (``CAST(element_at(m, 'k') AS JSON)``) it is that jsonb, which PostgreSQL casts
      to a number or a boolean as it casts no json;
    - ``map_keys(m)`` is ``ARRAY(SELECT jsonb_object_keys(m))``, null for a null map."""

    def _key_read(node: exp.Expr) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]
        if not (isinstance(node, exp.Anonymous) and node.name.upper() == "ELEMENT_AT"):
            return None
        held, key = node.expressions
        if not (isinstance(key, exp.Literal) and key.is_string):
            return None
        as_jsonb = exp.Cast(this=held.transform(_lowered), to=exp.DataType.build("JSONB"))
        return exp.JSONExtract(this=as_jsonb, expression=key.copy(), only_json_types=True)

    def _lowered(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Cast) and node.to.is_type(exp.DataType.Type.JSON):
            read = _key_read(node.this)
            if read is not None:
                return read
        read = _key_read(node)
        if read is not None:
            return read
        if isinstance(node, exp.Map):
            keys, values = node.args.get("keys"), node.args.get("values")
            if not (isinstance(keys, exp.Array) and isinstance(values, exp.Array)):
                raise ValueError(f"A map is built from its keys and values listed: {node.sql()}")
            pairs = [
                part.transform(_lowered)
                for pair in zip(keys.expressions, values.expressions, strict=True)
                for part in pair
            ]
            return exp.Anonymous(this="JSONB_BUILD_OBJECT", expressions=pairs)
        if isinstance(node, exp.MapKeys):
            held = node.this.transform(_lowered)
            named = exp.Anonymous(
                this="JSONB_OBJECT_KEYS",
                expressions=[exp.Cast(this=held.copy(), to=exp.DataType.build("JSONB"))],
            )
            return _pg_null_list(held, exp.Array(expressions=[exp.select(named)]))
        return node

    return tree.transform(_lowered)


_MAP_CALLED = re.compile(r"\b(?:map|map_keys|element_at)\s*\(", re.IGNORECASE)


def postgres_json_of_text(tree: exp.Expr) -> exp.Expr:  # REQ-345
    """``tree`` for a PostgreSQL server, which cannot tell the type of a quoted literal TO_JSON
    is given (to_json is polymorphic): each such literal (an item of a Cypher list of several
    types, gql/expr_visitor) is the text it is."""

    def _typed(node: exp.Expr) -> exp.Expr:
        if (
            isinstance(node, exp.Anonymous)
            and node.name.upper() == "TO_JSON"
            and len(node.expressions) == 1
            and isinstance(node.expressions[0], exp.Literal)
            and node.expressions[0].is_string
        ):
            text = exp.Cast(this=node.expressions[0].copy(), to=exp.DataType.build("TEXT"))
            return exp.Anonymous(this=node.name, expressions=[text])
        return node

    return tree.transform(_typed)


_TO_JSON_CALLED = re.compile(r"\bto_json\s*\(\s*'", re.IGNORECASE)

#: The list functions postgres_list_functions renders, as the IR names them.
_PG_LIST_FUNCTIONS = frozenset(
    {
        "ELEMENT_AT",
        "SLICE",
        "ANY_MATCH",
        "ALL_MATCH",
        "NONE_MATCH",
        "RANGE_STEP",
        "TYPE_REFUSED",
        "JSON_KIND",
        "JSON_SIZE",
        "JSON_ORDER_KEY",
        "JSON_LIST_COMPARE",
        "JSON_ITEMS",
    }
)
_PG_LIST_CALLED = re.compile(
    r"\b(?:%s|transform|reduce|json_keys)\s*\(" % "|".join(n.lower() for n in _PG_LIST_FUNCTIONS),
    re.IGNORECASE,
)


def snowflake_try_casts(tree: exp.Expr) -> exp.Expr:  # REQ-778
    """``tree`` for Snowflake, whose TRY_CAST takes text only (sqlglot writes a plain CAST of a
    value it cannot see is text): each null-on-failure cast reads its value as text first."""

    def _lowered(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.TryCast):
            return node
        text = exp.Cast(this=node.this.copy(), to=exp.DataType.build("VARCHAR"))
        return exp.TryCast(this=text, to=node.to.copy(), requires_string=True)

    return tree.transform(_lowered)


# A number as MySQL's CAST reads one -- the text it converts, rather than reading 0 or a prefix.
_MYSQL_INTEGER = "^[+-]?[0-9]+$"
_MYSQL_REAL = "^[+-]?([0-9]+[.]?[0-9]*|[.][0-9]+)([eE][+-]?[0-9]+)?$"


def mysql_try_casts(tree: exp.Expr) -> exp.Expr:  # REQ-778
    """``tree`` for MySQL, which has no null-on-failure cast and whose CAST of 'ab' is 0: a number
    is converted where its text reads as one, a boolean where it is 'true' or 'false', else null.
    A cast to text never fails and stays one."""

    def _lowered(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.TryCast):
            return node
        value, to = node.this, node.to
        cast = exp.Cast(this=value.copy(), to=to.copy())
        trimmed = exp.Trim(this=value.copy())
        if to.is_type(*exp.DataType.INTEGER_TYPES):
            pattern = _MYSQL_INTEGER
        elif to.is_type(*exp.DataType.REAL_TYPES):
            pattern = _MYSQL_REAL
        elif to.is_type(exp.DataType.Type.BOOLEAN):
            return exp.Case(
                this=exp.Lower(this=trimmed),
                ifs=[
                    exp.If(this=exp.Literal.string("true"), true=exp.true()),
                    exp.If(this=exp.Literal.string("false"), true=exp.false()),
                ],
            )
        else:
            return cast
        matches = exp.RegexpLike(this=trimmed, expression=exp.Literal.string(pattern))
        return exp.Case(ifs=[exp.If(this=matches, true=cast)])

    return tree.transform(_lowered)


def clickhouse_try_casts(tree: exp.Expr) -> exp.Expr:  # REQ-778
    """``tree`` for ClickHouse, whose CAST to a Nullable type still fails on text that does not
    parse: each null-on-failure cast is ``accurateCastOrNull``."""

    def _lowered(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.TryCast):
            return node
        to = node.to.copy()
        to.set("nullable", False)
        return exp.Anonymous(
            this="accurateCastOrNull",
            expressions=[node.this.copy(), exp.Literal.string(to.sql(dialect="clickhouse"))],
        )

    return tree.transform(_lowered)


#: The targets whose own null-on-failure cast sqlglot does not write (REQ-778).
#: The dialects whose cast does not read an array's text form ('{1,2}'), array_in's.
_ARRAY_TEXT_UNREAD = ("trino", "presto", "athena", "clickhouse", "bigquery")

_OWN_TRY_CASTS = {
    "postgres": postgres_try_casts,
    "snowflake": snowflake_try_casts,
    "mysql": mysql_try_casts,
    "clickhouse": clickhouse_try_casts,
}


def _text_read(tree: exp.Expr) -> str:
    """The text of ``tree`` that the steps' mention tests read (REQ-913: walk-test), a vector's
    numbers left out: each of some twenty tests would read all of them (REQ-2404)."""
    return function_macros.without_number_lists(tree.sql(dialect="postgres"))


def _statement(pg_sql: str | exp.Expr, written: str | None = None) -> tuple[exp.Expr, str]:
    """The statement's tree, and the text the steps' mention tests read (REQ-913: walk-test, each
    such test only decides whether a step walks the tree). A tree is the pipeline's, owned by this
    call and changed in place; its text is written once for those tests. ``written``: the tree's
    PostgreSQL text where its caller already wrote it, read in place of a second write
    (REQ-2403)."""
    if isinstance(pg_sql, exp.Expr):
        if written is not None:
            return pg_sql, function_macros.without_number_lists(written)
        return pg_sql, _text_read(pg_sql)
    # REQ-913: client-statement -- the statement as a caller holds it, read once where it enters
    # the transpile; every step after this reads and writes the tree.
    return sqlglot.parse_one(pg_sql, read="postgres"), pg_sql


def said_again(tree: exp.Expr, said: str, before: int) -> str:
    """``said``, or the text of ``tree`` where a step changed the tree since its hash was
    ``before``: the mention tests after it read what the steps before them wrote (REQ-913:
    walk-test)."""
    return said if hash(tree) == before else _text_read(tree)


def _said_now(tree: exp.Expr, said: str, before: int) -> tuple[str, int]:
    """:func:`_said_again`, and the hash of ``tree`` the next step's change is told by."""
    now = hash(tree)
    return (said if now == before else _text_read(tree)), now


def transpile(
    pg_sql: str | exp.Expr,
    target_dialect: str,
    *,
    pgvector: bool = False,
    quote_identifiers: bool = False,
    column_types: ColumnTypes | None = None,
    generated: bool,
    engine_kind: str | None = None,
    json_build_object: bool = False,
) -> str:  # REQ-066, REQ-068, REQ-229, REQ-423, REQ-913, REQ-2236
    """Transpile PostgreSQL-dialect SQL to a target dialect.

    Args:
        pg_sql: the statement in PostgreSQL dialect: the pipeline's expression (REQ-913: the
            request's one tree, which this call owns and changes in place, written once here), or
            text from a caller that holds the statement as text, read once.
        target_dialect: SQLGlot dialect name (e.g. "trino", "postgres", "mysql").
        pgvector: the statement runs on a PostgreSQL source with the pgvector extension, whose
            own operator a similarity search is then written with (REQ-423).
        quote_identifiers: send every identifier quoted, for a source written in another
            dialect's text whose database folds an unquoted name to upper case (REQ-1671).
        column_types: the registered column types of the tables the statement reads, by the
            names it gives them, for a dialect whose forms read their operands' types
            (``typed_columns.TYPED_DIALECTS``, REQ-2236). Without them such a dialect refuses
            what it cannot write untyped.
        generated: Provisa wrote ``pg_sql`` from a graph IR (Cypher, SPARQL, GraphQL: the compiled
            path), where a list of lists is a nested list. False is SQL a client wrote (pgwire,
            /data/sql, Flight SQL), whose array of more than one dimension is read as PostgreSQL
            reads it (REQ-2236).
        engine_kind: the federation engine kind the statement runs on, for a product that shares
            another's dialect but answers some form differently (openGauss: the postgres dialect,
            bytea LIKE matched byte-wise, REQ-2236). None for a statement no engine runs.
        json_build_object: a PostgreSQL statement's JSON_OBJECT(...) written as the flat
            json_build_object(...) (:func:`json_objects_built`), as a source of that dialect is
            sent it DIRECT, and as the pg engine runs it (REQ-902).

    Returns:
        SQL string in target dialect.
    """
    if isinstance(pg_sql, str) and not pg_sql.strip():
        # PostgreSQL's empty query holds no statement, so it is written as none in every dialect,
        # as SQLGlot's own transpile of it answered before the steps read one tree.
        return ""
    tree = lowered(
        pg_sql,
        target_dialect,
        pgvector=pgvector,
        quote_identifiers=quote_identifiers,
        column_types=column_types,
        generated=generated,
        engine_kind=engine_kind,
        json_build_object=json_build_object,
    )
    return _written(tree, target_dialect, identifies(target_dialect, quote_identifiers))


def lowered(
    pg_sql: str | exp.Expr,
    target_dialect: str,
    *,
    pgvector: bool = False,
    quote_identifiers: bool = False,
    column_types: ColumnTypes | None = None,
    generated: bool,
    engine_kind: str | None = None,
    json_build_object: bool = False,
    written: str | None = None,
) -> exp.Expr:  # REQ-913
    """:func:`transpile`'s tree, every step taken, ready to be written by :func:`written` (with
    the same ``quote_identifiers``). A tree ``pg_sql`` is this call's and is changed in place;
    ``written``, its PostgreSQL text where the caller already wrote it (:func:`_statement`)."""
    tree, said = _statement(pg_sql, written)
    tree, _identify = _lowered(
        tree,
        said,
        target_dialect,
        pgvector=pgvector,
        quote_identifiers=quote_identifiers,
        column_types=column_types,
        generated=generated,
        engine_kind=engine_kind,
        json_build_object=json_build_object,
    )
    return tree


def identifies(target_dialect: str, quote_identifiers: bool = False) -> bool:
    """Whether a statement lowered for ``target_dialect`` is written with every identifier quoted
    (see :func:`_lowered`, REQ-1730): asked for, or a dialect folding an unquoted name to upper
    case."""
    return quote_identifiers or target_dialect in ("snowflake", "oracle")


def written(
    tree: exp.Expr, target_dialect: str, *, quote_identifiers: bool = False
) -> str:  # REQ-913
    """A lowered tree (:func:`lowered`, :func:`trino_lowered`, :func:`duckdb_lowered`) written
    in ``target_dialect``: the one render."""
    return _written(tree, target_dialect, identifies(target_dialect, quote_identifiers))


@dataclasses.dataclass(frozen=True)
class Lowered:  # REQ-913
    """A statement lowered for one dialect (:func:`lowered`) and kept as its tree, so a value
    never reaches what is kept: written as text (:meth:`text`) or, at execute time, for a
    driver's bind style with the values (:meth:`bound`), each render on its own copy."""

    tree: exp.Expr
    dialect: str
    quote_identifiers: bool = False
    #: A read of the engine's own catalog (its data dictionary: ``all_tables``, Snowflake's
    #: ``information_schema``), whose names are written as their author wrote them: unquoted,
    #: folded by the engine as its dictionary's names are, unless quoted. A dialect that quotes
    #: every identifier (:func:`identifies`) would write ``"all_tables"``, which names no
    #: dictionary view on an engine folding to upper case.
    dictionary: bool = False
    #: What the role it runs for is served, which each statement bound of it carries
    #: (:attr:`BoundStatement.served`).
    served: Any = dataclasses.field(default=None, compare=False, repr=False)

    @property
    def identify(self) -> bool:
        """Whether every identifier is written quoted."""
        return not self.dictionary and identifies(self.dialect, self.quote_identifiers)

    def text(self) -> str:
        """The statement written in its dialect, its parameters as the dialect writes them."""
        return _written(self.tree.copy(), self.dialect, self.identify)

    def bound(
        self,
        style: BindStyle,
        values: Sequence[object],  # object-ok: the statement's bound values, of any bindable type
        *,
        wrap: Callable[[exp.Expr], exp.Expr] | None = None,
    ) -> BoundStatement:
        """The statement written for a driver of ``style`` with ``values`` (``$1`` first),
        ``wrap`` (a :mod:`bind_style` tree wrapper) applied first. For a ``TREE`` style it also
        carries its own copy of the written tree (:attr:`BoundStatement.tree`), independent of
        :attr:`tree`; the text is still written once, for the trace and the span.

        A statement is written once for its tree, style and count of values
        (:func:`_written_once`): a repeated request binds its values into it and writes nothing
        again (REQ-1877), a style that writes them into the text included. So is one run in
        :func:`bind_style.execute_immediate`, which is how Trino over Flight runs every
        statement; one in any other wrapper is written per request, from a copy."""

        def rerender(outer: Callable[[exp.Expr], exp.Expr]) -> BoundStatement:
            inner = wrap
            return self.bound(
                style, values, wrap=outer if inner is None else (lambda t: outer(inner(t)))
            )

        listed = _with_elements(self.tree, self.dialect, values)
        if listed is not None:
            tree, given = listed
            if wrap is not None:
                tree = wrap(tree)
            bound = dataclasses.replace(
                bound_text(tree, self.dialect, self.identify, style, given),
                rerender=rerender,
                lowered=tree,
                served=self.served,
            )
            _traced(self.dialect, bound.text)
            return bound
        wrap = _with_lists_told(self.tree, self.dialect, values, wrap)
        if wrap is None or wrap is execute_immediate:
            written, wrapped = _written_once(
                self.tree, self.dialect, self.identify, style, len(values), wrap
            )
            # The kept tree, never changed after it is kept (_written_once): the text is its render.
            lowered = self.tree if wrapped is None else wrapped
            bound = written.bind(values, rerender=rerender, lowered=lowered)
        else:
            tree = wrap(self.tree.copy())
            bound = dataclasses.replace(
                bound_text(tree, self.dialect, self.identify, style, values),
                rerender=rerender,
                lowered=tree,
            )
        _traced(self.dialect, bound.text)
        return bound if self.served is None else dataclasses.replace(bound, served=self.served)

    def numbered(self, count: int) -> Written:
        """The statement written once with its ``count`` values as ``$1``, ``$2`` ..., as
        PostgreSQL itself takes them: what a kept read binds each request's values into
        (REQ-2404). A statement written for each list bound to it (``bound_lists``) has no such
        form: a TypeError, as of a value the compiled binder does not hold."""
        if self.dialect in bound_lists.WITHOUT_LISTS and _lists_of(self.tree):
            raise TypeError(f"a comparison with a bound list, written for each on {self.dialect}")
        return _written_once(self.tree, self.dialect, self.identify, DOLLAR, count, None)[0]

    def edited(self, edit: Callable[[exp.Expr], exp.Expr | None]) -> "Lowered | None":
        """A copy of the statement changed by ``edit`` (which changes the copy and answers it, or
        answers None when the edit does not apply: then None)."""
        changed = edit(self.tree.copy())
        return None if changed is None else dataclasses.replace(self, tree=changed)


#: Where a comparison with ANY or ALL is written otherwise than as it is said (polyfill.quantified).
_QUANTIFIED = {
    "bigquery": bigquery_lists,
    "clickhouse": clickhouse_quantified,
    "duckdb": duckdb_quantified,
    **dict.fromkeys(bound_lists.WITHOUT_LISTS, bound_lists),
}


def _with_elements(
    tree: exp.Expr,
    dialect: str,
    values: Sequence[object],  # object-ok: the statement's bound values, of any bindable type
) -> tuple[exp.Expr, tuple[object, ...]] | None:
    """A copy of ``tree`` written of the elements of the lists bound to it, and what it then binds,
    where ``dialect`` compares with no list (:func:`bound_lists.with_elements`); None for every
    other statement."""
    if dialect not in bound_lists.WITHOUT_LISTS or not _lists_of(tree):
        return None
    return bound_lists.with_elements(tree, values, dialect)


def _with_lists_told(
    tree: exp.Expr,
    dialect: str,
    values: Sequence[object],  # object-ok: the statement's bound values, of any bindable type
    wrap: Callable[[exp.Expr], exp.Expr] | None,
) -> Callable[[exp.Expr], exp.Expr] | None:
    """``wrap`` after ``tree``'s comparisons with a bound list whose values change their form (one
    that holds none, most of all) are written as it is of them (REQ-913); ``wrap`` itself for every
    other statement, whose one text is kept."""
    if dialect not in _QUANTIFIED or dialect in bound_lists.WITHOUT_LISTS:
        return wrap
    told = _QUANTIFIED[dialect].without_values(values)
    if told is None or not _lists_of(tree).intersection(range(1, len(values) + 1)):
        return wrap
    if wrap is None:
        return told
    return lambda tree: wrap(told(tree))


_LISTS = "lists"  # what _lists_of holds on a tree (kept_on)


def _lists_of(tree: exp.Expr) -> frozenset[int]:
    """:func:`quantified_lists.lists_of`, read once for a tree."""
    kept = kept_on(tree)
    lists = kept.get(_LISTS)
    if lists is None:
        lists = kept[_LISTS] = quantified_lists.lists_of(tree)
    return lists


_WRITTEN = "written"  # what _written_once holds on a tree (kept_on): {shape: what is written of it}


def _written_once(
    tree: exp.Expr,
    dialect: str,
    identify: bool,
    style: BindStyle,
    count: int,
    wrap: Callable[[exp.Expr], exp.Expr] | None,
) -> tuple[Written, exp.Expr | None]:  # REQ-913, REQ-1877
    """``tree`` written for ``style`` and ``count`` values (:func:`bind_style.written_once`), in
    ``wrap`` when there is one, beside the wrapped tree; once per tree. A statement is kept as its
    tree (a plan's DIRECT :class:`Lowered`, its ENGINE physical tree) and never changed after it is
    kept, so what is written from it is kept with it. Written from a copy, so the kept tree is
    unchanged."""
    by_shape = kept_on(tree).setdefault(_WRITTEN, {})
    # Two styles of one name may write a value differently (bind_style.clickhouse_typed).
    shape = (dialect, identify, style, style.placeholder, style.literal, count, wrap)
    written = by_shape.get(shape)
    if written is None:
        root = tree.copy() if wrap is None else wrap(tree.copy())
        written = (
            written_once(root, dialect, identify, style, count),
            None if wrap is None else root,
        )
        by_shape[shape] = written
    return written


def lowered_statement(
    pg_sql: str | exp.Expr,
    target_dialect: str,
    *,
    pgvector: bool = False,
    quote_identifiers: bool = False,
    column_types: ColumnTypes | None = None,
    generated: bool,
    engine_kind: str | None = None,
    json_build_object: bool = False,
    dictionary: bool = False,
    written: str | None = None,
) -> Lowered:  # REQ-913
    """:func:`lowered` kept with what renders it (:class:`Lowered`). A tree ``pg_sql`` is this
    call's and is changed in place. ``dictionary``: a read of the engine's own catalog, its names
    written as authored (:attr:`Lowered.dictionary`). ``written``: as :func:`lowered`'s."""
    tree = lowered(
        pg_sql,
        target_dialect,
        pgvector=pgvector,
        quote_identifiers=quote_identifiers,
        column_types=column_types,
        generated=generated,
        engine_kind=engine_kind,
        json_build_object=json_build_object,
        written=written,
    )
    return Lowered(tree, target_dialect, quote_identifiers, dictionary)


def transpile_bound(
    pg_sql: str | exp.Expr,
    target_dialect: str,
    style: BindStyle,
    values: Sequence[object],  # object-ok: the statement's bound values, of any bindable type
    *,
    wrap: Callable[[exp.Expr], exp.Expr] | None = None,
    pgvector: bool = False,
    quote_identifiers: bool = False,
    column_types: ColumnTypes | None = None,
    generated: bool,
    engine_kind: str | None = None,
    json_build_object: bool = False,
) -> BoundStatement:  # REQ-913
    """:func:`transpile` for a driver: the statement lowered as :func:`transpile` lowers it,
    ``wrap`` (a :mod:`bind_style` tree wrapper the driver runs it in, or None for none) applied
    to the lowered tree, and the one render writing each parameter in the driver's ``style``
    with ``values`` (the ``$N`` values, ``$1`` first) in the order the driver binds them."""
    tree, said = _statement(pg_sql)
    tree, identify = _lowered(
        tree,
        said,
        target_dialect,
        pgvector=pgvector,
        quote_identifiers=quote_identifiers,
        column_types=column_types,
        generated=generated,
        engine_kind=engine_kind,
        json_build_object=json_build_object,
    )
    listed = _with_elements(tree, target_dialect, values)
    if listed is not None:
        tree, values = listed
    wrap = _with_lists_told(tree, target_dialect, values, wrap)
    if wrap is not None:
        # The wrapper becomes the root, so a root a step lifted out of its parent is wrapped as
        # its own copy, its parent left as it was.
        tree = wrap(tree.copy() if tree.parent is not None else tree)
    bound = bound_text(tree, target_dialect, identify, style, values)
    _traced(target_dialect, bound.text)
    return bound


def _written(tree: exp.Expr, target_dialect: str, identify: bool) -> str:
    """``tree`` written in ``target_dialect``: the one place a statement becomes text (REQ-913).
    :func:`transpile_bound` writes it with a driver's bind style (``bind_style.bound_text``)."""
    # In place, the tree being this call's; a root a step lifted out of its parent keeps its copy,
    # for the generator reads a root's parent.
    result = tree.sql(dialect=target_dialect, identify=identify, copy=tree.parent is not None)
    if target_dialect == "trino" and tree.find(pg_forms_geometric.RoutinesHead) is None:
        # A tree holding its writer node writes its routines itself: at its root, or beneath a
        # statement built over a physical tree (CREATE TABLE AS, INSERT, ``store_sql``).
        result = pg_forms_geometric.routines_head(tree) + result
    _traced(target_dialect, result)
    return result


def _traced(target_dialect: str, result: str) -> None:
    from provisa.observability.stage_trace import trace_stage

    trace_stage(f"transpile.{target_dialect}", result)


#: The dialects whose WITH takes PostgreSQL's [NOT] MATERIALIZED, and the products of one of them
#: whose does not.
_SAYS_MATERIALIZED = frozenset({"postgres", "duckdb", "sqlite"})
_SAYS_IT_NOT = frozenset({"greenplum", "opengauss"})


def _without_materialized(said: str, tree: exp.Expr) -> exp.Expr:
    """``tree`` with no WITH query marked MATERIALIZED or NOT, for an engine whose grammar has no
    such words: how a query is computed, never what it answers."""
    if "materialized" in said.lower():
        for cte in tree.find_all(exp.CTE):
            cte.set("materialized", None)
    return tree


class JoinGroupRefused(ValueError):  # REQ-039, REQ-263
    """A parenthesised join group with no flat form, or in a FROM with a condition that reads a name
    from outside its join, on ClickHouse. It would read a name of the group's (``trips.fare``) as a
    column of a relation around the statement, and a name of the row around as one of a relation
    beside the join."""

    sqlstate = "0A000"  # feature_not_supported

    def __init__(self) -> None:
        super().__init__(
            "this parenthesised join has no form on ClickHouse: join each table with no "
            "parentheses, and qualify each column of an ON by a table that join reads"
        )


def _groups_unparenthesised(tree: exp.Expr) -> None:  # REQ-039, REQ-263
    """Each join group of ``tree`` with no alias as the flat join it is, in place, or refused:
    ClickHouse reads one as ``(SELECT * FROM ..)``."""
    from provisa.compiler.join_groups import groups_flattened, groups_left, groups_pair_every_row

    groups_flattened(tree)
    if groups_left(tree):
        raise JoinGroupRefused
    groups_pair_every_row(tree)


def _lowered(
    tree: exp.Expr,
    said: str,
    target_dialect: str,
    *,
    pgvector: bool,
    quote_identifiers: bool,
    column_types: ColumnTypes | None,
    generated: bool,
    engine_kind: str | None,
    json_build_object: bool,
) -> tuple[exp.Expr, bool]:  # REQ-913
    """``tree`` with every step of :func:`transpile` taken, each of the tree, ready to be written
    in ``target_dialect``; and whether every identifier is written quoted. ``said`` is the text
    the steps' mention tests read (REQ-913: walk-test)."""
    # REQ-2236: the statement as given, whose columns pgwire describes (a NULL column's type on
    # ClickHouse, typed_null_columns): the steps below change the tree in place.
    before = hash(tree)
    # REQ-2204: first, while each call still holds the name it is called by.
    tree = keyword_calls.named_as_called(said, tree, target_dialect, _is_a_value)
    said, before = _said_now(tree, said, before)
    if generated:
        tree = each_step_read_once(said, tree, target_dialect)
    tree = resolve_object_lists(said, tree, target_dialect)
    said, before = _said_now(tree, said, before)
    # REQ-2320: an operation of a natively array column, as any other array's from here.
    tree = resolve_native_arrays(said, tree, target_dialect)
    said, before = _said_now(tree, said, before)
    given, given_said = (tree.copy(), said) if target_dialect == "clickhouse" else (tree, said)
    if target_dialect == "clickhouse":
        # REQ-2236: a literal PostgreSQL's input refuses raises its error before any form reads it.
        from provisa.transpiler.polyfill.instants import refuse_past_range

        refuse_past_range(said, tree)
        _groups_unparenthesised(tree)
        # REQ-263: a CTE read through a column alias list, which ClickHouse ignores on a name,
        # read by place before any step reads its columns by name.
        # REQ-039: and a column a derived table gives of a join, by the name PostgreSQL gives it.
        from provisa.transpiler.clickhouse_column_lists import outputs_named, placed

        tree = outputs_named(placed(tree))
        said, before = _said_now(tree, said, before)
    # REQ-2167: a call ClickHouse answers in DuckDB's form, held out of what follows.
    tree, ported = polyfill_ported.held_out(said, tree, target_dialect, generated=generated)
    # From here each step's mention test reads what the steps before it wrote (REQ-913:
    # walk-test), as each read the text the one before wrote before the steps read one tree: a
    # fold writes a cast (numeric_in's to numeric), a form a call (macaddr8_eq's regexp_replace).
    tree = pg_forms_type_io.readable(said, tree, target_dialect)  # REQ-2171
    said, before = _said_now(tree, said, before)
    tree = _within_group_unqualified(said, tree)
    said, before = _said_now(tree, said, before)
    if target_dialect != "duckdb":  # DuckDB's form is pg_functions.typed_calls'
        tree = pg_functions.pg_xml.for_dialect(said, tree, target_dialect)  # REQ-2167
        said, before = _said_now(tree, said, before)
        tree = _regexp_replace_by_name(said, tree)  # its flag is read below
        said, before = _said_now(tree, said, before)
    if target_dialect != "postgres":
        # REQ-2171; on Trino a literal's decimal of its digits alone (pg_literals.TIGHT)
        room = TIGHT if target_dialect in ("trino", "presto", "athena") else ROOM
        tree = exact_inputs(said, tree, room)
        said, before = _said_now(tree, said, before)
    if target_dialect == "clickhouse":
        # REQ-2171 (issue #429): a decimal literal computed or compared in as PostgreSQL's numeric.
        tree = numeric_operands(said, tree)
        said, before = _said_now(tree, said, before)
    # REQ-2320: the standard's JSON functions, before the steps that read what their forms call.
    tree = json_standard.resolved(said, tree, target_dialect)
    said, before = _said_now(tree, said, before)
    tree = pg_money.lowered_tree(said, tree, target_dialect)
    said, before = _said_now(tree, said, before)
    tree = pg_forms_enum.lowered(said, tree, target_dialect)
    said, before = _said_now(tree, said, before)
    # REQ-1730: an identifier UNQUOTED in the source SQL (the common case for a raw/direct query —
    # governed GraphQL/Cypher-compiled queries already force `quoted=True`, see stage2.py's
    # `_expand_star`) stays unquoted through the transpile by default, which is harmless for every
    # target whose own unquoted-identifier folding already matches Provisa's lowercase DDL
    # (Postgres/Trino/DuckDB/MySQL fold to lowercase; BigQuery is case-insensitive) — but Snowflake
    # is the one dialect here that folds an UNQUOTED identifier to UPPERCASE by default, so
    # `product_id` (unquoted) resolved to a column literally named `PRODUCT_ID`, which never
    # exists — every landed/attached table's columns are created quoted-lowercase (REQ-1652's own
    # convention). Verified live (REQ-1730 engine-swap harness, 2026-09-20): first-ever live
    # mongodb -> snowflake query, "invalid identifier 'PRODUCT_ID'". `identify=True` forces every
    # identifier in the OUTPUT to be quoted regardless of how it was written in the input, which is
    # a no-op for the already-quoted governed path and the fix for the raw-SQL path.
    # REQ-1730: Oracle joins Snowflake here, for the identical reason — an unquoted identifier
    # folds to UPPERCASE by default. Unlike Snowflake (whose store DDL already always quotes,
    # REQ-1652), Oracle's own SQLAlchemy dialect used to leave a plain lowercase Python identifier
    # UNQUOTED (verified live: `CreateTable` compiled `product_id` bare) — fixed at the DDL side
    # too (materialize_exec.py's `build_table`, `quoted_name(..., quote=True)`) so both sides of
    # the seam agree on always-quoted.
    identify = identifies(target_dialect, quote_identifiers)
    if target_dialect not in _SAYS_MATERIALIZED or engine_kind in _SAYS_IT_NOT:
        tree = _without_materialized(said, tree)
    if target_dialect in ("trino", "athena") and isinstance(tree, (exp.Insert, exp.Update)):
        # REQ-1981: Trino's INSERT and UPDATE grammar has no target alias (``UPDATE t AS x SET``
        # is a syntax error, verified live on Athena); a DIRECT write reaches here with the
        # pipeline's self-alias on its target.
        from provisa.compiler.sql_rewrite import write_target_unaliased

        tree = write_target_unaliased(tree)
    if row_sample.mentioned(said):
        # REQ-478: a per-row sample, on a dialect whose writer has none, as a per-row filter.
        tree = row_sample.rows_sampled(tree, target_dialect)
    tree = row_numbers.ordered(said, tree, target_dialect)  # REQ-2405
    said, before = _said_now(tree, said, before)
    tree = _every_match_unflagged(said, tree, target_dialect)
    said, before = _said_now(tree, said, before)
    tree = _like_escape_written(said, tree, target_dialect)
    said, before = _said_now(tree, said, before)
    tree = _like_patterns_read(said, tree, target_dialect)
    said, before = _said_now(tree, said, before)
    tree = _stamp_inputs_held(said, tree, target_dialect)
    said, before = _said_now(tree, said, before)
    tree = _instants_as_utc(said, tree, target_dialect)
    # What the steps above wrote is what the mention tests below read (REQ-913: walk-test).
    said = said_again(tree, said, before)
    tree = _lower_universal_regex(said, tree, target_dialect)
    # REQ-913: walk-test, decides only the walk
    if target_dialect == "clickhouse" and generated and _JSON_BUILT.search(said):
        # #362: a compiled statement's JSON (a relationship field's object and list) in
        # ClickHouse's text, before a form reads a function the grid would refuse untyped.
        from provisa.transpiler.clickhouse_json import relationship_json

        tree = relationship_json(tree)
    if target_dialect == "postgres":
        tree = _postgres_forms(said, tree)
    from provisa.transpiler.native_subtype import MARKER as _SUBTYPE_MARKER, resolve_subtypes

    if target_dialect != "duckdb" and target_dialect != "postgres" and "in_range" in said.lower():
        function_macros.refuse_named(tree, target_dialect)
    if target_dialect == "clickhouse":
        # REQ-2236: a call of literals, one a date or a timestamp ClickHouse's calendar does not
        # read, answered from PostgreSQL's integers before any step reads its instant
        # (a range's subdiff among them).
        from provisa.transpiler.polyfill import held_instants

        tree = held_instants.folded(said, tree)
    if target_dialect != "postgres" and "range" in said.lower():
        # REQ-2171: ranges and multiranges, which only PostgreSQL has, as text and its parts.
        from provisa.transpiler import pg_ranges

        tree = pg_ranges.rewrite(function_macros.range_rows_chosen(tree), target_dialect)
    if _SUBTYPE_MARKER in said.lower():
        # REQ-2171: each sort, filter, join or operator on a subtyped column, in this dialect's
        # native type, an emulation, or refused by name.
        tree = resolve_subtypes(tree, target_dialect)
    if target_dialect in _OWN_TRY_CASTS and "TRY_CAST" in said.upper():
        tree = _OWN_TRY_CASTS[target_dialect](tree)
    # REQ-2171: each read of an instant in the session's zone, on what is not told it. Before the
    # functions, so what they write of their own text is not read as a statement's.
    tree = zoned_instants.written(said, tree, target_dialect)
    if target_dialect in _ARRAY_TEXT_UNREAD:
        # REQ-2171: an array's text form as its elements, before a function's form reads it. Each
        # cast is read on the tree (REQ-913), never by a substring of the statement.
        tree = array_inputs(tree)
    if function_macros.mentioned(said, target_dialect):
        # REQ-2167: each function the target does not have, in its form there, or refused by name.
        tree = function_macros.inline(tree, target_dialect, generated=generated)
    # REQ-913: walk-test, decides only the walk
    if target_dialect not in ("postgres", "duckdb") and _CAST_LITERAL_NAMED.search(said):
        tree = literals_as_said(tree)
    if target_dialect != "postgres" and pg_held_types.mentioned(said):
        # REQ-2171: a value of a type only PostgreSQL has, as what the target holds it as. After
        # the functions: the type a statement casts to chooses the overload a call reads.
        tree = pg_held_types.held(tree)
    if target_dialect != "postgres" and "COLLATE" in said.upper():
        # REQ-2204: a PostgreSQL collation the engine compares by already means no change there.
        tree = collations_as_compared(tree)
    if target_dialect == "clickhouse":
        from provisa.transpiler import clickhouse_comma_joins, clickhouse_ordered_aggregates

        # REQ-2167, REQ-2474: an ordered string_agg or array_agg, for its aggregates take no order.
        tree = clickhouse_ordered_aggregates.ordered(tree)
        # REQ-2167: a RIGHT or FULL JOIN after a comma, which it reads left to right.
        tree = clickhouse_comma_joins.ordered(tree)
        # REQ-2171: its instants and its refusals as PostgreSQL's, whatever wrote them.
        tree = clickhouse_semantics(tree)
    if engine_kind == opengauss_bytea_like.KIND and opengauss_bytea_like.mentioned(said):
        # REQ-2236: openGauss matches bytea LIKE as multibyte text; its rawlike matches bytes.
        tree = opengauss_bytea_like.byte_wise(tree)
    if engine_kind == opengauss_regexp.KIND and opengauss_regexp.mentioned(said):
        # REQ-2236: openGauss's four-argument regexp_replace from a start replaces every match.
        tree = opengauss_regexp.first_match_from_start(tree)
    if column_types is not None:
        # REQ-2236: last before the dialect writes, so no rewrite above drops the types.
        if target_dialect not in TYPED_DIALECTS:
            raise ValueError(f"the {target_dialect} dialect reads no column types")
        tree = typed(tree, column_types)
    if target_dialect == "clickhouse":
        # REQ-2171: two columns of one name, as PostgreSQL answers them, are two aliases there.
        from provisa.transpiler.polyfill.clickhouse import distinct_result_names, typed_null_columns

        tree = distinct_result_names(tree)
        # REQ-2236: a NULL column typed, for the server's Arrow output has no type for Nothing.
        tree = typed_null_columns(tree, given, given_said)
    if target_dialect == "exasol" and engine_kind is None:
        # A source read directly (REQ-1731). An engine's own tables are landed in quoted lower case.
        tree = _exasol_stored_case(tree)
    if target_dialect == "tsql":
        tree = _map_tsql_reserved_schemas(tree)
    if target_dialect == "sqlite":
        # SQLite has no schema/catalog concept — a direct-execution write against a sqlite
        # source must reference the bare table name (matches provisa/observability/ops_schema.py's
        # `use_schema = engine.dialect.name != "sqlite"` convention elsewhere in the codebase).
        # REQ-1660: first its JSON kept JSON and its columns read as the engine reads them, while
        # a table still differs from a CTE of its name.
        tree = _strip_schema_qualifiers(sqlite_direct.values_written(tree))
    # REQ-1965: each read of a natively array/struct/map column becomes this backend's own
    # to-JSON expression here, the one place every route's dialect is known.
    tree = resolve_native_json(tree, target_dialect, engine_kind)
    # REQ-2171: each subtyped column read as a value, in PostgreSQL's canonical text.
    tree = resolve_reads(tree, target_dialect)
    from provisa.vector.similarity import lower as _lower_similarity

    # REQ-423: a governed similarity search, in the target's own form. REQ-2000: Qdrant's driver
    # reads the governed call itself and runs the search through Qdrant's API.
    if target_dialect != "qdrant":
        tree = _lower_similarity(tree, target_dialect, pgvector=pgvector)
    # REQ-2171: last, for a shape's form is planned as the engine plans it.
    tree = pg_forms_geometric.planned(tree, target_dialect)
    if target_dialect == "postgres":
        tree = pg_syntax.overlaps_restored(tree)
    tree = ported.restored(tree)
    if target_dialect in _QUANTIFIED:
        try:  # REQ-913: after every step that writes one
            tree = quantified_lists.rewritten(
                tree, target_dialect, _QUANTIFIED[target_dialect].quantified
            )
        except Refused as refused:
            raise function_macros.RowRefused("any", target_dialect, refused.refusal) from refused
    if target_dialect == "clickhouse":
        # REQ-2236: last, so a lower() or upper() any step wrote folds every letter as PostgreSQL's
        # does, in the form the ClickHouse product (engine_kind) runs.
        tree = clickhouse_case_fold.folded(tree, engine_kind)
    # REQ-2135: after every step that reads a function's name or a lower(), so none reads a form's.
    tree = digests.lower(said, tree, target_dialect, engine_kind)
    # REQ-2404: after every step that writes an ORDER BY or a relation it reads.
    tree = null_order.plain_keys(tree, target_dialect)
    if target_dialect == "duckdb":
        # REQ-066: after every step that writes an expression of the MERGE, which it copies.
        tree = once_per_row(tree)
    if json_build_object:
        if target_dialect != "postgres":
            raise ValueError(f"json_build_object is PostgreSQL's; the target is {target_dialect}")
        # REQ-913: walk-test, decides only the walk
        if generated and "_read" in said and engine_kind not in GROUPED_ONLY:
            # REQ-2404: each relationship field read per row of its parent.
            tree = per_parent_row(tree, rows_as_objects=engine_kind is not None)
        tree = json_objects_built(tree)
    elif (
        target_dialect == "postgres" and generated and engine_kind in BUILDS_WITH_CALLS
    ):  # REQ-2404
        tree = json_objects_built(tree)
    # REQ-913: walk-test, decides only the walk
    elif target_dialect in COMPUTES_ONCE and generated and "_read" in said:
        # REQ-2404: the parents paged first, and JSON built for their children alone.
        tree = of_kept_parents(tree)
    if target_dialect == "exasol" and engine_kind is not None:
        # REQ-1730: last, so every name is written as the engine's tables are made (build_table).
        # Here and not in identifies(), which a source's statement, read by stored case, reads too.
        for name in tree.find_all(exp.Identifier):
            name.set("quoted", True)
    # REQ-039: last, so a keyword any step wrote names no column of the engine's.
    tree = keyword_calls.as_calls(tree, target_dialect, _only_numbers)
    _tells_no_mark(said, tree, target_dialect)
    return tree, identify


#: The functions that answer with the statement's own text, as Provisa wrote it.
_SAYS_THE_STATEMENT = re.compile(r"\b(?:alias|current_query)\b", re.IGNORECASE)


def _tells_no_mark(said: str, tree: exp.Expr, dialect: str) -> None:
    """``tree`` made, in place, a statement whose answer cannot hold the mark a form of it raises
    with, whose secret no client may read (``pg_error.MARK``). An engine names an unaliased
    result by its expression's text, in the answer and in the fields of a row it is read as: each
    that holds a mark is given PostgreSQL's name. A function that answers with the statement's
    text is refused: DuckDB's ``alias``, which writes out the macros it is given too."""
    marked = [
        node
        for node in tree.walk(prune=_only_numbers)
        if isinstance(node, exp.Literal) and node.is_string and MARK in node.name
    ]
    # REQ-913: walk-test, decides only the walk
    if (marked or dialect == "duckdb") and _SAYS_THE_STATEMENT.search(said):
        for call in tree.find_all(exp.Anonymous):
            name = call.name.lower()
            if name == "alias" and dialect == "duckdb" or name == "current_query" and marked:
                raise function_macros.FunctionRefused(name, dialect)
    named = False
    for node in marked:
        while node.parent is not None:
            holder = node.parent
            if (
                isinstance(holder, (exp.Select, exp.Returning))
                and node.arg_key == "expressions"
                and not isinstance(node, (exp.Alias, exp.Aliases, exp.Column))
                and node.args.get("alias") is None  # a subquery holds its own
                and not (dialect == "clickhouse" and _is_a_value(holder))
            ):
                function_macros.name_result(node)
                named = True
            node = holder
    if named and dialect == "clickhouse":  # which refuses two results of one name
        from provisa.transpiler.polyfill.clickhouse import distinct_result_names

        distinct_result_names(tree)


def _is_a_value(select: exp.Expr) -> bool:
    """Whether ``select`` is written where a value is, on ClickHouse: its column's name is read by
    nobody, and a form's own (``(SELECT f(_x) FROM (SELECT a AS _x))``) is written there as a call,
    which a name breaks. Every other dialect's is named: a statement that reads it by name, as a
    MERGE does, is then never missed."""
    holder = select.parent
    while isinstance(holder, (exp.Subquery, exp.Paren, exp.SetOperation)):
        holder = holder.parent
    if isinstance(select, exp.Returning) or holder is None:
        return False
    return not isinstance(
        holder, (exp.From, exp.Join, exp.Lateral, exp.CTE, exp.Describe, exp.DDL, exp.Copy)
    )


def _only_numbers(node: exp.Expr) -> bool:
    """Whether ``node`` is a list of nothing but numbers, a vector's: no form is in it."""
    return isinstance(node, (exp.Array, exp.Tuple)) and all(
        isinstance(item, exp.Literal) and not item.is_string for item in node.expressions
    )


def postgres_rows(tree: exp.Expr) -> exp.Expr:  # REQ-345
    """``tree`` for a PostgreSQL server, which has no struct of named values: each
    (``sql_nodes.named_row``) is the whole row of a query of them, a record by the same names."""

    def _lowered(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.Struct):
            return node
        values = [
            exp.alias_(field.expression.transform(_lowered), field.this.copy())
            for field in node.expressions
        ]
        row = exp.select(*values).subquery("_row")
        return exp.select(exp.column("_row", quoted=True)).from_(row).subquery()

    return tree.transform(_lowered)


def _postgres_forms(said: str, tree: exp.Expr) -> exp.Expr:
    """``tree`` for a PostgreSQL server: what the semantic SQL keeps of another dialect's, each
    step walked only where ``said`` mentions what it writes (REQ-913: walk-test)."""
    if "FILTER(" in said.upper():
        tree = postgres_array_filters(tree)
    if "STRUCT(" in said.upper():
        tree = postgres_rows(tree)
    if _SEQUENCE_CALLED.search(said):
        tree = postgres_list_ranges(tree)
    if _TO_JSON_CALLED.search(said):
        tree = postgres_json_of_text(tree)
    if _MAP_CALLED.search(said):
        tree = postgres_maps(tree)
    if _PG_LIST_CALLED.search(said):
        tree = postgres_list_functions(tree)
    if "JSON_EXTRACT" in said.upper():
        tree = postgres_json_text_lists(tree)
    if "ARRAY[]" in said.upper():
        tree = postgres_empty_arrays(tree)
    if "RESPECT NULLS" in said.upper():
        tree = postgres_respect_nulls(tree)
    if distinct_rows.DISTINCT_ROWS in said:
        tree = distinct_rows.compared_as_jsonb(tree)
    return tree


#: A statement that builds JSON: a json_object, a json_agg, or a list field's empty default.
_JSON_BUILT = re.compile(r"\bjson_(?:object|agg)\s*\(|\bjsonb_agg\s*\(|AS JSON\)", re.IGNORECASE)

_REGEXP_REPLACE_BY_NAME = re.compile(r'\bpg_catalog\s*\.\s*"?regexp_replace"?\s*\(', re.IGNORECASE)


def _regexp_replace_by_name(said: str, tree: exp.Expr) -> exp.Expr:
    """``tree`` (``said`` its text) with each pg_catalog.regexp_replace(...) the bare call (REQ-2167): sqlglot reads
    the qualified one as a function it does not know, and the bare one as REGEXP_REPLACE, whose
    flag the rewrites below read. PostgreSQL resolves the bare built-in in pg_catalog first."""
    if _REGEXP_REPLACE_BY_NAME.search(said) is None:  # REQ-913: walk-test, decides only the walk
        return tree
    build = Postgres.Parser.FUNCTIONS["REGEXP_REPLACE"]

    def bare(node: exp.Expr) -> exp.Expr:
        called = node.expression if isinstance(node, exp.Dot) else None
        if (
            isinstance(called, exp.Anonymous)
            and called.name.lower() == "regexp_replace"
            and node.this.name.lower() == "pg_catalog"
        ):
            return build([a.copy() for a in called.expressions], dialect="postgres")
        return node

    return tree.transform(bare, copy=False)


_CAST_LITERAL_NAMED = re.compile(
    r"\b(numeric|decimal|bytea|character|char|bpchar)\b", re.IGNORECASE
)
_BYTEA_ESCAPES = re.compile(r"\\\\|\\[0-3][0-7]{2}")


def _bytea_literal(text: str) -> exp.Expr | None:
    """byteain's reading of a hex literal; None for the escape form, which the engine's own text
    cast reads wrong and no form can."""
    if not text.startswith("\\x") or len(text) % 2:
        return None
    return exp.Unhex(this=exp.Literal.string(text[2:]))


def literals_as_said(tree: exp.Expr) -> exp.Expr:  # REQ-2171
    """A literal keeps what its cast says: a bare DECIMAL has no fraction on an engine with no
    unconstrained numeric (2.5::numeric would answer 3 on Trino and 2 on ClickHouse), a bare
    character is one character, and a bytea is its bytes, not its text."""
    for cast in list(tree.find_all(exp.Cast)):
        value = cast.this.unnest()
        value = value.this if isinstance(value, exp.Neg) else value
        if not isinstance(value, exp.Literal):
            continue
        if cast.to.is_type("decimal") and not cast.to.expressions and not value.is_string:
            scale = len(value.this.partition(".")[2])
            digits = [exp.DataTypeParam(this=exp.Literal.number(n)) for n in (38, scale)]
            cast.set("to", exp.DataType(this=exp.DataType.Type.DECIMAL, expressions=digits))
        elif cast.to.is_type("char") and not cast.to.expressions and value.is_string:
            value.replace(exp.Literal.string(value.this[:1]))
        elif cast.to.is_type("varbinary", "binary") and value.is_string:
            read = _bytea_literal(value.this)
            if read is not None:
                cast.replace(read)
    return tree


#: A timestamp on ClickHouse: its DateTime has no fraction, and Arrow reads it as a count of seconds.
_CLICKHOUSE_INSTANT = zoned_instants.CLICKHOUSE_INSTANT


def clickhouse_semantics(tree: exp.Expr) -> exp.Expr:  # REQ-2171
    """``tree`` with what ClickHouse would read otherwise said for it. A timestamp keeps its
    microseconds and reads as one, a time of day is held as its microseconds (polyfill.clocks: the
    server has no Time64) and shown as time_out's text, and a hex has no leading zeros, as to_hex has none. A refusal (pg_forms_types.refused), the cast of a text that is no
    number, raises: sqlglot writes a cast as Nullable, which reads such a text as NULL. Its argument
    is materialized so the refusal is not folded in a branch the statement does not take."""

    from provisa.transpiler.polyfill import clickhouse, clocks, instants

    def said(node: exp.Expr) -> exp.Expr:
        outside = instants.outside_cast(node)
        if outside is not None:
            # REQ-2167: a literal DateTime64 would hold at its type's end raises 0A000.
            return outside
        if isinstance(node, exp.CurrentTimestamp):
            return exp.Anonymous(
                this="now64", expressions=[exp.Literal.number(6), exp.Literal.string("UTC")]
            )
        if isinstance(node, exp.DataType) and node.this in (
            exp.DataType.Type.TIMESTAMP,
            exp.DataType.Type.TIMESTAMPTZ,
        ):
            return exp.DataType.build(_CLICKHOUSE_INSTANT, dialect="clickhouse")
        if isinstance(node, exp.Cast) and node.to.is_type(exp.DataType.Type.TIME):
            # REQ-2236: a time of day held as its microseconds (polyfill.clocks): the server has
            # no Time64.
            return clocks.cast(node, said, clickhouse.clock_micros)
        clock = clocks.semantics(node, said)
        if clock is not None:
            return clock
        if isinstance(node, exp.Date) and not node.args.get("zone"):
            # REQ-2236: its DATE() is toDate, a Date of 1970 to 2149; PostgreSQL's day of a value
            # held as DateTime64(6, 'UTC') or Date32 is Date32's, exact from 1900 to 2299.
            # The new node is not walked again: its value is said here.
            return exp.Anonymous(this="toDate32", expressions=[node.this.transform(said)])
        if isinstance(node, exp.Hex):
            return exp.Anonymous(
                this="replaceRegexpOne",
                expressions=[node, exp.Literal.string("^0+(.)"), exp.Literal.string("\\1")],
            )
        if (
            isinstance(node, exp.Cast)
            and node.to.is_type(exp.DataType.Type.INT)
            and any(MARK in part.this for part in node.this.find_all(exp.Literal))
        ):
            return exp.Anonymous(
                this="accurateCast",
                expressions=[
                    exp.Anonymous(this="materialize", expressions=[node.this.copy()]),
                    exp.Literal.string("Int32"),
                ],
            )
        return node

    # A time in the select list reaches the client as time_out's text (polyfill.clocks).
    return clocks.select_shown(tree, tree.transform(said))


def _lower_universal_regex(said: str, tree: exp.Expr, target_dialect: str) -> exp.Expr:  # REQ-2142
    """``tree`` (``said`` its text) with each regex mask's call (provisa_regex_replace:
    the value, universal pattern and replacement, and what a value the pattern does not match reads
    as) written for the target: the engine's REGEXP_REPLACE in its own regex flavour, every match
    replaced, where the pattern matches; the full mask where it does not (fail closed); NULL for
    NULL. ``tree`` as given when the statement has no such call."""
    from provisa.security.masking import UNIVERSAL_REGEX_REPLACE
    from provisa.security.universal_regex import lower

    if UNIVERSAL_REGEX_REPLACE not in said.lower():  # REQ-913: walk-test, decides only the walk
        return tree
    calls = [
        node
        for node in tree.find_all(exp.Anonymous)
        if node.name.lower() == UNIVERSAL_REGEX_REPLACE
    ]
    if not calls:
        return tree
    for node in calls:
        value, pattern, replace, otherwise = node.expressions
        engine_pattern, engine_replace = lower(pattern.this, replace.this, target_dialect)
        # Without flags sqlglot's REGEXP_REPLACE replaces every match, and it writes the
        # target's spelling of that ('g' for PostgreSQL and DuckDB).
        replaced = exp.RegexpReplace(
            this=value.copy(),
            expression=exp.Literal.string(engine_pattern),
            replacement=exp.Literal.string(engine_replace),
        )
        node.replace(
            exp.Case(
                ifs=[
                    exp.If(this=exp.Is(this=value.copy(), expression=exp.Null()), true=exp.Null()),
                    exp.If(this=_regex_found(value, engine_pattern, target_dialect), true=replaced),
                ],
                default=otherwise.copy(),
            )
        )
    return tree


# Where REGEXP_LIKE is a match of the whole value, a pattern is found anywhere by its position.
_WHOLE_VALUE_REGEXP_LIKE = frozenset({"snowflake", "exasol"})


def _regex_found(value: exp.Expr, pattern: str, target_dialect: str) -> exp.Expr:
    """Whether ``pattern`` (the target's flavour) matches anywhere in ``value``."""
    if target_dialect in _WHOLE_VALUE_REGEXP_LIKE:
        position = exp.Anonymous(
            this="REGEXP_INSTR", expressions=[value.copy(), exp.Literal.string(pattern)]
        )
        return exp.GT(this=position, expression=exp.Literal.number(0))
    found = exp.RegexpLike(this=value.copy(), expression=exp.Literal.string(pattern))
    found.meta[ENGINE_PATTERN] = True  # the engine's flavour: no PostgreSQL pattern to translate
    return found


# Where REGEXP_REPLACE with the 'g' flag means every match as it does in PostgreSQL. Everywhere
# else its three-argument form already replaces every match, and a fourth argument is something
# other than flags (Snowflake's and MySQL's a position).
_REGEXP_FLAGS_KEPT = frozenset({"postgres", "duckdb"})
#: Where the polyfill grid's regexp_replace row reads the flags (provisa.transpiler.polyfill.regex).
_FLAGS_IN_THE_GRID = frozenset({"trino", "presto", "athena", "clickhouse"})


def _every_match_unflagged(said: str, tree: exp.Expr, target_dialect: str) -> exp.Expr:  # REQ-263
    """``tree`` (``said`` its text) with the 'g' flag taken off each REGEXP_REPLACE for a target whose
    three-argument form replaces every match already (a regex mask masks every match)."""
    if "REGEXP_REPLACE" not in said.upper():  # REQ-913: walk-test, decides only the walk
        return tree
    if target_dialect == "duckdb":
        return _flag_past_n(tree)
    if target_dialect in _FLAGS_IN_THE_GRID:
        return _no_flags_said(tree)
    if target_dialect in _REGEXP_FLAGS_KEPT:
        return tree
    flagged = [
        node
        for node in tree.find_all(exp.RegexpReplace)
        if isinstance(node.args.get("modifiers"), exp.Literal)
        and node.args["modifiers"].this == "g"
    ]
    for node in flagged:
        node.set("modifiers", None)
    return tree


def _no_flags_said(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each REGEXP_REPLACE the statement gives no flags given none (''), which
    PostgreSQL reads as the same call: the grid's row reads a call's flags, and a call of three
    arguments a rewrite writes (a regex mask's) is every match, as sqlglot writes one."""
    unflagged = [
        node
        for node in tree.find_all(exp.RegexpReplace)
        if node.args.get("modifiers") is None and node.args.get("position") is None
    ]
    for node in unflagged:
        node.set("modifiers", exp.Literal.string(""))
    return tree


def _flag_past_n(tree: exp.Expr) -> exp.Expr:
    """``tree`` for DuckDB, whose REGEXP_REPLACE sqlglot writes with a flag and without the start
    and N. PostgreSQL reads 'g' only where N is not given, so that call is the five-argument one;
    any other flag beside N has no form."""
    # A flag given as text ('i'::text) is its literal: sqlglot writes DuckDB's flags only from one.
    for node in tree.find_all(exp.RegexpReplace):
        said = node.args.get("modifiers")
        if isinstance(said, exp.Cast) and said.this.is_string and said.to.is_type("text"):
            node.set("modifiers", said.this)
    both = [
        node
        for node in tree.find_all(exp.RegexpReplace)
        if node.args.get("occurrence") is not None and node.args.get("modifiers") is not None
    ]
    for node in both:
        said = node.args["modifiers"]
        if not (isinstance(said, exp.Literal) and said.this == "g"):
            raise function_macros.FunctionRefused("regexp_replace", "duckdb")
        node.set("modifiers", None)
    return tree


# T-SQL fixed database principals: a schema cannot share a principal's name, so `CREATE SCHEMA
# [public]` fails with 2714 ("There is already an object named 'public'") on every SQL Server-family
# warehouse (Fabric, Synapse) — yet `public` is the default schema of every Postgres-derived source.
# The registered (semantic) schema stays `public`; only the physical T-SQL name differs.
_TSQL_RESERVED_SCHEMAS = frozenset({"public"})


def tsql_physical_schema(schema: str) -> str:
    """The physical T-SQL schema for a registered schema name — the ONE mapping shared by the
    warehouse runtime's DDL (mssql_warehouse_runtime._phys_parts) and the SQL sent to it (below),
    so an object is created and queried under the same name. T-SQL identifiers compare
    case-insensitively under the default collation, hence the lowercase check."""
    return f"provisa_{schema}" if schema.lower() in _TSQL_RESERVED_SCHEMAS else schema


def _map_tsql_reserved_schemas(tree: exp.Expr) -> exp.Expr:
    """Rename every table reference's schema through ``tsql_physical_schema`` (tsql target only),
    in place."""
    for table in tree.find_all(exp.Table):
        db = table.args.get("db")
        if db is None:
            continue
        mapped = tsql_physical_schema(db.name)
        if mapped != db.name:
            table.set("db", exp.to_identifier(mapped, quoted=True))
    return tree


def _exasol_stored_case(tree: exp.Expr) -> exp.Expr:  # REQ-1731
    """Address an Exasol source's objects as Exasol stores them.

    Exasol stores an identifier written without quotes in UPPERCASE, and Provisa registers and
    compiles a source's names in lowercase (as the engine's exasol connector presents them). The
    connector addresses a lowercase name in uppercase on the Exasol side; the direct driver does
    the same here: a lowercase schema, table or column reference is sent in uppercase. Each output
    column a bare reference produced keeps its lowercase name through an alias, so the rows read
    the same on either path. A name that is not all lowercase is the object's own and is left as
    written; aliases the statement defines are its own and are left as written."""
    # Names the statement itself defines: table and subquery aliases, output aliases. (A CTE it
    # defines is read where it is in scope: cte_utils.cte_in_scope.)
    table_aliases = {a.name for a in tree.find_all(exp.TableAlias)}
    output_aliases = {a.alias for a in tree.find_all(exp.Alias)}

    def _from_sources(select: exp.Select) -> list[exp.Expr]:
        return [
            src.this if isinstance(src, (exp.From, exp.Join)) else src
            for src in [select.args.get("from_"), *select.args.get("joins", [])]
            if src is not None
        ]

    def _sources(column: exp.Column) -> list[exp.Expr]:
        select = column.find_ancestor(exp.Select)
        return [] if select is None else _from_sources(select)

    def _qualifies_derived(column: exp.Column) -> bool:
        """True when the column's table qualifier names a subquery or CTE in its SELECT's FROM.

        Uses the column's immediate SELECT context rather than the full tree, so a subquery alias
        present in an outer SELECT does not incorrectly mask a same-named real table in an inner
        SELECT (REQ-1731 scope fix: global ``derived`` set caused the inner column to be treated as
        derived, suppressing the required uppercase conversion)."""
        qualifier = column.table
        if not qualifier:
            return False
        for src in _sources(column):
            if isinstance(src, exp.Subquery) and src.alias == qualifier:
                return True
            if isinstance(src, exp.Table) and src.alias_or_name == qualifier:
                return names_a_cte_in_scope(src)
        return False

    def _reads_only_derived(column: exp.Column) -> bool:
        sources = _sources(column)
        return bool(sources) and all(
            isinstance(src, exp.Subquery)
            or (isinstance(src, exp.Table) and names_a_cte_in_scope(src))
            for src in sources
        )

    def _derived_body(src: exp.Expr) -> exp.Expr | None:
        """The query of the derived relation ``src`` reads: a subquery's, or its CTE's."""
        if isinstance(src, exp.Subquery):
            return src.this
        cte = cte_in_scope(src) if isinstance(src, exp.Table) else None
        return None if cte is None else cte.this

    def _names_stored_table(column: exp.Column) -> bool:
        """True when the column's qualifier is a stored table's own name: the nearest SELECT, its
        own or one around it, that reads a relation by that name reads a table there, unaliased
        and no CTE."""
        select = column.find_ancestor(exp.Select)
        while select is not None:
            for src in _from_sources(select):
                if src.alias_or_name == column.table:
                    return (
                        isinstance(src, exp.Table)
                        and not src.alias
                        and not names_a_cte_in_scope(src)
                    )
            select = select.find_ancestor(exp.Select)
        return False

    def _quoted_outputs(column: exp.Column) -> set[str]:
        """The names the derived relations ``column`` reads output in quotes, as written."""
        outputs: set[str] = set()
        for src in _sources(column):
            if column.table and src.alias_or_name != column.table:
                continue
            body = _derived_body(src)
            if not isinstance(body, exp.Query):
                continue
            for projection in body.selects:
                name = projection.args.get("alias" if isinstance(projection, exp.Alias) else "this")
                if isinstance(name, exp.Identifier) and name.quoted:
                    outputs.add(name.this)
        return outputs

    def _stored(ident: exp.Expr | None, own: set[str]) -> None:
        if isinstance(ident, exp.Identifier) and ident.this == ident.this.lower():
            if ident.this not in own:
                ident.set("this", ident.this.upper())
                ident.set("quoted", True)

    for select in tree.find_all(exp.Select):
        projections = []
        for proj in select.expressions:
            if isinstance(proj, exp.Column) and proj.name == proj.name.lower():
                proj = exp.alias_(proj, exp.to_identifier(proj.name, quoted=True))
            projections.append(proj)
        select.set("expressions", projections)
    # Which qualifiers name a stored table, read before any table is renamed.
    of_stored = {id(c) for c in tree.find_all(exp.Column) if c.table and _names_stored_table(c)}
    for table in tree.find_all(exp.Table):
        _stored(table.args.get("catalog"), set())
        _stored(table.args.get("db"), set())
        if not names_a_cte_in_scope(table):  # a CTE is the statement's own
            _stored(table.args.get("this"), set())
    for column in tree.find_all(exp.Column):
        _stored(column.args.get("catalog"), set())
        _stored(column.args.get("db"), set())
        _stored(column.args.get("table"), set() if id(column) in of_stored else table_aliases)
        qualifier = column.table
        if _qualifies_derived(column) or (not qualifier and _reads_only_derived(column)):
            # A derived relation's column is the statement's own output name. Unquoted, Exasol
            # reads it in upper case, which a quoted lowercase output does not answer to.
            name = column.this
            if isinstance(name, exp.Identifier) and name.this in _quoted_outputs(column):
                name.set("quoted", True)
            continue
        # An ORDER BY of an output alias names the alias, not a stored column.
        in_order = column.find_ancestor(exp.Order) is not None
        _stored(column.args.get("this"), output_aliases if in_order else set())
    return tree


def _strip_schema_qualifiers(tree: exp.Expr) -> exp.Expr:
    """Drop db/catalog qualifiers from every table reference (sqlite target only), in place, as
    the DIRECT route drops a flat source's (``sql_rewrite.strip_schema_tree``)."""
    from provisa.compiler.sql_rewrite import strip_schema_tree

    for table in tree.find_all(exp.Table):
        table.set("catalog", None)
    return strip_schema_tree(tree)


# ── CTE rewriter ──────────────────────────────────────────────────────────────
# Trino does not support correlated scalar subqueries in SELECT.
# rewrite_correlated_subqueries_for_trino hoists each correlated scalar
# subquery from SELECT into a CTE, then replaces it with a LEFT JOIN reference.
