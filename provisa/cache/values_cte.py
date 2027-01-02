# Copyright (c) 2026 Kenneth Stott
# Canary: 4a9c2e7d-6f1b-4d8a-a3e5-9b7c0d2f6a18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The VALUES-CTE rewrite the hot-table cache and the compiler share (REQ-232, REQ-233, REQ-913).

Split out of :mod:`provisa.cache.hot_tables` (REQ-1678) because the compiler needs only this
pure rewrite, and the manager module pulls the file-source and DuckDB connector stack with it.
"""

# Requirements: REQ-232, REQ-233, REQ-913, REQ-1678, REQ-2171

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import time
from decimal import Decimal
from typing import Any, Protocol

from provisa.compiler.sql_literals import literal_expr


class HotRows(Protocol):
    """What the rewrite needs from a hot-table entry; ``HotTableEntry`` satisfies it structurally,
    so the compiler and this module never import the cache manager (REQ-1678)."""

    @property
    def column_names(self) -> list[str]: ...

    @property
    def rows(self) -> list[dict]: ...

    @property
    def column_types(self) -> Mapping[str, str]: ...

    @property
    def engine_types(self) -> Mapping[str, str]: ...


class HotEntry(HotRows, Protocol):
    """A hot table's rows with the name its references carry."""

    @property
    def table_name(self) -> str: ...


@dataclass(frozen=True)
class InlineRows:
    """Rows fetched for one statement and substituted into it alone — never held by the hot
    tier (a parameterized fetch, or rows above the hot threshold's reach)."""

    rows: list[dict]
    column_names: list[str]
    #: Each column's IR type, where the read declares it (a registered table's live read). A NULL
    #: in such a column is cast to it: an untyped NULL is the engine's NULL type, and a statement
    #: built over the rows -- a view's store table, created from its probe -- takes that type
    #: (text on DuckDB 2.0, INTEGER on 1.4).
    column_types: Mapping[str, str] = field(default_factory=dict)
    #: The type the engine that read the rows gave each column: none for rows no engine read.
    engine_types: Mapping[str, str] = field(default_factory=dict)
    #: The query that reads the rows where the statement binds them as one value
    #: (``compiler.given_rows``): then ``rows`` is empty. None where they are written in it.
    bound: Any = None


#: REQ-2171 (amended 2026-12-11): the engine dialects whose types hold every column type a
#: PostgreSQL source holds exactly. A hot table's rows are inlined onto any other engine only when
#: each of its columns is held exactly there (:func:`inexact_columns`).
_EXACT_ENGINE_DIALECTS = frozenset({"postgres"})
#: The widest decimal held exactly off PostgreSQL: DuckDB's and Trino's DECIMAL(38).
_ENGINE_DECIMAL_DIGITS = 38
_NUMERIC_PRECISION = re.compile(r"\(\s*(\d+)")
_FLOAT_TYPES = frozenset({"float", "double", "real", "double precision", "float4", "float8"})


def inexact_columns(
    columns: Iterable[Mapping[str, Any]], rows: list[dict], engine_dialect: str
) -> list[str]:
    """REQ-2171 (amended 2026-12-11): the registered ``columns`` (a registered table's column
    rows) whose values an engine of ``engine_dialect`` cannot hold exactly, so a hot table with any
    is not inlined there and is read direct instead: a numeric that declares no size
    (:func:`unsized_numeric_columns`) or one wider than the engine's decimal, money, interval, an
    array (its lower bounds), a float column whose ``rows`` hold NaN or an infinity, and any whose
    ``rows`` hold a value with no literal there (:func:`_no_literal`). A
    parameter is an argument of the read, not a value a copy holds: it is never one of them."""
    from provisa.core.parameters import is_parameter

    if engine_dialect in _EXACT_ENGINE_DIALECTS:
        return []
    return [
        c["column_name"]
        for c in columns
        if not is_parameter(c) and not _held_exactly(c, rows, engine_dialect)
    ]


