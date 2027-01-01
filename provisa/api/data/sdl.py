# Copyright (c) 2026 Kenneth Stott
# Canary: cdba9e0f-f70d-4401-9655-786a35ca0b5e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""/data/sdl and /data/introspection endpoints — role-aware GraphQL SDL and introspection."""

# Requirements: REQ-039, REQ-363

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from graphql import graphql_sync, print_schema

from provisa.api.errors import ApiError
from provisa.api.person_schema import served_schema
from provisa.security.rights import SYSTEM_DOMAINS

router = APIRouter()


def _reachable_table_ids(domain_id: str, tables: list[dict], relationships: list[dict]) -> set[int]:
    """Directed BFS from tables in domain_id, following relationships source→target only.

    Undirected traversal would follow cross-domain relationships backward (e.g. pet_store→shelter
    traversed in reverse from shelter), pulling in unrelated domains. Directed BFS ensures we only
    reach tables that the seed domain's tables point *to*, not tables that point *at* them.

    Intra-domain relationships are also built bidirectionally so navigation within a domain works
    regardless of which end was designated source/target at registration time.
    """
    table_domain: dict[int, str] = {t["id"]: t["domain_id"] for t in tables}
    domain_ids = {tid for tid, did in table_domain.items() if did == domain_id}
    reachable = set(domain_ids)

    # Forward edges for all relationships; also reverse edges for intra-domain pairs.
    adj: dict[int, set[int]] = {}
    for rel in relationships:
        src, tgt = rel["source_table_id"], rel["target_table_id"]
        adj.setdefault(src, set()).add(tgt)
        if table_domain.get(src) == table_domain.get(tgt):
            adj.setdefault(tgt, set()).add(src)

    frontier = set(domain_ids)
    while frontier:
        next_f: set[int] = set()
        for tid in frontier:
            for nb in adj.get(tid, set()):
                if nb not in reachable:
                    reachable.add(nb)
                    next_f.add(nb)
        frontier = next_f
    return reachable


_ALWAYS_VISIBLE_DOMAINS = SYSTEM_DOMAINS


def require_reached_domains(role_id: str, role: dict, domain_ids: list[str]) -> None:  # REQ-039
    """Refuse a request for a per-domain schema naming a domain the role does not reach.

    A requested domain NARROWS what a role is shown; it never adds to it. Refused by name rather
    than answered with an empty schema, which would read as "that domain has nothing in it".
    """
    from provisa.security.rights import reaches_domain

    for domain_id in domain_ids:
        if not reaches_domain(role["domain_access"], domain_id):
            raise ApiError(
                403,
                "data.domain_not_accessible",
                f"Role {role_id!r} does not reach domain {domain_id!r}",
                role_id=role_id,
                domain=domain_id,
            )


def _build_domain_schema(role: dict, domain_ids: list[str], cache: dict):
    from provisa.api.app import state
    from provisa.core.settings_catalog_responses import exact_decimals
    from provisa.compiler.schema_gen import SchemaInput, generate_schema

    tables = cache["tables"]
    relationships = cache["relationships"]
    always_ids = {t["id"] for t in tables if t["domain_id"] in _ALWAYS_VISIBLE_DOMAINS}
    reachable: set[int] = set(always_ids)
    seed_ids: set[int] = set()
    for domain_id in domain_ids:
        reachable |= _reachable_table_ids(domain_id, tables, relationships)
        seed_ids |= {t["id"] for t in tables if t["domain_id"] == domain_id}
    reachable |= seed_ids
    # REQ-2163: a Class table's served columns are those of the tables it is bound to, so each
    # Class table in this schema brings its bound tables, as type definitions only (not roots).
    reachable |= {
        b["table_id"]
        for t in tables
        if t["id"] in reachable and "class_bindings" in t
        for b in t["class_bindings"]
    }
    filtered_tables = [t for t in tables if t["id"] in reachable]
    root_ids = seed_ids
    # The role is passed as it is: its own domain_access decides which of these tables it is
    # shown (_build_visible_tables). The requested domains only chose the roots above.
    from provisa.mv.time_travel import relation_kinds
    from provisa.security.masking import columns_masked_for

    si = SchemaInput(
        tables=filtered_tables,
        root_table_ids=root_ids,
        root_domain_ids=set(domain_ids),
        relationships=relationships,
        column_types=cache["column_types"],
        naming_rules=cache["naming_rules"],
        role=role,
        domains=cache["domains"],
        source_types=state.source_types,
        masked_columns=columns_masked_for(state.masking_rules, role["id"]),  # REQ-2131
        time_travel=relation_kinds(state, filtered_tables),  # REQ-1163
        domain_prefix=cache["domain_prefix"],
        physical_table_map=cache["physical_table_map"],
        functions=cache["functions"],
        webhooks=cache["webhooks"],
        enum_types=cache["enum_types"],
        governed_gql_types={
            tbl.get("gql_type_name")
            for reg in getattr(state, "graphql_remote_sources", {}).values()
            for tbl in reg.get("tables", [])
            if tbl.get("gql_type_name")
        },
        metrics=cache["metrics"],  # REQ-1319
        exact_decimals=exact_decimals(),  # REQ-2171
    )
    return generate_schema(si)


