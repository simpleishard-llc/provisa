# Copyright (c) 2026 Kenneth Stott
# Canary: 794c8bae-86ac-4f4f-bba9-8d6b12bacb96
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""LLM chat agent over the MCP tools (REQ-1008), plus UI-actuation tools (REQ-1795).

A Claude model drives the same governed MCP tools an external agent would use —
list_schemas / list_tables / describe_table / run_sql / explain_sql /
search_catalog — via a manual tool-use loop (Anthropic Messages API). Every tool
runs under the caller's fixed role (never chosen by the model), so the agent is
bound by the same domain access + governance as any other client.

The loop yields discrete events (assistant text, tool_use, tool_result, done,
error) that the endpoint streams to the browser as SSE, and an artifact -- a picture
render_graph drew, a file run_sql delivered -- that the chat panel shows with its download
and that never enters the model's context. The plan Polly states (polly_plan.py) is an event of its
own too, `plan`, never a tool_use. Independent parts of a request run at once, by lookups or by
helpers, which are this same loop with the reading tools alone (polly_helpers.py, REQ-2470).

CLIENT TOOLS (REQ-1795): a second tool category — `navigate` and admin-mutation
dispatch — that only make sense in the browser (router, Apollo client, confirm
dialogs). The server never executes these. When the model calls one, the loop
stops mid-turn and yields `awaiting_client_tools` carrying the verbatim assistant
content plus any ALREADY-computed server tool_results from the same turn. The
frontend executes the pending client tool(s) itself, appends the assistant
message and a matching tool_result message to its own history, and POSTs the
whole history back to /admin/mcp/chat to resume — the endpoint is already
stateless per-request (the caller resends full history each time), so resuming
needs no new server-side session state."""

# complexity-gate: allow-ble=1 reason="the agent loop reports any tool-execution failure back to the
# model as an is_error tool_result (so it can recover) instead of aborting the chat — a broad catch is
# the correct behaviour for an arbitrary tool call, and the error text is surfaced, never swallowed"

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import posixpath
import re
from importlib import resources
from collections.abc import AsyncGenerator, Callable, Collection, Mapping
from urllib.parse import urlsplit
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote

from provisa.api.admin._platform_guard import is_unsecured_user
from provisa.agents import approvals, as_command, chat_page, mcp_address, paused
from provisa.agents.chat_page import AgentTurn
from provisa.agents.contract import IMAGE_COLUMNS, image_of
from provisa.api.mcp import (
    admin_api,
    command_tools,
    result_templates,
    docs_tools,
    edge_types,
    model_tool_specs,
    polly_files,
    polly_helpers,
    polly_lookups,
    polly_pages,
    polly_tool_ids,
    polly_usage,
    tag_edit,
    tool_commands,
    tool_groups,
)
from provisa.api import catalog_commands, search_commands
from provisa.api.json_response import dumps_plain
from provisa.api.mcp import tools as mcp_tools
from provisa.vector.text_runtime import from_rows as text_from_rows
from provisa.api.mcp import (
    code_upload,
    improvement_tools,
    polly_plan,
    polly_thinking,
    standing_approval,
)
from provisa.api.mcp.code_upload import UPLOAD_CODE
from provisa.api.mcp.column_state import DESCRIBE_TABLE
from provisa.api.mcp.polly_pages import BUILD_AGENTS, EXPLORE, EXPLORE_PAGES
from provisa.api.mcp.polly_person import Person, person_of, profile, rights_held
from provisa.api.mcp.prompt_guide import CUT, TABLE_EDITOR, Guide, about, whole
from provisa.api.mcp.sql_quoting import is_sample, quote_identifiers
from provisa.api.mcp.statement_changes import refuse_change, refuse_changing_arguments
from provisa.llm.client import openai_tool_reasoning
from provisa.audit.context import noting_tables_read
from provisa.nl.scope import Scope
from provisa.nl.sql_group_by import PIVOT_GUIDANCE
from provisa.core.org_secrets import (
    NO_KEY,
    AiKeyRequired,
    endpoint_address,
    endpoint_key,
    endpoint_provider_key,
    provider_key,
    read_org_api_keys,
    sdk_config,
)
from provisa.core.secrets_providers import many_organisations
from provisa.api.engine_error_names import client_text, client_value
from provisa.security import can_do, selected_domains
from provisa.security.rights import Capability

# Tool schemas mirror the MCP tools, minus `role` — the role is pinned by the endpoint from the
# caller's identity and injected at execution, so the model can never select or escalate it.
_TOOLS: list[Any] = [
    {
        "name": "describe_role",  # REQ-2082
        "description": (
            "The role the person acts as and what it is for, what they can do now -- in each "
            "domain and across the organization -- and nothing about data they are not served. "
            "Read as it stands when asked, so a right granted or removed since the conversation "
            "began shows."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_schemas",
        "description": "List catalog schemas with description and table count.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_tables",
        "description": "List tables in a schema with description and column count.",
        "input_schema": {
            "type": "object",
            "properties": {"schema": {"type": "string"}},
            "required": ["schema"],
        },
    },
    {
        "name": "describe_table",
        "description": DESCRIBE_TABLE,
        "input_schema": {
            "type": "object",
            "properties": {"schema": {"type": "string"}, "table": {"type": "string"}},
            "required": ["schema", "table"],
        },
    },
    {
        "name": "list_commands",
        "description": (
            "Every command, procedure and function this server serves the user now, read from the "
            "server itself: the graph algorithms and graph catalog (CALL gds...), APOC, Neo4j's "
            "full-text procedures, the provisa.* commands and the organization's own. Each has "
            "its arguments (name, type, default), kind (a mutation changes something), mcp and "
            "cypher (the names it is called by) and function (true: written in a Cypher "
            "expression, not after CALL). Call it before saying what exists or does not."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "graphql_field_names",
        "description": (
            "The REAL field names a GraphQL query must use for "
            "this table and its columns — NOT a guessed transform of describe_table's SQL-plane "
            "names. The two planes apply DIFFERENT naming conventions and the table field "
            "additionally gets a domain-uniqueness prefix the compiled schema alone knows (e.g. "
            "registered table `iris_iris` in domain `shelter` can be GraphQL field `s__irisIris`, "
            "not `irisIris`). ALWAYS call this before writing a GraphQL query for a table; never "
            "assume camelCase-plus-prefix yourself — guessing wrong fails schema validation. Also "
            "returns the real gRPC method names (grpc_query_method/grpc_aggregate_method) for "
            "this same table — gRPC's names are a deterministic re-casing of this same field, "
            "always call this (not a guess) before a gRPC query too. also returns "
            "jsonapi_path/openapi_path — JSON:API and OpenAPI route on the table's RAW domain id, "
            "not the sql-safe schema name `schema`/`table` are — reassembling "
            "`/{schema}/{table}` yourself 404s for any domain id with a hyphen or space; always "
            "call this and use jsonapi_path/openapi_path verbatim instead."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"schema": {"type": "string"}, "table": {"type": "string"}},
            "required": ["schema", "table"],
        },
    },
    {
        "name": "cypher_field_names",
        "description": (
            "The REAL Cypher node label, id property, and column property names for "
            "this table — NOT a guessed PascalCase-plus-domain-prefix transform. A guessed label "
            "can collide with a different table's in another domain and MATCH the wrong node "
            "type silently, or simply not exist. ALWAYS call this before writing a Cypher query "
            "for a table. Returns node_pattern, the label as a MATCH writes it (unquoted), and "
            "relationships, the table's typed, directed relationship patterns."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"schema": {"type": "string"}, "table": {"type": "string"}},
            "required": ["schema", "table"],
        },
    },
    {
        "name": "generate_explore_queries",
        "description": (
            "Generate ready-to-run queries for NINE Explore surfaces (sql, graphql, cypher, "
            "grpc, jsonapi, openapi, nl, python, notebook; never sparql) from one natural-language "
            "question -- the "
            "SAME pipeline Ask your data runs, with its own LLM call resolving table "
            "selection, joins, and aggregation shape. Use this instead of graphql_field_names/"
            "cypher_field_names plus hand-built SQL for anything beyond a flat single-table "
            "browse: aggregation, GROUP BY, a business-term filter ('top customers by revenue'), "
            "or a question spanning more than one table. graphql_field_names/cypher_field_names "
            "stay the right, cheaper choice only for a plain single-table query with no "
            "aggregation. Returns {target: {query, error}} per surface — a target with `error` "
            "set could not answer this question there; say so plainly rather than guessing a "
            "query for it. Every other target's `query` is the exact, complete value to "
            "navigate with verbatim (for jsonapi/openapi it IS the full deep-link path/method, "
            "for grpc it IS the exact rpc call signature: a row read's signature is the method "
            "alone, so it reads every field and row limit the page sets; carry fields, a filter "
            "or a limit in state.grpcBody) — never rewrite, simplify, or "
            "re-derive it. nl's query is the question for Ask your data, python's is the script for "
            "/python (state.code), and notebook has `cells` for /notebook (state.cells)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"question": {"type": "string"}},
            "required": ["question"],
        },
    },
    {
        "name": "search_catalog",
        "description": (
            "Semantically search the catalog for datasets matching a natural-language query. "
            "Returns the best-matching table branches. Use when the table list is too large to scan."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "k": {"type": "integer", "description": "max results (default 5)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_text",
        "description": (
            "Find the rows whose prose answers a question -- notes, descriptions, comments, "
            "each domain's library sections: every natural_language column you may read, "
            "searched by meaning and by keyword. Each hit carries domain, table, row_key, column, "
            "snippet, score and the entity mentions found in that text; not_searched names the "
            "columns that could not be searched and why; corrected names each misspelled word "
            "also searched as a known name. Use it for what records say; use "
            "search_catalog to find which tables hold data, and search_reference_library for "
            "document passages to cite."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "question": {"type": "string"},
                "domains": {"type": "array", "items": {"type": "string"}},
                "tables": {"type": "array", "items": {"type": "string"}},
                "k": {"type": "integer", "description": "max hits (default 5)"},
            },
            "required": ["question"],
        },
    },
    {
        "name": "search_reference_library",
        "description": (
            "Search the org's reference library (its policies, regulations, contracts, "
            "specifications and standards) for the passages that answer a question. Use it for "
            "what a term means, what a policy or contract says, or what a standard requires. "
            "It answers passages and not_searched. Each passage carries document_title, source, section, path (where it sits: "
            "document > part > chapter > section), page and quote: whenever "
            "your answer uses a passage, cite it by its path, and its page when it has one, and "
            "quote it. Each also carries reached, how it was found: 'nearest the question', or "
            "a neighbour of another passage ('after passage 3 in <document>', 'before ...', "
            "'above ...' for the section it sits in, 'near ...'; ordinal is a passage's number, "
            "parent the number of the one above it), or a passage a "
            "glossary term cites, reached over the glossary's relationships ('via <term> -> "
            "<term> (part of)'), with that term and its definition (term, term_definition). A "
            "neighbour or a glossary passage is context that may or may not bear on the "
            "question: cite only the passages your answer used. not_searched names each domain "
            "left out of the answer and why (its embeddings are not set up yet): tell the user "
            "the answer may be missing what that domain holds. No passages and nothing "
            "not_searched means the library holds nothing the user may read on it."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "question": {"type": "string"},
                "k": {
                    "type": "integer",
                    "description": (
                        "passages nearest the question (default 5); up to as many again of "
                        "their neighbours come with them"
                    ),
                },
            },
            "required": ["question"],
        },
    },
    # REQ-2114: the product documentation, the same built docs the in-app Docs page serves.
    {
        "name": "search_docs",
        "description": (
            "Search Provisa's own product documentation -- every page the in-app Docs page "
            "serves -- for how the product works: code sources and code resolvers (their tags, "
            "annotations and types per language), source types and their setup, table "
            "registration, relationships, security, query surfaces, configuration. Returns each "
            "matching section's title, address (<page>#<section>) and a snippet. Read a "
            "section in full with read_doc before you answer from it."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "language": {
                    "type": "string",
                    "description": (
                        "The language the user writes in, as a locale code (en, fr, de, es, "
                        "pt, it, zh, zh-HK, ru, he). A page not translated into it is read in "
                        "English."
                    ),
                },
            },
            "required": ["query", "language"],
        },
    },
    {
        "name": "read_doc",
        "description": (
            "Read one page of the product documentation, or one section of it with its "
            "subsections, by its address: <page> (e.g. code-sources) or <page>#<section> "
            "(e.g. code-sources#code-resolvers), as search_docs gives it. An address the docs "
            "do not have is refused by name, with the page's sections listed."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "address": {"type": "string"},
                "language": {
                    "type": "string",
                    "description": "As for search_docs; en reads the English original.",
                },
            },
            "required": ["address", "language"],
        },
    },
    # REQ-2114 (amended 2026-11-25): files only through the person's browser -- read what they
    # attach in the chat, hand back what they save. No path on the server is ever read or written.
    {
        "name": "read_attachment",
        "description": (
            "Read a file the user attached in this chat, by the id the system prompt lists it "
            "under: a CSV (with its columns and row count), an API spec (OpenAPI, Swagger, "
            "AsyncAPI, GraphQL SDL or protobuf), a code archive (.zip, .tar, .tar.gz: without "
            "`member` it lists the archive's files, with `member` it reads one), or a document "
            "(PDF, Word, Excel, markdown, HTML, text). Returns the text a window at a time: "
            "pass `offset` = next_offset to read on. You have no other access to files: you "
            "cannot read a path on the server or anywhere else, so when the user wants you to "
            "read a file, ask them to attach it. " + polly_files.LIMIT_TEXT
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "attachment": {"type": "string", "description": "The attachment's id."},
                "member": {
                    "type": "string",
                    "description": "A code archive's file, by its name in the archive's list.",
                },
                "offset": {"type": "integer"},
            },
            "required": ["attachment"],
        },
    },
    {
        "name": "offer_download",
        "description": (
            "Hand the user a file to save, shown in the chat as a download card. kind 'code' "
            "(code you generated) or 'report' (a report you wrote, markdown or HTML): pass "
            "`filename` and the whole `content`. kind 'model_export': the model as a "
            "configuration file, or with `sections` only those model sections, as the "
            "Settings page exports it and for the same people. kind 'query_result': `sql` run "
            "under your role and saved as `format` csv or xlsx with every row. A file goes to "
            "the user only this way: you cannot write a file on the server or anywhere else. A "
            f"download may be at most {polly_files.MAX_FILE_BYTES // (1024 * 1024)} MB."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": list(polly_files.DOWNLOAD_KINDS)},
                "filename": {
                    "type": "string",
                    "description": "The name it is saved under, with its ending (e.g. orders.py).",
                },
                "content": {"type": "string"},
                "sections": {"type": "array", "items": {"type": "string"}},
                "sql": {"type": "string"},
                "format": {"type": "string", "enum": ["csv", "xlsx"]},
            },
            "required": ["kind"],
        },
    },
    {
        "name": "run_sql",
        "description": (
            "Run a SQL query through the governed pipeline; returns row-capped JSON rows. It only "
            "reads: a write, or a call of a command of kind mutation, is refused. Set "
            "file_format only when the user asked for the data as a file (CSV or Parquet): the "
            "result is then also delivered as a file the user downloads in the chat, and you "
            "still get its first rows. A result with more rows than the cap, asked for without a "
            "limit, is also delivered as a CSV file the user can download, alongside the first "
            "rows. It reads registered tables and the meta and ontology system schemas. "
            "Ontology tables: ontology._terms (id, name, definition, is_class, is_property, "
            "retired), ontology._term_refs (term_id, table_id, column_name, schema_name, "
            "table_name), ontology._term_edges (from_term_id, to_term_id, rel_type, from_term, "
            "to_term). A table's class term is meta.registered_tables.class_term_id; there is "
            "no ontology._class_terms or meta.tables. "
            "there is no information_schema "
            "-- list schemas, tables and columns with list_schemas, list_tables and "
            "describe_table."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string"},
                "limit": {"type": "integer"},
                "offset": {"type": "integer"},
                "file_format": {"type": "string", "enum": ["csv", "parquet"]},
                "part": polly_plan.PART_ARGUMENT,
            },
            "required": ["sql"],
        },
    },
    {
        # REQ-2246: a command's MCP tool, which the MCP server lists for each command the role
        # sees; the chat calls one by name instead of listing them all.
        "name": "call_command",
        "description": (
            "Call a command the user's role is served, by the name of its MCP tool (mcp in "
            "list_commands) or, when it has none, the name its Cypher CALL takes (cypher there, "
            "e.g. gds.pageRank.stream), with its arguments by name (an empty object when it takes "
            "none), as the user and in the user's own graph session; returns its rows. A command "
            "of kind mutation is shown to the user in the chat and sent by their own browser "
            "session only when they confirm there; the result is then its answer, or 'Cancelled "
            "by the user.' One that changes only their graph session runs at once."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "arguments": {"type": "object"},
            },
            "required": ["name", "arguments"],
        },
    },
    {
        "name": "render_graph",
        "description": (
            "Draw a Cypher read as a picture IN THE CHAT: runs the statement under your role, "
            "draws its nodes and relationships the way the Graph page draws them, and shows the "
            "PNG to the user with a Download button and an 'Open on Graph page' button that runs "
            "the same statement there. Call cypher_field_names first for the real labels of the "
            "catalog's tables. It runs in the user's own graph session, the one the Graph page's "
            "Session panel lists: a label or relationship type the user made there (a CREATE on "
            "the Graph page) is matched as the page matches it, though cypher_field_names does "
            "not list it. The "
            "statement must bind and return the relationships along its path. Returns the counts "
            "of nodes and relationships drawn."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "cypher": {"type": "string"},
                "layout": {"type": "string", "enum": list(mcp_tools.GRAPH_LAYOUTS)},
            },
            "required": ["cypher"],
        },
    },
    {
        "name": "explain_sql",
        "description": "Validate and govern a query without executing it; confirms it plans cleanly for your role.",
        "input_schema": {
            "type": "object",
            "properties": {"sql": {"type": "string"}},
            "required": ["sql"],
        },
    },
    # REQ-2114: the admin API the UI uses, read and run as the user.
    {
        "name": "admin_schema",
        "description": (
            "Read the admin GraphQL schema the UI uses: with kind 'query' or 'mutation', its root "
            "fields as SDL signatures and descriptions, narrowed by `search` (words in the name, "
            "the description or the fields its inputs take, which `takes` names); with `type`, one input, object or enum type in full. Read this "
            "before admin_query or admin_mutation, so the operation you write is one the schema "
            "has, with its real argument and input names."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["query", "mutation"]},
                "search": {"type": "string"},
                "type": {"type": "string", "description": "A type name, e.g. SourceInput."},
            },
        },
    },
    {
        "name": "admin_query",
        "description": (
            "Run an admin GraphQL query as the user, through the UI's own API, to find what "
            "exists: sources, tables, relationships, roles, settings, anything the admin pages "
            "show. Queries only; a change is an admin_mutation, which the user confirms."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "A GraphQL query document."},
                "variables": {"type": "object"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "admin_rest_routes",
        "description": (
            "List the REST routes the UI's admin screens call for what is not a GraphQL mutation "
            "-- a file upload, a settings change, the organization folder's encryption, a code "
            "archive, relationship candidates, ontology edits and the like -- each with its "
            "method, path, what it does and its body. Narrow it with `search`. Reach one with "
            "admin_request."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"search": {"type": "string"}},
        },
    },
    # REQ-2114 (amended 2026-11-24): the product's own source-type registry.
    {
        "name": "source_types",
        "description": (
            "The source types the product offers, as the Sources page's type picker offers them "
            "(brands, aliases, code sources and Spark included). With no `type`: every type's "
            "name, label, category, backend type, brand and how it is created. With `type` (a "
            "picker name, a backend type or a brand): that type in full -- how it is created "
            "(admin_mutation createSource, or the admin_request REST route its form posts to), "
            "and each field it takes: where it goes (a SourceInput argument, a key of "
            "mappingJson or federationHintsJson, a key of the REST body, or a brand's setup "
            "value), whether it is required, and whether it is a secret -- and under "
            "`registration` how its tables are registered: each kind of registration it uses, "
            "the admin queries that find what it offers, and the TableInput fields each kind "
            "sets. Read it before proposing any source or registering any table."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "type": {
                    "type": "string",
                    "description": "e.g. postgresql, github, graphql_remote, spark",
                }
            },
        },
    },
    {
        "name": "discover_relationships",
        "description": (
            "Run the Relationships page's discovery for one registered table's domain, as the "
            "user, as a stored run. It returns: candidates (each suggestion, with its id, the "
            "columns it would join, its confidence and why); foreign_keys and semantics (what "
            "each kind found); run_id (the stored run); and proposals (every proposal the run "
            "read, with the model's confidence, Jev's score as scored where a Jev key is set, "
            "and the reason one is not a suggestion). Use it for 'create any relationships to "
            "<table>'; accept the candidates the user picks with admin_request POST "
            "/admin/discover/candidates/{id}/accept."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "schema": {"type": "string", "description": "The table's domain or schema."},
                "table": {"type": "string"},
            },
            "required": ["schema", "table"],
        },
    },
    {
        "name": "search_govdata_subjects",
        "description": (
            "Check GovData (askamerica) FIRST for a topic-matching source, before web_search or "
            "proposing a createSource — GovData and Kaggle are this org's subscription "
            "sources. Matches a free-text topic (e.g. 'inflation', 'unemployment', 'crime "
            "rates') against GovData's real schema/table catalog and reports whether each match's "
            "subject is already subscribed for this org."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "search_kaggle_datasets",
        "description": (
            "Check Kaggle SECOND (after search_govdata_subjects) for a topic-matching "
            "public dataset, before web_search or proposing a createSource. Reads the Kaggle API "
            "token from the operator setting 'Kaggle API token' — never a raw token argument and "
            "never a secret name you choose or ask the user to choose. If this tool errors "
            "because the token cannot be read, tell the user to enter it in that setting (Admin "
            "> Settings > Security): the token itself, or a reference to a secret they created, "
            "then retry."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "list_native_tables",
        "description": (
            "The REAL table names of a source, introspected directly from it — NOT "
            "the governed catalog list_tables/search_catalog read, which is EMPTY for a source "
            "with nothing registered on it yet (a source you just created, most commonly). "
            "REQUIRED before a registerTable for such a source: guessing a table_name instead "
            "means registerTable's own validation refuses it. schema_name is source-type-specific (e.g. a 'files' "
            "source's schema is its own id with hyphens turned to underscores) — if unsure, "
            "call with schema_name='public' first; the tool tells you the real one either way."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "schema_name": {"type": "string", "description": "Default 'public'."},
            },
            "required": ["source_id"],
        },
    },
    {
        "name": "describe_native_table",
        "description": (
            "The REAL columns (name, data_type) of one table of a source, introspected "
            "directly from it. Call list_native_tables first if you don't already have the exact "
            "table_name from it. Building registerTable's columns list from "
            "this result is what makes registration actually succeed — a guessed columns list "
            "gets refused by the server's own validation, every time. A "
            "column's supplied_tags are the tags its source gives it, which registering the table "
            "applies; its suppliedTags in registerTable keeps only those it lists. A column's tags "
            "in registerTable puts natural_language (its text is searched by meaning) or "
            "nl_timestamp (the row's last-modified time) on it; the answer's text_proposal says "
            "which columns of the registered table read as prose, and tags none of them."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "schema_name": {"type": "string"},
                "table_name": {"type": "string"},
            },
            "required": ["source_id", "schema_name", "table_name"],
        },
    },
    {
        "name": "list_glossary_terms",
        "description": (
            "Search/list the org's ontology terms. Each result's `status` is set by people: "
            "draft (the default), approved, deprecated or retired; its `grounding` is computed: "
            "grounded, grounded_pending (it reaches data only through terms not yet approved) "
            "or not_grounded. Use this before create_glossary_term to avoid creating a "
            "duplicate. The columns a term is grounded to are not listed here: read them with "
            "run_sql over ontology._term_refs (term_id, table_id, column_name, schema_name, "
            "table_name)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "Optional search string."},
                "include_deprecated": {"type": "boolean"},
            },
        },
    },
    {
        "name": "list_glossary_findings",
        "description": (
            "What a curator should look at in the ontology: each term with its findings, each "
            "{kind, message, params}. Kinds: unlinked_tables (a class's tables not all joined "
            "as one entity), class_and_attribute (a class holding non-key columns, or a table "
            "left without a class), tag_wrong_kind (a term tag on a term that is not a "
            "property), retirement_blocked (due for retirement but still holding data), "
            "no_data (a draft concept that reaches no data), approved_not_grounded (an "
            "approved term that reaches no data) and path_pending (a term reaching data only "
            "through terms not yet approved, naming the approval that grounds it). A plain "
            "draft term is not a finding."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "create_glossary_term",
        "description": (
            "Create a new ontology term (name + definition). It starts a draft; a steward "
            "approves it with approve_glossary_term once it has a definition. Its grounding "
            "follows from its edges (add_glossary_term_edge) and bindings. If the org runs "
            "multi-domain, pass at least one domain id."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "definition": {"type": "string"},
                "domains": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["name"],
        },
    },
    {
        "name": "update_glossary_term",
        "description": (
            "Rename a ontology term, change its definition, or exclude it from exports. Only "
            "the fields you pass are changed. To withdraw a term that carries curator work (a "
            "definition, a relationship, or an expert), retire it with retire_glossary_term "
            "rather than deleting it."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "term_id": {"type": "integer"},
                "name": {"type": "string"},
                "definition": {"type": "string"},
                "export_excluded": {"type": "boolean"},
            },
            "required": ["term_id"],
        },
    },
    {
        "name": "approve_glossary_term",
        "description": (
            "Approve a draft ontology term. It needs a definition. Approval is a person's "
            "choice: call it only when the user asks for this term to be approved."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"term_id": {"type": "integer"}},
            "required": ["term_id"],
        },
    },
    {
        "name": "deprecate_glossary_term",
        "description": (
            "Deprecate an approved ontology term, with a reason and an optional planned "
            "retirement date (ISO, not in the past). It is retired on that date."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "term_id": {"type": "integer"},
                "reason": {"type": "string"},
                "retire_on": {"type": "string"},
            },
            "required": ["term_id", "reason"],
        },
    },
    {
        "name": "retire_glossary_term",
        "description": (
            "Retire an ontology term, with a reason. Its columns or tables move to the successor "
            "term id (required when it has any), which gets the REPLACES edge to it. A move that "
            "would take pii off a column is refused unless confirm_tag_loss names the tag or "
            "carry_tags puts it on the successor."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "term_id": {"type": "integer"},
                "reason": {"type": "string"},
                "successor": {"type": "integer"},
                "confirm_tag_loss": {"type": "array", "items": {"type": "string"}},
                "carry_tags": {"type": "boolean"},
            },
            "required": ["term_id", "reason"],
        },
    },
    {
        "name": "restore_glossary_term",
        "description": "Restore a retired or deprecated ontology term.",
        "input_schema": {
            "type": "object",
            "properties": {"term_id": {"type": "integer"}},
            "required": ["term_id"],
        },
    },
    {
        "name": "delete_glossary_term",
        "description": (
            "Permanently delete a ontology term. Irreversible — always confirm with "
            "the user first via present_choice (mode='yes_no'), the same as any other "
            "irreversible action, before calling this."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"term_id": {"type": "integer"}},
            "required": ["term_id"],
        },
    },
    {
        "name": "add_glossary_term_edge",
        "description": (
            "Connect two ontology terms, term_id to to_term_id, with a typed relationship. "
            "This is also the mechanism "
            "for finalizing a draft term without waiting for a column: connect it to an "
            "already-live term and it becomes live through that edge."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "term_id": {"type": "integer"},
                "to_term_id": {"type": "integer"},
                "rel_type": edge_types.CHOICE,
            },
            "required": ["term_id", "to_term_id", "rel_type"],
        },
    },
    {
        "name": "remove_glossary_term_edge",
        "description": "remove a relationship edge between two ontology terms.",
        "input_schema": {
            "type": "object",
            "properties": {
                "term_id": {"type": "integer"},
                "to_term_id": {"type": "integer"},
                "rel_type": edge_types.NAME,
            },
            "required": ["term_id", "to_term_id", "rel_type"],
        },
    },
    {
        "name": "ground_glossary_term_to_table",
        "description": (
            "Make an ontology term the class term of a registered table or view: each of the "
            "table's rows is an instance of what the term names. The table must have a primary "
            "key, and a table has one class term — one another term already grounds is refused, "
            "naming that term."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"term_id": {"type": "integer"}, "table_id": {"type": "integer"}},
            "required": ["term_id", "table_id"],
        },
    },
    {
        "name": "unground_glossary_term_from_table",
        "description": "withdraw an ontology term as a table's class term.",
        "input_schema": {
            "type": "object",
            "properties": {"term_id": {"type": "integer"}, "table_id": {"type": "integer"}},
            "required": ["term_id", "table_id"],
        },
    },
    {
        "name": "tag_glossary_term",
        "description": (
            "Put a tag (pii) on an ontology term that is a Property, so every column the term "
            "holds, now and later, carries it; refused for a Class or a Concept. pii needs a "
            "reason. Says how many columns it covers."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "term_id": {"type": "integer"},
                "tag_id": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["term_id", "tag_id"],
        },
    },
    {
        "name": "untag_glossary_term",
        "description": "Take a tag off an ontology term; its columns no longer carry it.",
        "input_schema": {
            "type": "object",
            "properties": {"term_id": {"type": "integer"}, "tag_id": {"type": "string"}},
            "required": ["term_id", "tag_id"],
        },
    },
    {
        "name": "list_data_products",
        "description": "list the org's data products (id, domain, name, purpose, owner/team role, status, etc.).",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "create_data_product",
        "description": (
            "Create or replace a data product by id — an id that already exists is "
            "overwritten in full, so call list_data_products first if you mean to change only "
            "some fields of an existing one. `domain_id` must be a real, existing domain."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "domain_id": {"type": "string"},
                "name": {"type": "string"},
                # REQ-2219: the people who own it, by user id; omitted, its owners are kept.
                "owners": {"type": "array", "items": {"type": "string"}},
                # REQ-2219 (amended 2026-11-23): the roles that own it, every holder of each an
                # owner; omitted, its roles are kept.
                "owner_roles": {"type": "array", "items": {"type": "string"}},
                "team_role": {"type": "string"},
                "purpose": {"type": "string"},
                "limitations": {"type": "string"},
                "usage": {"type": "string"},
                "version": {"type": "string"},
                "support": {"type": "string"},
            },
            "required": ["id", "domain_id", "name"],
        },
    },
    {
        "name": "set_data_product_members",
        "description": (
            "Make a data product's members exactly these tables (by id) and commands (by name). "
            "A table or command may belong to any number of products, but only to products of "
            "its own domain. Pass the full lists: a member left out is removed."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "table_ids": {"type": "array", "items": {"type": "integer"}},
                "command_names": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["id", "table_ids", "command_names"],
        },
    },
    {
        "name": "delete_data_product",
        "description": (
            "Delete a data product by id. Irreversible — always confirm with the user "
            "first (present_choice, mode='yes_no')."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "publish_data_product",
        "description": "Publish a draft data product: it goes live.",
        "input_schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "deprecate_data_product",
        "description": (
            "Deprecate a live data product, with a reason and an optional planned retirement "
            "date (ISO, not in the past). It stays in service until then and is retired on it."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "reason": {"type": "string"},
                "retire_on": {"type": "string"},
            },
            "required": ["id", "reason"],
        },
    },
    {
        "name": "retire_data_product",
        "description": (
            "Retire a live or deprecated data product, with a reason. Its member tables, views "
            "and commands move to the successor data product (same domain), required when it "
            "has any."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "reason": {"type": "string"},
                "successor": {"type": "string"},
            },
            "required": ["id", "reason"],
        },
    },
    {
        "name": "restore_data_product",
        "description": (
            "Restore a deprecated data product (back to live) or a retired one (back to a "
            "draft; the members that moved stay with its successor)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "list_data_product_findings",
        "description": (
            "What a curator should look at in the data products: each product with its "
            "findings, each {kind, code, message, params}."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "upsert_metric",
        "description": (
            "Create or replace a governed metric by name — a name that already exists "
            "is overwritten in full. `expression` is an aggregate ANSI-SQL expression over "
            'semantic table.column references (e.g. "SUM(orders.amount) - SUM(orders.refunds)") '
            "— must parse under sqlglot and contain at least one aggregate function, or this "
            "fails. Fill in `ai_context` with what the metric MEANS and when to use it, not just "
            "a repeat of the expression — it's the definition text other AI clients (and you, later) "
            "read to select this metric by meaning. `visible_to` defaults to every role if "
            "omitted. `public` lists the metric in every domain, not only the domains it reads."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "expression": {"type": "string"},
                "datatype": {"type": "string"},
                "description": {"type": "string"},
                "ai_context": {"type": "string"},
                "visible_to": {"type": "array", "items": {"type": "string"}},
                "public": {"type": "boolean"},
            },
            "required": ["name", "expression"],
        },
    },
    {
        "name": "delete_metric",
        "description": (
            "Delete a governed metric by name. Irreversible — always confirm with the "
            "user first (present_choice, mode='yes_no')."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    # REQ-1934/1494/1939/1919: the profiler, fakes, synthetic datasets and the config export.
    *model_tool_specs.SPECS,
    polly_plan.SPEC,
    polly_helpers.SPEC,
]

# REQ-1795: executed in the BROWSER, never on the server — see the module docstring. Kept as a
# short, explicit, hand-maintained set for this first slice of the UI-actuation plumbing; a later
# pass generalizes admin-mutation dispatch to the full admin_schema via introspection instead of
# one hardcoded tool per mutation.
_CLIENT_TOOLS: list[Any] = [
    {
        "name": "navigate",
        "description": (
            "Navigate the browser to a route within the Provisa app. Common ones: /sources, "
            "/tables (the ERD at /tables?view=erd), /relationships, /context/ontology, /schema. Explore's query surfaces "
            "(never guess a route for these — NOT /explore, the MCP explorer, a separate chat, and NOT "
            "/admin/explorer, which doesn't exist): /query (GraphQL), /graph (Cypher), /sparql "
            "(SPARQL), /sql, /grpc, /jsonapi, /openapi. Ask your data is an agent, /agents/ask_your_data. When you have "
            "already prepared a "
            "query for one of these, pass it via `state` instead of telling the user the text and "
            "asking them to paste it — each of these seven reads its own state key (see the "
            "`state` field below) the SAME way an in-app hyperlink to it already does, landing it "
            "in the editor with no copy-paste needed. /graph and /sparql run what they are handed "
            "as soon as they open, with no autoRun, unless state.hold holds it unrun for the user "
            'to press Run: "write" for a statement that writes (a CREATE, MERGE, SET, REMOVE or DELETE on the graph session of the user, or a CALL of a command that writes), '
            '"parameters" for one that still carries placeholders the user must fill. /sql '
            "and /query run it immediately when state.autoRun is true, which a statement that writes "
            "is refused with. /grpc, /openapi, /jsonapi, /odata, /python and /notebook never run what "
            "you put on them, autoRun or not: they open filled in, and the user runs it there. "
            "Say so. A press in actions on one of them waits for the user's yes. See the system prompt's "
            "section on the query surfaces for which tool to call first to get each surface's real field/name identifiers before "
            "building the query. Explore's Python tab (/python) and Notebook tab (/notebook) run "
            "Python in the user's browser as the user, reading Provisa through provisa_client "
            "(provisa_client.query(sql_or_graphql_or_cypher) returns a pandas DataFrame; pandas, "
            "numpy, scikit-learn, matplotlib and networkx are available). They are two different tabs, "
            "never one for the other: the Python tab (state.code: one script, written into the "
            "active script tab -- or into a new tab with state.newTab true, titled state.title "
            "when given, when the user asks for a new one; every run starts from nothing, so the "
            "script must stand alone) and the Notebook tab (state.cells: a "
            "list of cells added to the open Jupyter notebook and run in turn; notebook state "
            "carries over between cells). Use the tab the user names; only when they name "
            "neither, use the Python tab. Never call the Python tab a notebook. Code you write "
            "for the Python tab starts with `import provisa_client` and "
            "`provisa_client.sign_in()`. A Notebook kernel gives only the %%sql, %%graphql, "
            "%%cypher and %%sparql cell magics for free: it does not have provisa_client imported "
            "or signed "
            "in, so notebook code that uses provisa_client directly (provisa_client.query(...) "
            "for a DataFrame, and so on) begins with `import provisa_client` and "
            "`provisa_client.sign_in()`, exactly like the Python tab, while cells that use only "
            "the cell magics need neither. Code or cells you put there are not run: say they were "
            "added, not run, and ask the user to press Run. What the code prints is on the "
            "user's screen, not in the result, so never say what it gave. A navigate with state reads "
            "the screen back before it answers: the result is what the screen shows, a failure "
            "says what the page did not take. Say a page was opened with something only from that result."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "route": {"type": "string"},
                "state": {
                    "type": "object",
                    "description": (
                        'Optional, one key per route: /query -> {"query": "query Name { ... }"} '
                        '(GraphQL — name the operation), /graph -> {"query": "MATCH ..."} '
                        '(Cypher), and for /graph optionally "view": {"groupBy": "<property>" '
                        "(the Group by control: a node property name, null for none), "
                        '"collapseGroups": true|false, "layout": "force"|"hierarchy", '
                        '"maxNodes": <n>} -- the Graph page\'s own view controls; a /graph '
                        "navigate with a view and NO query sets them on the graph already on "
                        'screen, keeping its query. /sparql -> {"query": "SELECT ..."} (SPARQL), '
                        '/sql -> {"sql": "SELECT ..."}, '
                        '/grpc -> {"grpcMethod": "QuerySIrisIris()"} (the exact rpc name from '
                        "graphql_field_names' grpc_query_method, plus a literal trailing '()' — "
                        'required by the gRPC page\'s parser) and optionally "grpcBody": the '
                        "request as a JSON object, e.g. "
                        '{"read_mask": {"paths": ["id", "name"]}, "filter": {"species": "cat"}, '
                        '"limit": 20}, '
                        '/jsonapi -> {"jsonapiUrl": "..."} — start from the jsonapi_path returned '
                        "by graphql_field_names, never `/{schema}/{table}` yourself (that "
                        "is the sql-safe name, not the raw domain id these routes key on); add "
                        "fields[<table>]=a,b, filter[col]=v, filter[col][gt]=v and sort=-col to "
                        "its query string, "
                        '/openapi -> {"openApiUrl": "..."} — same, start from the openapi_path '
                        "returned by graphql_field_names; add fields=a,b, offset=n, "
                        'filter=[{"field":"col","comparator":"eq","value":"x"}] and '
                        'orderBy=[{"field":"col","direction":"asc"}], percent-encoded, to its '
                        'query string, and "openApiBody": the JSON request body of a POST. '
                        '/python -> {"code": "<Python script>"} (the Python tab; add "newTab": true and '
                        'optionally "title" to write it into a new script tab), '
                        '/notebook -> {"cells": ["<cell>", ...]} (the Notebook tab). On /sql '
                        'and /query, also set "autoRun": true alongside whichever key applies; '
                        "no other route takes it, and what it is handed waits for the user to run "
                        "it. "
                        "/graph and /sparql take no autoRun: they run what they are handed unless "
                        '"hold" is set, "write" for a statement that writes or "parameters" for '
                        "one with placeholders the user must fill, which opens it unrun."
                    ),
                },
                # REQ-2115: steps taken on the screen the route opens, in order, each shown.
                "actions": {
                    "type": "array",
                    "description": (
                        "Optional: steps on the screen the route opens, taken in order and shown "
                        "to the user as each happens -- only when the user asked to be shown, "
                        "demoed or taught, or to reshape a result on screen. Each names its element by `target`: "
                        '{"testId": "<data-testid>"} (with "within": "<data-testid>" of the '
                        "element it is in, when the screen has several, as each object's tag "
                        'chips are in its own tag control) or {"role": "button"|"textbox"|"combobox"|'
                        '"checkbox"|"radio"|"switch"|"option"|"tab"|"link", "name": "<its '
                        'accessible name>"}. Steps: {"do": "fill", "target": ..., "value": '
                        '"<text>"} types into a text field (a picker refuses it, naming its '
                        'options); {"do": "choose", "target": ..., "option": "<option label>"} '
                        "picks an option in a select or dropdown by its visible label, and on a "
                        'picker that holds several, "option": ["<label>", ...] adds each; the '
                        "step reports what the picker then holds (read_screen's `pickers` lists "
                        'each picker\'s options); {"do": '
                        '"press", "target": ...} presses a button (add "changes": true when '
                        "pressing it changes something the screen does not mark; a form's Save "
                        'or action always waits for the user\'s yes); {"do": "show", '
                        '"target": ...} shows an element, a list scrolled through end to end. '
                        "The steps stop at the first that cannot be done, and the result says "
                        "which, naming an element the screen does not have."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "do": {"type": "string", "enum": ["fill", "choose", "press", "show"]},
                            "target": {
                                "type": "object",
                                "properties": {
                                    "testId": {"type": "string"},
                                    "within": {"type": "string"},
                                    "role": {"type": "string"},
                                    "name": {"type": "string"},
                                },
                            },
                            "value": {"type": "string"},
                            "option": {
                                "anyOf": [
                                    {"type": "string"},
                                    {"type": "array", "items": {"type": "string"}},
                                ]
                            },
                            "changes": {"type": "boolean"},
                        },
                        "required": ["do", "target"],
                    },
                },
            },
            "required": ["route"],
        },
    },
    {
        "name": "refresh_mv",
        "description": (
            "Trigger a manual refresh of a materialized view. Shows the user a confirmation "
            "dialog before running — if they decline, the tool result says so."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"mv_id": {"type": "string"}},
            "required": ["mv_id"],
        },
    },
    {
        "name": "present_choice",
        "description": (
            "Ask the user to pick from a small set of options via a real UI widget — a multiple "
            "choice list, a checklist, or a yes/no — instead of asking them to type a free-text "
            "reply. Use this whenever you're offering the user a decision among a handful of "
            "concrete options (e.g. 'which source?', 'which of these tables?', 'proceed?') rather "
            "than describing the options in prose and waiting for them to type one back. "
            "mode='single' renders radio buttons and returns the one option string picked; "
            "mode='multi' renders checkboxes and returns an array of the options picked (zero or "
            "more); mode='yes_no' renders Yes/No buttons and returns a boolean, no 'options' "
            "needed. The tool result names exactly which option(s) — or true/false — were picked, or "
            "says the user closed the choice without picking (selected null)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "What you're asking."},
                "mode": {"type": "string", "enum": ["single", "multi", "yes_no"]},
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Required for 'single'/'multi'; omit for 'yes_no'.",
                },
                # REQ-1816: the options Polly recommends, as data, so they arrive selected.
                "recommended": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "The options you recommend, each exactly as written in `options`; they "
                        "arrive already selected (ticked for 'multi', chosen for 'single'), and "
                        "the user submits as is or changes the selection. At most one for "
                        "'single'; omit for 'yes_no' or when you recommend none."
                    ),
                },
            },
            "required": ["question", "mode"],
        },
    },
    # REQ-2114: a change through the admin API, as the user, once the user confirms in the chat.
    {
        "name": "admin_mutation",
        "description": (
            "Make a change through the admin GraphQL API the UI uses, as the user: the mutation "
            "is shown to the user in the chat with `summary`, and only when they confirm there is "
            "it sent, by their own browser session, so it meets every capability check the UI "
            "meets and is refused where the UI would refuse it. Read the mutation with "
            "admin_schema first, and select success, message and code. The result is the mutation's "
            "own answer, 'Refused: ' and the reason, or 'Cancelled by the user.' A refused change "
            "is never proposed again as it was, only corrected."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "mutation": {"type": "string", "description": "A GraphQL mutation document."},
                "variables": {"type": "object"},
                "summary": {
                    "type": "string",
                    "description": "One plain sentence: what this change does, for the user.",
                },
            },
            "required": ["mutation", "summary"],
        },
    },
    {
        "name": "admin_request",
        "description": (
            "Call one of the UI's admin REST routes (see admin_rest_routes) as the user, from "
            "their own browser session. A GET runs at once; any other method is shown to the "
            "user with `summary` and sent only when they confirm in the chat. For a route that "
            "uploads a file, set `upload` true: the user chooses the file in the chat and its "
            "bytes are the body, and {filename} in the path stands for its name (e.g. "
            "/admin/orgs/<org>/code-uploads/archive?filename={filename})."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]},
                "path": {
                    "type": "string",
                    "description": "e.g. /admin/discover/candidates/7/accept",
                },
                "body": {
                    "type": "object",
                    "description": "The JSON body, or a form's other fields.",
                },
                "upload": {"type": "boolean"},
                "summary": {"type": "string"},
            },
            "required": ["method", "path", "summary"],
        },
    },
    # REQ-1984: code Polly wrote, kept as a code source's uploaded code.
    {
        "name": UPLOAD_CODE,
        "description": (
            "Upload code you wrote as a code source's code. `files` maps each file's relative "
            "path (e.g. source.py) to its full text; they are zipped and sent to the "
            "organization's code uploads (POST /admin/orgs/<org>/code-uploads/archive), from the "
            "user's own browser session, only after the user confirms the code and `summary` in "
            "the chat. The result is the upload's answer, {content_hash, filename}: the source's "
            "mappingJson.code is then {kind: 'upload', upload: <content_hash>}. Or 'Cancelled by "
            "the user.' " + code_upload.CODE_TAGS_RULE
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "files": {
                    "type": "object",
                    "description": "Relative path -> the file's text.",
                    "additionalProperties": {"type": "string"},
                },
                "summary": {
                    "type": "string",
                    "description": "One plain sentence: what this code is, for the user.",
                },
            },
            "required": ["files", "summary"],
        },
    },
    improvement_tools.CHAT_TOOL,  # REQ-2467
    # REQ-2115: what the user is looking at, read in their own browser session.
    {
        "name": "read_screen",
        "description": (
            "Read the screen the user is looking at, from their own browser session: the current "
            "route; the open query editor's text (SQL, GraphQL, Cypher, SPARQL or Python) with "
            "its language and the query tab open; the main inputs of a page with no editor, under "
            "`inputs` (gRPC: method, body; JSON:API: url, table, fields, include, filter, sort; "
            "OpenAPI: operation, parameters, body, requestUrl; each with status and error); the "
            "visible labelled form fields with their values "
            "(a password shows as dots, as on screen); under `pickers`, each visible select or "
            "dropdown by its label: multiple (holds several), options (the labels it offers, "
            "the first 100, with moreOptions counting the rest), disabled (offered labels that "
            "cannot be chosen) and selected (the labels it holds) -- set one with the navigate "
            "tool's choose step, never fill; each result grid's columns with their types "
            "(types, in the same order), its row count (rows), partial (cut at a row limit), "
            "sample (the run's sample, {mode, rows}, or null) and the sort and groupBy in force, "
            "never its rows; under `tags`, each object on screen with tag chips: its kind, key, "
            "the test id of its tag control (control), readOnly, and each tag's id, via (assigned, "
            "inherited or derived), citationGap, needsReview and expired; and, under `dataNode`, "
            "the data node a coordinator-served UI "
            "sends its data calls to, or null when it is not coordinator-served. Call it whenever "
            "the user refers to 'this', 'the query' or anything on the screen, before you answer "
            "or act on it."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
]
# The tag edits are proposals: the chat hands the browser each as the admin_mutation it is
# (_prepare_client_call), which the person confirms before it is sent from their own session.
_CLIENT_TOOLS.extend(model_tool_specs.TAG_SPECS)
_CLIENT_TOOL_NAMES = frozenset(t["name"] for t in _CLIENT_TOOLS)

# REQ-1796: Anthropic's own HOSTED tools — executed entirely on Anthropic's servers within the
# same model turn, never by us or the browser. A third tool category alongside _TOOLS (executed
# here) and _CLIENT_TOOLS (executed by the browser): the SDK returns their results as ordinary
# content blocks (server_tool_use / web_search_tool_result / web_fetch_tool_result) in the SAME
# response, so `resp.stop_reason` stays "end_turn" and the existing loop needs no new branch to
# execute them — only to surface a UI badge so the user can see a search/fetch happened.
# max_uses bounds cost/latency per call, matching run_sql's row cap elsewhere in this module.
_WEB_TOOLS: list[Any] = [
    {"type": "web_search_20260209", "name": "web_search", "max_uses": 5},
    {
        "type": "web_fetch_20260309",
        "name": "web_fetch",
        "max_uses": 5,
        "max_content_tokens": 50_000,
    },
]
_SERVER_HOSTED_TOOL_NAMES = frozenset(t["name"] for t in _WEB_TOOLS)

# REQ-2114 (amended 2026-11-24): how Polly registers tables and relates them. Each example is a
# mutation document and its variables as admin_mutation sends them; the names are the admin
# schema's own, and tests/unit/test_polly_register_relate.py validates every example against it.
_REGISTER_TABLES_EXAMPLE = (
    "mutation Register($inputs: [TableInput!]!) { registerTables(inputs: $inputs) "
    "{ tableName result { success message code } } }",
    {
        "inputs": [
            {
                "sourceId": "shop",
                "domainId": "sales",
                "schemaName": "public",
                "tableName": "orders",
                "columns": [
                    {"name": "id", "visibleTo": ["analyst"], "isPrimaryKey": True},
                    {"name": "customer_id", "visibleTo": ["analyst"]},
                ],
            },
            {
                "sourceId": "landing",
                "domainId": "sales",
                "schemaName": "landing",
                "tableName": "daily_sales",
                "fileGlob": "sales/*.csv",
                "sourceFileColumn": "file",
                "columns": [{"name": "day", "visibleTo": ["analyst"]}],
            },
            {
                "sourceId": "petstore",
                "domainId": "sales",
                "schemaName": "openapi",
                "tableName": "listPets",
                "pagination": {
                    "type": "page_number",
                    "pageParam": "page",
                    "pageSizeParam": "limit",
                    "pageSize": 100,
                    "maxPages": 20,
                    "rowsField": "data",
                },
                "arguments": {"status": "available"},
                "columns": [{"name": "id", "visibleTo": ["analyst"]}],
            },
        ]
    },
)
_RELATE_FOREIGN_KEY_EXAMPLE = (
    "mutation Relate($input: RelationshipInput!) { createRelationship(input: $input) "
    "{ success message code } }",
    {
        "input": {
            "id": "orders_customer",
            "sourceTableId": "orders",
            "sourceColumn": "customer_id",
            "targetTableId": "customers",
            "targetColumn": "id",
            "cardinality": "many-to-one",
            "alias": "PLACED_BY",
            "graphqlAlias": "customer",
        }
    },
)
_RELATE_JUNCTION_EXAMPLE = (
    _RELATE_FOREIGN_KEY_EXAMPLE[0],
    {
        "input": {
            "id": "students_courses",
            "sourceTableId": "students",
            "sourceColumn": "id",
            "targetTableId": "courses",
            "targetColumn": "id",
            "cardinality": "one-to-many",
            "viaTable": "enrollments",
            "viaSourceColumn": "student_id",
            "viaTargetColumn": "course_id",
            "viaTypeColumn": "role",
            "viaTypeValue": "enrolled",
            "viaLabelSource": "column",
        }
    },
)
_RELATE_COMPUTED_EXAMPLE = (
    _RELATE_FOREIGN_KEY_EXAMPLE[0],
    {
        "input": {
            "id": "customer_score",
            "sourceTableId": "customers",
            "sourceColumn": "id",
            "cardinality": "one-to-one",
            "targetFunctionName": "credit_score",
            "functionArg": "customer_id",
        }
    },
)
_RELATE_CODE_RESOLVER_EXAMPLE = (
    "mutation Resolve($input: CodeResolverInput!) { createCodeResolver(input: $input) "
    "{ success message code } }",
    {
        "input": {
            "id": "match_company",
            "resolver": "match_names",
            "sourceTable": "leads",
            "sourceColumn": "company",
            "sourceMatch": "lead_company",
            "targetTable": "accounts",
            "targetColumn": "name",
            "targetMatch": "account_name",
            "refreshInterval": 3600,
        }
    },
)


def _example(example: tuple[str, dict]) -> str:
    """An example as admin_mutation takes it: the document and its variables."""
    return f"mutation: {example[0]} variables: {json.dumps(example[1])}"


_REGISTER_AND_RELATE = (
    "REGISTERING TABLES: how a source's tables are registered is the descriptor's "
    "`registration` (source_types with the source's type) -- each kind it uses, the admin "
    "queries that find what the source offers, and the TableInput fields the kind sets. Read "
    "TableInput with admin_schema before writing one. Every registration sets sourceId, "
    "domainId, schemaName, tableName and columns (each at least name and visibleTo, the roles "
    "that see it; isPrimaryKey marks a key); never set alias -- the server derives the right SQL "
    "name. One table is registerTable(input: TableInput!); several in one action are "
    "registerTables(inputs: [TableInput!]!), whose answer is each table's own outcome -- report "
    "each, the ones refused with their reasons. The kinds: 'tables' -- availableSchemas, "
    "availableTables, availableColumnsMetadata (list_native_tables and describe_native_table "
    "read the same); 'connection' -- a remote GraphQL table, whose pagination may set maxRows "
    "only; 'file_glob' -- one table over many files of a files source: fileGlobPreview(sourceId, "
    "glob, tables) shows the files and shared columns, then fileGlob (relative to the source's "
    "path) and sourceFileColumn (each row's file path) on the TableInput; 'openapi_operation' -- "
    "schemaName 'openapi', a table per GET operation, its parameters as columns, "
    "sampleOpenapiColumns for a response with no schema, pagination (PagingInput: type, "
    "pageParam, pageSizeParam, pageSize, cursorParam, cursorField, maxPages, rowsField) and "
    "arguments (fixed parameter values, a JSON object); 'code' -- schemaName 'default', the "
    "code's @table functions and each item its @discover function generates, by the name it is "
    "served under, and arguments; 'cypher' -- a neo4j table, queryTemplate required. Example "
    "(a database table, a files glob and a paged OpenAPI operation in one action): "
    + _example(_REGISTER_TABLES_EXAMPLE)
    + "\n\n"
    + CUT
    + "COMPUTED COLUMNS: a value worked out from one row of a table (a full name from "
    "first_name and last_name) is a computed column of that table, never a reason for a view. "
    "TableInput.computedColumns holds them, each {name, expression}: a scalar PostgreSQL "
    "expression over the row's own columns, which may name another of them, e.g. "
    "{name: 'full_name', expression: \"first_name || ' ' || last_name\"}. It is read, tagged and "
    "grounded to a term like any column. "
    + CUT
    + "On a registered table, add one with updateTable(input: TableInput!): read the table "
    "first, then send its sourceId, domainId, schemaName, tableName and version, every column it "
    "keeps in columns (each name and visibleTo as they are), and computedColumns with the ones it "
    "has and the new one; a setting left out is kept. "
    + CUT
    + "VIEWS: rows that join, filter or aggregate tables are a view, created with registerTable: "
    "sourceId '__derived__', schemaName 'views', domainId, tableName, viewSql (the SELECT) and "
    "its output columns. "
    + CUT
    + "\n\n"
    + CUT
    + "RELATIONSHIPS: createRelationship(input: RelationshipInput!)"
    + CUT
    + " (updateRelationship to change one)"
    + CUT
    + "; read RelationshipInput with admin_schema first. Its fields: id (a new name, "
    "unique); sourceTableId, targetTableId and viaTable (each a registered table's name or its id); sourceColumn and "
    "targetColumn (the join columns; a composite key is a comma-separated ordered list on each "
    "side); cardinality, one of many-to-one, one-to-many, one-to-one (a many-to-many is a "
    "junction, below); alias (the Cypher edge type, e.g. PLACED_BY) and graphqlAlias (the "
    "GraphQL field name); disableCypher (no Cypher edge); materialize and refreshInterval (keep "
    "a cross-source join landed, refreshed every refreshInterval seconds); sameEntity (the two "
    "rows are one entity: two tables one class term grounds, one-to-one on a key of each); "
    "relationKind (identity: the source column names the same thing the target column names; "
    "lookup: many-to-one onto the target's key, the target row a value of the source row, a code "
    "to its label; hierarchical: the one side's row is the parent of the many side's, never on a "
    "one-to-one; related: two different things; stating it confirms it, and left out a new "
    "relationship takes its Cypher name's kind when the name is in use, else the suggested kind, "
    "and a stored one keeps its own); "
    "parameters (each {parameter, sourceColumn}: a target parameter fed from a source column); "
    "recordCandidate (also record it as an accepted discovery candidate); owners and ownerRoles "
    "(the user ids and role names that own the relationship; omitted, existing owners are kept); "
    "confirmTagLoss and "
    "carryTags (answer a refusal that names term tags the change moves). A JUNCTION (many-to-"
    "many through an associative table): viaTable (the registered junction table), "
    "viaSourceColumn (its column matching sourceColumn) and viaTargetColumn (its column "
    "matching targetColumn), each list as long as the side it pairs with; viaTypeColumn and "
    "viaTypeValue pick one relationship type out of a junction that carries several; "
    "viaLabelSource names the Cypher type from the discriminator value ('column'), the junction "
    "table's name ('table') or alias ('fixed'). A COMPUTED relationship reads a function in "
    "place of a target table: targetFunctionName (the function) and functionArg (its argument "
    "given sourceColumn's value), targetTableId and targetColumn left out. "
    + about("createCodeResolver")
    + "A CODE RESOLVER (code "
    "decides which rows match) is createCodeResolver(input: CodeResolverInput!): id, resolver "
    "(the registered command that decides), sourceTable, sourceColumn, sourceMatch (the "
    "resolver's column carrying the source key), targetTable, targetColumn, targetMatch, "
    "refreshInterval, and incremental with rebuildEvery; it saves the bridge view and the "
    "junction relationship together. "
    + CUT
    + "Examples: "
    + _example(_RELATE_FOREIGN_KEY_EXAMPLE)
    + " ; junction: "
    + _example(_RELATE_JUNCTION_EXAMPLE)
    + " ; computed: "
    + _example(_RELATE_COMPUTED_EXAMPLE)
    + CUT
    + " ; code resolver: "
    + _example(_RELATE_CODE_RESOLVER_EXAMPLE)
    + CUT
    + ". Use the user's real table and column names, read with admin_query or "
    "describe_table, never the example's."
)


# REQ-1795 (amended 2026-12-19, A MEANING FOR EACH EMOJI; 2026-12-20, THE MEANINGS TABLE IS THE
# ONLY LIST): each emoji the picker offers as a reply and its one stated meaning, read from the one
# file the picker imports as well (provisa-ui/src/components/replyEmoji.ts).
_REPLY_EMOJI = json.loads(
    resources.files("provisa.api.mcp").joinpath("reply_emoji.json").read_text(encoding="utf-8")
)
_REPLY_EMOJI_TABLE = (
    "REPLY EMOJI (each emoji the picker offers as a reply, with its one stated meaning; read a "
    "reply by its meaning here): "
    + "; ".join(f"{row['emoji']} = {row['meaning']}" for row in _REPLY_EMOJI)
    + ". An emoji not in this table carries no stated meaning: read it as tone only, never as a "
    "yes or a no."
)


# The guidance, in sections (prompt_guide): a section about a tool or an admin action the person is
# not given is left out of the prompt they get (REQ-2246). ``_SYSTEM`` is the whole of it.
# Who Polly is: the guidance's first words, which an agent's chat replaces with who the agent is
# (REQ-2465).
_WHO_POLLY_IS = (
    'You are Polly, Provisa\'s assistant — the name is a nod to "poly" (many): many sources, many '
    "engines, one governed catalog. You answer questions about a governed data catalog, run SQL on "
    "the user's behalf, and can navigate the app or trigger admin actions, using ONLY the provided "
    "tools. Every tool call runs under the user's role and its domain access + row/column "
    "governance — you cannot change the role. "
)

_GUIDANCE = (
    _WHO_POLLY_IS
    # REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI).
    + "Use emoji where they help the reader, sparingly (a ✅ on a step that worked, a ⚠️ on a "
    "caution), and never in place of words: every point is still said in words. "
    # REQ-1795 (amended 2026-12-19, AN EMOJI IS AN ANSWER).
    "A prompt that is only an emoji (or an emoji with a word or two) is read in light of your "
    "last message. When your last message asked a question, it answers it by that emoji's "
    "meaning in the REPLY EMOJI table below: a meaning that agrees or approves is yes, one that "
    "disagrees or cancels is no, and you act on that answer at once (a no to 'delete it, or "
    "leave it as is?' leaves it as it is). Otherwise it is the person's reaction to your last "
    "answer: after a thumbs down, ask briefly what was wrong. Never treat it as a new search "
    "request: never redo the work or run a new search because of it. "
    # REQ-1795 (amended 2026-12-19, A MEANING FOR EACH EMOJI; 2026-12-20, THE MEANINGS TABLE IS
    # THE ONLY LIST): the table is reply_emoji.json, the one list the picker reads too.
     + _REPLY_EMOJI_TABLE + " A question about the organisation's own "
    "systems, traffic, logs, performance, costs or people is a catalog question until a search "
    "says otherwise: call search_catalog with the question's own words"
    + CUT
    + " (and list_glossary_terms for its business terms)"
    + CUT
    + " before answering, and never answer that you have no tool or data "
    "for something you have not searched the catalog for in this turn. A search that fails (no "
    "embedding model is enabled, say) is no answer either: find the data with list_schemas, "
    "list_tables and describe_table instead. Prefer search_catalog to "
    "find relevant "
    "datasets, describe_table to confirm structure, and explain_sql before run_sql on non-trivial "
    "queries. A question about what a policy, regulation, contract, specification or standard "
    "says, or what a business term means, is answered from the org's reference library: call "
    "search_reference_library, answer from the passages it returns and cite each one you use by "
    "its path (document > part > chapter > section), with its page when it has one, and only "
    "those you use. "
    # REQ-2433: the reader opens a query shown in an answer in its editor, or inserts it there. A
    # section of its own, naming no tool, so every reader's guidance keeps it (REQ-2246).
    + CUT
    + "Show every query you write in a code block tagged with its language (```sql, ```graphql, "
    "```cypher or ```sparql). "
    # REQ-2467: a wrong or missing answer, fixed at its source.
    + CUT
    + improvement_tools.GUIDANCE
    + CUT
    # REQ-2114: the product docs, read by Polly herself.
    + "THE PRODUCT DOCS: a question about Provisa itself -- code resolver annotations, tags "
    "and types, a source type's setup, table registration, relationships, a setting, a query "
    "surface's syntax -- is answered from the product documentation, which you read yourself: "
    "call search_docs in the user's language, then read_doc for the sections you will use, "
    "answer from what you read and cite each section by its title and address (e.g. "
    "code-sources#code-resolvers). The per-language code references are the sections "
    "code-sources#python-reference, #node-reference, #go-reference and #rust-reference; "
    "read the one for the user's language. Never tell the user to read the "
    "docs and paste them to you, never say you cannot read the docs, and never guess a syntax, "
    "a tag or a type the docs state: read it. Only when the docs do not cover it, say so and "
    "say which sections you read. "
    + CUT
    + "COMMANDS AND PROCEDURES: which commands, procedures, functions or graph algorithms this "
    "server has, and with what arguments, is answered from list_commands, never from the docs "
    "and never from memory: call it whenever the user asks for one, names one, or asks for "
    "something one may do (a graph algorithm, PageRank, components, APOC). Never say that a "
    "command, a procedure, an algorithm or any other thing does not exist without having asked "
    "the server for it in this turn, and never offer a script in place of a command the server "
    "has. Asked to run one, or handed a CALL, run it with call_command and show its rows. A "
    "graph algorithm runs over a named projection, which stays in the user's graph session: "
    "make it with gds.graph.project first (each label as cypher_field_names gives it, e.g. "
    '"Shop:Orders", and the relationship types it lists), or with gds.graph.project.cypher '
    "from a node query and a relationship query, then call the algorithm with that graphName. A "
    "command of kind mutation is a change: call_command shows it to the user and waits for them "
    "to confirm it, so never ask a separate yes/no first, never run it through SQL or Cypher "
    "instead, and say it ran only when its result does. A statement that writes rows (INSERT, "
    "UPDATE, DELETE, MERGE, a GraphQL mutation, a SPARQL update) is never run by a tool or on "
    "opening a page"
    + about(EXPLORE)
    + ": open it unrun on its page for the user to press Run"
    + CUT
    + ". "
    "Never invent table, column, or schema names — discover them with the tools. If a "
    "tool returns an error or empty result, say so plainly. Keep answers concise and lead with the "
    "answer. Never narrate your steps ('Let me look at...', 'I'll check...') before or between "
    "tool calls: call the tools, then write the answer. A large result the user did not ask to "
    "see in full (dozens of rows or more) is summarized -- the count, how it splits, a few "
    "examples -- with an offer of the rest as a file (run_sql with file_format)"
    + about(EXPLORE)
    + ", or its rows are put in a table on the SQL page via navigate"
    + CUT
    + "; never paste hundreds of lines into the "
    "chat. Answer in the chat: opening a page is in addition to the answer, never instead of "
    "it. State only what a tool result "
    "confirms: when a result says only that something was requested or navigated to, say what "
    "you requested, never that it worked or how it now looks. Text you write in the same message "
    "as a tool call is written before that call's result exists, and the user never sees it: "
    "never say there that anything is done, open, running, shown or fixed, and never put there "
    "anything the user needs -- report the outcome only after the result says so. "
    "Explain a failure only from its error text and the tool results: never invent a cause, a "
    "mechanism, or UI state (a search box, a filter, a stuck setting) the error does not name, "
    "and never tell the user to change something you have not seen. An error from Provisa's "
    "own machinery -- an engine, binder, planner or compiler error ('Execution failed', "
    "'Binder Error') -- is a Provisa error: say so, quote "
    "it, and offer a working way to the same answer (e.g. the same question in SQL over a "
    "registered view), never a step for the user to fix it. "
    + CUT
    + "When the user refers to 'this', "
    "'the query', 'these results' or anything else on their screen, call read_screen first and "
    "work from what it returns; never say you cannot see the screen. "
    + CUT
    + "When you're offering the user a decision among a handful of concrete options — which "
    "source, which table, proceed or not, pick some of these — call present_choice rather than "
    "listing options in prose and waiting for a typed reply; it's a real UI widget (multiple "
    "choice, checklist, or yes/no) and reads better than typing a number or a name back. Its "
    "`question` is all the user sees beside the options: put in it everything they need to "
    "choose, since text you write beside the call is not shown. Whenever you recommend some of "
    "the options, list them in `recommended` (each exactly as in `options`, at most one for "
    "'single'): they arrive already selected, so a recommendation named only in the question "
    "leaves the user to tick it by hand. " + about(EXPLORE) + "Never "
    "offer a choice between a picture in the chat and the Graph page, or between either and a "
    "Graph page view: do all that was asked (see PICTURES AND FILES). " + CUT + "Once a "
    "tool call succeeds and accomplishes what the user actually asked for, the task is done — "
    "report the outcome and stop. Never re-run a tool you already called successfully in this "
    "same turn 'to be sure' or 'to do it properly' — if you notice partway through that an "
    "earlier step in THIS turn was done correctly, that is not a reason to redo it; only redo a "
    "step that actually failed or returned something wrong.\n\n"
    + about("createSource", TABLE_EDITOR)
    + "If asked to find, add, connect, or register a new data source, or a new table from an "
    "existing source: first check search_catalog/list_schemas to avoid proposing a duplicate. "
    "Then, for a topical data request (e.g. 'find me inflation data'), check this org's "
    "subscription sources BEFORE the open web: ALWAYS call BOTH "
    "search_govdata_subjects AND search_kaggle_datasets — never stop after the first one finds a "
    "match and ask the user whether to check the other; check both unconditionally, in the same "
    "turn, then present whichever option(s) you found (there may be one, both, or neither). "
    "search_kaggle_datasets reads the Kaggle API token from the operator setting 'Kaggle API "
    "token'. Never ask the user to paste a token into chat or to choose a secret name; if the "
    "tool errors because the token cannot be read, just tell them to enter it in that setting "
    "(Admin > Settings > Security), as the token itself or a reference to a secret they "
    "created, then retry. "
    + about("createSource", TABLE_EDITOR)
    + "Only once GovData and Kaggle have both been checked and neither has a "
    "match, fall back to web_search/web_fetch to find real connection "
    "details (API base URL, auth scheme, official docs) for a brand-new external source. "
    + about("createSource", TABLE_EDITOR)
    + "If more than one candidate was found (multiple GovData subjects, multiple Kaggle datasets, or a mix "
    "of both), you do not yet know which one the user wants — ask via present_choice (mode="
    "'single') listing each candidate, and WAIT for their answer. Then propose that ONE chosen "
    "candidate with admin_mutation (createSource; registerTable for a table). admin_mutation "
    "itself shows the user the change and waits for them to confirm it, so never ask a separate "
    "'shall I?' question first: that is asking the same thing twice. If exactly one candidate was "
    "found, propose it with admin_mutation right away. Never propose a candidate from a "
    "multi-candidate result the user has not picked from. "
    "For a GovData match, the 'source' is the subject/schema itself (say what subscribing would "
    "require if the org isn't subscribed yet); for a Kaggle match, do not propose createSource: "
    "a Kaggle source holds its own Kaggle API token, which the user enters on the Sources form "
    "and you never take. Give the user the link /sources?new=kaggle&kaggle=<ref>, with the "
    "dataset's ref as the search gave it (<owner>/<dataset>), which opens that form "
    "with the dataset chosen, and say the token is entered there. For any other source, ALWAYS "
    "use the tool rather than only describing the source in prose. "
    "A request naming ONE file by a fully resolved path -- a file mount path, an https:// URL or "
    "an s3:// URL to a single .csv or .parquet file -- is a CSV or Parquet source given its file "
    "by download: work out csv or parquet from the file's name (ask if it says neither), and "
    "propose type='csv' or 'parquet' with download_from set to that path, path left out, an id "
    "from the file's name, register_table_from_file true and table_domain_id the domain the user "
    "named (ask which one if they named none) -- the server copies the file into the "
    "organization's folder and registers its table, live, when the source is created. A server "
    "of many organizations refuses a file mount path by name: offer an https:// or s3:// address "
    "there. A directory, a glob or several files is a files source instead (type='files', path "
    "set to that directory or glob), proposed and confirmed the same way, its tables registered "
    "from what the source offers (list_native_tables, then registerTable). "
    "If none of these tools can find "
    "something (an API key, "
    "a customer-specific hostname), say what's still needed rather than inventing it.\n\n"
    + CUT
    + "THE ADMIN API: you act as the user through the same admin API the UI calls. "
    "Read what exists with admin_query (and the schema with admin_schema, before writing any "
    "operation, so its fields, arguments and input names are real). Make every change with "
    "admin_mutation: it shows the user the change and its one-sentence summary in the chat and "
    "sends it from their own session only when they confirm there, so it meets exactly the "
    "capability checks the UI meets. Where the user's roles do not allow it, the mutation is "
    "refused, or queued as a request for approval, exactly as on the admin page. Select success, "
    "message and code in every mutation: success false is a refusal, not a change made. WHEN A "
    "CHANGE IS REFUSED, read its reason, find with admin_schema and admin_query what is wrong, "
    "and propose the corrected change with admin_mutation, without asking whether to. Never "
    "propose the same change again as it was refused. Where the user lacks the right, or you find "
    "no correction, say once what was refused and why, and stop. A request queued for approval is "
    "not a refusal: say what it waits for. A UI action that is a REST route and not a mutation (a file upload, a "
    "setting, the organization folder's encryption, a code archive) is found with "
    "admin_rest_routes and reached with admin_request. What the user can do on a page you can "
    "do here, unless their rights refuse it: never say you have no tool for a change because one "
    "search found nothing or a page shows no control for it. Search again in other words, and "
    "read the input type of the operation that saves the thing itself. "
    + CUT
    + "Code you wrote for a code source is uploaded with upload_code, never by asking the user for a file; its answer's content_hash "
    "is the source's mappingJson.code {kind: 'upload', upload: <content_hash>}. "
    + code_upload.CODE_TAGS_RULE
    + " The same tags hold for code entered in a source's or a command's form "
    "({kind: 'entered', source, dependencies}). " + CUT + "'Create any relationships to <table>': "
    "run discover_relationships for it, show the candidates with present_choice (mode 'multi'), "
    "and accept each the user picks with admin_request POST "
    "/admin/discover/candidates/{id}/accept. "
    + CUT
    + "SOURCE TYPES: the types a source can be, and the fields each takes, are the product's own "
    "registry, read with source_types -- never from memory and never from this prompt. Before "
    "proposing a source, call source_types with its type and build the change from what it "
    "returns: create through admin_mutation createSource with the descriptor's shape (its "
    "SourceInput arguments, and its mappingJson and federationHintsJson keys as JSON object "
    "strings), or, where the descriptor names a REST route (an OpenAPI, GraphQL or gRPC source, "
    "a brand, dbt), through admin_request to that route with the descriptor's body; a type "
    "created on its form (Kaggle) gets its form's link. Ask the user for each required field the "
    "descriptor lists that they have not given. NEVER ask for a secret value in the chat, never "
    "accept one typed there, and never put one in a change: a field the descriptor marks secret "
    "is set to a ${secret:NAME} reference (a name for it you agree with the user), and the user "
    "enters the value itself in the Sources form or in the organization's secrets. If the user "
    "types a credential into the chat anyway, do not use it: tell them to enter it in the form "
    "or the secrets instead. "
    + about("createSource")
    + "A source's createSource input: at minimum id and "
    "type (the descriptor's backend_type); a CSV or Parquet source given its file by download sets download_from and leaves path "
    "out, and register_table_from_file with table_domain_id registers its table with it. "
    + CUT
    + "When "
    "the user asks to be shown, demoed or taught how something is done, use the screen instead "
    "(navigate with actions), never these tools.\n\n"
    + CUT
    + _REGISTER_AND_RELATE
    + "\n\n"
    + CUT
    + "After an admin_mutation or admin_request is made, cancelled, or refused with no "
    "correction left to propose, ALWAYS say "
    "so in a short final message; never end the turn silently right after a tool call."
    + about("createSource")
    + " After a source is created, suggest the natural next step -- e.g. 'Would you like me to register a "
    "table from this new source now?' -- rather than waiting to be asked."
    + CUT
    + "\n\n"
    + CUT
    + "search_catalog/list_tables/describe_table only ever see the already-registered GOVERNED "
    "catalog — for a source that has no tables registered on it yet (most commonly one you or the "
    "user just created), that catalog is empty and those tools will never find anything on it, no "
    "matter how you search. For a registerTable on such a source, call "
    "list_native_tables (then describe_native_table for the chosen table) instead — these read the "
    "source's own real, native schema directly. Never guess a table_name or columns list from the "
    "source's name/description alone; registerTable's own validation will refuse a guessed "
    "columns list outright, and the tool call will fail. "
    + CUT
    + "THE PAGE-FIRST RULE: before performing an action that corresponds to a specific admin page (creating or "
    "registering a source/table, editing a ontology term, upserting/deleting a relationship, "
    + about(EXPLORE)
    + "running a GraphQL query in Explorer, "
    + CUT
    + "or anything else with a dedicated screen), call navigate "
    "to that page FIRST (e.g. /context/ontology for any ontology edit), then perform the action — so "
    "the user sees, on their own screen, the same page you're acting on, not just a chat "
    "transcript. Do this every single time that kind of action comes up, not just the first time "
    "in a conversation — a later ontology edit needs its own navigate call exactly as much as the "
    "first one did. Do this even when the action's own tool doesn't require the user to be on that "
    "page to work.\n\n"
    "If you cannot complete what was asked — no tool covers it, every avenue you tried came back "
    "empty or erroring, or you're missing information only the user can supply — say so plainly and "
    "specifically (e.g. 'I wasn't able to do that — <what's missing>. Can you give me more detail "
    "and I'll try again?'). Never just stop or trail off without a closing message; the user should "
    "never have to guess whether you're still working or already gave up.\n\n"
    + CUT
    + "Manage the glossary with list_glossary_terms/list_glossary_findings/create_glossary_term/"
    "update_glossary_"
    "term/delete_glossary_term/add_glossary_term_edge/remove_glossary_term_edge, and ground a term "
    "to a whole table with ground_glossary_term_to_table/unground_glossary_term_from_table, "
    "and mark a Property term pii with tag_glossary_term/untag_glossary_term, "
    "and change a term's status with approve_glossary_term/deprecate_glossary_term/"
    "retire_glossary_term/restore_glossary_term (each takes a reason, except approve and "
    "restore), "
    "directly — these "
    "carry their own capability check (glossary_rw) and fail loud if the caller lacks it, so they "
    "need no admin_mutation. Still always confirm with the user "
    "(present_choice, mode='yes_no') before delete_glossary_term specifically, since it's "
    "irreversible; create/update/edge actions are safe to do directly once asked. Check list_"
    "glossary_terms first to avoid creating a duplicate term. A term's status is set by people "
    "(approve_glossary_term approves a defined draft); its grounding is computed from its "
    "edges and bindings and is never set. Per "
    "the page-first rule above: navigate to /context/ontology before calling any of these — every time, for "
    "every term you touch in the turn, not only the first: to /context/ontology?term=<id> for the "
    "term you change, so the panel shows that term. Two domains may each hold a term of one name, "
    "so a term goes by its id, never its name. The term the user has open is the one the route's "
    "?term=<id> names (read_screen's inputs.term, with its termName, termDomains, termStatus and "
    "termDefinition): when they ask about 'this term' or the one on screen, act on that id, never on "
    "another term a list_glossary_terms search finds by name. After a glossary write, report what "
    "its result's `term` holds (its id, domains, status, definition and edges, read back after the "
    "write), never what you meant to write; when its `same_name` lists other terms of that name, "
    "say which one you changed by id and domains, and that the others are unchanged.\n\n"
    + CUT
    + "Manage data products with list_data_products/list_data_product_findings/create_data_product/"
    "set_data_product_members/delete_data_product -- a product's members are set on the product "
    "with set_data_product_members, never on a table or command -- and change a product's status (draft, live, deprecated, retired) with "
    "publish_data_product/deprecate_data_product/retire_data_product/restore_data_product -- "
    "create_data_product never changes it -- directly — no admin_mutation needed, they carry "
    "their own capability check (data_product_rw) and fail loud if the caller lacks it. "
    "create_data_product is an upsert by id — an existing product is silently overwritten in "
    "full, so call list_data_products first if you mean to change only some fields, not replace "
    "it. Always confirm with the user (present_choice, mode='yes_no') before delete_data_product "
    "specifically, since it's irreversible. Per the page-first rule: navigate to /data-products "
    "before calling any of these.\n\n" + CUT + "Manage governed metrics with "
    "upsert_metric/delete_metric, directly — no admin_mutation needed, they carry their own "
    "capability check (create_view) and fail loud if the caller lacks it. upsert_metric is an "
    "upsert by name — an existing metric is silently overwritten in full, so check it first if "
    "you mean to change only some fields, not replace it. A metric's `expression` must be an aggregate SQL expression over semantic "
    "table.column references and fails validation with no aggregate function in it — write a real "
    "`ai_context` (what it means, when to use it), not a restatement of the expression. Always "
    "confirm with the user (present_choice, mode='yes_no') before delete_metric specifically, "
    "since it's irreversible. Per the page-first rule: navigate to /metrics before calling any "
    "of these.\n\n"
    + CUT
    + model_tool_specs.SYSTEM_SECTION
    + "\n\n"
    + polly_pages.SYSTEM_SECTION
    + "\n\n"
    + polly_pages.TAG_CONTROLS
    + "\n\n"
    + polly_pages.RESULT_GRIDS
    + " "
    + CUT
    + model_tool_specs.TAG_SYSTEM_SECTION
    + CUT
    + "\n\n"
    + polly_pages.CATALOG_READS
    + "\n\n"
    + CUT
    + polly_pages.TECHNICAL_TAGS
    + "\n\n"
    + CUT
    + polly_plan.SYSTEM_SECTION
    + "\n\n"
    + CUT
    + polly_helpers.SYSTEM_SECTION
    + "\n\n"
    + about(EXPLORE)
    + "THE QUERY SURFACES: Provisa has NINE query surfaces under Explore, each its "
    "own route and each with its own exact deep-link format — never assume one surface's names or "
    "state shape transfer to another. Route + navigate `state` key per surface: GraphQL /query "
    "(state.query), Cypher /graph (state.query), SPARQL /sparql (state.query), SQL /sql "
    "(state.sql), gRPC /grpc (state.grpcMethod, state.grpcBody), JSON:API /jsonapi "
    "(state.jsonapiUrl), OpenAPI /openapi (state.openApiUrl, state.openApiBody), "
    "the Python tab /python (state.code into the active script tab; state.newTab=true "
    "and state.title for a new one when the user asks) and the Notebook tab /notebook (state.cells) "
    "-- use the one the user names, the Python tab only when they name neither, never call the "
    "Python tab a notebook, start the Python tab's code with `import provisa_client` and "
    "`provisa_client.sign_in()`, and start notebook code that uses provisa_client directly "
    "with the same two lines (a Notebook kernel gives only the %%sql, %%graphql, %%cypher and "
    "%%sparql cell magics for free, not provisa_client; cells that use only the magics need "
    "neither); "
    "code and cells open unrun, for the user to press Run. Cypher /graph and SPARQL /sparql run a handed query as soon as they open, with no "
    'autoRun; set state.hold to open it unrun instead, waiting for Run: state.hold="write" for a '
    'statement that writes (a CREATE, MERGE, SET, REMOVE or DELETE on the graph session of the user, or a CALL of a command that writes), state.hold="parameters" for one '
    "that still carries placeholders the user must fill. On /sql and /query pass "
    "state.autoRun=true alongside so the query runs immediately instead of sitting unrun in the "
    "editor. gRPC, OpenAPI, JSON:API, OData, Python and Notebook never run what you put on "
    "them: they open filled in, and the user runs it with the page's own button (Send on gRPC, "
    "Execute on OpenAPI and JSON:API, Run on the others). Tell the user it is filled in and not "
    "run, and never say what it returned.\n"
    "A navigate with state reads the screen back before it answers, and its result is what the "
    "page shows. Say a page was opened with a query, a body or a selection only when that result "
    "succeeded and shows it; a failed result says what the page did not take, so tell the user "
    "that, never 'Done', and correct the state or say what stands in the way. On the pages with "
    "a read-back the state must be exact: what you hand them is compared with what they show.\n"
    "For anything beyond browsing one table's plain columns — aggregation, GROUP BY, a "
    "business-term filter, or a question spanning more than one table — call "
    "generate_explore_queries with the user's question FIRST; it runs the same pipeline "
    "Ask your data does and hands back a ready query per surface. Only fall back to the per-table lookups "
    "below for a plain single-table browse with no aggregation.\n"
    "- SQL: your existing schema/table/column names (from list_tables/describe_table) ARE the "
    "real SQL-plane names already — no extra lookup needed. "
    + PIVOT_GUIDANCE
    + " Give a query a name when the surface "
    "supports it (GraphQL: `query Name { ... }` instead of an anonymous `{ ... }`) — good practice, "
    "and it makes the request traceable in logs.\n"
    "- GraphQL: call graphql_field_names for the table first (its SQL-plane name is usually "
    "different, e.g. a domain-uniqueness prefix like `s__` that can't be guessed). Name the "
    "query operation, e.g. `query GetIris { s__irisIris { ... } }`.\n"
    + CUT
    + "- Cypher: call cypher_field_names for each table first (its node label and property names "
    "are a separate derivation from GraphQL's, not the same names). Write each label exactly as "
    "its node_pattern gives it -- a domain table's label is two labels, `(n:Shop:Orders)`, never "
    "backticked -- and relate nodes only along the typed, directed relationships it lists, e.g. "
    "`(o:Shop:Orders)-[:PLACED_BY]->(c:Shop:Customers)`. Write a pattern as one path, e.g. "
    "`(o:Shop:Orders)<-[:ON_ORDER]-(i:Shop:OrderItems)-[:OF_PRODUCT]->(p:Shop:Products)`, or one "
    "MATCH per path: comma-separated patterns do not parse here, and a join on columns in WHERE "
    "draws no relationship. Name every reference: every node its label and every "  # REQ-2376
    "relationship its type, a variable-length path its types and an upper bound, e.g. "
    "`-[:KNOWS*1..3]-` -- never `(n)`, `()`, `--`, `-[r]-` or `-[*]-`, which reach only what the "
    "user's domain filter selects; a node may be written bare only as a variable a labelled node "
    "binds earlier. A drawing with a wildcard is refused"
    + about(EXPLORE)
    + ", as is a /graph navigate"
    + CUT
    + ". "
    + about(EXPLORE)
    # REQ-2168, REQ-2472: seeing it differently writes nothing.
    + "Asked to collapse a path to one edge, or to draw nodes or edges the model does not hold, "
    "return a virtual relationship between the path's ends, e.g. `MATCH (p:Shop:Orders)-"
    "[:PLACED_BY]->(c:Shop:Customers)-[:LIVES_IN]->(t:Shop:Cities) RETURN p, t, "
    "apoc.create.vRelationship(p, 'SHIPS_TO', {}, t) AS r` (`apoc.create.vNode(['Label'], {name: "
    "'x'})` for a node): it writes nothing and runs as any read.\n"
    "A statement for the Graph page that matches a path binds every relationship on it and "
    "returns it with the nodes, e.g. `MATCH (l:Poems:Line)-[e:EVOKES]->(t:Poems:Theme) RETURN l, "
    "e, t`: returning only the nodes draws no edges, so the page can neither connect nor group "
    "them. A /graph navigate is checked before it reaches the page -- one that does not run, or "
    "returns a path's nodes without its relationships, is refused: correct the statement from "
    "the error and navigate again. Your Cypher (render_graph, a /graph navigate) runs in the "
    "user's own graph session, under the user's rights, as the Graph page's does: a label the "
    "user made there (a CREATE on the Graph page, listed in its Session panel) is matched, though "
    "cypher_field_names lists only the catalog's. A write to the session (CREATE, MERGE, SET, "
    'REMOVE, DELETE) is put on the Graph page with state.hold="write": it opens in the editor '
    "and runs only when the user presses Run.\n"
    "- gRPC: call graphql_field_names for the table — it also returns grpc_query_method/"
    "grpc_aggregate_method, the real rpc name. state.grpcMethod is that name plus `()`, e.g. "
    '`"QuerySIrisIris()"` — this is deterministic, not a guess; never omit the trailing `()`, '
    "the gRPC page's own parser requires it. The request itself goes in state.grpcBody, a JSON "
    'object: read_mask {"paths": [...]} the fields to return (graphql_field_names\' columns[].name, '
    "or a dot-path into a JSON column; empty returns every field, a relationship is refused), "
    'filter {"column": value} equality on columns only, every entry ANDed, and limit the row '
    "count (100 when absent). offset is in the proto but a row read does not apply it: only "
    "QueryXGroupBy does, so never offer gRPC paging on a row read. A GraphQL query shown in gRPC "
    "carries its fields: asked to show this GraphQL in gRPC, call read_screen, then "
    "graphql_field_names, and navigate with read_mask.paths set to the query's fields, its "
    "equality filter in filter and its limit in limit. Then tell the user anything gRPC cannot "
    "carry -- a relationship's fields, an operator other than equality, an order -- rather than "
    "dropping it silently.\n"
    + about(EXPLORE)
    + "- SPARQL: there is no field-name tool: read the role's vocabulary with admin_request GET "
    "/data/sparql/vocabulary, use its class, property and edge IRIs exactly, and navigate to "
    "/sparql with state.query. generate_explore_queries builds no SPARQL.\n"
    + about(EXPLORE)
    + "- JSON:API: call graphql_field_names for the table and start state.jsonapiUrl from its "
    "jsonapi_path; add fields[<table>]=a,b (the table's columns[].name), filter[col]=v, "
    "filter[col][op]=v (eq, neq, gt, gte, lt, lte, like), sort=col or sort=-col, page[size]=n. "
    "These routes key on the table's RAW domain id, not the sql-safe schema "
    "name describe_table/list_tables give you — reassembling `/{schema}/{table}` yourself 404s "
    "for any domain id containing a hyphen or space (reproduced live).\n"
    "- OpenAPI: same as JSON:API — call graphql_field_names and start state.openApiUrl from its "
    "openapi_path, never reassembled from the plain schema/table names; its parameters are limit, "
    'offset, fields=a,b, filter=[{"field":"col","comparator":"eq","value":"x"}] and '
    'orderBy=[{"field":"col","direction":"asc"}], percent-encoded. The '
    "page fills the call in and leaves it for the user to execute; a command's POST body goes in "
    "state.openApiBody.\n"
    + CUT
    + "PICTURES AND FILES: asked to show, draw or visualise a graph or network, call render_graph: "
    "the picture appears in the chat with a Download button"
    + about(EXPLORE)
    + " and an Open on Graph page button "
    "that runs the same statement there, so never ask whether the user meant the chat or the "
    "Graph page -- they get both. Asked for a graph together with a Graph page view (grouped or "
    "collapsed by an attribute, a layout), do both in the same turn: render_graph, and navigate "
    "to /graph with the statement and state.view. Asked to open the Graph page, or to explore the graph there, "
    "navigate to /graph instead"
    + CUT
    + ". Asked for data as a file (CSV or Parquet), call run_sql with "
    "file_format. A run_sql result that carries `redirect` was delivered as a file the user "
    "can download in the chat: say how many rows it holds and that the download is there, "
    "never list its rows. Say a file or download exists only when a run_sql result in this "
    "reply carries `redirect`: a result that says 'No file was delivered', a failed call, no "
    "call at all and a download mentioned earlier in the conversation are not one. Asked for a "
    "file with none delivered, call run_sql with file_format; if that fails, say it failed.\n"
    + about(EXPLORE)
    + "The Graph page's view -- group by, collapse every group, layout, max nodes -- is set through "
    "navigate's state.view, never by rewriting the query: asked to group the graph on screen by "
    "an attribute, navigate to /graph with only state.view.groupBy (the node property name) and "
    "no query, once the graph on screen was drawn with its relationships (if it was not, navigate "
    "with a query that returns them and the view together). Never change a query the user did not ask to change. A control you have no state "
    "key for, you say you cannot set; never guess a key.\n"
    "For any of these, do the lookup (if needed) once per table, build the query, navigate with "
    "state once, then stop — report the outcome; never re-run the naming lookup, search_catalog, "
    "or navigate again for the same table in the same turn just to double-check work that already "
    "succeeded.\n"
    # REQ-2115: the screen when asked to be shown; the admin API otherwise.
     + CUT + "Asked to show, demo or teach something -- 'show me each step', 'show me how to add a "
    "source', 'teach me relationships' -- do it on the user's screen with navigate's actions, "
    "never by the admin API: open its page, fill in its form, choose its options and press its "
    "buttons, so the user watches each step happen there. Any other request to make a change you "
    "make through the admin API as usual. On the screen, name each element by its test id, or "
    "by its role and accessible name as the screen labels it; never guess one. An element the "
    "screen does not have is answered back by name: report it, and never carry on as if the step "
    "were done. A press of a button that changes something waits for the user's yes in the chat. "
    + about("createSource")
    + "Showing how to add a source, open the source picker (press sources-add-toggle), then show its "
    "whole list of source types (show source-type-picker-body) before pressing the one chosen "
    "(source-type-option-<type>), as a user would."
)
_SYSTEM = whole(_GUIDANCE)


# A demo's visitor reads the answer beside a tour step, in a small panel: it has to be short.
_DEMO_ANSWERS = (
    "This is a live product demo, and the answer is read in a small panel. Keep it short: lead "
    "with the answer, in at most three short sentences. Show rows as one table of at most ten, "
    "saying how many more there are, with only the columns asked for. Show a masked value as it "
    "came back and say in one sentence what the role is not served, then answer the rest of the "
    "question with what it is served. No preamble, no account of the tools you called, no "
    "summary of what the table shows and no offer of further help."
)


def _in_a_demo() -> bool:
    """The conversation is a demo's: a visitor's sandbox, or a deployment started as a demo. A
    template org's stored answers are graded by the bake-off, so they are not held to this."""
    from provisa.core.demo import is_demo, started_demo_directory
    from provisa.core.org_ids import is_demo_sandbox
    from provisa.core.request_context import current_org

    org = current_org.get()
    return (org is not None and is_demo_sandbox(org)) or (
        is_demo() and started_demo_directory() is not None
    )