def value_judged_columns(columns: Iterable[Mapping[str, Any]], engine_dialect: str) -> list[str]:
    """The registered ``columns`` whose values, not only their type, decide whether an engine of
    ``engine_dialect`` holds them exactly (:func:`inexact_columns`): each float, inexact where it
    holds NaN or an infinity. A nested field (``path``) is read from JSON, which holds neither."""
    from provisa.core.ir_types import type_name
    from provisa.core.parameters import is_parameter

    if engine_dialect in _EXACT_ENGINE_DIALECTS:
        return []
    return [
        c["column_name"]
        for c in columns
        if not is_parameter(c) and not c["path"] and type_name(c["data_type"]) in _FLOAT_TYPES
    ]


def unsized_numeric_columns(columns: Iterable[Mapping[str, Any]], engine_dialect: str) -> list[str]:
    """The registered ``columns`` that are numerics with no declared size, where an engine of
    ``engine_dialect`` holds a copy of one as a double (REQ-826, A NUMERIC WITH NO SIZE IS NOT
    EXACT). A direct read serves the bare column as a double too (REQ-1961), but its filters,
    joins, aggregates and expressions compute on the source's exact value, which the copy does
    not hold. Money and an array of numerics are inexact for their own reasons, not for this, and
    a parameter is no value of the table."""
    from provisa.core.parameters import is_parameter

    if engine_dialect in _EXACT_ENGINE_DIALECTS:
        return []
    return [c["column_name"] for c in columns if not is_parameter(c) and _unsized(c)]


def measured_numeric_columns(
    columns: Iterable[Mapping[str, Any]], engine_dialect: str
) -> list[str]:
    """Those of :func:`unsized_numeric_columns` registered with a size measured from their values
    (``ir_types.size_measured``): a copy that must be made holds them with that size."""
    columns = list(columns)
    unsized = set(unsized_numeric_columns(columns, engine_dialect))
    return [c["column_name"] for c in columns if c["column_name"] in unsized and _measured(c)]


def _measured(column: Mapping[str, Any]) -> bool:
    from provisa.core.ir_types import size_measured

    return size_measured(column["data_type"], column.get("native_type"))


def _unsized(column: Mapping[str, Any]) -> bool:
    """Whether the registered ``column`` is one numeric value that declares no size: it has none,
    or one registration measured (REQ-826, A MEASURED SIZE IS NOT A DECLARED ONE)."""
    from provisa.core.ir_types import unsized_numeric_column

    return _measured(column) or unsized_numeric_column(
        column["data_type"], column.get("subtype"), column.get("array_depth") or 0
    )


def _held_exactly(column: Mapping[str, Any], rows: list[dict], engine_dialect: str) -> bool:
    """Whether a non-PostgreSQL engine holds every value of the registered ``column`` exactly."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.core.ir_arrays import array_of
    from provisa.core.ir_types import type_name

    data_type = column["data_type"]
    if column.get("subtype") == "money" or column.get("array_depth"):
        return False
    if array_of(data_type) is not None:
        return False
    name = type_name(data_type)
    if name == "interval" or _unsized(column):
        return False
    keys = {column["column_name"], apply_sql_name(column["column_name"])}
    values = [v for row in rows for k in keys if (v := row.get(k)) is not None]
    if any(_no_literal(v, engine_dialect) for v in values):
        return False
    if name in _FLOAT_TYPES:
        return not any(isinstance(v, float) and not math.isfinite(v) for v in values)
    sized = _NUMERIC_PRECISION.search(data_type) if name in ("numeric", "decimal") else None
    return sized is None or int(sized.group(1)) <= _ENGINE_DECIMAL_DIGITS


def _no_literal(value: Any, engine_dialect: str) -> bool:  # noqa: ANN401 — any value a hot row holds
    """Whether a value has no literal on a non-PostgreSQL engine: a text with a NUL character, which
    PostgreSQL's SQL cannot write, a decimal that is no number, and, on any engine but DuckDB, a
    date or timestamp that is infinite or outside Python's calendar."""
    from provisa.core.ir_types import CalendarText, infinity_of

    if isinstance(value, Decimal):
        return not value.is_finite()
    if isinstance(value, str) and "\0" in value:
        return True
    return engine_dialect != "duckdb" and bool(
        isinstance(value, CalendarText) or infinity_of(value)
    )