@router.get("/data/schema-version")
async def get_schema_version():  # REQ-537
    """Return the current schema version. Combines a per-boot nonce with the rebuild counter so
    sessionStorage cache entries are always invalidated after a server restart."""
    import provisa.api.data.sdl as _self

    _state = getattr(_self, "state", None)
    if _state is None:
        from provisa.api.app import state as _state  # type: ignore[assignment]

    version = (
        f"{_state.boot_id}-{_state.schema_version}"
        if _state.boot_id
        else str(_state.schema_version)
    )
    return JSONResponse({"version": version})


@router.get("/data/domains")
async def get_domains(  # REQ-471
    request: Request,
    x_provisa_role: str = Header(None, alias="X-Provisa-Role"),
    x_role: str = Header(None, alias="X-Role"),
):
    """Return the domain IDs the requesting role reaches (its flattened domain_access: its data
    domains and, by capability, the system domains, REQ-1132) and in which it reads at least one
    table (REQ-1327): a reached domain with no table its compiled context serves offers the picker
    nothing to show. Reach stays part of the answer because the SQL context also serves meta's
    default tier to a role that does not reach meta, to which meta is no domain."""
    from provisa.api.acting_role import header_role
    from provisa.api.app import state
    from provisa.api.role_surface import reading_surface

    role_id = header_role(request, x_provisa_role, x_role)
    if role_id is None:
        raise ApiError(422, "data.missing_x_provisa_role_header", "Missing X-Provisa-Role header")
    role = state.roles.get(role_id)
    if role is None:
        raise ApiError(404, "data.no_role", f"No role {role_id!r}", role_id=role_id)
    # A role with no data surface (a control-plane role, one reaching no domain) has no compiled
    # context and reads no table (role_visibility's rule), so it lists no domain.
    # Its context alone is read (reading_surface): the Domains menu asks as each role held, again
    # after every write, and a schema and proto built here for each would run on the request
    # threads beside the warm-up that builds them (REQ-1882).
    held = state.surfaces.get(role_id)
    ctx = reading_surface(held).context if held is not None else None
    read = {meta.domain_id for meta in ctx.tables.values()} if ctx is not None else set()
    all_domains = [
        d["id"] for d in (state.schema_build_cache.get("domains") or []) if d["id"] != ""
    ]
    from provisa.security.rights import reaches_domain

    access = role["domain_access"]
    return JSONResponse([d for d in all_domains if d in read and reaches_domain(access, d)])


