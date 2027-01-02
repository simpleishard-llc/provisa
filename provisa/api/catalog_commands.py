# Copyright (c) 2026 Kenneth Stott
# Canary: 7d1f3a52-0c8e-4b6a-9e47-2b5c1d8f6a30
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The catalog reads as system commands (REQ-1008, amended 2026-12-02).

``provisa.list_schemas()``, ``provisa.list_tables(schema)``, ``provisa.describe_table(schema,
table)``, ``provisa.list_commands()``, ``provisa.describe_role()``,
``provisa.graphql_field_names(schema, table)`` and ``provisa.cypher_field_names(schema, table)``
are built-ins (core/system_commands.yaml), called on every protocol through the one command
invocation (``invoke_tracked_function``), which admits the caller first. Each reads as the caller:
the catalog of its compiled context, never a name it could not read. The MCP tools of the same
names only call them (api/mcp/tool_commands.py) and read the rows back into the tool's answer with
the ``*_from_rows`` readers here. A value that is itself a list or a mapping is one JSON text
column, as SQL clients read it.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from provisa.api.errors import ApiError
from provisa.api.mcp import tools


def wildcard_schemas(state: Any, role: str) -> Callable[[str], bool]:
    """Whether a listing or a search may reach a schema, by its semantic name (REQ-2376): a
    listing is a wildcard, so it reaches only the domains selected in the domain filter and the
    system domains (``wildcard_admits`` of the schema's raw domain id). A named table is an
    explicit reference, governed by the role alone, so :func:`describe_table` asks nothing."""
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.security.selected_domains import wildcard_admits

    raw = {
        domain_to_sql_name(meta.domain_id): meta.domain_id
        for meta in state.contexts[role].tables.values()
    }
    return lambda schema: wildcard_admits(raw[schema])


async def _listed(state: Any, role: str) -> list[Any]:
    """The role's catalog as a listing reaches it: only the schemas :func:`wildcard_schemas`
    admits."""
    tables = await tools._catalog(state, role)
    in_selection = wildcard_schemas(state, role)
    return [t for t in tables if in_selection(t.domain_id)]


async def list_schemas(state: Any, role: str) -> list[dict]:
    """schema id + description + table count."""
    tools.require_role(role, state)
    tables = await _listed(state, role)
    descs = tools._domain_descriptions(state)
    counts: dict[str, int] = {}
    for t in tables:
        counts[t.domain_id] = counts.get(t.domain_id, 0) + 1
    return [
        {"schema": sid, "description": descs.get(sid, ""), "table_count": counts[sid]}
        for sid in sorted(counts)
    ]


async def list_tables(state: Any, role: str, schema: str) -> list[dict]:
    """table name + description + column count for one schema."""
    tools.require_role(role, state)
    tables = await tools._catalog(state, role)
    in_selection = wildcard_schemas(state, role)
    out = [
        {
            "table": t.table_name,
            "description": t.description,
            "column_count": len(t.columns),
        }
        for t in tables
        if t.domain_id == schema and in_selection(schema)
    ]
    if not out and schema not in {t.domain_id for t in tables}:
        # The caller named a schema it does not read: its error, answered by name on every surface.
        raise ApiError(
            404, "schema.domain_not_found", f"Domain {schema!r} not found", domain=schema
        )
    return sorted(out, key=lambda r: r["table"])


def _table_not_found(schema: str, table: str) -> ApiError:
    """The caller named a table it does not read: its error, answered by name on every surface."""
    ref = f"{schema}.{table}"
    return ApiError(404, "schema.table_not_found", f"Table {ref!r} not found", table=ref)


def _foreign_keys(state: Any, role: str, schema: str, table: str) -> list[dict]:
    """FKs for (schema, table) from the role's compilation-context joins.

    The join registry is the authoritative relationship source (context.py
    _register_relationship_joins). Many-to-one edges are the FK side. Scoped to
    the caller's role so an agent only sees relationships it may traverse.
    """
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name
    from provisa.security.selected_domains import admits

    ctx = state.contexts[role]
    tmeta = tools._find_role_table(ctx, schema, table)
    if tmeta is None:
        return []
    type_name = getattr(tmeta, "type_name", "")
    fks: list[dict] = []
    for (src_type, _field), jm in getattr(ctx, "joins", {}).items():
        if src_type != type_name or getattr(jm, "cardinality", "") not in (
            "many-to-one",
            "one-to-one",
        ):
            continue
        target = jm.target
        if not admits(target.domain_id):  # REQ-2253: a key into a domain outside the selection
            continue
        fks.append(
            {
                "column": jm.source_column,
                "references_schema": domain_to_sql_name(getattr(target, "domain_id", "")),
                "references_table": semantic_table_name(target),
                "references_column": jm.target_column,
            }
        )
    return fks


