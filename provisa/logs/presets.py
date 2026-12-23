# Copyright (c) 2026 Kenneth Stott
# Canary: d1b389b8-518f-4a9c-a7f6-3f3a8e36cbec
#
# This source code is licensed under the Business Source License 1.1
"""The logs Provisa knows by name (REQ-2451). A preset states what is read -- a file format, or a
table of a registered source -- the kind of log it is, how its columns give the common views
(REQ-2452), and its own version, which what is read is checked against."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from provisa.core.table_log import LogKind


@dataclass(frozen=True)
class FilePreset:
    """A log kept in files, in one of ``formats``: the file name's own ending says which, as the
    server names them, unless the log names its format."""

    name: str
    version: str
    kind: LogKind
    #: The type of the source whose server writes it.
    source_type: str
    #: How often the log is looked at for new records, where its table says nothing else.
    every: timedelta
    #: (what a file name holds, the format): the first that is in the glob's last part.
    endings: tuple[tuple[str, str], ...]
    #: Per format, the common view's values by the format's columns; a value whose column the
    #: log's own format does not write (a log_line_prefix without the user) is left out.
    mappings: dict[str, dict[str, Any]]

    @property
    def formats(self) -> tuple[str, ...]:
        return tuple(self.mappings)

    def format_of(self, glob: str) -> str:
        last = os.path.basename(glob)
        found = next((fmt for ending, fmt in self.endings if ending in last), None)
        if found is None:
            raise ValueError(
                f"{glob} does not say which of its formats the {self.name} log is in "
                f"({', '.join(self.formats)}): name the format"
            )
        return found


@dataclass(frozen=True)
class SourcePreset:
    """A log a registered source keeps as a table of its own."""

    name: str
    version: str
    kind: LogKind
    #: The type of the source that holds it.
    source_type: str
    #: How often the log is looked at for new rows, where its table says nothing else.
    every: timedelta
    catalog: str
    schema: str
    table: str
    #: What identifies a row, and the column a read goes on from.
    key: tuple[str, ...]
    position: str
    #: How long after ``position`` a row may still arrive: each read starts this much before
    #: where the last one reached, and a row read again takes its own place by its key.
    late: timedelta
    #: The columns read, by the source's own names, as IR types.
    columns: dict[str, str]
    mapping: dict[str, Any]
    #: What the credential a log may have of its own may hold beside its login.
    credential_settings: tuple[str, ...] = ()

    @property
    def relation(self) -> str:
        return f"{self.catalog}.{self.schema}.{self.table}"


# PostgreSQL writes a statement into the message: by log_statement ("statement: ..."), by
# log_min_duration_statement ("duration: 1.2 ms  statement: ..."), and for one sent with
# parameters under the step that ran it ("execute <unnamed>: ...").
_PG_STATEMENT = r"^(?:duration: [\d.]+ ms  )?(?:statement|execute [^:\n]*): (.*)$"
_PG_DURATION = r"^duration: ([\d.]+) ms"


def _pg(**columns: str) -> dict[str, Any]:
    return {
        **columns,
        "statement_text": {"column": "message", "pattern": _PG_STATEMENT},
        "duration_ms": {"column": "message", "pattern": _PG_DURATION},
    }


POSTGRESQL = FilePreset(
    name="postgresql",
    version="1",
    kind="query",
    source_type="postgresql",
    every=timedelta(minutes=5),
    endings=(
        (".csv", "postgresql_csvlog"),
        (".json", "postgresql_jsonlog"),
        (".log", "postgresql_stderr"),
    ),
    mappings={
        "postgresql_csvlog": _pg(
            executed_at="log_time",
            database_name="database_name",
            db_user="user_name",
            client_application="application_name",
        ),
        "postgresql_jsonlog": _pg(
            executed_at="timestamp",
            database_name="dbname",
            db_user="user",
            client_application="application_name",
        ),
        "postgresql_stderr": _pg(
            executed_at="timestamp",
            database_name="database",
            db_user="user",
            client_application="application_name",
        ),
    },
)

_TEXT = (
    "QUERY_ID QUERY_TEXT DATABASE_NAME SCHEMA_NAME QUERY_TYPE USER_NAME ROLE_NAME WAREHOUSE_NAME "
    "WAREHOUSE_SIZE WAREHOUSE_TYPE QUERY_TAG EXECUTION_STATUS ERROR_CODE ERROR_MESSAGE "
    "RELEASE_VERSION ROLE_TYPE QUERY_HASH QUERY_PARAMETERIZED_HASH"
).split()
_NUMBER = (
    "SESSION_ID TOTAL_ELAPSED_TIME BYTES_SCANNED BYTES_WRITTEN ROWS_PRODUCED ROWS_INSERTED "
    "ROWS_UPDATED ROWS_DELETED PARTITIONS_SCANNED PARTITIONS_TOTAL COMPILATION_TIME "
    "EXECUTION_TIME QUEUED_PROVISIONING_TIME QUEUED_OVERLOAD_TIME TRANSACTION_BLOCKED_TIME"
).split()

SNOWFLAKE = SourcePreset(
    name="snowflake",
    version="1",
    kind="query",
    source_type="snowflake",
    # Each look resumes a warehouse, and a row takes up to 45 minutes to arrive.
    every=timedelta(hours=1),
    catalog="SNOWFLAKE",
    schema="ACCOUNT_USAGE",
    table="QUERY_HISTORY",
    key=("QUERY_ID",),
    position="END_TIME",
    # Snowflake: "Latency for the view may be up to 45 minutes."
    late=timedelta(minutes=45),
    columns={
        **dict.fromkeys(_TEXT, "text"),
        **dict.fromkeys(_NUMBER, "bigint"),
        "START_TIME": "timestamp",
        "END_TIME": "timestamp",
        "PERCENTAGE_SCANNED_FROM_CACHE": "double",
        "CREDITS_USED_CLOUD_SERVICES": "double",
        "IS_CLIENT_GENERATED_STATEMENT": "boolean",
    },
    mapping={
        "statement_id": "QUERY_ID",
        "executed_at": "START_TIME",
        "database_name": "DATABASE_NAME",
        "default_schema": "SCHEMA_NAME",
        "statement_text": "QUERY_TEXT",
        "query_tag": "QUERY_TAG",
        "db_user": "USER_NAME",
        "duration_ms": "TOTAL_ELAPSED_TIME",
        "row_count": "ROWS_PRODUCED",
        "outcome": "EXECUTION_STATUS",
    },
    credential_settings=("warehouse", "role"),
)

PRESETS: dict[str, FilePreset | SourcePreset] = {p.name: p for p in (POSTGRESQL, SNOWFLAKE)}


def held_presets(source_type: str) -> dict[str, FilePreset | SourcePreset]:
    """The logs a source of ``source_type`` may hold, one of each kind it keeps, by kind."""
    return {p.kind: p for p in PRESETS.values() if p.source_type == source_type}


def preset_catalog() -> list[dict[str, Any]]:
    """The presets a log may name, for a form: what each reads, and what it asks for."""
    return [
        {
            "name": p.name,
            "version": p.version,
            "kind": p.kind,
            "formats": list(p.formats) if isinstance(p, FilePreset) else [],
            "source_type": p.source_type,
            #: Read from files, on its own source or as a Logs source, or over its source alone.
            "files": isinstance(p, FilePreset),
            "credential": list(p.credential_settings) if isinstance(p, SourcePreset) else [],
        }
        for p in PRESETS.values()
    ]
