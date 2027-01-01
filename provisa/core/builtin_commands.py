# Copyright (c) 2026 Kenneth Stott
# Canary: 6c2e8a17-4f93-4b5d-9e01-8a7d3c5b2f46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The commands Provisa ships (REQ-2168): the APOC set, declared in ``apoc_commands.yaml`` on the
command-binding mechanism; the system commands behind the MCP tools, named ``provisa.<name>`` and
declared in ``system_commands.yaml`` (REQ-1008, amended 2026-12-02); and the built-in
implementations a ``builtin`` command names. Every command shipped here is a system command: its
definition is Provisa's and cannot be edited, and it is granted to roles as any command is.

Unlike a ``python`` command, which runs a deployment's own code and is host code
(core/host_code.py), a built-in runs only what this registry names: code that ships with Provisa.
A binding naming anything else is refused. Each implementation is called with the call's
arguments, the app state and the acting role, and answers the command's rows.
"""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable
from functools import cache
from importlib import resources
from typing import Any

Implementation = Callable[[dict, Any, str | None], Awaitable[list[dict]]]

_REGISTRY: dict[str, str] = {
    "apoc.meta.data": "provisa.bolt.apoc_meta:meta_data",
    "apoc.meta.schema": "provisa.bolt.apoc_meta:meta_schema",
    "apoc.schema.nodes": "provisa.bolt.apoc_meta:schema_nodes",
    # REQ-2282: prose searched by meaning and keyword, read as the caller.
    "provisa.search_text": "provisa.vector.text_runtime:search_text_command",
    # REQ-1008 (amended 2026-12-02): the system commands behind the MCP tools, each run as the caller.
    "provisa.list_metrics": "provisa.api.metric_commands:list_metrics",
    "provisa.query_metric": "provisa.api.metric_commands:query_metric",
    # The catalog reads, each run as the caller.
    "provisa.list_schemas": "provisa.api.catalog_commands:list_schemas_command",
    "provisa.list_tables": "provisa.api.catalog_commands:list_tables_command",
    "provisa.describe_table": "provisa.api.catalog_commands:describe_table_command",
    "provisa.list_commands": "provisa.api.catalog_commands:list_commands_command",
    "provisa.describe_role": "provisa.api.catalog_commands:describe_role_command",
    "provisa.graphql_field_names": "provisa.api.catalog_commands:graphql_field_names_command",
    "provisa.cypher_field_names": "provisa.api.catalog_commands:cypher_field_names_command",
    # REQ-2402: the graph walks, each the Cypher path compiler run as the caller.
    "provisa.shortest_path": "provisa.api.path_commands:shortest_path",
    "provisa.neighbors": "provisa.api.path_commands:neighbors",
    "provisa.paths": "provisa.api.path_commands:paths",
    # REQ-2448: the Graph Data Science catalog and algorithms, each read as the caller in its
    # graph session.
    "gds.graph.project": "provisa.graph_analytics.procedures:graph_project",
    "gds.graph.project.cypher": "provisa.graph_analytics.procedures:graph_project_cypher",
    "gds.graph.list": "provisa.graph_analytics.procedures:graph_list",
    "gds.graph.drop": "provisa.graph_analytics.procedures:graph_drop",
    "gds.pageRank.stream": "provisa.graph_analytics.modes:page_rank_stream",
    "gds.pageRank.stats": "provisa.graph_analytics.modes:page_rank_stats",
    "gds.pageRank.mutate": "provisa.graph_analytics.modes:page_rank_mutate",
    "gds.pageRank.write": "provisa.graph_analytics.modes:page_rank_write",
    "gds.articleRank.stream": "provisa.graph_analytics.modes:article_rank_stream",
    "gds.articleRank.stats": "provisa.graph_analytics.modes:article_rank_stats",
    "gds.articleRank.mutate": "provisa.graph_analytics.modes:article_rank_mutate",
    "gds.articleRank.write": "provisa.graph_analytics.modes:article_rank_write",
    "gds.eigenvector.stream": "provisa.graph_analytics.modes:eigenvector_stream",
    "gds.eigenvector.stats": "provisa.graph_analytics.modes:eigenvector_stats",
    "gds.eigenvector.mutate": "provisa.graph_analytics.modes:eigenvector_mutate",
    "gds.eigenvector.write": "provisa.graph_analytics.modes:eigenvector_write",
    "gds.betweenness.stream": "provisa.graph_analytics.modes:betweenness_stream",
    "gds.betweenness.stats": "provisa.graph_analytics.modes:betweenness_stats",
    "gds.betweenness.mutate": "provisa.graph_analytics.modes:betweenness_mutate",
    "gds.betweenness.write": "provisa.graph_analytics.modes:betweenness_write",
    "gds.closeness.stream": "provisa.graph_analytics.modes:closeness_stream",
    "gds.closeness.stats": "provisa.graph_analytics.modes:closeness_stats",
    "gds.closeness.mutate": "provisa.graph_analytics.modes:closeness_mutate",
    "gds.closeness.write": "provisa.graph_analytics.modes:closeness_write",
    "gds.closeness.harmonic.stream": "provisa.graph_analytics.modes:harmonic_stream",
    "gds.closeness.harmonic.stats": "provisa.graph_analytics.modes:harmonic_stats",
    "gds.closeness.harmonic.mutate": "provisa.graph_analytics.modes:harmonic_mutate",
    "gds.closeness.harmonic.write": "provisa.graph_analytics.modes:harmonic_write",
    "gds.degree.stream": "provisa.graph_analytics.modes:degree_stream",
    "gds.degree.stats": "provisa.graph_analytics.modes:degree_stats",
    "gds.degree.mutate": "provisa.graph_analytics.modes:degree_mutate",
    "gds.degree.write": "provisa.graph_analytics.modes:degree_write",
    "gds.wcc.stream": "provisa.graph_analytics.modes:wcc_stream",
    "gds.wcc.stats": "provisa.graph_analytics.modes:wcc_stats",
    "gds.wcc.mutate": "provisa.graph_analytics.modes:wcc_mutate",
    "gds.wcc.write": "provisa.graph_analytics.modes:wcc_write",
    "gds.scc.stream": "provisa.graph_analytics.modes:scc_stream",
    "gds.scc.stats": "provisa.graph_analytics.modes:scc_stats",
    "gds.scc.mutate": "provisa.graph_analytics.modes:scc_mutate",
    "gds.scc.write": "provisa.graph_analytics.modes:scc_write",
    "gds.labelPropagation.stream": "provisa.graph_analytics.modes:label_propagation_stream",
    "gds.labelPropagation.stats": "provisa.graph_analytics.modes:label_propagation_stats",
    "gds.labelPropagation.mutate": "provisa.graph_analytics.modes:label_propagation_mutate",
    "gds.labelPropagation.write": "provisa.graph_analytics.modes:label_propagation_write",
    "gds.louvain.stream": "provisa.graph_analytics.modes:louvain_stream",
    "gds.louvain.stats": "provisa.graph_analytics.modes:louvain_stats",
    "gds.louvain.mutate": "provisa.graph_analytics.modes:louvain_mutate",
    "gds.louvain.write": "provisa.graph_analytics.modes:louvain_write",
    "gds.leiden.stream": "provisa.graph_analytics.modes:leiden_stream",
    "gds.leiden.stats": "provisa.graph_analytics.modes:leiden_stats",
    "gds.leiden.mutate": "provisa.graph_analytics.modes:leiden_mutate",
    "gds.leiden.write": "provisa.graph_analytics.modes:leiden_write",
    "gds.triangleCount.stream": "provisa.graph_analytics.modes:triangle_count_stream",
    "gds.triangleCount.stats": "provisa.graph_analytics.modes:triangle_count_stats",
    "gds.triangleCount.mutate": "provisa.graph_analytics.modes:triangle_count_mutate",
    "gds.triangleCount.write": "provisa.graph_analytics.modes:triangle_count_write",
    "gds.localClusteringCoefficient.stream": (
        "provisa.graph_analytics.modes:local_clustering_coefficient_stream"
    ),
    "gds.localClusteringCoefficient.stats": (
        "provisa.graph_analytics.modes:local_clustering_coefficient_stats"
    ),
    "gds.localClusteringCoefficient.mutate": (
        "provisa.graph_analytics.modes:local_clustering_coefficient_mutate"
    ),
    "gds.localClusteringCoefficient.write": (
        "provisa.graph_analytics.modes:local_clustering_coefficient_write"
    ),
    "gds.kcore.stream": "provisa.graph_analytics.modes:k_core_stream",
    "gds.kcore.stats": "provisa.graph_analytics.modes:k_core_stats",
    "gds.kcore.mutate": "provisa.graph_analytics.modes:k_core_mutate",
    "gds.kcore.write": "provisa.graph_analytics.modes:k_core_write",
    "gds.nodeSimilarity.stream": "provisa.graph_analytics.relationship_modes:node_similarity_stream",
    "gds.nodeSimilarity.stats": "provisa.graph_analytics.relationship_modes:node_similarity_stats",
    "gds.nodeSimilarity.mutate": "provisa.graph_analytics.relationship_modes:node_similarity_mutate",
    "gds.knn.stream": "provisa.graph_analytics.relationship_modes:knn_stream",
    "gds.knn.stats": "provisa.graph_analytics.relationship_modes:knn_stats",
    "gds.knn.mutate": "provisa.graph_analytics.relationship_modes:knn_mutate",
    "gds.shortestPath.dijkstra.stream": "provisa.graph_analytics.relationship_modes:dijkstra_stream",
    "gds.shortestPath.dijkstra.mutate": "provisa.graph_analytics.relationship_modes:dijkstra_mutate",
    "gds.allShortestPaths.stream": "provisa.graph_analytics.relationship_modes:all_shortest_paths_stream",
    "gds.bfs.stream": "provisa.graph_analytics.relationship_modes:bfs_stream",
    "gds.bfs.stats": "provisa.graph_analytics.relationship_modes:bfs_stats",
    "gds.bfs.mutate": "provisa.graph_analytics.relationship_modes:bfs_mutate",
    "gds.dfs.stream": "provisa.graph_analytics.relationship_modes:dfs_stream",
    "gds.dfs.mutate": "provisa.graph_analytics.relationship_modes:dfs_mutate",
    "gds.spanningTree.stream": "provisa.graph_analytics.relationship_modes:spanning_tree_stream",
    "gds.spanningTree.stats": "provisa.graph_analytics.relationship_modes:spanning_tree_stats",
    "gds.spanningTree.mutate": "provisa.graph_analytics.relationship_modes:spanning_tree_mutate",
    # REQ-2448: APOC's paths, read live from the caller's graph.
    "apoc.path.spanningTree": "provisa.graph_analytics.apoc_paths:spanning_tree",
    "apoc.algo.dijkstra": "provisa.graph_analytics.apoc_paths:dijkstra",
    "apoc.algo.allSimplePaths": "provisa.graph_analytics.apoc_paths:all_simple_paths",
    # REQ-2167 (amended 2026-12-22): Neo4j's full-text index queries, answered by the text search
    # (provisa.search_text) over the columns the model indexes for text, as the caller.
    "db.index.fulltext.queryNodes": "provisa.bolt.fulltext:query_nodes",
    "db.index.fulltext.queryRelationships": "provisa.bolt.fulltext:query_relationships",
    # REQ-2090: statistics over a SQL result, its reads run as the caller.
    "provisa.describe": "provisa.api.stats_commands:describe",
    "provisa.correlate": "provisa.api.stats_commands:correlate",
    "provisa.regress": "provisa.api.stats_commands:regress",
    "provisa.compare": "provisa.api.stats_commands:compare",
    "provisa.forecast": "provisa.api.stats_commands:forecast",
    "provisa.search_catalog": "provisa.api.search_commands:search_catalog_command",
    "provisa.search_terms": "provisa.api.search_commands:search_terms_command",
    "provisa.search_reference_library": (
        "provisa.api.search_commands:search_reference_library_command"
    ),
    "provisa.generate_explore_queries": (
        "provisa.api.search_commands:generate_explore_queries_command"
    ),
    # The data changes, each run as the caller under the caller's rights.
    "provisa.refresh_mv": "provisa.api.data_change_commands:refresh_mv_command",
    "provisa.graph_clear": "provisa.api.data_change_commands:graph_clear",
    "provisa.profiler_run": "provisa.api.data_change_commands:profiler_run",
    "provisa.profile_table": "provisa.api.data_change_commands:profile_table",
    # REQ-2282: every text of a table's natural_language columns read and compared again.
    "provisa.check_embeddings": "provisa.vector.text_runtime:check_command",
    "provisa.synthetic_generate": "provisa.api.data_change_commands:synthetic_generate",
    "provisa.synthetic_drop": "provisa.api.data_change_commands:synthetic_drop",
    "provisa.environment_generate_model": (
        "provisa.api.data_change_commands:environment_generate_model"
    ),
    "provisa.environment_recopy_sources": (
        "provisa.api.data_change_commands:environment_recopy_sources"
    ),
    "provisa.environment_reset_mutations": (
        "provisa.api.data_change_commands:environment_reset_mutations"
    ),
    # The model edits, each the admin mutation the Sources page sends, run as the caller.
    "provisa.register_source": "provisa.api.source_commands:register_source",
    "provisa.update_source": "provisa.api.source_commands:update_source",
    "provisa.remove_source": "provisa.api.source_commands:remove_source",
    # Tables, each the admin mutation the Register Table form sends, run as the caller.
    "provisa.register_table": "provisa.api.table_commands:register_table",
    "provisa.update_table": "provisa.api.table_commands:update_table",
    "provisa.remove_table": "provisa.api.table_commands:remove_table",
    # Relationships, each the admin mutation the Relationships page sends, run as the caller.
    "provisa.create_relationship": "provisa.api.relationship_commands:create_relationship",
    "provisa.update_relationship": "provisa.api.relationship_commands:update_relationship",
    "provisa.remove_relationship": "provisa.api.relationship_commands:remove_relationship",
    # REQ-2447: views, each the admin mutation the Views page's save sends, run as the caller.
    "provisa.create_view": "provisa.api.view_commands:create_view",
    "provisa.update_view": "provisa.api.view_commands:update_view",
    "provisa.remove_view": "provisa.api.view_commands:remove_view",
}

# The files the shipped commands are declared in, beside this module.
_FILES = ("apoc_commands.yaml", "system_commands.yaml")

# REQ-1008 (amended 2026-12-02): an org's grant of a system command is a tracked_functions row of
# this impl_kind, named as the command it grants and holding only the roles it is granted to
# (visible_to). The definition stays the shipped one; the row only replaces the shipped grant.
SYSTEM_GRANT = "system_grant"


class BuiltinRefused(ValueError):
    """A ``builtin`` command whose binding names no built-in."""


class SystemCommandReadOnly(ValueError):
    """A change to a system command's definition: it is Provisa's, never edited (REQ-1008)."""

    def __init__(self, name: str) -> None:
        super().__init__(
            f"{name!r} is a system command: its definition cannot be edited; only the roles it "
            "is granted to can be changed"
        )
        self.name = name


class NotASystemCommand(ValueError):
    """A grant override naming a command Provisa does not ship."""

    def __init__(self, name: str) -> None:
        super().__init__(f"{name!r} is not a system command")
        self.name = name


def check(command: str, binding: dict) -> None:
    """A ``builtin`` command's binding names a built-in Provisa ships."""
    spec = binding.get("callable")
    if spec not in _REGISTRY:
        raise BuiltinRefused(
            f"command {command!r}: a builtin command's binding.callable names one of the "
            f"commands Provisa ships ({', '.join(sorted(_REGISTRY))}), not {spec!r}"
        )