def _unique_constraints(state: Any, role: str, schema: str, table: str) -> list[dict]:  # REQ-1093
    """Declared UNIQUE constraints for (schema, table) from the role's compilation context.

    ctx.unique_constraints is already filtered to columns visible in the role's projection
    (context.py), so this is inherently role-scoped — an agent only sees keys over columns
    it may read.
    """
    ctx = state.contexts[role]
    tmeta = tools._find_role_table(ctx, schema, table)
    if tmeta is None:
        return []
    return [
        {"name": name, "columns": cols}
        for name, cols in getattr(ctx, "unique_constraints", {}).get(tmeta.table_id, [])
    ]


def _role_governance(state: Any, role: str) -> Any:
    """``role``'s governance context: the one the query pipeline checks its statements against."""
    from provisa.api.role_surface import built_surface
    from provisa.pgwire.governed_plan import role_governance

    return role_governance(state, built_surface(state.surfaces[role]), role)


async def describe_table(state: Any, role: str, schema: str, table: str) -> dict:
    """columns (name, type, description, state) + foreign keys + unique constraints for one table.

    A column's ``state`` is how the caller's role reads it (:mod:`provisa.api.mcp.column_state`):
    plain, masked, faked or hidden. Only the columns the role is served are listed, so a listed
    column is hidden only where its governance refuses it."""
    from provisa.api.mcp.column_state import column_state
    from provisa.compiler.stage2 import read_name

    tools.require_role(role, state)
    tables = await tools._catalog(state, role)
    match = next(
        (t for t in tables if t.domain_id == schema and t.table_name == table),
        None,
    )
    if match is None:
        raise _table_not_found(schema, table)
    meta = tools._find_role_table(state.contexts[role], schema, table)
    if meta is None:
        raise _table_not_found(schema, table)
    gov = _role_governance(state, role)
    return {
        "schema": schema,
        "table": table,
        "description": match.description,
        "columns": [
            {
                "name": c.name,
                "type": c.data_type,
                "description": c.description,
                "state": column_state(gov, meta.table_id, read_name(gov, meta.table_id, c.name)),
            }
            for c in match.columns
        ],
        "foreign_keys": _foreign_keys(state, role, schema, table),
        "unique_constraints": _unique_constraints(state, role, schema, table),  # REQ-1093
        "time_travel": _time_travel(state, role, schema, table),  # REQ-1163
    }


# The arguments a relation takes, by how it travels in time (provisa.mv.time_travel.relation_kinds).
_TIME_TRAVEL_ARGUMENTS = {
    "bitemporal": ("as_of", "as_recorded"),
    "snapshot": ("as_recorded",),  # REQ-372: an Iceberg or Delta table
    "history": ("as_of",),  # REQ-2401: an ontology table, read from the model's commits
}


def _time_travel(state: Any, role: str, schema: str, table: str) -> dict | None:
    """REQ-1163: how the table travels in time, for an agent writing a read of it: the arguments
    its reference takes in SQL (``"schema"."table"(as_recorded => '2026-10-01T17:00:00')``) and in
    GraphQL; None when it keeps no versions."""
    from provisa.mv.time_travel import relation_kinds

    meta = tools._find_role_table(state.contexts[role], schema, table)
    if meta is None:
        return None
    rows = [r for r in getattr(state, "tables", None) or [] if r["id"] == meta.table_id]
    kind = relation_kinds(state, rows).get(meta.table_id)
    if kind is None:
        return None
    return {"kind": kind, "arguments": list(_TIME_TRAVEL_ARGUMENTS[kind])}