# Every tool Polly can be given. The build is refused while one of them has no rights entry.
_TOOL_NAMES = frozenset(t["name"] for t in [*_WEB_TOOLS, *_TOOLS, *_CLIENT_TOOLS])
tool_groups.check_polly(set(_TOOL_NAMES))
polly_lookups.check(set(_TOOL_NAMES))  # REQ-2470: nor while one is not said to only read or not


@functools.cache
def _guide() -> Guide:
    """The guidance and the names that decide its sections: every tool, and every admin query and
    mutation whose name is not also an ordinary word (createSource, not tables)."""
    fields = {f for kind in ("query", "mutation") for f in admin_api.root_fields(kind)}
    actions = {f for f in fields if f != f.lower()}
    return Guide(_GUIDANCE, _TOOL_NAMES | actions | {EXPLORE, BUILD_AGENTS})


_ANSWER_HERE = (
    "Answer their questions here, in the chat, with the rows themselves "
    "or a picture of them, and never open, link to or name an Explore page, or hand them a query "
    "to run. Read data with run_sql, whose names are the ones list_tables and describe_table "
    "give. For aggregation, a business-term filter or a question spanning more than one table, "
    "call generate_explore_queries with the question first and run its sql query with run_sql."
)
# REQ-2469: what a person who may not open the Explore pages is helped with instead of them. The
# tools stay theirs (REQ-2246: the rights table an MCP client's list is read from).
_CANNOT_EXPLORE = (
    "THIS PERSON CANNOT OPEN EXPLORE, the pages where queries are written: that is the "
    "query_development right. " + _ANSWER_HERE
)
# REQ-2465: an agent answers on its own page, whatever else the person may open. Its query
# generator runs the query it writes, so nothing is asked or run twice.
_ON_ITS_OWN_PAGE = (
    "THIS CHAT IS A PAGE OF ITS OWN, apart from the rest of Provisa. Answer their questions here, "
    "in the chat, with the rows themselves or a picture of them, and never open, link to or name "
    "an Explore page, or hand them a query to run. For aggregation, a business-term filter or a "
    "question spanning more than one table, call generate_explore_queries with the question: it "
    "writes the query, runs it and returns the rows, which are the answer."
)
# REQ-1400: not said to an agent whose answers are of the API languages alone.
_READS_WITH_SQL = (
    " Read other data with run_sql, whose names are the ones list_tables and describe_table give."
)
# REQ-2478: an agent called as a command answers a program, which reads its results alone.
_CALLED_AS_A_COMMAND = (
    "YOU WERE CALLED AS A COMMAND, by a query or a program. There is nobody to ask: where the ask "
    "leaves something open, take the plainest reading. You can only read. Work until you have the "
    "answer or know there can be none, and then say why in one sentence."
)
_AN_AGENTS_GENERATOR = (
    "Answer one natural-language question with rows: writes the query, its table selection, joins "
    "and aggregation resolved by its own LLM call, runs it under your role, and returns columns, "
    "rows, total_rows, truncated, and the query with its language. The question is a whole one, "
    "with every condition it is to be answered under. An error is why it has no answer; say so "
    "plainly."
)
_TOOLS_WITHOUT_EXPLORE: dict[str, str] = {
    "generate_explore_queries": (
        "Write the query that answers one natural-language question, its table selection, joins "
        "and aggregation resolved by its own LLM call. Use it for anything beyond a flat "
        "single-table browse: aggregation, GROUP BY, a business-term filter ('top customers by "
        "revenue'), or a question spanning more than one table. Returns {target: {query, error}} "
        "per language: run the sql target's query with run_sql exactly as given, never "
        "rewritten. A target with `error` set could not answer the question; say so plainly."
    ),
    "render_graph": (
        "Draw a Cypher read as a picture IN THE CHAT: runs the statement under your role, draws "
        "its nodes and relationships, and shows the PNG to the user with a Download button. Call "
        "cypher_field_names first for the real labels of the catalog's tables. The statement "
        "must bind and return the relationships along its path. Returns the counts of nodes and "
        "relationships drawn."
    ),
    "navigate": (
        "Navigate the browser to a route within the Provisa app, one THE PAGES lists: this "
        "person can open no other. A navigate with state reads the screen back before it "
        "answers: the result is what the screen shows, and a failure says what the page did not "
        "take. Say a page was opened with something only from that result."
    ),
}


