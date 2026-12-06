# Copyright (c) 2026 Kenneth Stott
# Canary: ef119fda-4155-4af3-8ee0-d826a330c2af
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Statistics over a SQL-defined dataset as system commands (REQ-2090; REQ-1008, amended
2026-12-02).

``provisa.describe``, ``provisa.correlate``, ``provisa.regress``, ``provisa.compare`` and
``provisa.forecast`` are built-ins (core/system_commands.yaml), called on every protocol through
the one command invocation (``invoke_tracked_function``), which admits the caller first. Each runs
the caller's SQL through the ONE governed pipeline as the caller's role -- row rules, masks and
redaction apply as they do to run_sql -- and answers one row of results, never the data rows.
What the engine can compute (counts, distinct counts, means, deviations, a group's n, mean and
variance) is asked of it, over every row the role reads; a model fitted here reads at most
``mcp.stats_max_rows`` rows, and the answer says when the result held more. The MCP tools of the
same names only call these commands (api/mcp/tool_commands.py). A call the caller got wrong (an
unknown method or kind, a column not in the result or not numeric, too few columns, rows or
groups) is refused by api/mcp/stats.py as a named 400 ApiError on every surface, never a 500.
"""

# Requirements: REQ-2090, REQ-1008

from __future__ import annotations

from typing import Any

_STATS_ALIAS = "_provisa_stats"


def _stats_max_rows() -> int:
    from provisa.core import settings_registry

    return settings_registry.value("mcp.stats_max_rows")


def _subquery(sql: str) -> str:
    """The caller's SQL as a subquery, as written: SQL the pipeline refuses is refused here as
    run_sql refuses it."""
    body = sql.strip()
    while body.endswith(";"):
        body = body[:-1].rstrip()
    return f"(\n{body}\n) AS {_STATS_ALIAS}"


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def column_names(written: str) -> list[str]:
    """A list of columns as a call writes it: comma-separated column names."""
    return [c.strip() for c in written.split(",") if c.strip()]


async def _stats_rows(state: Any, role: str, sql: str) -> tuple[Any, dict]:
    """At most ``mcp.stats_max_rows`` rows of the caller's result, as a frame, and what was read."""
    from provisa.api.mcp import stats
    from provisa.pgwire._pipeline import execute_sql_batch

    cap = _stats_max_rows()
    result = await execute_sql_batch(
        f"SELECT * FROM {_subquery(sql)} LIMIT {cap + 1}", role, state, buffered=True
    )
    rows = result.rows[:cap]
    read = {"rows_read": len(rows), "row_cap": cap, "truncated": len(result.rows) > cap}
    return stats.frame(list(result.column_names), rows), read


async def _stats_aggregate(state: Any, role: str, select: str, sql: str, tail: str = "") -> Any:
    from provisa.pgwire._pipeline import execute_sql_batch

    return await execute_sql_batch(
        f"SELECT {select} FROM {_subquery(sql)}{tail}", role, state, buffered=True
    )


async def describe(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.describe(sql)``. Per column: count, missing, distinct, and for a
    number mean, sd, min and max, computed by the engine over the whole result; quantiles and the
    most frequent values over the rows read."""
    from provisa.api.mcp import stats

    sql = str(args["sql"])
    df, read = await _stats_rows(state, role, sql)
    exprs = ["count(*) AS n"]
    for i, col in enumerate(df.columns):
        c = _ident(col)
        exprs += [f"count({c}) AS c{i}", f"count(DISTINCT {c}) AS d{i}"]
        if stats.is_numeric(df[col]):
            x = f"CAST({c} AS DOUBLE PRECISION)"
            exprs += [
                f"avg({x}) AS m{i}",
                f"stddev_samp({x}) AS s{i}",
                f"min({x}) AS lo{i}",
                f"max({x}) AS hi{i}",
            ]
    agg = await _stats_aggregate(state, role, ", ".join(exprs), sql)
    got = dict(zip(agg.column_names, agg.rows[0]))
    total = int(got["n"])
    aggregates = {
        col: {
            "count": got[f"c{i}"],
            "missing": total - int(got[f"c{i}"]),
            "distinct": got[f"d{i}"],
            "mean": got.get(f"m{i}"),
            "sd": got.get(f"s{i}"),
            "min": got.get(f"lo{i}"),
            "max": got.get(f"hi{i}"),
        }
        for i, col in enumerate(df.columns)
    }
    return [
        {
            "method": (
                "count, missing, distinct, mean, sd, min and max computed by the engine over "
                "every row; quantiles and top values over the rows read"
            ),
            "n": total,
            "columns": stats.describe_shape(df, aggregates),
            **read,
        }
    ]


async def correlate(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.correlate(sql, columns, method)``: the pearson or spearman matrix of
    ``columns`` (comma-separated) over the rows read."""
    from provisa.api.mcp import stats

    df, read = await _stats_rows(state, role, str(args["sql"]))
    out = stats.correlate(df, column_names(str(args["columns"])), str(args["method"]))
    return [{**out, **read}]


async def regress(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.regress(sql, target, features, kind)``: ``target`` regressed on
    ``features`` (comma-separated), linear or logistic, over the rows read."""
    from provisa.api.mcp import stats

    df, read = await _stats_rows(state, role, str(args["sql"]))
    out = stats.regress(
        df, str(args["target"]), column_names(str(args["features"])), str(args["kind"])
    )
    return [{**out, **read}]


async def compare(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.compare(sql, value, group)``. Each group's n, mean and variance,
    computed by the engine over every row, then Welch's t-test (two groups) or one-way ANOVA
    (more)."""
    from provisa.api.mcp import stats

    value, group = str(args["value"]), str(args["group"])
    v, g = _ident(value), _ident(group)
    x = f"CAST({v} AS DOUBLE PRECISION)"
    agg = await _stats_aggregate(
        state,
        role,
        f"{g} AS g, count({v}) AS n, avg({x}) AS m, var_samp({x}) AS v",
        str(args["sql"]),
        # ordered, so one call answers its groups in one order on every protocol and run
        f" WHERE {v} IS NOT NULL GROUP BY {g} ORDER BY {g}",
    )
    groups = [
        {
            "group": _json_value(r[0]),
            "n": int(r[1]),
            "mean": float(r[2]),
            # a one-row group has no sample variance: the engine answers null, read as none
            "var": float(r[3]) if r[3] is not None else 0.0,
        }
        for r in agg.rows
    ]
    return [{**stats.compare(groups, value, group), "groups_read": len(groups)}]


async def forecast(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.forecast(sql, time, value, horizon, seasonal_periods)``: ``value``
    forecast ``horizon`` steps past the last ``time`` by exponential smoothing, with 95%
    prediction intervals."""
    from provisa.api.mcp import stats

    df, read = await _stats_rows(state, role, str(args["sql"]))
    seasonal = args["seasonal_periods"]
    out = stats.forecast(
        df,
        str(args["time"]),
        str(args["value"]),
        int(args["horizon"]),
        None if seasonal is None else int(seasonal),
    )
    return [{**out, **read}]


def _json_value(value: Any) -> Any:
    """A group's value as JSON carries it."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)