async def graphql_field_names(state: Any, role: str, schema: str, table: str) -> dict:  # REQ-1847
    """The REAL field names a GraphQL query against /query must use for this table and its
    columns — NOT a guessed transform of describe_table's SQL-plane names. The two planes apply
    DIFFERENT naming conventions and the table name additionally gets a domain-uniqueness prefix
    (e.g. registered table `iris_iris` in domain `shelter` can be GraphQL field `s__irisIris`,
    not `irisIris`) that only the compiled schema itself knows — reproduced live: guessing this
    transform got the domain prefix wrong and the query failed schema validation. ALWAYS call
    this before writing a GraphQL query; never assume camelCase-plus-prefix yourself.

    Also returns the real gRPC method names for this table (REQ-1849) — gRPC's rpc names are a
    deterministic proto3-cased transform of this same table_field, not an independent name.

    Also returns jsonapi_path/openapi_path (REQ-1851/1854) — JSON:API and OpenAPI key their routes on
    the table's RAW domain id (e.g. `pet-store`), not the sql-safe schema name
    (`domain_to_sql_name` turns it into `pet_store`) that `schema`/`table` themselves are. Reusing
    the sql-safe schema name in these two paths 404s for any domain id containing a character
    domain_to_sql_name changes (hyphens, spaces, ...) — reproduced live. Always use these two
    fields verbatim rather than reassembling `/{schema}/{table}` yourself.

    `schema`/`table` are the same semantic names describe_table/list_tables use."""
    tools.require_role(role, state)
    from provisa.api.admin._graphql_field_name import resolve_graphql_field_name
    from provisa.compiler.naming import apply_gql_name, table_type_name
    from provisa.grpc.proto_gen import _to_proto_type_name

    ctx = state.contexts[role]
    meta = tools._find_role_table(ctx, schema, table)
    if meta is None:
        raise _table_not_found(schema, table)
    table_field = resolve_graphql_field_name(
        domain_id=meta.domain_id, schema_name=meta.schema_name, table_name=meta.table_name
    )
    if table_field is None:
        raise ApiError(
            404,
            "schema.table_not_in_graphql",
            f"{schema}.{table} is not exposed in any role's compiled GraphQL schema",
            table=f"{schema}.{table}",
        )
    # REQ-1849: the gRPC method name is a deterministic transform of the same table_field the
    # GraphQL schema compiles — proto_gen.py builds it as `Query` + the GQL type name (PascalCase
    # of table_field) re-cased to proto3 convention (PS__Pets -> PsPets), never independently
    # named. Reusing that exact transform here means this is a real name, not a guess.
    grpc_type_name = _to_proto_type_name(table_type_name(table_field, meta.domain_id))
    described = await describe_table(state, role, schema, table)
    return {
        "table_field": table_field,
        "grpc_query_method": f"Query{grpc_type_name}",
        "grpc_aggregate_method": f"Query{grpc_type_name}Aggregate",
        # REQ-1851: meta.domain_id/table_name are the RAW registered names JSON:API/OpenAPI route
        # on — NOT the sql-safe `schema` this function was called with.
        # REQ-1854: same default page size provisa/nl/runner.py's equivalent no-plan branches
        # use (?page[size]=20 / ?limit=20) — otherwise a plain browse silently fetches every row.
        "jsonapi_path": f"/data/jsonapi/{meta.domain_id}/{meta.path_name}?page[size]=20",
        "openapi_path": f"GET /data/rest/{meta.domain_id}/{meta.path_name}?limit=20",
        "columns": [
            {"name": c["name"], "graphql_name": apply_gql_name(c["name"])}
            for c in described["columns"]
        ],
    }


async def cypher_field_names(state: Any, role: str, schema: str, table: str) -> dict:  # REQ-1848
    """The REAL Cypher node label, id property, and column property names for this table — NOT
    a guessed PascalCase-plus-domain-prefix transform. Reuses the exact same CypherLabelMap the
    real /data/graph-schema endpoint and the Bolt/Cypher execution path build from the compiled
    schema (domain-collision handling included), so guessing is never necessary. ALWAYS call this
    before writing a Cypher query for a table — a guessed label can collide with a different
    table's in another domain and MATCH the wrong node type silently, or simply not exist.

    `schema`/`table` are the same semantic names describe_table/list_tables use."""
    tools.require_role(role, state)
    from provisa.api.rest.cypher_exec import _build_label_map

    ctx = state.contexts[role]
    meta = tools._find_role_table(ctx, schema, table)
    if meta is None:
        raise _table_not_found(schema, table)
    from provisa.nl.scope import label_map_within
    from provisa.security.selected_domains import current

    # REQ-2253: no relationship into a domain outside the selection is named.
    label_map = label_map_within(_build_label_map(ctx, role, state), current())
    node = label_map.nodes.get(meta.type_name)
    if node is None:
        raise ApiError(
            404,
            "schema.table_not_in_cypher",
            f"{schema}.{table} is not exposed in the compiled Cypher graph schema",
            table=f"{schema}.{table}",
        )

    def _pattern(type_name: str) -> str:
        return f"(:{label_map.nodes[type_name].label})"

    relationships = sorted(
        {
            f"{_pattern(rel.source_label)}-[:{rel.rel_type}]->{_pattern(rel.target_label)}"
            for rels in label_map.aliases.values()
            for rel in rels
            if meta.type_name in (rel.source_label, rel.target_label)
            and rel.source_label in label_map.nodes
            and rel.target_label in label_map.nodes
        }
    )
    return {
        # A domain table's label is two labels, domain then table ("Shop:Orders"), each a plain
        # name: written as they are, never in backticks, which would make them one label that
        # matches nothing.
        "label": node.label,
        "node_pattern": f"(n:{node.label})",
        # None where the role is not served the key.
        "id_property": node.id_column if node.key_readable else None,
        "columns": [
            {"name": phys, "cypher_property": cyp} for cyp, phys in node.physical_properties.items()
        ],
        # Its registered relationships, typed and directed as a MATCH writes them: tables are
        # related only along these, never by matching columns in WHERE.
        "relationships": relationships,
    }