#: The alias of the VALUES a table's rows are written in.
_ROWS = "_values"


def holds_rows(sql: str) -> bool:
    """Whether a table's rows may be written in ``sql`` as constants (:func:`_values_cte`). A
    statement that has a name like the rows' own is taken for one."""
    return _ROWS in sql


def _inlined_type(ir_type: str) -> str:
    """The type a column registered ``ir_type`` has where its rows are inlined: its own, or double
    for a numeric that declares no size (REQ-826)."""
    from provisa.core.ir_types import unsized_numeric

    return "double" if unsized_numeric(ir_type) else ir_type


#: PostgreSQL's types a column's rows are inlined as where its registered type, their base, does not
#: hold what was read: a money is described as money and has two decimals, a json's text is not what
#: jsonb writes of it, and a time with its offset is no text. Written in capitals, which no IR type
#: is.
_MONEY, _JSON, _TIMETZ = "MONEY", "JSON", "TIMETZ"


def _column_types(entry: HotRows) -> dict[str, str]:
    """The type each column of ``entry`` with a declared one is inlined as: an IR type, or one of
    PostgreSQL's above."""
    return {
        c: _type_read(entry, c) or entry.column_types[c]
        for c in entry.column_names
        if c in entry.column_types
    }


def _type_read(entry: HotRows, column: str) -> str | None:
    given = entry.engine_types.get(column)
    if given == "json":
        return _JSON
    if given == "money":
        return _MONEY
    values = [v for row in entry.rows if (v := row.get(column)) is not None]
    if any(isinstance(v, time) and v.tzinfo is not None for v in values):
        return _TIMETZ
    return None


def _physical(ir_type: str) -> Any:  # noqa: ANN401 — a type's name, or a sqlglot type
    """The PostgreSQL type a value of the type ``ir_type`` (:func:`_column_types`) is cast to."""
    import sqlglot.expressions as exp

    from provisa.core.ir_types import to_physical

    if ir_type in (_MONEY, _JSON, _TIMETZ):
        return exp.DataType.build(ir_type, dialect="postgres")
    return to_physical(ir_type, "postgresql")


def _typed_null(ir_type: str) -> Any:  # noqa: ANN401 — a sqlglot expression
    """A NULL of the IR type ``ir_type``, as a PostgreSQL expression."""
    import sqlglot.expressions as exp

    return exp.cast(exp.Null(), _physical(ir_type))


def _cte_literal(value: Any, ir_type: str | None = None) -> Any:  # noqa: ANN401 — any value a hot row holds
    """A hot row's value as a PostgreSQL literal expression. With the column's IR type given
    (:attr:`InlineRows.column_types`) the value, NULL or not, is cast to it: an untyped string
    literal is read by the engine as text, so a jsonb column would not take ``@>`` and a numeric
    or date column would answer as text. A numeric that declares no size is written as a double,
    as every copy of one off PostgreSQL holds it (REQ-826): as decimals, the engine reads a
    column's rows at one scale and drops the digits of the finest. An array is built from its
    elements, each cast to the element type. A float of an undeclared type is typed DOUBLE
    PRECISION: a bare ``2.0`` is a numeric literal, which the engine reads as a DECIMAL, and a
    DECIMAL is written as the string of its digits (REQ-1867) -- a float column would answer as
    text."""
    import sqlglot.expressions as exp

    if ir_type is not None:
        served = _inlined_type(ir_type)
        if served != ir_type and value is not None:
            value = _as_double(value, ir_type)
        return _typed_literal(value, served)
    literal = literal_expr(value)
    if isinstance(value, float):
        return exp.cast(literal, "DOUBLE PRECISION")
    return literal


