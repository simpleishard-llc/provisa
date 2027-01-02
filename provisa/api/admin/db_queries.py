# Copyright (c) 2026 Kenneth Stott
# Canary: 2b9e4f1a-7c3d-4a8b-9e0f-5d1c6a2b7e3f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Shared asyncpg query helpers for schema rebuild."""

# Requirements: REQ-155, REQ-194, REQ-351, REQ-393, REQ-399

from __future__ import annotations

import functools
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.core.database import Connection


def _as_list(v: Any) -> list:
    """A JSON list column. On PostgreSQL the jsonb codec deserializes it to a list; on a SQLite
    control plane (no codec) a raw-SQL read returns the JSON as TEXT, so decode a string here —
    ``list("[...]")`` would otherwise explode it into characters. Null → empty list."""
    if isinstance(v, str):
        return json.loads(v) if v else []
    return list(v or [])


def _as_dict(v: Any) -> dict:
    """A JSON object column — same PostgreSQL-codec-vs-SQLite-TEXT split as ``_as_list``. Null (no
    live-delivery config) → empty dict."""
    if isinstance(v, str):
        return json.loads(v) if v else {}
    return dict(v or {})


@functools.lru_cache(maxsize=1)
def _outside_sql_catalog() -> str:
    """The rows of ``registered_tables`` that are not a SQL catalog's views (REQ-2190)."""
    from provisa.security.rights import META_DOMAIN_ID, SQL_CATALOG_TABLES

    names = ", ".join(sorted(f"'{name}'" for _, name in SQL_CATALOG_TABLES))
    return f"NOT (domain_id = '{META_DOMAIN_ID}' AND table_name IN ({names}))"


#: REQ-204, REQ-247: the approval flag of a registered table's source.
HOOKED_SOURCE = (
    "(SELECT hs.approval_hook FROM sources hs WHERE hs.id = registered_tables.source_id)"
)
#: REQ-1921: a row of ``registered_tables`` that is withdrawn: itself, or through its source.
WITHDRAWN_SOURCE = "source_id IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)"
WITHDRAWN_TABLE = f"(withdrawn OR {WITHDRAWN_SOURCE})"

#: REQ-2248: a relationship ``r`` that is served: neither it nor a table it joins is retired.
#: REQ-1921: nor withdrawn -- a relationship is withdrawn while either end (or its junction) is,
#: derived here and stored nowhere.
_TRAVERSABLE = (
    "NOT r.retired AND NOT EXISTS (SELECT 1 FROM registered_tables x WHERE "
    "(x.retired OR x.withdrawn OR x.source_id IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)) "
    "AND x.id IN (r.source_table_id, r.target_table_id, r.via_table_id))"
)


#: REQ-1921: a relationship ``r`` withdrawn and nothing more: neither it nor an end is retired,
#: and an end (or its junction) is withdrawn, itself or through its source.
_WITHDRAWN_EDGE = (
    "NOT r.retired AND NOT EXISTS (SELECT 1 FROM registered_tables x WHERE x.retired "
    "AND x.id IN (r.source_table_id, r.target_table_id, r.via_table_id)) "
    "AND EXISTS (SELECT 1 FROM registered_tables x WHERE "
    "(x.withdrawn OR x.source_id IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)) "
    "AND x.id IN (r.source_table_id, r.target_table_id, r.via_table_id))"
)


#: REQ-1387: a column of ``table_columns`` found missing at its remote GraphQL or gRPC source. Such
#: a source is read a whole table at a time, so its read leaves the column out and a statement
#: reading the column is refused, where it would otherwise be answered with nulls. Any other
#: source answers for the column itself when it is read.
_MISSING_AT_REMOTE = (
    "EXISTS (SELECT 1 FROM source_losses l "
    "JOIN registered_tables lt ON lt.id = l.table_id JOIN sources ls ON ls.id = lt.source_id "
    "WHERE l.table_id = table_columns.table_id AND l.column_name = table_columns.column_name "
    "AND ls.type IN ('graphql_remote', 'grpc_remote'))"
)