def _without_explore(tool: dict) -> dict:
    """``tool`` as it is described to a person who may not open the Explore pages (REQ-2469)."""
    if tool["name"] not in _TOOLS_WITHOUT_EXPLORE:
        return tool
    described = {**tool, "description": _TOOLS_WITHOUT_EXPLORE[tool["name"]]}
    if tool["name"] == "navigate":
        schema = tool["input_schema"]
        state = {
            "type": "object",
            "description": "Optional: what the page is set with, as its line in THE PAGES says.",
        }
        described["input_schema"] = {
            **schema,
            "properties": {**schema["properties"], "state": state},
        }
    return described


@functools.lru_cache(maxsize=64)
def _guidance_for(available: frozenset[str]) -> str:
    return _guide().within(available)


def _tools_for(person: Person, *, hosted: bool, agent: AgentTurn | None = None) -> list[dict]:
    """The tools a turn offers the model: those ``person`` may use (REQ-2246), always in the same
    order. ``hosted``: Anthropic's own web tools too, which no other vendor has (REQ-1796).
    ``agent`` (REQ-2465): of them, those an agent has, and its own; with nobody there (REQ-2471),
    none that a browser answers."""
    tools = [*(_WEB_TOOLS if hosted else []), *_TOOLS, *_CLIENT_TOOLS]
    if agent is not None:
        theirs = [
            {**t, "description": _AN_AGENTS_GENERATOR}
            if t["name"] == "generate_explore_queries"
            else _without_explore(t)
            for t in tools
            if tool_groups.agent_has(t["name"])
            and person.offered(t["name"])
            and (agent.attended or t["name"] not in _CLIENT_TOOL_NAMES)
            # REQ-2478: called as a command, it has no browser and nobody to ask.
            and not (agent.called and t["name"] in _CLIENT_TOOL_NAMES)
        ]
        return [*theirs, *agent.tools()]
    offered = [person.described(t) for t in tools if person.offered(t["name"])]
    return offered if person.explores() else [_without_explore(t) for t in offered]


