# Copyright (c) 2026 Kenneth Stott
# Canary: f3a2b1c4-d5e6-47f8-a9b0-c1d2e3f4a5b6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""plan() must filter relationships that reference query-mapped tables: the bundle manifest
validates relationships against TABLE exports only, so a cross-ref to a query table causes
ManifestRefused at startup and on deleteTable (REQ-2267).

Replicates the GitLab production failure where groupMergeRequests (required arg, MergeRequest in
plain) became a query table while still generating relationships with project as source."""

# Requirements: REQ-2267

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit


def _obj(name: str, fields: list[dict], description: str | None = None) -> dict:
    return {
        "kind": "OBJECT",
        "name": name,
        "description": description,
        "fields": fields,
        "interfaces": [],
        "enumValues": None,
        "inputFields": None,
    }


def _field(name: str, type_ref: dict, args: list[dict] | None = None) -> dict:
    return {"name": name, "description": None, "type": type_ref, "args": args or []}


def _arg(name: str, type_ref: dict) -> dict:
    return {"name": name, "description": None, "defaultValue": None, "type": type_ref}


def _scalar(name: str) -> dict:
    return {"kind": "SCALAR", "name": name, "description": None, "fields": None}


def _named(name: str) -> dict:
    return {"kind": "OBJECT", "name": name, "ofType": None}


def _non_null(t: dict) -> dict:
    return {"kind": "NON_NULL", "name": None, "ofType": t}


# Minimal schema that replicates the GitLab groupMergeRequests cross-reference pattern:
#
#   groupMergeRequests(groupPath: String!) → GroupMergeRequestsConnection (required arg)
#       → table group_merge_requests, gql_type_name=MergeRequest, required_args=[groupPath]
#
#   mergeRequests → MergeRequestsConnection (plain)
#       → table merge_requests, gql_type_name=MergeRequest, no required_args
#       → plain["MergeRequest"] = "merge_requests"
#
#   groupMergeRequests has MergeRequest in plain → plan.queries["group_merge_requests"]
#
#   frecent_projects → ProjectsConnection (plain)
#       → type_to_table["Project"] = "frecent_projects"
#
#   MergeRequest has field (project: Project, projectId: ID) → relationship detected:
#       group_merge_requests → frecent_projects  (source group_merge_requests is a QUERY!)
#
_SCHEMA = {
    "queryType": {"name": "Query"},
    "mutationType": None,
    "types": [
        _obj(
            "Query",
            [
                # Required arg → group_merge_requests query table
                _field(
                    "groupMergeRequests",
                    _named("MrConnection"),
                    [
                        _arg("groupPath", _non_null({"kind": "SCALAR", "name": "String"})),
                        _arg("first", {"kind": "SCALAR", "name": "Int", "ofType": None}),
                        _arg("after", {"kind": "SCALAR", "name": "String", "ofType": None}),
                    ],
                ),
                # Plain → merge_requests table (puts MergeRequest in plain)
                _field(
                    "mergeRequests",
                    _named("MrConnection"),
                    [
                        _arg("first", {"kind": "SCALAR", "name": "Int", "ofType": None}),
                        _arg("after", {"kind": "SCALAR", "name": "String", "ofType": None}),
                    ],
                ),
                # Plain connection → frecent_projects table
                _field(
                    "frecentProjects",
                    _named("ProjectConnection"),
                    [
                        _arg("first", {"kind": "SCALAR", "name": "Int", "ofType": None}),
                        _arg("after", {"kind": "SCALAR", "name": "String", "ofType": None}),
                    ],
                ),
                # Plain list returning bare Project — puts "Project" in queryable_type_names and
                # type_to_table so that MergeRequest.project columns generate relationships.
                _field(
                    "recentProjects",
                    {"kind": "LIST", "name": None, "ofType": _named("Project")},
                ),
            ],
        ),
        _obj(
            "MrConnection",
            [
                _field("nodes", {"kind": "LIST", "name": None, "ofType": _named("MergeRequest")}),
                _field("pageInfo", _non_null(_named("PageInfo"))),
            ],
        ),
        _obj(
            "ProjectConnection",
            [
                _field("nodes", {"kind": "LIST", "name": None, "ofType": _named("Project")}),
                _field("pageInfo", _non_null(_named("PageInfo"))),
            ],
        ),
        # MergeRequest has projectId (FK) and project (object ref) → relationship detected
        _obj(
            "MergeRequest",
            [
                _field("id", _non_null({"kind": "SCALAR", "name": "ID"})),
                _field("projectId", {"kind": "SCALAR", "name": "ID"}),
                _field("project", _named("Project")),
            ],
        ),
        _obj("Project", [_field("id", _non_null({"kind": "SCALAR", "name": "ID"}))]),
        _obj(
            "PageInfo",
            [
                _field("hasNextPage", _non_null({"kind": "SCALAR", "name": "Boolean"})),
                _field("endCursor", {"kind": "SCALAR", "name": "String"}),
            ],
        ),
        _scalar("ID"),
        _scalar("Int"),
        _scalar("String"),
        _scalar("Boolean"),
    ],
}

_CONFIG = {
    "url": "https://example.com/graphql",
    "auth": None,
    "namespace": "",
    "schema": _SCHEMA,
    "max_object_depth": 5,
    "max_list_depth": 2,
    "max_list_items": 100,
    "max_rows": 1000,
    "loader_batch": None,
    "field_overrides": None,
}


@pytest.fixture(autouse=True)
def _one_organisation(monkeypatch):
    from provisa.core import secrets_providers

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)


def test_map_schema_produces_cross_references_to_query_tables():
    """Pre-condition: map_schema (which plan() calls) produces relationships where group_merge_requests
    is the source — the query-mapped table whose cross-ref would cause ManifestRefused.

    plan() filters these out; this test proves the filter is exercised (not vacuous)."""
    from provisa.graphql_remote.discovered import plan
    from provisa.graphql_remote.mapper import map_schema

    # Raw relationships from map_schema — before plan()'s filter
    _, _, raw_rels = map_schema(
        _CONFIG["schema"],
        _CONFIG["namespace"],
        "",
        "",
        max_object_depth=_CONFIG["max_object_depth"],
        max_list_depth=_CONFIG["max_list_depth"],
        max_list_items=_CONFIG["max_list_items"],
    )
    p = plan(_CONFIG)

    # group_merge_requests is a query (required arg, MergeRequest is in plain)
    assert "group_merge_requests" in p.queries, (
        "test pre-condition failed: group_merge_requests should be a query-mapped table"
    )
    # merge_requests is a plain table
    assert "merge_requests" in p.tables, (
        "test pre-condition failed: merge_requests should be a plain table"
    )
    # Raw map_schema output has the cross-ref
    query_names = set(p.queries.keys())
    cross_rels = [
        r
        for r in raw_rels
        if r["source_table_id"] in query_names or r["target_table_id"] in query_names
    ]
    assert cross_rels, (
        "test pre-condition failed: expected map_schema to produce a relationship where "
        "group_merge_requests is the source, to prove plan()'s filter is exercised"
    )


def test_plan_does_not_return_relationships_to_query_tables():
    """plan() must filter out relationships where either end is a query-mapped table so
    the bundle manifest's TABLE-only validation never raises ManifestRefused."""
    from provisa.graphql_remote.discovered import plan

    p = plan(_CONFIG)
    query_names = set(p.queries.keys())
    cross_rels = [
        r
        for r in p.relationships
        if r["source_table_id"] in query_names or r["target_table_id"] in query_names
    ]
    assert not cross_rels, (
        f"plan() returned {len(cross_rels)} relationship(s) referencing a query-mapped table; "
        "these cause ManifestRefused when the bundle manifest validates against TABLE exports"
    )
