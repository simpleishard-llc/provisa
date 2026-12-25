# Copyright (c) 2026 Kenneth Stott
# Canary: 6b860bc7-d760-4369-9f8a-94777d0141a9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A value compared with ANY (SOME) or ALL of a query's rows or of a list (REQ-2236, REQ-913).

The translator writes both, last (``transpile._lowered``), after every step that writes such a
comparison: for BigQuery, which has neither (provisa.transpiler.bigquery_lists), for ClickHouse,
whose own forms answer otherwise (provisa.transpiler.clickhouse_quantified), and for DuckDB where
the list may be null or is text (provisa.transpiler.duckdb_quantified). A bound list, on a dialect
that compares with none, is written of its elements when it is bound (provisa.transpiler.bound_lists).

What the limitations rest on: BigQuery, DuckDB 2.0, ClickHouse 26 and SQLite were measured with the
statement sent. The others were not measured and rest on their engine's documentation, but for two of which
no page that says was found: SingleStore, on a 2020 reply of its staff in its forum, and Exasol, on
jOOQ's list of the databases that have each form."""

# Requirements: REQ-2236, REQ-913

from __future__ import annotations

from provisa.transpiler import bigquery_lists, bound_lists, clickhouse_quantified, duckdb_quantified
from provisa.transpiler.polyfill.grid import Feature, Limitation, Rule, Side
from provisa.transpiler.polyfill.notation import Form, Refusal, Rewrite

FAMILY = "quantified comparisons"

#: What a comparison counted over its list is refused with where it holds an aggregate or a window
#: function: in the subquery either would be of the list's elements, not of the query's rows.
AGGREGATED = Refusal(
    "0A000",
    "a comparison with ANY or ALL has no form on BigQuery where it holds an aggregate or a window "
    "function",
)

_OF_ROWS: dict[str, Form] = {
    "bigquery": Rewrite(bigquery_lists.quantified, keeps_old=True),
    "clickhouse": Rewrite(clickhouse_quantified.quantified, keeps_old=True),
}
_OF_LISTS: dict[str, Form] = {
    **_OF_ROWS,
    "duckdb": Rewrite(duckdb_quantified.quantified, keeps_old=True),
}
#: Of a bound list alone: its text, or a list written or computed, is none.
_OF_BOUND_LISTS: dict[str, Form] = {
    **_OF_LISTS,
    **dict.fromkeys(
        sorted(bound_lists.WITHOUT_LISTS), Rewrite(bound_lists.quantified, keeps_old=True)
    ),
}


def _not_had(*texts: str) -> tuple[Limitation, ...]:
    return tuple(map(Limitation, texts))


def _refused(title: str) -> tuple[Limitation, ...]:
    return tuple(
        Limitation(
            f"Refused by name with {quantifier.upper()}: no form there is held exact.",
            Refusal("0A000", f"{quantifier} has no form on {title} that gives PostgreSQL's answer"),
        )
        for quantifier in ("any", "all")
    )


_REFUSED = {"db2": _refused("Db2"), "saphana": _refused("SAP HANA")}