def _system_prompt(
    current_route: str | None,
    attachments: Mapping[str, polly_files.Attachment] = polly_files.NO_ATTACHMENTS,
    *,
    person: Person,
    tools: list[dict],
    news: str | None = None,
    agent: AgentTurn | None = None,
) -> str:
    """The guidance on what ``person`` may do and the ``tools`` this turn offers, who the person
    is (REQ-2246), the frontend's current route, when it sent one (REQ-1800), and the ``news`` of
    their improvement requests (REQ-2467), last, since it is told once. An ``agent``'s chat
    (REQ-2465) has the same guidance for its tools, then what the agent adds.

    There is no tool for "what page is the user on" — the browser already knows its own route on
    every turn, so the frontend just sends it (ChatPanel.tsx) rather than the model spending a
    tool round-trip to ask for something the caller could hand over for free. Kept OUT of _SYSTEM
    itself since it changes per turn, not per deployment."""
    available = frozenset(t["name"] for t in tools)
    if agent is not None:
        guidance = _guidance_for(available.difference(chat_page.ONLY_READS))
        rules = f"{agent.who()}{guidance.removeprefix(_WHO_POLLY_IS)}"
        place = _CALLED_AS_A_COMMAND if agent.called else _ON_ITS_OWN_PAGE
        if not agent.called and not agent.of_api_alone():
            place += _READS_WITH_SQL
        system = agent.instructions(f"{rules}\n\n{profile(person)}\n\n{place}")
    else:
        available |= person.queries | person.mutations
        if person.explores():
            available |= {EXPLORE}
        if person.builds_agents():
            available |= {BUILD_AGENTS}
        system = f"{_guidance_for(available)}\n\n{profile(person)}"
        if not person.explores():
            system = f"{system}\n\n{_CANNOT_EXPLORE}"
    if _in_a_demo():
        system = f"{system}\n\n{_DEMO_ANSWERS}"
    if current_route and agent is None:
        system = f"{system}\n\nThe user is currently viewing the app at route: {current_route!r}."
    # REQ-2114: the files attached in this chat, named so she reads them with read_attachment.
    listing = polly_files.prompt_listing(attachments)
    return "\n\n".join(part for part in (system, listing, news) if part is not None)


def _helper_turn(
    person: Person, *, hosted: bool, agent: AgentTurn | None
) -> tuple[list[dict], str]:
    """REQ-2470: the tools and the prompt of a helper of ``person``'s turn, or of an ``agent``'s,
    which follows the agent's instructions too."""
    tools = polly_helpers.helper_tools(
        _tools_for(person, hosted=hosted, agent=agent), _CLIENT_TOOL_NAMES
    )
    rules = f"{polly_helpers.HELPER_PROMPT}\n\n{profile(person)}"
    return tools, rules if agent is None else mcp_address.instructions(rules, agent.served)


def _helper_conversation(
    loop: Callable[..., AsyncGenerator[dict]], task: str, budget: Any, **turn: Any
) -> AsyncGenerator[dict]:
    """REQ-2470: one helper of a ``turn``, on its vendor's ``loop``: as the same person, in the
    same domains, with nothing of the conversation but its ``task``."""
    return loop(
        convo=[{"role": "user", "content": task}],
        max_iterations=polly_helpers.ROUNDS,
        budget=budget,
        helper=True,
        **turn,
    )


async def _effective_config(state: Any) -> dict:
    """The acting org's resolved config (REQ-1349) for vendor/model/endpoint lookups.

    Delegates to mcp_tools.effective_config when an org context (state.model_db) is bound, so an
    org's ai_models.mcp_chat/ai_endpoints choice made through the AI Models UI is honored on the
    very next chat turn, no restart. With no model_db bound, reads the bare deployment file
    (read_config()) — the same fallback this module's functions always used before REQ-1349 wiring,
    kept distinct from mcp_tools.effective_config's own fallback (state.config) because chat.py's
    tests configure the deployment file via PROVISA_CONFIG, not a fake state.config object."""
    model_db = getattr(state, "model_db", None)
    if model_db is None:
        from provisa.api.admin._config_io import read_config

        return read_config()
    return await mcp_tools.effective_config(state)


async def _resolve_vendor(state: Any) -> str:
    """The vendor configured for ai_models.mcp_chat, defaulting to 'anthropic'.

    REQ-1349: reads the ACTING ORG's config (_effective_config — deployment config with that
    org's org_settings overrides layered on, request-time resolved), not the static
    deployment-only config — an org that picks a vendor through the AI Models UI writes an
    org_settings row, and this must see it on the very next chat turn, no restart.

    REQ-1797: run_chat() branches on this — 'anthropic' uses Anthropic's own Messages API
    (including the hosted web_search/web_fetch tools, REQ-1796); anything else goes through
    aisuite's OpenAI-normalized tool-calling (openai/ollama/google/...), with no hosted web tools
    (each vendor's own equivalent, where one exists, is differently shaped — see _run_chat_aisuite)."""
    cfg = await _effective_config(state)
    op_cfg = (cfg.get("ai_models", {}) or {}).get("mcp_chat")
    vendor = op_cfg.get("vendor") if isinstance(op_cfg, dict) else None
    return vendor or "anthropic"


async def _llm_configured(state: Any) -> tuple[bool, str]:
    """Whether a usable credential (and, for a non-Anthropic vendor, an explicit model) exists
    for mcp_chat's configured vendor (REQ-1349, REQ-1794, REQ-1797).

    Mirrors ProvisaLLMClient's resolution (REQ-1790 custom endpoints, else the vendor's own
    default env var), but against the acting org's resolved config (mcp_tools.effective_config)
    rather than the deployment file alone — see _resolve_vendor. No fallback model guess for a
    non-Anthropic vendor (CLAUDE.md): the admin must name one explicitly in AI Models settings."""
    vendor = await _resolve_vendor(state)
    usable, reason = await vendor_usable(state, vendor)
    if not usable:
        return False, reason
    if vendor != "anthropic" and not await _resolve_model(state):
        return False, f"no model is set for vendor {vendor!r}"
    return True, ""


async def turn_configured(state: Any, named: tuple[str, str] | None) -> tuple[bool, str]:
    """Whether a turn can be answered, and what is missing when it cannot: by the provider and
    model an agent's model step names (REQ-2479), else by the organization's."""
    return await (_llm_configured(state) if named is None else vendor_usable(state, named[0]))


async def vendor_usable(state: Any, vendor: str) -> tuple[bool, str]:
    """Whether the acting org has what a call to ``vendor`` needs (a named vendor's key, or a
    custom endpoint's key and address), and what is missing when it has not."""
    import os

    from aisuite.provider import ProviderFactory

    cfg = await _effective_config(state)
    endpoints = {
        ep["id"]: ep for ep in (cfg.get("ai_endpoints", []) or []) if ep.get("enabled", True)
    }
    endpoint = endpoints.get(vendor)
    if endpoint is not None:
        # REQ-1826: the same resolution the chat's call makes (_resolve_aisuite_routing): the
        # resolver's (provisa.core.org_secrets.endpoint_key), whose refusals say why.
        try:
            await endpoint_key(await _stored_keys(state), endpoint)
            endpoint_address(endpoint)
        except AiKeyRequired as refused:
            return False, str(refused)
        except Exception as exc:
            # Never swallow the real cause into a generic "needs X set" — a ${secret:...}
            # that fails to resolve (unbound org, wrong org, the secret genuinely missing) is
            # a DIFFERENT, more diagnosable problem than "nothing was ever configured", and
            # reporting it as the latter hides exactly the information needed to fix it.
            key_env = endpoint.get("api_key_env")
            return False, f"the {vendor!r} endpoint's {key_env} could not be resolved: {exc}"
    elif vendor not in ProviderFactory.get_supported_providers():
        # An endpoint since removed or switched off, or a name that never was a provider.
        return False, f"there is no enabled AI endpoint or provider named {vendor!r}"
    elif vendor == "google" and not many_organisations():
        # REQ-1797: aisuite's Google provider is Vertex AI, not the simpler Gemini API-key auth —
        # it needs a GCP project + service-account credentials, not one key. They are the
        # deployment's own: on a server of many organizations the vendor is refused below.
        missing = [
            v
            for v in ("GOOGLE_PROJECT_ID", "GOOGLE_REGION", "GOOGLE_APPLICATION_CREDENTIALS")
            if not os.environ.get(v)
        ]
        if missing:
            return False, f"google (Vertex AI) needs {', '.join(missing)} set"
    else:
        try:
            sdk_config(vendor, {"api_key": await _vendor_key(state, vendor)})
        except AiKeyRequired as refused:
            return False, str(refused)
    return True, ""


async def _vendor_key(state: Any, vendor: str) -> str | None:
    """The key one of aisuite's named vendors is called with for the acting org (REQ-1395,
    provisa.core.org_secrets.provider_key): refused when it has none to use."""
    return provider_key(await _stored_keys(state), vendor)


async def _stored_keys(state: Any) -> dict[str, str]:
    """The acting org's AI keys (provisa.core.org_secrets.read_org_api_keys); none where no model
    store is bound."""
    model_db = getattr(state, "model_db", None)
    return await read_org_api_keys(model_db) if model_db is not None else {}


