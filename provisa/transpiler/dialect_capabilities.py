# Copyright (c) 2026 Kenneth Stott
# Canary: ada3b07d-5d65-4191-91a2-df97868fa46e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What each source dialect's own SQL runs (REQ-863): a statement goes direct to its one source
only when the source's dialect supports every construct in it; a construct the dialect does not
list sends the statement to the engine, naming the construct and the source.

One list, per dialect, of the constructs a semantic statement can hold: common table expressions,
joins, GROUP BY, window functions, a subquery read as a value, EXISTS, JSON aggregation and
object construction, JSON path extraction, the engine-only functions a Cypher read is lowered to
(REQ-345), cosine similarity (REQ-423), split_part, which several dialects have no form of, and
SPARQL's hash functions and ENCODE_FOR_URI, by the forms of transpiler.digests (REQ-2135). A
dialect missing from the list supports none of them: a plain read of one table still goes direct to
it, anything more is the engine's."""

from __future__ import annotations

import sqlglot.expressions as exp

from provisa.transpiler.digests import uncomputed
from provisa.transpiler.engine_functions import uncomputable
from provisa.transpiler.sqlglot_nodes import SqlJsonCall

CTE = "a common table expression"
JOIN = "a join"
GROUP_BY = "GROUP BY"
WINDOW = "a window function"
SCALAR_SUBQUERY = "a subquery read as a value"
EXISTS = "EXISTS"
JSON_AGGREGATE = "JSON aggregation"
JSON_OBJECT = "a JSON object"
#: What a GraphQL read's nested lists are written with (REQ-2404).
JSON_ORDERED = "an ordered JSON list"
JSON_LITERAL = "a JSON literal"
JSON_PATH = "JSON path extraction"
ENGINE_FUNCTION = "an engine-only function"
SIMILARITY = "cosine_similarity"
SPLIT_PART = "split_part"
DURATION = "a duration (an interval of months, days and seconds)"  # REQ-2173

_RELATIONAL = frozenset({CTE, JOIN, GROUP_BY, WINDOW, SCALAR_SUBQUERY, EXISTS})
_JSON = frozenset({JSON_AGGREGATE, JSON_OBJECT})
_NESTED = frozenset({JSON_ORDERED, JSON_LITERAL})

#: Each dialect's constructs, as its own SQL runs them once SQLGlot has written them for it.
CAPABILITIES: dict[str, frozenset[str]] = {
    "postgres": _RELATIONAL | _JSON | _NESTED | {JSON_PATH, SIMILARITY, DURATION, SPLIT_PART},
    "redshift": _RELATIONAL | {SPLIT_PART},
    "mysql": _RELATIONAL | _JSON | {JSON_LITERAL},
    "singlestore": _RELATIONAL | _JSON | _NESTED,
    "sqlite": _RELATIONAL | _JSON | _NESTED,
    "duckdb": _RELATIONAL | _JSON | _NESTED | {DURATION, SPLIT_PART},
    "oracle": _RELATIONAL | _JSON,
    "tsql": _RELATIONAL,
    "snowflake": frozenset({CTE, JOIN, GROUP_BY, WINDOW, EXISTS, SIMILARITY, SPLIT_PART}),
    "bigquery": frozenset({CTE, JOIN, GROUP_BY, WINDOW, EXISTS}),
    "databricks": frozenset({CTE, JOIN, GROUP_BY, WINDOW, EXISTS, SPLIT_PART}),
    "hive": frozenset({CTE, JOIN, GROUP_BY, WINDOW}),
    "clickhouse": frozenset({CTE, JOIN, GROUP_BY, WINDOW, SPLIT_PART}),
    "exasol": frozenset({CTE, JOIN, GROUP_BY, WINDOW, SCALAR_SUBQUERY, EXISTS}),
    "druid": frozenset({GROUP_BY}),
    "athena": _RELATIONAL | {ENGINE_FUNCTION, SPLIT_PART},
    "trino": _RELATIONAL | {ENGINE_FUNCTION, SPLIT_PART},
    "presto": _RELATIONAL | {ENGINE_FUNCTION, SPLIT_PART},
    # REQ-2000: Qdrant's own similarity search; its route check names every other construct.
    "qdrant": frozenset({SIMILARITY}),
}

