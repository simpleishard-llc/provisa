# Copyright (c) 2026 Kenneth Stott
# Canary: 1e981544-b79e-428f-ad16-b539478cdca9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Kafka time-window and discriminator injection.

Auto-injects WHERE clauses for Kafka-backed tables:
- Time window: bounds queries to a recent period (prevents unbounded reads)
- Discriminator: filters a shared topic to a single message type

REQ-913: the filters are tree edits on the compiler's statement (``CompiledQuery.statement_tree``),
ANDed into the WHERE of the SELECT that reads the Kafka table; the filtered statement travels on as
its tree beside its rendering, so no later stage parses the text back.
"""

from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass

from sqlglot import exp

from provisa.compiler.sql_gen import CompiledQuery, CompilationContext

# Requirements: REQ-147, REQ-148, REQ-149, REQ-913

_UNITS = {"h": "HOUR", "m": "MINUTE", "d": "DAY", "s": "SECOND"}


@dataclass(frozen=True)
class KafkaTableConfig:  # REQ-147, REQ-148, REQ-149
    """Per-table Kafka config for injection."""

    window: str | None = None  # e.g. "1h"
    discriminator_field: str | None = None
    discriminator_value: str | None = None


def _parse_window(window: str) -> exp.Interval:
    """Parse a human-friendly window like '1h', '30m', '24h' to an INTERVAL node.

    The window is the administrator's config value, not SQL: read once into its parts.
    """
    match = re.match(r"^(\d+)\s*(h|m|d|s)$", window.strip().lower())
    if not match:
        raise ValueError(f"Invalid window format: {window!r}. Use e.g. '1h', '30m', '24h'.")
    return exp.Interval(
        this=exp.Literal.string(match.group(1)), unit=exp.Var(this=_UNITS[match.group(2)])
    )


def _reads_timestamp(tree: exp.Expr) -> bool:
    """True when the statement already filters or reads the ``_timestamp`` column."""
    return any(c.name.lower() == "_timestamp" for c in tree.find_all(exp.Column))


def _select_reading(tree: exp.Expr, table_name: str) -> exp.Select:
    """The SELECT whose FROM or JOIN reads ``table_name`` (the Kafka table)."""
    for table in tree.find_all(exp.Table):
        if table.name == table_name:
            select = table.parent_select
            if isinstance(select, exp.Select):
                return select
    raise ValueError(f"Kafka table {table_name!r} is not read by the compiled statement")


def kafka_filtered_tree(  # REQ-148, REQ-149, REQ-913
    tree: exp.Expr, table_name: str, config: KafkaTableConfig
) -> exp.Expr | None:
    """The statement ``tree`` with ``config``'s discriminator and time window ANDed into the
    SELECT reading ``table_name``; None when neither applies. ``tree`` itself is never changed
    (the compiler's statement is kept and served again): the edit is made on a copy."""
    filters: list[exp.Expr] = []
    if config.discriminator_field and config.discriminator_value:
        filters.append(
            exp.EQ(
                this=exp.column(config.discriminator_field, quoted=True),
                expression=exp.Literal.string(config.discriminator_value),
            )
        )
    # The client's own bound on _timestamp wins over the configured window.
    if config.window and not _reads_timestamp(tree):
        filters.append(
            exp.GTE(
                this=exp.column("_timestamp", quoted=True),
                expression=exp.Sub(
                    this=exp.CurrentTimestamp(), expression=_parse_window(config.window)
                ),
            )
        )
    if not filters:
        return None
    edited = tree.copy()
    select = _select_reading(edited, table_name)
    for f in filters:
        select.where(f, append=True, copy=False)
    return edited


def inject_kafka_filters(  # REQ-148, REQ-149, REQ-913
    compiled: CompiledQuery,
    ctx: CompilationContext,
    source_types: dict[str, str],
    kafka_configs: dict[str, KafkaTableConfig],
) -> CompiledQuery:
    """Inject time-window and discriminator WHERE clauses for Kafka-backed tables.

    Args:
        compiled: The compiled query; its ``statement_tree`` is the statement edited.
        ctx: Compilation context with table metadata.
        source_types: {source_id: source_type} map.
        kafka_configs: {table_name: KafkaTableConfig} map.

    Returns:
        A copy of ``compiled`` whose statement carries the filters (its rendering and its tree,
        ``CompiledQuery.built``), or ``compiled`` itself when none apply.
    """
    root_table = ctx.tables.get(compiled.root_field)
    if not root_table:
        return compiled

    if source_types.get(root_table.source_id, "") != "kafka":
        return compiled

    config = kafka_configs.get(root_table.table_name)
    if not config:
        return compiled

    tree = compiled.statement_tree
    if tree is None:
        # REQ-913: every compiled statement reaching this stage carries its tree
        # (sql_gen.compiled_statement); one without it is a defect upstream, never read from text.
        raise ValueError(
            f"compiled statement for {compiled.root_field!r} carries no tree"  # REQ-913
        )
    edited = kafka_filtered_tree(tree, root_table.table_name, config)
    if edited is None:
        return compiled

    sql = edited.sql(dialect="postgres")
    return dataclasses.replace(compiled, sql=sql, built=(sql, edited))


# Backward-compatible alias
def inject_kafka_window(  # REQ-148
    compiled: CompiledQuery,
    ctx: CompilationContext,
    source_types: dict[str, str],
    kafka_windows: dict[str, str],
) -> CompiledQuery:
    """Legacy wrapper — converts old-style kafka_windows to KafkaTableConfig."""
    root_table = ctx.tables.get(compiled.root_field)
    if not root_table:
        return compiled
    window = kafka_windows.get(root_table.source_id)
    if not window:
        return compiled
    configs = {root_table.table_name: KafkaTableConfig(window=window)}
    return inject_kafka_filters(compiled, ctx, source_types, configs)
