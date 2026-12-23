# Copyright (c) 2026 Kenneth Stott
# Canary: f5ebe1f6-1a82-4cb8-bed5-1d0937c232c2
#
# This source code is licensed under the Business Source License 1.1
"""What a table that holds a log says of itself (REQ-2451): the kind of log it is, the registered
source whose activity it records, and which of its columns give each value of the common views
(REQ-2452). Properties of the table: a table of a Logs source has them from its log, and any
other registered table may carry its own.

A registered source holds its own log as one more of its tables (``logs.held``), registered under
a schema of its own, :data:`HELD_SCHEMA`: :func:`held_kind` tells it from the source's others."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

#: ``query``: statements run. ``usage``: content viewed. ``access``: a source reached directly.
LogKind = Literal["query", "usage", "access"]

#: What a log of kind query may give of a statement, as the common table names it (REQ-2452).
#: ``query_tag`` is the tag a tool put on the statement, which its identity is read from.
STATEMENT_VALUES: frozenset[str] = frozenset(
    {
        "statement_id",
        "executed_at",
        "database_name",
        "default_schema",
        "statement_text",
        "query_tag",
        "db_user",
        "end_user",
        "client_application",
        "tool",
        "content_type",
        "content_id",
        "duration_ms",
        "row_count",
        "outcome",
    }
)
#: The schema the tables of a source's own logs are registered under: no schema of the source.
HELD_SCHEMA = "provisa_logs"

#: Without these a row is no statement.
STATEMENT_REQUIRED: tuple[str, ...] = ("executed_at", "statement_text")


class ColumnPart(BaseModel):
    """A value that is part of a column's text: the pattern's first group, and no value where the
    pattern does not match."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    column: str
    pattern: str

    @field_validator("pattern")
    @classmethod
    def _one_group(cls, v: str) -> str:
        try:
            groups = re.compile(v, re.DOTALL).groups
        except re.error as exc:
            raise ValueError(f"pattern {v!r}: {exc}") from exc
        if groups != 1:
            raise ValueError(f"pattern {v!r} has {groups} groups; its one group is the value")
        return v


class TableLog(BaseModel):
    """The log a table holds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: LogKind
    #: The id of the registered source whose activity the log records.
    describes: str | None = None
    #: A value of the common view -> the column that gives it, or the part of one.
    mapping: dict[str, str | ColumnPart] = {}

    @model_validator(mode="after")
    def _a_query_log(self) -> TableLog:
        if self.kind != "query":
            return self
        if not self.describes:
            raise ValueError(
                "a query log names the registered source it describes: the tables in its "
                "statements are that source's"
            )
        unknown = sorted(set(self.mapping) - STATEMENT_VALUES)
        if unknown:
            raise ValueError(
                f"a statement has no {', '.join(unknown)}; a query log maps "
                f"{', '.join(sorted(STATEMENT_VALUES))}"
            )
        missing = [name for name in STATEMENT_REQUIRED if name not in self.mapping]
        if missing:
            raise ValueError(f"a query log maps {' and '.join(missing)} to its columns")
        return self

    def columns(self) -> set[str]:
        """The table's columns the mapping reads."""
        return {c if isinstance(c, str) else c.column for c in self.mapping.values()}

    def values(self, row: dict[str, Any]) -> dict[str, Any]:
        """What the log gives of ``row``, a row of the table by column name, untyped: None for a
        value the row does not carry."""
        out: dict[str, Any] = {}
        for name, given in self.mapping.items():
            if isinstance(given, str):
                out[name] = row[given]
                continue
            text = row[given.column]
            found = re.search(given.pattern, text, re.DOTALL) if text is not None else None
            out[name] = None if found is None else found.group(1)
        return out


def held_kind(table: Any) -> LogKind | None:
    """The kind of the log its source holds that ``table`` is, or None for every other table.
    ``table`` is a registered table, as a model or as its registry row."""
    row = isinstance(table, dict)
    if (table["schema_name"] if row else getattr(table, "schema_name", None)) != HELD_SCHEMA:
        return None
    log = table["log"] if row else table.log
    if log is None:
        return None
    return log["kind"] if isinstance(log, dict) else log.kind


def problem(log: TableLog, columns: list[str]) -> str | None:
    """Why ``log`` cannot be of a table with ``columns``, or None."""
    absent = sorted(log.columns() - set(columns))
    return (
        f"the log mapping names columns the table has not: {', '.join(absent)}" if absent else None
    )