def list_commands(state: Any, role: str) -> list[dict]:
    """The commands the role may invoke, as this server serves them now (REQ-1156): a deployment's
    own, and every one Provisa ships, the Cypher ``CALL`` procedures (graph algorithms, APOC)
    included.

    Without this an agent can invoke a command via `SELECT fn(...)` only if it already knows the
    name — the command is dark to discovery. Projects the shared command-listing (visible_to
    filtered) so MCP lists commands alongside the run_sql invocation path.

    ``name`` is the SQL name run_sql calls it by; ``mcp`` its MCP tool and ``cypher`` its Cypher
    name, each None where it has none; ``function`` whether Cypher writes it in an expression
    (``apoc.text.join``) rather than after ``CALL``.
    """
    from provisa.api.data.action_exec import list_visible_commands
    from provisa.api.mcp.tool_commands import TOOL_OF
    from provisa.core.builtin_commands import shipped_kinds
    from provisa.security.selected_domains import admits, wildcard_admits

    tools.require_role(role, state)
    mcp = {c["command"]: c["name"] for c in list_visible_commands(state, role, "mcp")}
    cypher = {c["command"]: c["name"] for c in list_visible_commands(state, role, "cypher")}
    shipped = shipped_kinds()
    # REQ-2168: a deployment's own command is listed where its MCP command binding offers it; one
    # Provisa ships always is, by the name each language calls it by.
    # REQ-2376: a listing reaches only the commands of the domain filter's selection.
    return [
        {
            **c,
            "mcp": mcp.get(c["command"]) or TOOL_OF.get(c["command"]),
            "cypher": cypher.get(c["command"]),
            "function": shipped.get(c["command"]) == "sql_expression",
        }
        for c in list_visible_commands(state, role, "sql")
        if (c["command"] in shipped or (c["command"] in mcp and admits(c["domain"])))
        and wildcard_admits(c["domain"])
    ]


def described_role(state: Any, role_id: str) -> dict:  # REQ-2082
    """One role as an agent may know it: its id and what it is for. A derived value role's line is
    generated (REQ-2076); a derived parent's is its declaration's."""
    from provisa.auth.derived_roles import SEPARATOR, declared_derived_role_entries

    held = state.roles.get(role_id)
    if held is not None:
        return {"id": role_id, "description": held["description"]}
    declared = {e.attribute: e.description for e in declared_derived_role_entries(state)}
    attribute, sep, value = role_id.partition(SEPARATOR)
    if sep and attribute in declared:
        return {"id": role_id, "description": f"Held when the user's {attribute} is {value}"}
    return {"id": role_id, "description": declared[role_id]}


def described_members(state: Any, role: str) -> list[dict] | None:
    """The roles a meta-role acts as, its derived roles included; None for any other role."""
    members = getattr(state, "meta_roles", {}).get(role)
    if members is None:
        return None
    qualifiers = getattr(state, "meta_qualifiers", {}).get(role, ())
    return [described_role(state, m) for m in (*members, *qualifiers)]


def describe_role(state: Any, role: str, switchable: set[str]) -> dict:  # REQ-2082
    """The role the caller acts as -- a meta-role with its members -- and the roles it may switch
    to, each with its description; and what the caller can do, by domain and across the org, read
    now from the rights of the roles it acts as. Nothing about data it is not served: no row rule,
    mask, hidden table or column, and no reason a result was narrowed. A role's data is its whole
    view, so an agent is told who it is and what it may do, never what it cannot see."""
    from provisa.api.mcp.server import session_owned_rights
    from provisa.security.can_do import can_do
    from provisa.security.meta_role import acting_roles

    out: dict[str, Any] = {"role": described_role(state, role)}
    members = described_members(state, role)
    if members is not None:
        out["members"] = members
    acting = acting_roles(state, role)
    out["can_do"] = can_do(state, acting, session_owned_rights(state, role))
    out["can_switch_to"] = [described_role(state, r) for r in sorted(switchable)]
    return out