async def _retired_columns(conn: "Connection") -> set[tuple[int, str]]:
    """REQ-2248: the retired columns, as (table id, column name)."""
    rows = await conn.fetch("SELECT table_id, column_name FROM table_columns WHERE retired")
    return {(r["table_id"], r["column_name"]) for r in rows}


def _joined_columns(rel: dict) -> set[tuple[int, str]]:
    """The columns relationship ``rel`` joins on, as (table id, column name): each end's key
    (several columns for a composite key) and, through a junction, the junction's keys and its
    type column."""
    from provisa.compiler.sql_types import key_list

    ends = [
        (rel["source_table_id"], rel["source_column"]),
        (rel["target_table_id"], rel["target_column"]),
        (rel["via_table_id"], rel["via_source_column"]),
        (rel["via_table_id"], rel["via_target_column"]),
        (rel["via_table_id"], rel["via_type_column"]),
    ]
    return {
        (table_id, column)
        for table_id, declared in ends
        if table_id is not None and declared
        for column in key_list(declared)
    }


async def fetch_tables(  # REQ-155, REQ-393, REQ-399
    conn: "Connection", *, withdrawn: bool = False, catalog: bool = True
) -> list[dict]:
    """Fetch registered tables with columns — the data plane's: those in service. ``withdrawn``
    True fetches the withdrawn ones instead (REQ-1921: the table, or its source, taken out of
    production, as at a region move's waypoint), which serve no role and keep no replica:
    fetched only for their steward's preview. ``catalog`` False leaves out a SQL catalog's
    views, for a reader of the tables that hold data."""
    # REQ-2248: a retired table is in no schema, withdrawn or not, and serves nothing.
    state = WITHDRAWN_TABLE if withdrawn else f"NOT {WITHDRAWN_TABLE}"
    served = (
        f"{state} AND NOT retired"
        if catalog
        else f"{state} AND NOT retired AND {_outside_sql_catalog()}"
    )
    rows = await conn.fetch(
        "SELECT id, source_id, domain_id, schema_name, table_name, "
        "alias, description, unique_constraints, computed_columns, l1_cluster, l2_cluster, l3_cluster, "
        "enable_aggregates, enable_group_by, view_sql, dq_contract, profiler_source_id, "  # REQ-1443/1934
        "live, push_debounce_quiet, push_debounce_max_delay, cache_ttl, "  # REQ-1733, REQ-1730
        "row_materialize, role_ttl, replicate, load_protected, region, "  # REQ-1865/1907/826/1141/1921
        "log, "  # REQ-2451: the log it holds, NULL = none of its own
        "generated_kind, "  # REQ-1443: what Provisa generated it as, NULL = it did not
        "root_fields, "  # REQ-194, REQ-627: the custom root fields a Hasura import kept
        f"{WITHDRAWN_TABLE} AS withdrawn, "  # REQ-1921: the table's or its source's
        f"{WITHDRAWN_SOURCE} AS source_withdrawn, "  # REQ-1921: its source's alone
        "off_peak_window, off_peak_tz, "  # REQ-1141: when a load-protected table is refreshed
        "file_glob, source_file_column, delta, table_format, "  # REQ-788/874/1981
        "change_signal, watermark_column, probe_type, freshness_command, "  # REQ-929/924/982: the table's own
        "pagination, "  # REQ-318
        "arguments, "  # REQ-2061: the arguments the table fixes
        "landing_filter, "  # REQ-2062: what of the table its replica holds
        "approval_hook, "  # REQ-204, REQ-247: whether the approval hook is asked for it
        "mdm_mapping, "  # REQ-2281: whether entity builds read it as an MDM's crosswalk
        f"{HOOKED_SOURCE} AS source_approval_hook, "  # ... and for its source's every table
        "read_wait, "  # REQ-2224: what a read does with nothing landed
        "freshness_gate, "  # REQ-860: its own freshness guarantee, NULL = its source's
        "query_template, "  # REQ-1668/1683/1980: the query a query-API or pipeline table runs
        # REQ-2109: what a bitemporal table maps, and the refresh interval and allowed lateness
        # of the version log of one updated in place (bitemporal_capture).
        "business_key, valid_time, recorded_time, mv_refresh_interval, mv_allowed_lateness "
        f"FROM registered_tables WHERE {served} ORDER BY id"
    )
    from provisa.core.repositories import write_grant as write_grant_repo

    grants = write_grant_repo.grouped(await conn.fetch(write_grant_repo.BY_TABLE_SQL))
    # Every table's columns in one read, each table's in registration order: a rebuild reads
    # every table, and a query per table was one for each (REQ-1882). registered_tables is read in
    # a WITH clause, which PostgreSQL analyzes (and locks) before the FROM clause, so the statement
    # locks the two in schema.sql's order: its ALTER TABLE blocks take registered_tables, then
    # table_columns, in one transaction. Read in a subquery of the WHERE clause, registered_tables
    # was locked second, the read held table_columns while it waited for it, and a run of
    # schema.sql on the same org schema deadlocked with it.
    columns_of: dict[int, list] = {}
    for r in await conn.fetch(
        f"WITH served AS (SELECT id FROM registered_tables WHERE {served}) "
        "SELECT table_id, column_name, data_type, visible_to, masks, "
        "alias, description, path, is_primary_key, not_null, object_fields, native_filter_type, "
        "native_filter_required, required_by_steward, "  # REQ-1986
        "epoch_unit, fake, fake_stable, fake_stable_version, synthetic_rule, "  # REQ-1908, REQ-1494
        "fake_why, "  # REQ-2094
        "array_depth, element_type, native_type, native_platform, "  # REQ-1965
        "listed_type, listed_by, "  # REQ-2320
        "subtype, "  # REQ-2171
        "scope, "  # REQ-1959: who is served the column is decided from it (rights.column_served)
        "gql_selection, "  # REQ-308: how a remote GraphQL column is read, when not by its name
        "embedding, embedding_model, "  # REQ-421, REQ-423: what a similarity search governs
        f"{_MISSING_AT_REMOTE} AS missing_at_source "  # REQ-1387
        # REQ-2248: a retired column is absent from its table.
        "FROM table_columns WHERE table_id IN (SELECT id FROM served) AND NOT retired "
        "ORDER BY table_id, id"
    ):
        columns_of.setdefault(r["table_id"], []).append(r)
    tables = []
    for row in rows:
        table = dict(row)
        col_rows = columns_of.get(row["id"], [])
        table["write_grants"] = grants.get(row["id"], [])  # REQ-2074
        table["unique_constraints"] = _as_list(row.get("unique_constraints"))  # REQ-1093
        table["computed_columns"] = _as_list(row["computed_columns"])  # REQ-2378
        table["live"] = _as_dict(row.get("live"))  # REQ-1733
        table["delta"] = row.get("delta")  # REQ-874: dict or None, reconstructed on the registry
        table["role_ttl"] = _as_dict(row["role_ttl"])  # REQ-1907
        table["log"] = None if row["log"] is None else _as_dict(row["log"])  # REQ-2451
        table["root_fields"] = _as_dict(row["root_fields"])  # REQ-194, REQ-627
        # REQ-2109: NULL = not bitemporal
        table["business_key"] = (
            None if row["business_key"] is None else _as_list(row["business_key"])
        )
        table["pagination"] = (  # REQ-318: NULL = not paged here
            None if row["pagination"] is None else _as_dict(row["pagination"])
        )
        table["arguments"] = (  # REQ-2061: NULL = fixes none
            None if row["arguments"] is None else _as_dict(row["arguments"])
        )
        table["columns"] = [
            {
                "column_name": r["column_name"],
                "data_type": r.get("data_type"),
                "visible_to": _as_list(r["visible_to"]),
                "masks": _as_list(r["masks"]),  # REQ-2059
                "alias": r["alias"],
                "description": r["description"],
                "path": r["path"],
                "is_primary_key": bool(r.get("is_primary_key") or False),
                "not_null": r["not_null"],  # REQ-665: what a write may not leave empty
                "object_fields": _as_list(r.get("object_fields")),
                "native_filter_type": r.get("native_filter_type"),
                "native_filter_required": r.get("native_filter_required"),
                "required_by_steward": bool(r.get("required_by_steward") or False),
                "scope": r["scope"],  # REQ-1959
                "gql_selection": r["gql_selection"],  # REQ-308
                "epoch_unit": r.get("epoch_unit"),  # REQ-1908
                "array_depth": r.get("array_depth") or 0,  # REQ-1965
                "element_type": r.get("element_type"),
                "native_type": r.get("native_type"),
                "native_platform": r.get("native_platform"),
                "listed_type": r["listed_type"],  # REQ-2320
                "listed_by": r["listed_by"],
                "subtype": r.get("subtype"),  # REQ-2171
                "fake": r.get("fake"),  # REQ-1494
                "fake_stable": bool(r.get("fake_stable") or False),
                "fake_stable_version": r.get("fake_stable_version"),
                "synthetic_rule": r.get("synthetic_rule"),
                "fake_why": r.get("fake_why"),  # REQ-2094
                "embedding": bool(r["embedding"]),  # REQ-421
                "embedding_model": r["embedding_model"],  # REQ-423
                "missing_at_source": bool(r["missing_at_source"]),  # REQ-1387
            }
            for r in col_rows
        ]
        tables.append(table)
    return tables