@router.get("/data/sdl", response_class=PlainTextResponse)
async def get_sdl(  # REQ-039, REQ-363
    request: Request,
    x_provisa_role: str = Header(None, alias="X-Provisa-Role"),
    domain: str | None = Query(None),
    x_role: str = Header(None, alias="X-Role"),
):
    """Return the GraphQL SDL for the requesting role's schema, optionally filtered to a domain."""
    from provisa.api.acting_role import header_role
    from provisa.api.app import state

    role_id = header_role(request, x_provisa_role, x_role)
    if role_id is None:
        raise ApiError(422, "data.missing_x_provisa_role_header", "Missing X-Provisa-Role header")

    domain_list = [d for d in (domain or "").split(",") if d and d != "all"]
    if domain_list:
        role = state.roles.get(role_id)
        if role is None:
            raise ApiError(404, "data.no_role", f"No role {role_id!r}", role_id=role_id)
        require_reached_domains(role_id, role, domain_list)
        if not state.schema_build_cache:
            raise ApiError(503, "data.schema_cache_not_ready", "Schema build cache not ready")
        schema = _build_domain_schema(role, domain_list, state.schema_build_cache)
    else:
        schema = state.schemas.get(role_id)
        if schema is None:
            raise ApiError(
                404, "data.no_schema_for_role", f"No schema for role {role_id!r}", role_id=role_id
            )
    schema = served_schema(state, role_id, schema)  # REQ-2478: as the person is served it
    # REQ-692: mark encrypted columns with the @encrypted directive so client wrappers
    # know which fields to decrypt locally.
    from provisa.api.data.encrypted_directive import (
        annotate_encrypted_sdl,
        collect_encrypted_fields,
    )

    return annotate_encrypted_sdl(print_schema(schema), collect_encrypted_fields(state.config))


_INTROSPECTION_QUERY = """
query IntrospectionQuery {
  __schema {
    queryType { name }
    mutationType { name }
    subscriptionType { name }
    types { ...FullType }
    directives { name description locations args { ...InputValue } }
  }
}
fragment FullType on __Type {
  kind name description
  fields(includeDeprecated: true) {
    name description args { ...InputValue }
    type { ...TypeRef }
    isDeprecated deprecationReason
  }
  inputFields { ...InputValue }
  interfaces { ...TypeRef }
  enumValues(includeDeprecated: true) { name description isDeprecated deprecationReason }
  possibleTypes { ...TypeRef }
}
fragment InputValue on __InputValue {
  name description type { ...TypeRef } defaultValue
}
fragment TypeRef on __Type {
  kind name
  ofType { kind name ofType { kind name ofType { kind name ofType {
    kind name ofType { kind name ofType { kind name ofType { kind name } } }
  } } } }
}
"""


@router.get("/data/introspection")
async def get_introspection(  # REQ-039, REQ-363
    request: Request,
    x_provisa_role: str = Header(None, alias="X-Provisa-Role"),
    domain: str | None = Query(None),
    x_role: str = Header(None, alias="X-Role"),
):
    """Return GraphQL introspection JSON, optionally filtered to a domain + reachable tables."""
    from provisa.api.acting_role import header_role
    from provisa.api.app import state

    role_id = header_role(request, x_provisa_role, x_role)
    if role_id is None:
        raise ApiError(422, "data.missing_x_provisa_role_header", "Missing X-Provisa-Role header")

    domain_list = [d for d in (domain or "").split(",") if d and d != "all"]
    if domain_list:
        role = state.roles.get(role_id)
        if role is None:
            raise ApiError(404, "data.no_role", f"No role {role_id!r}", role_id=role_id)
        require_reached_domains(role_id, role, domain_list)
        if not state.schema_build_cache:
            raise ApiError(503, "data.schema_cache_not_ready", "Schema build cache not ready")
        schema = _build_domain_schema(role, domain_list, state.schema_build_cache)
    else:
        schema = state.schemas.get(role_id)
        if schema is None:
            raise ApiError(
                404, "data.no_schema_for_role", f"No schema for role {role_id!r}", role_id=role_id
            )
    schema = served_schema(state, role_id, schema)  # REQ-2478: as the person is served it

    result = graphql_sync(schema, _INTROSPECTION_QUERY)
    if result.errors:
        raise HTTPException(status_code=500, detail=str(result.errors[0]))
    return JSONResponse({"data": result.data})
