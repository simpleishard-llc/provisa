# Copyright (c) 2026 Kenneth Stott
# Canary: c4b8dee0-6705-40ac-bc65-9486d539fb24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The governed metrics as system commands (REQ-1319; REQ-1008, amended 2026-12-02).

``provisa.list_metrics()`` and ``provisa.query_metric(metric, dimensions, filters)`` are built-ins
(core/system_commands.yaml), called on every protocol through the one command invocation
(``invoke_tracked_function``), which admits the caller first. Each runs as the caller: a metric
whose grant does not name the caller's role is not listed and reads as unknown, and a metric is
evaluated through the governed pipeline as that role. The MCP tools of the same names only call
these commands (api/mcp/tool_commands.py).
"""

from __future__ import annotations

from typing import Any

from provisa.api.errors import ApiError


def visible_metrics(state: Any, role: str) -> list[Any]:
    """The registered metrics ``role`` may read (REQ-1319, REQ-1317).

    Sourced from the metric registry the build publishes (``state.metrics``), the one the SQL
    path's ``metrics.<name>`` expansion reads: every metric, fact-derived (REQ-1320) and
    runtime-registered included. The loaded config holds neither (store_config leaves out every
    metric a fact brings), so reading it named a fact's metric unknown on every command surface.
    """
    from provisa.nl.scope import metrics_within
    from provisa.security.meta_role import acting_roles
    from provisa.security.selected_domains import current

    # A grant names its roles (REQ-2153); a meta-role reads what any of its members reads.
    acting = acting_roles(state, role)
    visible = [m for m in state.metrics.values() if any(r in m.visible_to for r in acting)]
    scope = current()
    # REQ-2253: an AI-assisted call sees only the metrics whose every table is in the selection;
    # a reference resolves in the whole registry, so one to a metric the role cannot see scopes.
    if scope is None:
        return visible
    return metrics_within(visible, state.contexts[role], scope, state.metrics)


def metric_sql(metric: str, dimensions: list[str], filters: str | None) -> str:
    """The semantic SQL for one metric query (REQ-1319) — the ONE builder, shared across surfaces
    (MCP, Bolt, NL, Flight) via the compiler."""
    from provisa.compiler.metric_expand import metric_semantic_sql

    return metric_semantic_sql(metric, dimensions, filters)


def dimension_names(written: str) -> list[str]:
    """``dimensions`` as a call writes them: comma-separated column names, empty for none."""
    return [d.strip() for d in written.split(",") if d.strip()]


async def list_metrics(_args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.list_metrics()``: each metric granted to ``role`` by name,
    description, ai_context (definition text written for AI consumers), datatype, from_fact and
    dimensions (REQ-1319: what it may be grouped by, as table.column, the server's one list,
    compiler/metric_dimensions.py). Never the expression — an agent selects a meaning by name,
    not by SQL."""
    from provisa.api.flight.catalog import role_visibility
    from provisa.compiler.metric_dimensions import metric_dimensions, served_dimensions

    registry = state.metrics.values()
    served = role_visibility(state, role)

    def serves(table_id: int, column: str) -> bool:
        # A dimension the caller is not served is never named to it (REQ-1958).
        return column in served.get(table_id, set())

    return [
        {
            "name": m.name,
            "description": m.description,
            "ai_context": m.ai_context,
            "datatype": m.datatype,
            "from_fact": m.from_fact,
            "dimensions": served_dimensions(
                metric_dimensions(m, state.tables, state.relationships, registry),
                state.tables,
                serves,
            ),
        }
        for m in visible_metrics(state, role)
    ]


async def query_metric(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.query_metric(metric, dimensions, filters)``: one metric at the
    caller's grain, through the same governed pipeline run_sql uses (execute_sql_batch) — never a
    private execution path. A metric not granted to ``role`` reads as not found (404); a PermissionError
    from governance propagates to the caller."""
    from provisa.executor.serialize import result_records
    from provisa.pgwire._pipeline import execute_sql_batch

    metric = str(args["metric"])
    if metric not in {m.name for m in visible_metrics(state, role)}:
        # The caller named a metric it may not read: its error, answered by name on every surface.
        raise ApiError(
            404, "schema.metric_not_found", f"Metric {metric!r} not found", metric=metric
        )
    filters = args["filters"]
    sql = metric_sql(
        metric,
        dimension_names(str(args["dimensions"])),
        None if filters is None else str(filters),
    )
    return result_records(await execute_sql_batch(sql, role, state))