async def fetch_relationships(
    conn: "Connection", *, withdrawn: bool = False
) -> list[dict]:  # REQ-155, REQ-194, REQ-351, REQ-399
    """Fetch relationships, each with its effective names as stored on its row
    (core.relationship_names): ``graphql_alias`` the pinned one or the stored GraphQL field,
    ``computed_cypher_alias`` the stored Cypher type where no alias is pinned. ``withdrawn``
    True fetches instead the ones withdrawn only because an end (or the junction) is withdrawn
    (REQ-1921): in no compiled graph, read only where a steward asks to see what is withdrawn."""
    rows = await conn.fetch(
        "SELECT r.id, r.source_table_id, r.target_table_id, r.source_column, "
        "r.target_column, r.cardinality, r.materialize, r.refresh_interval, "
        "r.target_function_name, r.function_arg, r.alias, r.graphql_alias, r.disable_cypher, "
        "r.hide_target_meta, "  # REQ-1132
        "r.same_entity, "  # REQ-2141
        "r.relation_kind, "  # REQ-2371: SPARQL serves a lookup's label, the export its axioms
        # REQ-1586: the junction declaration travels with the edge — the compiler reads it to build
        # the two-hop join, and label_map reads via_label_source to name the exposed type.
        "r.via_table_id, r.via_source_column, r.via_target_column, r.via_type_column, "
        "r.via_type_value, r.via_label_source, "
        # REQ-2099: the target's parameters the edge feeds, read by the materialize stage.
        "r.parameters, "
        # The key of the source's JSON column the edge joins on, where it names one.
        "r.source_json_key, "
        # REQ-351: the effective names, derived and stored once (core.relationship_names).
        "r.cypher_type, r.graphql_field, "
        "t.table_name AS target_table_name, "
        "v.table_name AS via_table_name "
        "FROM relationships r "
        "LEFT JOIN registered_tables t ON t.id = r.target_table_id "
        "LEFT JOIN registered_tables v ON v.id = r.via_table_id "
        # REQ-2248: a retired relationship is not traversable, nor one that reaches a retired
        # table at either end or through it.
        f"WHERE {_WITHDRAWN_EDGE if withdrawn else _TRAVERSABLE} "
        "ORDER BY r.id"
    )
    retired_columns = await _retired_columns(conn)
    result = []
    for r in rows:
        d = dict(r)
        # REQ-2248: nor one that joins on a retired column, though both its tables are served.
        if _joined_columns(d) & retired_columns:
            continue
        d["graphql_alias"] = d["graphql_alias"] or d["graphql_field"]
        d["computed_cypher_alias"] = None if d["alias"] else d["cypher_type"]
        result.append(d)
    return result
