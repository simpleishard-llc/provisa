# Copyright (c) 2026 Kenneth Stott
# Canary: dccc389d-437c-4cec-8050-4ac89efdcc9d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Traces sources' spans from the writer's Parquet into each source's own Iceberg tables
(REQ-2494), by the lane Provisa's own traces take (REQ-1425, scheduler.jobs._compact_signal): the
same object listing by date, the same epoch conversion, the same inlined INSERTs through the
engine terminal.

The traces sources' otlp2parquet writes under :data:`provisa.traces.OBJECT_PREFIX`. Each row
carries its source's key in its resource attributes (:data:`provisa.traces.SOURCE_ATTRIBUTE`, set
by the collector), and is written only into that source's schema of the telemetry catalog
(:func:`provisa.traces.iceberg_schema`):

* ``spans``: every column the writer writes but the events and links, keyed by trace and span id;
* ``span_events`` and ``span_links``: one row per event and per link of a span;
* ``db_statements``, ``db_statement_objects``, ``db_statement_joins``: each database client span as
  a statement (``provisa.traces.statements``).

Rows of a source that is no longer registered are not written: their objects are deleted with the
rest, and the count is said.
"""

# Requirements: REQ-2494
from __future__ import annotations

import io
import json
import logging
from collections.abc import Mapping
from dataclasses import asdict, fields
from datetime import UTC, datetime
from typing import Any

import pyarrow as pa

from provisa.core.trino_system_catalogs import OTEL_CATALOG
from provisa.federation.execution_auth import catalog_read_auth, run_as_system_sync
from provisa.traces import (
    DB_STATEMENT_JOINS,
    DB_STATEMENT_OBJECTS,
    DB_STATEMENTS,
    OBJECT_PREFIX,
    SOURCE_ATTRIBUTE,
    SPAN_EVENTS,
    SPAN_LINKS,
    SPANS,
    iceberg_schema,
)
from provisa.traces.statements import Statement, StatementJoin, StatementObject, extract

logger = logging.getLogger(__name__)

#: The writer's columns that become tables of their own.
_NESTED = ("events_json", "links_json")

_TS = pa.timestamp("us")

#: The column every table of a traces source carries: the writer object its row was read from.
#: A run deletes a chunk's rows by it before writing them, so a run that failed part way and is
#: taken again writes each row once.
OBJECT = "_object"

EVENTS_SCHEMA = pa.schema(
    [
        (OBJECT, pa.string()),
        ("trace_id", pa.string()),
        ("span_id", pa.string()),
        ("event_index", pa.int32()),
        ("timestamp", _TS),
        ("name", pa.string()),
        ("attributes", pa.string()),
    ]
)
LINKS_SCHEMA = pa.schema(
    [
        (OBJECT, pa.string()),
        ("trace_id", pa.string()),
        ("span_id", pa.string()),
        ("link_index", pa.int32()),
        ("linked_trace_id", pa.string()),
        ("linked_span_id", pa.string()),
        ("linked_trace_state", pa.string()),
        ("attributes", pa.string()),
    ]
)
#: The statement columns that are not text.
_STATEMENT_TYPES: dict[str, pa.DataType] = {
    "executed_at": _TS,
    "duration_ms": pa.float64(),
}


def _dataclass_schema(cls: type, *leading: str) -> pa.Schema:
    return pa.schema(
        [(name, pa.string()) for name in (OBJECT, *leading)]
        + [
            (f.name, _STATEMENT_TYPES[f.name] if f.name in _STATEMENT_TYPES else pa.string())
            for f in fields(cls)
        ]
    )


STATEMENTS_SCHEMA = _dataclass_schema(Statement)
#: The objects and joins of a statement carry its trace beside its span id: the table's key.
OBJECTS_SCHEMA = _dataclass_schema(StatementObject, "trace_id")
JOINS_SCHEMA = _dataclass_schema(StatementJoin, "trace_id")


def source_of(row: dict[str, Any]) -> str:
    """The key of the traces source a writer row is of. The collector sets it on every span; a
    row without it was not written by a traces source's pipeline and is refused."""
    raw = row["resource_attributes"]
    attrs = json.loads(raw) if raw else {}
    key = attrs.get(SOURCE_ATTRIBUTE)
    if not isinstance(key, str) or not key:
        raise ValueError(
            f"span {row['span_id']} of trace {row['trace_id']} carries no {SOURCE_ATTRIBUTE}: "
            "it was not written by a traces source's collector pipeline"
        )
    return key


def split_by_source(table: pa.Table) -> dict[str, pa.Table]:
    """The writer's rows grouped by the traces source each is of."""
    import pyarrow.compute as pc

    keyed = table.select(["resource_attributes", "span_id", "trace_id"]).to_pylist()
    keys = [source_of(r) for r in keyed]
    column = pa.array(keys, type=pa.string())
    out: dict[str, pa.Table] = {}
    for key in dict.fromkeys(keys):
        mask = pc.call_function("equal", [column, pa.scalar(key, type=pa.string())])
        out[key] = table.filter(mask)
    return out


