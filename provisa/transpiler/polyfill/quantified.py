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

BigQuery has neither, and both are written there by provisa.transpiler.bigquery_lists, which the
translator runs last (``transpile._lowered``), after every step that writes such a comparison. The
limitations of the other dialects are what their engine was measured to do with the statement sent
(DuckDB 2.0, ClickHouse 26.5, SQLite) or what their documentation says they have."""

# Requirements: REQ-2236, REQ-913

from __future__ import annotations

from provisa.transpiler.bigquery_lists import quantified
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

_WRITTEN: dict[str, Form] = {"bigquery": Rewrite(quantified, keeps_old=True)}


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
    "{engine} compares with ANY and ALL of a query's rows only: of a list, bound or written, the "
    "statement fails with the engine's own error."
)
_NO_LISTS = (
    "{engine} has no comparison with ANY or ALL of a list: the statement fails with the engine's "
    "own error."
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

OF_ROWS = Feature(
    "comparison with ANY or ALL of a query's rows",
    FAMILY,
    "x = ANY (SELECT ...), x > ALL (SELECT ...) and the other comparisons: ANY is true where one "
    "row's is, ALL where every row's is; NULL where a NULL leaves it unknown, and of no rows ANY "
    "is false and ALL true.",
    read=Side(
        rules=(Rule(None, _WRITTEN),),
        limitations={
            "bigquery": (_AGGREGATED, _CORRELATED, _JOINED, _VOLATILE, _NAN),
            "clickhouse": _not_had(
                "= ANY and <> ANY of a query fail with ClickHouse's syntax error.",
                "The ordered comparisons (>, >=, <, <=) pass over a NULL among the rows, where "
                "PostgreSQL answers NULL unless another row decides; of no rows they are NULL, "
                "where PostgreSQL's ANY is false and its ALL true.",
                "= ALL of no rows is false, where PostgreSQL's is true.",
            ),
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
        rules=(Rule(None, _WRITTEN),),
        limitations={
            "bigquery": (_AGGREGATED, _CORRELATED, _UNTYPED, _VOLATILE, _NAN),
            "duckdb": _not_had(
                "A NULL list is read as an empty one: ANY of it is false and ALL true, where "
                "PostgreSQL's are NULL. ALL of a natively array column is NULL of a NULL array."
            ),
            "clickhouse": _not_had(
                "= ANY is ClickHouse's has, which answers false where PostgreSQL's is NULL: a "
                "NULL compared with a list of none, and a value beside a NULL it does not find.",
                "<> ANY is answered as <> ALL, whether the list holds no element equal to the "
                "value, where PostgreSQL's asks whether it holds one that is not.",
                "Every other comparison with ANY or ALL of a list fails with ClickHouse's own "
                "error.",
            ),
            **{
                dialect: _not_had(
                    f"{engine} compares with ANY and ALL of a query's rows only: of a list, bound "
                    "or written, the statement fails with the engine's own error. Of a natively "
                    "array column the comparison is written with any_match and all_match."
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
                "out, and has no array: of a list the statement fails with the engine's own error."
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
            **_REFUSED,
        },
    ),
)

OF_TEXT = Feature(
    "comparison with ANY or ALL of a list written as text",
    FAMILY,
    "x = ANY ('{a,b}'): the text of an array with no cast, read as an array of the type of x.",
    read=Side(
        rules=(Rule(None, _WRITTEN),),
        limitations={
            "bigquery": _not_had(
                "The list is of text unless the statement says the type of x by a cast: a list "
                "of numbers or truth values compared with a column of them fails with BigQuery's "
                "own error (no operator of INT64 and STRING). Cast the text to its array type, "
                "'{1,2}'::int[]. A date or a timestamp reads its text."
            ),
            "duckdb": _not_had(
                "The text with no cast fails with DuckDB's own error (it unnests no text). Cast "
                "to its array type, '{a,b}'::text[], it is read."
            ),
            "clickhouse": _not_had(
                "The text with no cast fails with ClickHouse's own error (has takes no text). "
                "Cast to its array type, it is read as a list is."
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