_NONE_OF_ROWS = (
    "{engine} has no comparison with ANY or ALL of a query's rows: the statement fails with the "
    "engine's own error. IN and NOT IN of the query are its forms of = ANY and <> ALL."
)
_NONE_OF_A_LIST = (
    "{engine} compares with ANY and ALL of a query's rows only: of a list the statement writes or "
    "computes it fails with the engine's own error. A bound list is compared element by element."
)
_NO_LISTS = (
    "{engine} has no comparison with ANY or ALL of a list: of one the statement writes or computes "
    "it fails with the engine's own error. A bound list is compared element by element."
)
#: Of the comparisons made in a subquery over the list: every one but = ANY, <> ALL and one with
#: elements the statement writes.
_AGGREGATED = Limitation(
    "A comparison other than = ANY and <> ALL that holds an aggregate or a window function is "
    "refused by name, unless the statement writes the elements: it is made in a subquery, where "
    "either would be of the list's elements.",
    AGGREGATED,
)
_CORRELATED = Limitation(
    "A comparison other than = ANY and <> ALL whose left side is a query that reads the row around "
    "it fails with BigQuery's own error (it cannot be de-correlated), unless the statement writes "
    "the elements."
)
_VOLATILE = Limitation(
    "A left side that answers anew each time it is asked (random()) is asked once for each "
    "element, where PostgreSQL asks it once."
)
_JOINED = Limitation(
    "In the ON of a join the statement fails with BigQuery's own error: it takes no subquery that "
    "reads a table there. In the WHERE of an inner join it is the same comparison."
)
_UNTYPED = Limitation(
    "A list bound with no cast, compared otherwise than = ANY and <> ALL, beside a parameter bound "
    "to a null or to a list of none: the statement is refused, since BigQuery reads the type of "
    "the one from a statement it cannot read for the other. Cast the list, $1::bigint[]."
)
_NAN = Limitation(
    "A NaN is compared as BigQuery's own operators compare it: equal to nothing and neither above "
    "nor below any number, where PostgreSQL's is equal to itself and above every number."
)
_EMPTY_IS_NULL = Limitation(
    "BigQuery reads an empty list parameter as NULL: $1::text[] IS NULL is true of an empty list, "
    "where PostgreSQL's is false. The comparisons with ANY and ALL of one answer as of an empty "
    "list."
)
_CLICKHOUSE_AGAIN = Limitation(
    "The left side and the list or query are asked more than once in one comparison: one that "
    "answers anew each time (random()) may be compared with two of its answers, where PostgreSQL "
    "asks each once."
)
_CLICKHOUSE_NAN = Limitation(
    "A NaN is compared as ClickHouse's own operators compare it: equal to nothing and neither "
    "above nor below any number, where PostgreSQL's is equal to itself and above every number."
)
_CLICKHOUSE_CORRELATED = Limitation(
    "= ANY and <> ALL of a query that names a column of the row around it without its table fail "
    "with ClickHouse's own error (its IN takes no correlated query). Name the table, t.id."
)
_CLICKHOUSE_NO_NULL_LIST = Limitation(
    "ClickHouse has no NULL array: a list is NULL where the statement writes NULL, binds one or "
    "gives one in a CASE. An array column holds an empty list where PostgreSQL's holds NULL, and "
    "is compared as one."
)

OF_ROWS = Feature(
    "comparison with ANY or ALL of a query's rows",
    FAMILY,
    "x = ANY (SELECT ...), x > ALL (SELECT ...) and the other comparisons: ANY is true where one "
    "row's is, ALL where every row's is; NULL where a NULL leaves it unknown, and of no rows ANY "
    "is false and ALL true.",
    read=Side(
        rules=(Rule(None, _OF_ROWS),),
        limitations={
            "bigquery": (_AGGREGATED, _CORRELATED, _JOINED, _VOLATILE, _NAN),
            "clickhouse": (_CLICKHOUSE_CORRELATED, _CLICKHOUSE_AGAIN, _CLICKHOUSE_NAN),
            "snowflake": _not_had(
                "Only in a WHERE clause, and not as an operand of OR: anywhere else the statement "
                "fails with Snowflake's own error."
            ),
            "databricks": _not_had(_NONE_OF_ROWS.format(engine="Databricks")),
            "redshift": _not_had(
                "Only = ANY and <> ALL: any other comparison with ANY or ALL fails with "
                "Redshift's own error."
            ),
            "singlestore": _not_had(_NONE_OF_ROWS.format(engine="SingleStore")),
            "sqlite": _not_had(_NONE_OF_ROWS.format(engine="SQLite")),
            "hive": _not_had(
                "Only of a query that reads nothing of the query around it: any other fails with "
                "Hive's own error."
            ),
            "exasol": _not_had(_NONE_OF_ROWS.format(engine="Exasol")),
            "druid": _not_had(_NONE_OF_ROWS.format(engine="Druid")),
            **_REFUSED,
        },
    ),
)