def _nanos_to_ts(nanos: int) -> datetime:
    return datetime.fromtimestamp(nanos / 1_000_000_000, tz=UTC).replace(tzinfo=None)


def _events(rows: list[dict[str, Any]]) -> pa.Table:
    out: list[dict[str, Any]] = []
    for row in rows:
        raw = row["events_json"]
        if not raw:
            continue
        for i, event in enumerate(json.loads(raw)):
            out.append(
                {
                    OBJECT: row[OBJECT],
                    "trace_id": row["trace_id"],
                    "span_id": row["span_id"],
                    "event_index": i,
                    "timestamp": _nanos_to_ts(event["time_unix_nano"]),
                    "name": event["name"],
                    "attributes": json.dumps(event["attributes"], sort_keys=True),
                }
            )
    return pa.Table.from_pylist(out, schema=EVENTS_SCHEMA)


def _links(rows: list[dict[str, Any]]) -> pa.Table:
    out: list[dict[str, Any]] = []
    for row in rows:
        raw = row["links_json"]
        if not raw:
            continue
        for i, link in enumerate(json.loads(raw)):
            out.append(
                {
                    OBJECT: row[OBJECT],
                    "trace_id": row["trace_id"],
                    "span_id": row["span_id"],
                    "link_index": i,
                    "linked_trace_id": link["trace_id"],
                    "linked_span_id": link["span_id"],
                    "linked_trace_state": link["trace_state"],
                    "attributes": json.dumps(link["attributes"], sort_keys=True),
                }
            )
    return pa.Table.from_pylist(out, schema=LINKS_SCHEMA)


def source_tables(written: pa.Table, key: bytes) -> dict[str, pa.Table]:
    """One source's writer rows as its tables, by name. ``written`` carries :data:`OBJECT`, the
    object each row was read from; ``key`` keys the hash of a statement that cannot be parsed
    (``provisa.traces.statements``)."""
    from provisa.scheduler.jobs import _instants_from_epoch_ints

    spans = _instants_from_epoch_ints("traces", written)
    rows = spans.to_pylist()
    statements: list[dict[str, Any]] = []
    objects: list[dict[str, Any]] = []
    joins: list[dict[str, Any]] = []
    for row in rows:
        found = extract(row, key)
        if found is None:
            continue
        kept = {OBJECT: row[OBJECT]}
        statements.append({**kept, **asdict(found.statement)})
        keyed = {**kept, "trace_id": row["trace_id"]}
        objects.extend({**keyed, **asdict(o)} for o in found.objects)
        joins.extend({**keyed, **asdict(j)} for j in found.joins)
    present = [c for c in _NESTED if c in spans.column_names]
    return {
        SPANS: spans.drop_columns(present),
        SPAN_EVENTS: _events(rows),
        SPAN_LINKS: _links(rows),
        DB_STATEMENTS: pa.Table.from_pylist(statements, schema=STATEMENTS_SCHEMA),
        DB_STATEMENT_OBJECTS: pa.Table.from_pylist(objects, schema=OBJECTS_SCHEMA),
        DB_STATEMENT_JOINS: pa.Table.from_pylist(joins, schema=JOINS_SCHEMA),
    }


def qualified(schema: str, table: str) -> str:
    """A traces source's table named in full in the telemetry catalog."""
    return f'{OTEL_CATALOG}."{schema}"."{table}"'


def _engine_value(value: Any) -> Any:
    """``value`` as its INSERT placeholder (``CAST(? AS <type>)``) takes it. An instant is its
    text with a space between date and time: the literal of a datetime is ISO text with a ``T``,
    which Trino's CAST to TIMESTAMP refuses ("Value cannot be cast to timestamp")."""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    return value