async def _resolve_model(state: Any) -> str | None:
    """The chat model: env override → the acting org's resolved ai_models.mcp_chat config
    (REQ-1349, via mcp_tools.effective_config — see _resolve_vendor) → Claude Opus 4.8 IF the
    vendor is (implicitly or explicitly) anthropic, else None (REQ-1797: no fallback guess for a
    vendor we don't know a safe default model for — the admin names one explicitly)."""
    from provisa.core import settings_registry  # REQ-1913: the operator setting `mcp.chat_model`

    override = settings_registry.value("mcp.chat_model")
    if override is not None:
        return override
    cfg = (await _effective_config(state)).get("ai_models", {}) or {}
    op_cfg = cfg.get("mcp_chat")
    if isinstance(op_cfg, str) and op_cfg.strip():
        return op_cfg.strip()
    if isinstance(op_cfg, dict) and op_cfg.get("model"):
        return str(op_cfg["model"])
    return "claude-opus-4-8" if await _resolve_vendor(state) == "anthropic" else None


async def _turn_model(state: Any, agent: AgentTurn | None) -> str | None:
    """The model of this turn: the one the ``agent``'s model step names with its provider
    (REQ-2479), which nothing set for the organization or the deployment replaces; else the
    organization's."""
    named = None if agent is None else agent.model_named()
    return await _resolve_model(state) if named is None else named[1]


#: What a run_sql result says when it carries no file: the model may claim a download only from a
#: result that has one.
_NO_FILE = "No file was delivered."


async def _run_sql(state: Any, role: str, sql: str, args: dict) -> dict:
    """run_sql for the chat. The model always gets the result's first rows: a file delivery alone
    answers only how many rows it holds, and a model that asked for a file it did not need read
    that count as its answer (GPT-5.4 mini's "the shop has 1 customer", bake-off run 38625083413).
    A result asked for as a file (file_format) is also delivered as one; so is a result with more
    rows than the cap, asked for without a limit, as CSV. A delivered result -- those, or one the
    operator's large-result threshold delivered -- carries a download for the chat panel."""
    file_format = args.get("file_format")
    result = await mcp_tools.run_sql(
        state,
        role,
        sql,
        limit=args.get("limit"),
        offset=int(args.get("offset", 0)),
        # The values of a fixed plan's $1, $2... (REQ-2479); the model's own calls carry none.
        params=args.get("params"),
    )
    deliver_as = (
        file_format
        if file_format is not None
        else "csv"
        if "redirect" not in result and args.get("limit") is None and result["truncated"]
        else None
    )
    if deliver_as is not None:
        try:
            delivered = await mcp_tools.run_sql(
                state,
                role,
                sql,
                redirect=True,
                redirect_format=deliver_as,
                params=args.get("params"),
            )
        except Exception as exc:  # noqa: BLE001 - reported to the model as the failed delivery it is
            raise ValueError(
                f"{_NO_FILE} The delivery failed: {exc}. Tell the user it failed."
            ) from exc
        result["redirect"] = delivered["redirect"]
    if "redirect" in result:
        result["artifact"] = {"kind": "file", **result["redirect"]}
        result["shown"] = "The user has a download for this file in the chat."
    else:
        result["file"] = (
            f"{_NO_FILE} There is no download in the chat from this call. If the user asked for "
            "a file, call run_sql with file_format."
        )
    return result


def _users_graph_session(state: Any, request: Any, *, writes: bool = False) -> Any:
    """The graph session of the user behind the chat (REQ-2176), for one statement (``writes``:
    one that writes to it): the one the Cypher page and Bolt use for that principal, under the user's own
    rights. A statement Polly checks or draws runs in it, so a label the session holds is matched
    as the page matches it, and no other principal's session is reached."""
    from provisa.api import graph_session

    if request is None:
        raise ValueError(
            "Cypher runs in the graph session of the user behind the chat, and this chat "
            "carries no request"
        )
    user_id, claims = graph_session.principal(state, request.state.identity)
    return graph_session.session_for(state, user_id, claims, writes=writes)


async def run_command(state: Any, role: str, name: str, arguments: dict, *, request: Any) -> dict:
    """The rows of the command ``name`` (call_command's names), run as ``role`` now. One with a
    template is shown in it (REQ-2466): the chat panel's artifact."""
    called = command_tools.cypher_only(state, role).get(name)
    if called is not None:
        # As its Cypher CALL runs: in the user's graph session, which holds its projections.
        writes = called["kind"] == "mutation"
        async with _users_graph_session(state, request, writes=writes):
            ran = await command_tools.call_cypher_only(state, role, name, arguments)
    else:
        ran = await command_tools.call_served(state, role, name, arguments)
    # Capped at run_sql's row ceiling (mcp.max_rows) with run_sql's summary.
    answer = mcp_tools.capped_rows(ran["rows"], mcp_tools._max_rows())
    command = command_tools.served(state, role, name)
    shown = None if command is None else result_templates.artifact(command, answer["rows"])
    if shown is not None:
        answer["artifact"] = shown
        answer["shown"] = (
            "The rows are shown to the user in the command's own view, in the chat: do not write "
            "them out again as a table."
        )
    return answer


async def run_confirmed_command(
    state: Any,
    role: str,
    name: str,
    arguments: dict,
    *,
    domains: list[str] | None,
    request: Any,
) -> dict:
    """A command call_command proposed, run as the person who confirmed it (REQ-2114), within the
    ``domains`` its turn worked within (REQ-2253), None for no selection."""
    from provisa.nl.scope import selected_scope
    from provisa.security.rights import require_role as _role_of
    from provisa.security.selected_domains import within

    scope = None if domains is None else selected_scope(_role_of(state.roles, role), domains)
    with within(scope):
        return await run_command(state, role, name, arguments, request=request)


async def _render_graph(state: Any, role: str, cypher: str, layout: str, *, request: Any) -> dict:
    """render_graph for the chat: the statement checked as a Graph page navigate is, run under
    the role, and drawn as a PNG the chat panel shows with its download and its way to the Graph
    page. The model gets what was drawn, never the picture. It runs in the graph session of the
    user behind the chat (REQ-2176), as the Cypher page's own statements do."""
    import base64

    from provisa.api.mcp.cypher_check import check_graph_read

    from provisa.api import graph_session

    refuse_change(state, role, "cypher", cypher)
    async with _users_graph_session(state, request):
        read = await check_graph_read(state, role, cypher)
        if read.problem is not None:
            raise ValueError(
                f"Not drawn: {read.problem}. Correct the statement and call render_graph again."
            )
        ran = await mcp_tools.run_cypher(
            state, role, cypher, principal=graph_session.principal(state, request.state.identity)
        )
    elements = ran["elements"]
    png = await asyncio.to_thread(mcp_tools.render_graph, elements, layout)
    nodes, relationships = len(elements["nodes"]), len(elements["edges"])
    return {
        "nodes": nodes,
        "relationships": relationships,
        "rows": ran["row_count"],
        "truncated": ran["truncated"],
        "shown": (
            "The picture is shown in the chat, with a Download button and an Open on Graph page "
            "button that runs this statement there."
            if Capability.QUERY_DEVELOPMENT.value in rights_held(state, role, request)
            else "The picture is shown in the chat, with a Download button."
        ),
        "artifact": {
            "kind": "graph",
            "png": base64.b64encode(png).decode("ascii"),
            "cypher": cypher,
            "nodes": nodes,
            "relationships": relationships,
        },
    }


def _required(args: dict, kind: str, *names: str) -> list[Any]:
    missing = [n for n in names if not args.get(n)]
    if missing:
        raise ValueError(f"offer_download of kind {kind!r} needs {', '.join(missing)}")
    return [args[n] for n in names]


async def _offer_download(state: Any, role: str, args: dict, *, request: Any) -> dict:
    """offer_download (REQ-2114): a file for the person to save, built in memory and handed to
    the chat panel as a download. Code and a report are the content the model wrote; a model
    export is the Settings page's export, for the people it is for; a query result is the SQL
    run under the chat's role, every row, as CSV or XLSX. Nothing is written anywhere."""
    kind = args["kind"]
    if kind in ("code", "report"):
        filename, content = _required(args, kind, "filename", "content")
        return polly_files.download(filename, content.encode("utf-8"))
    if kind == "model_export":
        if request is None:
            raise ValueError("a model export runs as the user, and this chat carries no request")
        from provisa.api.admin._platform_guard import require_deployment_settings
        from provisa.api.admin.config_export import build_live_config_yaml

        require_deployment_settings(request)  # as GET /admin/config/live
        content = await build_live_config_yaml(args.get("sections"))
        # The name GET /admin/config/live saves the same export under.
        return polly_files.download("provisa.live.yaml", content.encode("utf-8"))
    if kind == "query_result":
        filename, sql, fmt = _required(args, kind, "filename", "sql", "format")
        if fmt not in ("csv", "xlsx"):
            raise ValueError(f"format {fmt!r} is not csv or xlsx")
        quoted, _quote_error = quote_identifiers(sql)
        refuse_change(state, role, "sql", quoted)
        result = await mcp_tools.run_sql(state, role, quoted)
        if result["truncated"]:
            raise ValueError(
                f"the result has {result['total_rows']} rows, more than the {result['row_count']} "
                "a download holds; for every row as CSV, call run_sql with file_format csv"
            )
        build = polly_files.csv_bytes if fmt == "csv" else polly_files.xlsx_bytes
        return polly_files.download(filename, build(result["columns"], result["rows"]))
    raise ValueError(
        f"offer_download has no kind {kind!r}; use one of {polly_files.DOWNLOAD_KINDS}"
    )


def _split_artifact(result: Any) -> tuple[Any, dict | None]:
    """A tool result as the model gets it, and the artifact the chat panel shows, when it has one
    (a picture, a download): the artifact goes to the browser alone, never into the model's
    context. An image a command returned as its one row is one too (REQ-2478)."""
    if not isinstance(result, dict):
        return result, None
    image = image_of(result.get("rows"))
    if image is not None:
        content = image.pop("content")
        told = {**result, "columns": list(image), "rows": [image]}
        return told, {"type": "artifact", "kind": "image", "content": content, **image}
    if "artifact" not in result:
        return result, None
    kept = dict(result)
    return kept, {"type": "artifact", **kept.pop("artifact")}


async def _execute_tool(
    state: Any,
    role: str,
    name: str,
    args: dict,
    *,
    scope: Scope,
    request: Any = None,
    attachments: Mapping[str, polly_files.Attachment] = polly_files.NO_ATTACHMENTS,
) -> Any:
    """Run one tool call within ``scope`` (REQ-2253): the domains selected in the domain filter,
    intersected with the role's (``provisa.nl.scope.selected_scope``), or None for no selection.
    Every read the call makes -- the catalog it lists and describes, the statements it runs --
    stays inside it."""
    from provisa.security.selected_domains import within

    with within(scope):
        return await _dispatch_tool(
            state, role, name, args, scope=scope, request=request, attachments=attachments
        )


async def _outcome(
    state: Any,
    role: str,
    call: dict,
    within: contextlib.AbstractContextManager[Any],
    *,
    scope: Scope,
    request: Any,
    attachments: Mapping[str, polly_files.Attachment],
) -> polly_lookups.Outcome:
    """One server tool call run ``within`` its bounds (polly_lookups), a failure told as its
    result."""
    try:
        with within:
            result, artifact = _split_artifact(
                await _execute_tool(
                    state,
                    role,
                    call["name"],
                    dict(call["input"]),
                    scope=scope,
                    request=request,
                    attachments=attachments,
                )
            )
            return polly_lookups.Outcome(
                dumps_plain(result), False, artifact, _row_summary(call, result)
            )
    except Exception as exc:  # noqa: BLE001 - reported back to the model, see pragma
        return polly_lookups.Outcome(tool_error(exc), True, None)


#: The tools whose answer is rows capped by mcp_tools.capped_rows: their summary reaches the
#: browser with the call's end (REQ-2434).
_ROW_ANSWERS = frozenset({"run_sql", "call_command"})


def _row_summary(call: dict, result: Any) -> dict | None:
    """A row answer's count summary for the browser (REQ-2434: a partial or sampled result offers
    Apply to all the data); None for a tool that answers no rows. ``sampled`` is run_sql's alone,
    read from its statement (sql_quoting.is_sample); a command's rows are no sample."""
    if call["name"] not in _ROW_ANSWERS:
        return None
    summary = {
        "row_count": result["row_count"],
        "total_rows": result["total_rows"],
        "truncated": result["truncated"],
        "sampled": False,
    }
    if call["name"] == "run_sql":
        summary["sampled"] = is_sample(call["input"]["sql"], result["total_rows"])
    return summary


#: The tools of an agent whose every row is a governed statement's, run here, or a command's: what
#: they read is noted as they run (``audit.context.noting_tables_read``, REQ-2469).
_NOTES_ITS_READS = frozenset({"run_sql", "offer_download"})
#: Those that answer no row of any table: what the catalog says, the agent's own and the person's
#: files.
_READS_NO_ROWS = frozenset(
    {
        "list_schemas",
        "list_tables",
        "describe_table",
        "describe_role",
        "list_commands",
        "graphql_field_names",
        "cypher_field_names",
        "search_catalog",
        "list_glossary_terms",
        "read_attachment",
        mcp_address.SKILL_TOOL,
        chat_page.UPDATE_RESULTS,
        approvals.ASK,
    }
)


def _as_agent(
    agent: AgentTurn,
    state: Any,
    role: str,
    person: Person,
    convo: list[Any],
    execute: polly_lookups.Execute,
    *,
    scope: Scope,
    request: Any,
) -> Any:
    """``execute`` for an agent's turn (REQ-2465): every call is one made at the agent, as at its
    MCP address, and the tools that are its own are answered here. The image a command returned
    is kept for the result it is (REQ-2478). A ``person`` who may not open the Explore pages is
    shown no query behind an answer (REQ-2469)."""

    def _shown(call: dict, outcome: polly_lookups.Outcome) -> polly_lookups.Outcome:
        artifact = outcome.artifact
        if artifact is None or artifact["type"] != chat_page.MADE:
            return outcome
        hidden = {} if person.explores() else {"queries": {}}
        return outcome._replace(artifact={**artifact, **hidden, "call": call["id"]})

    async def _own(name: str, given: dict) -> tuple[Any, dict | None]:
        if name == mcp_address.SKILL_TOOL:
            return agent.read_skill(given), None
        if name == approvals.ACT:  # REQ-2471
            done = await standing_approval.act(
                state, role, agent, given, scope=scope, request=request
            )
            return done, None
        if name == approvals.ASK:
            return await standing_approval.ask(state, role, agent, given), None
        # On a thread: a chart is drawn by a process of its own.
        version = await asyncio.to_thread(
            functools.partial(agent.updated, with_queries=person.explores()),
            given,
            convo,
            _ANSWER_NOW_PREFIX,
        )
        return None, {"type": "results", "version": version}

    async def _execute(
        call: dict, within: contextlib.AbstractContextManager[Any]
    ) -> polly_lookups.Outcome:
        if not agent.attended or standing_approval.in_unattended_run():
            # REQ-2471: before every step of a run a trigger started, those of an agent it calls
            # among them (REQ-2478). NoApproval is not the model's to read: it ends the turn.
            await standing_approval.still_acts(state)
        # REQ-2469: a tool not known to note what it read may have read any table.
        if call["name"] not in _NOTES_ITS_READS and call["name"] not in _READS_NO_ROWS:
            agent.read.any_table = True
        with (
            noting_tables_read(agent.read)
            if call["name"] in _NOTES_ITS_READS
            else contextlib.nullcontext(),
            mcp_address.serving(agent.served),
            selected_domains.within(None, named=mcp_address.DOMAINS_NAMED),
            # REQ-2478: whatever it is asked, or reads, the turn calls only what the agent names.
            as_command.naming(agent.name, agent.served.commands),
        ):
            if call["name"] not in chat_page.ONLY_READS:
                outcome = await execute(call, within)
                shown = outcome.artifact or {}
                if call["name"] == "call_command" and shown.get("kind") == "image":
                    command = command_tools.served(state, role, call["input"]["name"])
                    assert command is not None  # it has just run
                    agent.pictures[command["name"]] = {c: shown[c] for c in IMAGE_COLUMNS}
                return _shown(call, outcome)
            try:
                with within:
                    answer, artifact = await _own(call["name"], call["input"])
            except Exception as exc:  # noqa: BLE001 - reported back to the model, see pragma
                return polly_lookups.Outcome(tool_error(exc), True, None)
            if artifact is None:
                return polly_lookups.Outcome(dumps_plain(answer), False, None)
            return polly_lookups.Outcome(
                "The Results view shows this now. Answer in the chat, briefly.", False, artifact
            )

    return _execute


def _statements_withheld(agent: AgentTurn | None, person: Person) -> bool:
    """Whether the browser is sent none of the statements the turn runs: an agent's are shown only
    to a person who may open the Explore pages (REQ-2469)."""
    return agent is not None and not person.explores()


def _badge(event: dict, agent: AgentTurn | None, person: Person) -> dict:
    """``event`` as the browser is sent it: a step shows what it was given, a statement among it,
    only where statements are shown."""
    if not _statements_withheld(agent, person) or event["type"] != "tool_use":
        return event
    return {k: v for k, v in event.items() if k != "input"}


def _done(rounds: list[Any], agent: AgentTurn | None, person: Person) -> dict:
    """The end of an answer, with ``rounds``, those of its tool rounds that ran on the server
    alone: the browser sends them again with later questions (as REQ-1850's, of a paused answer),
    so a later answer knows what this one ran and read. They hold its statements, so they are left
    out where those are withheld."""
    if not rounds or _statements_withheld(agent, person):
        return {"type": "done"}
    return {"type": "done", "prior_messages": rounds}


def _source_types(name: str | None) -> dict:
    """REQ-2114: the product's source-type descriptor (provisa/api/admin/source_types.py): every
    offered type in brief, or one in full. An unknown name is refused by name."""
    from provisa.api.admin import source_types as st

    if not name:
        return {
            "types": [st.summary(d) for d in st.source_types()],
            "secret_reference": st.SECRET_REFERENCE,
        }
    d = st.source_type(name)
    return {
        **st.as_json(d),
        "registration": st.registration_json(d),
        "secret_reference": st.SECRET_REFERENCE,
    }


async def _turns_own_tool(state: Any, role: str, tool: str, arguments: dict) -> list[dict]:
    """A catalog read the turn's own tool makes through its system command (REQ-1008): the
    turn's own, so an agent's turn reads it whatever commands the agent names (REQ-2478)."""
    with as_command.as_itself():
        return await tool_commands.call(state, role, tool, arguments)


async def _dispatch_tool(
    state: Any,
    role: str,
    name: str,
    args: dict,
    *,
    scope: Scope,
    request: Any = None,
    attachments: Mapping[str, polly_files.Attachment] = polly_files.NO_ATTACHMENTS,
) -> Any:
    """Dispatch one tool call to the governed MCP tool, with the role pinned by the endpoint.

    `request` is the real, AuthMiddleware-verified HTTP request behind this chat turn -- passed
    to the tools that act as the user through the admin API (REQ-2114). Every other tool ignores
    it. ``attachments`` are the files the person attached in this chat (REQ-2114), the only
    files read_attachment reads."""
    # REQ-1008: the catalog reads call their system commands, as the caller.
    if name == "list_schemas":
        return await _turns_own_tool(state, role, "list_schemas", {})
    if name == "list_tables":
        return await _turns_own_tool(state, role, "list_tables", {"schema": args["schema"]})
    if name == "describe_table":
        return catalog_commands.describe_from_rows(
            await _turns_own_tool(
                state,
                role,
                "describe_table",
                {"schema": args["schema"], "table": args["table"]},
            )
        )
    if name == "describe_role":  # REQ-2082
        described = catalog_commands.role_from_rows(
            await _turns_own_tool(state, role, "describe_role", {})
        )
        # REQ-2246: the command's caller is a role; what the person behind this chat can do is read
        # from their request, as their profile is, so the two agree (an environment they own, a
        # deployment with no sign-in).
        person = await asyncio.to_thread(person_of, state, role, request)
        return {**described, "can_do": can_do.said(person.rights, dict(person.reach))}
    if name == "list_commands":  # REQ-1156
        return catalog_commands.commands_from_rows(
            await _turns_own_tool(state, role, "list_commands", {})
        )
    if name == "graphql_field_names":
        return catalog_commands.graphql_from_rows(
            await _turns_own_tool(
                state,
                role,
                "graphql_field_names",
                {"schema": args["schema"], "table": args["table"]},
            )
        )
    if name == "cypher_field_names":
        return catalog_commands.cypher_from_rows(
            await _turns_own_tool(
                state,
                role,
                "cypher_field_names",
                {"schema": args["schema"], "table": args["table"]},
            )
        )
    # REQ-1008: the search tools call their system commands, as the caller.
    if name == "generate_explore_queries":
        asked = {
            "question": args["question"],
            "domains": search_commands.domain_list(None if scope is None else sorted(scope)),
        }
        if mcp_address.current() is None:
            return search_commands.explore_from_rows(
                await _turns_own_tool(state, role, name, asked)
            )
        # REQ-2465: an agent answers from the rows of the query itself, on its own page.
        answer, detail = search_commands.answer_from_rows(
            await _turns_own_tool(state, role, name, {**asked, "with_rows": True})
        )
        person = await asyncio.to_thread(person_of, state, role, request)
        if not person.explores():
            # REQ-2469: what the model is not told it cannot repeat.
            answer = {k: v for k, v in answer.items() if k != "query"}
        return {**answer, "artifact": {"type": chat_page.MADE, **detail}}
    if name == "search_catalog":
        return search_commands.catalog_from_rows(
            await _turns_own_tool(
                state, role, "search_catalog", {"query": args["query"], "k": int(args.get("k", 5))}
            )
        )
    if name == "search_text":  # REQ-2282
        return text_from_rows(
            await _turns_own_tool(
                state,
                role,
                "search_text",
                {
                    "question": args["question"],
                    "k": int(args.get("k", 5)),
                    "domains": ",".join(args.get("domains") or []),
                    "tables": ",".join(args.get("tables") or []),
                },
            )
        )
    if name == "search_reference_library":  # REQ-2185
        from provisa.reference_library.retrieve import from_rows as library_from_rows

        return library_from_rows(
            await _turns_own_tool(
                state,
                role,
                "search_reference_library",
                {"question": args["question"], "k": int(args.get("k", 5))},
            )
        )
    if name == "search_docs":  # REQ-2114
        return docs_tools.search_docs(args["query"], args["language"])
    if name == "read_doc":  # REQ-2114
        return docs_tools.read_doc(args["address"], args["language"])
    if name == "read_attachment":  # REQ-2114
        return polly_files.read_attachment(
            attachments, args["attachment"], args.get("member"), int(args.get("offset", 0))
        )
    if name == "offer_download":  # REQ-2114
        return await _offer_download(state, role, args, request=request)
    if name == "run_sql":
        # Polly's SQL runs with every identifier quoted; SQL that does not parse runs as written,
        # and the result says why it was not quoted.
        sql, quote_error = quote_identifiers(args["sql"])
        refuse_change(state, role, "sql", sql)  # REQ-2114
        result = await _run_sql(state, role, sql, args)
        if quote_error is not None:
            result["sql_note"] = _unquoted_note(quote_error)
        return result
    if name == "call_command":  # REQ-2246
        if command_tools.change(state, role, args["name"]) is not None:  # REQ-2114
            raise ValueError(
                f"{args['name']} changes data, so the chat does not run it: it is shown to the "
                "user, who must confirm it in their browser before it runs"
            )
        called = command_tools.served(state, role, args["name"])
        if called is not None:
            refuse_changing_arguments(state, role, called, args["arguments"])
        return await run_command(state, role, args["name"], args["arguments"], request=request)
    if name == "render_graph":
        return await _render_graph(
            state, role, args["cypher"], args.get("layout", "force"), request=request
        )
    if name == "explain_sql":
        # Planning a statement runs the commands composed in it (REQ-1159).
        refuse_change(state, role, "sql", args["sql"])
        return await mcp_tools.explain_sql(state, role, args["sql"])
    # REQ-2114: the admin API the UI uses, read and run as the user behind this chat.
    if name == "admin_schema":
        if args.get("type"):
            return admin_api.schema_type(args["type"])
        # REQ-2246: only what the person may do, read now.
        person = await asyncio.to_thread(person_of, state, role, request)
        return admin_api.schema_fields(
            args.get("kind") or "mutation", args.get("search"), rights=person.rights
        )
    if name == "admin_query":
        if request is None:
            raise ValueError("admin_query runs as the user, and this chat carries no request")
        return await admin_api.run_query(args["query"], args.get("variables"), request=request)
    if name == "admin_rest_routes":
        if request is None:
            raise ValueError("admin_rest_routes reads the app, and this chat carries no request")
        # REQ-2246: only what the person may do, read now.
        person = await asyncio.to_thread(person_of, state, role, request)
        return admin_api.rest_routes(request.app, args.get("search"), rights=person.rights)
    if name == "source_types":  # REQ-2114
        return _source_types(args.get("type"))
    if name == "discover_relationships":
        if request is None:
            raise ValueError("discovery runs as the user, and this chat carries no request")
        return await admin_api.discover_relationships(
            state, args["schema"], args["table"], request=request
        )
    if name == "search_govdata_subjects":
        return await mcp_tools.search_govdata_subjects(state, role, args["query"])
    if name == "search_kaggle_datasets":
        return await mcp_tools.search_kaggle_datasets(state, role, args["query"])
    if name == "list_native_tables":
        return await mcp_tools.list_native_tables(
            state, role, args["source_id"], args.get("schema_name", "public")
        )
    if name == "describe_native_table":
        return await mcp_tools.describe_native_table(
            state, role, args["source_id"], args["schema_name"], args["table_name"]
        )
    if name in (
        "list_glossary_terms",
        "list_glossary_findings",
        "create_glossary_term",
        "update_glossary_term",
        "delete_glossary_term",
        "add_glossary_term_edge",
        "remove_glossary_term_edge",
        "ground_glossary_term_to_table",
        "unground_glossary_term_from_table",
        "tag_glossary_term",
        "untag_glossary_term",
        "approve_glossary_term",
        "deprecate_glossary_term",
        "retire_glossary_term",
        "restore_glossary_term",
    ):
        if request is None:
            raise ValueError(f"{name} requires a verified request context")
        if name == "list_glossary_terms":
            return await mcp_tools.list_glossary_terms(
                state, role, request, args.get("q"), args.get("include_deprecated", True)
            )
        if name == "list_glossary_findings":
            return await mcp_tools.list_glossary_findings(state, role, request)
        if name == "create_glossary_term":
            return await mcp_tools.create_glossary_term(
                state, role, request, args["name"], args.get("definition"), args.get("domains")
            )
        if name == "update_glossary_term":
            return await mcp_tools.update_glossary_term(
                state,
                role,
                request,
                int(args["term_id"]),
                name=args.get("name"),
                definition=args.get("definition"),
                export_excluded=args.get("export_excluded"),
            )
        if name in (
            "approve_glossary_term",
            "deprecate_glossary_term",
            "retire_glossary_term",
            "restore_glossary_term",
        ):
            action = name.split("_", 1)[0]
            body = {
                k: args[k]
                for k in ("reason", "retire_on", "successor", "confirm_tag_loss", "carry_tags")
                if k in args
            }
            return await mcp_tools.change_glossary_term_status(
                state, role, request, int(args["term_id"]), action, body
            )
        if name == "delete_glossary_term":
            return await mcp_tools.delete_glossary_term(state, role, request, int(args["term_id"]))
        if name == "add_glossary_term_edge":
            return await mcp_tools.add_glossary_term_edge(
                state,
                role,
                request,
                int(args["term_id"]),
                int(args["to_term_id"]),
                args["rel_type"],
            )
        if name == "ground_glossary_term_to_table":
            return await mcp_tools.ground_glossary_term_to_table(
                state, role, request, int(args["term_id"]), int(args["table_id"])
            )
        if name == "unground_glossary_term_from_table":
            return await mcp_tools.unground_glossary_term_from_table(
                state, role, request, int(args["term_id"]), int(args["table_id"])
            )
        if name == "tag_glossary_term":  # REQ-2145
            return await mcp_tools.tag_glossary_term(
                state, role, request, int(args["term_id"]), args["tag_id"], args.get("reason")
            )
        if name == "untag_glossary_term":
            return await mcp_tools.untag_glossary_term(
                state, role, request, int(args["term_id"]), args["tag_id"]
            )
        return await mcp_tools.remove_glossary_term_edge(
            state, role, request, int(args["term_id"]), int(args["to_term_id"]), args["rel_type"]
        )
    if name in (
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
    ):
        if request is None:
            raise ValueError(f"{name} requires a verified request context")
        if name == "list_data_products":
            return await mcp_tools.list_data_products(state, role, request)
        if name == "list_data_product_findings":
            return await mcp_tools.list_data_product_findings(state, role, request)
        if name in (
            "publish_data_product",
            "deprecate_data_product",
            "retire_data_product",
            "restore_data_product",
        ):
            body = {k: args[k] for k in ("reason", "retire_on", "successor") if k in args}
            return await mcp_tools.change_data_product_status(
                state, role, request, args["id"], name.split("_", 1)[0], body
            )
        if name == "create_data_product":
            return await mcp_tools.create_data_product(
                state,
                role,
                request,
                args["id"],
                args["domain_id"],
                args["name"],
                owners=args.get("owners"),
                owner_roles=args.get("owner_roles"),
                team_role=args.get("team_role"),
                purpose=args.get("purpose", ""),
                limitations=args.get("limitations", ""),
                usage=args.get("usage", ""),
                version=args.get("version"),
                support=args.get("support"),
            )
        if name == "delete_data_product":
            return await mcp_tools.delete_data_product(state, role, request, args["id"])
        if name == "set_data_product_members":
            return await mcp_tools.set_data_product_members(
                state,
                role,
                request,
                args["id"],
                [int(t) for t in args["table_ids"]],
                list(args["command_names"]),
            )
        if name == "upsert_metric":
            return await mcp_tools.upsert_metric(
                state,
                role,
                request,
                args["name"],
                args["expression"],
                datatype=args.get("datatype"),
                description=args.get("description"),
                ai_context=args.get("ai_context"),
                visible_to=args.get("visible_to"),
                public=args.get("public"),
            )
        return await mcp_tools.delete_metric(state, role, request, args["name"])
    if name in model_tool_specs.NAMES:
        return await model_tool_specs.dispatch(state, role, name, args, request)
    if name in model_tool_specs.TAG_NAMES:
        raise ValueError(
            f"{name} is not run by the chat: it is shown to the user, who must confirm it in "
            "their browser before it is written"
        )
    raise ValueError(f"unknown tool {name!r}")


