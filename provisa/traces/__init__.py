# Copyright (c) 2026 Kenneth Stott
# Canary: c7e1c684-fcf9-4958-b1f8-a3bb716db7b7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Traces source (REQ-2494): OpenTelemetry spans a customer's services push over OTLP, written by
the same collector, otlp2parquet and Iceberg lane Provisa's own traces use (REQ-1425), into the
source's own Iceberg tables and read there in place.

The lane is kept apart from Provisa's own at every step:

* the collector gives each traces source a receiver of its own (gRPC and HTTP), admitting only
  that source's token and feeding only a traces pipeline of its own (``collector``);
* after the source's push options, the collector overwrites :data:`SOURCE_ATTRIBUTE` on every
  span's resource with the source's key, so a client cannot write into another source;
* the writer is a second otlp2parquet, writing under :data:`OBJECT_PREFIX`, which the internal
  compaction (``scheduler.jobs._compact_signal``, listing ``traces/``) never lists;
* compaction (``compact``) writes a source's rows into the Iceberg schema of that source alone
  (:func:`iceberg_schema`), never ``otel.signals``.
"""

# Requirements: REQ-2494
from __future__ import annotations

import hashlib
import re

#: The source type's name, as a source row records it.
SOURCE_TYPE = "traces"

#: The resource attribute the collector sets on every span of a traces source to the source's
#: key (:func:`source_key`), after the source's own push options, so no client value survives.
SOURCE_ATTRIBUTE = "provisa.traces_source"

#: Where the traces sources' writer puts its objects in the telemetry bucket: outside
#: ``traces/``, the prefix the internal compaction lists and empties.
OBJECT_PREFIX = "trace-sources/"

#: The tables of a traces source, in its own Iceberg schema.
SPANS = "spans"
SPAN_EVENTS = "span_events"
SPAN_LINKS = "span_links"
#: Each database client span as a statement, and the objects, joins it names (REQ-2452 shape).
DB_STATEMENTS = "db_statements"
DB_STATEMENT_OBJECTS = "db_statement_objects"
DB_STATEMENT_JOINS = "db_statement_joins"
TABLES: tuple[str, ...] = (
    SPANS,
    SPAN_EVENTS,
    SPAN_LINKS,
    DB_STATEMENTS,
    DB_STATEMENT_OBJECTS,
    DB_STATEMENT_JOINS,
)

_UNSAFE = re.compile(r"[^a-z0-9]+")


def source_key(org_id: str, source_id: str) -> str:
    """The key of one traces source across organisations: ``<org>/<source>``."""
    if not org_id or not source_id:
        raise ValueError("a traces source is keyed by its organisation and its id")
    return f"{org_id}/{source_id}"


def _ident(org_id: str, source_id: str) -> str:
    """The source's id made an identifier, with a digest of its key: two keys whose ids differ
    only in punctuation, or that split one text differently between organisation and source,
    never meet."""
    key = source_key(org_id, source_id)
    digest = hashlib.sha256(key.encode()).hexdigest()[:12]
    return f"{_UNSAFE.sub('_', source_id.lower()).strip('_')}_{digest}"


def iceberg_schema(org_id: str, source_id: str) -> str:
    """The Iceberg schema that holds one traces source's tables, in the telemetry catalog.

    The organisation is part of its key: two organisations may each have a source of one id."""
    return "traces_" + _ident(org_id, source_id)  # naming-ok: internal Iceberg schema


def component_suffix(org_id: str, source_id: str) -> str:
    """The suffix of the source's collector components (``otlp/<suffix>``)."""
    return _ident(org_id, source_id)
