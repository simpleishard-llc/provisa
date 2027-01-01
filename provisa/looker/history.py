# Copyright (c) 2026 Kenneth Stott
# Canary: 40183299-2b5a-4cc3-bc30-2a0e3ead7e03
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Looker source's query history, read from System Activity as its log of kind query
(REQ-2495, REQ-2451): one row per query run, in its own columns, with the mapping into the
statements contract (REQ-2452) and the version that what is read is checked against.

System Activity's ``history`` explore is read by running a query over it (``POST
/queries/run/json``), paged by ``history.id``, with an explicit row limit and in UTC. It carries no
SQL: the SQL of each distinct query is asked for once (``GET /queries/{id}/run/sql``), and is the
SQL Looker generates for that query from its LookML as it stands when read, which may differ from
what ran. The Looker user is the person who ran it (``end_user``); the database account
(``db_user``) is not carried, and is left NULL, never filled from the Looker user.
"""

# Requirements: REQ-2495, REQ-2451, REQ-2452

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from provisa.looker.api import LookerApi, LookerRefused

NAME = "looker"
VERSION = "1"
KIND = "query"

#: The fields of System Activity's history explore read, as IR types.
FIELDS: dict[str, str] = {
    "history.id": "bigint",
    "history.created_time": "timestamp",
    "history.runtime": "double",  # seconds; null for a run answered from Looker's cache
    "history.status": "text",
    "history.source": "text",
    "history.connection_name": "text",
    "history.real_dash_id": "text",
    "look.id": "bigint",
    "query.id": "bigint",
    "user.id": "bigint",
    "user.email": "text",
}

#: The log's own columns: the fields read, and the SQL of the run's query with why Looker gave
#: none where it refused.
COLUMNS: dict[str, str] = {**FIELDS, "sql": "text", "sql_refused": "text"}

#: Looker's run status -> the contract's outcome.
OUTCOMES = {
    "complete": "succeeded",
    "error": "failed",
    "killed": "failed",
    # Asked to be answered from Looker's cache only, and not in it: not answered.
    "cache_only_miss": "failed",
}


class HistoryChanged(RuntimeError):
    """System Activity answered without a field this version of the log reads."""

    def __init__(self, missing: list[str]):
        super().__init__(
            f"looker log version {VERSION}: System Activity history has no {', '.join(missing)}"
        )


def _query(after: int, limit: int) -> dict[str, Any]:
    return {
        "model": "system__activity",
        "view": "history",
        "fields": list(FIELDS),
        "filters": {"history.id": f">{after}"},
        "sorts": ["history.id"],
        "limit": str(limit),
        "query_timezone": "UTC",
    }


async def runs(api: LookerApi, after: int) -> AsyncIterator[dict[str, Any]]:
    """Every run with a history id above ``after``, in id order, as a row of :data:`COLUMNS`."""
    sql: dict[int, tuple[str | None, str | None]] = {}
    while True:
        page = await api.post("/queries/run/json", _query(after, api.page))
        for record in page:
            missing = [f for f in FIELDS if f not in record]
            if missing:
                raise HistoryChanged(missing)
            query_id = record["query.id"]
            if query_id not in sql:
                try:
                    sql[query_id] = (await api.get(f"/queries/{query_id}/run/sql"), None)
                except LookerRefused as refused:
                    sql[query_id] = (None, str(refused))
            yield {**record, "sql": sql[query_id][0], "sql_refused": sql[query_id][1]}
            after = record["history.id"]
        if len(page) < api.page:
            return


def statement(row: dict[str, Any], connection: dict, target_source_id: str) -> dict[str, Any]:
    """The statements contract's values (REQ-2452) of one run: the mapping of this log into the
    common view. ``connection`` is the Looker connection (DBConnection) it ran on, giving its
    database and dialect; ``target_source_id`` the registered source that connection reaches.
    Who ran it is the Looker user, by email, or by Looker id for a user with none; the content it
    came from is its dashboard, else its look. A column the log does not carry (db_user,
    default_schema, row_count) is NULL. ``statement_text`` is NULL only where Looker refused the
    query's SQL, whose reason the row's ``sql_refused`` keeps."""
    runtime = row["history.runtime"]
    content_type, content_id = None, None
    if row["history.real_dash_id"] is not None:
        content_type, content_id = "dashboard", str(row["history.real_dash_id"])
    elif row["look.id"] is not None:
        content_type, content_id = "look", str(row["look.id"])
    end_user = row["user.email"]
    if end_user is None and row["user.id"] is not None:
        end_user = str(row["user.id"])
    return {
        "statement_id": str(row["history.id"]),
        "target_source_id": target_source_id,
        "executed_at": datetime.fromisoformat(row["history.created_time"]).replace(tzinfo=UTC),
        "database_name": connection["database"],
        "default_schema": None,
        "dialect": connection["dialect_name"],
        "statement_text": row["sql"],
        "db_user": None,
        "end_user": end_user,
        "client_application": row["history.source"],
        "tool": NAME,
        "content_type": content_type,
        "content_id": content_id,
        "duration_ms": None if runtime is None else round(runtime * 1000),
        "row_count": None,
        "outcome": OUTCOMES[row["history.status"]],
        "origin": "external",
    }