#: The source types that do not run what the dialect they are written in does.
_OF_SOURCE_TYPE = {"mariadb": _RELATIONAL | _JSON | {JSON_ORDERED}}

_JSON_AGGREGATES = frozenset({"json_agg", "jsonb_agg", "json_group_array", "json_arrayagg"})
_JSON_OBJECTS = frozenset({"json_build_object", "jsonb_build_object", "json_object"})


def _ordered(call: exp.Expr) -> bool:
    """Whether ``call`` is a JSON aggregate of rows in an order."""
    if isinstance(call, exp.JSONArrayAgg):
        return bool(call.args.get("order")) or isinstance(call.this, exp.Order)
    return call.name.lower() in _JSON_AGGREGATES and any(
        isinstance(e, exp.Order) for e in call.expressions
    )


def _constructs(tree: exp.Expr, said: str, json_path: bool, dialect: str) -> list[str]:
    """The constructs ``tree`` holds, in the order the list names them; an engine function
    ``dialect``'s own SQL is written with is none (engine_functions.uncomputable)."""
    found: list[str] = []

    def has(*kinds: type) -> bool:
        return tree.find(*kinds) is not None

    def named(names: frozenset[str]) -> bool:
        return any(
            isinstance(n, exp.Anonymous) and n.name.lower() in names
            for n in tree.find_all(exp.Anonymous)
        )

    if has(exp.CTE):
        found.append(CTE)
    if has(exp.Join):
        found.append(JOIN)
    if has(exp.Group):
        found.append(GROUP_BY)
    if has(exp.Window):
        found.append(WINDOW)
    # A subquery read as a value (in a projection or a comparison), not one a FROM, a join, an
    # EXISTS or an IN reads as rows.
    if any(
        not isinstance(s.parent, (exp.From, exp.Join, exp.Exists, exp.In))
        for s in tree.find_all(exp.Subquery)
    ):
        found.append(SCALAR_SUBQUERY)
    if has(exp.Exists):
        found.append(EXISTS)
    if has(exp.JSONArrayAgg) or named(_JSON_AGGREGATES):
        found.append(JSON_AGGREGATE)
    if has(exp.JSONObject) or named(_JSON_OBJECTS):
        found.append(JSON_OBJECT)
    if any(_ordered(n) for n in tree.find_all(exp.JSONArrayAgg, exp.Anonymous)):
        found.append(JSON_ORDERED)
    if any(
        isinstance(c.this, exp.Literal)
        and c.to.is_type(exp.DataType.Type.JSON, exp.DataType.Type.JSONB)
        for c in tree.find_all(exp.Cast)
    ):
        found.append(JSON_LITERAL)
    if json_path or has(exp.JSONExtract, exp.JSONExtractScalar, SqlJsonCall):
        found.append(JSON_PATH)
    if uncomputable(said, tree, dialect) is not None:
        found.append(ENGINE_FUNCTION)
    if has(exp.SplitPart):
        found.append(SPLIT_PART)
    if any(c.to.is_type(exp.DataType.Type.INTERVAL) for c in tree.find_all(exp.Cast)) or any(
        n.name.upper() == "AGE" for n in tree.find_all(exp.Anonymous)
    ):
        found.append(DURATION)
    from provisa.vector.similarity import mentions

    if mentions(said):
        found.append(SIMILARITY)
    return found


def unsupported(
    said: str,
    tree: exp.Expr,
    dialect: str,
    *,
    json_path: bool = False,
    source_type: str = "",
) -> str | None:
    """The first construct the statement ``tree`` (``said`` its PostgreSQL-dialect text, read only
    by walk tests) holds that a source of ``dialect`` (or of ``source_type``, where that differs) does not run, or None. ``json_path``: the
    statement extracts JSON paths (the compiler says so for a path column it lowered). The tree
    is read, never changed (REQ-913)."""
    supported = _OF_SOURCE_TYPE.get(source_type, CAPABILITIES.get(dialect, frozenset()))
    for construct in _constructs(tree, said, json_path, dialect):
        if construct not in supported:
            return construct
    return uncomputed(said, tree, dialect, source_type)
