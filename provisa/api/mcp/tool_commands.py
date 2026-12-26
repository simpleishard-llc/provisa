# Copyright (c) 2026 Kenneth Stott
# Canary: 5e596f4b-ba06-4f9d-a513-684754b0acfe
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The MCP tools backed by a system command, and the one call each makes (REQ-1008, amended
2026-12-02).

Every non-UI MCP tool, model reads and edits included, is backed by a built-in command named
``provisa.<name>`` (core/system_commands.yaml) and only calls it: the capability is a standard
database feature on every protocol, under the same governance, and the tool is its MCP face. The
call goes through the one command invocation every surface uses (``invoke_tracked_function``):
admitted for the caller's role by the command's grant, its arguments bound by name, its rows
governed as on SQL, GraphQL, gRPC and REST.

``COMMAND_OF`` names each converted tool's command. A tool not yet converted is in ``PENDING``,
naming the job that converts it, so the list is the backlog. ``NATIVE`` tools are the language
itself, and ``OUT_OF_SCOPE`` tools act on the browser, the chat or a vendor's service, or only plan.
The parity test (tests/unit/test_mcp_tool_commands.py) refuses any tool in none of these.
"""

from __future__ import annotations

from typing import Any

# Each converted tool and the system command it calls.
COMMAND_OF: dict[str, str] = {
    "list_metrics": "provisa.list_metrics",
    "query_metric": "provisa.query_metric",
    "describe": "provisa.describe",
    "correlate": "provisa.correlate",
    "regress": "provisa.regress",
    "compare": "provisa.compare",
    "forecast": "provisa.forecast",
    "search_catalog": "provisa.search_catalog",
    "search_terms": "provisa.search_terms",
    "search_reference_library": "provisa.search_reference_library",
    "generate_explore_queries": "provisa.generate_explore_queries",
    "search_text": "provisa.search_text",
    # The catalog reads (MCP-CMD-META-READS), each a SELECT.
    "list_schemas": "provisa.list_schemas",
    "list_tables": "provisa.list_tables",
    "describe_table": "provisa.describe_table",
    "list_commands": "provisa.list_commands",
    "describe_role": "provisa.describe_role",
    "graphql_field_names": "provisa.graphql_field_names",
    "cypher_field_names": "provisa.cypher_field_names",
    # The graph walks (REQ-2402), each a SELECT; not bound on Cypher, which walks natively.
    "shortest_path": "provisa.shortest_path",
    "neighbors": "provisa.neighbors",
    "paths": "provisa.paths",
    # The data changes (MCP-CMD-DATA-CHANGES), each a CALL.
    "refresh_mv": "provisa.refresh_mv",
    "clear_graph_session": "provisa.graph_clear",
    "run_profiler": "provisa.profiler_run",
    "run_table_profile": "provisa.profile_table",
    "generate_synthetic_dataset": "provisa.synthetic_generate",
    "drop_synthetic_dataset": "provisa.synthetic_drop",
    "generate_environment_model": "provisa.environment_generate_model",
    "recopy_environment_sources": "provisa.environment_recopy_sources",
    "reset_environment_mutations": "provisa.environment_reset_mutations",
}

# Each converted tool's system command and the tool that is its MCP face (core/system_commands.yaml
# excludes its MCP binding for that reason).
TOOL_OF: dict[str, str] = {command: tool for tool, command in COMMAND_OF.items()}

# The tools whose capability is the query language itself: SQL and Cypher.
NATIVE: dict[str, str] = {
    "run_sql": "SQL is the feature",
    "run_cypher": "Cypher is the feature",
    "call_command": "the command call is the feature",
}

# The tools no command backs, and why (docs/arch/mcp-tool-commands.md, Scope).
OUT_OF_SCOPE: dict[str, str] = {
    "explain_sql": "plans a statement without running it",
    "render_graph": "draws an image of elements run_cypher returned",
    "tool_groups": "MCP session listing control",
    "search_docs": "static product documentation",
    "read_doc": "static product documentation",
    "read_attachment": "chat session file",
    "offer_download": "chat UI delivery",
    "admin_schema": "admin API introspection",
    "admin_query": "admin API passthrough; each read has its own tool",
    "admin_rest_routes": "admin API introspection",
    "admin_mutation": "UI confirmation passthrough; each change has its own tool",
    "admin_request": "UI confirmation passthrough",
    "upload_code": "hands written files to the browser as an admin request the person confirms",
    "request_credentials": "chat UI: the form a person enters a source's credentials in",
    "request_improvement": "hands a drafted request to the browser for the person to confirm",
    "source_types": "static metadata",
    "navigate": "UI route change",
    "present_choice": "UI widget",
    "show_plan": "chat UI: the plan Polly shows for the turn",
    "run_helpers": "chat only: Polly's own model working on independent parts at once",
    "read_screen": "UI state",
    "web_search": "hosted by the model vendor",
    "web_fetch": "hosted by the model vendor",
}

# The backlog: each tool not yet backed by a system command, and the job that converts it
# (docs/arch/mcp-tool-commands.md, Proposed jobs). A job removes its tools here as it lands.
_JOBS: dict[str, tuple[str, ...]] = {
    "MCP-CMD-ENTITY": (
        "list_entities",
        "describe_entity",
        "resolve_entity",
        "entity_references",
        "entity_neighbors",
        "meta_resolve",
        "request_entity_exclusion",
        "request_entity_grounding",
    ),
    "MCP-CMD-GLOSSARY": (
        "list_glossary_terms",
        "list_glossary_findings",
        "create_glossary_term",
        "update_glossary_term",
        "approve_glossary_term",
        "deprecate_glossary_term",
        "retire_glossary_term",
        "restore_glossary_term",
        "delete_glossary_term",
        "add_glossary_term_edge",
        "remove_glossary_term_edge",
        "ground_glossary_term_to_table",
        "unground_glossary_term_from_table",
        "tag_glossary_term",
        "untag_glossary_term",
    ),
    "MCP-CMD-PRODUCTS-METRICS": (
        "list_data_products",
        "list_data_product_findings",
        "create_data_product",
        "set_data_product_members",
        "delete_data_product",
        "publish_data_product",
        "deprecate_data_product",
        "retire_data_product",
        "restore_data_product",
        "upsert_metric",
        "delete_metric",
    ),
    "MCP-CMD-TAGS": (
        "assign_tag",
        "unassign_tag",
        "cite_tag_assignment",
        "uncite_tag_assignment",
        "cite_tag_definition",
        "uncite_tag_definition",
    ),
    "MCP-CMD-PROFILER": (
        "find_table_id",
        "list_profilers",
        "set_table_profiler",
        "declare_table_profile",
        "get_profile_run_as_declared",
        "list_profile_runs",
        "get_table_profile",
        "list_profile_constraints",
        "decide_profile_constraint",
        "forget_profile_constraint",
        "export_profile_constraint",
        "list_profile_checks",
        "create_drift_check",
        "create_expectation_check",
    ),
    "MCP-CMD-FAKES-CLASS": (
        "list_fake_kinds",
        "get_table_fakes",
        "set_column_fake",
        "propose_fakes",
        "list_classification_kinds",
        "create_classification_kind",
        "change_classification_kind",
        "delete_classification_kind",
    ),
    "MCP-CMD-SYNTH-ENV": (
        "list_synthetic_datasets",
        "list_synthetic_profile_runs",
        "define_synthetic_dataset",
        "get_synthetic_report",
        "get_environment_detail",
        "set_environment_data",
        "set_source_binding",
        "get_environment_synthetic_plan",
        "export_model_config",
    ),
    "MCP-CMD-PROPOSE-NATIVE": (
        "propose_source",
        "propose_table",
        "list_native_tables",
        "describe_native_table",
        "discover_relationships",
    ),
    "MCP-CMD-EXTERNAL": ("jev_evaluate", "search_govdata_subjects", "search_kaggle_datasets"),
    # REQ-2411: the signed-in person's own channels.
    "MCP-CMD-CHANNELS": (
        "create_channel",
        "invite_to_channel",
        "post_to_channel",
        "read_channel",
        "list_channels",
    ),
    # REQ-2467: the signed-in person's own requests.
    "MCP-CMD-IMPROVEMENTS": ("draft_improvement_request", "list_improvement_requests"),
}

PENDING: dict[str, str] = {tool: job for job, tools in _JOBS.items() for tool in tools}


async def call(state: Any, role: str, tool: str, arguments: dict[str, Any]) -> list[dict]:
    """Run the system command behind ``tool`` as ``role``, with ``arguments`` by name: the one
    command invocation, which admits ``role`` by the command's grant before anything runs."""
    from provisa.api.data.action_exec import bind_named_args, invoke_tracked_function

    command = COMMAND_OF[tool]
    args = bind_named_args(command, arguments, state, role)
    return await invoke_tracked_function(command, args, state, role)