OF_A_LIST = Feature(
    "comparison with ANY or ALL of a list",
    FAMILY,
    "x = ANY (list), x > ALL (list) and the other comparisons, of an array that is bound, "
    "written or computed: as of a query's rows, and NULL of a NULL array.",
    read=Side(
        rules=(Rule(None, _OF_BOUND_LISTS),),
        limitations={
            "bigquery": (
                _AGGREGATED,
                _CORRELATED,
                _UNTYPED,
                _EMPTY_IS_NULL,
                _VOLATILE,
                _NAN,
            ),
            "duckdb": _not_had(
                "A computed list that answers anew each time it is asked is asked twice, once "
                "for whether it is NULL, where PostgreSQL asks it once."
            ),
            "clickhouse": (_CLICKHOUSE_NO_NULL_LIST, _CLICKHOUSE_AGAIN, _CLICKHOUSE_NAN),
            **{
                dialect: _not_had(
                    _NONE_OF_A_LIST.format(engine=engine) + " Of a natively array column the "
                    "comparison is written with any_match and all_match."
                )
                for dialect, engine in (
                    ("trino", "Trino"),
                    ("presto", "Presto"),
                    ("athena", "Athena"),
                )
            },
            "databricks": _not_had(
                "Databricks has no comparison with ALL of a list: the statement fails with the "
                "engine's own error. ANY of one is written with its exists."
            ),
            "oracle": _not_had(
                "Oracle compares with ANY and ALL of a query's rows or of expressions written "
                "out, and has no array: of a list the statement writes as one or computes it fails "
                "with the engine's own error. A bound list is compared element by element."
            ),
            **{
                dialect: _not_had(_NONE_OF_A_LIST.format(engine=engine))
                for dialect, engine in (
                    ("snowflake", "Snowflake"),
                    ("tsql", "T-SQL"),
                    ("redshift", "Redshift"),
                    ("mysql", "MySQL"),
                    ("hive", "Hive"),
                )
            },
            **{
                dialect: _not_had(_NO_LISTS.format(engine=engine))
                for dialect, engine in (
                    ("singlestore", "SingleStore"),
                    ("sqlite", "SQLite"),
                    ("exasol", "Exasol"),
                    ("druid", "Druid"),
                )
            },
            **{
                dialect: (*refused, Limitation("A bound list is compared element by element."))
                for dialect, refused in _REFUSED.items()
            },
        },
    ),
)

OF_TEXT = Feature(
    "comparison with ANY or ALL of a list written as text",
    FAMILY,
    "x = ANY ('{a,b}'): the text of an array with no cast, read as an array of the type of x.",
    read=Side(
        rules=(Rule(None, _OF_LISTS),),
        limitations={
            "bigquery": _not_had(
                "The list is of text unless the statement says the type of x by a cast: a list "
                "of numbers or truth values compared with a column of them fails with BigQuery's "
                "own error (no operator of INT64 and STRING). Cast the text to its array type, "
                "'{1,2}'::int[]. A date or a timestamp reads its text."
            ),
            "databricks": _not_had(
                "The text fails with Databricks' own error: its exists takes no text."
            ),
            **{
                dialect: _not_had(
                    f"{engine} has no comparison with ANY or ALL of a list, so none of its text."
                )
                for dialect, engine in (
                    ("trino", "Trino"),
                    ("presto", "Presto"),
                    ("athena", "Athena"),
                    ("snowflake", "Snowflake"),
                    ("tsql", "T-SQL"),
                    ("redshift", "Redshift"),
                    ("mysql", "MySQL"),
                    ("singlestore", "SingleStore"),
                    ("sqlite", "SQLite"),
                    ("oracle", "Oracle"),
                    ("hive", "Hive"),
                    ("exasol", "Exasol"),
                    ("druid", "Druid"),
                )
            },
            **_REFUSED,
        },
    ),
)

#: The family's place in the grid (polyfill.GRID).
ORDER = 25
FEATURES: tuple[Feature, ...] = (OF_ROWS, OF_A_LIST, OF_TEXT)