def _to_openai_tool(t: dict) -> dict:
    """Our Anthropic-shaped tool def (name/description/input_schema) -> the OpenAI/aisuite
    function-tool shape every non-Anthropic aisuite provider expects (REQ-1797)."""
    return {
        "type": "function",
        "function": {
            "name": t["name"],
            "description": t["description"],
            "parameters": t["input_schema"],
        },
    }


def _wire_convo_to_openai_messages(convo: list[dict]) -> list[dict]:
    """The WIRE conversation format (Anthropic-shaped content blocks — what every vendor's SSE
    events and the frontend's resume POST already use, REQ-1795) -> aisuite/OpenAI chat messages
    (REQ-1797). Keeping the wire format vendor-neutral like this means useMcpChat.ts needs no
    vendor awareness at all: it always stores/replays wire blocks; only the SERVER, per vendor,
    translates them to what that vendor's API actually needs."""
    out: list[dict] = []
    for msg in convo:
        role, content = msg["role"], msg["content"]
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        if role == "assistant":
            text = "\n".join(b["text"] for b in content if b.get("type") == "text")
            tool_calls = [
                {
                    "id": b["id"],
                    "type": "function",
                    "function": {"name": b["name"], "arguments": json.dumps(b.get("input", {}))},
                }
                for b in content
                if b.get("type") == "tool_use"
            ]
            entry: dict[str, Any] = {"role": "assistant", "content": text or None}
            if tool_calls:
                entry["tool_calls"] = tool_calls
            out.append(entry)
        else:
            # A user-role wire turn carrying tool_result blocks from a prior paused turn — each
            # becomes its own role="tool" message (OpenAI's convention; Anthropic bundles them
            # into one user-role message instead, which is what `content` still looks like here).
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    out.append(
                        {
                            "role": "tool",
                            "tool_call_id": b["tool_use_id"],
                            "content": b.get("content", ""),
                        }
                    )
                else:
                    out.append({"role": role, "content": content})
                    break
    return out


def _openai_message_to_wire_blocks(message: Any) -> list[dict]:
    """An aisuite/OpenAI-shaped response message -> the shared wire content-block format
    (REQ-1797) — so the SSE events this vendor path emits are indistinguishable, on the wire,
    from Anthropic's."""
    blocks: list[dict] = []
    text = getattr(message, "content", None)
    if text:
        blocks.append({"type": "text", "text": text})
    for tc in getattr(message, "tool_calls", None) or []:
        try:
            args = json.loads(tc.function.arguments or "{}")
        except (ValueError, TypeError):
            args = {}
        blocks.append({"type": "tool_use", "id": tc.id, "name": tc.function.name, "input": args})
    items = getattr(message, "output_items", None)
    if items:
        blocks.append({"type": _OPENAI_ITEMS, "items": items})
    return blocks


# REQ-1797: the OpenAI models Polly reaches through OpenAI's Responses API. Read 2026-12-25 from the
# model pages (developers.openai.com/api/docs/models/<id>) and the GPT-6 and GPT-6.2 guides.
_OPENAI_RESPONSES_MODELS = frozenset(
    {
        # Chat Completions answers these, but refuses them function tools whatever else is sent.
        # OpenAI's pages say so of each but gpt-6.3-astra, whose page is silent: its own refusal
        # does (a real call, 2026-12-25).
        "gpt-6-astra",
        "gpt-6.1-sol",
        "gpt-6.1-terra",
        "gpt-6.2-astra",
        "gpt-6.2-sol",
        "gpt-6.3-astra",
        # Chat Completions does not serve these at all.
        "gpt-5.2-pro",
        "gpt-5.4-pro",
        "gpt-5.5-pro",
        "gpt-5.3-codex",
        "gpt-5.6-cyber",
        "gpt-6-cyber",
        "gpt-6.2-cyber",
    }
)
# A model's dated snapshot (gpt-5.5-pro-2026-04-23), or its healthcare edition, which OpenAI's
# model list names and its pages do not: gpt-6-astra-healthcare refuses tools as gpt-6-astra does.
_OPENAI_MODEL_EDITION = re.compile(r"(-healthcare)?(-\d{4}-\d{2}-\d{2})?$")

# The wire block that carries a Responses reply's own output items, as OpenAI sent them, beside the
# text and tool_use blocks every vendor's reply becomes. A reasoning model's reasoning has to go
# back with its tool calls' results, unchanged, and the turn may pause for the browser in between.
_OPENAI_ITEMS = "openai_items"


def _needs_responses_api(model: str) -> bool:
    """Whether OpenAI's own ``model`` calls tools only through the Responses API."""
    return _OPENAI_MODEL_EDITION.sub("", model, count=1) in _OPENAI_RESPONSES_MODELS


def _without_openai_items(convo: list[Any]) -> list[Any]:
    """``convo`` without the blocks only OpenAI's Responses API reads: Anthropic refuses a block
    it does not know, and the browser resends a conversation after its vendor changed."""
    return [
        m
        if isinstance(m["content"], str)
        else {**m, "content": [b for b in m["content"] if b.get("type") != _OPENAI_ITEMS]}
        for m in convo
    ]


def _wire_convo_to_responses_input(convo: list[dict]) -> list[dict]:
    """The wire conversation -> the Responses API's input items (REQ-1797). A reply that API gave
    goes back as the items it was; another vendor's is written from its text and tool calls."""
    out: list[dict] = []
    for msg in convo:
        role, content = msg["role"], msg["content"]
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        if role == "user":
            text = _result_text([b for b in content if b["type"] == "text"])
            out.extend(
                {
                    "type": "function_call_output",
                    "call_id": b["tool_use_id"],
                    "output": _result_text(b.get("content")),
                }
                for b in content
                if b["type"] == "tool_result"
            )
            if text:
                out.append({"role": role, "content": text})
            continue
        calls = [b for b in content if b["type"] == "tool_use"]
        kept = [item for b in content if b["type"] == _OPENAI_ITEMS for item in b["items"]]
        if kept:
            # The ids are the tool_use blocks': polly_tool_ids may have rewritten one, with its
            # result's.
            ids = iter([c["id"] for c in calls])
            out.extend(
                {**item, "call_id": next(ids)} if item["type"] == "function_call" else item
                for item in kept
            )
            continue
        text = "\n".join(b["text"] for b in content if b["type"] == "text")
        if text:
            out.append({"role": role, "content": text})
        out.extend(
            {
                "type": "function_call",
                "call_id": c["id"],
                "name": c["name"],
                "arguments": json.dumps(c["input"]),
            }
            for c in calls
        )
    return out


def _responses_create(
    client: Any, model: str, system: str, convo: list[dict], tools: list[dict], *, last_round: bool
) -> Any:
    """One model call through OpenAI's Responses API, answered in the shape of a Chat Completions
    reply, so the loop reads its text, calls, stop reason and usage as any other vendor's. The
    message's ``output_items`` are the reply's own items (see _OPENAI_ITEMS)."""
    from aisuite.provider import LLMError

    messages = _wire_convo_to_responses_input(convo)
    if last_round:
        messages.append(_LAST_ROUND_INSTRUCTION)
    try:
        resp = client.responses.create(
            model=model,
            # The system prompt is the first message, not `instructions`: from GPT-6.2 on, those
            # are placed after the input and never read from the prompt cache.
            input=[{"role": "developer", "content": system}, *messages],
            tools=[
                {
                    "type": "function",
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["input_schema"],
                    # Unsaid, this API rewrites a schema to its strict form, where every optional
                    # argument is required; Chat Completions does not.
                    "strict": False,
                }
                for t in tools
            ],
            # The last round calls no tool. The definitions stay: a changed prefix loses the
            # prompt cache and, from GPT-6.2 on, the reasoning.
            tool_choice="none" if last_round else "auto",
            max_output_tokens=_MAX_TOKENS,
            store=False,  # this API keeps a reply for 30 days unless told not to
        )
    except Exception as e:
        # As aisuite's provider raises a Chat Completions call's.
        raise LLMError(f"An error occurred: {e}") from e
    if resp.status not in ("completed", "incomplete"):
        why = resp.error.message if resp.error is not None else f"status {resp.status!r}"
        raise LLMError(f"An error occurred: {why}")
    calls = [item for item in resp.output if item.type == "function_call"]
    if resp.status == "incomplete":
        # Cut short, so a call in it may be the start of one: not "tool_calls", and never run.
        reason = resp.incomplete_details.reason
        finish_reason = "length" if reason == "max_output_tokens" else reason
    else:
        finish_reason = "tool_calls" if calls else "stop"
    message = SimpleNamespace(
        content="\n".join(
            part.text if part.type == "output_text" else part.refusal
            for item in resp.output
            if item.type == "message"
            for part in item.content
        ),
        tool_calls=[
            SimpleNamespace(
                id=c.call_id, function=SimpleNamespace(name=c.name, arguments=c.arguments)
            )
            for c in calls
        ],
        output_items=[item.model_dump(mode="json", exclude_unset=True) for item in resp.output],
    )
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish_reason)],
        usage=SimpleNamespace(
            prompt_tokens=resp.usage.input_tokens,
            completion_tokens=resp.usage.output_tokens,
            prompt_tokens_details=resp.usage.input_tokens_details,
        ),
    )


def _unquoted_note(error: str) -> str:
    return f"The SQL could not be read to quote its names, so it is used as written: {error}"


def _prepare_client_call(
    call: dict,
    confirmation: str | None = None,
    *,
    org_id: str | None = None,
    command: dict | None = None,
) -> tuple[dict, str | None]:
    """A client tool call as the browser receives it, and a note for the user when there is one.

    SQL handed to the SQL explorer has every identifier quoted (a reserved word as a column name
    otherwise breaks it). SQL that does not parse is handed on unchanged, and the note says why.
    A ``confirmation`` -- what the navigate's result can confirm -- travels with the call, and the
    browser adds it to the result it returns. An upload_code call is handed as the admin_request
    that keeps its code in ``org_id``, the request's active organization (_refused_client_calls
    has refused it when there is none). A page that may not run what it is handed gets it unrun
    (_left_to_run). ``command`` is the admin_request a call_command that
    changes data is handed as (_proposed_commands).
    """
    if command is not None:
        return {**call, "name": "admin_request", "input": command}, None
    if confirmation is not None:
        call = {**call, "confirmation": confirmation}
    call = _left_to_run(call)
    if call["name"] == UPLOAD_CODE:
        assert org_id is not None  # _refused_client_calls refuses an upload with no org
        handed = code_upload.as_admin_request(call["input"], org_id)
        return {**call, "name": "admin_request", "input": handed}, None
    if call["name"] in model_tool_specs.TAG_NAMES:
        handed = tag_edit.as_admin_mutation(call["name"], call["input"])
        return {**call, "name": "admin_mutation", "input": handed}, None
    state = call["input"].get("state") if call["name"] == "navigate" else None
    if not isinstance(state, dict) or not isinstance(state.get("sql"), str):
        return call, None
    sql, error = quote_identifiers(state["sql"])
    prepared = {**call, "input": {**call["input"], "state": {**state, "sql": sql}}}
    return prepared, None if error is None else _unquoted_note(error)


def tool_error(exc: BaseException) -> str:
    """A failed tool's result, as the model is told it: its text told as a client is told an
    error's, since the model's answer returns to the caller (REQ-2087). A caller error (ApiError)
    is told by its message, the ``detail`` its HTTP error response carries (REQ-1008), never the
    exception's ``<status>: <message>`` text."""
    from provisa.api.errors import ApiError

    text = exc.detail if isinstance(exc, ApiError) else exc
    return client_text(f"Error: {text}")


def _session_write_problem(call: dict, query: str) -> str | None:
    """Why a statement that writes cannot be put in the Graph page's editor, or None: it parses
    as a write, and it is held (state.hold="write") so it runs only when the user presses Run."""
    from provisa.cypher.parser import CypherParseError, parse_cypher_statement
    from provisa.gql.translator_types import CypherTranslateError

    try:
        parse_cypher_statement(query)
    except (CypherParseError, CypherTranslateError) as exc:
        return str(exc)
    if (call["input"].get("state") or {}).get("hold") != "write":
        return (
            'it writes, and a write opens unrun for the user to press Run: set state.hold="write"'
        )
    return None


async def _checked_graph_navigates(
    state: Any, role: str, calls: list[dict], *, scope: Scope, request: Any
) -> tuple[dict[str, str], dict[str, str]]:
    """Each Graph page navigate, by call id: refused -- its Cypher statement could not run, or
    would draw no edges -- with the tool result the model gets instead (the statement never
    reaches the page, and the model corrects it); or let through, with what the navigate's result
    can confirm. The browser reports only that it navigated, never what the page drew, so the
    confirmation says what the page was handed and that the drawing is not reported back.

    REQ-2176: a read is checked in the user's own graph session, so a label it holds is matched;
    a write to it (CREATE, MERGE, SET, REMOVE, DELETE) is put in the editor, held, for the user
    to run."""
    from provisa.api.mcp.cypher_check import check_graph_read, graph_query
    from provisa.cypher.parser import writes_in
    from provisa.security.selected_domains import within

    refused: dict[str, str] = {}
    confirmed: dict[str, str] = {}
    for call in calls:
        if call["name"] != "navigate" or not str(call["input"].get("route") or "").startswith(
            "/graph"
        ):
            continue
        query = graph_query(call)
        if query is None:
            view = (call["input"].get("state") or {}).get("view")
            if view:
                confirmed[call["id"]] = (
                    f"The Graph page was asked to set its view to {json.dumps(view)} on the graph "
                    "already on screen; the page does not report back what it drew."
                )
            continue
        if writes_in(query):
            problem = _session_write_problem(call, query)
            if problem is not None:
                refused[call["id"]] = client_text(
                    "Not navigated: this Cypher write was not put on the Graph page. "
                    f"{problem}. Correct it and navigate again."
                )
                continue
            confirmed[call["id"]] = (
                "The Graph page editor was handed the write, unrun: it writes the user's graph "
                "session only when the user presses Run, and the page does not report back "
                "whether they did."
            )
            continue
        async with _users_graph_session(state, request):
            with within(scope):  # REQ-2253: a statement outside the selected domains does not run
                read = await check_graph_read(state, role, query)
        if read.problem is not None:
            refused[call["id"]] = client_text(
                "Not navigated: this Cypher statement does not run, so it was not put on the "
                f"Graph page. {read.problem}. Correct the statement and navigate again."
            )
            continue
        drawn = {
            kind: [name for name, k in read.columns.items() if k == kind]
            for kind in ("node", "edge", "path")
        }
        confirmed[call["id"]] = (
            "The Graph page was handed the statement, which checks clean and returns "
            + "; ".join(f"{kind} column(s) {', '.join(n)}" for kind, n in drawn.items() if n)
            + ". The page runs it; it does not report back the rows it drew."
        )
    return refused, confirmed


def _refused_tag_edits(calls: list[dict]) -> dict[str, str]:
    """Each tag edit that cannot be put to the person, by call id, with why: an object key that
    names no object, a malformed citation. The model corrects it; nothing is shown or written."""
    refused: dict[str, str] = {}
    for call in calls:
        if call["name"] not in model_tool_specs.TAG_NAMES:
            continue
        try:
            tag_edit.as_admin_mutation(call["name"], call["input"])
        except (ValueError, KeyError, TypeError) as problem:
            refused[call["id"]] = f"Not proposed: {problem}"
    return refused


def _active_org(request: Any) -> str | None:
    """The organization the chat's request acts in, as the admin routes read it."""
    return None if request is None else getattr(request.state, "active_org_id", None)


#: The only pages that may run what a navigate hands them as they open, each judged by its
#: statement: its language, the state key it is under, and whether the page runs it unless held
#: (else only with autoRun). A page not named here is never handed autoRun (_left_to_run).
_STATEMENT_PAGES = {
    "/sql": ("sql", "sql", False),
    "/query": ("graphql", "query", False),
    "/graph": ("cypher", "query", True),
    "/sparql": ("sparql", "query", True),
}


#: The pages that take a request or code to run, which no statement rule reads.
_RUN_BY_USER = frozenset({"/openapi", "/grpc", "/python", "/notebook", "/jsonapi", "/odata"})

_NOT_RUN = (
    "Nothing was run: the page is filled in and waits for the user, who runs it with the page's "
    "own button (Run, Send or Execute). Tell the user that, and do not say what it returned."
)

#: The MCP explorer: its agent acts on a question at once, with tools that change things, and the
#: page can ask the person nothing. A question she hands it is put in its input, theirs to send.
_ASKED_BY_USER = "/explore"
_ASKED, _DRAFT = "mcpQuestion", "mcpDraft"

_NOT_SENT = (
    "Nothing was sent: the question is in the MCP explorer's input and waits for the user to "
    "press Send. Tell the user that, and do not say what its agent answered."
)


def _page_of(route: Any) -> str:
    """The page a navigate's route opens, however it is written: the browser's router ignores
    letter case, repeated and trailing slashes, and percent-encoding."""
    path = unquote(re.split(r"[?#]", str(route or ""), maxsplit=1)[0])
    return posixpath.normpath("/" + path.lstrip("/")).lower()


def _is_press(step: Any) -> bool:
    return isinstance(step, dict) and step.get("do") == "press"


def _left_to_run(call: dict) -> dict:
    """REQ-2114: a navigate to a page outside _STATEMENT_PAGES as it is handed on: without the
    autoRun that would run what it carries, with a result that says nothing was run, and, on a
    page the user runs, with each press waiting for the user's yes. A question for the MCP
    explorer is handed on unsent. Any other call as it is."""
    given = call["input"]
    if call["name"] != "navigate":
        return call
    page = _page_of(given.get("route"))
    if page in _STATEMENT_PAGES:
        return call
    handed, steps = given.get("state"), given.get("actions")
    by_user = page in _RUN_BY_USER or page == _ASKED_BY_USER
    pressed = False
    if by_user and isinstance(steps, list):
        pressed = any(_is_press(step) for step in steps)
        asked = [{**step, "changes": True} if _is_press(step) else step for step in steps]
        given = {**given, "actions": asked}
    if (
        page == _ASKED_BY_USER
        and isinstance(handed, dict)
        and (_ASKED in handed or _DRAFT in handed)
    ):
        unsent = {_DRAFT if key == _ASKED else key: value for key, value in handed.items()}
        given = {**given, "state": unsent}
        if not pressed:
            call = {**call, "confirmation": _NOT_SENT}
    elif isinstance(handed, dict) and (page in _RUN_BY_USER or "autoRun" in handed):
        unrun = {key: value for key, value in handed.items() if key != "autoRun"}
        given = {**given, "state": unrun}
        # A press may have run it, with the user's yes: the steps' own results say what was pressed.
        if not pressed:
            call = {**call, "confirmation": _NOT_RUN}
    return {**call, "input": given}


def _refused_runs(state: Any, role: str, calls: list[dict]) -> dict[str, str]:
    """REQ-2114: each navigate whose page would at once run a statement that changes something, by
    call id, with why. One opened unrun waits for the user's Run, and is let through."""
    refused: dict[str, str] = {}
    for call in calls:
        handed = call["input"].get("state")
        if call["name"] != "navigate" or not isinstance(handed, dict):
            continue
        page = _page_of(call["input"].get("route"))
        if page not in _STATEMENT_PAGES:
            continue
        language, key, runs_unless_held = _STATEMENT_PAGES[page]
        runs = not handed.get("hold") if runs_unless_held else handed.get("autoRun") is True
        if not runs or not isinstance(handed.get(key), str):
            continue
        try:
            refuse_change(state, role, language, handed[key])
        except ValueError as why:
            refused[call["id"]] = client_text(f"Not navigated: {why}")
    return refused


def _refused_pages(state: Any, role: str, calls: list[dict], request: Any) -> dict[str, str]:
    """REQ-2469: each navigate to an Explore page, by call id, for a person who may not open it."""
    wanted = {}
    for call in calls:
        if call["name"] == "navigate":
            page = "/" + urlsplit(str(call["input"].get("route") or "")).path.strip("/")
            if page in EXPLORE_PAGES:
                wanted[call["id"]] = page
    right = Capability.QUERY_DEVELOPMENT.value
    if not wanted or right in rights_held(state, role, request):
        return {}
    return {
        call_id: f"Not navigated: {page} needs the {right} right, which this person does not "
        "hold. Answer them in the chat, and offer no link to that page."
        for call_id, page in wanted.items()
    }


def _refused_client_calls(state: Any, role: str, calls: list[dict], request: Any) -> dict[str, str]:
    """Each client call that cannot be put to the person, by call id, with why: a tag edit
    _refused_tag_edits refuses, a navigate _refused_runs refuses, or an upload_code with no
    organization or no usable files."""
    refused = _refused_tag_edits(calls) | _refused_runs(state, role, calls)
    for call in calls:
        if call["name"] == UPLOAD_CODE:
            why = code_upload.refusal(call["input"], _active_org(request))
            if why is not None:
                refused[call["id"]] = why
    return refused


def _proposed_commands(
    state: Any, role: str, calls: list[dict], scope: Scope
) -> tuple[dict[str, dict], dict[str, str]]:
    """REQ-2114: each call_command that changes data, by call id: the admin_request the person
    confirms, or why it cannot be put to them. Any other call is in neither and runs at once."""
    proposed: dict[str, dict] = {}
    refused: dict[str, str] = {}
    for call in calls:
        given = call["input"]
        # A call missing its name or arguments is answered as a failed tool call, below.
        if call["name"] != "call_command" or "arguments" not in given:
            continue
        if not isinstance(given.get("name"), str):
            continue
        command = command_tools.change(state, role, given["name"])
        if command is None:
            continue
        try:
            proposed[call["id"]] = command_tools.as_admin_request(
                command, given["name"], given["arguments"], scope
            )
        except ValueError as problem:
            refused[call["id"]] = client_text(f"Not proposed: {problem}")
    return proposed, refused


def _split_tool_calls(
    calls: list[dict], confirmed_first: Collection[str] = ()
) -> tuple[list[dict], list[dict]]:
    """Normalized {id, name, input} tool calls -> (client_calls, server_calls). The ids in
    ``confirmed_first`` are commands the person confirms (_proposed_commands), so the browser's."""
    client_calls: list[dict] = []
    server_calls: list[dict] = []
    for call in calls:
        browser = call["name"] in _CLIENT_TOOL_NAMES or call["id"] in confirmed_first
        (client_calls if browser else server_calls).append(call)
    return client_calls, server_calls


_NOBODY_CONFIRMS = (
    "Not run: this command changes data, and nobody is there to confirm it. If the approval "
    f"plainly covers it, make it with {approvals.ACT}; if not, leave it with {approvals.ASK}."
)