def _as_double(value: Any, ir_type: str) -> float:  # noqa: ANN401 — any value a hot row holds
    """``value`` as a double; refused naming the type it was read for and not the value, which can
    be of a row the reader's rules hide (REQ-2087)."""
    try:
        return float(value)
    except (ValueError, TypeError, OverflowError):
        pass  # refused below, where Python's own error is no longer the context of the refusal
    raise ValueError(f"a value read for a column of type {ir_type} is not a number")


def _typed_literal(value: Any, ir_type: str) -> Any:  # noqa: ANN401 — a sqlglot expression
    """``value`` cast to the IR type ``ir_type``, as a PostgreSQL expression."""
    import sqlglot.expressions as exp

    from provisa.core.ir_arrays import array_of

    if value is None:
        return _typed_null(ir_type)
    physical = _physical(ir_type)
    if isinstance(value, Decimal) and not value.is_finite():
        return exp.cast(exp.Literal.string(str(value)), physical)  # NaN: PostgreSQL's input of it
    typed_array = array_of(ir_type)
    if typed_array is not None and isinstance(value, (list, tuple)):
        inner = typed_array.inner
        inner_type = inner if isinstance(inner, str) else inner.name
        elements = [_typed_literal(v, inner_type) for v in value]
        return exp.cast(exp.Array(expressions=elements), physical)
    return exp.cast(literal_expr(value), physical)


def _values_cte(cte_name: str, entry: HotRows) -> Any:  # noqa: ANN401 — a sqlglot CTE
    """The CTE ``"<cte_name>"("<column>", ...) AS (VALUES ...)`` holding ``entry``'s rows, built
    as an expression (REQ-913); with no rows, one that reads none."""
    import sqlglot.expressions as exp

    columns = [exp.to_identifier(c, quoted=True) for c in entry.column_names]
    types = _column_types(entry)
    given = entry.bound if isinstance(entry, InlineRows) else None
    if given is not None:
        body: exp.Expression = given
    elif entry.rows:
        values = exp.Values(
            expressions=[
                exp.Tuple(
                    expressions=[_cte_literal(row.get(c), types.get(c)) for c in entry.column_names]
                )
                for row in entry.rows
            ],
            # Named here too: a dialect with no VALUES relation (MySQL, MariaDB) writes the rows as
            # SELECTs, whose columns are otherwise named by their first values, and two may be alike.
            alias=exp.TableAlias(
                this=exp.to_identifier(_ROWS), columns=[c.copy() for c in columns]
            ),
        )
        # The form the engines have been given: rows read from a derived VALUES table.
        body = exp.select("*").from_(values)
    else:
        body = exp.select(
            *(
                _typed_null(_inlined_type(types[c])) if c in types else exp.Null()
                for c in entry.column_names
            )
        ).where(exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(0)))
    return exp.CTE(
        this=body,
        alias=exp.TableAlias(this=exp.to_identifier(cte_name, quoted=True), columns=columns),
    )


def build_values_cte_sql(
    sql: str, table_name: str, entry: HotRows, alias_name: str | None = None
) -> str:  # REQ-232, REQ-233
    """Replace the first table reference matching table_name with a VALUES CTE.

    Works for both FROM and JOIN targets. Merges with any existing WITH clause.

    ``alias_name`` is the name column qualifiers in the surrounding query actually use
    (e.g. the table's registered alias) when it differs from ``table_name`` — callers whose
    upstream semantic-to-physical rewrite already dropped the alias off an unaliased ref
    must pass it through so the fallback alias below matches, not the (now-wrong) physical
    name.

    REQ-233: hot rows are injected verbatim into the CTE on purpose. Column governance
    (RLS / masking / visibility) is applied by Stage 2 (`apply_governance`) to the governed
    SQL that wraps this CTE — the pipeline order is governance → cache/CTE → route — so
    governance filters and masks the CTE rows exactly as it would the live table. Storing
    governed-per-role copies in Redis would be both redundant and a leak risk, so the cache
    holds the raw rows and governance stays at query time.

    REQ-913: structural, AST-only. The table reference is renamed and the CTE, built as an
    expression with its rows as literal nodes, is attached to the query's ``WITH`` node on the
    parsed tree — nothing about it is written as text and read back.
    """
    return build_values_ctes_sql(sql, {table_name: entry}, {table_name: alias_name})