def write_table(engine, schema: str, name: str, table: pa.Table, day: datetime) -> None:
    """Create the source's table when it is new, delete the rows it holds of the objects
    ``table`` was read from (a run taken again after it failed part way), and INSERT ``table``'s
    rows, partitioned by ``day`` (the date of the objects), through the engine terminal."""
    from provisa.compiler.sql_literals import sql_literal
    from provisa.scheduler.jobs import (
        _PA_TO_PHYSICAL,
        _PHYSICAL_CAST,
        _cast_table_to_physical_schema,
        _resolve_batch_size,
        insert_rows_into,
    )

    if table.num_rows == 0:
        return
    target = qualified(schema, name)
    run_as_system_sync(
        engine,
        engine.authored(f'CREATE SCHEMA IF NOT EXISTS {OTEL_CATALOG}."{schema}"'),
        "scheduled job",
    )
    col_defs = []
    for field in table.schema:
        if field.type not in _PA_TO_PHYSICAL:
            raise ValueError(f"unmapped Arrow type for column {name}.{field.name}: {field.type}")
        col_defs.append(f'"{field.name}" {_PA_TO_PHYSICAL[field.type]}')
    col_defs.append('"_date" DATE')
    run_as_system_sync(
        engine,
        engine.authored(
            f"CREATE TABLE IF NOT EXISTS {target} ({', '.join(col_defs)}) "
            "WITH (partitioning = ARRAY['_date'], format = 'PARQUET')"
        ),
        "scheduled job",
    )
    objects = sorted(set(table.column(OBJECT).to_pylist()))
    listed = ", ".join(sql_literal(o, engine.dialect) for o in objects)
    run_as_system_sync(
        engine,
        engine.authored(f'DELETE FROM {target} WHERE "{OBJECT}" IN ({listed})'),
        "scheduled job",
    )
    shown = engine.execute_engine_sync(
        engine.authored(f"SHOW COLUMNS FROM {target}"),
        authorization=catalog_read_auth("scheduled job"),
    )
    engine_cols = {row[0].lower(): row[1].lower() for row in shown.rows}
    table = _cast_table_to_physical_schema(target, table, engine_cols)
    columns = [c for c in table.column_names if c.lower() in engine_cols]
    col_names = [f'"{c}"' for c in columns] + ['"_date"']
    placeholders = [f"CAST(? AS {_PHYSICAL_CAST[engine_cols[c.lower()]]})" for c in columns] + [
        "CAST(? AS DATE)"
    ]
    day_text = day.strftime("%Y-%m-%d")
    rows = [tuple(_engine_value(r[c]) for c in columns) + (day_text,) for r in table.to_pylist()]
    insert_rows_into(engine, target, rows, col_names, placeholders, _resolve_batch_size("traces"))


def _object_keys(s3, bucket: str) -> dict[datetime, list[str]]:
    """The writer's trace objects, by the date their key carries."""
    from provisa.scheduler.jobs import _key_date

    by_date: dict[datetime, list[str]] = {}
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=f"{OBJECT_PREFIX}traces/"):
        # S3 leaves Contents out of a page that lists nothing.
        if "Contents" not in page:
            continue
        for obj in page["Contents"]:
            object_key = obj["Key"]
            day = _key_date(object_key)
            if not object_key.endswith(".parquet") or day is None:
                continue
            by_date.setdefault(day, []).append(object_key)
    return by_date


def _read(s3, bucket: str, keys: list[str]) -> pa.Table:
    """The objects' rows, each carrying the key of its object (:data:`OBJECT`)."""
    import pyarrow.parquet as pq

    parts = []
    for key in keys:
        part = pq.read_table(io.BytesIO(s3.get_object(Bucket=bucket, Key=key)["Body"].read()))
        parts.append(part.append_column(OBJECT, pa.array([key] * part.num_rows, pa.string())))
    return pa.concat_tables(parts, promote_options="default")


def _write_chunk(
    engine, combined: pa.Table, day: datetime, keys: Mapping[str, bytes], written: dict[str, int]
) -> None:
    unregistered = 0
    for source, rows in split_by_source(combined).items():
        if source not in keys:
            unregistered += rows.num_rows
            continue
        org_id, source_id = source.split("/", 1)
        schema = iceberg_schema(org_id, source_id)
        for name, table in source_tables(rows, keys[source]).items():
            write_table(engine, schema, name, table, day)
        written[source] = written.get(source, 0) + rows.num_rows
    if unregistered:
        logger.info(
            "compact traces sources: %d spans of sources no longer registered not written",
            unregistered,
        )


def compact_objects(
    s3, bucket: str, engine, keys: Mapping[str, bytes], max_files: int, file_chunk: int
) -> dict[str, int]:
    """Write the traces sources' objects into their tables and delete the objects; the rows
    written, by source key. ``keys`` holds each registered traces source's key
    (``provisa.traces.source_key``) and the key that hashes its unparsable statements. At most
    ``max_files`` objects are taken, oldest date first, ``file_chunk`` at a time; the rest wait
    for the next run.

    A chunk that cannot be written (an object no traces pipeline wrote, a table the engine
    refuses) is said in an ERROR naming its objects, and its objects are kept for a later run;
    the other chunks carry on. Its rows already written are deleted and written again then
    (:func:`write_table`), so none is written twice."""
    by_date = _object_keys(s3, bucket)
    written: dict[str, int] = {}
    budget = max_files
    for day in sorted(by_date):
        if budget <= 0:
            break
        taken = by_date[day][:budget]
        budget -= len(taken)
        for start in range(0, len(taken), file_chunk):
            chunk = taken[start : start + file_chunk]
            try:
                _write_chunk(engine, _read(s3, bucket, chunk), day, keys, written)
            except Exception:
                logger.exception(
                    "compact traces sources: objects %s not written; kept for a later run",
                    ", ".join(chunk),
                )
                continue
            deleted = s3.delete_objects(
                Bucket=bucket, Delete={"Objects": [{"Key": k} for k in chunk]}
            )
            # S3 leaves Errors out of a reply in which every object was deleted.
            if "Errors" in deleted:
                for err in deleted["Errors"]:
                    logger.warning(
                        "compact traces sources: delete failed key=%s code=%s",
                        err["Key"],
                        err["Code"],
                    )
    return written