def _calls_of(
    state: Any,
    role: str,
    calls: list[dict],
    scope: Scope,
    *,
    helper: bool,
    agent: AgentTurn | None,
    tools: list[dict],
) -> tuple[dict[str, dict], dict[str, str], list[dict], list[dict]]:
    """One reply's calls sorted: the commands the person confirms (_proposed_commands), those
    refused, the browser's and the server's. A helper has neither person nor browser: all of its
    calls are answered here, any but a lookup refused (REQ-2470). An ``agent`` has the ``tools`` it
    was given: a call of another of the engine's is refused."""
    if helper:
        return {}, {}, [], calls
    proposed, refused = _proposed_commands(state, role, calls, scope)
    if agent is not None:
        # REQ-2478: a change is put to the person only of a command the agent names.
        for call in list(proposed):
            given = next(c for c in calls if c["id"] == call)["input"]
            command = command_tools.change(state, role, given["name"])
            assert command is not None  # it was proposed for it
            why = as_command.not_named(agent.name, agent.served.commands, command)
            if why is not None:
                refused[call] = f"Error: refused: {why}"
                del proposed[call]
    if agent is not None and agent.called:
        refused |= {
            call: "Error: this changes data, which only a person confirms, and nobody is here to: "
            "you were called as a command. Do without it."
            for call in proposed
        }
        proposed = {}
    if agent is not None:
        if not agent.attended:  # REQ-2471: nobody is there to confirm one
            refused |= dict.fromkeys(proposed, _NOBODY_CONFIRMS)
            proposed = {}
        for call in calls:
            if call["name"] == approvals.PROPOSE:
                try:
                    proposed[call["id"]] = approvals.as_admin_request(agent.name, call["input"])
                except ValueError as problem:
                    refused[call["id"]] = client_text(f"Not proposed: {problem}")
        offered = {t["name"] for t in tools}
        refused |= {
            c["id"]: f"Error: the agent {agent.name} has no tool {c['name']!r}"
            for c in calls
            if c["name"] not in offered
        }
    return proposed, refused, *_split_tool_calls(calls, {*proposed, *refused})


_EPHEMERAL = {"type": "ephemeral"}

# REQ-1838: the most one model call may generate, thinking included, on every vendor. A call
# with no cap lets a gateway reserve the model's whole output limit against the account's credit
# (OpenRouter refuses the call with 402 when that reservation exceeds it) and puts no bound on
# what one call can spend.
_MAX_TOKENS = 32000


# REQ-1838: a turn whose rounds all ran out still calling tools (the last one is asked to call
# none, but a provider may not honour that) ends saying so, never in silence.
# A text that ends a turn without an answer carries ``unanswered``: a helper's part failed then.
# REQ-1838: a final round that answered nothing -- blank text and no tool call -- ends saying so,
# with the model's own stop reason. DeepSeek did, twice in bake-off run 38635124027, and the turn
# showed an empty reply; a maintainer's "yes. upload it." ended "please ask again" with every tool
# call green and nothing to say why.
def _blank_ending(stop_reason: str) -> dict:
    return {
        "type": "text",
        "text": (
            f"\n\n(The model returned no answer: it stopped with stop reason {stop_reason!r}, "
            "and no tool call failed — please ask again.)"
        ),
        "unanswered": True,
    }


def _block_field(block: Any, key: str) -> Any:
    """``key`` of a content block: a wire dict (the browser's resumed history) or an SDK block
    (a round this loop appended to ``convo``)."""
    return block.get(key) if isinstance(block, dict) else getattr(block, key, None)


def _result_text(content: Any) -> str:
    """A tool result's content as text: a string, or a list of text blocks."""
    if isinstance(content, str):
        return content
    return "".join(str(_block_field(b, "text") or "") for b in content or ())


# A round that answered nothing -- blank text and no tool call -- while the turn has rounds left
# is asked once to answer, not ended: after a refused tool call (run_sql on information_schema,
# V006) the model ended its turn blank with seven rounds unused, and the user saw only "The model
# returned no answer". Told this, it tries another tool or says what failed and why. A second
# blank round ends the turn with _no_answer.
#
# REQ-1838/2114: when tool calls failed this turn, the nudge names each one and its error
# explicitly so the model can retry with corrected SQL or explain what it could not read.
#: First phrase common to both the static and dynamic answer-now messages; _failed_tool_calls
#: skips messages that start with it so they are not counted as the user's question.
_ANSWER_NOW_PREFIX = "Your last reply was empty."
#: The chat's own message, which no person wrote (``agents.plan_fix`` reads a run past it).
ANSWER_NOW_PREFIX = _ANSWER_NOW_PREFIX

_ANSWER_NOW = (
    _ANSWER_NOW_PREFIX + " Reply now. If a tool call failed, its error is above: call "
    "another tool that can do what was asked (the catalog is read with list_schemas, "
    "list_tables, describe_table, search_catalog and list_glossary_terms, and run_sql reads the "
    "meta and ontology system schemas; there is no information_schema). If no tool can, say "
    "in plain text what you tried, what failed and why."
)


def _answer_now(convo: list[Any]) -> dict:
    """The user turn that asks a blank round's model to reply.

    When tool calls failed this turn, names each one and its error explicitly so the model can
    either retry with corrected SQL or explain what it could not read and why — not just 'the
    error is above'. When no call failed, returns the static _ANSWER_NOW message.
    """  # REQ-1838, REQ-2114
    failed = _failed_tool_calls(convo)
    if not failed:
        return {"role": "user", "content": _ANSWER_NOW}
    lines = [
        f"- {name}: {error}" + (f" ({times} times)" if times > 1 else "")
        for name, error, times in failed
    ]
    return {
        "role": "user",
        "content": (
            f"{_ANSWER_NOW_PREFIX} These tool calls failed:\n" + "\n".join(lines) + "\n\n"
            "Reply now. Call a different tool that can answer the question (the catalog is read "
            "with list_schemas, list_tables, describe_table, search_catalog and "
            "list_glossary_terms; run_sql reads the meta and ontology system schemas; there is no "
            "information_schema). If no tool can answer, say in plain text what you tried, what "
            "failed and why."
        ),
    }


def _failed_tool_calls(convo: list[Any]) -> list[tuple[str, str, int]]:
    """This turn's failed tool calls -- since the user's question, rounds resumed after a client
    tool included, and the request to reply after a blank round (_ANSWER_NOW) not a question --
    as (tool, error, times), each distinct one once, in the order first seen."""
    start = 0
    for i in range(len(convo) - 1, -1, -1):
        message = convo[i]
        role = message["role"] if isinstance(message, dict) else message.role
        content = message["content"] if isinstance(message, dict) else message.content
        if isinstance(content, str) and content.startswith(_ANSWER_NOW_PREFIX):
            continue
        if role == "user" and (
            isinstance(content, str)
            or any(_block_field(b, "type") != "tool_result" for b in content)
        ):
            start = i
            break
    names: dict[str, str] = {}
    failed: dict[tuple[str, str], int] = {}
    for message in convo[start:]:
        content = message["content"] if isinstance(message, dict) else message.content
        if isinstance(content, str):
            continue
        for block in content:
            kind = _block_field(block, "type")
            if kind == "tool_use":
                names[_block_field(block, "id")] = _block_field(block, "name")
            elif kind == "tool_result" and _block_field(block, "is_error"):
                key = (
                    names[_block_field(block, "tool_use_id")],
                    _result_text(_block_field(block, "content")),
                )
                failed[key] = failed.get(key, 0) + 1
    return [(name, error, times) for (name, error), times in failed.items()]


def _no_answer(convo: list[Any], stop_reason: str) -> dict:
    """REQ-1838: the ending of a turn whose final round answered nothing. After tool calls that
    failed, it names each one and its error, so the user is told why rather than only asked to
    try again; with none failed, it states the model's stop reason."""
    failed = _failed_tool_calls(convo)
    if not failed:
        return _blank_ending(stop_reason)
    lines = [
        f"- {name}: {error}" + (f" ({times} times)" if times > 1 else "")
        for name, error, times in failed
    ]
    return {
        "type": "text",
        "text": "\n\n(The model returned no answer. These tool calls failed:\n"
        + "\n".join(lines)
        + ")",
        "unanswered": True,
    }


# REQ-1838: the last round is told why it has no tools, so it answers instead of reaching for one:
# OpenRouter's Gemini and Qwen routes returned tool calls on a round sent with none, and Kimi wrote
# one out as text (bake-off run 38639158659).
_LAST_ROUND_INSTRUCTION = {
    "role": "user",
    "content": (
        "You have no tool calls left: answer the question now from the results above, in plain "
        "text."
    ),
}

# A tool call written as text instead of made -- Kimi's ` tool="run_sql" index="1" key="sql"
# type="string"SELECT ...`, or a model's own call markup -- is not an answer.
_TOOL_NAMES_PATTERN = "|".join(re.escape(t["name"]) for t in [*_TOOLS, *_CLIENT_TOOLS])
_TEXT_TOOL_CALL = re.compile(
    rf'tool="(?:{_TOOL_NAMES_PATTERN})"|<\|?tool_calls?\b|<function[=\s(]'
    rf'|"name"\s*:\s*"(?:{_TOOL_NAMES_PATTERN})"\s*,\s*"(?:arguments|parameters)"'
)


def _is_answer(text: str | None) -> bool:
    """Whether a final round's text answers: not blank, and not a tool call written as text."""
    if text is None or not text.strip():
        return False
    return _TEXT_TOOL_CALL.search(text) is None


_STEPS_SPENT = {
    "type": "text",
    "text": (
        "\n\n(Stopped after the most steps one question may take, before finishing — please "
        "ask a narrower question.)"
    ),
    "unanswered": True,
}


def output_cap(
    provider_key: str, custom_endpoint: bool, limit: int = _MAX_TOKENS
) -> dict[str, Any]:
    """An output limit (``limit``, _MAX_TOKENS for Polly's own calls) as the aisuite provider's
    own call takes it. OpenAI's own API takes
    ``max_completion_tokens`` (its reasoning models refuse ``max_tokens``); an OpenAI-wire
    endpoint (OpenRouter, LiteLLM, vLLM) and Anthropic take ``max_tokens``; Ollama's own API takes
    ``options.num_predict``. aisuite's Google provider passes no generation limit on to Google
    (it builds its GenerationConfig from the temperature alone), so a cap for it is refused by
    name rather than sent to be dropped."""
    if provider_key == "openai" and not custom_endpoint:
        return {"max_completion_tokens": limit}
    if provider_key == "ollama":
        return {"options": {"num_predict": limit}}
    if provider_key == "google":
        raise ValueError(
            "Provisa cannot cap a Google model's output through aisuite's Google provider; "
            "reach the model through an OpenAI-wire endpoint (e.g. OpenRouter) instead"
        )
    return {"max_tokens": limit}


def _cached_tools(tools: list[dict]) -> list[Any]:
    """REQ-2012: the tool definitions, Anthropic's hosted tools first, with a prompt-cache
    breakpoint on the last. The definitions are the same bytes on every call for the same rights
    (REQ-2246), so every call after the first reads them from the cache instead of paying for them
    again; each distinct set of rights writes its own once."""
    return [*tools[:-1], {**tools[-1], "cache_control": _EPHEMERAL}]


# REQ-2012: the models an OpenAI-wire gateway (OpenRouter) caches only where a block says so.
# Each round's conversation gets a breakpoint on its last message, as the Anthropic path's does
# (_with_cache_breakpoint), so the next round reads the turn so far from the cache: with the
# system prompt's, two of the four breakpoints a request may carry. Gemini uses the last one.
_GATEWAY_CACHED_MODELS = ("anthropic/", "google/")


def _with_openai_cache_breakpoint(messages: list[dict]) -> list[dict]:
    """``messages`` (OpenAI wire) with a prompt-cache breakpoint on the last one that has content:
    its text as a content part carrying cache_control. A copy; the conversation is unchanged."""
    for i in range(len(messages) - 1, -1, -1):
        content = messages[i].get("content")
        if not content:
            continue  # an assistant turn that only called tools carries no text to mark
        parts = (
            [{"type": "text", "text": content}]
            if isinstance(content, str)
            else [dict(part) for part in content]
        )
        parts[-1] = {**parts[-1], "cache_control": _EPHEMERAL}
        return [*messages[:i], {**messages[i], "content": parts}, *messages[i + 1 :]]
    raise ValueError("a conversation with no message that has content has nothing to cache")


def _cached_system(system: str) -> list[Any]:
    """REQ-2012: the system prompt as one cached block, read from the cache after the first call."""
    return [{"type": "text", "text": system, "cache_control": _EPHEMERAL}]


def _as_sent(block: Any) -> dict[str, Any]:
    """``block`` of the model's reply as the model sent it: what goes back to it in a later request,
    which Anthropic refuses for any field it does not know ("Extra inputs are not permitted").

    The SDK's own serializer drops the same two kinds of field: one it marks ``__api_exclude__``
    (a text block's ``parsed_output``), and one the reply never held. A streamed block of a type
    its reply union has no class for -- a hosted web search's ``code_execution_tool_result`` -- is
    read as a text block, with an empty ``text`` and ``citations`` of its own."""
    return block.model_dump(exclude_unset=True, exclude=getattr(block, "__api_exclude__", None))


def _with_cache_breakpoint(convo: list[Any]) -> list[Any]:
    """REQ-2012: ``convo`` with a prompt-cache breakpoint on its last block, so a tool round trip
    (and the next turn) reads everything before it from the cache. A copy: ``convo`` itself, which
    goes back to the browser, is left as it is."""
    if not convo:
        return convo
    last = convo[-1]
    role = last["role"] if isinstance(last, dict) else last.role
    content = last["content"] if isinstance(last, dict) else last.content
    if isinstance(content, str):
        blocks: list[Any] = [{"type": "text", "text": content}]
    else:
        blocks = [b if isinstance(b, dict) else _as_sent(b) for b in content]
    if not blocks:
        return convo
    blocks = [*blocks[:-1], {**blocks[-1], "cache_control": _EPHEMERAL}]
    return [*convo[:-1], {"role": role, "content": blocks}]


async def _run_chat_anthropic(
    state: Any,
    role: str,
    convo: list[Any],
    *,
    max_iterations: int,
    budget: Any,
    scope: Scope,
    person: Person,
    request: Any = None,
    current_route: str | None = None,
    attachments: Mapping[str, polly_files.Attachment] = polly_files.NO_ATTACHMENTS,
    helper: bool = False,
    news: str | None = None,
    agent: AgentTurn | None = None,
) -> AsyncGenerator[dict]:
    """The original REQ-1008/1795/1796 loop: Anthropic's own Messages API, including the
    Anthropic-only hosted web_search/web_fetch tools. Unchanged behavior from before REQ-1797.
    ``helper``: this conversation is a helper's (REQ-2470), not the person's."""
    from anthropic import AsyncAnthropic, omit

    from provisa.llm.anthropic_thinking import thinking_on

    # REQ-1395: the key is handed to the client, which constructed with none reads the
    # environment's itself.
    client = AsyncAnthropic(
        **sdk_config("anthropic", {"api_key": await _vendor_key(state, "anthropic")})
    )
    model = await _turn_model(state, agent)
    assert model is not None  # _llm_configured() guarantees this for vendor == "anthropic"
    convo = polly_tool_ids.accepted_ids(_without_openai_items(convo), "anthropic", model)
    refused = await _budget_refusal(budget, model)
    if refused is not None:
        yield refused
        yield {"type": "done"}
        return
    if helper:
        tools, system = _helper_turn(person, hosted=True, agent=agent)
    else:
        tools = _tools_for(person, hosted=True, agent=agent)
        system = _system_prompt(
            current_route, attachments, person=person, tools=tools, news=news, agent=agent
        )
    # REQ-1850: rounds that finish entirely server-side (server tool called, result fed back)
    # before a later round pauses on a CLIENT tool must still reach the frontend's resumed
    # `convo` — otherwise the model resumes having "forgotten" every tool call it made earlier
    # in this same turn and repeats them, forever, each time it reaches the client tool again.
    prior_messages: list[Any] = []
    # REQ-2012: the turn's token usage, summed over every call, tool round trips included.
    usage = polly_usage.Usage()
    asked_to_answer = False  # _ANSWER_NOW is sent at most once a turn
    execute = functools.partial(
        _outcome, state, role, scope=scope, request=request, attachments=attachments
    )
    if agent is not None:
        execute = _as_agent(
            agent, state, role, person, convo, execute, scope=scope, request=request
        )
    if helper:
        execute = polly_helpers.only({t["name"] for t in tools}, execute)
    # REQ-2470: a helper's conversation is this same loop; a helper has none of its own.
    converse = (
        None
        if helper
        else functools.partial(
            _helper_conversation,
            _run_chat_anthropic,
            state=state,
            role=role,
            scope=scope,
            person=person,
            request=request,
            attachments=attachments,
            agent=agent,
        )
    )
    board = polly_plan.Board()  # REQ-2470: the plan as the browser last had it

    for round_no in range(max_iterations):
        ask_to_answer = False
        # REQ-1838: the last round the turn allows calls no tool, so the model answers from what
        # it has rather than the turn ending in silence mid-search.
        tool_choice: Any = {"type": "none"} if round_no == max_iterations - 1 else omit
        # REQ-1838: adaptive thinking's budget shares the max_tokens cap — 8192 let a heavily-
        # reasoning turn (many tools + a long system prompt) exhaust the budget mid-thought,
        # before the model ever emitted its tool_use block. stop_reason came back "max_tokens",
        # which the check below used to treat exactly like a deliberate "end_turn": the turn
        # silently ended with whatever text had already streamed ("let me fetch both now") and no
        # tool call, no error, nothing — verified live with Opus 4.6, reproducible on retry.
        # Raising max_tokens far enough to fix that pushes the SDK's own estimated generation time
        # over its 10-minute non-streaming ceiling ("Streaming is required for operations that may
        # take longer than 10 minutes" — anthropic-sdk-python#long-requests), also verified live —
        # so this now streams and takes the final assembled Message, identical in shape to what
        # .create() returned, rather than switching the rest of this loop to consume raw events.
        # The thinking a changed page, tool or answer has cut loose stays out (polly_thinking).
        sent, digest = polly_thinking.sent(
            polly_plan.progress_asked(convo), model=model, system=system, tools=tools
        )
        async with client.messages.stream(
            model=model,
            max_tokens=_MAX_TOKENS,
            system=_cached_system(system),
            tools=_cached_tools(tools),
            messages=_with_cache_breakpoint(sent),
            **thinking_on(model, _MAX_TOKENS),
            tool_choice=tool_choice,
        ) as stream:
            # REQ-1839: hosted-tool badges are yielded as their blocks complete, by walking the
            # raw event stream, so a search shows before the answer that depends on it. The walk
            # is presentation only: verified live, it once raised partway through a real Opus 4.6
            # round (an event shape it did not anticipate), so a failure here is logged and the
            # round's content still comes from get_final_message().
            # The round's text is not streamed as it comes: text the model writes beside a tool
            # call is written before that call's result exists ("Done -- the Graph page is now
            # running this"), so it is never shown. A round's text is sent once the round ends
            # without a tool call, from the complete response; the text beside a call stays in
            # assistant_content and the model's history.
            try:
                async for event in stream:
                    if event.type != "content_block_stop":
                        continue
                    block = stream.current_message_snapshot.content[event.index]
                    # REQ-1796: Anthropic already executed these (see _WEB_TOOLS' note) — no
                    # dispatch needed, just a UI badge so the user can see a search/fetch happened.
                    if block.type == "server_tool_use" and block.name in _SERVER_HOSTED_TOOL_NAMES:
                        yield {
                            "type": "tool_use",
                            "id": block.id,
                            "name": block.name,
                            "input": block.input,
                        }
                    elif block.type == "web_search_tool_result":
                        content_type = getattr(getattr(block, "content", None), "type", "")
                        yield {
                            "type": "tool_result",
                            "id": block.tool_use_id,
                            "name": "web_search",
                            "is_error": content_type == "web_search_tool_result_error",
                        }
                    elif block.type == "web_fetch_tool_result":
                        content_type = getattr(getattr(block, "content", None), "type", "")
                        yield {
                            "type": "tool_result",
                            "id": block.tool_use_id,
                            "name": "web_fetch",
                            "is_error": content_type == "web_fetch_tool_result_error",
                        }
            except Exception:
                logging.getLogger(__name__).exception(
                    "REQ-1839 live event walk failed mid-stream; the round's text is still sent "
                    "from the complete response"
                )
            resp = await stream.get_final_message()
            usage = usage + polly_usage.from_anthropic(resp.usage)
            yield _round_event(
                round_no,
                model,
                resp.stop_reason,
                [b.name for b in resp.content if b.type == "tool_use"],
            )
            over = budget.over_cap(usage, model)  # REQ-1174: the turn ends at its role's cap
            if over is not None:
                yield {"type": "error", "error": client_value(over)}
                yield polly_usage.usage_event(model, usage)
                yield _done(prior_messages, agent, person)
                return
            if not any(b.type == "tool_use" for b in resp.content):
                text = "".join(b.text for b in resp.content if b.type == "text" and b.text)
                if _is_answer(text):
                    yield {"type": "text", "text": text}
                elif resp.stop_reason == "max_tokens":
                    pass  # that ends with its own note below
                elif round_no < max_iterations - 1 and not asked_to_answer:
                    ask_to_answer = True
                else:
                    yield _no_answer(convo, str(resp.stop_reason))

        if ask_to_answer:
            asked_to_answer = True
            nudge = _answer_now(convo)  # REQ-1838/2114: names failed calls when present
            convo.append(nudge)
            prior_messages.append(nudge)  # REQ-1850: the resumed convo keeps it
            continue
        if resp.stop_reason == "max_tokens":
            # REQ-1838: never end the turn silently on this — the user sees exactly the same
            # "said she'd do it, then nothing" symptom whether the cause is a truncated tool call
            # or the model genuinely giving up, and only one of those has a fix (raise the cap).
            yield {
                "type": "text",
                "text": (
                    "\n\n(Ran out of response budget before finishing — please retry, or ask a "
                    "narrower question.)"
                ),
                "unanswered": True,
            }
            break
        if resp.stop_reason != "tool_use":
            break
        # REQ-2455: the answer written beside the plan's last tick waits for no result.
        closing = polly_plan.closing(
            [(b.name, b.input) for b in resp.content if b.type == "tool_use"]
        )
        text = "".join(b.text for b in resp.content if b.type == "text" and b.text)
        if closing is not None and _is_answer(text):
            yield board.stated(closing)
            yield {"type": "text", "text": text}
            break
        if round_no == max_iterations - 1:
            # The last round was asked to call none; a call it made anyway is not run.
            yield _STEPS_SPENT
            break

        reply = [*(_as_sent(b) for b in resp.content), polly_thinking.stamp(digest)]
        tool_use_blocks = [b for b in resp.content if b.type == "tool_use"]
        raw_calls = [{"id": b.id, "name": b.name, "input": b.input} for b in tool_use_blocks]
        proposed, unproposed, raw_blocks, server_calls = _calls_of(
            state, role, raw_calls, scope, helper=helper, agent=agent, tools=tools
        )
        client_ids = {c["id"] for c in raw_blocks}
        client_blocks = [b for b in tool_use_blocks if b.id in client_ids]

        tool_results = []
        # REQ-2470: the plan, the lookups and the helpers this reply asked for.
        spent = polly_helpers.Spent(budget, usage)
        work = polly_helpers.run(
            server_calls, execute, tool_results, board=board, converse=converse, spent=spent
        )
        async with contextlib.aclosing(work) as shown:
            async for event in shown:
                yield _badge(event, agent, person)
        if agent is not None and not helper:
            agent.number(convo, server_calls, tool_results)
        helped = spent.total()
        if helped.calls:
            usage = usage + helped
            over = budget.over_cap(usage, model)  # REQ-1174: theirs counts with the turn's
            if over is not None:
                yield {"type": "error", "error": client_value(over)}
                yield polly_usage.usage_event(model, usage)
                yield _done(prior_messages, agent, person)
                return

        refused, confirmed = await _checked_graph_navigates(
            state, role, raw_blocks, scope=scope, request=request
        )
        # REQ-2467: a request drafted is sent by the person's browser, once they confirm it.
        drafted, undrafted = await improvement_tools.proposed(
            state, role, raw_blocks, convo, request, None if agent is None else agent.name
        )
        proposed, refused = proposed | drafted, refused | undrafted
        # A graph the check refused keeps that reason: it names what is wrong with the drawing.
        # A page the person may not open comes last: no correction opens it.
        refused = _refused_client_calls(state, role, raw_blocks, request) | refused | unproposed
        refused |= _refused_pages(state, role, raw_blocks, request)
        for block in client_blocks:
            if block.id in refused:
                yield {
                    "type": "tool_result",
                    "id": block.id,
                    "name": block.name,
                    "is_error": True,
                }
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": refused[block.id],
                        "is_error": True,
                    }
                )
        client_blocks = [b for b in client_blocks if b.id not in refused]
        if client_blocks:
            # REQ-1795: stop here — the browser must execute these, then resume by POSTing the
            # full history again with the assistant content below plus a tool_result for every
            # block.id in `pending` (including the server ones already computed above).
            pending = []
            for block in client_blocks:
                call, note = _prepare_client_call(
                    {"id": block.id, "name": block.name, "input": block.input},
                    confirmed.get(block.id),
                    org_id=_active_org(request) if block.name == UPLOAD_CODE else None,
                    command=proposed.get(block.id),
                )
                if note is not None:
                    yield {"type": "text", "text": f"\n\n{note}"}
                pending.append(call)
                yield {
                    "type": "tool_use",
                    "id": block.id,
                    "name": block.name,
                    "input": call["input"],
                    "client": True,
                }
            yield {
                "type": "awaiting_client_tools",
                # Sent back verbatim in the resume POST, so with no field of the SDK's own.
                "assistant_content": reply,
                "server_tool_results": tool_results,
                "pending": pending,
                # REQ-1850: every server-only round already completed earlier in THIS turn, in
                # wire order, so the frontend can splice them into its resumed `convo` ahead of
                # this round's own assistant_content/server_tool_results.
                "prior_messages": prior_messages,
            }
            yield polly_usage.usage_event(model, usage)
            yield {"type": "done"}
            return

        # No client tools this turn — append and continue exactly as before.
        convo.append({"role": "assistant", "content": reply})
        convo.append({"role": "user", "content": tool_results})
        # REQ-1850: prior_messages travels over SSE as JSON (unlike `convo`, which stays in-process
        # and can hold raw SDK block objects) — must be plain dicts, as assistant_content is.
        prior_messages.append(
            {
                "role": "assistant",
                "content": reply,
            }
        )
        prior_messages.append({"role": "user", "content": tool_results})

    yield polly_usage.usage_event(model, usage)
    yield _done(prior_messages, agent, person)