def build_values_ctes_sql(
    sql: str, entries: Mapping[str, HotRows], alias_names: dict[str, str | None] | None = None
) -> str:  # REQ-232, REQ-233
    """:func:`build_values_cte_sql` for every table of ``entries`` at once: the statement is
    parsed once and written once, whatever the number of tables -- each table rewritten on its
    own re-parsed and re-wrote the whole statement, which for a statement over every label
    (a Cypher ``MATCH (n)``, 216 KB) was most of a request's time."""
    import sqlglot

    if not any(e.column_names for e in entries.values()):
        return sql
    try:
        # REQ-913: the statement reaches this stage as text from the one before it (the stages
        # exchange SQL text); it is read once here and written once below.
        tree = sqlglot.parse_one(sql, dialect="postgres")
    except Exception as exc:
        # A regex fallback can rewrite the wrong occurrence — fail loud on parse error.
        raise ValueError(
            "Failed to parse SQL for hot-table CTE rewrite of "
            f"{sorted(tn for tn, e in entries.items() if e.column_names)!r}"
        ) from exc
    return with_values_ctes(tree, entries, alias_names).sql(dialect="postgres")


def with_values_ctes(
    tree: Any,  # noqa: ANN401 — a sqlglot statement
    entries: Mapping[str, HotRows],
    alias_names: dict[str, str | None] | None = None,
) -> Any:  # noqa: ANN401
    """``tree``, rewritten in place, with each table of ``entries`` read from its VALUES CTE
    (:func:`build_values_ctes_sql`, on a statement already a tree). ``entries`` is keyed by each
    table's key in the statement (``cte_utils.read_tables``): its name, or its full name where the
    statement reads another table of that name, which is left as it is."""
    import sqlglot.expressions as exp

    from provisa.compiler.cte_utils import read_key

    rewritten = {key: e for key, e in entries.items() if e.column_names}
    if not rewritten:
        return tree
    # The statement's own CTEs: one named as ours would be read for the table in its scope.
    taken = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    ctes: dict[str, str] = {}
    for tbl in list(tree.find_all(exp.Table)):
        key = read_key(tbl, rewritten)
        if key is None:
            continue
        # Two tables of one name have a CTE each, the second and on told apart by a number.
        if key not in ctes:
            name = f"_hot_{tbl.name}" if key == tbl.name else f"_hot{len(ctes)}_{tbl.name}"
            while name.lower() in taken:
                name = f"_{name}"
            taken.add(name.lower())
            ctes[key] = name
        # Preserve the original table name as an alias when the ref is
        # unaliased, so column qualifiers (e.g. shelter__animalBreeds.name)
        # still resolve after the relation is renamed to the CTE.
        if not tbl.alias:
            alias_name = (alias_names or {}).get(key)
            tbl.set("alias", exp.TableAlias(this=exp.to_identifier(alias_name or tbl.name)))
        tbl.set("catalog", None)
        tbl.set("db", None)
        tbl.set("this", exp.to_identifier(ctes[key], quoted=True))

    for key, entry in rewritten.items():
        # The CTE is built as an expression and attached to the query's WITH: the injection
        # point is chosen structurally, never by matching a leading "WITH" in the query text.
        cte_node = _values_cte(ctes.get(key, f"_hot_{key}"), entry)
        existing_with = tree.args.get("with_")
        if existing_with is not None:
            existing_with.set("expressions", [cte_node, *existing_with.expressions])
        else:
            tree.set("with_", exp.With(expressions=[cte_node]))
    return tree
