# Copyright (c) 2026 Kenneth Stott
# Canary: f0fc8dbb-21fb-4b98-a105-9648a1dd5764
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DDL generation for ingest backing tables (Phase AS, REQ-332)."""

from __future__ import annotations

from typing import Any

# Requirements: REQ-332, REQ-333, REQ-334, REQ-337

# Allowlisted SQL column types — any other value falls back to TEXT.
_ALLOWED_TYPES: frozenset[str] = frozenset(
    {
        "text",
        "integer",
        "bigint",
        "real",
        "numeric",
        "boolean",
        "timestamp",
        "timestamptz",
        "jsonb",
        "date",
        "uuid",
        "smallint",
        "float",
        "double precision",
        "varchar",
    }
)

_DEFAULT_TYPE = "text"


def _safe_type(data_type: str | None) -> str:  # REQ-337
    """Normalise and validate a steward-declared SQL type."""
    if not data_type:
        return _DEFAULT_TYPE
    dt = data_type.lower().strip()
    return dt if dt in _ALLOWED_TYPES else _DEFAULT_TYPE


def generate_create_table(table_name: str, columns: list[dict]) -> str:  # REQ-332, REQ-333
    """Return CREATE TABLE IF NOT EXISTS DDL for an ingest backing table.

    Args:
        table_name: Target table name (already sanitised by caller).
        columns: List of ``{column_name, data_type}`` dicts from steward config.

    System columns injected automatically:
        - ``id SERIAL PRIMARY KEY``
        - ``_received_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP``
        - ``_updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP``

    The ``_updated_at`` column is the watermark used by the subscription provider.
    """
    col_defs: list[str] = ["id SERIAL PRIMARY KEY"]
    for col in columns:
        name = col.get("column_name") or col.get("name", "")
        if not name or name.startswith("_"):
            continue
        dtype = _safe_type(col.get("data_type"))
        col_defs.append(f"{name} {dtype.upper()}")
    # CURRENT_TIMESTAMP is standard SQL and valid as a column DEFAULT on both Postgres and
    # SQLite (NOW() is Postgres-only syntax and is rejected by SQLite).
    col_defs.append("_received_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP")
    col_defs.append("_updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP")
    joined = ",\n    ".join(col_defs)
    return f"CREATE TABLE IF NOT EXISTS {table_name} (\n    {joined}\n)"


def org_schema_ddl() -> list[str]:
    """REQ-2006: what this module creates in an org's schema (schema_org.ddl_fingerprint): an
    ingest backing table's system columns, beside the steward's own."""
    return [generate_create_table("ingest_table", [])]


def extract_value(payload: dict, path: str | None) -> Any:  # REQ-334
    """Extract a value from a nested dict using dot-notation *path*.

    ``path`` of ``"resourceLogs.0.resource.attributes"`` walks into
    ``payload["resourceLogs"][0]["resource"]["attributes"]``.

    Returns ``None`` if any segment is missing or the path is empty.
    """
    if not path:
        return None
    cur: Any = payload
    for seg in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(seg)
        elif isinstance(cur, list):
            try:
                cur = cur[int(seg)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return cur


def commit_order(dialect: str) -> tuple[str, str | None]:  # REQ-336
    """For an ingest table on the store ``dialect`` (a SQLAlchemy dialect name): the column whose
    order is the order its posts committed, which a subscription reads its events by, and the
    statement each post runs first in its transaction to make it so (``{table}`` stands for the
    table), or None when the store needs none.

    A time cannot be that column: a transaction's time is when it started, so a long post that
    commits after a short one carries the older time, and a subscriber that polled in between is
    already past it."""
    if dialect == "postgresql":
        # ``id`` is SERIAL: its number is drawn at the INSERT, not at the commit, so two posts in
        # flight at once could commit out of id order. SHARE ROW EXCLUSIVE conflicts with itself
        # and with every other write and lets reads through: posts to one table are written one
        # at a time, and each draws its ids after the one before it committed.
        return "id", "LOCK TABLE {table} IN SHARE ROW EXCLUSIVE MODE"
    if dialect == "sqlite":
        # SQLite has one writer at a time: a transaction holds the write lock from its first
        # write to its commit, so the rowid each row draws (one more than the largest) follows
        # the commits. ``id SERIAL`` is not a rowid alias there and is left NULL.
        return "rowid", None
    raise ValueError(f"an ingest table on {dialect!r} has no order a subscription can follow")