# -- the built-in commands --------------------------------------------------------------------


def _json(value: Any) -> str:
    return json.dumps(value, default=str)


async def list_schemas_command(_args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.list_schemas()``: one row per schema the caller reads."""
    return await list_schemas(state, role)


async def list_tables_command(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.list_tables(schema)``: one row per table of the schema."""
    return await list_tables(state, role, str(args["schema"]))


_DESCRIBED_LISTS = ("columns", "foreign_keys", "unique_constraints", "time_travel")


async def describe_table_command(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.describe_table(schema, table)``: one row, its columns, foreign keys,
    unique constraints and time travel each as JSON."""
    described = await describe_table(state, role, str(args["schema"]), str(args["table"]))
    return [{k: (_json(v) if k in _DESCRIBED_LISTS else v) for k, v in described.items()}]


def describe_from_rows(rows: list[dict]) -> dict:
    """``provisa.describe_table``'s row back as the MCP tool answers it."""
    (row,) = rows
    return {k: (json.loads(v) if k in _DESCRIBED_LISTS else v) for k, v in row.items()}


_COMMAND_LISTS = ("arguments",)


async def list_commands_command(_args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.list_commands()``: one row per command the caller may invoke, its
    arguments as JSON; what its author declared of it, null where nothing was; and what Provisa
    knows of it from its calls (REQ-2478)."""
    from provisa.core.command_hints import known, usages

    usage = {} if state.model_db is None else await usages(state.model_db)
    rows = []
    for c in list_commands(state, role):
        row = {k: (_json(v) if k in _COMMAND_LISTS else v) for k, v in c.items() if k != "hints"}
        rows.append({**row, **c["hints"], **known(c["command"], c["type"] == "agent", usage)})
    return rows


def commands_from_rows(rows: list[dict]) -> list[dict]:
    """``provisa.list_commands``'s rows back as the MCP tool answers them: a hint that is not
    declared, or not known yet, is left out."""
    from provisa.core.command_hints import HINTS

    unsaid = {*HINTS, "usual_seconds", "usual_cost_usd"}
    said: list[dict[str, Any]] = [
        {k: v for k, v in r.items() if v is not None or k not in unsaid} for r in rows
    ]
    return [{k: (json.loads(v) if k in _COMMAND_LISTS else v) for k, v in r.items()} for r in said]


_ROLE_PARTS = ("role", "members", "can_do", "can_switch_to")


async def describe_role_command(_args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.describe_role()``: one row, the caller's role, its members (JSON
    null for a role that is not a meta-role), what it can do and the roles it may switch to, each
    as JSON."""
    from provisa.api.mcp.server import call_may_name

    described = describe_role(state, role, call_may_name(state, role))
    return [{k: _json(described.get(k)) for k in _ROLE_PARTS}]


def role_from_rows(rows: list[dict]) -> dict:
    """``provisa.describe_role``'s row back as the MCP tool answers it: no members key for a
    role that has none."""
    (row,) = rows
    parts = {k: json.loads(row[k]) for k in _ROLE_PARTS}
    if parts["members"] is None:
        del parts["members"]
    return parts


_GRAPHQL_LISTS = ("columns",)


async def graphql_field_names_command(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.graphql_field_names(schema, table)``: one row, its columns as JSON."""
    names = await graphql_field_names(state, role, str(args["schema"]), str(args["table"]))
    return [{k: (_json(v) if k in _GRAPHQL_LISTS else v) for k, v in names.items()}]


def graphql_from_rows(rows: list[dict]) -> dict:
    """``provisa.graphql_field_names``'s row back as the MCP tool answers it."""
    (row,) = rows
    return {k: (json.loads(v) if k in _GRAPHQL_LISTS else v) for k, v in row.items()}


_CYPHER_LISTS = ("columns", "relationships")


async def cypher_field_names_command(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.cypher_field_names(schema, table)``: one row, its columns and
    relationships as JSON."""
    names = await cypher_field_names(state, role, str(args["schema"]), str(args["table"]))
    return [{k: (_json(v) if k in _CYPHER_LISTS else v) for k, v in names.items()}]


def cypher_from_rows(rows: list[dict]) -> dict:
    """``provisa.cypher_field_names``'s row back as the MCP tool answers it."""
    (row,) = rows
    return {k: (json.loads(v) if k in _CYPHER_LISTS else v) for k, v in row.items()}