def implementation(spec: str) -> Implementation:
    """The built-in ``spec`` names."""
    check(spec, {"callable": spec})
    module, attr = _REGISTRY[spec].split(":", 1)
    return getattr(importlib.import_module(module), attr)


@cache
def _declared() -> tuple[dict, ...]:
    import yaml

    from provisa.core.models import Function

    functions = [
        Function.model_validate(f)
        for name in _FILES
        for f in yaml.safe_load(resources.files("provisa.core").joinpath(name).read_text())[
            "functions"
        ]
    ]
    return tuple(
        {**f.model_dump(), "arguments": [a.stored() for a in f.arguments], "system": True}
        for f in functions
    )


@cache
def json_outputs(cypher_name: str) -> frozenset[str]:
    """The result columns the shipped command Cypher calls ``cypher_name`` declares as JSON: a map
    or a list of any values. None for a command Provisa does not ship."""
    return frozenset(
        column["name"]
        for f in _declared()
        if (f["language_bindings"].get("cypher") or {}).get("name") == cypher_name
        for column in f["output_columns"] or ()
        if column["type"] == "json"
    )


def path_outputs(cypher_name: str) -> frozenset[str]:
    """The result columns the shipped command Cypher calls ``cypher_name`` answers a path in
    (REQ-2448): ``{nodes, edges}``, as a path a statement matched is answered. Neo4j names every
    such column ``path``."""
    return json_outputs(cypher_name) & {"path"}