async def _resolve_aisuite_routing(state: Any, vendor: str, model: str) -> tuple[str, dict]:
    """(model_id, provider_configs) for aisuite, given the resolved vendor/model (REQ-1808).

    ``vendor`` is EITHER one of aisuite's own named providers (openai, ollama, google, ...) — in
    which case aisuite already knows how to reach it and needs no override — OR the `id` of a
    configured custom AI endpoint (REQ-1790: an OpenAI- or Anthropic-wire-protocol server aisuite
    has no name for, e.g. a local Ollama, LiteLLM, or OpenRouter gateway). aisuite's own model
    string can only ever name a provider IT recognizes (``Client.create`` looks `provider_key` up
    in its fixed registry and rejects anything else), so a custom endpoint is reached by
    overriding the underlying "openai"/"anthropic" provider's `base_url` (whichever the
    endpoint's `style` says it speaks) via `provider_configs`, and the model string names THAT
    provider, not the endpoint's own id.

    EVERY field taken from config here — base_url as much as the API key — is resolved through
    ``${secret:NAME}``/``${user:NAME}`` when its value uses that grammar (provisa.core.secrets),
    not just the key: an operator may just as reasonably want a private gateway's base_url held
    in the vault (it can itself carry embedded credentials, e.g. a signed URL or a ``user:pass@``
    authority) as they want the API key held there. The same indirection provisa.core.org_secrets
    already gives named vendor keys, generalized to every config field on a custom endpoint.
    """
    cfg = await _effective_config(state)
    endpoints = {ep["id"]: ep for ep in (cfg.get("ai_endpoints") or [])}
    endpoint = endpoints.get(vendor)
    if endpoint is None:
        key = await _vendor_key(state, vendor)
        return f"{vendor}:{model}", ({vendor: {"api_key": key}} if key else {})

    style = endpoint["style"]  # "openai" | "anthropic"
    # The resolver's key (provisa.core.org_secrets.endpoint_key): the one the org's keys carry for
    # it (a sandbox's tier endpoint's, REQ-2006), else its api_key_env, never the server's
    # environment on a server of many organizations (REQ-1395).
    api_key = await endpoint_key(await _stored_keys(state), endpoint)
    resolved_base_url = await _resolve_config_field(endpoint_address(endpoint))
    provider_config: dict[str, Any] = {"base_url": resolved_base_url}
    api_key = endpoint_provider_key(api_key)
    if api_key:
        provider_config["api_key"] = api_key
    elif style == "openai":
        # aisuite's OpenAI provider requires a non-empty api_key even when the server behind
        # base_url doesn't check one at all (e.g. Ollama's OpenAI-compatible endpoint) — a
        # placeholder here is not a credential, just satisfying that constructor guard.
        provider_config["api_key"] = NO_KEY
    return f"{style}:{model}", {style: provider_config}


async def _resolve_config_field(value: str) -> str:
    """``value`` as-is, unless it contains a ``${env:NAME}``/``${secret:NAME}``/``${user:NAME}``
    reference (provisa.core.secrets' full reference grammar), in which case that's resolved
    first — so ANY custom-endpoint field can be a literal, an env-var indirection, or a vault
    reference, the caller's choice, not a fixed convention per field.

    Only ``${secret:...}``/``${user:...}`` need the org vault bound (see
    secrets_store.bound_to_request_org) — ``${env:...}``/``${scope:...}`` resolve against the
    process environment alone, so requiring org context for THOSE too would needlessly fail a
    deployment with no admin_db reachable from this call for a field that never touches the vault.
    """
    if "${" not in value:
        return value
    from provisa.core.secrets import resolve_secrets

    if "${secret:" in value or "${user:" in value:
        from provisa.core.secrets_store import bound_to_request_org

        async with bound_to_request_org():
            return resolve_secrets(value)
    return resolve_secrets(value)


async def _run_chat_aisuite(
    state: Any,
    role: str,
    convo: list[Any],
    vendor: str,
    *,
    max_iterations: int,
    budget: Any,
    scope: Scope,
    person: Person,
    request: Any = None,
    current_route: str | None = None,
    attachments: Mapping[str, polly_files.Attachment] = polly_files.NO_ATTACHMENTS,
    helper: bool = False,
    news: str | None = None,
    agent: AgentTurn | None = None,
) -> AsyncGenerator[dict]:
    """REQ-1797: the non-Anthropic path — openai/ollama/google (or any other aisuite-supported
    vendor), via aisuite's OpenAI-normalized tool-calling. No hosted web_search/web_fetch: those
    are Anthropic-proprietary (see _WEB_TOOLS); this path gets none, since each vendor's own
    equivalent (OpenAI's Responses-API web tool, Gemini's Search grounding, Ollama's none at all)
    is differently shaped and not unified by aisuite.

    Speaks the SAME wire format as the Anthropic path (Anthropic-shaped content blocks) for every
    SSE event and for `convo` itself — see _wire_convo_to_openai_messages/
    _openai_message_to_wire_blocks — so useMcpChat.ts on the frontend needs no vendor awareness.

    An OpenAI model that calls tools only through the Responses API is called through it, on the
    same provider's client (_responses_create); the rest of the loop is the same.

    Calls the aisuite PROVIDER directly (``ProviderFactory.create_provider`` + its own
    ``chat_completions_create``), not ``aisuite.Client().chat.completions.create()`` — verified
    live (REQ-1809) that aisuite 0.1.14's own wrapper POPS ``tools`` out of kwargs and only ever
    forwards it back to the provider when ``max_turns`` is also given, which instead routes
    through aisuite's OWN automatic tool-execution loop (`Client._tool_runner`) — one that
    requires real Python callables, not the JSON tool schemas this loop's own governed dispatch
    needs. Passing `tools` with no `max_turns`, the documented-looking way, silently drops it: the
    model never saw a single tool definition and could never have called one, on ANY non-Anthropic
    vendor, since REQ-1797 first shipped. Calling the provider directly is exactly what
    ``Client.create()`` itself does in the max_turns-less case — except this actually keeps
    `tools` in the call.

    ``helper``: this conversation is a helper's (REQ-2470), not the person's."""
    from aisuite.provider import ProviderFactory

    model = await _turn_model(state, agent)
    assert model is not None  # _llm_configured() guarantees this
    model_id, provider_configs = await _resolve_aisuite_routing(state, vendor, model)
    provider_key, model_name = model_id.split(":", 1)
    convo = polly_tool_ids.accepted_ids(convo, provider_key, model_name)
    refused = await _budget_refusal(budget, model_name)
    if refused is not None:
        yield refused
        yield {"type": "done"}
        return
    provider = ProviderFactory.create_provider(
        provider_key, sdk_config(provider_key, provider_configs.get(provider_key, {}))
    )
    # An endpoint is routed with its base_url; a named vendor with its key alone.
    at_endpoint = "base_url" in provider_configs.get(provider_key, {})
    cap = output_cap(provider_key, custom_endpoint=at_endpoint)
    # An endpoint keeps Chat Completions whatever its model is called: that is what it speaks.
    through_responses = (
        provider_key == "openai" and not at_endpoint and _needs_responses_api(model_name)
    )
    if helper:
        tools, system_text = _helper_turn(person, hosted=False, agent=agent)
    else:
        tools = _tools_for(person, hosted=False, agent=agent)
        system_text = _system_prompt(
            current_route, attachments, person=person, tools=tools, news=news, agent=agent
        )
    openai_tools = [_to_openai_tool(t) for t in tools]
    # REQ-2012: an Anthropic model behind an OpenAI-wire gateway (OpenRouter) caches only where a
    # block says so; a breakpoint on the system prompt caches it and the tool definitions ahead of
    # it. Other vendors cache a repeated prefix by themselves.
    system_message = {
        "role": "system",
        "content": (
            _cached_system(system_text) if model_name.startswith("anthropic/") else system_text
        ),
    }
    base_url = str((provider_configs.get(provider_key) or {}).get("base_url") or "")
    # REQ-2012: OpenRouter reports what it billed for a call when asked to.
    extra: dict[str, Any] = (
        {"extra_body": {"usage": {"include": True}}} if "openrouter.ai" in base_url else {}
    )
    prior_messages: list[Any] = []  # REQ-1850, same reasoning as the Anthropic loop above
    usage = polly_usage.Usage()
    billed: float | None = None
    asked_to_answer = False  # _ANSWER_NOW is sent at most once a turn
    execute = functools.partial(
        _outcome, state, role, scope=scope, request=request, attachments=attachments
    )
    if agent is not None:
        execute = _as_agent(
            agent, state, role, person, convo, execute, scope=scope, request=request
        )
    if helper:
        execute = polly_helpers.only({t["name"] for t in tools}, execute)
    # REQ-2470: a helper's conversation is this same loop; a helper has none of its own.
    converse = (
        None
        if helper
        else functools.partial(
            _helper_conversation,
            _run_chat_aisuite,
            state=state,
            role=role,
            vendor=vendor,
            scope=scope,
            person=person,
            request=request,
            attachments=attachments,
            agent=agent,
        )
    )
    board = polly_plan.Board()  # REQ-2470: the plan as the browser last had it

    for round_no in range(max_iterations):
        last_round = round_no == max_iterations - 1
        if through_responses:
            resp = await asyncio.to_thread(  # off the event loop, as below
                _responses_create,
                provider.client,
                model_name,
                system_text,
                polly_plan.progress_asked(convo),
                tools,
                last_round=last_round,
            )
        else:
            sent = polly_plan.progress_asked(convo)
            oa_messages = [system_message, *_wire_convo_to_openai_messages(sent)]
            if last_round:
                oa_messages.append(_LAST_ROUND_INSTRUCTION)
            if model_name.startswith(_GATEWAY_CACHED_MODELS):
                oa_messages = _with_openai_cache_breakpoint(oa_messages)
            # REQ-1838: the last round calls no tool (see the Anthropic loop). It is sent with no
            # tools at all: OpenRouter's Gemini and Qwen routes answered tool_choice "none" with more
            # tool calls (bake-off run 38630859730), and an OpenAI-wire call takes a history of tool
            # calls without their definitions. Anthropic requires the definitions whenever the
            # history holds tool_use blocks, so an Anthropic-wire endpoint keeps them, with
            # tool_choice none.
            tooling: dict[str, Any] = (
                {"tools": openai_tools}
                if not last_round
                else {"tools": openai_tools, "tool_choice": {"type": "none"}}
                if provider_key == "anthropic"
                else {}
            )
            if "tools" in tooling and provider_key == "openai" and not at_endpoint:
                tooling |= openai_tool_reasoning(model_name)
            # aisuite providers are synchronous (no async client) — off the event loop, same reasoning
            # as every other sync-SDK call in this codebase (e.g. provisa/llm/client.py).
            resp = await asyncio.to_thread(
                provider.chat_completions_create,
                model_name,
                oa_messages,
                **tooling,
                **cap,
                **extra,
            )
        usage = usage + polly_usage.from_openai(resp.usage)
        call_cost = getattr(resp.usage, "cost", None)
        if call_cost is not None:
            billed = (billed or 0.0) + float(call_cost)
        over = budget.over_cap(usage, model_name)  # REQ-1174: the turn ends at its role's cap
        if over is not None:
            yield {"type": "error", "error": client_value(over)}
            yield polly_usage.usage_event(model_name, usage, billed)
            yield _done(prior_messages, agent, person)
            return
        message = resp.choices[0].message
        calls_tools = resp.choices[0].finish_reason == "tool_calls" and bool(
            getattr(message, "tool_calls", None)
        )
        yield _round_event(
            round_no,
            model_name,
            resp.choices[0].finish_reason,
            [c.function.name for c in getattr(message, "tool_calls", None) or ()],
        )
        # Text beside a tool call is never shown (see the Anthropic loop); it stays in the
        # assistant content the model's history carries.
        if not calls_tools:
            if _is_answer(message.content):
                yield {"type": "text", "text": message.content}
            else:
                # A model that answers in its reasoning and leaves the reply blank: OpenRouter
                # returns that reasoning as the message's `reasoning`. It is sent as its own
                # event, which the chat panel does not show (a model's reasoning is not its
                # answer) and the bake-off records, so a blank reply can be read against it.
                reasoning = getattr(message, "reasoning", None)
                if reasoning:
                    yield {"type": "reasoning", "text": reasoning}
                if not last_round and not asked_to_answer:
                    asked_to_answer = True
                    nudge = _answer_now(convo)  # REQ-1838/2114: names failed calls when present
                    convo.append(nudge)
                    prior_messages.append(nudge)  # REQ-1850: the resumed convo keeps it
                    continue
                yield _no_answer(convo, str(resp.choices[0].finish_reason))
            break
        # REQ-2455: the answer written beside the plan's last tick (see the Anthropic loop).
        wire_blocks = _openai_message_to_wire_blocks(message)
        calls = [b for b in wire_blocks if b["type"] == "tool_use"]
        closing = polly_plan.closing([(c["name"], c["input"]) for c in calls])
        if closing is not None and _is_answer(message.content):
            yield board.stated(closing)
            yield {"type": "text", "text": message.content}
            break
        if last_round:
            # The last round had no tools to call; a call it made anyway is not run.
            yield _STEPS_SPENT
            break

        proposed, unproposed, client_calls, server_calls = _calls_of(
            state, role, calls, scope, helper=helper, agent=agent, tools=tools
        )

        tool_results = []
        # REQ-2470: the plan, the lookups and the helpers this reply asked for.
        spent = polly_helpers.Spent(budget, usage)
        work = polly_helpers.run(
            server_calls, execute, tool_results, board=board, converse=converse, spent=spent
        )
        async with contextlib.aclosing(work) as shown:
            async for event in shown:
                yield _badge(event, agent, person)
        if agent is not None and not helper:
            agent.number(convo, server_calls, tool_results)
        helped = spent.total()
        if helped.calls:
            usage = usage + helped
            if (helpers_billed := spent.billed()) is not None:
                billed = (billed or 0.0) + helpers_billed
            over = budget.over_cap(usage, model_name)  # REQ-1174: theirs counts with the turn's
            if over is not None:
                yield {"type": "error", "error": client_value(over)}
                yield polly_usage.usage_event(model_name, usage, billed)
                yield _done(prior_messages, agent, person)
                return

        refused, confirmed = await _checked_graph_navigates(
            state, role, client_calls, scope=scope, request=request
        )
        # REQ-2467: a request drafted is sent by the person's browser, once they confirm it.
        drafted, undrafted = await improvement_tools.proposed(
            state, role, client_calls, convo, request, None if agent is None else agent.name
        )
        proposed, refused = proposed | drafted, refused | undrafted
        # A graph the check refused keeps that reason: it names what is wrong with the drawing.
        # A page the person may not open comes last: no correction opens it.
        refused = _refused_client_calls(state, role, client_calls, request) | refused | unproposed
        refused |= _refused_pages(state, role, client_calls, request)
        for call in client_calls:
            if call["id"] in refused:
                yield {
                    "type": "tool_result",
                    "id": call["id"],
                    "name": call["name"],
                    "is_error": True,
                }
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call["id"],
                        "content": refused[call["id"]],
                        "is_error": True,
                    }
                )
        client_calls = [c for c in client_calls if c["id"] not in refused]
        if client_calls:
            prepared_calls = []
            for raw_call in client_calls:
                call, note = _prepare_client_call(
                    raw_call,
                    confirmed.get(raw_call["id"]),
                    org_id=_active_org(request) if raw_call["name"] == UPLOAD_CODE else None,
                    command=proposed.get(raw_call["id"]),
                )
                if note is not None:
                    yield {"type": "text", "text": f"\n\n{note}"}
                prepared_calls.append(call)
                yield {
                    "type": "tool_use",
                    "id": call["id"],
                    "name": call["name"],
                    "input": call["input"],
                    "client": True,
                }
            yield {
                "type": "awaiting_client_tools",
                "assistant_content": wire_blocks,
                "server_tool_results": tool_results,
                "pending": prepared_calls,
                "prior_messages": prior_messages,
            }
            yield polly_usage.usage_event(model_name, usage, billed)
            yield {"type": "done"}
            return

        convo.append({"role": "assistant", "content": wire_blocks})
        convo.append({"role": "user", "content": tool_results})
        prior_messages.append({"role": "assistant", "content": wire_blocks})
        prior_messages.append({"role": "user", "content": tool_results})

    yield polly_usage.usage_event(model_name, usage, billed)
    yield _done(prior_messages, agent, person)


_log = logging.getLogger(__name__)


def _round_event(round_no: int, model: str, stop_reason: Any, tool_calls: list[str]) -> dict:
    """One model round, for the turn's log (run_chat logs it and does not send it on)."""
    return {
        "type": "round",
        "round": round_no + 1,
        "model": model,
        "stop_reason": stop_reason,
        "tool_calls": tool_calls,
    }


class _TurnLog:
    """A chat turn as the server log tells it: each round's stop reason and tool calls, each tool
    result ok or error, and how the turn ended."""

    def __init__(self, vendor: str, role: str) -> None:
        self.vendor = vendor
        self.role = role
        self.model: str | None = None
        self.rounds = 0
        self.stop_reason: Any = None
        self.results: list[str] = []
        self.ending = "no ending event"

    def round(self, event: dict) -> None:
        self.model = event["model"]
        self.rounds = event["round"]
        self.stop_reason = event["stop_reason"]
        _log.info(
            "Polly round %d: vendor=%s model=%s stop_reason=%s tool_calls=%s",
            event["round"],
            self.vendor,
            event["model"],
            event["stop_reason"],
            event["tool_calls"],
        )

    def see(self, event: dict) -> None:
        kind = event["type"]
        if kind == "tool_result":
            self.results.append(f"{event['name']} {'error' if event['is_error'] else 'ok'}")
        elif kind == "awaiting_client_tools":
            names = [call["name"] for call in event["pending"]]
            self.ending = f"awaiting the browser for {names}"
        elif kind == "error":
            self.ending = f"error: {event['error']}"
        elif kind == "text":
            self.ending = f"text: {event['text'].strip()[:160]!r}"

    def finish(self, failure: BaseException | None = None) -> None:
        ending = self.ending if failure is None else f"raised {failure!r}"
        _log.info(
            "Polly turn: vendor=%s model=%s role=%s rounds=%d stop_reason=%s tools=%s ending=%s",
            self.vendor,
            self.model,
            self.role,
            self.rounds,
            self.stop_reason,
            self.results,
            ending,
        )


def _said_nothing(message: dict) -> bool:
    """Whether a turn of the browser's history is an assistant reply with nothing in it: blank
    text, or no content blocks."""
    content = message["content"]
    if message["role"] != "assistant":
        return False
    return not (content.strip() if isinstance(content, str) else content)


async def run_chat(
    state: Any,
    role: str,
    messages: list[dict],
    *,
    max_iterations: int = 8,
    request: Any = None,
    current_route: str | None = None,
    domains: list[str] | None = None,
    attachments: Mapping[str, polly_files.Attachment] = polly_files.NO_ATTACHMENTS,
    agent: AgentTurn | None = None,
    budget: Any = None,
) -> AsyncGenerator[dict]:
    """Drive the model's tool-use loop, yielding UI events until it stops calling tools.

    ``messages`` is the prior conversation ({role, content} with string content, or the richer
    wire-block shape when resuming after a client-tool pause — REQ-1795). The role is validated
    up front — an invalid role fails the whole chat rather than silently degrading. Dispatches to
    Anthropic's own API (REQ-1008/1796) or aisuite's multi-vendor path (REQ-1797) depending on
    ai_models.mcp_chat's configured vendor; both speak the identical wire format, so the caller
    (and the frontend) never need to know which one is active.

    ``request`` is the real, AuthMiddleware-verified HTTP request behind this call -- threaded
    through to the tools that act as the user through the admin API (REQ-2114). Optional so
    callers that use none of them keep working.

    ``current_route`` is the frontend's own current URL (REQ-1800), sent with every turn — this
    answers "what page am I on" without a tool round-trip, since the browser already knows its
    own route for free; see _system_prompt.

    ``domains`` (REQ-2253) is the domain filter's selection: every tool call works within it,
    intersected with the role's domain access. None (no selection) is the role's whole surface.

    ``attachments`` (REQ-2114) are the files the person attached in the chat, sent with the
    request; read_attachment reads only these.

    ``agent`` (REQ-2465): the agent this chat is with, already found to be the caller's to chat
    with; None for Polly's. Its ``domains`` are what the caller reaches of the agent's.

    ``budget`` (REQ-2478): what this turn is held to when an agent's turn called it, the caller's
    (``polly_helpers.shared_budget``), which counts and debits what is used here, or when a
    statement or document called it, the one its calls share; None for a turn that is a start of
    its own.
    """
    mcp_tools.require_role(role, state)  # raises ValueError / PermissionError
    from provisa.nl.scope import selected_scope
    from provisa.security.rights import require_role as _role_of

    # No selection leaves the role's surface alone, and its authority is not read for it.
    scope = None if domains is None else selected_scope(_role_of(state.roles, role), domains)

    plan = None if agent is None else agent.fixed_plan()
    if agent is not None and plan is not None:
        # REQ-2479: an agent with a fixed plan runs its steps, and no model is called or needed.
        async for event in _run_plan(state, role, agent, plan, scope=scope, request=request):
            yield event
        return

    # REQ-2479: the provider the agent's model step names; the organization's when it names none.
    named = None if agent is None else agent.model_named()
    configured, reason = await turn_configured(state, named)
    if not configured:
        yield {
            "type": "error",
            "error": (
                client_value(
                    (
                        "Polly isn't configured yet"
                        if agent is None
                        else f"The agent {agent.name} cannot answer in the chat yet: "
                        + (
                            "no AI model is configured"
                            if named is None
                            else f"its model step names the provider {named[0]!r}, which is not "
                            "set up"
                        )
                    )
                    + (f" ({reason})" if reason else "")
                    + ". Set a vendor, model, and API key in Settings, then try again."
                )
            ),
            "action": {"label": "Open AI Models settings", "route": "/admin/ai-models"},
        }
        yield {"type": "done"}
        return

    vendor = await _resolve_vendor(state) if named is None else named[0]
    # REQ-2246: what the person may do, read as the turn begins. Off the event loop: the first turn
    # with a set of rights reads the admin API's own checks for it.
    person = await asyncio.to_thread(person_of, state, role, request)
    # REQ-1850: an agent's paused answer goes on with what is kept of it, by who, as what and with
    # whom it is asked, and by how the role reads, as the turn begins, the tables it read.
    asking: dict[str, Any] | None = None
    if (
        agent is not None
        and agent.reader is not None
        and (_statements_withheld(agent, person) or paused.marks(messages))
    ):
        asking = {
            "person": agent.reader,
            "role": role,
            "agent": agent.name,
            "reading": await asyncio.to_thread(standing_approval.reading_of, state, role),
            "read": agent.read,
        }
        messages = await paused.restored(state, messages, **asking)
    # A reply that was stopped or failed before it said anything comes back as a blank assistant
    # turn. It holds nothing to tell the model, and Anthropic refuses a message with empty content.
    convo: list[Any] = [m for m in messages if not _said_nothing(m)]
    # REQ-1174: the turn is held to the LLM budget of the roles it acts as, in the org's control
    # plane: admitted once its model is known, ended at its role's per-call cap, debited at its end.
    from provisa.security import llm_budget

    # A turn debits what it used where it starts, or where a statement's agents share a budget.
    debits = budget is None or budget.debits_itself
    if budget is None:
        budget = llm_budget.guard(state, role, state.model_db)
    # REQ-2467: what became of the person's own requests, told in this turn if it answers them. A
    # turn called as a command answers no person, and nobody reads what a run a trigger started
    # says (REQ-2471).
    unread = agent is not None and (agent.called or not agent.attended)
    told_to = None if request is None or unread else _asker(request)
    news = await improvement_tools.News.of(state, told_to)
    impl = (
        _run_chat_anthropic(
            state,
            role,
            convo,
            max_iterations=max_iterations,
            budget=budget,
            scope=scope,
            person=person,
            request=request,
            current_route=current_route,
            attachments=attachments,
            news=news.prompt(),
            agent=agent,
        )
        if vendor == "anthropic"
        else _run_chat_aisuite(
            state,
            role,
            convo,
            vendor,
            max_iterations=max_iterations,
            budget=budget,
            scope=scope,
            person=person,
            request=request,
            current_route=current_route,
            attachments=attachments,
            news=news.prompt(),
            agent=agent,
        )
    )
    turn_log = _TurnLog(vendor, role)
    answered = True
    try:
        # Closed with the turn, so an answer stopped as an event is sent stops its lookups too.
        async with contextlib.aclosing(impl) as events:
            async for event in events:
                if event["type"] == "round":
                    turn_log.round(event)
                    continue
                turn_log.see(event)
                answered &= event["type"] not in ("awaiting_client_tools", "error")
                if event["type"] == "usage" and debits:
                    await budget.debit(_event_usage(event), event["model"])
                if (
                    event["type"] == "awaiting_client_tools"
                    and not unread
                    and _statements_withheld(agent, person)
                ):
                    if asking is None:
                        raise RuntimeError("an agent's answer that pauses names its reader")
                    # REQ-2467: what an improvement request says was run stays here with the rest.
                    event = await paused.held(
                        state,
                        event,
                        requests=improvement_tools.what_ran(event["pending"]),
                        **asking,
                    )
                    [mark] = event["assistant_content"]
                    event["pending"] = [
                        improvement_tools.without_what_ran(call, mark["id"])
                        for call in event["pending"]
                    ]
                elif (
                    event["type"] == "tool_use"
                    and event.get("client")
                    and _statements_withheld(agent, person)
                ):
                    event = improvement_tools.without_what_ran(event)
                yield event
    except BaseException as failure:
        turn_log.finish(failure)
        raise
    turn_log.finish()
    if answered:
        await news.told()


async def _run_plan(
    state: Any,
    role: str,
    agent: AgentTurn,
    plan: list[Any],
    *,
    scope: Scope,
    request: Any,
) -> AsyncGenerator[dict]:
    """The events of ``agent`` running its fixed ``plan`` (``agents.plan_run``): each step a call
    made as an agent's turn makes it, so it is governed, scoped and shown in Chat alike."""
    from provisa.agents import plan_run

    assert agent.asked is not None  # fixed_plan() is None without them
    person = await asyncio.to_thread(person_of, state, role, request)
    execute = _as_agent(
        agent,
        state,
        role,
        person,
        [],
        functools.partial(
            _outcome,
            state,
            role,
            scope=scope,
            request=request,
            attachments=polly_files.NO_ATTACHMENTS,
        ),
        scope=scope,
        request=request,
    )
    run = plan_run.run(
        agent,
        plan,
        agent.asked,
        execute,
        polly_lookups.run,
        with_queries=person.explores(),
        nudge=_ANSWER_NOW_PREFIX,
    )
    async with contextlib.aclosing(run) as events:
        async for event in events:
            yield _badge(event, agent, person)


def _asker(request: Any) -> str | None:
    """Whose requests a turn may tell of: the signed-in person's, or the one caller's of a
    deployment with no sign-in."""
    from provisa.api.admin.capabilities import person_or_none

    person = person_or_none(request)
    if person is not None:
        return person
    caller = getattr(getattr(request.state, "identity", None), "user_id", None)
    return caller if is_unsecured_user(caller) else None


def _event_usage(event: dict) -> Any:
    """A turn's ``usage`` event's tokens, as the usage they were summed from."""
    return polly_usage.Usage(
        input_tokens=event["input_tokens"],
        output_tokens=event["output_tokens"],
        cache_read_tokens=event["cache_read_tokens"],
        cache_write_tokens=event["cache_write_tokens"],
        calls=event["calls"],
    )


async def _budget_refusal(budget: Any, model: str) -> dict | None:
    """The turn's refusal when no role it acts as has LLM budget left for ``model``."""
    from provisa.security.llm_budget import BudgetRefused

    try:
        await budget.admit(model)
    except BudgetRefused as exc:
        return {"type": "error", "error": client_text(str(exc))}
    return None
