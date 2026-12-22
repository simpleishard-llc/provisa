# Copyright (c) 2026 Kenneth Stott
# Canary: 7a949f33-1a20-44dd-af83-1ef388570c32
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The source types the federation engine reaches that have no package of their own: its
connectors' types, and the derived source's relations it computes (REQ-2251)."""

# Requirements: REQ-2251, REQ-1946, REQ-1954, REQ-2069, REQ-2281
from __future__ import annotations

from typing import Any

from provisa.core.registration_tags import PROSE_TAG, SuppliedTags, on_columns
from provisa.core.source_type_descriptor import SourceDescriptor
from provisa.federation import servicenow
from provisa.federation.jira import supplied_tags as jira_supplied_tags
from provisa.federation.salesforce import prose_fields


def _salesforce_tags(table: Any, manifest: Any) -> SuppliedTags:  # a Table; no code: None
    """Salesforce's ``supplied_tags`` hook (REQ-1375, REQ-1946): the prose fields of the sObject
    being registered, under the names its columns are served by. It stands here, not in
    ``salesforce``: the models the compiler imports reach that module, and a tag's assignment
    reaches the API."""
    prose = prose_fields(table.table_name)
    return on_columns(table, PROSE_TAG, [c.name for c in table.columns if c.name.lower() in prose])


def _servicenow_tags(table: Any, manifest: Any) -> SuppliedTags:  # no code: manifest is None
    """A ServiceNow table's prose columns are natural language (REQ-1954, REQ-2282)."""
    return on_columns(table, PROSE_TAG, servicenow.prose_columns(table))


def _derived_tags(table: Any, manifest: Any) -> SuppliedTags:  # no code: manifest is None
    """REQ-2281 (amended 2026-12-21, ENTITY MACHINERY IS TECHNICAL): an entity view's columns are
    technical (``entities.served.supplied_tags``). Imported when a table is registered, so loading
    the descriptors imports no entity module."""
    from provisa.entities.served import supplied_tags

    return supplied_tags(table, manifest)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "firebird", None, adapter_fetch=True, materialize_only=True, path_columns="extracted"
    ),
    SourceDescriptor("motherduck", None, materialize_only=True, path_columns="extracted"),
    SourceDescriptor(
        "redshift",
        "redshift",
        sqlalchemy_driver="redshift+psycopg2",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
    ),
    SourceDescriptor(
        "delta_lake",
        None,
        lake=True,
        time_travel=True,
        engine_only=True,
        scanned_in_place=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:SourceRowLoader.load_keys",
    ),
    SourceDescriptor(
        "iceberg",
        None,
        lake=True,
        time_travel=True,
        engine_only=True,
        scanned_in_place=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:SourceRowLoader.load_keys",
    ),
    SourceDescriptor(
        "hive_s3",
        None,
        lake=True,
        engine_only=True,
        adapter="provisa.hive.source",
        materialize_only=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_hive_s3_keyed_loader",
    ),
    SourceDescriptor(
        "sharepoint",
        "postgres",
        materialize_only=True,
        pgwire_replica=True,
        row_fetch_by_keys="provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        pgwire_server_written=True,
    ),
    SourceDescriptor(
        "salesforce",
        "postgres",
        materialize_only=True,
        pgwire_replica=True,
        row_fetch_by_keys="provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        pgwire_server_written=True,
        supplied_tags=_salesforce_tags,
    ),
    SourceDescriptor(
        "servicenow",
        None,
        materialize_only=True,
        pgwire_replica=True,
        row_fetch_by_keys="provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        pgwire_server_written=True,
        pgwire_server_returns_rows=True,
        supplied_tags=_servicenow_tags,
    ),
    SourceDescriptor(
        "jira",
        None,
        materialize_only=True,
        pgwire_replica=True,
        path_columns="resolved",
        row_fetch_by_keys="provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        pgwire_server_written=True,
        pgwire_server_returns_rows=True,
        takes_arguments=True,
        supplied_tags=jira_supplied_tags,
    ),
    SourceDescriptor(
        "cloudops",
        None,
        materialize_only=True,
        pgwire_replica=True,
        row_fetch_by_keys="provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
    ),
    SourceDescriptor(
        "splunk",
        None,
        materialize_only=True,
        pgwire_replica=True,
        row_fetch_by_keys="provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
    ),
    SourceDescriptor("airport", None, adapter_fetch=True, materialize_only=True),
    # REQ-1328: the derived source's relations (views, entities, facts, metric views) are computed
    # by the federation engine from the relations their definitions read. No connector, driver or
    # dialect of its own: nothing reaches it but the engine.
    SourceDescriptor(
        "derived", None, seeded=True, computed_by_engine=True, supplied_tags=_derived_tags
    ),
)