@cache
def shipped_kinds() -> dict[str, str]:
    """Each command Provisa ships, by its registered name, to its implementation kind."""
    return {f["name"]: f["impl_kind"] for f in _declared()}


def is_system(command: dict) -> bool:
    """Whether ``command`` is one Provisa ships: listed marked system, its definition not editable."""
    return bool(command.get("system"))


def declared() -> list[dict]:
    """The commands Provisa ships, each as a registered command's row reads: a copy of its own,
    as the runtime build widens a command's grant list in place (security/inheritance)."""
    import copy

    return [
        {
            **copy.deepcopy(f),
            "language_bindings": {
                k: {kk: vv for kk, vv in v.items() if vv not in (None, False)}
                for k, v in f["language_bindings"].items()
            },
        }
        for f in _declared()
    ]


def shipped(name: str) -> dict | None:
    """The shipped command ``name`` as :func:`declared` reads it, or None when Provisa ships none
    of that name."""
    return next((f for f in declared() if f["name"] == name), None)


def require_system(name: str) -> dict:
    """The shipped command ``name``; :class:`NotASystemCommand` when there is none."""
    command = shipped(name)
    if command is None:
        raise NotASystemCommand(name)
    return command


def grants_of(rows: list[dict]) -> dict[str, list[str]]:
    """The grant overrides among stored ``rows``: each system command's name to its roles."""
    return {r["name"]: list(r["visible_to"]) for r in rows if r["impl_kind"] == SYSTEM_GRANT}


def effective(grants: dict[str, list[str]]) -> list[dict]:
    """The shipped commands, each granted as its org's override says where one is stored, else
    as shipped (REQ-1008, amended 2026-12-02)."""
    out = declared()
    for command in out:
        if command["name"] in grants:
            command["visible_to"] = list(grants[command["name"]])
    return out
